"""Pinned access to private image paths beneath one attested mounted filesystem."""

from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat

from homelab_disk_state import canonical, identity, require
from homelab_disk_storage import mounted


DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def directory_paths(image_dir, target):
    require(image_dir != target and image_dir.is_relative_to(target),
            "Image directory is outside its mount")
    return [target.joinpath(*image_dir.relative_to(target).parts[:index])
            for index in range(1, len(image_dir.relative_to(target).parts) + 1)]


def descriptor_mount_id(descriptor):
    fields = dict(line.split(":", 1) for line in
                  Path(f"/proc/self/fdinfo/{descriptor}").read_text().splitlines())
    return int(fields["mnt_id"].strip())


def require_absent(parent, name):
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise RuntimeError(f"Unrecorded path appeared at {name}; preserve and reconcile")


def require_trusted_ancestor(info, path):
    require(stat.S_ISDIR(info.st_mode) and info.st_uid in (0, os.geteuid()),
            f"Untrusted mount ancestor: {path}")
    sticky_root = info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
    require(not info.st_mode & 0o022 or sticky_root,
            f"Mount ancestor is writable by other users: {path}")


class ImageSite:
    """Keep the mount and directory capabilities alive for one allocation stage.

    The shared mount can suffer hostile renames. Rewalking detects substitutions;
    held descriptors ensure exclusive file creation and QEMU writes cannot be
    redirected by them. This is not a guarantee of pathname availability.
    """

    def __init__(self, image_dir, mount):
        self.image_dir = canonical(image_dir)
        self.target = canonical(mount["target"])
        self.mount = mount
        self.directories = []
        self.descriptors = []

    def __enter__(self):
        descriptor = self.open_anchor()
        try:
            self.anchor_identity = identity(os.fstat(descriptor))
            self.mount_id = descriptor_mount_id(descriptor)
        except BaseException:
            os.close(descriptor)
            raise
        self.descriptors.append(descriptor)
        return self

    def __exit__(self, *_):
        for descriptor in reversed(self.descriptors):
            os.close(descriptor)
        self.descriptors.clear()

    def open_anchor(self):
        """Only the exact selected filesystem root is exempt from private ancestry."""
        descriptor = os.open("/", DIRECTORY_FLAGS)
        current = Path("/")
        try:
            for name in self.target.parts[1:]:
                require_trusted_ancestor(os.fstat(descriptor), current)
                child = os.open(name, DIRECTORY_FLAGS, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
                current /= name
            info = os.fstat(descriptor)
            require(stat.S_ISDIR(info.st_mode) and info.st_uid in (0, os.geteuid()),
                    "Selected mount root is not owned by root or the operator")
            require(mounted(self.image_dir, self.target) == self.mount,
                    "Mounted volume identity/options changed; preserve and reconcile")
            mount_id = descriptor_mount_id(descriptor)
            entries = [line.split() for line in Path("/proc/self/mountinfo").read_text().splitlines()]
            entries = [entry for entry in entries if entry[0] == str(mount_id)]
            require(len(entries) == 1, "Held filesystem is no longer mounted")
            entry = entries[0]
            unescape = lambda value: re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), value)
            require(entry[2] == self.mount["maj:min"]
                    == f"{os.major(info.st_dev)}:{os.minor(info.st_dev)}"
                    and unescape(entry[3]) == self.mount["fsroot"] == "/"
                    and unescape(entry[4]) == str(self.target),
                    "Held directory is not the selected mounted filesystem root")
            return descriptor
        except BaseException:
            os.close(descriptor)
            raise

    def private_descriptor(self, descriptor, directory=False):
        info = os.fstat(descriptor)
        kind, mode = (stat.S_IFDIR, 0o700) if directory else (stat.S_IFREG, 0o600)
        require(stat.S_IFMT(info.st_mode) == kind and stat.S_IMODE(info.st_mode) == mode
                and info.st_uid == os.geteuid() and info.st_gid == os.getegid()
                and (directory or info.st_nlink == 1),
                "Expected an operator-owned private directory or single-link image; no permissions are repaired")
        require(info.st_dev == self.anchor_identity["device"]
                and descriptor_mount_id(descriptor) == self.mount_id,
                "Image path crosses the selected mount, including a same-device bind mount")
        return identity(info)

    def new_directories(self):
        paths = directory_paths(self.image_dir, self.target)
        # Doctor removes its own directories. Existing unrecorded descendants are
        # never adopted, even if they happen to have suitable owner and modes.
        require_absent(self.descriptors[0], paths[0].name)
        return [dict(path=str(path), identity=None) for path in paths]

    def bind(self, inventory):
        require(inventory["mount_anchor"] == self.anchor_identity,
                "Recorded mount root identity changed; preserve and reconcile")
        self.directories = inventory["directories"]
        for entry in self.directories:
            if entry["identity"] is None:
                require_absent(self.descriptors[-1], Path(entry["path"]).name)
                break
            descriptor = os.open(Path(entry["path"]).name, DIRECTORY_FLAGS, dir_fd=self.descriptors[-1])
            try:
                require(self.private_descriptor(descriptor, directory=True) == entry["identity"],
                        f"Recorded directory identity changed at {entry['path']}")
            except BaseException:
                os.close(descriptor)
                raise
            self.descriptors.append(descriptor)
        self.recheck()

    def recheck(self):
        """Rewalk from the trusted mount path and compare every live held edge."""
        current = self.open_anchor()
        try:
            require(identity(os.fstat(current)) == self.anchor_identity
                    == identity(os.fstat(self.descriptors[0]))
                    and descriptor_mount_id(current) == self.mount_id,
                    "Selected mount root was replaced or remounted during this operation")
            for index, entry in enumerate(self.directories, start=1):
                name = Path(entry["path"]).name
                if entry["identity"] is None:
                    require_absent(current, name)
                    break
                child = os.open(name, DIRECTORY_FLAGS, dir_fd=current)
                os.close(current)
                current = child
                require(self.private_descriptor(current, directory=True) == entry["identity"]
                        == self.private_descriptor(self.descriptors[index], directory=True),
                        f"Image directory was renamed or replaced at {entry['path']}; preserve and reconcile")
        finally:
            os.close(current)

    def create_directories(self, save):
        for entry in self.directories:
            if entry["identity"] is not None:
                continue
            self.recheck()
            parent = self.descriptors[-1]
            name = Path(entry["path"]).name
            os.mkdir(name, mode=0o700, dir_fd=parent)
            descriptor = os.open(name, DIRECTORY_FLAGS, dir_fd=parent)
            try:
                captured = self.private_descriptor(descriptor, directory=True)
                require(not os.listdir(descriptor), "New image directory is nonempty; preserve and reconcile")
            except BaseException:
                os.close(descriptor)
                raise
            self.descriptors.append(descriptor)
            entry["identity"] = captured
            os.fsync(descriptor)
            os.fsync(parent)
            # mkdirat has no returned descriptor. Record the private, empty inode
            # captured after fresh mkdir success, not historical inode provenance.
            save()
            self.recheck()

    def image_name(self, disk):
        path = Path(disk["path"])
        require(path.parent == self.image_dir and path.name not in ("", ".", ".."),
                "Image path is outside the pinned directory")
        return path.name

    def require_absent_image(self, disk):
        name = self.image_name(disk)
        self.recheck()
        if len(self.descriptors) == len(self.directories) + 1:
            require_absent(self.descriptors[-1], name)

    def check_image(self, disk, descriptor):
        self.recheck()
        require(self.private_descriptor(descriptor) == disk["file_identity"],
                "Held image identity differs from its ownership record")
        current = os.open(self.image_name(disk), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                          dir_fd=self.descriptors[-1])
        try:
            require(self.private_descriptor(current) == disk["file_identity"],
                    f"Recorded image was replaced at {disk['path']}; preserve and reconcile")
        finally:
            os.close(current)

    @contextmanager
    def image(self, disk, writable=False):
        """Yield the exact enrolled FD; future libvirt attachment must use this FD.

        In step 1.5, validate proof/inventory, inspect this FD, then associate its
        fdgroup and start the domain on the SAME libvirt connection before close.
        A path in the inventory is never permission to reopen it in libvirt.
        Every cold start must reopen/revalidate/reassociate; fdgroups are transient.
        """
        self.recheck()
        require(len(self.descriptors) == len(self.directories) + 1, "Image directory is incomplete")
        flags = os.O_RDWR if writable else os.O_RDONLY
        descriptor = os.open(self.image_name(disk), flags | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=self.descriptors[-1])
        try:
            self.check_image(disk, descriptor)
            yield descriptor
            self.check_image(disk, descriptor)
        finally:
            os.close(descriptor)

    @contextmanager
    def new_image(self, disk):
        require(disk["phase"] == "planned" and disk["file_identity"] is None,
                "Only an uncreated planned image may be created; recorded images are never recreated")
        self.require_absent_image(disk)
        require(len(self.descriptors) == len(self.directories) + 1, "Image directory is incomplete")
        parent = self.descriptors[-1]
        descriptor = os.open(self.image_name(disk), os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=parent)
        try:
            self.private_descriptor(descriptor)
            # The caller records fstat identity before checking the named edge.
            # A renamed new inode remains preserved and is never initialized twice.
            yield descriptor
        finally:
            os.close(descriptor)

    def available_bytes(self):
        space = os.fstatvfs(self.descriptors[0])
        require(not space.f_flag & os.ST_RDONLY, "Selected image volume became read-only")
        return space.f_bavail * space.f_frsize
