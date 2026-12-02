"""Private, durable operator records used by the disk allocator."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import uuid


REPO = Path(__file__).resolve().parent.parent
RUN_ID = re.compile(r"run-[A-Za-z0-9]{10}")
IDENTITY_KEYS = ("device", "inode", "kind", "uid", "gid", "mode")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def canonical(path):
    path = Path(path)
    require(path.is_absolute() and path.resolve() == path,
            f"Use a canonical absolute path without symlinks: {path}")
    # resolve() alone would accept a dangling symlink to the same spelling.
    for item in (path, *path.parents):
        require(not item.is_symlink(), f"Symlink is not allowed: {item}")
    return path


def outside_checkout(path):
    require(not path.is_relative_to(REPO) and not path.is_relative_to("/nix/store")
            and not any((item / ".git").exists() for item in (path, *path.parents)),
            f"Keep operator records and images outside Git and /nix/store: {path}")


def safe_ancestors(path):
    canonical(path)
    for item in reversed(path.parents):
        if not item.exists():
            continue
        info = item.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid in (0, os.geteuid()),
                f"Untrusted parent directory: {item}")
        sticky_root = info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
        require(not info.st_mode & 0o022 or sticky_root,
                f"Parent is writable by other users: {item}")


def identity(info):
    return dict(device=info.st_dev, inode=info.st_ino, kind=stat.S_IFMT(info.st_mode),
                uid=info.st_uid, gid=info.st_gid, mode=stat.S_IMODE(info.st_mode))


def private(path, directory=False):
    safe_ancestors(path)
    info = path.lstat()
    kind, mode = (stat.S_IFDIR, 0o700) if directory else (stat.S_IFREG, 0o600)
    require(stat.S_IFMT(info.st_mode) == kind and stat.S_IMODE(info.st_mode) == mode
            and info.st_uid == os.geteuid() and info.st_gid == os.getegid(),
            f"Expected operator-owned {'0700 directory' if directory else '0600 file'}: {path}; "
            "existing permissions are never changed automatically")
    require(directory or info.st_nlink == 1, f"Hard-linked file is not allowed: {path}")
    return identity(info)


def same_identity(path, expected, directory=False):
    actual = private(path, directory)
    require(actual == expected, f"Recorded identity changed at {path}; preserve it and reconcile")
    return actual


def read_bytes(path):
    before = private(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        require(identity(os.fstat(stream.fileno())) == before, f"File changed while opening {path}")
        data = stream.read(4 * 1024**2 + 1)
    require(len(data) <= 4 * 1024**2, f"Operator record is unexpectedly large: {path}")
    return data


def read_json(path):
    value = json.loads(read_bytes(path))
    require(isinstance(value, dict), f"Expected a JSON object in {path}")
    return value


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_json(path, value):
    """Publish an fsynced record atomically; never reuse an abandoned temporary file."""
    private(path.parent, directory=True)
    before = private(path) if path.exists() or path.is_symlink() else None
    temporary = path.with_name(f".{path.name}-{uuid.uuid4().hex}.next")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    private(temporary)
    if before is not None:
        same_identity(path, before)
    else:
        require(not path.exists() and not path.is_symlink(), f"Record appeared unexpectedly: {path}")
    os.replace(temporary, path)
    sync_directory(path.parent)


def state_directory():
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    state = canonical(Path(base) / "nixos-homelab")
    outside_checkout(state)
    # A successful doctor already created these. Do not repair or adopt unsafe state.
    private(state, directory=True)
    private(state / "operations", directory=True)
    return state


def operation_context(state):
    """Validate the existing journal lock before composing inside a future lab-up."""
    run_id = os.environ.get("HOMELAB_OPERATION_ID", "")
    require(RUN_ID.fullmatch(run_id), "Missing or invalid inherited operation ID")
    operations = state / "operations"
    run = operations / run_id
    private(run, directory=True)
    observation = run / "observation.txt"
    require(os.environ.get("HOMELAB_OBSERVATION_FILE") == str(observation),
            "Observation path does not belong to this operation")
    private(observation)
    require(read_bytes(operations / "current").decode().strip() == run_id,
            "Inherited operation is not the current journal operation")
    record = read_json(run / "record.json")
    require(record.get("id") == run_id and record.get("status") == "started",
            "Inherited journal operation is not active")
    require(identity(os.fstat(9)) == private(operations, directory=True),
            "Descriptor 9 is not the operator journal directory")
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return run_id, observation


def journal_ready(state):
    operations = state / "operations"
    run_id = read_bytes(operations / "current").decode().strip()
    require(RUN_ID.fullmatch(run_id), "Invalid current journal operation ID")
    run = operations / run_id
    private(run, directory=True)
    record = read_json(run / "record.json")
    require(record.get("id") == run_id and record.get("status") in ("verified", "incomplete"),
            f"Reconcile {run_id} against the actual lab before another operation")


@contextmanager
def read_lock(state):
    descriptor = os.open(state / "operations", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("Operation journal is busy; inspect the active command") from error
        yield
    finally:
        os.close(descriptor)
