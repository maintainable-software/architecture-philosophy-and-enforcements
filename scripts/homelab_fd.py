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


def start_from_descriptor(domain, guest, disk, descriptor, recheck, *, paused=False):
    """Domain must be looked up/defined on the still-open association connection.

    libvirt v12.8: virDomainFDAssociate retains the group only for that connection.
    The descriptive file is deliberately absent; never replace it with disk.path.
    See https://libvirt.org/formatdomain.html and virDomainFDAssociate API docs.
    """
    require(not domain.isActive() and not domain.hasManagedSaveImage(0), "Cold start requires a shutoff domain without managed save")
    require((fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE) == os.O_RDWR,
            "QEMU requires the checked writable image descriptor")
    require(identity(os.fstat(descriptor)) == disk["file_identity"], "Startup descriptor differs from the enrolled file")
    source = Path(guest["source"])
    require(not source.exists() and not source.is_symlink(), "Descriptor-only source must stay absent")
    flags = 0
    if paused:
        import libvirt

        flags = libvirt.VIR_DOMAIN_START_PAUSED
    recheck()
    domain.FDAssociate(guest["fdgroup"], [descriptor], 0)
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


def observe_descriptor_disk(domain, disk):
    """Observe the live block graph without offline qemu-img or bypassing locks."""
    blocks = qmp(domain, "query-block")
    matches = [item for item in blocks if item.get("inserted", {}).get("drv") == "qcow2"]
    require(len(matches) == 1, "Expected exactly one live qcow2 root")
    inserted = matches[0]["inserted"]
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
