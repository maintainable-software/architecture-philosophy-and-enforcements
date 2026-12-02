"""Workstation observations followed, unless read-only, by a journaled storage probe."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import platform
import shlex
import stat
import subprocess
import xml.etree.ElementTree as ET


REPO = Path(__file__).resolve().parent.parent
VIRSH = ("virsh", "--readonly", "--connect", "qemu:///system")
GIB = 1024**3
blockers = []


def report(level, message):
    print(f"[{level}] {message}", flush=True)
    if level == "BLOCKER":
        blockers.append(message)


def query(*command):
    # No shell interpolation, prompts, optional Git index writes, or output files.
    result = subprocess.run(
        command, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        timeout=30, env={**os.environ, "LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0"},
    )
    if result.returncode:
        raise RuntimeError(
            f"{shlex.join(command)} exited {result.returncode}: {result.stderr.strip()}"
        )
    return result.stdout.rstrip("\n")


def inspect(label, action, *args):
    """Keep independent observations available when one prerequisite is missing."""
    try:
        return action(*args)
    except (OSError, ValueError, KeyError, RuntimeError, ET.ParseError,
            subprocess.TimeoutExpired) as error:
        report("BLOCKER", f"{label}: {error}")
        return None


def inspect_checkout():
    git = ("git", "-C", str(REPO), "-c", "core.fsmonitor=false")
    branch = query(*git, "branch", "--show-current")
    revision = query(*git, "rev-parse", "--verify", "HEAD")
    report("INFO", f"Repository {str(REPO)!r}; "
           f"branch {branch or '(detached HEAD)'}; revision {revision}")
    if branch != "nixos-project-setup":
        report("BLOCKER", "Use branch nixos-project-setup for homelab work.")
    changes = query(*git, "status", "--short", "--untracked-files=normal")
    if changes:
        report("INFO", f"Worktree has staged, unstaged or untracked changes:\n{changes}")
    else:
        report("OK", "Worktree is clean.")
    return {"revision": revision, "worktree": changes}


def inspect_journal():
    record = json.loads(query("bash", str(REPO / "scripts/homelab-operation.sh"), "status"))
    report("INFO", f"Operation journal: {record['status']}; local lock: {record['local_lock']}")
    if record["local_lock"] != "free" or record["status"] in ("started", "needs-reconciliation"):
        report("BLOCKER", "Reconcile the operation journal against the actual lab "
               "before a mutating step.")


def inspect_nix():
    report("INFO", query("nix", "--version"))
    # Configuration inspection avoids flake evaluation, fetching or lockfile updates.
    config = json.loads(query("nix", "config", "show", "--json"))
    features = config["experimental-features"]["value"]
    if isinstance(features, str):
        features = features.split()
    missing = {"nix-command", "flakes"} - set(features)
    if missing:
        report("BLOCKER", "Nix configuration lacks experimental features: "
               f"{', '.join(sorted(missing))}.")
    else:
        report("OK", "Nix configuration enables nix-command and flakes; no flake was evaluated.")


def inspect_libvirt():
    report("OK", f"Read-only libvirt connection: {query(*VIRSH, 'uri')}")
    caps = ET.fromstring(query(*VIRSH, "capabilities"))
    models = caps.findall("./host/secmodel")
    if not models:
        report("BLOCKER", "Libvirt did not advertise its security models or default QEMU identity.")
    for model in models:
        labels = [f"{item.get('type')}: {item.text}" for item in model.findall("baselabel")]
        report("INFO", f"Libvirt security model {model.findtext('model')!r}; "
               f"default labels: {', '.join(labels) or '(none)'}")
    dac = caps.find("./host/secmodel[model='dac']/baselabel[@type='kvm']")
    if dac is None or not dac.text:
        report("BLOCKER", "Libvirt did not advertise a KVM DAC base label; "
               "its default QEMU UID/GID is unknown.")
    else:
        report("INFO", f"Daemon-advertised default KVM QEMU UID:GID label: {dac.text}. "
               "Per-domain identity and disk access still require the guest probe.")
    kvm = caps.find("./guest[os_type='hvm']/arch[@name='x86_64']/domain[@type='kvm']")
    if kvm is None:
        report("BLOCKER", "Libvirt did not advertise x86_64 HVM/KVM guest support.")
    else:
        report("OK", "Libvirt advertises x86_64 HVM/KVM guest support.")


def inspect_inventory():
    for title, command in (("Domains", "list"), ("Networks", "net-list"),
                           ("Storage pools", "pool-list")):
        listing = inspect(title, query, *VIRSH, command, "--all")
        if listing is not None:
            report("INFO", f"{title}, active and inactive:\n{listing}")


def check_overlap(candidate, network, source):
    if candidate.overlaps(network):
        report("BLOCKER", f"Subnet {candidate} overlaps {network} from {source}; "
               "select an unused --subnet.")


def inspect_host_networks(candidate):
    addresses = json.loads(query("ip", "-j", "-4", "address", "show"))
    count = 0
    for interface in addresses:
        for address in interface.get("addr_info", []):
            for value in (address["local"], address.get("peer")):
                if value:
                    cidr = value if "/" in value else f"{value}/{address['prefixlen']}"
                    check_overlap(candidate, ipaddress.IPv4Network(cidr, strict=False),
                                  f"host interface {interface['ifname']!r}")
                    count += 1
    routes = json.loads(query("ip", "-j", "-4", "route", "show", "table", "all"))
    route_count = 0
    for route in routes:
        destination = route.get("dst", "default")
        if destination not in ("default", "0.0.0.0/0"):
            network = ipaddress.IPv4Network(destination, strict=False)
            check_overlap(candidate, network,
                          f"host route on {route.get('dev', '(no device)')!r}, "
                          f"table {route.get('table', 'main')}")
            route_count += 1
    report("INFO", f"Compared {candidate} with {count} host IPv4 addresses/peers "
           f"and {route_count} non-default routes across all tables.")
    report("INFO", "Host inspection includes connected VPN routes in this network namespace; "
           "disconnected VPN configurations are not inspected.")


def inspect_network_definition(candidate, uuid, inactive):
    options = ("--inactive",) if inactive else ()
    root = ET.fromstring(query(*VIRSH, "net-dumpxml", uuid, *options))
    kind = "persistent definition" if inactive else "current definition"
    source = f"libvirt network {root.findtext('name')!r} ({kind})"
    ranges = []
    for item in (*root.findall("ip"), *root.findall("route")):
        if item.get("family", "ipv4") != "ipv4":
            continue
        address = item.get("address", "0.0.0.0")
        prefix = item.get("prefix", item.get("netmask"))
        if prefix is None:
            if item.tag == "route":
                prefix = "0"
            else:
                raise ValueError(f"{source} lacks an explicit IPv4 prefix/netmask "
                                 f"for {address}; overlap is unknown")
        network = ipaddress.IPv4Network(f"{address}/{prefix}", strict=False)
        ranges.append(str(network))
        if item.tag != "route" or network.prefixlen != 0:
            check_overlap(candidate, network, source)
    report("INFO", f"{source}: {', '.join(ranges) or 'no IPv4 ranges'}")


def inspect_libvirt_networks(candidate):
    all_networks = query(*VIRSH, "net-list", "--all", "--uuid").split()
    persistent = query(*VIRSH, "net-list", "--all", "--persistent", "--uuid").split()
    for uuid in all_networks:
        inspect(f"Network {uuid}", inspect_network_definition, candidate, uuid, False)
    for uuid in persistent:
        inspect(f"Persistent network {uuid}", inspect_network_definition, candidate, uuid, True)
    report("INFO", f"Queried {len(all_networks)} libvirt networks including inactive networks, "
           f"plus {len(persistent)} persistent definitions.")


def inspect_cpu():
    if platform.machine() != "x86_64":
        report("BLOCKER", "The pinned homelab currently targets x86_64-linux.")
    first_cpu = Path("/proc/cpuinfo").read_text().split("\n\n", 1)[0]
    cpu = dict(line.split(":", 1) for line in first_cpu.splitlines() if ":" in line)
    cpu = {key.strip(): value.strip() for key, value in cpu.items()}
    report("INFO", f"CPU: {cpu.get('model name', '(unknown)')}; "
           f"{os.cpu_count()} logical CPUs. Planned guest vCPUs: 4 + 2.")
    flags = cpu.get("flags", "").split()
    module = "kvm_amd" if "svm" in flags else "kvm_intel" if "vmx" in flags else None
    if module is None:
        report("BLOCKER", "CPU exposes neither AMD svm nor Intel vmx virtualization support.")
    else:
        nested = Path(f"/sys/module/{module}/parameters/nested").read_text().strip()
        report("OK" if nested.lower() in ("1", "y", "yes") else "BLOCKER",
               f"{module} nested virtualization parameter: {nested!r}.")


def inspect_kvm():
    device = Path("/dev/kvm")
    info = device.stat()
    allowed = stat.S_ISCHR(info.st_mode) and os.access(device, os.R_OK | os.W_OK, effective_ids=True)
    report("OK" if allowed else "BLOCKER",
           f"/dev/kvm character device and effective operator read/write access: {allowed}; "
           f"UID:GID {info.st_uid}:{info.st_gid}, mode {stat.S_IMODE(info.st_mode):04o}.")


def inspect_memory():
    memory = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, value = line.split(":", 1)
        memory[key] = int(value.split()[0]) * 1024
    available = memory["MemAvailable"]
    report("INFO", f"RAM total {memory['MemTotal'] / GIB:.2f} GiB; "
           f"available {available / GIB:.2f} GiB. "
           f"Swap total {memory['SwapTotal'] / GIB:.2f} GiB; "
           f"free {memory['SwapFree'] / GIB:.2f} GiB.")
    report("OK" if available >= 12 * GIB else "BLOCKER",
           "Planned guest RAM is 8 + 4 = 12 GiB, excluding host, QEMU and build/test overhead; "
           f"current available RAM minus guest allocation is {(available - 12 * GIB) / GIB:.2f} GiB.")


def existing_directory(path):
    resolved = path.resolve()
    parent = resolved
    while True:
        try:
            info = parent.stat()
        except FileNotFoundError:
            parent = parent.parent
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"{str(parent)!r} is not a directory")
        return resolved, parent


def inspect_filesystem(label, path, needs_write=False):
    resolved, parent = existing_directory(path)
    mount = json.loads(query(
        "findmnt", "--json", "--target", str(parent),
        "--output", "TARGET,SOURCE,FSTYPE,MAJ:MIN,FSROOT,OPTIONS",
    ))["filesystems"][0]
    space = os.statvfs(parent)
    available = space.f_bavail * space.f_frsize
    report("INFO", f"{label}: requested {str(path)!r}; resolved {str(resolved)!r}; "
           f"existing directory {str(parent)!r}.")
    report("INFO", f"  mount={mount['target']!r}, source={mount['source']!r}, "
           f"device={mount['maj:min']}, fsroot={mount['fsroot']!r}, type={mount['fstype']}; "
           f"available={available} bytes ({available / GIB:.2f} GiB); options={mount['options']}")
    if available <= 0:
        report("BLOCKER", f"{label} filesystem has no available bytes.")
    # /nix/store may be a read-only bind mount; daemon writes are a separate check.
    if needs_write and space.f_flag & os.ST_RDONLY:
        report("BLOCKER", f"{label} filesystem is read-only.")
    if needs_write and not os.access(parent, os.W_OK | os.X_OK, effective_ids=True):
        report("BLOCKER", f"Operator cannot write/traverse {label} "
               f"existing directory {str(parent)!r}.")
    return mount


def inspect_storage(args):
    state_base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    paths = (("Root", Path("/"), False),
             ("Operator state", Path(state_base) / "nixos-homelab", True),
             ("Nix store", Path("/nix/store"), False),
             ("Scratch", args.scratch_dir, True))
    for label, path, needs_write in paths:
        if not path.is_absolute():
            report("BLOCKER", f"{label} path must be absolute: {str(path)!r}.")
            continue
        inspect(label, inspect_filesystem, label, path, needs_write)
    image_path = args.image_dir.resolve()
    for excluded in (REPO, Path("/nix/store").resolve()):
        if image_path.is_relative_to(excluded):
            report("BLOCKER", f"Image candidate {str(image_path)!r} is inside {str(excluded)!r}; "
                   "keep VM images outside the checkout and Nix store.")
    candidate = inspect("Image candidate", inspect_filesystem,
                        "Image candidate", args.image_dir, True)
    if candidate is not None:
        # Compare the declared mount point literally: resolving a missing mount
        # or a symlink to '/' must never silently select the OS filesystem.
        expected = os.path.normpath(args.image_mount)
        if candidate["target"] != expected:
            report("BLOCKER", f"Image candidate is on {candidate['target']!r}, "
                   f"expected an actual mount at {expected!r}. Restore that mount or "
                   "explicitly select --image-dir and --image-mount; no fallback is chosen.")
        else:
            report("OK", f"Image candidate currently resolves to the required mount {expected!r}. "
                   "Recheck its identity immediately before any future write.")
    report("PENDING", "Storage is UNPROVED: no sparse disk, QEMU guest, marker, reboot, "
           "locking or access-restriction probe ran. Free bytes, mount masks, operator "
           "permissions and daemon default labels do not prove QEMU access or privacy.")
    report("INFO", "Budget actual disk growth for 80 GiB builder + 32 GiB app logical disks, "
           "backups, another release and recovery disk. "
           "No capacity reservation or storage acceptance is implied.")
    return {"mount": candidate, "image_dir": str(image_path)}


def probe_storage(checkout, storage):
    image_dir = storage["image_dir"]
    if storage["mount"]["target"] == "/" or Path(image_dir).is_relative_to("/nix/store"):
        report("BLOCKER", "The disposable image must be on the selected mounted volume, "
               "outside root and the Nix store. No fallback is selected.")
        return 1
    report("INFO", "DISPOSABLE probe: entering the operation journal; up to 256 MiB logical "
           "disk, two 512 MiB/1 vCPU guest boots, and one paused access-control QEMU. "
           "Only synthetic data is used. Missing guest artifacts use bounded, pinned preparation.")
    intent = (f"Disposable storage proof on {image_dir}; "
              f"mount {storage['mount']['source']} {storage['mount']['maj:min']}; "
              f"revision {checkout['revision']}; resource UUIDs and evidence in the run's storage-probe report")
    result = subprocess.run([
        "bash", str(REPO / "scripts/homelab-operation.sh"), "run", "doctor-storage-probe", intent,
        "python3", "-B", str(REPO / "scripts/homelab-storage-probe.py"),
        "--image-dir", image_dir, "--mount", json.dumps(storage["mount"]),
        "--revision", checkout["revision"], "--worktree", checkout["worktree"],
    ], stdin=subprocess.DEVNULL)
    if result.returncode:
        report("BLOCKER", "Storage was not accepted. Inspect the private report and the operation "
               "journal; reconcile any failed/interrupted run before repeating doctor.")
    else:
        report("OK", "The disposable storage checks passed; observed identities and cleanup "
               "are recorded in operator state. No persistent lab was allocated.")
    return 0 if result.returncode == 0 else 1


def absolute_path(value):
    path = Path(value)
    if not path.is_absolute():
        raise argparse.ArgumentTypeError("use an absolute path")
    return path


def main():
    parser = argparse.ArgumentParser(
        description="Inspect homelab prerequisites, then probe disposable storage through libvirt. "
                    "Use --read-only to skip all writes. Run inside nix develop.",
        epilog="Exit 0: the requested diagnostics/probe passed; "
               "1: blockers or storage not accepted; 2: invalid arguments. "
               "Storage remains unproved in read-only mode.",
    )
    parser.add_argument("--read-only", action="store_true",
                        help="request only observations; create no reports, images or domains")
    parser.add_argument("--subnet", type=ipaddress.IPv4Network, default="192.168.100.0/24",
                        help="candidate IPv4 CIDR (default: %(default)s)")
    parser.add_argument("--image-dir", type=absolute_path, default="/mnt/ssd/nixos-homelab/images",
                        help="candidate image directory, may not exist (default: %(default)s)")
    parser.add_argument("--image-mount", type=absolute_path, default="/mnt/ssd",
                        help="required mounted filesystem for the image directory (default: %(default)s)")
    parser.add_argument("--scratch-dir", type=absolute_path,
                        default=os.environ.get("TMPDIR") or "/tmp",
                        help="additional scratch directory to inspect; does not configure Nix builds "
                             "(default: TMPDIR or /tmp)")
    args = parser.parse_args()
    report("INFO", "READ-ONLY observations: no lab mutations, probe files, report files "
           "or enrollment. Libvirt connections use qemu:///system with --readonly.")
    report("INFO", f"Candidate subnet: {args.subnet}.")
    observations = {}
    for label, action in (("Checkout", inspect_checkout), ("Operation journal", inspect_journal),
                          ("Nix flake support", inspect_nix), ("Libvirt capabilities", inspect_libvirt),
                          ("Libvirt inventory", inspect_inventory), ("CPU", inspect_cpu),
                          ("KVM", inspect_kvm), ("Memory", inspect_memory)):
        observations[label] = inspect(label, action)
    inspect("Host/VPN IPv4 ranges", inspect_host_networks, args.subnet)
    inspect("Libvirt IPv4 ranges", inspect_libvirt_networks, args.subnet)
    storage = inspect("Storage observations", inspect_storage, args)
    report("PENDING", "Actual builder host CPU passthrough, guest KVM exposure "
           "and a sandboxed nested VM boot remain unproved.")
    report("INFO", f"Read-only diagnostics finished with {len(blockers)} blocker(s). "
           "Storage acceptance and step 1.2 remain pending.")
    if not args.read_only and not blockers:
        return probe_storage(observations["Checkout"], storage)
    return 1 if blockers else 0


if __name__ == "__main__":
    raise SystemExit(main())
