"""Root-operated, headless fixture for the homelab state recovery drills."""

import argparse
from contextlib import contextmanager
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time


ROOT = Path("/var/lib/homelab")
RUNTIME = Path("/run/homelab-state")
CONTROLS = Path("/run/homelab-state-control")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
OWNER_UID = 0
MAX_RECORDS_BYTES = 1024 * 1024
RECORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,126}")
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
REVISION = re.compile(r"[0-9a-f]{40}")
FORMAT_BYTES = {b"1\n": 1, b"2\n": 2}


@contextmanager
def locked(*, write=False):
    # Lock the stable parent so the lock also covers atomic fixture publication.
    descriptor = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        details = os.fstat(descriptor)
        if details.st_uid != OWNER_UID or details.st_mode & 0o022:
            raise ValueError(f"{ROOT} must be a root-owned, non-publicly-writable directory")
        deadline = time.monotonic() + 5
        mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
        while True:
            try:
                fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ValueError("state fixture lock timed out") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(descriptor)


@contextmanager
def migration_locked():
    # Keep one migration in charge of the staged file while the payload lock
    # is released. Fence release must acquire this lock before the payload lock.
    path = ROOT / "state-fixture.migration-lock"
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_uid != OWNER_UID or details.st_mode & 0o022:
            raise ValueError(f"unsafe migration lock {path}")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("state fixture migration or fence release is already in progress") from None
        yield
    finally:
        os.close(descriptor)


def require_private_directory(path):
    details = path.lstat()
    if not stat.S_ISDIR(details.st_mode) or details.st_uid != OWNER_UID or stat.S_IMODE(details.st_mode) != 0o700:
        raise ValueError(f"{path} must be a root-owned directory with mode 0700")


def read_file(path, limit, *, optional=False):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if optional:
            return None
        raise
    with os.fdopen(descriptor, "rb") as stream:
        details = os.fstat(stream.fileno())
        if not stat.S_ISREG(details.st_mode) or details.st_uid != OWNER_UID or details.st_mode & 0o022:
            raise ValueError(f"{path} must be a root-owned, non-publicly-writable regular file")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError(f"{path} exceeds {limit} bytes")
        return data


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_new_file(path, data):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def append_file(path, data, *, create=False):
    flags = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
    if create:
        flags |= os.O_CREAT
    descriptor = os.open(path, flags, 0o600)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_uid != OWNER_UID or details.st_mode & 0o022:
            raise ValueError(f"unsafe append target {path}")
        if details.st_size + len(data) > MAX_RECORDS_BYTES:
            raise ValueError(f"{path} would exceed the fixture size limit")
        if os.write(descriptor, data) != len(data):
            raise OSError(errno.ENOSPC, f"incomplete append to {path}")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def ensure_match(value, pattern, subject):
    if not pattern.fullmatch(value):
        raise ValueError(f"invalid {subject}")
    return value


def drill_mode(name, allowed):
    path = CONTROLS / name
    data = read_file(path, 16, optional=True)
    if data is not None and data not in allowed:
        raise ValueError(f"invalid drill control {path}")
    return data


class Fixture:
    def __init__(self, revision, required_format):
        self.revision = ensure_match(revision, REVISION, "packaged revision")
        self.required_format = required_format
        self.state = ROOT / "state-fixture"
        self.fence_path = ROOT / "state-fixture.fence"
        self.records_path = self.state / "records"
        self.format_path = self.state / "format"

    def fence_token(self):
        data = read_file(self.fence_path, 65, optional=True)
        if data is None:
            return None
        if not data.endswith(b"\n"):
            raise ValueError("invalid writer fence")
        return ensure_match(data[:-1].decode("ascii"), TOKEN, "writer fence token")

    def read_payload(self, *, allow_held=False):
        try:
            require_private_directory(self.state)
        except FileNotFoundError:
            ready = None
        else:
            ready = read_file(self.state / "ready", 6, optional=True)
        if ready is None:
            if allow_held:
                return None
            raise ValueError("state fixture is held until its ready gate is published")
        if ready != b"ready\n":
            raise ValueError("invalid state fixture ready gate")
        format_bytes = read_file(self.format_path, 2)
        if format_bytes not in FORMAT_BYTES:
            raise ValueError("invalid state fixture format")
        records = read_file(self.records_path, MAX_RECORDS_BYTES)
        if not records.endswith(b"\n") or any(
            not RECORD.fullmatch(line) for line in records[:-1].decode("ascii").split("\n")
        ):
            raise ValueError("state fixture has an invalid or incomplete record")
        return format_bytes, records

    def check_format(self, actual):
        if actual != self.required_format:
            raise ValueError(f"state format {actual} is incompatible with required format {self.required_format}")

    def inspect_locked(self):
        fence = self.fence_token()
        payload = self.read_payload(allow_held=True)
        if payload is None:
            return {"ready": False, "format": None, "fence": fence, "records_sha256": None}
        format_bytes, records = payload
        return {
            "ready": True,
            "format": FORMAT_BYTES[format_bytes],
            "fence": fence,
            "records_sha256": hashlib.sha256(records).hexdigest(),
        }

    def inspect(self):
        with locked():
            return self.inspect_locked()

    def running_marker(self):
        return {
            "revision": self.revision,
            "boot_id": BOOT_ID.read_text().strip(),
            "format": self.required_format,
        }

    def check_running(self):
        expected = self.running_marker()
        data = read_file(RUNTIME / "serving.json", 256, optional=True)
        if data is None or json.loads(data) != expected:
            raise ValueError("state fixture is not serving this revision and format on the current boot")
        return expected

    def smoke(self, expected_revision):
        if expected_revision is not None and expected_revision != self.revision:
            raise ValueError("packaged fixture revision differs from the requested revision")
        with locked():
            result = self.inspect_locked()
            if not result["ready"]:
                raise ValueError("state fixture is held until its ready gate is published")
            self.check_format(result["format"])
            return result | self.check_running()

    def start(self):
        with locked():
            self.check_format(FORMAT_BYTES[self.read_payload()[0]])
            write_new_file(RUNTIME / "serving.json", json.dumps(self.running_marker()).encode("ascii") + b"\n")

    def seed(self):
        with locked(write=True):
            if self.required_format != 1 or self.fence_token() is not None or os.path.lexists(self.state):
                raise ValueError("seeding requires absent state, no writer fence, and a format-1 release")
            with tempfile.TemporaryDirectory(dir=ROOT, prefix=".state-seed-") as staged:
                directory = Path(staged)
                write_new_file(directory / "records", b"seed-alpha\nseed-beta\n")
                write_new_file(directory / "format", b"1\n")
                write_new_file(directory / "ready", b"ready\n")
                sync_directory(directory)
                directory.rename(self.state)
                sync_directory(ROOT)
            return self.inspect_locked()

    def append(self, record):
        ensure_match(record, RECORD, "fixture record")
        with locked(write=True):
            if self.fence_token() is not None:
                raise ValueError("state fixture writers are fenced")
            self.check_format(FORMAT_BYTES[self.read_payload()[0]])
            self.check_running()
            append_file(self.records_path, (record + "\n").encode("ascii"))
            return {"acknowledged": record}

    def export(self, stage):
        require_private_directory(stage)
        if any(stage.iterdir()):
            raise ValueError("fixture export requires an empty staging directory")
        with locked():
            format_bytes, records = self.read_payload()
            self.check_format(FORMAT_BYTES[format_bytes])
            mode = drill_mode("export-mode", {b"fail\n", b"partial\n"})
            if mode == b"fail\n":
                raise ValueError("fixture export failed by drill request")
            write_new_file(stage / "records", records)
            if mode == b"partial\n":
                # The drill simulates a producer that returns success early.
                sync_directory(stage)
                return
            write_new_file(stage / "format", format_bytes)
            sync_directory(stage)

    def fence(self, token):
        ensure_match(token, TOKEN, "writer fence token")
        with locked(write=True):
            existing = self.fence_token()
            if existing is None:
                with tempfile.TemporaryDirectory(dir=ROOT, prefix=".state-fence-") as directory:
                    staged = Path(directory) / "fence"
                    write_new_file(staged, (token + "\n").encode("ascii"))
                    staged.replace(self.fence_path)
            elif existing != token:
                raise ValueError("state fixture writers are fenced by another operation")
            sync_directory(ROOT)
        return {"fence": token}

    def unfence(self, token):
        ensure_match(token, TOKEN, "writer fence token")
        with migration_locked(), locked(write=True):
            self.check_format(FORMAT_BYTES[self.read_payload()[0]])
            self.check_running()
            existing = self.fence_token()
            if existing is not None:
                if existing != token:
                    raise ValueError("writer fence token differs from the current operation")
                self.fence_path.unlink()
            sync_directory(ROOT)
        return {"fence": None}

    def migrate(self, token):
        ensure_match(token, TOKEN, "writer fence token")
        with migration_locked():
            with locked(write=True):
                if self.required_format != 2 or self.fence_token() != token:
                    raise ValueError("migration requires the format-2 release and its operation's writer fence")
                format_bytes, _ = self.read_payload()
                source_format = FORMAT_BYTES[format_bytes]
                attempt = {"operation": token, "revision": self.revision, "from_format": source_format, "to_format": 2}
                append_file(ROOT / "state-fixture.migrations", json.dumps(attempt).encode("ascii") + b"\n", create=True)
                sync_directory(ROOT)
                if source_format == 2:
                    sync_directory(self.state)
                    return {"format": 2, "changed": False}
                mode = drill_mode("migration-mode", {b"fail\n", b"delay\n"})
                staged = self.state / ".format.stage"
                staged.unlink(missing_ok=True)
                write_new_file(staged, b"2\n")
                sync_directory(self.state)

            if mode == b"delay\n":
                time.sleep(30)
            if mode == b"fail\n":
                raise ValueError("fixture migration stopped before the format switch by drill request")

            with locked(write=True):
                if self.fence_token() != token or self.read_payload()[0] != format_bytes:
                    raise ValueError("fixture state format or writer fence changed while migration was staged")
                if read_file(staged, 2) != b"2\n":
                    raise ValueError("staged fixture state format changed before migration commit")
                staged.replace(self.format_path)
                sync_directory(self.state)
            return {"format": 2, "changed": True}


def main(revision, required_format, arguments):
    parser = argparse.ArgumentParser(prog="homelab-state", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for action in ("seed", "start", "inspect"):
        commands.add_parser(action)
    commands.add_parser("smoke").add_argument("expected_revision", nargs="?")
    commands.add_parser("append").add_argument("record")
    commands.add_parser("export").add_argument("stage", type=Path)
    for action in ("fence", "unfence", "migrate"):
        commands.add_parser(action).add_argument("token")
    options = vars(parser.parse_args(arguments))
    command = options.pop("command")
    try:
        if os.geteuid() != OWNER_UID:
            raise ValueError("root is required for state fixture operations")
        result = getattr(Fixture(revision, required_format), command)(**options)
    except (OSError, ValueError) as error:
        print(f"homelab-state: {error}", file=sys.stderr)
        return 1
    if result is not None:
        print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], int(sys.argv[2]), sys.argv[3:]))
