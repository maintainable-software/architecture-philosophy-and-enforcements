"""Builder-local OS operation state and immutable release/credential bindings."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import uuid

from homelab_disk_state import private, read_json, require, write_json
from homelab_enrollment_store import new_private_file, private_directory
from homelab_install import guard_interpreter, permanent_hosts
from homelab_install_transport import tool_output
from homelab_os_build import command_reference


STATE = Path('/var/lib/homelab/deploy/os')
RELEASES = Path('/var/lib/homelab/releases')
OPERATION = re.compile(r'run-[A-Za-z0-9]{10}')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def read_contract(path):
    path = Path(path)
    require(str(path).startswith('/nix/store/') and path.resolve() == path
            and path.stat().st_uid == 0 and not path.stat().st_mode & 0o222,
            'OS runner contract must be immutable and root-owned in the Nix store')
    value = json.loads(path.read_text())
    require(value.get('schema_version') == 1 and value.get('target') == 'lab'
            and re.fullmatch(r'[0-9a-f]{40}', value.get('revision', ''))
            and re.fullmatch(r'[0-9a-f]{40}', value.get('command_revision', '')),
            'Invalid immutable OS runner contract')
    command_reference(value)
    return value


def source_files(root):
    """Compare public source without invoking Git hooks, filters or Python there."""
    result = {}
    for directory, directories, files in os.walk(root, followlinks=False):
        relative = Path(directory).relative_to(root)
        if relative == Path('.'):
            directories[:] = [name for name in directories if name != '.git']
        for name in directories:
            require(not (Path(directory) / name).is_symlink(), 'Source contains a linked directory')
        for name in files:
            path = Path(directory) / name
            require(path.is_file() and not path.is_symlink(), 'Source contains a linked or special file')
            with path.open('rb') as stream:
                result[str(path.relative_to(root))] = hashlib.file_digest(stream, 'sha256').hexdigest()
    return result


def verify_source(contract):
    repository = RELEASES / contract['revision'] / 'repository'
    build_uid = pwd.getpwnam('build').pw_uid
    require(repository.resolve() == repository and repository.is_dir()
            and repository.stat().st_uid == build_uid, 'Missing builder-owned public release checkout')
    require(source_files(repository) == source_files(Path(contract['source'])),
            'Builder release source differs from the immutable requested commit')
    for relative in ('.git', '.git/HEAD', '.git/refs/heads/nixos-project-setup'):
        path = repository / relative
        require(path.resolve() == path, 'Public source Git identity contains a link')
    head = (repository / '.git/HEAD').read_text().strip()
    require(head == 'ref: refs/heads/nixos-project-setup'
            and (repository / '.git/refs/heads/nixos-project-setup').read_text().strip() == contract['revision'],
            'Builder release HEAD differs from the exact requested commit')
    return repository


def deploy_account(contract):
    account = pwd.getpwuid(os.geteuid())
    require(account.pw_name == 'deploy' and os.geteuid() != 0 and os.getegid() == account.pw_gid,
            'Credentialed OS work must run as deploy')
    installed = json.loads(Path('/etc/homelab-release.json').read_text())
    require(installed.get('role') == 'builder' and installed.get('target') == 'lab'
            and installed.get('enrollment_id') == contract['manifest']['enrollment_id'],
            'OS runner reached a different installed builder')
    require(Path('/etc/ssh/ssh_host_ed25519_key.pub').read_text().strip()
            == contract['manifest']['ssh']['builder_host'], 'Installed builder host identity differs')
    verify_source(contract)
    private(Path(account.pw_dir), directory=True)
    private_directory(STATE)
    private_directory(STATE / 'operations')
    private_directory(STATE / 'trust')


def credential(contract):
    # Resolve the system-owned sops-nix indirection. The actual private file
    # must still have deploy ownership, mode 0600 and safe ancestors.
    pointer = Path('/etc/homelab/deployment-key-path').resolve(strict=True)
    require(str(pointer).startswith('/nix/store/') and pointer.stat().st_uid == 0,
            'Deployment key reference is not installed immutable configuration')
    key = Path(pointer.read_text().strip()).resolve(strict=True)
    require(key.is_relative_to('/run/secrets.d'), 'Deployment key must come from builder sops runtime custody')
    private(key)
    public = tool_output('ssh-keygen', '-y', '-P', '', '-f', key).split()
    require(' '.join(public[:2]) == contract['manifest']['ssh']['deployment'],
            'Builder SOPS deployment credential differs from enrollment')
    return key


def installed_hosts(contract):
    return permanent_hosts(STATE / 'trust', 'app', contract['manifest'],
                           contract['inventory']['guests']['app']['ipv4'])


def artifacts(contract):
    value = dict(contract['artifacts'])
    if 'guard' in value:
        value['python'] = guard_interpreter(value['guard'])
    return value


def operation_id():
    return 'run-' + uuid.uuid4().hex[:10]


@contextmanager
def target_lock():
    descriptor = os.open(STATE / 'target.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        private(STATE / 'target.lock')
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)


def target():
    path = STATE / 'target.json'
    return read_json(path) if path.exists() or path.is_symlink() else None


def save_target(value):
    write_json(STATE / 'target.json', value)


def new_run(operation, action, contract):
    require(OPERATION.fullmatch(operation), 'Invalid OS operation ID')
    parent = STATE / 'operations' / operation
    private_directory(parent)
    directory = parent / action
    require(not directory.exists() and not directory.is_symlink(), 'OS operation ID already exists; preserve its evidence')
    private_directory(directory)
    report = dict(schema_version=1, operation_id=operation, action=action, status='started',
                  revision=contract['revision'], command_revision=contract['command_revision'],
                  command_source=contract['command_source'], command_nar_hash=contract['command_nar_hash'],
                  system=contract['artifacts']['system'], lock_sha256=contract['lock_sha256'],
                  public_sha256=contract['public_sha256'], inventory_sha256=contract['inventory_sha256'])
    write_json(directory / 'report.json', report)
    return directory, report


def installer_hosts(directory, descriptor):
    path = directory / 'installer.known_hosts'
    new_private_file(path, f"app.lab.test,{descriptor['ipv4']} {descriptor['ssh_host_key']}\n".encode())
    return path


def bind_target(value, contract):
    require(value is not None and value.get('enrollment_id') == contract['manifest']['enrollment_id']
            and value.get('public_sha256') == contract['public_sha256']
            and value.get('inventory_sha256') == contract['inventory_sha256'],
            'App state is absent or belongs to different enrollment/configuration')
    require(re.fullmatch(r'[0-9a-f]{32}', value.get('marker', '')), 'Missing persistent app marker intent')
    return value
