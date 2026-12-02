"""A bounded disposable proof of the production FD bridge, before enrolled disks are touched."""

import hashlib
import os
from pathlib import Path
import re
import time
import uuid
import xml.etree.ElementTree as ET

from homelab_disk_state import (
    RUN_ID, canonical, identity, private, read_bytes, read_json, require, same_identity,
    sync_directory, write_json,
)
from homelab_disk_storage import command, inspect_image
from homelab_domain import exact_source
from homelab_enrollment_store import private_directory
from homelab_fd import connection, observe_descriptor_disk, qmp, start_from_descriptor
from homelab_network import OWNER_NS


def smoke_xml(record):
    root = ET.Element("domain", type="kvm")
    ET.SubElement(root, "name").text = record["name"]
    ET.SubElement(root, "uuid").text = record["uuid"]
    ET.SubElement(ET.SubElement(root, "metadata"), f"{{{OWNER_NS}}}fd-smoke", token=record["token"], operation=record["operation"])
    ET.SubElement(root, "memory", unit="MiB").text = "128"
    ET.SubElement(root, "vcpu").text = "1"
    ET.SubElement(ET.SubElement(root, "os"), "type", arch="x86_64", machine="pc-q35-11.1").text = "hvm"
    ET.SubElement(root, "on_poweroff").text = "destroy"
    ET.SubElement(root, "on_crash").text = "destroy"
    devices = ET.SubElement(root, "devices")
    disk = ET.SubElement(devices, "disk", type="file", device="disk")
    ET.SubElement(disk, "driver", name="qemu", type="qcow2", cache="writeback", io="threads")
    ET.SubElement(disk, "source", file=record["source"], fdgroup=record["fdgroup"])
    ET.SubElement(disk, "backingStore")
    ET.SubElement(disk, "target", dev="vda", bus="virtio")
    ET.SubElement(disk, "serial").text = record["disk"]["serial"]
    ET.SubElement(devices, "controller", type="usb", model="none")
    ET.SubElement(devices, "memballoon", model="none")
    return ET.tostring(root, encoding="unicode")


def verify_smoke_domain(domain, record):
    require(domain.UUIDString() == record["uuid"] and domain.name() == record["name"]
            and domain.isPersistent() and not domain.autostart() and not domain.hasManagedSaveImage(0),
            "Disposable domain identity changed; no cleanup attempted")
    root = ET.fromstring(domain.XMLDesc(0))
    owner = root.find(f"./metadata/{{{OWNER_NS}}}fd-smoke")
    images = root.findall("./devices/disk")
    require(owner is not None and owner.attrib == dict(token=record["token"], operation=record["operation"])
            and len(images) == 1
            and images[0].findtext("serial") == record["disk"]["serial"]
            and not root.findall("./devices/interface") and not root.findall("./devices/filesystem")
            and not root.findall("./devices/hostdev"), "Disposable domain ownership/devices changed")
    exact_source(images[0].find("source"), dict(file=record["source"], fdgroup=record["fdgroup"]))
    require(not Path(record["source"]).exists() and not Path(record["source"]).is_symlink(),
            "Disposable descriptive filename must remain absent")


def quit_paused(domain, record):
    import libvirt

    verify_smoke_domain(domain, record)
    require(domain.state(0)[0] == libvirt.VIR_DOMAIN_PAUSED,
            "Disposable proof guest unexpectedly executed; preserve it for inspection")
    # No guest instruction was executed. QMP quit orderly closes/flushed QEMU's
    # block graph; this is disposable-process cleanup, not guest ACPI evidence.
    try:
        qmp(domain, "quit")
    except libvirt.libvirtError:
        pass  # The monitor may close before the empty success reply arrives.
    deadline = time.monotonic() + 15
    while domain.isActive() and time.monotonic() < deadline:
        time.sleep(0.1)
    require(not domain.isActive(), "Paused disposable QEMU did not exit; preserve resources for reconciliation")


def require_missing_group_refusal(error, fdgroup):
    import libvirt

    expected = f"invalid argument: file descriptor group '{fdgroup}' was not associated with the domain"
    require(error is not None and error.get_error_code() == libvirt.VIR_ERR_INVALID_ARG
            and error.get_error_message() == expected,
            "Unassociated startup did not fail specifically for its missing FD group")


def fd_smoke(state, operation, report_dir, revision):
    import libvirt

    token = uuid.uuid4().hex
    directory = report_dir / ("fd-smoke-" + token)
    private_directory(directory)
    path = directory / "synthetic.qcow2"
    record = dict(token=token, operation=operation, revision=revision, uuid=str(uuid.uuid4()),
                  name="homelab-fd-smoke-" + token[:16], source=str(directory / "deliberately-absent.qcow2"),
                  fdgroup="smoke_" + token, status="planned", boots=[])
    record["disk"] = dict(path=str(path), file_identity=None, logical_bytes=16 * 1024**2,
                          allocation_id=str(uuid.uuid4()), serial="hfd-" + token[:16])
    record_path = directory / "record.json"
    save = lambda: write_json(record_path, record)
    save()  # All persistent object identities precede creation.
    descriptor = None
    domain = None
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        record["disk"]["file_identity"] = identity(os.fstat(descriptor))
        os.fsync(descriptor)
        sync_directory(directory)
        save()
        command("qemu-img", "create", "-f", "qcow2", "-o", "preallocation=off,lazy_refcounts=off",
                f"/proc/self/fd/{descriptor}", str(record["disk"]["logical_bytes"]), descriptors=(descriptor,))
        inspect_image(record["disk"], descriptor, fresh=True)
        # A known synthetic sector proves QEMU sees the supplied image, beyond
        # the FD graph's shape. No enrolled image is opened or modified here.
        pattern = 0x5A
        command("qemu-io", "-f", "qcow2", "-c", f"write -P {pattern} 0 4096",
                f"/proc/self/fd/{descriptor}", descriptors=(descriptor,))
        os.fsync(descriptor)

        def recheck():
            same_identity(path, record["disk"]["file_identity"])
            require(identity(os.fstat(descriptor)) == record["disk"]["file_identity"], "Disposable image descriptor changed")

        # A fresh connection on each cold boot proves an old association cannot
        # accidentally satisfy a later start.
        for boot in range(2):
            with connection() as conn:
                matches = [item for item in conn.listAllDomains(0)
                           if item.UUIDString() == record["uuid"] or item.name() == record["name"]]
                if boot == 0:
                    require(not matches, "Disposable UUID/name collision")
                    domain = conn.defineXML(smoke_xml(record))
                else:
                    require(len(matches) == 1, "Disposable domain vanished between cold boots")
                    domain = matches[0]
                verify_smoke_domain(domain, record)
                require(not domain.isActive(), "Disposable domain is already active")
                failed = None
                try:
                    domain.createWithFlags(libvirt.VIR_DOMAIN_START_PAUSED)
                except libvirt.libvirtError as error:
                    failed = error
                require_missing_group_refusal(failed, record["fdgroup"])
                require(not domain.isActive(), "Unassociated startup unexpectedly created a process")
                start_from_descriptor(domain, record, record["disk"], descriptor, recheck, paused=True)
                verify_smoke_domain(domain, record)
                observed = observe_descriptor_disk(domain, record["disk"])
                result = qmp(domain, "human-monitor-command", {
                    "command-line": f"qemu-io {observed['root_node']} \"read -P {pattern} 0 4096\"",
                })
                require(isinstance(result, str) and "read 4096/4096 bytes" in result and "pattern verification failed" not in result,
                        "QEMU did not read the known synthetic sector through the associated FD")
                record["boots"].append(dict(number=boot + 1, missing_group_refused=True, graph=observed,
                                            descriptor_identity=identity(os.fstat(descriptor)), synthetic_sector_verified=True))
                save()
                quit_paused(domain, record)
                inspect_image(record["disk"], descriptor)
                if boot == 1:
                    verify_smoke_domain(domain, record)
                    domain.undefine()
                    require(not any(item.UUIDString() == record["uuid"] for item in conn.listAllDomains(0)),
                            "Disposable domain was not removed")
                domain = None
        recheck()
        os.close(descriptor)
        descriptor = None
        path.unlink()
        sync_directory(directory)
        record.update(status="verified", image_removed=True, domain_removed=True, descriptive_path_absent=True)
        save()
        return dict(evidence=str(record_path), boots=2, enrolled_disks_opened=False)
    except BaseException as error:
        # Do not silently erase counterevidence or seize a changed resource.
        record.update(status="needs-reconciliation", error=type(error).__name__ + ": " + str(error)[:2048])
        save()
        raise
    finally:
        if descriptor is not None:
            os.close(descriptor)


def retire_failed_smoke(state, source_run, expected_uuid, confirmed_xml, operation, report_dir):
    """Retire only an unbooted, reconciled disposable definition; keep all evidence."""
    import libvirt

    require(RUN_ID.fullmatch(source_run) and source_run != operation, "Select an earlier smoke operation")
    source_directory = state / "operations" / source_run
    private(source_directory, directory=True)
    source_operation = read_json(source_directory / "record.json")
    require(source_operation.get("id") == source_run and source_operation.get("operation") == "lab-fd-smoke"
            and source_operation.get("status") == "incomplete",
            "Retirement requires an original smoke operation reconciled incomplete")
    records = list(source_directory.glob("fd-smoke-*/record.json"))
    require(len(records) == 1, "Original operation must contain exactly one disposable record")
    record_path = records[0]
    directory = record_path.parent
    private(directory, directory=True)
    record = read_json(record_path)
    token = record["token"]
    require(re.fullmatch(r"[0-9a-f]{32}", token) and directory.name == "fd-smoke-" + token
            and str(uuid.UUID(expected_uuid)) == expected_uuid == record["uuid"]
            and record.get("operation") == source_run and record.get("status") == "needs-reconciliation"
            and record.get("boots") == [] and record.get("name") == "homelab-fd-smoke-" + token[:16]
            and record.get("fdgroup") == "smoke_" + token
            and record.get("source") == str(directory / "deliberately-absent.qcow2"),
            "Disposable record does not match the confirmed unbooted fixture")
    disk = record["disk"]
    path = directory / "synthetic.qcow2"
    require(disk.get("path") == str(path) and disk.get("logical_bytes") == 16 * 1024**2
            and disk.get("serial") == "hfd-" + token[:16], "Unexpected disposable image record")
    confirmed_xml = canonical(confirmed_xml)
    require(confirmed_xml.is_relative_to(state / "reports") or confirmed_xml.is_relative_to(source_directory),
            "Confirmed XML must be retained in private operator evidence")
    expected_xml = read_bytes(confirmed_xml).decode()
    normalized_xml = ET.canonicalize(expected_xml, strip_text=True, rewrite_prefixes=True)
    proof_path = report_dir / "fd-smoke-retirement.json"
    proof = dict(source_operation=source_run, source_record=str(record_path), uuid=expected_uuid,
                 confirmed_xml=str(confirmed_xml), confirmed_xml_sha256=hashlib.sha256(expected_xml.encode()).hexdigest(),
                 retained_image=disk, status="planned")

    with connection() as conn:
        matches = [domain for domain in conn.listAllDomains(0)
                   if domain.UUIDString() == expected_uuid or domain.name() == record["name"]]
        require(len(matches) == 1, "Disposable UUID/name is absent or collides; no retirement attempted")
        domain = matches[0]

        def recheck():
            verify_smoke_domain(domain, record)
            require(not domain.isActive() and domain.state(0)[0] == libvirt.VIR_DOMAIN_SHUTOFF,
                    "Disposable must remain shut off; retirement never stops a guest")
            current_xml = domain.XMLDesc(libvirt.VIR_DOMAIN_XML_INACTIVE)
            require(ET.canonicalize(current_xml, strip_text=True, rewrite_prefixes=True) == normalized_xml,
                    "Disposable XML differs from the confirmed failure evidence")
            same_identity(path, disk["file_identity"])

        recheck()
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            require(identity(os.fstat(descriptor)) == disk["file_identity"], "Disposable image changed while opening")
            proof["image_identity"] = identity(os.fstat(descriptor))
            write_json(proof_path, proof)  # Durable intent precedes the only mutation.
            recheck()
            domain.undefine()
            require(not any(item.UUIDString() == expected_uuid or item.name() == record["name"]
                            for item in conn.listAllDomains(0)), "Disposable definition remains after retirement")
            same_identity(path, disk["file_identity"])
            require(identity(os.fstat(descriptor)) == disk["file_identity"], "Retained disposable image changed")
        finally:
            os.close(descriptor)
    proof.update(status="verified", domain_removed=True, image_retained=True, original_evidence_retained=True)
    write_json(proof_path, proof)
    return dict(evidence=str(proof_path), source_operation=source_run, uuid=expected_uuid,
                domain_removed=True, image_retained=True, enrolled_disks_opened=False)
