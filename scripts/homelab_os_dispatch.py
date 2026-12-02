"""Trusted installed builder command: verify a local public bundle, build, then select deploy."""

from contextlib import contextmanager
import fcntl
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
from homelab_os_build import command_reference, evaluate_runner, source_runner_expression
from homelab_os_bundle import receive_bundle
from homelab_os_state import OPERATION, operation_id, read_contract


COMMANDS = Path('/var/lib/homelab/commands')


@contextmanager
def registered_command_source(contract, contract_path):
    """Keep the exact root registration fixed through source selection and work."""
    for path in (COMMANDS.parent, COMMANDS):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0
                and not info.st_mode & 0o022, 'Native commands require a safe root-owned registration')
    lock = os.open(COMMANDS / '.registration.lock', os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(lock)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0 and info.st_nlink == 1
                and info.st_size == 0 and stat.S_IMODE(info.st_mode) == 0o644,
                'Unsafe native command registration lock')
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        record = COMMANDS / 'registration.json'
        info = record.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0 and info.st_nlink == 1
                and not info.st_mode & 0o022 and info.st_size <= 32768, 'Unsafe native command registration')
        registered = json.loads(record.read_text())
        require(registered.get('contract') == contract
                and registered.get('enrollment_id') == contract['manifest']['enrollment_id']
                and registered.get('public_sha256') == contract['public_sha256'],
                'Native command contract differs from the root registration')
        runner = Path(registered['runner'])
        require(re.fullmatch(r'/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-homelab-os', str(runner)),
                'Registered command runner must be an exact store output')
        for path, target in ((COMMANDS / 'homelab-os', runner / 'bin/homelab-os'), (COMMANDS / 'runner', runner)):
            info = path.lstat()
            require(stat.S_ISLNK(info.st_mode) and info.st_uid == info.st_gid == 0
                    and os.readlink(path) == str(target), 'Native command registration links differ')
        reference = command_reference(contract)
        source = Path(contract['command_source'])
        for path in (runner, runner / 'bin', runner / 'bin/homelab-os', source):
            info = path.lstat()
            require(path.resolve(strict=True) == path and info.st_uid == 0 and not info.st_mode & 0o222
                    and (stat.S_ISREG(info.st_mode) if path.name == 'homelab-os' else stat.S_ISDIR(info.st_mode)),
                    'Registered command code must be immutable and root-owned')
        require(os.access(runner / 'bin/homelab-os', os.X_OK), 'Registered command runner is not executable')
        references = command('nix-store', '--query', '--references', runner).splitlines()
        require(len(references) < 128 and str(source) in references
                and [item for item in references if item.endswith('-homelab-os-contract.json')] == [str(contract_path)]
                and read_contract(contract_path) == contract,
                'Registered runner does not reference its exact command source and contract')
        require(command('nix', 'hash', 'path', '--type', 'sha256', source) == contract['command_nar_hash'],
                'Registered command source NAR hash differs')
        yield reference
    finally:
        os.close(lock)


def service_command(executable, action, request):
    return ['/run/wrappers/bin/sudo', '-n', '/run/current-system/sw/bin/systemd-run', '--quiet', '--pipe', '--wait', '--collect',
            '--unit=homelab-os-app', '--service-type=exec', '--uid=deploy', '--gid=deploy',
            '--property=RuntimeDirectory=homelab-app', '--property=RuntimeDirectoryMode=0700',
            '--property=RuntimeMaxSec=3h', '--property=TimeoutStopSec=15s',
            '--property=KillMode=control-group', '--property=UMask=0077', '--property=PrivateTmp=yes',
            '--', '/run/current-system/sw/bin/flock', '--shared', '--nonblock',
            '/var/lib/homelab/commands/.registration.lock', executable, action, json.dumps(request, sort_keys=True)]


@contextmanager
def verified_bundle_snapshot(revision, contract, directory):
    """Git sees only a private bundle and a fresh config, never build-owned hooks/config."""
    require(re.fullmatch(r'[0-9a-f]{40}', revision), 'Use a full target commit')
    bundle, descriptor = receive_bundle(revision, contract, directory)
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
    lock = repository / 'flake.lock'
    require(lock.is_file() and not lock.is_symlink()
            and hashlib.sha256(lock.read_bytes()).hexdigest() == descriptor['lock_sha256'],
            'Candidate lockfile differs from public release descriptor')
    yield repository


def select_native_runner(contract, command_source, repository, revision):
    selected = evaluate_runner(source_runner_expression(command_source, repository, revision, None))
    candidate = selected['contract']
    require(candidate['schema_version'] == 1 and candidate['target'] == 'lab'
            and candidate['revision'] == revision and candidate['descriptor'] is None
            and all(candidate.get(name) == contract[name] for name in
                    ('command_revision', 'command_source', 'command_nar_hash', 'public_sha256',
                     'inventory_sha256', 'manifest'))
            and candidate['lock_sha256'] == hashlib.sha256((repository / 'flake.lock').read_bytes()).hexdigest(),
            'Evaluated candidate differs from the registered command source or exact target')
    return selected


def dispatch(contract, revision, requested_operation=None, *, contract_path):
    with registered_command_source(contract, contract_path) as source:
        return dispatch_registered(contract, source, revision, requested_operation)


def dispatch_registered(contract, command_source, revision, requested_operation):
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
            selected = select_native_runner(contract, command_source, repository, revision)
            with (directory / 'build.log').open('xb') as log:
                result = subprocess.run(['/run/wrappers/bin/sudo', '-n', '-H', '-u', 'build', '--',
                                         '/run/current-system/sw/bin/nix', 'build', '--store', 'daemon',
                                         '--no-link', selected['derivation'] + '^out'], env=environment(),
                                        stdin=subprocess.DEVNULL, stdout=log, stderr=log, timeout=7200)
            require(result.returncode == 0, 'Builder candidate build failed; app activation was not requested')
    command('nix-store', '--add-root', directory / 'runner', '--indirect', '--realise', selected['runner'])
    request = dict(operation_id=operation, revision=revision, system=selected['contract']['artifacts']['system'])
    (directory / 'request.json').write_text(json.dumps(dict(
        **request, runner=selected['runner'], command_revision=contract['command_revision'],
        command_source=contract['command_source'], command_nar_hash=contract['command_nar_hash']), indent=2) + '\n')
    result = subprocess.run(service_command(selected['runner'] + '/bin/homelab-os', 'deploy', request),
                            env=environment(), stdin=subprocess.DEVNULL, timeout=10860)
    require(result.returncode == 0, 'Native deployment failed; inspect builder target state and retained operation evidence')
    return 0
