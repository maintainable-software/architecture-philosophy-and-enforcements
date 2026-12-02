"""Read-only root observation sent over pinned SSH; emits public facts only.

Run with the guard's Python in the installer, or with sudo -n and the installed
system's Python. The input JSON is public. No key bytes or subprocess failure
output are included in diagnostics.
"""

from collections import deque
import json
import os
from pathlib import Path
import re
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


def check_permissions(root):
    expected = (("/", 0o755, True), ("/etc", 0o755, True), ("/etc/ssh", 0o755, True),
                ("/var", 0o755, True), ("/var/lib", 0o755, True), ("/var/lib/sops-nix", 0o700, True),
                ("/etc/ssh/ssh_host_ed25519_key", 0o600, False), ("/var/lib/sops-nix/key.txt", 0o600, False))
    for path, mode, directory in expected:
        location = root / path.lstrip("/")
        info = location.lstat()
        require(stat.S_IFMT(info.st_mode) == (stat.S_IFDIR if directory else stat.S_IFREG)
                and stat.S_IMODE(info.st_mode) == mode and info.st_uid == info.st_gid == 0
                and (directory or info.st_nlink == 1), "Installed root/key ownership or permissions differ")


def inspect_root_disk(descriptor, prefix):
    data = json.loads(command("lsblk", "--json", "--bytes", "--paths", "--output",
                              "NAME,PATH,SERIAL,SIZE,TYPE,FSTYPE,PARTLABEL,MOUNTPOINTS"))
    roots = [device for device in data["blockdevices"] if device.get("type") == "disk"]
    require(len(roots) == 1, "Expected one installed root disk; backup must remain detached")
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


def verify_ssh_policy(output, role):
    policy = {}
    for line in output.splitlines():
        fields = line.split(maxsplit=1)
        if fields:
            policy.setdefault(fields[0].lower(), []).append(fields[1].strip() if len(fields) == 2 else "")
    # sshd -T may repeat AllowUsers; no earlier user or scalar may be hidden by
    # a later line, including a differently cased directive name.
    users = {user for value in policy.get("allowusers", []) for user in value.split()}
    require(all(policy.get(name) == [value] for name, value in {
        "passwordauthentication": "no", "kbdinteractiveauthentication": "no", "permitrootlogin": "no",
        "pubkeyauthentication": "yes", "authenticationmethods": "publickey",
    }.items()) and users == ({"operator", "deploy"} if role == "app" else {"operator"}),
            "Installed SSH policy differs from enrolled administrative access")


def observe(expected):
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
    disk = inspect_root_disk(descriptor, prefix)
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
    require(in_root(root, "/boot/EFI/systemd/systemd-bootx64.efi").is_file()
            and any(in_root(root, "/boot/loader/entries").glob("nixos-generation-*.conf")),
            "Installed EFI bootloader or generation entry is absent")
    if prefix == "/":
        command("systemctl", "is-active", "homelab-enrolled-identity.service", "sshd.service")
        verify_ssh_policy(command("sshd", "-T"), role)
    return dict(schema_version=1, role=role, domain_uuid=domain, boot_id=boot, system=system,
                revision=release["revision"], disk=disk, mac=peer[1], ipv4=peer[2],
                host_key_verified=True, age_recipient_verified=True, permissions_verified=True,
                bootloader_verified=True, root=prefix)


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2 and len(sys.argv[1]) < 16384, "Expected one bounded public observation request")
        print(json.dumps(observe(json.loads(sys.argv[1])), sort_keys=True))
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print("Installed-system observation failed; private output withheld.", file=sys.stderr)
        sys.exit(1)
