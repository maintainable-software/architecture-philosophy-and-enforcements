"""Trusted installed builder command: verify a local public bundle, build, then select deploy."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import tempfile

from homelab_builder_release import command, environment, require
from homelab_os_build import evaluate_runner, runner_expression
from homelab_os_state import OPERATION, operation_id


def service_command(executable, action, request):
    return ['sudo', '-n', '/run/current-system/sw/bin/systemd-run', '--quiet', '--pipe', '--wait', '--collect',
            '--unit=homelab-os-app', '--service-type=exec', '--uid=deploy', '--gid=deploy',
            '--property=RuntimeDirectory=homelab-app', '--property=RuntimeDirectoryMode=0700',
            '--property=RuntimeMaxSec=3h', '--property=TimeoutStopSec=15s',
            '--property=KillMode=control-group', '--property=UMask=0077', '--property=PrivateTmp=yes',
            '--', executable, action, json.dumps(request, sort_keys=True)]


@contextmanager
def verified_bundle_snapshot(revision, contract, directory):
    """Git sees only a private bundle and a fresh config, never build-owned hooks/config."""
    require(re.fullmatch(r'[0-9a-f]{40}', revision), 'Use a full target commit')
    source = Path('/var/lib/homelab/releases') / revision / 'source.bundle'
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    bundle = directory / 'source.bundle'
    with os.fdopen(fd, 'rb') as incoming, bundle.open('xb') as outgoing:
        info = os.fstat(incoming.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= 256 * 1024**2,
                'Missing or oversized local public source bundle')
        remaining = info.st_size
        while remaining:
            data = incoming.read(min(1024**2, remaining))
            require(data, 'Local public bundle changed while reading')
            outgoing.write(data)
            remaining -= len(data)
        require(not incoming.read(1), 'Local public bundle grew while reading')
    repository = directory / 'repository'
    command('git', '-c', 'init.templateDir=', 'init', '--initial-branch=nixos-project-setup', repository)
    git = ('git', '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false', '-C', repository)
    command(*git, 'bundle', 'verify', bundle)
    require(command(*git, 'bundle', 'list-heads', bundle) == revision + ' refs/heads/nixos-project-setup',
            'Local bundle advertises a different full commit')
    command(*git, 'fetch', '--no-tags', bundle, 'refs/heads/nixos-project-setup')
    command(*git, 'checkout', '-B', 'nixos-project-setup', revision)
    require(command(*git, 'rev-parse', 'HEAD') == revision
            and not command(*git, 'status', '--porcelain', '--untracked-files=all', '--ignored'),
            'Private source snapshot is not the exact clean commit')
    for name, expected in contract['public_sha256'].items():
        path = repository / 'infra/targets/lab/enrollment' / name
        require(path.is_file() and not path.is_symlink()
                and hashlib.sha256(path.read_bytes()).hexdigest() == expected, 'Candidate enrollment changed')
    inventory = repository / 'infra/lab/installers.json'
    require(not inventory.is_symlink() and hashlib.sha256(inventory.read_bytes()).hexdigest()
            == contract['inventory_sha256'], 'Candidate target inventory changed')
    yield repository


def dispatch(contract, revision, requested_operation=None):
    account = pwd.getpwuid(os.geteuid())
    require(account.pw_name == 'operator', 'Run the builder-native command as installed operator')
    installed = json.loads(Path('/etc/homelab-release.json').read_text())
    require(installed.get('role') == 'builder' and installed.get('enrollment_id') == contract['manifest']['enrollment_id'],
            'Native deployment requires the installed enrolled builder')
    operation = requested_operation or operation_id()
    require(OPERATION.fullmatch(operation), 'Invalid native deployment operation ID')
    root = Path(account.pw_dir) / '.homelab-os'
    root.mkdir(mode=0o700, exist_ok=True)
    require(root.resolve() == root and root.stat().st_uid == os.geteuid()
            and stat.S_IMODE(root.stat().st_mode) == 0o700, 'Unsafe native operator evidence directory')
    directory = root / operation
    directory.mkdir(mode=0o700)
    # The bundle contains only public Git objects. The temporary independent
    # checkout is removed after evaluation; the immutable output retains its source.
    with tempfile.TemporaryDirectory(prefix='source-', dir=directory) as temporary:
        with verified_bundle_snapshot(revision, contract, Path(temporary)) as repository:
            selected = evaluate_runner(runner_expression(repository, revision, repository, revision, None))
            require(selected['contract']['revision'] == revision
                    and selected['contract']['public_sha256'] == contract['public_sha256']
                    and selected['contract']['inventory_sha256'] == contract['inventory_sha256'],
                    'Evaluated candidate belongs to a different target')
            with (directory / 'build.log').open('xb') as log:
                result = subprocess.run(['sudo', '-n', '-H', '-u', 'build', '--',
                                         '/run/current-system/sw/bin/nix', 'build', '--store', 'daemon',
                                         '--no-link', selected['derivation'] + '^out'], env=environment(),
                                        stdin=subprocess.DEVNULL, stdout=log, stderr=log, timeout=7200)
            require(result.returncode == 0, 'Builder candidate build failed; app activation was not requested')
    command('nix-store', '--add-root', directory / 'runner', '--indirect', '--realise', selected['runner'])
    request = dict(operation_id=operation, revision=revision, system=selected['contract']['artifacts']['system'])
    (directory / 'request.json').write_text(json.dumps(dict(**request, runner=selected['runner']), indent=2) + '\n')
    result = subprocess.run(service_command(selected['runner'] + '/bin/homelab-os', 'deploy', request),
                            env=environment(), stdin=subprocess.DEVNULL, timeout=10860)
    require(result.returncode == 0, 'Native deployment failed; inspect builder target state and retained operation evidence')
    return 0
