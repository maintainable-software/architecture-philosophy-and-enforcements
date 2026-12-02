"""Isolated failure-boundary tests; never connect to libvirt or open enrolled disks.

Run with standard Python: python3 -B -m unittest discover -s scripts -p test_homelab_lifecycle.py
The libvirt bindings are imported only at live boundaries; selected constants
are supplied locally in tests that exercise those boundaries with fake domains.
Real descriptor handoff is a separate, explicitly journaled just lab-fd-smoke.
"""

import base64
from copy import deepcopy
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from homelab_disk_state import identity, write_json
from homelab_domain import domain_xml, exact_source, stop_gracefully, verify_domain_xml
from homelab_fd import observe_descriptor_disk, start_from_descriptor
from homelab_fd_smoke import require_missing_group_refusal, retire_failed_smoke, smoke_xml
from homelab_installer_console import PREFIX, parse_identity, verify_identity
from homelab_installer_ssh import trust_boot, verify_guest_disk
from homelab_network import check_network_conflicts


def fixture():
    record = dict(lab_id="11111111-1111-4111-8111-111111111111", enrollment_id="22222222-2222-4222-8222-222222222222",
                  emulator="/nix/store/test-qemu/bin/qemu-system-x86_64",
                  assets=dict(installer=dict(file="/nix/store/test-installer/iso/installer.iso"),
                              firmware=dict(output="/nix/store/test-firmware", file="/nix/store/test-firmware/FV/OVMF_CODE.fd")),
                  network=dict(uuid="33333333-3333-4333-8333-333333333333", mac="52:54:00:00:00:01"),
                  configuration=dict(network=dict(name="test-lab", bridge="virbr-testlab", subnet="192.168.100.0/24",
                                                  gateway="192.168.100.1", dns_domain="lab.test"), guests={}), guests={})
    for role, suffix, address, memory, cpus in (("builder", "4", "192.168.100.10", 8192, 4), ("app", "5", "192.168.100.20", 4096, 2)):
        record["guests"][role] = dict(uuid=f"{suffix * 8}-{suffix * 4}-4{suffix * 3}-8{suffix * 3}-{suffix * 12}",
                                     mac="52:54:00:00:00:0" + suffix, fdgroup=role + "_test",
                                     source="/absent/" + role + ".qcow2", nvram="/private/" + role + ".fd", last_boot=None)
        record["configuration"]["guests"][role] = dict(name="test-" + role, hostname=role + ".lab.test", ipv4=address,
                                                      memory_mib=memory, vcpus=cpus)
    disk = dict(allocation_id="66666666-6666-4666-8666-666666666666", serial="hbr-6666666666664666", logical_bytes=80 * 1024**3)
    return record, disk


def boot_identity(record):
    blob = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + b"x" * 32
    return dict(status="ready", challenge="a" * 64, hostname="homelab-installer", domain_uuid=record["guests"]["builder"]["uuid"],
                boot_id="77777777-7777-4777-8777-777777777777",
                network=dict(interface="enp1s0", mac=record["guests"]["builder"]["mac"], ipv4="192.168.100.10"),
                ssh_host_key="ssh-ed25519 " + base64.b64encode(blob).decode(),
                ssh_host_key_fingerprint="SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("="))


class ConsoleTrustTests(unittest.TestCase):
    def test_requires_exactly_one_complete_fresh_challenge_response(self):
        record, _ = fixture()
        observed = boot_identity(record)
        line = PREFIX + json.dumps(observed) + "\n"
        self.assertEqual(parse_identity(line, "a" * 64), observed)
        for invalid in (line + line, line.rstrip("\n"), line.replace('"a' + 'a' * 63 + '"', '"b' + 'b' * 63 + '"')):
            with self.subTest(response=invalid[:80]), self.assertRaises(RuntimeError):
                parse_identity(invalid, "a" * 64)

    def test_duplicate_identity_fields_are_rejected(self):
        line = PREFIX + '{"status":"failed","status":"ready","challenge":"' + "a" * 64 + '"}\n'
        with self.assertRaisesRegex(RuntimeError, "Duplicate"):
            parse_identity(line, "a" * 64)

    def test_console_must_match_domain_mac_address_and_fingerprint(self):
        record, _ = fixture()
        observed = boot_identity(record)
        verify_identity(observed, record, "builder")
        for field, value in (("domain_uuid", record["guests"]["app"]["uuid"]), ("hostname", "app"), ("ssh_host_key_fingerprint", "SHA256:wrong")):
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                verify_identity({**observed, field: value}, record, "builder")
        with self.assertRaises(RuntimeError):
            verify_identity({**observed, "network": {**observed["network"], "ipv4": "192.168.100.20"}}, record, "builder")

    def test_same_boot_cannot_change_its_pinned_host_key(self):
        record, _ = fixture()
        observed = boot_identity(record)
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            (state / "lab").mkdir(mode=0o700)
            trust_boot(state, record, "builder", observed, lambda: None)
            changed = deepcopy(observed)
            blob = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + b"y" * 32
            changed["ssh_host_key"] = "ssh-ed25519 " + base64.b64encode(blob).decode()
            changed["ssh_host_key_fingerprint"] = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
            with self.assertRaisesRegex(RuntimeError, "same boot"):
                trust_boot(state, record, "builder", changed, lambda: None)


class DomainOwnershipTests(unittest.TestCase):
    def test_libvirt_runtime_aliases_addresses_and_block_indices_preserve_semantics(self):
        record, disk = fixture()
        root = ET.fromstring(domain_xml(record, "builder", disk, dict(uid=0, gid=0)))
        root.set("id", "12")
        ET.SubElement(root, "currentMemory", unit="KiB").text = "8388608"
        source = root.find("./devices/disk/source")
        source.set("index", "1")
        ET.SubElement(root.find("./devices/disk"), "alias", name="virtio-disk0")
        ET.SubElement(root.find("./devices/disk"), "address", type="pci", bus="0x01", slot="0x00")
        verify_domain_xml(ET.tostring(root), record, "builder", disk, dict(uid=0, gid=0))

    def test_only_the_observed_q35_input_audio_and_watchdog_defaults_are_accepted(self):
        record, disk = fixture()
        root = ET.fromstring(domain_xml(record, "builder", disk, dict(uid=0, gid=0)))
        self.assertEqual([node.attrib for node in root.findall("./devices/input")],
                         [dict(type="mouse", bus="ps2"), dict(type="keyboard", bus="ps2")])
        self.assertEqual(root.find("./devices/audio").attrib, dict(id="1", type="none"))
        self.assertEqual(root.find("./devices/watchdog").attrib, dict(model="itco", action="reset"))
        verify_domain_xml(ET.tostring(root), record, "builder", disk, dict(uid=0, gid=0))
        for kind, attribute, value in (("input", "type", "tablet"), ("audio", "type", "pulseaudio"),
                                        ("watchdog", "action", "poweroff")):
            changed = deepcopy(root)
            changed.find("./devices/" + kind).set(attribute, value)
            with self.subTest(kind=kind), self.assertRaisesRegex(RuntimeError, "Unexpected " + kind):
                verify_domain_xml(ET.tostring(changed), record, "builder", disk, dict(uid=0, gid=0))

    def test_root_cannot_fall_back_to_a_real_path_or_a_backing_file(self):
        record, disk = fixture()
        root = ET.fromstring(domain_xml(record, "builder", disk, dict(uid=0, gid=0)))
        for path, attribute, value in (("./devices/disk/source", "file", "/mnt/ssd/real.qcow2"),
                                        ("./devices/disk/source", "fdgroup", "other-group")):
            changed = deepcopy(root)
            changed.find(path).set(attribute, value)
            with self.subTest(attribute=attribute), self.assertRaisesRegex(RuntimeError, "source changed"):
                verify_domain_xml(ET.tostring(changed), record, "builder", disk, dict(uid=0, gid=0))
        ET.SubElement(root.find("./devices/disk/backingStore"), "source", file="/host/another.qcow2")
        with self.assertRaisesRegex(RuntimeError, "backing chain"):
            verify_domain_xml(ET.tostring(root), record, "builder", disk, dict(uid=0, gid=0))

    def test_backup_or_host_shares_are_rejected(self):
        record, disk = fixture()
        for tag in ("disk", "filesystem", "hostdev", "channel"):
            root = ET.fromstring(domain_xml(record, "builder", disk, dict(uid=0, gid=0)))
            ET.SubElement(root.find("devices"), tag)
            with self.subTest(tag=tag), self.assertRaises(RuntimeError):
                verify_domain_xml(ET.tostring(root), record, "builder", disk, dict(uid=0, gid=0))

    def test_runtime_source_index_is_not_mistaken_for_a_new_attachment(self):
        exact_source(ET.fromstring('<source file="/absent/root" fdgroup="builder" index="1"/>'),
                     dict(file="/absent/root", fdgroup="builder"))
        with self.assertRaises(RuntimeError):
            exact_source(ET.fromstring('<source file="/absent/root" fdgroup="builder" startupPolicy="optional"/>'),
                         dict(file="/absent/root", fdgroup="builder"))

    def test_paused_real_guest_is_never_force_stopped(self):
        domain = Mock()
        domain.isActive.return_value = True
        domain.state.return_value = [3, 1]
        with self.assertRaisesRegex(RuntimeError, "not running"):
            stop_gracefully(domain, lambda: None, timeout=0)
        domain.shutdownFlags.assert_not_called()
        domain.destroy.assert_not_called()


class DescriptorStartupTests(unittest.TestCase):
    def test_checked_descriptor_is_associated_and_started_on_the_same_domain_before_release(self):
        events = []
        domain = Mock()
        domain.isActive.side_effect = [False, True]
        domain.hasManagedSaveImage.return_value = False
        domain.FDAssociate.side_effect = lambda name, fds, flags: events.append(("associate", name, fds, flags))
        domain.createWithFlags.side_effect = lambda flags: events.append(("start", flags))
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "image"
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            try:
                disk = dict(file_identity=identity(os.fstat(descriptor)))
                guest = dict(fdgroup="builder_owned", source=str(Path(temporary) / "absent"))
                start_from_descriptor(domain, guest, disk, descriptor, lambda: events.append(("check",)))
                self.assertEqual(events, [("check",), ("associate", "builder_owned", [descriptor], 0), ("start", 0), ("check",)])
                self.assertEqual(os.fstat(descriptor).st_ino, disk["file_identity"]["inode"])
            finally:
                os.close(descriptor)

    def test_existing_descriptive_source_refuses_before_fd_association(self):
        domain = Mock()
        domain.isActive.return_value = False
        domain.hasManagedSaveImage.return_value = False
        with tempfile.TemporaryFile() as image, tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "unexpected"
            source.touch()
            with self.assertRaisesRegex(RuntimeError, "stay absent"):
                start_from_descriptor(domain, dict(fdgroup="builder", source=str(source)),
                                      dict(file_identity=identity(os.fstat(image.fileno()))), image.fileno(), lambda: None)
            domain.FDAssociate.assert_not_called()

    def test_live_qemu_path_fallback_is_rejected_without_offline_image_access(self):
        block = dict(inserted=dict(drv="qcow2", file="/mnt/ssd/root.qcow2", ro=False, image={"virtual-size": 80 * 1024**3}))
        with patch("homelab_fd.qmp", return_value=[block]), self.assertRaisesRegex(RuntimeError, "descriptor-backed"):
            observe_descriptor_disk(Mock(), fixture()[1])


class MissingGroupRefusalTests(unittest.TestCase):
    def test_libvirt_spelled_out_descriptor_error_for_the_exact_group_is_accepted(self):
        # This is the actual failed trial's group, which contains no "fd".
        group = "smoke_1db29dfe19df40829a682178eed42f92"
        error = Mock()
        error.get_error_code.return_value = 8  # VIR_ERR_INVALID_ARG
        error.get_error_message.return_value = (
            "invalid argument: file descriptor group 'smoke_1db29dfe19df40829a682178eed42f92' was not associated with the domain")
        with patch.dict("sys.modules", libvirt=SimpleNamespace(VIR_ERR_INVALID_ARG=8)):
            require_missing_group_refusal(error, group)

    def test_group_containing_fd_cannot_make_an_unrelated_refusal_pass(self):
        group = "smoke_fd292323232343238323232323232323"
        exact = f"invalid argument: file descriptor group '{group}' was not associated with the domain"
        for code, message in ((8, f"operation failed: could not open '{group}'"),
                              (8, "invalid argument: file descriptor group 'another_group' was not associated with the domain"),
                              (999, exact), (8, exact + "; unrelated refusal")):
            error = Mock()
            error.get_error_code.return_value = code
            error.get_error_message.return_value = message
            with self.subTest(code=code, message=message), patch.dict("sys.modules", libvirt=SimpleNamespace(VIR_ERR_INVALID_ARG=8)):
                with self.assertRaisesRegex(RuntimeError, "specifically for its missing FD group"):
                    require_missing_group_refusal(error, group)

    def test_successful_unassociated_start_never_counts_as_a_refusal(self):
        with patch.dict("sys.modules", libvirt=SimpleNamespace(VIR_ERR_INVALID_ARG=8)):
            with self.assertRaisesRegex(RuntimeError, "specifically for its missing FD group"):
                require_missing_group_refusal(None, "smoke_fd292323232343238323232323232323")


def retirement_fixture(state):
    source_run = "run-ABCDEFGHIJ"
    operation = "run-KLMNOPQRST"
    source_directory = state / "operations" / source_run
    output = state / "operations" / operation
    reports = state / "reports"
    token = "1db29dfe19df40829a682178eed42f92"
    directory = source_directory / ("fd-smoke-" + token)
    for path in (state / "operations", source_directory, output, reports, directory):
        path.mkdir(mode=0o700)
    record = dict(token=token, operation=source_run, uuid="bc58134c-c8bb-4fad-b677-5f3ec43c158b",
                  name="homelab-fd-smoke-" + token[:16], source=str(directory / "deliberately-absent.qcow2"),
                  fdgroup="smoke_" + token, status="needs-reconciliation", boots=[])
    path = directory / "synthetic.qcow2"
    path.touch(mode=0o600)
    record["disk"] = dict(path=str(path), file_identity=identity(path.stat()), logical_bytes=16 * 1024**2,
                          allocation_id="b4c4ff91-3185-4a0d-ae06-f623c0aae9f5", serial="hfd-" + token[:16])
    write_json(source_directory / "record.json", dict(id=source_run, operation="lab-fd-smoke", status="incomplete"))
    write_json(directory / "record.json", record)
    confirmed_xml = reports / "failed-domain.xml"
    confirmed_xml.touch(mode=0o600)
    confirmed_xml.write_text(smoke_xml(record))
    domain = Mock()
    domain.UUIDString.return_value = record["uuid"]
    domain.name.return_value = record["name"]
    domain.isPersistent.return_value = True
    domain.isActive.return_value = False
    domain.autostart.return_value = False
    domain.hasManagedSaveImage.return_value = False
    domain.state.return_value = (5, 6)
    domain.XMLDesc.return_value = confirmed_xml.read_text()
    conn = Mock()
    conn.listAllDomains.side_effect = [[domain], []]
    return record, domain, conn, (state, source_run, record["uuid"], confirmed_xml, operation, output)


class SmokeRetirementTests(unittest.TestCase):
    def test_only_confirmed_shutoff_definition_is_removed_and_original_evidence_is_retained(self):
        with tempfile.TemporaryDirectory() as temporary:
            record, domain, conn, arguments = retirement_fixture(Path(temporary))
            original_record = Path(record["disk"]["path"]).with_name("record.json")
            original_bytes = original_record.read_bytes()
            with patch.dict("sys.modules", libvirt=SimpleNamespace(VIR_DOMAIN_SHUTOFF=5, VIR_DOMAIN_XML_INACTIVE=2)), \
                    patch("homelab_fd_smoke.connection", return_value=nullcontext(conn)):
                result = retire_failed_smoke(*arguments)
            domain.undefine.assert_called_once_with()
            domain.destroy.assert_not_called()
            domain.createWithFlags.assert_not_called()
            self.assertTrue(result["domain_removed"])
            self.assertTrue(result["image_retained"])
            self.assertEqual(identity(Path(record["disk"]["path"]).stat()), record["disk"]["file_identity"])
            self.assertEqual(original_record.read_bytes(), original_bytes)
            self.assertEqual(json.loads(Path(result["evidence"]).read_text())["status"], "verified")

    def test_changed_xml_active_domain_image_identity_and_collisions_refuse_retirement(self):
        for mismatch in ("xml", "active", "image", "collision"):
            with self.subTest(mismatch=mismatch), tempfile.TemporaryDirectory() as temporary:
                record, domain, conn, arguments = retirement_fixture(Path(temporary))
                if mismatch == "xml":
                    root = ET.fromstring(domain.XMLDesc.return_value)
                    ET.SubElement(root.find("devices"), "channel", type="unix")
                    domain.XMLDesc.return_value = ET.tostring(root, encoding="unicode")
                elif mismatch == "active":
                    domain.isActive.return_value = True
                elif mismatch == "image":
                    # Preserve the old inode so a newly created path cannot reuse it.
                    path = Path(record["disk"]["path"])
                    path.rename(path.with_suffix(".retained"))
                    path.touch(mode=0o600)
                else:
                    conn.listAllDomains.side_effect = [[domain, domain]]
                with patch.dict("sys.modules", libvirt=SimpleNamespace(VIR_DOMAIN_SHUTOFF=5, VIR_DOMAIN_XML_INACTIVE=2)), \
                        patch("homelab_fd_smoke.connection", return_value=nullcontext(conn)):
                    with self.assertRaises(RuntimeError):
                        retire_failed_smoke(*arguments)
                domain.undefine.assert_not_called()
                domain.destroy.assert_not_called()


class GuestDiskTests(unittest.TestCase):
    def test_matching_size_and_serial_still_reject_a_partition_or_filesystem(self):
        _, disk = fixture()
        root = dict(type="disk", serial=disk["serial"], size=disk["logical_bytes"], fstype=None, mountpoints=[None])
        self.assertEqual(verify_guest_disk(dict(blockdevices=[root]), disk)["partitions"], 0)
        for extra in (dict(children=[dict(type="part")]), dict(fstype="ext4"), dict(mountpoints=["/mnt"])):
            with self.subTest(extra=extra), self.assertRaises(RuntimeError):
                verify_guest_disk(dict(blockdevices=[{**root, **extra}]), disk)

    def test_backup_disk_is_not_allowed_even_when_root_matches(self):
        _, disk = fixture()
        root = dict(type="disk", serial=disk["serial"], size=disk["logical_bytes"], fstype=None, mountpoints=[None])
        with self.assertRaisesRegex(RuntimeError, "exactly one"):
            verify_guest_disk(dict(blockdevices=[root, {**root, "serial": "hbk-other"}]), disk)


class NetworkRepeatTests(unittest.TestCase):
    def test_verified_owned_active_bridge_does_not_conflict_with_its_own_route(self):
        record, _ = fixture()
        own = Mock()
        own.UUIDString.return_value = record["network"]["uuid"]
        own.isActive.return_value = True
        conn = Mock()
        conn.listAllNetworks.return_value = [own]
        outputs = [json.dumps([dict(ifname="virbr-testlab", address="52:54:00:00:00:01")]),
                   json.dumps([dict(dst="192.168.100.0/24", dev="virbr-testlab")])]
        with patch("homelab_network.command", side_effect=outputs):
            check_network_conflicts(conn, record, own)

    def test_unrelated_route_overlap_is_not_excused_by_an_owned_bridge(self):
        record, _ = fixture()
        own = Mock()
        own.UUIDString.return_value = record["network"]["uuid"]
        own.isActive.return_value = True
        conn = Mock()
        conn.listAllNetworks.return_value = [own]
        outputs = ["[]", json.dumps([dict(dst="192.168.100.0/24", dev="tun0")])]
        with patch("homelab_network.command", side_effect=outputs), self.assertRaisesRegex(RuntimeError, "overlaps"):
            check_network_conflicts(conn, record, own)


if __name__ == "__main__":
    unittest.main()
