"""Pinned app-side resolution of the installed sudo-authorized activation helper."""

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


INSTALLED = Path('/run/current-system/sw/bin/homelab-activate')
SUDO = '/run/wrappers/bin/sudo'
HELPER = re.compile(r'/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-homelab-activate/bin/homelab-activate')
SYSTEM = re.compile(r'/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-nixos-system-app-[A-Za-z0-9.+_-]+')


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def installed_helper():
    # Resolve only the installed system's fixed entrypoint. A candidate helper
    # can have a different store path before its sudo policy has been activated.
    for path in (INSTALLED, *INSTALLED.parents):
        info = path.lstat()
        require(info.st_uid == 0 and (stat.S_ISLNK(info.st_mode)
                or (stat.S_ISDIR(info.st_mode) if path != INSTALLED else stat.S_ISREG(info.st_mode))
                and not info.st_mode & 0o022), 'Unsafe installed activation reference')
    executable = INSTALLED.resolve(strict=True)
    require(HELPER.fullmatch(str(executable)), 'Installed activation helper is not a canonical store helper')
    for path in (executable, executable.parent, executable.parent.parent):
        info = path.lstat()
        require(path.resolve(strict=True) == path and info.st_uid == 0 and not info.st_mode & 0o222
                and (stat.S_ISREG(info.st_mode) if path == executable else stat.S_ISDIR(info.st_mode)),
                'Installed activation helper is not immutable root-owned code')
    require(os.access(executable, os.X_OK), 'Installed activation helper is not executable')
    return str(executable)


def activate(action, system, revision):
    require(action in ('switch', 'reboot') and SYSTEM.fullmatch(system)
            and re.fullmatch(r'[0-9a-f]{40}', revision), 'Expected an exact OS activation request')
    executable = installed_helper()
    arguments = [executable, action, system, revision]
    policy = subprocess.run([SUDO, '-n', '-l', '--', *arguments], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=30)
    print(json.dumps(dict(stage='sudo-policy', action=action, helper=executable,
                          returncode=policy.returncode)), flush=True)
    require(policy.returncode == 0, 'Installed canonical helper is not permitted by sudo')
    os.execv(SUDO, [SUDO, '-n', '--', *arguments])


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 4, 'Expected one bounded activation request')
        activate(*sys.argv[1:])
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        # No environment, credential, SSH options or arbitrary path contents.
        reason = str(error) if isinstance(error, RuntimeError) else type(error).__name__
        print('Installed activation request failed: ' + reason, file=sys.stderr)
        raise SystemExit(1)
