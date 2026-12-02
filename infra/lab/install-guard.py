#!@python@ -I
"""One enrolled installer boot may partition its one exactly blank root disk.

The immutable public descriptor is supplied by lib.mkGuardedDisko. All checks
run before the complete pinned disko executable, including its destroy phase.
No device argument, environment override, retry, repair or reset is supported.
The parent transport must obtain boot/key/network facts from the trusted local
console and preserve SSH pinning throughout upload and execution.
"""

from contextlib import contextmanager
import base64
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import subprocess
import sys
import uuid


DESCRIPTOR = "@descriptor@"
ENROLLMENT = "@enrollment@"
INVENTORY = "@inventory@"
REVISION = "@revision@"
RAW_DISKO = "@raw-disko@"
IP = "@ip@"
LSBLK = "@lsblk@"
WIPEFS = "@wipefs@"
UDEVADM = "@udevadm@"
INTENT_DIRECTORY = Path("/run/homelab-provision")
ENVIRONMENT = {"PATH": "/run/current-system/sw/bin", "HOME": "/root", "LC_ALL": "C"}
FIELDS = {"schema_version", "target", "role", "enrollment_id", "allocation_id", "serial",
          "logical_bytes", "domain_uuid", "boot_id", "hostname", "mac", "ipv4", "ssh_host_key"}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate JSON field")
        result[key] = value
    return result


def read_json(path):
    data = Path(path).read_bytes()
    require(len(data) <= 32768, "Public descriptor or inventory exceeds its size bound")
    return json.loads(data, object_pairs_hook=unique_fields)


def public_key(value):
    require(isinstance(value, str), "Invalid public host key")
    fields = value.split()
    require(len(fields) == 2 and fields[0] == "ssh-ed25519", "Invalid public host key")
    blob = base64.b64decode(fields[1], validate=True)
    require(len(blob) == 51 and blob[:19] == b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20",
            "Invalid Ed25519 public key encoding")
    return " ".join(fields)


def canonical_uuid(value):
    require(isinstance(value, str), "Invalid UUID")
    parsed = uuid.UUID(value)
    require(str(parsed) == value and parsed.version == 4, "Expected a canonical version-4 UUID")
    return parsed


def validate_descriptor(descriptor, enrollment, inventory):
    require(type(descriptor) is dict and set(descriptor) == FIELDS, "Unexpected public descriptor fields")
    require(type(descriptor["schema_version"]) is int and descriptor["schema_version"] == 1
            and descriptor["target"] == "lab" and descriptor["role"] in ("builder", "app"),
            "Invalid target or role")
    require(enrollment["schema_version"] == 1 and enrollment["target"] == "lab"
            and descriptor["enrollment_id"] == enrollment["enrollment_id"], "Enrollment mismatch")
    for field in ("enrollment_id", "domain_uuid", "boot_id"):
        canonical_uuid(descriptor[field])
    allocation = canonical_uuid(descriptor["allocation_id"])
    role = descriptor["role"]
    require(descriptor["serial"] == {"builder": "hbr-", "app": "hap-"}[role] + allocation.hex[:16],
            "Disk serial does not match the enrolled role/allocation")
    require(type(descriptor["logical_bytes"]) is int
            and descriptor["logical_bytes"] == {"builder": 80, "app": 32}[role] * 1024**3,
            "Unexpected enrolled root capacity")
    require(descriptor["hostname"] == "homelab-installer", "Expected the live installer hostname")
    require(descriptor["ipv4"] == inventory["guests"][role]["ipv4"], "Unexpected role address")
    require(isinstance(descriptor["mac"], str)
            and re.fullmatch(r"52:54:00:(?:[0-9a-f]{2}:){2}[0-9a-f]{2}", descriptor["mac"]),
            "Unexpected enrolled MAC address")
    require(public_key(descriptor["ssh_host_key"]) == descriptor["ssh_host_key"]
            and descriptor["ssh_host_key"] not in (enrollment["ssh"]["builder_host"], enrollment["ssh"]["app_host"]),
            "The descriptor must pin this installer's temporary public host key")


def command_json(*arguments):
    result = subprocess.run(arguments, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=ENVIRONMENT, timeout=30)
    require(len(result.stdout) <= 1024**2, "Inspection exceeded its output bound")
    return json.loads(result.stdout, object_pairs_hook=unique_fields)


def verify_boot_identity(descriptor):
    require(socket.gethostname() == descriptor["hostname"], "Live hostname does not match the installer")
    require(Path("/sys/class/dmi/id/product_uuid").read_text().strip().lower() == descriptor["domain_uuid"],
            "Live DMI domain identity changed")
    require(Path("/proc/sys/kernel/random/boot_id").read_text().strip() == descriptor["boot_id"],
            "Installer rebooted; this descriptor is no longer valid")
    fields = Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text().split()
    require(public_key(" ".join(fields[:2])) == descriptor["ssh_host_key"], "Installer SSH host key changed")
    candidates = []
    for link in command_json(IP, "-json", "-4", "address", "show", "up", "scope", "global"):
        if link.get("ifname") == "lo":
            continue
        require((Path("/sys/class/net") / link["ifname"] / "device/driver").resolve().name == "virtio_net",
                "Unexpected active network device")
        for address in link.get("addr_info", []):
            if address.get("family") == "inet" and address.get("scope") == "global":
                candidates.append((link.get("address"), address.get("local")))
    require(candidates == [(descriptor["mac"], descriptor["ipv4"])], "Installer MAC/address is ambiguous or changed")


def select_whole_disk(data, descriptor):
    devices = data["blockdevices"]
    require(all(device.get("type") in ("disk", "rom", "loop") for device in devices),
            "Unexpected block device topology")
    roots = [device for device in devices if device.get("type") == "disk"]
    require(len(roots) == 1, "Expected exactly one whole root disk; detach backups and other disks")
    disk = roots[0]
    require(disk.get("serial") == descriptor["serial"] and disk.get("size") == descriptor["logical_bytes"],
            "Whole disk serial or capacity does not match enrollment")
    require(disk.get("ro") is False and not disk.get("children")
            and not disk.get("fstype") and not disk.get("pttype")
            and not any(disk.get("mountpoints") or []),
            "Root disk must be writable, unpartitioned, unsigned and unmounted")
    return disk


def inspect_disk(descriptor):
    subprocess.run([UDEVADM, "settle", "--timeout=10"], check=True, env=ENVIRONMENT,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    disk = select_whole_disk(command_json(LSBLK, "--json", "--bytes", "--paths", "--output",
                                         "NAME,PATH,SERIAL,SIZE,TYPE,RO,FSTYPE,PTTYPE,MOUNTPOINTS,MAJ:MIN"), descriptor)
    selected = Path("/dev/disk/by-id/virtio-" + descriptor["serial"])
    require(selected.is_symlink(), "Enrolled virtio by-id link is missing")
    actual = selected.resolve(strict=True)
    require(str(actual) == disk["path"] and str(actual).startswith("/dev/"), "By-id link selects a different device")
    info = actual.lstat()
    require(stat.S_ISBLK(info.st_mode), "Enrolled root is not a block device")
    device_id = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
    require(device_id == disk["maj:min"], "Block device identity changed during inspection")
    sysfs = Path("/sys/dev/block") / device_id
    require(not (sysfs / "partition").exists(), "Enrolled device is a partition")
    require((sysfs / "device/driver").resolve().name == "virtio_blk", "Expected the enrolled virtio block device")
    require((sysfs / "serial").read_text().strip() == descriptor["serial"], "Kernel serial differs from enrollment")
    require(int((sysfs / "size").read_text()) * 512 == descriptor["logical_bytes"]
            and (sysfs / "ro").read_text().strip() == "0", "Kernel size/read-only state differs from enrollment")
    require(not list((sysfs / "holders").iterdir()) and not list((sysfs / "slaves").iterdir()),
            "Root disk has active holders or underlying devices")
    mounts = [line.split() for line in Path("/proc/self/mountinfo").read_text().splitlines()]
    require(all(fields[2] != device_id for fields in mounts), "Root disk is mounted")
    require(all(fields[4] != "/mnt" and not fields[4].startswith("/mnt/") for fields in mounts),
            "The installation mount tree is already in use")
    mount_root = Path("/mnt")
    require(not mount_root.is_symlink() and (not mount_root.exists()
            or (mount_root.is_dir() and not any(mount_root.iterdir()))),
            "The installation mount tree contains unexpected files")
    require(len(Path("/proc/swaps").read_text().splitlines()) == 1, "Active swap must be removed before installation")
    require(not command_json(WIPEFS, "--no-act", "--json", str(actual))["signatures"], "Disk signatures were found")
    return dict(path=str(actual), by_id=str(selected), device_id=device_id, inode=info.st_ino,
                rdev=info.st_rdev, serial=descriptor["serial"], logical_bytes=descriptor["logical_bytes"])


def verify_open_device(descriptor_fd, observed):
    info = os.fstat(descriptor_fd)
    require(stat.S_ISBLK(info.st_mode) and info.st_rdev == observed["rdev"] and info.st_ino == observed["inode"],
            "Open disk identity differs from the enrolled by-id device")
    size = struct.unpack("=Q", fcntl.ioctl(descriptor_fd, 0x80081272, bytes(8)))[0]  # BLKGETSIZE64
    readonly = struct.unpack("=i", fcntl.ioctl(descriptor_fd, 0x125e, bytes(4)))[0]  # BLKROGET
    require(size == observed["logical_bytes"] and readonly == 0, "Open disk capacity/read-only state changed")


def verify_zero_contents(descriptor_fd, logical_bytes):
    """Compare every byte, including the final partial chunk, with bounded memory."""
    remaining = logical_bytes
    zero = bytes(8 * 1024 * 1024)
    os.lseek(descriptor_fd, 0, os.SEEK_SET)
    while remaining:
        data = os.read(descriptor_fd, min(remaining, len(zero)))
        require(data, "Disk ended before its enrolled logical capacity")
        require(data == zero[:len(data)], "Disk contains nonzero data; existing or partial installations are never erased")
        remaining -= len(data)
    require(os.read(descriptor_fd, 1) == b"", "Disk extends beyond its enrolled logical capacity")


@contextmanager
def provisioning_lock():
    try:
        INTENT_DIRECTORY.mkdir(mode=0o700)
    except FileExistsError:
        pass
    info = INTENT_DIRECTORY.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o700,
            "Unsafe provisioning state directory")
    lock = os.open(INTENT_DIRECTORY / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(lock)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600, "Unsafe provisioning lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not os.path.lexists(INTENT_DIRECTORY / "intent.json"),
                "This installer boot has a consumed provisioning intent; preserve and reconcile it")
        yield lock
    finally:
        os.close(lock)


def consume_intent(directory, descriptor, observed):
    intent = dict(schema_version=1, phase="destructive-execution-authorized", revision=REVISION,
                  descriptor=descriptor, observed_disk=observed)
    descriptor_fd = os.open(directory / "intent.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor_fd, "w") as stream:
        json.dump(intent, stream, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def provision(descriptor):
    require(os.geteuid() == 0, "Root is required")
    require(re.fullmatch(r"[0-9a-f]{40}", REVISION), "Provisioning requires a clean full release revision")
    validate_descriptor(descriptor, read_json(ENROLLMENT), read_json(INVENTORY))
    with provisioning_lock() as lock:
        verify_boot_identity(descriptor)
        before = inspect_disk(descriptor)
        disk_fd = os.open(before["path"], os.O_RDONLY | os.O_NOFOLLOW)
        try:
            verify_open_device(disk_fd, before)
            verify_zero_contents(disk_fd, descriptor["logical_bytes"])
            verify_boot_identity(descriptor)
            require(inspect_disk(descriptor) == before, "Disk identity or topology changed during the complete zero scan")
            verify_open_device(disk_fd, before)
            consume_intent(INTENT_DIRECTORY, descriptor, before)
            # Keep both the lock and observed device alive through disko. An
            # interrupted/failed script leaves the exclusive intent consumed.
            os.set_inheritable(lock, True)
            os.set_inheritable(disk_fd, True)
            os.execve(RAW_DISKO, [RAW_DISKO, "--yes-wipe-all-disks"], ENVIRONMENT)
        finally:
            os.close(disk_fd)


def main():
    if len(sys.argv) != 1:
        print("This enrolled one-time disko executable accepts no arguments.", file=sys.stderr)
        return 2
    try:
        provision(read_json(DESCRIPTOR))
        return 0
    except RuntimeError as error:
        print("Guarded installation refused: " + str(error), file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        # No inspection transcript, descriptor content or private input is
        # printed. Detailed public observations belong to the transport report.
        print("Guarded installation refused or failed; no automatic retry is permitted.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
