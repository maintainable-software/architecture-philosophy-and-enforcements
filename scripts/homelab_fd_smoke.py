"""A bounded disposable proof of the production FD bridge, before enrolled disks are touched."""

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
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


def require_prelaunch(domain, record):
    import libvirt

    verify_smoke_domain(domain, record)
    require(domain.isActive() and tuple(domain.state(0)) == (libvirt.VIR_DOMAIN_PAUSED, libvirt.VIR_DOMAIN_PAUSED_USER),
            "Disposable proof guest unexpectedly executed; preserve it for inspection")
    status = qmp(domain, "query-status")
    require(status.get("status") == "prelaunch" and status.get("running") is False,
            "Disposable QEMU must remain paused before any guest instruction")
    return status


def quit_paused(domain, record):
    import libvirt

    require_prelaunch(domain, record)
    # No guest instruction was executed. QMP quit orderly closes/flushes QEMU's
    # block graph; this is disposable-process cleanup, not guest ACPI evidence.
    try:
        qmp(domain, "quit")
    except libvirt.libvirtError:
        pass  # The monitor may close before the empty success reply arrives.
    deadline = time.monotonic() + 15
    while domain.isActive() and time.monotonic() < deadline:
        time.sleep(0.1)
    require(not domain.isActive(), "Paused disposable QEMU did not exit; preserve resources for reconciliation")
    require(domain.state(0)[0] == libvirt.VIR_DOMAIN_SHUTOFF, "Disposable QEMU did not reach shutoff state")


def observe_smoke_graph(domain, disk):
    """The disposable has exactly one connected qcow2 -> file -> FD graph."""
    observed = observe_descriptor_disk(domain, disk)
    require(all(re.fullmatch(r"[A-Za-z0-9._-]+", observed[key]) for key in ("root_node", "file_node")),
            "Unexpected disposable QEMU node name")
    nodes = qmp(domain, "query-named-block-nodes")
    roots = [node for node in nodes if node.get("node-name") == observed["root_node"]]
    files = [node for node in nodes if node.get("node-name") == observed["file_node"]]
    require(len(nodes) == 2 and len(roots) == len(files) == 1
            and roots[0].get("drv") == "qcow2" and roots[0].get("ro") is False
            and roots[0].get("children") == [{"child": "file", "node-name": observed["file_node"]}]
            and files[0].get("drv") == "file" and files[0].get("ro") is False
            and files[0].get("file") == observed["filename"] and files[0].get("children") == [],
            "Disposable QEMU block graph is not the exact connected standalone image")
    return observed


def observe_smoke_backend(domain, observed):
    """Bind the sole disposable virtio backend to the already checked FD graph."""
    blocks = qmp(domain, "query-block")
    # This fixture has one virtio vda disk, whose libvirt alias is virtio-disk0.
    # Only the full child QOM path names its existing BlockBackend; selecting
    # the format node creates another writer, and the parent alias has no backend.
    backend = "/machine/peripheral/virtio-disk0/virtio-backend"
    require(len(blocks) == 1 and blocks[0].get("qdev") == backend
            and blocks[0].get("inserted", {}).get("node-name") == observed["root_node"]
            and blocks[0].get("inserted", {}).get("file") == observed["filename"]
            and blocks[0].get("inserted", {}).get("drv") == "qcow2"
            and blocks[0].get("inserted", {}).get("ro") is False,
            "Disposable backend does not uniquely match its checked descriptor graph")
    require(qmp(domain, "qom-get", dict(path=backend, property="drive")) == observed["root_node"],
            "Disposable backend drive differs from its checked root")
    return backend


def read_smoke_sector(domain, record, descriptor, recheck, directory):
    """Decode only after QEMU exits, using the original held input FD and an owned output FD."""
    require(not domain.isActive(), "Offline sector capture requires an inactive disposable")
    recheck()
    require(identity(os.fstat(descriptor)) == record["disk"]["file_identity"], "Sector input descriptor changed")
    require(not Path(record["source"]).exists() and not Path(record["source"]).is_symlink(),
            "Disposable descriptive filename must remain absent")
    # qemu-img diagnostics are text; image bytes go only to this private capture.
    # No -U/shared-lock bypass and no image filename fallback are permitted.
    with tempfile.TemporaryFile(dir=directory) as capture:
        capture_identity = identity(os.fstat(capture.fileno()))
        command("qemu-img", "dd", "-f", "qcow2", f"if=/proc/self/fd/{descriptor}",
                f"of=/proc/self/fd/{capture.fileno()}", "bs=4096", "count=1",
                descriptors=(descriptor, capture.fileno()))
        require(identity(os.fstat(capture.fileno())) == capture_identity, "Sector capture descriptor changed")
        require(os.fstat(capture.fileno()).st_size == 4096, "QEMU image capture must contain exactly 4096 bytes")
        contents = os.pread(capture.fileno(), 4097, 0)
    recheck()
    require(not domain.isActive(), "Disposable restarted during offline sector capture")
    return contents


def verify_smoke_sector(contents, expected, rejected):
    require(contents == bytes([expected]) * 4096,
            f"Disposable sector does not contain exactly 4096 bytes of pattern {expected}")
    require(rejected and all(value != expected and contents != bytes([value]) * 4096 for value in rejected),
            "Disposable sector negative controls did not reject previous/wrong patterns")
    return dict(bytes=len(contents), pattern=expected, sha256=hashlib.sha256(contents).hexdigest(),
                rejected_patterns=list(rejected))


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

        def recheck():
            same_identity(path, record["disk"]["file_identity"])
            require(identity(os.fstat(descriptor)) == record["disk"]["file_identity"], "Disposable image descriptor changed")
            require(not Path(record["source"]).exists() and not Path(record["source"]).is_symlink(),
                    "Disposable descriptive filename must remain absent")

        # A fresh connection on each cold boot proves an old association cannot
        # accidentally satisfy a later start. Only QEMU writes either marker.
        previous = 0
        for boot, pattern in enumerate((0x5A, 0xA5), start=1):
            with connection() as conn:
                matches = [item for item in conn.listAllDomains(0)
                           if item.UUIDString() == record["uuid"] or item.name() == record["name"]]
                if boot == 1:
                    require(not matches, "Disposable UUID/name collision")
                    domain = conn.defineXML(smoke_xml(record))
                else:
                    require(len(matches) == 1, "Disposable domain vanished between cold boots")
                    domain = matches[0]
                verify_smoke_domain(domain, record)
                require(not domain.isActive(), "Disposable domain is already active")
                before = verify_smoke_sector(read_smoke_sector(domain, record, descriptor, recheck, directory),
                                             previous, (pattern, previous ^ 1))
                record["attempt"] = dict(number=boot, status="before-start", sector_before=before,
                                         expected_after=pattern, descriptor_identity=identity(os.fstat(descriptor)))
                save()
                failed = None
                try:
                    domain.createWithFlags(libvirt.VIR_DOMAIN_START_PAUSED)
                except libvirt.libvirtError as error:
                    failed = error
                require_missing_group_refusal(failed, record["fdgroup"])
                require(not domain.isActive(), "Unassociated startup unexpectedly created a process")
                record["attempt"]["missing_group_refused"] = True
                save()
                start_from_descriptor(domain, record, record["disk"], descriptor, recheck, paused=True)
                require_prelaunch(domain, record)
                observed = observe_smoke_graph(domain, record["disk"])
                backend = observe_smoke_backend(domain, observed)
                record["attempt"].update(status="paused-before-write", graph=observed, backend=backend)
                save()
                recheck()
                # This HMP command's text output is not delivered over QMP on
                # the observed QEMU. An empty reply proves no content at all.
                result = qmp(domain, "human-monitor-command", {
                    "command-line": f"qemu-io -d {backend} \"write -P {pattern} 0 4096\"",
                })
                require(isinstance(result, str) and not result.strip(), "Disposable HMP write returned a diagnostic or invalid reply")
                require_prelaunch(domain, record)
                require(observe_smoke_backend(domain, observed) == backend, "Disposable backend changed before flush")
                flushed = qmp(domain, "human-monitor-command", {
                    "command-line": f"qemu-io -d {backend} \"flush\"",
                })
                require(isinstance(flushed, str) and not flushed.strip(), "Disposable HMP flush returned a diagnostic or invalid reply")
                require(observe_smoke_graph(domain, record["disk"]) == observed, "Disposable graph changed during marker write")
                require(observe_smoke_backend(domain, observed) == backend, "Disposable backend changed during marker write")
                record["attempt"].update(status="write-and-flush-requested", write_reply=result, flush_reply=flushed)
                save()
                quit_paused(domain, record)
                recheck()
                after = verify_smoke_sector(read_smoke_sector(domain, record, descriptor, recheck, directory),
                                            pattern, (previous, pattern ^ 1))
                inspect_image(record["disk"], descriptor)
                record["attempt"].update(status="verified-after-exit", sector_after=after,
                                         synthetic_sector_verified=True, qemu_exited=True)
                record["boots"].append(record.pop("attempt"))
                save()
                previous = pattern
                if boot == 2:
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


def retire_failed_smoke(state, source_run, expected_uuid, confirmed_xml, operation, report_dir, *,
                        paused_prelaunch=False, confirmed_live_xml=None, confirmed_proof=None):
    """Retire a reconciled disposable; stopping prelaunch QEMU needs separate exact evidence."""
    import libvirt

    require(bool(confirmed_live_xml) == bool(confirmed_proof) == paused_prelaunch,
            "Paused retirement requires its explicit option, live XML and reconciliation proof together")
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
            "Disposable record does not match the confirmed fixture without completed proof boots")
    disk = record["disk"]
    path = directory / "synthetic.qcow2"
    require(disk.get("path") == str(path) and disk.get("logical_bytes") == 16 * 1024**2
            and disk.get("serial") == "hfd-" + token[:16], "Unexpected disposable image record")

    def evidence(path):
        path = canonical(path)
        require(path.is_relative_to(state / "reports") or path.is_relative_to(source_directory),
                "Confirmed evidence must be retained in private operator evidence")
        return read_bytes(path)

    expected_xml = evidence(confirmed_xml).decode()
    normalized_xml = ET.canonicalize(expected_xml, strip_text=True, rewrite_prefixes=True)
    proof_path = report_dir / "fd-smoke-retirement.json"
    proof = dict(source_operation=source_run, source_record=str(record_path), uuid=expected_uuid,
                 confirmed_xml=str(confirmed_xml), confirmed_xml_sha256=hashlib.sha256(expected_xml.encode()).hexdigest(),
                 retained_image=disk, status="planned", paused_prelaunch=paused_prelaunch)
    retained = None
    if paused_prelaunch:
        require(canonical(confirmed_live_xml) != canonical(confirmed_xml), "Use separate inactive and live XML captures")
        live_xml = evidence(confirmed_live_xml).decode()
        normalized_live_xml = ET.canonicalize(live_xml, strip_text=True, rewrite_prefixes=True)
        proof_bytes = evidence(confirmed_proof)
        reconciled = json.loads(proof_bytes)
        require(isinstance(reconciled, dict) and isinstance(reconciled.get("retained_fixture"), dict),
                "Paused retirement requires a reconciliation object with its retained fixture")
        retained = reconciled.get("retained_fixture", {})
        require(source_operation.get("reconciled_at") and reconciled.get("operation_id") == source_run
                and reconciled.get("revision") == record.get("revision") and record.get("revision")
                and retained.get("uuid") == record["uuid"] and retained.get("name") == record["name"]
                and retained.get("state") == [libvirt.VIR_DOMAIN_PAUSED, libvirt.VIR_DOMAIN_PAUSED_USER]
                and retained.get("qmp_status") == dict(status="prelaunch", running=False)
                and retained.get("autostart") == 0 and retained.get("managed_save") == 0
                and retained.get("image_identity") == disk["file_identity"]
                and retained.get("descriptive_path_absent") is True
                and retained.get("recorded_completed_boots") == [],
                "Paused retirement proof does not identify this reconciled prelaunch fixture")
        proof.update(confirmed_live_xml=str(confirmed_live_xml),
                     confirmed_live_xml_sha256=hashlib.sha256(live_xml.encode()).hexdigest(),
                     confirmed_proof=str(confirmed_proof), confirmed_proof_sha256=hashlib.sha256(proof_bytes).hexdigest())

    with connection() as conn:
        matches = [domain for domain in conn.listAllDomains(0)
                   if domain.UUIDString() == expected_uuid or domain.name() == record["name"]]
        require(len(matches) == 1, "Disposable UUID/name is absent or collides; no retirement attempted")
        domain = matches[0]

        def recheck_inactive_xml():
            verify_smoke_domain(domain, record)
            current_xml = domain.XMLDesc(libvirt.VIR_DOMAIN_XML_INACTIVE)
            require(ET.canonicalize(current_xml, strip_text=True, rewrite_prefixes=True) == normalized_xml,
                    "Disposable inactive XML differs from the confirmed failure evidence")
            same_identity(path, disk["file_identity"])

        def recheck_shutoff():
            recheck_inactive_xml()
            require(not domain.isActive() and domain.state(0)[0] == libvirt.VIR_DOMAIN_SHUTOFF,
                    "Disposable must remain shut off; default retirement never stops a guest")

        def recheck_prelaunch():
            recheck_inactive_xml()
            status = require_prelaunch(domain, record)
            current_live = domain.XMLDesc(0)
            require(ET.canonicalize(current_live, strip_text=True, rewrite_prefixes=True) == normalized_live_xml,
                    "Disposable live XML differs from the confirmed prelaunch evidence")
            graph = observe_smoke_graph(domain, disk)
            require(graph == retained.get("graph"), "Disposable descriptor graph differs from the confirmed evidence")
            return dict(state=list(domain.state(0)), qmp_status=status, graph=graph,
                        inactive_xml_sha256=proof["confirmed_xml_sha256"],
                        live_xml_sha256=proof["confirmed_live_xml_sha256"], image_identity=disk["file_identity"])

        if paused_prelaunch:
            proof["before_quit"] = recheck_prelaunch()
        else:
            recheck_shutoff()
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            require(identity(os.fstat(descriptor)) == disk["file_identity"], "Disposable image changed while opening")
            proof["image_identity"] = identity(os.fstat(descriptor))
            write_json(proof_path, proof)  # Exact evidence and intent precede either mutation.
            if paused_prelaunch:
                require(recheck_prelaunch() == proof["before_quit"], "Disposable changed before QMP quit")
                require(identity(os.fstat(descriptor)) == disk["file_identity"], "Disposable descriptor changed before QMP quit")
                quit_paused(domain, record)
                proof.update(status="qemu-stopped", qemu_exited=True, state_after_quit=list(domain.state(0)))
                write_json(proof_path, proof)
            recheck_shutoff()  # Compare INACTIVE XML to its own capture, never the former live XML.
            require(identity(os.fstat(descriptor)) == disk["file_identity"], "Retained disposable descriptor changed")
            domain.undefine()
            require(not any(item.UUIDString() == expected_uuid or item.name() == record["name"]
                            for item in conn.listAllDomains(0)), "Disposable definition remains after retirement")
            same_identity(path, disk["file_identity"])
            require(identity(os.fstat(descriptor)) == disk["file_identity"], "Retained disposable image changed")
        except BaseException as error:
            proof.update(status="needs-reconciliation", error=type(error).__name__ + ": " + str(error)[:2048])
            write_json(proof_path, proof)
            raise
        finally:
            os.close(descriptor)
    proof.update(status="verified", domain_removed=True, image_retained=True, original_evidence_retained=True)
    write_json(proof_path, proof)
    return dict(evidence=str(proof_path), source_operation=source_run, uuid=expected_uuid,
                domain_removed=True, image_retained=True, enrolled_disks_opened=False)
