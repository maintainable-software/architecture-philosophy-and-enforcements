"""The only enrolled-image startup bridge: associate a checked FD and start on one connection."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re

from homelab_disk_state import identity, require


@contextmanager
def connection():
    import libvirt

    # Failures are reported through bounded operation reports, without libvirt's
    # default unsolicited stderr dump of paths/XML.
    libvirt.registerErrorHandler(lambda _context, _error: None, None)
    conn = libvirt.open("qemu:///system")
    require(conn is not None, "Cannot connect to system libvirt")
    try:
        yield conn
    finally:
        conn.close()


def start_from_descriptor(domain, guest, disk, descriptor, recheck, *, paused=False, backup=None):
    """Domain must be looked up/defined on the still-open association connection.

    libvirt v12.8: virDomainFDAssociate retains the group only for that connection.
    The descriptive file is deliberately absent; never replace it with disk.path.
    See https://libvirt.org/formatdomain.html and virDomainFDAssociate API docs.
    """
    require(not domain.isActive() and not domain.hasManagedSaveImage(0), "Cold start requires a shutoff domain without managed save")
    attachments = [(guest, disk, descriptor)]
    if backup is not None:
        attachments.append(backup)
    for spec, owned, fd in attachments:
        require((fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE) == os.O_RDWR,
                "QEMU requires the checked writable image descriptor")
        require(identity(os.fstat(fd)) == owned["file_identity"], "Startup descriptor differs from the enrolled file")
        source = Path(spec["source"])
        require(not source.exists() and not source.is_symlink(), "Descriptor-only source must stay absent")
    flags = 0
    if paused:
        import libvirt

        flags = libvirt.VIR_DOMAIN_START_PAUSED
    recheck()
    for spec, _, fd in attachments:
        domain.FDAssociate(spec["fdgroup"], [fd], 0)
    domain.createWithFlags(flags)
    recheck()  # A hostile rename cannot redirect the FD; retain the VM on detected drift.
    require(domain.isActive(), "Descriptor-bound domain did not start")


def qmp(domain, execute, arguments=None):
    import libvirt_qemu

    request = dict(execute=execute)
    if arguments is not None:
        request["arguments"] = arguments
    reply = json.loads(libvirt_qemu.qemuMonitorCommand(domain, json.dumps(request), 0))
    require("return" in reply and "error" not in reply, f"QEMU monitor rejected {execute}")
    return reply["return"]


def observe_descriptor_disk(domain, disk, backup=None):
    """Observe the live block graph without offline qemu-img or bypassing locks."""
    blocks = qmp(domain, "query-block")
    matches = [item for item in blocks if item.get("inserted", {}).get("drv") == "qcow2"]
    require(len(matches) == (2 if backup is not None else 1), "Unexpected number of live qcow2 disks")
    if backup is None:
        return observe_block(domain, disk, matches[0]["inserted"])
    by_device = {item.get("qdev"): item["inserted"] for item in matches}
    devices = [f"/machine/peripheral/virtio-disk{index}/virtio-backend" for index in range(2)]
    require(set(by_device) == set(devices), "QEMU block graph disagrees with the builder disk targets")
    root = observe_block(domain, disk, by_device[devices[0]])
    root["backup"] = observe_block(domain, backup, by_device[devices[1]])
    require(root["filename"] != root["backup"]["filename"], "Builder root and backup share a QEMU FD set")
    return root


def observe_block(domain, disk, inserted):
    filename = inserted.get("file", "")
    require(re.fullmatch(r"/dev/fdset/[0-9]+", filename) and inserted.get("ro") is False
            and inserted.get("image", {}).get("virtual-size") == disk["logical_bytes"]
            and not inserted.get("image", {}).get("backing-filename"),
            "Live root did not use a writable standalone descriptor-backed image of the recorded size")
    fdset_id = int(filename.rsplit("/", 1)[1])
    fdsets = [item for item in qmp(domain, "query-fdsets") if item.get("fdset-id") == fdset_id]
    require(len(fdsets) == 1 and len(fdsets[0].get("fds", [])) == 1, "QEMU root FD set is missing or ambiguous")
    nodes = qmp(domain, "query-named-block-nodes")
    files = [node for node in nodes if node.get("drv") == "file" and node.get("file") == filename]
    require(len(files) == 1 and files[0].get("ro") is False, "QEMU file node is not the expected writable FD")
    return dict(filename=filename, fdset=fdsets[0], file_node=files[0]["node-name"],
                root_node=inserted["node-name"], logical_bytes=inserted["image"]["virtual-size"],
                serial=disk["serial"], allocation_id=disk["allocation_id"])
