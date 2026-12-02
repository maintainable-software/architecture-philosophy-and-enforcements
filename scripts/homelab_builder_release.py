"""Receive public Git bundles as build; expose the builder-owned release contract."""

from contextlib import contextmanager
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import subprocess
import sys
import tempfile


RELEASES = Path("/var/lib/homelab/releases")
PUBLIC_FILES = ("identity.json", "builder.sops.json", "app.sops.json")
NAMESPACES = ("mnt", "pid", "net", "ipc", "uts")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def environment():
    account = pwd.getpwuid(os.geteuid())
    return dict(PATH="/run/current-system/sw/bin:/run/wrappers/bin", HOME=account.pw_dir,
                USER=account.pw_name, LOGNAME=account.pw_name, LC_ALL="C", NIX_REMOTE="daemon",
                NIX_USER_CONF_FILES="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0")


def command(*args, cwd=None):
    result = subprocess.run([str(arg) for arg in args], cwd=cwd, env=environment(),
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    require(result.returncode == 0, f"{args[0]} failed: {result.stderr.decode(errors='replace')[-2048:]}")
    return result.stdout.decode().strip()


def git(repository, *args):
    return command("git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                   "-c", "core.autocrlf=false", "-C", repository, *args)


def digest(path):
    require(path.is_file() and not path.is_symlink(), "Release input must be a regular file")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_record(path, value):
    require(not path.exists() and not path.is_symlink(), "Evidence already exists; preserve it")
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def request_identity(expected):
    require(re.fullmatch(r"[0-9a-f]{40}", expected["revision"]), "Use a full Git commit")
    require(re.fullmatch(r"run-[A-Za-z0-9]{10}", expected["operation_id"]), "Invalid operation ID")
    require(set(expected["public_sha256"]) == set(PUBLIC_FILES), "Incomplete public enrollment")
    hashes = [expected["lock_sha256"], expected["inventory_sha256"], *expected["public_sha256"].values()]
    require(all(re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes), "Invalid release digest")


def namespaces():
    return {name: os.readlink("/proc/self/ns/" + name) for name in NAMESPACES}


def builder_root(expected):
    mount = json.loads(command("findmnt", "--json", "--mountpoint", "/", "--output",
                              "TARGET,SOURCE,FSTYPE,UUID"))["filesystems"]
    require(len(mount) == 1 and mount[0]["fstype"] == "ext4" and mount[0].get("uuid"),
            "Builder root is not its installed native filesystem")
    devices = json.loads(command("lsblk", "--json", "--tree", "--bytes", "--paths", "--output",
                                "PATH,TYPE,SERIAL,SIZE,PARTLABEL,UUID"))["blockdevices"]
    roots = [device for device in devices if device.get("type") == "disk"
             and device.get("serial") == expected["root_serial"]]
    require(len(roots) == 1 and roots[0].get("size") == expected["root_bytes"], "Builder root disk changed")
    partitions = [part for part in roots[0].get("children", [])
                  if part.get("partlabel") == "homelab-builder-root"]
    require(len(partitions) == 1 and partitions[0].get("uuid") == mount[0]["uuid"]
            and Path(partitions[0]["path"]).resolve() == Path(mount[0]["source"]).resolve(),
            "Builder root mount does not use its enrolled disk")
    return mount, roots[0]


def builder_identity(expected):
    """Only public installed-OS/sysfs facts; never open a key or a block device."""
    request_identity(expected)
    account = pwd.getpwuid(os.geteuid())
    require(account.pw_name == "build" and os.geteuid() != 0 and os.getgid() == account.pw_gid,
            "Release work must run as the ordinary build account")
    groups = {grp.getgrgid(gid).gr_name for gid in os.getgroups()}
    require("wheel" not in groups and "homelab-releases" in groups, "Unexpected build account authority")
    require(os.uname().machine == "x86_64" and socket.gethostname() == "builder", "Unexpected installed builder host")
    release = json.loads(Path("/etc/homelab-release.json").read_text())
    require(release.get("role") == "builder" and release.get("target") == "lab"
            and release.get("enrollment_id") == expected["enrollment_id"], "Wrong installed builder identity")
    require(Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text().strip() == expected["host_key"],
            "Installed public host identity differs from enrollment")
    mount, root = builder_root(expected)
    require(RELEASES.is_dir() and RELEASES.resolve() == RELEASES
            and RELEASES.stat().st_uid == os.geteuid()
            and not RELEASES.stat().st_mode & 0o022, "Unsafe builder release directory")
    release_mount = json.loads(command("findmnt", "--json", "--target", RELEASES,
                                      "--output", "TARGET,SOURCE,FSTYPE,UUID"))["filesystems"]
    require(release_mount == mount, "Release checkout must live on the builder's own root filesystem")
    require(not os.access("/nix/var/nix/db/db.sqlite", os.W_OK), "Build account can write the Nix database")
    return dict(uid=os.geteuid(), gid=os.getgid(), user=account.pw_name, groups=sorted(groups),
                boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                namespaces=namespaces(), installed_release=release,
                root_disk=dict(serial=root["serial"], logical_bytes=root["size"],
                               uuid=mount[0]["uuid"], mount=mount[0]),
                current_system=str(Path("/run/current-system").resolve()))


@contextmanager
def builder_lock():
    descriptor = os.open(RELEASES / ".operation.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o640)
    try:
        info = os.fstat(descriptor)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1,
                "Unsafe builder operation lock")
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield descriptor
    finally:
        os.close(descriptor)


def verify_release(path, expected):
    require(path.is_dir() and path.resolve() == path and path.stat().st_uid == os.geteuid(),
            "Release path is not a builder-owned directory")
    repository = path / "repository"
    require(repository.is_dir() and repository.resolve() == repository
            and (repository / ".git").is_dir() and not (repository / ".git").is_symlink(),
            "Release must contain an independent Git checkout")
    require(git(repository, "rev-parse", "HEAD") == expected["revision"], "Release commit differs")
    require(not git(repository, "status", "--porcelain", "--untracked-files=all", "--ignored"),
            "Builder release checkout changed; preserve it for inspection")
    require(not git(repository, "remote") and not (repository / ".git/objects/info/alternates").exists()
            and not (repository / ".git/shallow").exists(), "Release depends on an external Git repository")
    require(digest(repository / "flake.lock") == expected["lock_sha256"], "Release lockfile differs")
    require(digest(repository / "infra/lab/installers.json") == expected["inventory_sha256"], "Release inventory differs")
    for name in PUBLIC_FILES:
        require(digest(repository / "infra/targets/lab/enrollment" / name) == expected["public_sha256"][name],
                "Release public enrollment differs")
    manifest = json.loads((repository / "infra/targets/lab/enrollment/identity.json").read_text())
    require(manifest.get("enrollment_id") == expected["enrollment_id"], "Release belongs to another enrollment")
    return repository


def receive(expected):
    os.umask(0o027)
    observed = builder_identity(expected)
    require(re.fullmatch(r"[0-9a-f]{64}", expected["bundle_sha256"]), "Invalid bundle digest")
    require(0 < expected["bundle_bytes"] <= 256 * 1024**2, "Public bundle exceeds the transfer bound")
    with builder_lock():
        staging = Path(tempfile.mkdtemp(prefix=".incoming-" + expected["operation_id"] + "-", dir=RELEASES))
        os.chown(staging, -1, grp.getgrnam("homelab-releases").gr_gid)
        staging.chmod(0o2750)
        bundle = staging / "source.bundle"
        remaining = expected["bundle_bytes"]
        with bundle.open("xb") as stream:
            while remaining:
                block = sys.stdin.buffer.read(min(1024**2, remaining))
                require(block, "Truncated public bundle")
                stream.write(block)
                remaining -= len(block)
            require(not sys.stdin.buffer.read(1), "Trailing data after public bundle")
            stream.flush()
            os.fsync(stream.fileno())
        require(digest(bundle) == expected["bundle_sha256"], "Transferred bundle digest differs")
        repository = staging / "repository"
        command("git", "-c", "init.templateDir=", "init", "--initial-branch=nixos-project-setup", repository)
        git(repository, "bundle", "verify", bundle)
        require(git(repository, "bundle", "list-heads", bundle) ==
                expected["revision"] + " refs/heads/nixos-project-setup", "Bundle advertises an unexpected commit")
        git(repository, "fetch", "--no-tags", str(bundle), "refs/heads/nixos-project-setup")
        git(repository, "checkout", "-B", "nixos-project-setup", expected["revision"])
        verify_release(staging, expected)
        destination = RELEASES / expected["revision"]
        if destination.exists() or destination.is_symlink():
            verify_release(destination, expected)
            # Only this invocation's verified public temporary tree is disposable.
            import shutil
            shutil.rmtree(staging)
            reused = True
        else:
            write_record(staging / "source.json", dict(schema_version=1, **expected, builder=observed))
            staging.rename(destination)
            reused = False
        return dict(schema_version=1, operation_id=expected["operation_id"], revision=expected["revision"],
                    lock_sha256=expected["lock_sha256"], public_sha256=expected["public_sha256"],
                    inventory_sha256=expected["inventory_sha256"],
                    repository=str(destination / "repository"), reused=reused, builder=observed)


if __name__ == "__main__":
    try:
        print(json.dumps(receive(json.loads(sys.argv[1]))))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"Builder release refused: {error}", file=sys.stderr)
        raise SystemExit(1)
