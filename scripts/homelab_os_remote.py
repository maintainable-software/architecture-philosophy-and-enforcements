"""Workstation calls to the enrolled installed builder; only public source and requests here."""

import json
import os
from pathlib import Path
import runpy
import shlex
import subprocess

from homelab_builder_connection import connection, run_builder
from homelab_builder_release import RELEASES
from homelab_disk_state import REPO, require
from homelab_disk_storage import command as workstation_command
from homelab_enrollment_store import private_directory
from homelab_os_build import evaluate_runner, runner_expression
from homelab_os_dispatch import service_command


REGISTER = r'''
import base64, fcntl, json, os, pathlib, re, stat, subprocess, sys
request = json.loads(sys.argv[1])
def immutable(path, directory=False):
    assert str(path).startswith('/nix/store/') and path.resolve(strict=True) == path
    s = path.lstat()
    assert (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode))
    assert s.st_uid == 0 and not s.st_mode & 0o222
def inspect_runner(value, source_required=False):
    runner = pathlib.Path(value)
    assert re.fullmatch('/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-homelab-os', str(runner))
    immutable(runner, directory=True)
    immutable(runner / 'bin/homelab-os')
    assert os.access(runner / 'bin/homelab-os', os.X_OK)
    refs = subprocess.run(['/run/current-system/sw/bin/nix-store', '--query', '--references', str(runner)],
                          check=True, capture_output=True, timeout=30).stdout
    assert len(refs) <= 32768
    contracts = [pathlib.Path(p) for p in refs.decode().splitlines() if p.endswith('-homelab-os-contract.json')]
    assert len(contracts) == 1
    immutable(contracts[0])
    assert contracts[0].stat().st_size <= 32768
    contract = json.loads(contracts[0].read_text())
    assert contract['schema_version'] == 1 and contract['target'] == 'lab' and contract['descriptor'] is None
    assert all(re.fullmatch('[0-9a-f]{40}', contract[key]) for key in ('revision', 'command_revision'))
    # Legacy registrations lack these fields. Preserve their exact immutable
    # runner and roots while requiring the complete source binding on new code.
    if source_required or 'command_source' in contract or 'command_nar_hash' in contract:
        source, digest = contract['command_source'], contract['command_nar_hash']
        assert re.fullmatch('/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-source', source)
        assert re.fullmatch('sha256-[A-Za-z0-9+/]{43}=', digest)
        assert base64.b64encode(base64.b64decode(digest[7:], validate=True)).decode() == digest[7:]
        immutable(pathlib.Path(source), directory=True)
        assert source in refs.decode().splitlines()
        observed = subprocess.run(['/run/current-system/sw/bin/nix', 'hash', 'path', '--type', 'sha256', source],
                                  check=True, capture_output=True, timeout=120).stdout
        assert observed.decode().strip() == digest
    return runner, contract
runner, contract = inspect_runner(request['runner'], source_required=True)
assert contract == request['contract']
assert contract['manifest']['enrollment_id'] == request['enrollment_id']
assert contract['public_sha256'] == request['public_sha256']
root = pathlib.Path('/var/lib/homelab/commands')
if not root.exists():
    root.mkdir(mode=0o755)
    root.chmod(0o755)
s = root.lstat()
assert stat.S_ISDIR(s.st_mode) and s.st_uid == s.st_gid == 0 and stat.S_IMODE(s.st_mode) == 0o755
lock = os.open(root / '.registration.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o644)
s = os.fstat(lock)
assert stat.S_ISREG(s.st_mode) and s.st_uid == s.st_gid == 0 and s.st_nlink == 1 and s.st_size == 0
assert stat.S_IMODE(s.st_mode) in (0o600, 0o644)
os.fchmod(lock, 0o644)
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
active = subprocess.run(['/run/current-system/sw/bin/systemctl', 'show', '--property=ActiveState', '--value',
                         'homelab-os-app.service'], check=True, capture_output=True, timeout=30).stdout
assert active.strip() in (b'inactive', b'failed')
record = root / 'registration.json'
entry = root / 'homelab-os'
alias = root / 'runner'
justfile = root / 'justfile'
content = ('set shell := ["bash", "-euo", "pipefail", "-c"]\nset positional-arguments\n'
           'deploy target revision:\n    @/var/lib/homelab/commands/homelab-os dispatch "$1" "$2"\n')
def owned_link(path, target):
    s = path.lstat()
    assert stat.S_ISLNK(s.st_mode) and s.st_uid == s.st_gid == 0 and os.readlink(path) == str(target)
def retain(value):
    path = root / ('runner-' + value.name)
    if path.exists() or path.is_symlink(): owned_link(path, value)
    else:
        subprocess.run(['/run/current-system/sw/bin/nix-store', '--add-root', str(path),
                        '--indirect', '--realise', str(value)], check=True, stdout=subprocess.DEVNULL, timeout=120)
        owned_link(path, value)
if record.exists() or record.is_symlink():
    s = record.lstat()
    assert stat.S_ISREG(s.st_mode) and s.st_uid == s.st_gid == 0 and s.st_nlink == 1 and not s.st_mode & 0o022
    assert s.st_size <= 32768
    previous = json.loads(record.read_text())
    assert previous['enrollment_id'] == request['enrollment_id']
    assert previous['public_sha256'] == request['public_sha256']
    old_runner, old_contract = inspect_runner(previous['runner'])
    assert old_contract['manifest']['enrollment_id'] == request['enrollment_id']
    assert old_contract['public_sha256'] == request['public_sha256']
    assert old_contract['inventory_sha256'] == contract['inventory_sha256']
    if 'contract' in previous: assert old_contract == previous['contract']
    owned_link(entry, old_runner / 'bin/homelab-os')
    owned_link(alias, old_runner)
    s = justfile.lstat()
    assert stat.S_ISREG(s.st_mode) and s.st_uid == s.st_gid == 0 and not s.st_mode & 0o022
    assert justfile.read_text() == content
else:
    assert all(not path.exists() and not path.is_symlink() for path in (entry, alias, justfile))
    old_runner = None
next_record, next_entry, next_alias = [root / name for name in ('registration-next.json', 'homelab-os-next', 'runner-next')]
assert all(not path.exists() and not path.is_symlink() for path in (next_record, next_entry, next_alias))
# Keep both immutable generations rooted before changing the administrative
# entrypoint. A mixed interrupted record/link is refused on the next attempt.
if old_runner is not None: retain(old_runner)
retain(runner)
if not justfile.exists():
    fd = os.open(justfile, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, 'w') as stream:
        stream.write(content); os.fchmod(stream.fileno(), 0o644); stream.flush(); os.fsync(stream.fileno())
fd = os.open(next_record, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644)
with os.fdopen(fd, 'w') as stream:
    json.dump(request, stream, sort_keys=True)
    os.fchmod(stream.fileno(), 0o644)
    stream.flush(); os.fsync(stream.fileno())
os.symlink(str(runner / 'bin/homelab-os'), next_entry)
os.symlink(str(runner), next_alias)
os.replace(next_entry, entry)
os.replace(next_alias, alias)
os.replace(next_record, record)
directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
os.fsync(directory); os.close(directory)
owned_link(entry, runner / 'bin/homelab-os')
owned_link(alias, runner)
print(json.dumps(request))
'''


def source_api():
    return runpy.run_path(str(REPO / 'scripts/homelab-builder.py'))


def deliver_source(api, peer, expected, requested, operation, directory):
    transfer_directory = directory / ('source-' + requested['revision'])
    private_directory(transfer_directory)
    bundle, transfer = api['make_bundle'](requested['revision'], transfer_directory)
    receiver = (REPO / 'scripts/homelab_builder_release.py').read_text()
    message = dict(expected, **requested, **transfer)
    with bundle.open('rb') as stream:
        receipt = run_builder(peer, ['-I', '-c', receiver, json.dumps(message)], transfer_directory,
                              'receive', input_stream=stream, timeout=600)
    require(receipt.get('revision') == requested['revision'] and receipt.get('operation_id') == operation
            and receipt.get('public_sha256') == requested['public_sha256']
            and receipt.get('lock_sha256') == requested['lock_sha256']
            and receipt.get('inventory_sha256') == requested['inventory_sha256'], 'Builder source receipt differs')
    return receipt


def prepare_sources(state, revision, operation, directory, descriptor, *, commands_only=False):
    api = source_api()
    command_revision = api['clean_command_revision']()
    require(not commands_only or (revision == command_revision and descriptor is None),
            'Command refresh requires the exact clean command commit and no install descriptor')
    manifest, requested = api['public_request'](revision)
    peer = connection(state, manifest, requested['public_sha256'])
    _, command_inputs = api['public_request'](command_revision)
    require(command_inputs['public_sha256'] == requested['public_sha256']
            and command_inputs['inventory_sha256'] == requested['inventory_sha256'],
            'Command and target commits must share enrolled public identities and inventory')
    expected = dict(**requested, **peer['expected'], operation_id=operation,
                    command_revision=command_revision, command_inputs=command_inputs, descriptor=descriptor)
    for item in ({revision: requested, command_revision: command_inputs}).values():
        deliver_source(api, peer, expected, item, operation, directory)
    selected = {}
    requests = [('dispatch', None)] if commands_only else [('provision', descriptor), ('dispatch', None)]
    for name, value in requests:
        selected[name] = evaluate_runner(runner_expression(REPO, command_revision, REPO, revision, value),
                                        evaluator=workstation_command)
    expected['runners'] = selected
    response = run_builder(peer, ['-B', str(RELEASES / command_revision / 'repository/scripts/homelab_os_build.py'),
                                 json.dumps(expected)], directory, 'os-build', timeout=15000)
    require(response.get('runners') == selected and response.get('operation_id') == operation,
            'Builder did not build the exact operator-selected immutable runners')
    registration = dict(runner=selected['dispatch']['runner'], contract=selected['dispatch']['contract'],
                        enrollment_id=manifest['enrollment_id'], public_sha256=requested['public_sha256'])
    registered = run_operator(peer, ['/run/wrappers/bin/sudo', '-n', '/run/current-system/sw/bin/python3', '-I', '-c', REGISTER,
                                    json.dumps(registration)], directory, 'register', timeout=360)
    require(registered == registration, 'Installed native dispatcher differs from the independently selected runner')
    return peer, selected['dispatch' if commands_only else 'provision']


def clean_environment():
    return {name: value for name, value in os.environ.items()
            if not name.startswith(('SSH_', 'NIX_', 'GIT_', 'PYTHON')) and name not in ('BASH_ENV', 'ENV', 'DISPLAY')}


def run_operator(peer, arguments, directory, name, *, timeout=10860):
    with (directory / (name + '.json')).open('xb') as output, (directory / (name + '.log')).open('xb') as log:
        result = subprocess.run([*peer['options'], 'operator@' + peer['hostname'], shlex.join(arguments)],
                                stdin=subprocess.DEVNULL, stdout=output, stderr=log,
                                env=clean_environment(), timeout=timeout,
                                pass_fds=(9,) if os.environ.get('HOMELAB_OPERATION_ID') else ())
    require(result.returncode == 0, 'Builder ' + name + ' failed; preserve remote and workstation evidence')
    path = directory / (name + '.json')
    require(path.stat().st_size <= 1024**2, 'Builder result exceeds its bound')
    return json.loads(path.read_text())


def service(peer, runner, action, request, directory):
    return run_operator(peer, service_command(runner + '/bin/homelab-os', action, request), directory, action)


def start_relay(peer, runner, request, log):
    arguments = service_command(runner + '/bin/homelab-os', 'provision', request)
    return subprocess.Popen([*peer['options'], 'operator@' + peer['hostname'], shlex.join(arguments)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                            env=clean_environment(), pass_fds=(9,))
