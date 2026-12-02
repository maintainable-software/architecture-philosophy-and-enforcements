"""Unprivileged installed-app observation sent over permanently pinned deploy SSH."""

import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import subprocess
import sys


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def command(*args):
    account = pwd.getpwuid(os.geteuid())
    result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
                            env={'PATH': '/run/current-system/sw/bin', 'LC_ALL': 'C', 'HOME': account.pw_dir,
                                 'USER': account.pw_name, 'LOGNAME': account.pw_name,
                                 'NIX_REMOTE': 'daemon', 'NIX_USER_CONF_FILES': '/dev/null'})
    require(result.returncode == 0 and len(result.stdout) < 1024**2, 'Public app observation failed')
    return result.stdout.decode().strip()


def marker(value, create):
    require(re.fullmatch(r'[0-9a-f]{32}', value), 'Invalid app marker intent')
    account = pwd.getpwuid(os.geteuid())
    require(account.pw_name == 'deploy' and os.geteuid() != 0, 'Expected installed deploy account')
    home = Path(account.pw_dir)
    directory = home / '.homelab'
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    for path in (home, directory):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and info.st_gid == os.getegid()
                and stat.S_IMODE(info.st_mode) == 0o700, 'Unsafe persistent marker directory')
    path = directory / 'os-marker'
    if create:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, 'wb') as stream:
                stream.write((value + '\n').encode())
                stream.flush()
                os.fsync(stream.fileno())
            parent = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_gid == os.getegid()
                and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
                and stream.read(1024) == (value + '\n').encode(), 'Persistent app marker changed')
    return dict(value=value, inode=info.st_ino, uid=info.st_uid, gid=info.st_gid, mode=0o600)


def observe(expected):
    descriptor = expected['descriptor']
    require(socket.gethostname() == 'app', 'Expected the installed app hostname')
    paths = {name: str(Path(path).resolve(strict=True)) for name, path in {
        'system': '/run/current-system', 'profile': '/nix/var/nix/profiles/system',
        'booted': '/run/booted-system'}.items()}
    require(paths['system'] == paths['profile'] or paths['profile'] == expected.get('pending_system'),
            'App activation/profile state is incomplete without a matching durable candidate')
    for path in paths.values():
        require(re.fullmatch(r'/nix/store/[0-9a-z]{32}-nixos-system-app-[^/\s]+', path),
                'Unexpected app system path')
    if expected.get('system'):
        require(paths['system'] == expected['system'], 'App did not activate the exact candidate')
    if expected.get('require_booted'):
        require(paths['booted'] == paths['system'], 'App did not boot the active candidate')
    release = json.loads(Path(paths['system'], 'etc/homelab-release.json').read_text())
    require(release.get('schema_version') == 1 and release.get('target') == 'lab'
            and release.get('role') == 'app' and release.get('enrollment_id') == expected['enrollment_id']
            and re.fullmatch(r'[0-9a-f]{40}', release.get('revision', '')), 'App release identity differs')
    if expected.get('revision'):
        require(release['revision'] == expected['revision'], 'App release revision differs')
    require(Path('/etc/ssh/ssh_host_ed25519_key.pub').read_text().strip() == expected['host_key'],
            'Permanent app public host identity differs')
    disks = json.loads(command('lsblk', '--json', '--tree', '--bytes', '--paths', '--output',
                               'NAME,PATH,TYPE,SERIAL,SIZE,PARTLABEL,UUID,FSTYPE'))['blockdevices']
    roots = [disk for disk in disks if disk.get('type') == 'disk']
    require(len(roots) == 1 and roots[0].get('serial') == descriptor['serial']
            and roots[0].get('size') == descriptor['logical_bytes'], 'App root disk changed or backup is attached')
    parts = roots[0].get('children', [])
    require(len(parts) == 2, 'App must retain exactly its ESP and root partitions')
    mounts = {}
    for suffix, mount, kind in (('root', '/', 'ext4'), ('esp', '/boot', 'vfat')):
        matches = [part for part in parts if part.get('partlabel') == 'homelab-app-' + suffix]
        observed = json.loads(command('findmnt', '--json', '--mountpoint', mount,
                                      '--output', 'TARGET,SOURCE,FSTYPE,UUID'))['filesystems']
        require(len(matches) == len(observed) == 1 and observed[0]['target'] == mount
                and matches[0].get('fstype') == observed[0]['fstype'] == kind
                and matches[0].get('uuid') == observed[0]['uuid'] and observed[0]['uuid']
                and Path(matches[0]['path']).resolve() == Path(observed[0]['source']).resolve(),
                'App mount does not use its enrolled partition')
        mounts[suffix] = observed[0]
    peers = [(link.get('address'), address.get('local'), link['ifname'])
             for link in json.loads(command('ip', '-json', 'address', 'show', 'up', 'scope', 'global'))
             for address in link.get('addr_info', []) if address.get('family') == 'inet']
    require(len(peers) == 1 and peers[0][:2] == (descriptor['mac'], descriptor['ipv4']), 'App network identity changed')
    routes = json.loads(command('ip', '-json', '-4', 'route', 'show', 'default'))
    require(len(routes) == 1 and routes[0].get('gateway') == expected['gateway']
            and routes[0].get('dev') == peers[0][2], 'App default route differs')
    command('systemctl', 'is-active', 'sshd.service', 'homelab-enrolled-identity.service')
    daemon = json.loads(command('nix', 'store', 'info', '--store', 'daemon', '--json'))
    settings = json.loads(command('nix', 'config', 'show', '--json'))
    require(daemon.get('trusted') is True and settings['require-sigs']['value'] is True
            and settings['trusted-users']['value'] == ['root', 'deploy'],
            'App deployment import trust or normal signature policy differs')
    setting = int(Path('/proc/sys/vm/swappiness').read_text())
    if expected.get('swappiness') is not None:
        require(setting == expected['swappiness'], 'Observable app OS setting differs')
    return dict(schema_version=1, **paths, revision=release['revision'],
                boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                disk=dict(serial=roots[0]['serial'], logical_bytes=roots[0]['size'], mounts=mounts),
                marker=marker(expected['marker'], expected.get('create_marker', False)), swappiness=setting,
                deploy_daemon_trusted=True, normal_signature_policy=True)


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 2 and len(sys.argv[1]) < 16384, 'Expected one bounded public observation request')
        print(json.dumps(observe(json.loads(sys.argv[1])), sort_keys=True))
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print('App observation failed; private output withheld.', file=sys.stderr)
        sys.exit(1)
