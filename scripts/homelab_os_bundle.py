"""Bounded public release export across the build/operator permission boundary."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess

from homelab_builder_release import PUBLIC_FILES, RELEASES, environment, require


ENTRY = Path('/var/lib/homelab/commands/homelab-os')
MAX_BUNDLE = 256 * 1024**2
MAX_DESCRIPTOR = 32768
FIELDS = ('schema_version', 'revision', 'enrollment_id', 'lock_sha256', 'inventory_sha256',
          'public_sha256', 'bundle_sha256', 'bundle_bytes')


def release_descriptor(value, revision):
    require(re.fullmatch(r'[0-9a-f]{40}', revision), 'Use a full target commit')
    require(isinstance(value, dict) and value.get('schema_version') == 1
            and value.get('revision') == revision, 'Public release descriptor differs from the full commit')
    require(isinstance(value.get('enrollment_id'), str) and value['enrollment_id'], 'Missing public enrollment identity')
    public = value.get('public_sha256')
    require(isinstance(public, dict) and set(public) == set(PUBLIC_FILES), 'Incomplete public release enrollment')
    hashes = [value.get('lock_sha256'), value.get('inventory_sha256'), value.get('bundle_sha256'), *public.values()]
    require(all(isinstance(item, str) and re.fullmatch(r'[0-9a-f]{64}', item) for item in hashes),
            'Invalid public release digest')
    require(type(value.get('bundle_bytes')) is int and 0 < value['bundle_bytes'] <= MAX_BUNDLE,
            'Public bundle exceeds the export bound')
    return {name: value[name] for name in FIELDS}


@contextmanager
def public_file(directory, name, maximum):
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(descriptor, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1
                and not info.st_mode & 0o022 and 0 < info.st_size <= maximum,
                'Unsafe, missing or oversized public release file')
        yield stream, info
        after = os.fstat(stream.fileno())
        require(all(getattr(after, name) == getattr(info, name) for name in
                    ('st_dev', 'st_ino', 'st_mode', 'st_uid', 'st_gid', 'st_nlink', 'st_size', 'st_mtime_ns', 'st_ctime_ns')),
                'Public release file changed during export')


def export_bundle(revision, outgoing):
    """Only the immutable installed entrypoint calls this as ordinary build."""
    require(re.fullmatch(r'[0-9a-f]{40}', revision), 'Use a full target commit')
    account = pwd.getpwuid(os.geteuid())
    require(account.pw_name == 'build' and os.geteuid() != 0 and os.getegid() == account.pw_gid,
            'Public release export must run as ordinary build')
    # Open each build-controlled path component without following links; names
    # are fixed except for the already validated full hexadecimal commit.
    root = os.open(RELEASES, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(root)
        require(info.st_uid == os.geteuid() and not info.st_mode & 0o022, 'Unsafe public release root')
        directory = os.open(revision, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        try:
            info = os.fstat(directory)
            require(info.st_uid == os.geteuid() and not info.st_mode & 0o022, 'Unsafe public release directory')
            with public_file(directory, 'source.json', MAX_DESCRIPTOR) as (source, _):
                descriptor = release_descriptor(json.loads(source.read(MAX_DESCRIPTOR + 1)), revision)
            with public_file(directory, 'source.bundle', MAX_BUNDLE) as (source, info):
                require(info.st_size == descriptor['bundle_bytes'], 'Public bundle size differs from descriptor')
                header = json.dumps(descriptor, sort_keys=True).encode() + b'\n'
                require(len(header) <= MAX_DESCRIPTOR, 'Public export descriptor exceeds its bound')
                outgoing.write(header)
                remaining = descriptor['bundle_bytes']
                digest = hashlib.sha256()
                while remaining:
                    block = source.read(min(1024**2, remaining))
                    require(block, 'Public bundle shrank during export')
                    outgoing.write(block)
                    digest.update(block)
                    remaining -= len(block)
                require(not source.read(1) and digest.hexdigest() == descriptor['bundle_sha256'],
                        'Public bundle changed or differs from descriptor')
                outgoing.flush()
        finally:
            os.close(directory)
    finally:
        os.close(root)


def export_command(revision):
    require(re.fullmatch(r'[0-9a-f]{40}', revision), 'Use a full target commit')
    # The registration belongs to root; never run a helper from the mutable
    # release checkout, and never rely on PATH for the setuid sudo wrapper.
    for path in (ENTRY.parent.parent, ENTRY.parent, ENTRY):
        info = path.lstat()
        require(info.st_uid == 0 and (stat.S_ISLNK(info.st_mode) if path == ENTRY
                                     else stat.S_ISDIR(info.st_mode) and not info.st_mode & 0o022),
                'Public export requires the installed root-owned entrypoint')
    executable = ENTRY.resolve(strict=True)
    info = executable.stat()
    require(str(executable).startswith('/nix/store/') and stat.S_ISREG(info.st_mode)
            and info.st_uid == 0 and not info.st_mode & 0o222,
            'Public export helper must be immutable Nix-store code')
    return ['/run/wrappers/bin/sudo', '-n', '-u', 'build', '--', str(executable), 'export-bundle', revision]


def receive_bundle(revision, contract, directory):
    """The trusted helper caps stdout; only operator-owned bytes reach Git."""
    frame = directory / 'export.frame'
    descriptor_fd = os.open(frame, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor_fd, 'wb') as output, (directory / 'export.log').open('xb') as log:
        result = subprocess.run(export_command(revision), env=environment(), stdin=subprocess.DEVNULL,
                                stdout=output, stderr=log, timeout=120)
    require(result.returncode == 0, 'Public release export failed; app activation was not requested')
    require(0 < frame.stat().st_size <= MAX_BUNDLE + MAX_DESCRIPTOR, 'Public export exceeds its bound')
    bundle = directory / 'source.bundle'
    with frame.open('rb') as incoming:
        header = incoming.readline(MAX_DESCRIPTOR + 1)
        require(len(header) <= MAX_DESCRIPTOR and header.endswith(b'\n'), 'Invalid public export framing')
        descriptor = release_descriptor(json.loads(header), revision)
        require(descriptor['enrollment_id'] == contract['manifest']['enrollment_id']
                and descriptor['public_sha256'] == contract['public_sha256']
                and descriptor['inventory_sha256'] == contract['inventory_sha256'],
                'Public release descriptor belongs to a different target')
        require(frame.stat().st_size == len(header) + descriptor['bundle_bytes'], 'Public export length differs')
        digest = hashlib.sha256()
        remaining = descriptor['bundle_bytes']
        descriptor_fd = os.open(bundle, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor_fd, 'wb') as output:
            while remaining:
                block = incoming.read(min(1024**2, remaining))
                require(block, 'Truncated public export')
                output.write(block)
                digest.update(block)
                remaining -= len(block)
        require(not incoming.read(1) and digest.hexdigest() == descriptor['bundle_sha256'],
                'Public export digest differs')
    return bundle, descriptor
