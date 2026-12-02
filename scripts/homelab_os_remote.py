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
import json, os, pathlib, stat, subprocess, sys
request = json.loads(sys.argv[1])
runner = pathlib.Path(request['runner'])
assert str(runner).startswith('/nix/store/') and runner.resolve() == runner
assert runner.is_dir() and runner.stat().st_uid == 0 and not runner.stat().st_mode & 0o222
root = pathlib.Path('/var/lib/homelab/commands')
if not root.exists():
    root.mkdir(mode=0o755)
    root.chmod(0o755)
s = root.lstat()
assert stat.S_ISDIR(s.st_mode) and s.st_uid == s.st_gid == 0 and stat.S_IMODE(s.st_mode) == 0o755
record = root / 'registration.json'
if record.exists():
    s = record.lstat()
    assert stat.S_ISREG(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022
    previous = json.loads(record.read_text())
    assert previous['enrollment_id'] == request['enrollment_id']
    assert previous['public_sha256'] == request['public_sha256']
    request = previous
else:
    fd = os.open(record, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, 'w') as stream:
        json.dump(request, stream, sort_keys=True)
        os.fchmod(stream.fileno(), 0o644)
        stream.flush(); os.fsync(stream.fileno())
runner = pathlib.Path(request['runner'])
subprocess.run(['/run/current-system/sw/bin/nix-store', '--add-root', str(root / 'runner'),
                '--indirect', '--realise', str(runner)], check=True, stdout=subprocess.DEVNULL)
entry = root / 'homelab-os'
if entry.is_symlink(): assert os.readlink(entry) == str(runner / 'bin/homelab-os')
else: os.symlink(str(runner / 'bin/homelab-os'), entry)
content = ('set shell := ["bash", "-euo", "pipefail", "-c"]\nset positional-arguments\n'
           'deploy target revision:\n    @/var/lib/homelab/commands/homelab-os dispatch "$1" "$2"\n')
justfile = root / 'justfile'
if justfile.exists():
    s = justfile.lstat()
    assert stat.S_ISREG(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022
    assert justfile.read_text() == content
else:
    fd = os.open(justfile, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, 'w') as stream:
        stream.write(content); os.fchmod(stream.fileno(), 0o644); stream.flush(); os.fsync(stream.fileno())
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


def prepare_sources(state, revision, operation, directory, descriptor):
    api = source_api()
    command_revision = api['clean_command_revision']()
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
    for name, value in (('provision', descriptor), ('dispatch', None)):
        selected[name] = evaluate_runner(runner_expression(REPO, command_revision, REPO, revision, value),
                                        evaluator=workstation_command)
    expected['runners'] = selected
    response = run_builder(peer, ['-B', str(RELEASES / command_revision / 'repository/scripts/homelab_os_build.py'),
                                 json.dumps(expected)], directory, 'os-build', timeout=15000)
    require(response.get('runners') == selected and response.get('operation_id') == operation,
            'Builder did not build the exact operator-selected immutable runners')
    run_operator(peer, ['sudo', '-n', '/run/current-system/sw/bin/python3', '-I', '-c', REGISTER,
                        json.dumps(dict(runner=selected['dispatch']['runner'], enrollment_id=manifest['enrollment_id'],
                                        public_sha256=requested['public_sha256']))], directory, 'register', timeout=120)
    return peer, selected['provision']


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
