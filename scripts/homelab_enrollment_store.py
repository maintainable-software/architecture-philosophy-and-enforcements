"""Private enrollment custody and atomic publication of public-only target files."""

import ctypes
import errno
import hashlib
import hmac
import json
import os
import stat
import subprocess
import uuid

from homelab_disk_state import (
    REPO, canonical, identity, outside_checkout, private, read_bytes, require,
    safe_ancestors, sync_directory, write_json,
)
from homelab_enrollment_keys import KEY_FILES, PUBLIC_FILES, object_json


NATIVE_FILESYSTEMS = {"ext2", "ext3", "ext4", "btrfs", "xfs", "zfs", "f2fs"}
BUNDLE_FILES = {"record.json"} | {f"keys/{name}" for name in KEY_FILES} | {
    f"public/{name}" for name in PUBLIC_FILES
}
PUBLIC_ROOT = REPO / "infra/targets/lab"


def native_private_site(path):
    canonical(path)
    outside_checkout(path)
    safe_ancestors(path)
    existing = path
    while not existing.exists():
        existing = existing.parent
    result = subprocess.run(
        ["findmnt", "--json", "--target", str(existing), "--output", "FSTYPE,OPTIONS"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=15,
    )
    require(result.returncode == 0, "Cannot verify the private state's native filesystem")
    mounts = json.loads(result.stdout)["filesystems"]
    require(len(mounts) == 1 and mounts[0]["fstype"] in NATIVE_FILESYSTEMS
            and "rw" in mounts[0]["options"].split(","),
            "Enrollment requires writable persistent Linux-native storage with real ownership; "
            "NTFS, FUSE, network filesystems and tmpfs are not accepted")
    if path.exists():
        private(path, directory=True)


def exists(path):
    return path.exists() or path.is_symlink()


def private_directory(path):
    if not exists(path):
        path.mkdir(mode=0o700)
        sync_directory(path.parent)
    private(path, directory=True)


def rename_new(source, destination, *, directory_fd=None):
    """Linux no-replace rename: an unexpected empty directory is also a collision."""
    libc = ctypes.CDLL(None, use_errno=True)
    function = libc.renameat2
    function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    function.restype = ctypes.c_int
    descriptor = -100 if directory_fd is None else directory_fd  # AT_FDCWD
    if function(descriptor, os.fsencode(source), descriptor, os.fsencode(destination), 1) != 0:
        code = ctypes.get_errno()
        require(code != errno.EEXIST, "Enrollment destination appeared unexpectedly; nothing was overwritten")
        raise OSError(code, "Atomic no-replace enrollment publication failed")


def new_private_file(path, data):
    private(path.parent, directory=True)
    require(not exists(path), "Refusing to overwrite an existing enrollment file")
    temporary = path.with_name(f".{path.name}-{uuid.uuid4().hex}.next")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        private(temporary)
        rename_new(temporary, path)
        sync_directory(path.parent)
    finally:
        if exists(temporary):
            temporary.unlink()


def private_files(directory):
    """Read only the fixed bundle schema, checking partial trees before any repair."""
    if not exists(directory):
        return {}
    native_private_site(directory)
    result = {}
    require({item.name for item in directory.iterdir()} <= {"record.json", "keys", "public"},
            "Unexpected private enrollment files; preserve the directory and inspect it")
    if exists(directory / "record.json"):
        result["record.json"] = read_bytes(directory / "record.json")
    for folder, allowed in (("keys", KEY_FILES), ("public", PUBLIC_FILES)):
        path = directory / folder
        if not exists(path):
            continue
        native_private_site(path)
        require({item.name for item in path.iterdir()} <= allowed,
                "Unexpected private enrollment files; preserve the directory and inspect it")
        for item in path.iterdir():
            result[f"{folder}/{item.name}"] = read_bytes(item)
    return result


def validate_record(data, *, complete=True):
    record = object_json(data)
    require(set(record) == {"schema_version", "target", "enrollment_id", "revision", "phase", "public_sha256"}
            and record["schema_version"] == 1 and record["target"] == "lab"
            and record["phase"] in ("preparing", "ready", "published"), "Invalid enrollment custody record")
    value = uuid.UUID(record["enrollment_id"])
    require(value.version == 4 and str(value) == record["enrollment_id"], "Invalid enrollment identity")
    require(isinstance(record["revision"], str) and len(record["revision"]) == 40
            and all(c in "0123456789abcdef" for c in record["revision"]), "Invalid enrollment revision")
    require(not complete or record["phase"] in ("ready", "published"),
            "Identity generation was interrupted before a complete kit existed; preserve it for inspection. "
            "No replacement identity will be generated. Recover only from a matching complete kit")
    hashes = record["public_sha256"]
    require((record["phase"] == "preparing" and hashes is None) or (
        isinstance(hashes, dict) and set(hashes) == PUBLIC_FILES
        and all(isinstance(value, str) and len(value) == 64
                and all(c in "0123456789abcdef" for c in value) for value in hashes.values())
    ), "Invalid public enrollment digests")
    return record


def public_hashes(public):
    return {name: hashlib.sha256(data).hexdigest() for name, data in public.items()}


def bundle(directory, key_tools):
    files = private_files(directory)
    require(set(files) == BUNDLE_FILES,
            "Complete recovery material is unavailable; supply a matching native kit with "
            "just enroll lab --recover --recovery-kit /absolute/kit")
    record = validate_record(files["record.json"])
    public = {name: files[f"public/{name}"] for name in PUBLIC_FILES}
    require(public_hashes(public) == record["public_sha256"], "Private custody record and public bundle disagree")
    key_tools.verify(directory / "keys", public, record["enrollment_id"])
    return record, files, public


def matching_partial(directory, source):
    current = private_files(directory)
    source_record = validate_record(source["record.json"])
    for name, data in current.items():
        if name == "record.json":
            record = validate_record(data, complete=False)
            require(record["enrollment_id"] == source_record["enrollment_id"]
                    and record["revision"] == source_record["revision"]
                    and (record["phase"] == "preparing"
                         or record["public_sha256"] == source_record["public_sha256"]),
                    "Existing private custody belongs to a different enrollment; nothing was overwritten")
        else:
            require(hmac.compare_digest(data, source[name]),
                    f"Existing private file differs from the matching kit: {name}; nothing was overwritten")
    return current


def copy_missing(directory, source):
    current = matching_partial(directory, source)
    private_directory(directory.parent)
    private_directory(directory)
    for name in ("keys", "public"):
        private_directory(directory / name)
    for name in sorted(BUNDLE_FILES - {"record.json"}):
        if name not in current:
            new_private_file(directory / name, source[name])
    if "record.json" not in current:
        new_private_file(directory / "record.json", source["record.json"])
    elif validate_record(current["record.json"], complete=False)["phase"] == "preparing":
        write_json(directory / "record.json", validate_record(source["record.json"]))


class PublicSite:
    """Only the fixed lab namespace is writable; publish from held directories."""

    def __init__(self):
        self.descriptors = []

    def __enter__(self):
        # The checkout may be on the accepted shared NTFS mount. It receives no
        # private material. Hold the opened directory chain to prevent redirection.
        self.open_directory(REPO)
        for name in ("infra", "targets", "lab"):
            if not self.child_exists(name):
                break
            self.open_directory(self.descriptors[-1][0] / name, name)
        return self

    def __exit__(self, *_args):
        for _, descriptor in reversed(self.descriptors):
            os.close(descriptor)

    @property
    def fd(self):
        return self.descriptors[-1][1]

    def open_directory(self, path, name=None):
        descriptor = os.open(path if name is None else name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                             dir_fd=None if name is None else self.fd)
        self.descriptors.append((path, descriptor))
        self.recheck()

    def recheck(self):
        for path, descriptor in self.descriptors:
            canonical(path)
            require(identity(path.lstat()) == identity(os.fstat(descriptor)),
                    "Target directory changed while enrolling")

    def child_exists(self, name):
        try:
            os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False

    def ensure(self):
        for path in (REPO / "infra", REPO / "infra/targets", PUBLIC_ROOT):
            if path in [item[0] for item in self.descriptors]:
                continue
            self.recheck()
            if not self.child_exists(path.name):
                os.mkdir(path.name, mode=0o755, dir_fd=self.fd)
                os.fsync(self.fd)
            self.open_directory(path, path.name)
        self.recheck()

    def directories(self):
        if self.descriptors[-1][0] != PUBLIC_ROOT:
            return set()
        return {name for name in os.listdir(self.fd) if name == "enrollment" or name.startswith(".enrollment-")}

    def read(self, name):
        if name not in self.directories():
            return None
        self.recheck()
        descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fd)
        try:
            require(set(os.listdir(descriptor)) <= PUBLIC_FILES, "Unexpected files in public enrollment directory")
            result = {}
            for filename in os.listdir(descriptor):
                child = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
                with os.fdopen(child, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                            "Public enrollment must contain regular files without links")
                    data = stream.read(1024 * 1024 + 1)
                    require(len(data) <= 1024 * 1024, "Public enrollment file is too large")
                    result[filename] = data
            return result
        finally:
            os.close(descriptor)

    def matches(self, public, enrollment_id, *, recovering=False):
        staging = f".enrollment-{enrollment_id}"
        allowed = {"enrollment", staging} if recovering else {"enrollment"}
        require(self.directories() <= allowed,
                "Interrupted or unexpected public enrollment staging exists; inspect and use --recover")
        for name in self.directories():
            current = self.read(name)
            require(all(hmac.compare_digest(data, public[filename]) for filename, data in current.items()),
                    "Public enrollment differs from this recovery kit; nothing was overwritten")
            require(recovering or set(current) == PUBLIC_FILES,
                    "Public enrollment is incomplete; use --recover with its matching kit")

    def publish(self, public, enrollment_id):
        require(set(public) == PUBLIC_FILES, "Only the three public enrollment artifacts may be published")
        self.ensure()
        self.matches(public, enrollment_id, recovering=True)
        staging = f".enrollment-{enrollment_id}"
        final = self.read("enrollment")
        if final is not None:
            require(staging not in self.directories(), "Both final and staged enrollment exist; preserve and inspect")
            name, current = "enrollment", final
        else:
            name = staging
            if name not in self.directories():
                os.mkdir(name, mode=0o755, dir_fd=self.fd)
                os.fsync(self.fd)
            current = self.read(name)
        descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fd)
        try:
            for filename in sorted(PUBLIC_FILES - set(current)):
                self.recheck()
                child = os.open(filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644,
                                dir_fd=descriptor)
                with os.fdopen(child, "wb") as stream:
                    stream.write(public[filename])
                    stream.flush()
                    os.fsync(stream.fileno())
                os.fsync(descriptor)
            self.recheck()
            require(self.read(name) == public, "Published enrollment changed before completion")
            if name == staging:
                rename_new(staging, "enrollment", directory_fd=self.fd)
                os.fsync(self.fd)
            require(self.read("enrollment") == public, "Published enrollment changed after publication")
        finally:
            os.close(descriptor)
