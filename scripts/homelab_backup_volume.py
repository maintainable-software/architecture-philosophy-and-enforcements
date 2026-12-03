"""Guard the builder's dedicated backup volume and SFTP chroot."""

import argparse
import fcntl
import grp
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys


STATE = Path("/var/lib/homelab/backup")
MOUNT = Path("/srv/homelab-backups")
REPOSITORY = MOUNT / "repository"
FORMAT_INTENT = STATE / "format-intent"
FORMAT_DONE = STATE / "format-done"
LABEL = "homelab-backup"
LISTENER = "homelab-backup-sftp.service"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(*command, statuses=(0,), **kwargs):
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, **kwargs)
    require(result.returncode in statuses,
            f"{command[0]} exited {result.returncode}: {result.stderr.strip()}")
    return result


def file_identity(path, kind, uid, mode):
    info = path.lstat()
    require(kind(info.st_mode) and info.st_uid == uid and stat.S_IMODE(info.st_mode) == mode,
            f"Wrong owner, type or permission on {path}")
    return info


def enrollment():
    file_identity(STATE, stat.S_ISDIR, 0, 0o700)
    path = STATE / "volume.json"
    identity = file_identity(path, stat.S_ISREG, 0, 0o600)
    require(identity.st_nlink == 1 and identity.st_size <= 4096, "Unsafe backup volume enrollment file")
    value = json.loads(path.read_text())
    require(isinstance(value, dict) and set(value) == {"serial", "size_bytes", "filesystem_uuid"},
            "Expected volume serial, size_bytes and filesystem_uuid")
    require(isinstance(value["serial"], str) and re.fullmatch(r"[A-Za-z0-9_-]{1,20}", value["serial"])
            and type(value["size_bytes"]) is int and value["size_bytes"] > 0 and value["size_bytes"] % 512 == 0
            and isinstance(value["filesystem_uuid"], str)
            and re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", value["filesystem_uuid"])
            and value["filesystem_uuid"] != "00000000-0000-0000-0000-000000000000",
            "Invalid backup volume enrollment")
    return value


def mounted_at(path):
    result = run("findmnt", "--kernel", "--json", "--mountpoint", str(path),
                 "--output", "TARGET,MAJ:MIN,FSTYPE,FSROOT,OPTIONS", statuses=(0, 1))
    if result.returncode == 1:
        require(result.stderr == "", result.stderr.strip())
        return []
    return json.loads(result.stdout)["filesystems"]


def device_identity(expected):
    listing = run("lsblk", "--json", "--bytes", "--tree", "--output", "PATH,TYPE,SERIAL,SIZE,MAJ:MIN,MOUNTPOINTS")
    matches = [device for device in json.loads(listing.stdout)["blockdevices"] if device["serial"] == expected["serial"]]
    require(len(matches) == 1, "Expected one whole device with the enrolled backup serial")
    device = matches[0]
    require(re.fullmatch(r"/dev/vd[a-z]+", device["path"] or "") and device["type"] == "disk"
            and device["size"] == expected["size_bytes"] and not device.get("children"),
            "Backup volume is not an unpartitioned whole virtio disk of the enrolled size")
    path = Path(device["path"])
    info = path.lstat()
    require(stat.S_ISBLK(info.st_mode)
            and f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}" == device["maj:min"]
            and Path(f"/sys/class/block/{path.name}/device/driver").resolve(strict=True).name == "virtio_blk",
            "Backup volume block device identity changed")
    return device


def filesystem_identity(expected, device):
    fields = run("blkid", "--probe", "--output", "export", device["path"]).stdout.splitlines()
    labels = dict(line.split("=", 1) for line in fields)
    require(labels.get("TYPE") == "ext4" and labels.get("UUID") == expected["filesystem_uuid"]
            and labels.get("LABEL") == LABEL and "PTTYPE" not in labels,
            "Backup disk filesystem does not match the enrolled ext4 UUID and label")


def format_state(expected):
    for path in (FORMAT_INTENT, FORMAT_DONE):
        if path.exists() or path.is_symlink():
            file_identity(path, stat.S_ISREG, 0, 0o600)
            require(json.loads(path.read_text()) == expected, "Backup volume enrollment differs from the format journal")
    require(not FORMAT_DONE.exists() or FORMAT_INTENT.exists(), "Backup volume format journal is incomplete")
    return FORMAT_INTENT.exists(), FORMAT_DONE.exists()


def save_format_state(path, expected):
    with path.open("x", encoding="utf-8") as file:
        file.write(json.dumps(expected, sort_keys=True) + "\n")
        file.flush()
        os.fsync(file.fileno())
    descriptor = os.open(STATE, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def format_volume(expected):
    intent, done = format_state(expected)
    if done:
        filesystem_identity(expected, device_identity(expected))
        return
    require(not intent and not mounted_at(MOUNT), "Backup volume format already attempted or target is mounted")
    device = device_identity(expected)
    require(not any(device["mountpoints"] or []), "Backup volume is in use")
    path = device["path"]
    signatures = json.loads(run("wipefs", "--no-act", "--json", path).stdout)["signatures"]
    require(not signatures, "Backup volume already has signatures")
    # Exclusively open the block device while verifying all bytes. A signature
    # scan alone would miss data written by an interrupted initial format.
    descriptor = os.open(path, os.O_RDONLY | os.O_EXCL | os.O_NOFOLLOW)
    try:
        opened = os.fstat(descriptor)
        require(f"{os.major(opened.st_rdev)}:{os.minor(opened.st_rdev)}" == device["maj:min"],
                "Backup block device changed before blank verification")
        result = run("cmp", "--silent", f"--bytes={expected['size_bytes']}", f"/proc/self/fd/{descriptor}",
                     "/dev/zero", statuses=(0, 1), pass_fds=(descriptor,))
        require(result.returncode == 0, "Backup volume is not entirely blank")
        require(device_identity(expected) == device, "Backup block device changed during blank verification")
        save_format_state(FORMAT_INTENT, expected)
    finally:
        os.close(descriptor)
    run("mkfs.ext4", "-F", "-L", LABEL, "-U", expected["filesystem_uuid"],
        "-E", "lazy_itable_init=0,lazy_journal_init=0", path)
    run("blockdev", "--flushbufs", path)
    run("e2fsck", "-fn", path)
    filesystem_identity(expected, device_identity(expected))
    save_format_state(FORMAT_DONE, expected)


def guard_mount(expected):
    intent, done = format_state(expected)
    require(not intent or done, "Backup volume initialization was interrupted before verification")
    device = device_identity(expected)
    filesystem_identity(expected, device)
    mounts = mounted_at(MOUNT)
    require(len(mounts) == 1, "Expected the dedicated backup mount")
    mount = mounts[0]
    require(mount["target"] == str(MOUNT) and mount["maj:min"] == device["maj:min"]
            and mount["fstype"] == "ext4" and mount["fsroot"] == "/"
            and {"rw", "nosuid", "nodev", "noexec"} <= set(mount["options"].split(",")),
            "Backup mount does not match the enrolled filesystem root and mount options")
    info = file_identity(MOUNT, stat.S_ISDIR, 0, 0o755)
    require(MOUNT.resolve(strict=True) == MOUNT and REPOSITORY.parent == MOUNT,
            "Backup chroot is not at the expected location")
    return info


def guard_repository(expected, uid):
    mount_info = guard_mount(expected)
    info = file_identity(REPOSITORY, stat.S_ISDIR, uid, 0o700)
    require(info.st_dev == mount_info.st_dev and not mounted_at(REPOSITORY),
            "SFTP repository is not a directory on the enrolled volume")


def start(expected, uid, gid):
    if not mounted_at(MOUNT):
        intent, done = format_state(expected)
        require(not intent or done, "Backup volume initialization was interrupted before verification")
        device = device_identity(expected)
        filesystem_identity(expected, device)
        require(not any(device["mountpoints"] or []), "Backup volume is already mounted elsewhere")
        file_identity(MOUNT, stat.S_ISDIR, 0, 0o755)
        require(not any(MOUNT.iterdir()), "Unmounted backup chroot is not empty")
        run("systemd-mount", "--automount=no", "--type=ext4", "--description=Enrolled homelab backup volume",
            "--options=nosuid,nodev,noexec,x-systemd.device-bound", device["path"], str(MOUNT))
    matched_mount = guard_mount(expected)
    directory = os.open(MOUNT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        require(os.fstat(directory).st_dev == matched_mount.st_dev, "Backup mount changed during startup")
        try:
            os.mkdir(REPOSITORY.name, mode=0o700, dir_fd=directory)
        except FileExistsError:
            pass
        else:
            os.chown(REPOSITORY.name, uid, gid, dir_fd=directory, follow_symlinks=False)
    finally:
        os.close(directory)
    guard_repository(expected, uid)
    run("systemctl", "start", LISTENER)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--user", required=True)
    parser.add_argument("--authorized-key", required=True)
    parser.add_argument("action", choices=("format", "start", "guard", "authorized-key"))
    args = parser.parse_args()
    os.umask(0o077)
    try:
        account = pwd.getpwnam(args.user)
        group = grp.getgrnam(args.user)
        require(os.geteuid() == 0 and account.pw_uid > 0 and account.pw_gid == group.gr_gid > 0,
                "Backup volume guard requires root and a dedicated backup account")
        expected = enrollment()
        if args.action in ("format", "start"):
            with (STATE / "volume-lock").open("a+b") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if args.action == "format":
                    format_volume(expected)
                else:
                    start(expected, account.pw_uid, group.gr_gid)
        else:
            guard_repository(expected, account.pw_uid)
            if args.action == "authorized-key":
                print(f"restrict {args.authorized_key}")
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Homelab backup volume refused or failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
