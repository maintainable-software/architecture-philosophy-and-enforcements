"""Isolated failure-boundary tests; never connect to libvirt or open enrolled disks.

Run with standard Python: python3 -B -m unittest discover -s scripts -p test_homelab_lifecycle.py
The libvirt bindings are imported only at live boundaries; selected constants
are supplied locally in tests that exercise those boundaries with fake domains.
Real descriptor handoff is a separate, explicitly journaled just lab-fd-smoke.
"""

import base64
from copy import deepcopy
from contextlib import contextmanager, nullcontext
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
from homelab_fd_smoke import (
    fd_smoke, observe_smoke_backend, observe_smoke_graph, read_smoke_sector, require_missing_group_refusal,
    retire_failed_smoke, smoke_xml, verify_smoke_sector,
)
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
    def test_exact_observed_resource_and_device_aliases_pass_live_and_persistent_xml(self):
        record, disk = fixture()
        root = ET.fromstring(domain_xml(record, "builder", disk, dict(uid=0, gid=0)))
        ET.SubElement(ET.SubElement(root, "resource"), "partition").text = "/machine"
        for path, name in (("./devices/input[@type='mouse']", "input0"),
                           ("./devices/input[@type='keyboard']", "input1"),
                           ("./devices/watchdog", "watchdog0")):
            ET.SubElement(root.find(path), "alias", name=name)
        verify_domain_xml(ET.tostring(root), record, "builder", disk, dict(uid=0, gid=0))
        root.set("id", "12")
        verify_domain_xml(ET.tostring(root), record, "builder", disk, dict(uid=0, gid=0))

    def test_resource_normalization_rejects_changed_partition_attributes_children_and_priority(self):
        record, disk = fixture()
        for resource in ('<resource><partition>/other</partition></resource>',
                         '<resource priority="1"><partition>/machine</partition></resource>',
                         '<resource><partition type="other">/machine</partition></resource>',
                         '<resource><partition>/machine<extra/></partition></resource>',
                         '<resource><partition>/machine</partition><priority>1</priority></resource>',
                         '<resource><partition>/machine</partition><partition>/machine</partition></resource>'):
            root = ET.fromstring(domain_xml(record, "builder", disk, dict(uid=0, gid=0)))
            root.append(ET.fromstring(resource))
            with self.subTest(resource=resource), self.assertRaisesRegex(RuntimeError, "resource partition"):
                verify_domain_xml(ET.tostring(root), record, "builder", disk, dict(uid=0, gid=0))
        root = ET.fromstring(domain_xml(record, "builder", disk, dict(uid=0, gid=0)))
        for _ in range(2):
            ET.SubElement(ET.SubElement(root, "resource"), "partition").text = "/machine"
        with self.assertRaisesRegex(RuntimeError, "resource partition"):
            verify_domain_xml(ET.tostring(root), record, "builder", disk, dict(uid=0, gid=0))

    def test_device_aliases_reject_wrong_device_changed_name_and_extra_children(self):
        record, disk = fixture()
        for path, child in (("input[@type='mouse']", '<alias name="input1"/>'),
                            ("input[@type='keyboard']", '<alias name="input0"/>'),
                            ("watchdog", '<alias name="input0"/>'),
                            ("audio", '<alias name="watchdog0"/>'),
                            ("input[@type='mouse']", '<alias name="input0" priority="1"/>'),
                            ("watchdog", '<alias name="watchdog0"><extra/></alias>'),
                            ("input[@type='mouse']", '<source path="/host/input"/>')):
            root = ET.fromstring(domain_xml(record, "builder", disk, dict(uid=0, gid=0)))
            root.find("./devices/" + path).append(ET.fromstring(child))
            with self.subTest(path=path, child=child), self.assertRaisesRegex(RuntimeError, "Unexpected (input|audio|watchdog)"):
                verify_domain_xml(ET.tostring(root), record, "builder", disk, dict(uid=0, gid=0))
        root = ET.fromstring(domain_xml(record, "builder", disk, dict(uid=0, gid=0)))
        for _ in range(2):
            ET.SubElement(root.find("./devices/watchdog"), "alias", name="watchdog0")
        with self.assertRaisesRegex(RuntimeError, "Unexpected watchdog"):
            verify_domain_xml(ET.tostring(root), record, "builder", disk, dict(uid=0, gid=0))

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


class SmokeSectorTests(unittest.TestCase):
    def test_exact_sector_accepts_the_new_byte_and_rejects_previous_and_wrong_bytes(self):
        first = verify_smoke_sector(b"\x5a" * 4096, 90, (0, 91))
        second = verify_smoke_sector(b"\xa5" * 4096, 165, (90, 164))
        self.assertEqual((first["bytes"], first["pattern"], first["rejected_patterns"]), (4096, 90, [0, 91]))
        self.assertEqual((second["bytes"], second["pattern"], second["rejected_patterns"]), (4096, 165, [90, 164]))

    def test_unchanged_wrong_partial_or_oversized_sector_never_passes(self):
        for contents in (bytes(4096), b"\x5b" * 4096, b"\x5a" * 4095, b"\x5a" * 4097, b"\x5a" * 4095 + b"\x00"):
            with self.subTest(length=len(contents), last=contents[-1]), self.assertRaisesRegex(RuntimeError, "exactly 4096 bytes of pattern 90"):
                verify_smoke_sector(contents, 90, (0, 91))
        with self.assertRaisesRegex(RuntimeError, "negative controls"):
            verify_smoke_sector(b"\x5a" * 4096, 90, (90,))

    def test_offline_capture_uses_held_input_and_owned_output_fds_and_compares_raw_bytes(self):
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryFile() as image:
            directory = Path(temporary)
            record = dict(source=str(directory / "absent"), disk=dict(file_identity=identity(os.fstat(image.fileno()))))
            domain = Mock()
            domain.isActive.return_value = False
            recheck = Mock()

            def decode(*args, descriptors):
                self.assertEqual(args[:4], ("qemu-img", "dd", "-f", "qcow2"))
                self.assertEqual(args[4], f"if=/proc/self/fd/{image.fileno()}")
                output = int(args[5].rsplit("/", 1)[1])
                self.assertEqual(descriptors, (image.fileno(), output))
                self.assertEqual(args[6:], ("bs=4096", "count=1"))
                self.assertEqual(os.fstat(output).st_mode & 0o777, 0o600)
                os.pwrite(output, b"\x5a" * 4096, 0)
                return "This diagnostic is not image content."

            with patch("homelab_fd_smoke.command", side_effect=decode):
                actual = read_smoke_sector(domain, record, image.fileno(), recheck, directory)
            self.assertEqual(actual, b"\x5a" * 4096)
            self.assertEqual(recheck.call_count, 2)

    def test_active_disposable_refuses_offline_capture_before_any_image_command(self):
        domain = Mock()
        domain.isActive.return_value = True
        with patch("homelab_fd_smoke.command") as command, self.assertRaisesRegex(RuntimeError, "inactive disposable"):
            read_smoke_sector(domain, {}, -1, Mock(), Path("/unused"))
        command.assert_not_called()

    def test_disconnected_graph_or_unsafe_node_name_refuses_before_marker_command(self):
        observed = dict(root_node="root", file_node="storage", filename="/dev/fdset/0")
        nodes = [{"node-name": "root", "drv": "qcow2", "ro": False,
                  "children": [{"child": "file", "node-name": "other-storage"}]},
                 {"node-name": "storage", "drv": "file", "ro": False, "file": "/dev/fdset/0", "children": []}]
        with patch("homelab_fd_smoke.observe_descriptor_disk", return_value=observed), \
                patch("homelab_fd_smoke.qmp", return_value=nodes), self.assertRaisesRegex(RuntimeError, "connected standalone"):
            observe_smoke_graph(Mock(), {})
        with patch("homelab_fd_smoke.observe_descriptor_disk", return_value={**observed, "root_node": 'root "write"'}), \
                patch("homelab_fd_smoke.qmp") as monitor, self.assertRaisesRegex(RuntimeError, "node name"):
            observe_smoke_graph(Mock(), {})
        monitor.assert_not_called()


class SmokeBackendTests(unittest.TestCase):
    def setUp(self):
        self.observed = dict(root_node="libvirt-1-format", filename="/dev/fdset/0")
        self.block = dict(qdev="/machine/peripheral/virtio-disk0/virtio-backend",
                          inserted={"node-name": "libvirt-1-format", "file": "/dev/fdset/0",
                                    "drv": "qcow2", "ro": False})

    def test_exact_backend_requires_its_qom_drive_to_match_the_checked_root(self):
        domain = Mock()
        with patch("homelab_fd_smoke.qmp", side_effect=[[self.block], "libvirt-1-format"]) as monitor:
            backend = observe_smoke_backend(domain, self.observed)
        self.assertEqual(backend, "/machine/peripheral/virtio-disk0/virtio-backend")
        self.assertEqual(monitor.call_args_list[0].args, (domain, "query-block"))
        self.assertEqual(monitor.call_args_list[1].args,
                         (domain, "qom-get", {"path": "/machine/peripheral/virtio-disk0/virtio-backend",
                                              "property": "drive"}))

    def test_missing_extra_mismatched_or_unsafe_backend_refuses_before_qom_lookup(self):
        invalid = [[], [self.block, deepcopy(self.block)]]
        for path in (None, "virtio-disk0", "libvirt-1-format", "/machine/peripheral/virtio-disk1/virtio-backend",
                     '/machine/peripheral/virtio-disk0/virtio-backend "write -P 1 0 4096"',
                     "/machine/peripheral/virtio-disk0/virtio-backend\nquit"):
            invalid.append([{**self.block, "qdev": path}])
        for key, value in (("node-name", "other-root"), ("file", "/dev/fdset/1"), ("drv", "raw"), ("ro", True)):
            invalid.append([{**self.block, "inserted": {**self.block["inserted"], key: value}}])
        invalid.append([{"qdev": self.block["qdev"]}])
        for blocks in invalid:
            with self.subTest(blocks=blocks), patch("homelab_fd_smoke.qmp", return_value=blocks) as monitor:
                with self.assertRaisesRegex(RuntimeError, "uniquely match its checked descriptor graph"):
                    observe_smoke_backend(Mock(), self.observed)
                self.assertEqual(monitor.call_count, 1)

    def test_qom_drive_mismatch_refuses_before_any_hmp_command(self):
        for drive in (None, "other-root", "libvirt-1-storage"):
            with self.subTest(drive=drive), patch("homelab_fd_smoke.qmp", side_effect=[[self.block], drive]) as monitor:
                with self.assertRaisesRegex(RuntimeError, "drive differs from its checked root"):
                    observe_smoke_backend(Mock(), self.observed)
                self.assertEqual([call.args[1] for call in monitor.call_args_list], ["query-block", "qom-get"])


@contextmanager
def simulated_smoke(markers, hmp_replies=()):
    """Fake process/monitor mechanics; marker outcomes remain explicit at each test."""
    class MissingGroupError(Exception):
        def get_error_code(self):
            return 8

        def get_error_message(self):
            return f"invalid argument: file descriptor group '{guest['fdgroup']}' was not associated with the domain"

    bindings = SimpleNamespace(libvirtError=MissingGroupError, VIR_ERR_INVALID_ARG=8, VIR_DOMAIN_START_PAUSED=1,
                               VIR_DOMAIN_PAUSED=3, VIR_DOMAIN_PAUSED_USER=1, VIR_DOMAIN_SHUTOFF=5)
    guest = dict(active=False, defined=False, associated=False, sector=bytes(4096), commands=[], connections=0)
    domain = Mock()
    domain.isPersistent.return_value = True
    domain.autostart.return_value = False
    domain.hasManagedSaveImage.return_value = False
    domain.isActive.side_effect = lambda: guest["active"]
    domain.state.side_effect = lambda flags: (3, 1) if guest["active"] else (5, 2)
    domain.FDAssociate.side_effect = lambda *args: guest.update(associated=True)
    domain.undefine.side_effect = lambda: guest.update(defined=False)

    def define(xml):
        root = ET.fromstring(xml)
        domain.UUIDString.return_value = root.findtext("uuid")
        domain.name.return_value = root.findtext("name")
        domain.XMLDesc.return_value = xml
        guest.update(defined=True, fdgroup=root.find("./devices/disk/source").get("fdgroup"))
        return domain

    def start(flags):
        if not guest["associated"]:
            raise MissingGroupError()
        guest["active"] = True

    domain.createWithFlags.side_effect = start
    conn = Mock()
    conn.defineXML.side_effect = define
    conn.listAllDomains.side_effect = lambda flags: [domain] if guest["defined"] else []

    @contextmanager
    def connect():
        guest.update(associated=False, connections=guest["connections"] + 1)
        yield conn

    outcomes = iter(markers)
    replies = iter(hmp_replies)

    def monitor(_domain, execute, arguments=None):
        if execute == "query-status":
            return dict(status="prelaunch", running=False)
        if execute == "quit":
            guest["active"] = False
            return {}
        if execute == "query-block":
            return [dict(qdev="/machine/peripheral/virtio-disk0/virtio-backend",
                         inserted={"node-name": "root", "file": "/dev/fdset/0", "drv": "qcow2", "ro": False})]
        if execute == "qom-get":
            if arguments != dict(path="/machine/peripheral/virtio-disk0/virtio-backend", property="drive"):
                raise AssertionError(arguments)
            return "root"
        if execute == "human-monitor-command":
            command = arguments["command-line"]
            guest["commands"].append(command)
            if '"write ' in command:
                guest["sector"] = bytes([next(outcomes)]) * 4096
            return next(replies, "")  # Empty HMP replies alone never establish marker content.
        raise AssertionError(execute)

    def capture(*args):
        if guest["active"]:
            raise AssertionError("Offline capture attempted while QEMU was active")
        return guest["sector"]

    with patch.dict("sys.modules", libvirt=bindings), patch("homelab_fd_smoke.connection", side_effect=connect), \
            patch("homelab_fd_smoke.command"), patch("homelab_fd_smoke.inspect_image"), \
            patch("homelab_fd_smoke.observe_smoke_graph", return_value=dict(root_node="root", filename="/dev/fdset/0")), \
            patch("homelab_fd_smoke.qmp", side_effect=monitor), patch("homelab_fd_smoke.read_smoke_sector", side_effect=capture):
        yield guest, domain


class SmokeRoundTripTests(unittest.TestCase):
    def test_two_fresh_connections_require_distinct_qemu_marker_transitions_despite_empty_hmp_replies(self):
        with tempfile.TemporaryDirectory() as temporary, simulated_smoke((90, 165)) as (guest, domain):
            result = fd_smoke(Path(temporary), "run-ABCDEFGHIJ", Path(temporary), "e" * 40)
            record = json.loads(Path(result["evidence"]).read_text())
            self.assertEqual(guest["connections"], 2)
            self.assertEqual(guest["commands"], [
                'qemu-io -d /machine/peripheral/virtio-disk0/virtio-backend "write -P 90 0 4096"',
                'qemu-io -d /machine/peripheral/virtio-disk0/virtio-backend "flush"',
                'qemu-io -d /machine/peripheral/virtio-disk0/virtio-backend "write -P 165 0 4096"',
                'qemu-io -d /machine/peripheral/virtio-disk0/virtio-backend "flush"',
            ])
            self.assertEqual([boot["sector_before"]["pattern"] for boot in record["boots"]], [0, 90])
            self.assertEqual([boot["sector_after"]["pattern"] for boot in record["boots"]], [90, 165])
            self.assertTrue(all(boot["missing_group_refused"] and boot["qemu_exited"] for boot in record["boots"]))
            self.assertFalse(Path(record["disk"]["path"]).exists())
            domain.undefine.assert_called_once_with()

    def test_hmp_write_or_flush_diagnostics_and_invalid_replies_refuse_without_echoing_them(self):
        for replies, commands in ((("Error: /private/synthetic-secret",), 1),
                                  (("Permission conflict on node /private/synthetic-secret",), 1),
                                  ((None,), 1), (("", "Error: /private/synthetic-secret"), 2),
                                  (("", {}), 2)):
            with self.subTest(replies=replies), tempfile.TemporaryDirectory() as temporary, \
                    simulated_smoke((90,), replies) as (guest, domain):
                with self.assertRaisesRegex(RuntimeError, "returned a diagnostic or invalid reply") as error:
                    fd_smoke(Path(temporary), "run-ABCDEFGHIJ", Path(temporary), "e" * 40)
                self.assertNotIn("synthetic-secret", str(error.exception))
                record = json.loads(next(Path(temporary).glob("fd-smoke-*/record.json")).read_text())
                self.assertEqual(record["status"], "needs-reconciliation")
                self.assertEqual(record["boots"], [])
                self.assertNotIn("synthetic-secret", json.dumps(record))
                self.assertEqual(len(guest["commands"]), commands)
                self.assertTrue(Path(record["disk"]["path"]).exists())
                domain.undefine.assert_not_called()

    def test_empty_hmp_reply_cannot_hide_a_noop_wrong_write_or_stale_second_boot_marker(self):
        for markers, completed in (((0,), 0), ((91,), 0), ((90, 90), 1)):
            with self.subTest(markers=markers), tempfile.TemporaryDirectory() as temporary, simulated_smoke(markers) as (guest, domain):
                with self.assertRaisesRegex(RuntimeError, "exactly 4096 bytes of pattern"):
                    fd_smoke(Path(temporary), "run-ABCDEFGHIJ", Path(temporary), "e" * 40)
                record = json.loads(next(Path(temporary).glob("fd-smoke-*/record.json")).read_text())
                self.assertEqual(record["status"], "needs-reconciliation")
                self.assertEqual(len(record["boots"]), completed)
                self.assertTrue(Path(record["disk"]["path"]).exists())
                self.assertFalse(guest["active"])
                domain.undefine.assert_not_called()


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
    record = dict(token=token, operation=source_run, revision="e" * 40, uuid="bc58134c-c8bb-4fad-b677-5f3ec43c158b",
                  name="homelab-fd-smoke-" + token[:16], source=str(directory / "deliberately-absent.qcow2"),
                  fdgroup="smoke_" + token, status="needs-reconciliation", boots=[])
    path = directory / "synthetic.qcow2"
    path.touch(mode=0o600)
    record["disk"] = dict(path=str(path), file_identity=identity(path.stat()), logical_bytes=16 * 1024**2,
                          allocation_id="b4c4ff91-3185-4a0d-ae06-f623c0aae9f5", serial="hfd-" + token[:16])
    write_json(source_directory / "record.json", dict(id=source_run, operation="lab-fd-smoke", status="incomplete",
                                                    reconciled_at="2026-12-02T13:47:26Z"))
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


def paused_retirement_fixture(state):
    record, domain, conn, arguments = retirement_fixture(state)
    inactive_xml = arguments[3].read_text()
    root = ET.fromstring(inactive_xml)
    root.set("id", "7")
    root.find("./devices/disk/source").set("index", "1")
    live_xml = ET.tostring(root, encoding="unicode")
    live_path = state / "reports/live-domain.xml"
    live_path.touch(mode=0o600)
    live_path.write_text(live_xml)
    domain.isActive.return_value = True
    domain.state.return_value = (3, 1)
    domain.XMLDesc.side_effect = lambda flags: inactive_xml if flags == 2 or not domain.isActive() else live_xml
    graph = dict(filename="/dev/fdset/0", fdset={"fdset-id": 0, "fds": [{"fd": 6, "opaque": "libvirt-1-storage0"}]},
                 file_node="libvirt-1-storage", root_node="libvirt-1-format", logical_bytes=16777216,
                 serial=record["disk"]["serial"], allocation_id=record["disk"]["allocation_id"])
    retained = dict(uuid=record["uuid"], name=record["name"], state=[3, 1], autostart=0, managed_save=0,
                    qmp_status=dict(status="prelaunch", running=False), graph=graph,
                    image_identity=record["disk"]["file_identity"], descriptive_path_absent=True, recorded_completed_boots=[])
    proof_path = state / "reports/reconciliation.json"
    write_json(proof_path, dict(operation_id=record["operation"], revision=record["revision"], retained_fixture=retained))
    options = dict(paused_prelaunch=True, confirmed_live_xml=live_path, confirmed_proof=proof_path)
    return record, domain, conn, arguments, options, graph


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


class PausedSmokeRetirementTests(unittest.TestCase):
    bindings = SimpleNamespace(libvirtError=RuntimeError, VIR_DOMAIN_SHUTOFF=5, VIR_DOMAIN_XML_INACTIVE=2,
                               VIR_DOMAIN_PAUSED=3, VIR_DOMAIN_PAUSED_USER=1)

    def test_partial_paused_options_refuse_before_connecting(self):
        with tempfile.TemporaryDirectory() as temporary:
            _, _, _, arguments, options, _ = paused_retirement_fixture(Path(temporary))
            for missing in ("paused_prelaunch", "confirmed_live_xml", "confirmed_proof"):
                partial = {key: value for key, value in options.items() if key != missing}
                with self.subTest(missing=missing), patch.dict("sys.modules", libvirt=self.bindings), \
                        patch("homelab_fd_smoke.connection") as connect, self.assertRaisesRegex(RuntimeError, "together"):
                    retire_failed_smoke(*arguments, **partial)
                connect.assert_not_called()

    def test_exact_prelaunch_disposable_is_journaled_before_quit_then_checked_again_before_undefine(self):
        with tempfile.TemporaryDirectory() as temporary:
            record, domain, conn, arguments, options, graph = paused_retirement_fixture(Path(temporary))
            original = Path(record["disk"]["path"]).with_name("record.json")
            original_bytes = original.read_bytes()
            calls = []

            def monitor(_domain, execute):
                calls.append(execute)
                if execute == "query-status":
                    return dict(status="prelaunch", running=False)
                self.assertEqual(execute, "quit")
                proof = json.loads((arguments[-1] / "fd-smoke-retirement.json").read_text())
                self.assertEqual(proof["status"], "planned")
                self.assertEqual(proof["uuid"], record["uuid"])
                self.assertEqual(proof["before_quit"]["state"], [3, 1])
                self.assertEqual(proof["before_quit"]["graph"], graph)
                domain.isActive.return_value = False
                domain.state.return_value = (5, 2)
                return {}

            with patch.dict("sys.modules", libvirt=self.bindings), \
                    patch("homelab_fd_smoke.connection", return_value=nullcontext(conn)), \
                    patch("homelab_fd_smoke.observe_smoke_graph", return_value=graph), \
                    patch("homelab_fd_smoke.qmp", side_effect=monitor):
                result = retire_failed_smoke(*arguments, **options)
            self.assertEqual(calls.count("quit"), 1)
            self.assertEqual(set(calls), {"query-status", "quit"})
            domain.undefine.assert_called_once_with()
            domain.destroy.assert_not_called()
            domain.createWithFlags.assert_not_called()
            self.assertEqual(original.read_bytes(), original_bytes)
            self.assertTrue(Path(record["disk"]["path"]).exists())
            proof = json.loads(Path(result["evidence"]).read_text())
            self.assertEqual(proof["status"], "verified")
            self.assertTrue(proof["qemu_exited"])
            self.assertEqual(proof["state_after_quit"], [5, 2])

    def test_changed_paused_fixture_or_wrong_evidence_refuses_before_quit(self):
        for mismatch in ("running", "paused-reason", "qmp-status", "uuid", "name", "live-xml", "inactive-capture",
                         "graph", "image", "autostart", "managed-save", "proof-uuid", "proof-inode", "proof-run"):
            with self.subTest(mismatch=mismatch), tempfile.TemporaryDirectory() as temporary:
                record, domain, conn, arguments, options, graph = paused_retirement_fixture(Path(temporary))
                status = dict(status="prelaunch", running=False)
                if mismatch == "running":
                    domain.state.return_value = (1, 1)
                elif mismatch == "paused-reason":
                    domain.state.return_value = (3, 2)
                elif mismatch == "qmp-status":
                    status = dict(status="paused", running=False)
                elif mismatch == "uuid":
                    domain.UUIDString.return_value = "44444444-4444-4444-8444-444444444444"
                elif mismatch == "name":
                    domain.name.return_value = "production-guest"
                elif mismatch == "live-xml":
                    inactive = arguments[3].read_text()
                    root = ET.fromstring(options["confirmed_live_xml"].read_text())
                    ET.SubElement(root.find("devices"), "channel", type="unix")
                    domain.XMLDesc.side_effect = lambda flags: inactive if flags == 2 else ET.tostring(root, encoding="unicode")
                elif mismatch == "inactive-capture":
                    arguments = (*arguments[:3], options["confirmed_live_xml"], *arguments[4:])
                elif mismatch == "graph":
                    graph = {**graph, "root_node": "another-format-node"}
                elif mismatch == "image":
                    path = Path(record["disk"]["path"])
                    path.rename(path.with_suffix(".retained"))
                    path.touch(mode=0o600)
                elif mismatch == "autostart":
                    domain.autostart.return_value = True
                elif mismatch == "managed-save":
                    domain.hasManagedSaveImage.return_value = True
                else:
                    proof = json.loads(options["confirmed_proof"].read_text())
                    if mismatch == "proof-uuid":
                        proof["retained_fixture"]["uuid"] = "44444444-4444-4444-8444-444444444444"
                    elif mismatch == "proof-inode":
                        proof["retained_fixture"]["image_identity"]["inode"] += 1
                    else:
                        proof["operation_id"] = "run-UVWXYZabcd"
                    write_json(options["confirmed_proof"], proof)
                with patch.dict("sys.modules", libvirt=self.bindings), \
                        patch("homelab_fd_smoke.connection", return_value=nullcontext(conn)), \
                        patch("homelab_fd_smoke.observe_smoke_graph", return_value=graph), \
                        patch("homelab_fd_smoke.qmp", return_value=status) as monitor:
                    with self.assertRaises(RuntimeError):
                        retire_failed_smoke(*arguments, **options)
                self.assertNotIn("quit", [call.args[1] for call in monitor.call_args_list])
                domain.undefine.assert_not_called()
                domain.destroy.assert_not_called()

    def test_inactive_xml_drift_after_quit_retains_definition_and_image(self):
        with tempfile.TemporaryDirectory() as temporary:
            record, domain, conn, arguments, options, graph = paused_retirement_fixture(Path(temporary))

            def monitor(_domain, execute):
                if execute == "query-status":
                    return dict(status="prelaunch", running=False)
                self.assertEqual(execute, "quit")
                domain.isActive.return_value = False
                domain.state.return_value = (5, 2)
                root = ET.fromstring(arguments[3].read_text())
                ET.SubElement(root.find("devices"), "channel", type="unix")
                domain.XMLDesc.side_effect = None
                domain.XMLDesc.return_value = ET.tostring(root, encoding="unicode")
                return {}

            with patch.dict("sys.modules", libvirt=self.bindings), \
                    patch("homelab_fd_smoke.connection", return_value=nullcontext(conn)), \
                    patch("homelab_fd_smoke.observe_smoke_graph", return_value=graph), \
                    patch("homelab_fd_smoke.qmp", side_effect=monitor):
                with self.assertRaisesRegex(RuntimeError, "inactive XML"):
                    retire_failed_smoke(*arguments, **options)
            domain.undefine.assert_not_called()
            self.assertTrue(Path(record["disk"]["path"]).exists())
            proof = json.loads((arguments[-1] / "fd-smoke-retirement.json").read_text())
            self.assertEqual(proof["status"], "needs-reconciliation")
            self.assertTrue(proof["qemu_exited"])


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
