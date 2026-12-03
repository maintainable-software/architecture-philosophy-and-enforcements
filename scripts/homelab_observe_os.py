"""Read-only root observation sent over pinned SSH; emits public facts only.

Run with the guard's Python in the installer, or with sudo -n and the installed
system's Python. The input JSON is public. No key bytes or subprocess failure
output are included in diagnostics.
"""

from collections import deque
from contextlib import contextmanager, nullcontext
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import socket
import stat
import subprocess
import sys


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def command(*args):
    result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=30,
                            env={"PATH": "/run/current-system/sw/bin", "LC_ALL": "C"})
    require(result.returncode == 0 and len(result.stdout) < 1024**2,
            "Public installed-system inspection failed; tool output withheld")
    return result.stdout.decode().strip()


def in_root(root, absolute):
    """Resolve absolute NixOS links inside /mnt, never in the installer's root."""
    require(absolute.startswith("/"), "Expected an absolute target path")
    pending = deque(absolute.split("/"))
    parts = []
    links = 0
    while pending:
        part = pending.popleft()
        if part in ("", "."):
            continue
        if part == "..":
            require(parts, "Target link escapes the root")
            parts.pop()
            continue
        candidate = root.joinpath(*parts, part)
        if candidate.is_symlink():
            links += 1
            require(links <= 40, "Target link loop")
            target = os.readlink(candidate)
            if target.startswith("/"):
                parts = []
            pending.extendleft(reversed(target.split("/")))
        else:
            parts.append(part)
    return root.joinpath(*parts)


def rooted_store_path(root, link):
    value = "/" + str(in_root(root, link).relative_to(root))
    require(re.fullmatch(r"/nix/store/[a-z0-9]{32}-[^/]+", value), "Invalid installed system path")
    return value


def boot_file(root, absolute):
    """EFI paths are literal paths in the inspected ESP, never host-root links."""
    require(absolute.startswith("/boot/") and all(part not in ("", ".", "..")
            for part in absolute.split("/")[1:]), "Invalid installed boot path")
    path = root
    for part in absolute.split("/")[1:]:
        path /= part
        require(not path.is_symlink(), "Installed boot path contains a symlink")
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_size > 0, "Installed boot file is absent or empty")
    if path.suffix == ".conf":
        require(info.st_size <= 32768, "Installed boot configuration exceeds its bound")
    return path


def boot_fields(data):
    require(len(data) <= 32768, "Installed boot configuration exceeds its bound")
    fields = {}
    for line in data.decode("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        pieces = line.split(maxsplit=1)
        require(len(pieces) == 2 and pieces[0] not in fields, "Ambiguous installed boot configuration")
        fields[pieces[0]] = pieces[1]
    return fields


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_boot_entry(root, system):
    """Verify the selected pinned type-1 entry and its closure, including old names."""
    boot_file(root, "/boot/EFI/systemd/systemd-bootx64.efi")
    boot_file(root, "/boot/EFI/BOOT/BOOTX64.EFI")
    loader = boot_fields(boot_file(root, "/boot/loader/loader.conf").read_bytes())
    entry = loader.get("default", "")
    name = re.fullmatch(r"nixos-(?:([0-9a-f]{64})|generation-[1-9][0-9]*)\.conf", entry)
    require(name is not None, "Installed loader default is not an exact supported NixOS entry")
    data = boot_file(root, "/boot/loader/entries/" + entry).read_bytes()
    if name[1]:
        require(hashlib.sha256(data).hexdigest() == name[1], "Installed boot entry content hash differs")
    fields = boot_fields(data)
    require(set(fields) <= {"title", "version", "linux", "initrd", "options", "sort-key", "machine-id"}
            and fields.get("title") == "NixOS" and fields.get("sort-key") == "nixos"
            and bool(fields.get("version")), "Installed boot entry is not the supported NixOS type-1 entry")
    specification = json.loads(in_root(root, system + "/boot.json").read_text())["org.nixos.bootspec.v1"]
    require(specification.get("toplevel") == system and specification.get("init") == system + "/init"
            and specification.get("system") == "x86_64-linux"
            and isinstance(specification.get("kernelParams"), list)
            and all(isinstance(value, str) for value in specification["kernelParams"]),
            "Installed bootspec does not describe the selected system")
    require(fields.get("options") == " ".join(["init=" + system + "/init", *specification["kernelParams"]]),
            "Installed boot options differ from the selected system")
    for kind, field in (("kernel", "linux"), ("initrd", "initrd")):
        source = specification[kind]
        require(isinstance(source, str) and re.fullmatch(r"/nix/store/[a-z0-9]{32}-[A-Za-z0-9+._?=-]+/[A-Za-z0-9+._/-]+", source)
                and all(part not in ("", ".", "..") for part in source.split("/")[1:]),
                "Installed bootspec has an invalid boot file path")
        resolved = in_root(root, source)
        relative = resolved.relative_to(root).as_posix()
        require(relative.startswith("nix/store/") and resolved.is_file(), "Installed bootspec source is missing")
        copied = "/EFI/nixos/" + relative.removeprefix("nix/store/").replace("/", "-") + ".efi"
        require(fields.get(field) == copied, "Installed boot entry selects a different kernel or initrd")
        require(file_digest(boot_file(root, "/boot" + copied)) == file_digest(resolved),
                "Installed EFI kernel or initrd differs from its system closure")
    # Firmware variables can override loader.conf even before the first disk
    # boot. Inspect only selectors; the selected entry from an earlier running
    # generation is deliberately not a restriction on later OS activation.
    for selector in ("LoaderEntryOneShot", "LoaderEntryDefault", "LoaderEntryPreferred"):
        for variable in Path("/sys/firmware/efi/efivars").glob(selector + "-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"):
            value = variable.read_bytes()
            require(len(value) <= 4096 and len(value) >= 6
                    and value[4:].decode("utf-16-le").rstrip("\0") == entry,
                    "Firmware overrides the verified loader default")
    return dict(entry=entry, system=system, kernel=fields["linux"], initrd=fields["initrd"])


def check_permissions(root):
    expected = (("/", 0o755, True), ("/boot", 0o700, True), ("/etc", 0o755, True), ("/etc/ssh", 0o755, True),
                ("/var", 0o755, True), ("/var/lib", 0o755, True), ("/var/lib/sops-nix", 0o700, True),
                ("/etc/ssh/ssh_host_ed25519_key", 0o600, False), ("/var/lib/sops-nix/key.txt", 0o600, False))
    for path, mode, directory in expected:
        location = root / path.lstrip("/")
        info = location.lstat()
        require(stat.S_IFMT(info.st_mode) == (stat.S_IFDIR if directory else stat.S_IFREG)
                and stat.S_IMODE(info.st_mode) == mode and info.st_uid == info.st_gid == 0
                and (directory or info.st_nlink == 1), "Installed root/key ownership or permissions differ")


def inspect_root_disk(descriptor, prefix, backup_disk=None):
    if prefix == "/mnt":
        mounts = [line.split()[4] for line in Path("/proc/self/mountinfo").read_text().splitlines()]
        require(sorted(mount for mount in mounts if mount == prefix or mount.startswith(prefix + "/"))
                == ["/mnt", "/mnt/boot"], "Mounted installation has an unexpected nested or duplicate mount")
    data = json.loads(command("lsblk", "--json", "--bytes", "--paths", "--output",
                              "NAME,PATH,SERIAL,SIZE,TYPE,FSTYPE,PARTLABEL,MOUNTPOINTS"))
    roots = [device for device in data["blockdevices"] if device.get("type") == "disk"]
    if backup_disk is not None:
        require(prefix == "/" and descriptor["role"] == "builder", "Only the installed builder may attach backups")
        attached = [disk for disk in roots if disk.get("serial") == backup_disk["serial"]]
        require(len(attached) == 1 and attached[0].get("size") == backup_disk["logical_bytes"],
                "Installed builder backup disk differs from the enrolled attachment")
        roots.remove(attached[0])
    require(len(roots) == 1, "Unexpected additional installed disk")
    disk = roots[0]
    require(disk.get("serial") == descriptor["serial"] and disk.get("size") == descriptor["logical_bytes"],
            "Installed root serial/capacity differs from the enrolled disk")
    partitions = disk.get("children", [])
    require(len(partitions) == 2 and all(part.get("type") == "part" and not part.get("children") for part in partitions),
            "Installed root must have exactly the enrolled ESP and root partitions")
    labels = {}
    for suffix, fstype, mount in (("root", "ext4", prefix), ("esp", "vfat", prefix.rstrip("/") + "/boot")):
        label = "homelab-" + descriptor["role"] + "-" + suffix
        matches = [part for part in partitions if part.get("partlabel") == label]
        require(len(matches) == 1 and matches[0].get("fstype") == fstype, "Installed partition label/type differs")
        mounted = json.loads(command("findmnt", "--json", "--mountpoint", mount, "--output", "TARGET,SOURCE,FSTYPE"))["filesystems"]
        require(len(mounted) == 1 and mounted[0]["target"] == mount and mounted[0]["fstype"] == fstype
                and Path(mounted[0]["source"]).resolve() == Path(matches[0]["path"]).resolve(),
                "Installed mount does not use the expected root partition")
        labels[suffix] = label
    return dict(serial=disk["serial"], logical_bytes=disk["size"], labels=labels)


def network_identity(descriptor, gateway):
    addresses = json.loads(command("ip", "-json", "address", "show", "up", "scope", "global"))
    peers = [(link["ifname"], link.get("address"), address.get("local"))
             for link in addresses for address in link.get("addr_info", [])
             if address.get("family") == "inet" and address.get("scope") == "global"]
    require(len(peers) == 1 and peers[0][1:] == (descriptor["mac"], descriptor["ipv4"]),
            "Installed network identity differs")
    routes = json.loads(command("ip", "-json", "-4", "route", "show", "default"))
    require(len(routes) == 1 and routes[0].get("gateway") == gateway
            and routes[0].get("dev") == peers[0][0], "Installed default route differs")
    return peers[0]


def ssh_settings(output):
    policy = {}
    for line in output.splitlines():
        fields = line.split(maxsplit=1)
        if fields:
            policy.setdefault(fields[0].lower(), []).append(fields[1].strip() if len(fields) == 2 else "")
    # sshd -T may repeat AllowUsers; no earlier user or scalar may be hidden by
    # a later line, including a differently cased directive name.
    users = {user for value in policy.get("allowusers", []) for user in value.split()}
    return policy, users


def verify_ssh_policy(output, role, ssh_users=None):
    policy, users = ssh_settings(output)
    allowed = ({"operator", "deploy"} if role == "app" else {"operator"}) if ssh_users is None else set(ssh_users)
    require(all(policy.get(name) == [value] for name, value in {
        "passwordauthentication": "no", "kbdinteractiveauthentication": "no", "permitrootlogin": "no",
        "pubkeyauthentication": "yes", "authenticationmethods": "publickey",
    }.items()) and users == allowed,
            "Installed SSH policy differs from enrolled administrative access")
    if ssh_users is not None:
        require(policy.get("disableforwarding") == ["yes"], "Source-scoped administrative SSH must disable forwarding")


def verify_installed_ssh_policy(system, role, expected):
    users = expected.get("ssh_users")
    if role == "app" and users is None and "builder_ipv4" in expected:
        # Select the legacy or source-scoped policy from the immutable generation.
        # A change in the live sshd configuration cannot select the legacy policy.
        packaged = command("sshd", "-T", "-f", system + "/etc/ssh/sshd_config")
        _, declared = ssh_settings(packaged)
        if declared != {"operator", "deploy"}:
            users = ["operator@" + expected["gateway"], "deploy@" + expected["builder_ipv4"]]
        verify_ssh_policy(packaged, role, users)
    verify_ssh_policy(command("sshd", "-T"), role, users)


def private_runtime_file(path, *, directory=False):
    info = path.lstat()
    require(stat.S_IFMT(info.st_mode) == (stat.S_IFDIR if directory else stat.S_IFREG)
            and stat.S_IMODE(info.st_mode) == (0o700 if directory else 0o600)
            and info.st_uid == info.st_gid == 0 and (directory or info.st_nlink == 1),
            "Consumed installation intent or lock metadata differs")
    return info


def verify_consumed_intent(directory, descriptor, revision):
    path = directory / "intent.json"
    private_runtime_file(path)
    data = path.read_bytes()
    require(len(data) <= 32768, "Consumed installation intent exceeds its bound")
    intent = json.loads(data)
    require(intent.get("schema_version") == 1 and intent.get("phase") == "destructive-execution-authorized"
            and intent.get("descriptor") == descriptor and intent.get("revision") == revision,
            "Consumed installation intent differs from the original release or installer")
    device = intent["observed_disk"]
    selected = Path("/dev/disk/by-id/virtio-" + descriptor["serial"])
    require(selected.is_symlink() and device.get("by_id") == str(selected), "Consumed intent lost its enrolled by-id device")
    actual = selected.resolve(strict=True)
    info = actual.lstat()
    require(str(actual) == device.get("path") and stat.S_ISBLK(info.st_mode)
            and info.st_rdev == device.get("rdev") and info.st_ino == device.get("inode")
            and f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}" == device.get("device_id")
            and all(device.get(field) == descriptor[field] for field in ("serial", "logical_bytes")),
            "Consumed installation intent selects a different live device")
    kernel = Path("/sys/dev/block") / device["device_id"]
    require(not (kernel / "partition").exists()
            and (kernel / "device/driver").resolve().name == "virtio_blk"
            and (kernel / "serial").read_text().strip() == descriptor["serial"]
            and int((kernel / "size").read_text()) * 512 == descriptor["logical_bytes"],
            "Consumed device kernel identity differs")
    return data, info.st_rdev


def installation_process(arguments):
    """Recognize installer commands, including a shell's command argument."""
    blocked = {"disko", "disko-script", "nixos-anywhere", "nixos-install", "nixos-enter",
               "install-bootloader", "systemd-boot-builder.py", "switch-to-configuration",
               "mkfs", "mkfs.ext4", "mkfs.vfat", "mke2fs", "wipefs", "sfdisk", "sgdisk", "parted"}
    tokens = list(arguments)
    if arguments and Path(arguments[0]).name in ("sh", "bash", "dash") and "-c" in arguments:
        index = arguments.index("-c") + 1
        require(index < len(arguments), "Installer process command is incomplete")
        tokens.extend(shlex.split(arguments[index]))
    names = [Path(token).name for token in tokens]
    return (any(name in blocked or name.endswith(("-guarded-disko", "-disko-script")) for name in names)
            or (any(name in ("nix", "nix-store") for name in names)
                and any(token in ("--write", "copy") for token in tokens)))


def require_quiescent_installation(root, device):
    """Reject live install commands or writers to this mount tree/device only."""
    mounts = {root.stat().st_dev, (root / "boot").stat().st_dev}
    for process in Path("/proc").iterdir():
        if not process.name.isdecimal() or int(process.name) == os.getpid():
            continue
        try:
            arguments = (process / "cmdline").read_bytes().decode("utf-8").split("\0")
            require(not installation_process(arguments),
                    "Installation process is still active; mounted recovery refuses")
            for entry in (process / "fd").iterdir():
                try:
                    info = entry.stat()
                    if info.st_dev not in mounts and not (stat.S_ISBLK(info.st_mode) and info.st_rdev in mounts | {device}):
                        continue
                    flags = next(line.split()[1] for line in (process / "fdinfo" / entry.name).read_text().splitlines()
                                 if line.startswith("flags:"))
                    require(int(flags, 8) & os.O_ACCMODE == os.O_RDONLY,
                            "A process still holds a writable installed disk or mount descriptor")
                except FileNotFoundError:
                    continue  # Exited processes and closed descriptors cannot keep writing.
        except FileNotFoundError:
            continue


@contextmanager
def completed_installation(expected):
    """A started recovery only reads an existing consumed intent under its lock."""
    require(expected["root"] == "/mnt" and expected.get("system") and expected.get("revision"),
            "Completed-installation recovery requires the exact mounted original release")
    directory = Path("/run/homelab-provision")
    private_runtime_file(directory, directory=True)
    path = directory / "lock"
    before = private_runtime_file(path)
    lock = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(lock)
        require((opened.st_dev, opened.st_ino) == (before.st_dev, before.st_ino), "Provisioning lock changed while opening")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        consumed, device = verify_consumed_intent(directory, expected["descriptor"], expected["revision"])
        root = Path("/mnt")
        require_quiescent_installation(root, device)
        yield
        require_quiescent_installation(root, device)
        require(verify_consumed_intent(directory, expected["descriptor"], expected["revision"]) == (consumed, device),
                "Consumed installation intent changed during mounted verification")
    finally:
        os.close(lock)


def observe_root(expected):
    require(os.geteuid() == 0, "Installed observation requires noninteractive root authority")
    descriptor, manifest = expected["descriptor"], expected["manifest"]
    prefix = expected["root"]
    require(prefix in ("/", "/mnt"), "Unexpected inspection root")
    root = Path(prefix)
    role = descriptor["role"]
    require(role in ("builder", "app"), "Unexpected installed role")
    domain = Path("/sys/class/dmi/id/product_uuid").read_text().strip().lower()
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    require(domain == descriptor["domain_uuid"] and socket.gethostname() == (role if prefix == "/" else "homelab-installer"),
            "Installed observation reached a different domain or hostname")
    if prefix == "/mnt":
        require(boot == descriptor["boot_id"], "Installer rebooted during installation")
    elif expected.get("system"):
        require(boot != descriptor["boot_id"], "Initial installed boot did not leave the installer")
    peer = network_identity(descriptor, expected["gateway"])
    disk = inspect_root_disk(descriptor, prefix, expected.get("backup_disk"))
    check_permissions(root)
    system = rooted_store_path(root, "/nix/var/nix/profiles/system")
    if expected.get("system"):
        require(system == expected["system"], "Installed system profile differs from the exact initial closure")
    if prefix == "/":
        require(rooted_store_path(root, "/run/current-system") == system, "Current system and bootable profile differ")
        if expected.get("system"):
            require(rooted_store_path(root, "/run/booted-system") == system, "Initial boot used a different generation")
    release = json.loads(in_root(root, system + "/etc/homelab-release.json").read_text())
    require(release.get("schema_version") == 1 and release.get("target") == "lab" and release.get("role") == role
            and release.get("enrollment_id") == manifest["enrollment_id"]
            and re.fullmatch(r"[0-9a-f]{40}", release.get("revision", "")), "Installed public release identity differs")
    if expected.get("revision"):
        require(release["revision"] == expected["revision"], "Initial installed revision differs")
    public = command("ssh-keygen", "-y", "-P", "", "-f", str(root / "etc/ssh/ssh_host_ed25519_key")).split()
    require(" ".join(public[:2]) == manifest["ssh"][role + "_host"], "Installed permanent SSH key differs")
    age = command("chroot", prefix, system + "/sw/bin/age-keygen", "-y", "/var/lib/sops-nix/key.txt")
    require(age == manifest["age"][role], "Installed age recipient differs")
    boot_entry = verify_boot_entry(root, system)
    if prefix == "/":
        command("systemctl", "is-active", "homelab-enrolled-identity.service", "sshd.service")
        verify_installed_ssh_policy(system, role, expected)
    return dict(schema_version=1, role=role, domain_uuid=domain, boot_id=boot, system=system,
                revision=release["revision"], disk=disk, mac=peer[1], ipv4=peer[2],
                host_key_verified=True, age_recipient_verified=True, permissions_verified=True,
                bootloader_verified=True, boot_entry=boot_entry, root=prefix)


def observe(expected):
    with completed_installation(expected) if expected.get("recover_started") else nullcontext():
        result = observe_root(expected)
    if expected.get("recover_started"):
        result.update(consumed_intent_verified=True, installation_quiescent=True)
    return result


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2 and len(sys.argv[1]) < 16384, "Expected one bounded public observation request")
        print(json.dumps(observe(json.loads(sys.argv[1])), sort_keys=True))
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print("Installed-system observation failed; private output withheld.", file=sys.stderr)
        sys.exit(1)
