#!@python@ -I
"""Root-owned app activation; only exact store closures and full release revisions.

Usage: sudo -n homelab-activate {switch,reboot} SYSTEM FULL_REVISION
The deploy account already has administrative Nix-import trust. This helper
keeps profile changes and reboot requests tied to an explicit enrolled release.
It does not build, copy source, fetch credentials, or repair failed activation.
"""

import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


ENROLLMENT = "@enrollment@"
NIX_ENV = "@nix-env@"
SYSTEMCTL = "@systemctl@"
STORE_SYSTEM = re.compile(r"/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-nixos-system-app-[A-Za-z0-9.+_-]+")
ENVIRONMENT = {"PATH": "/run/current-system/sw/bin", "HOME": "/root", "USER": "root", "LOGNAME": "root", "LC_ALL": "C"}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def release_identity(system, revision=None):
    path = Path(system) / "etc/homelab-release.json"
    require(str(path.resolve()).startswith("/nix/store/"), "Release marker is outside the store")
    data = path.read_bytes()
    require(len(data) <= 8192, "Release marker is too large")
    marker = json.loads(data)
    require(marker.get("schema_version") == 1 and marker.get("target") == "lab"
            and marker.get("role") == "app" and marker.get("enrollment_id") == ENROLLMENT,
            "System belongs to a different role or enrollment")
    if revision is not None:
        require(marker.get("revision") == revision, "System does not contain the requested release revision")
    return marker


def activate(action, system, revision):
    require(os.geteuid() == 0, "Root is required")
    require(action in ("switch", "reboot"), "Expected switch or reboot")
    require(re.fullmatch(r"[0-9a-f]{40}", revision), "Expected a full Git release revision")
    require(STORE_SYSTEM.fullmatch(system) and str(Path(system).resolve()) == system,
            "Expected a canonical app system toplevel in the Nix store")
    info = Path(system).stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
            "System toplevel must be root-owned and immutable to other users")
    release_identity(system, revision)
    release_identity("/run/current-system")
    executable = Path(system) / "bin/switch-to-configuration"
    require(executable.is_file() and os.access(executable, os.X_OK), "Missing NixOS activation executable")

    lock = os.open("/run/lock/homelab-activate.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(lock)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_nlink == 1, "Unsafe activation lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "switch":
            subprocess.run([NIX_ENV, "--profile", "/nix/var/nix/profiles/system", "--set", system],
                           check=True, env=ENVIRONMENT)
            subprocess.run([str(executable), "switch"], check=True, env=ENVIRONMENT)
        require(str(Path("/run/current-system").resolve()) == system,
                "Active system differs from the requested toplevel")
        require(str(Path("/nix/var/nix/profiles/system").resolve()) == system,
                "Boot profile differs from the requested toplevel")
        release_identity("/run/current-system", revision)
        if action == "reboot":
            subprocess.run([SYSTEMCTL, "reboot"], check=True, env=ENVIRONMENT)
    finally:
        os.close(lock)


def main():
    if len(sys.argv) != 4:
        print("Usage: homelab-activate {switch,reboot} SYSTEM FULL_REVISION", file=sys.stderr)
        return 2
    try:
        activate(*sys.argv[1:])
        return 0
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        print("Homelab activation refused or failed: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
