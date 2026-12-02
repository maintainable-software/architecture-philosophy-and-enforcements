"""Isolated failure-boundary tests; never connect to libvirt or open enrolled disks.

Run with the prepared shell: python3 -B -m unittest discover -s scripts -p test_homelab_lifecycle.py
Real descriptor handoff is a separate, explicitly journaled just lab-fd-smoke.
"""

import base64
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from homelab_disk_state import identity
from homelab_domain import domain_xml, exact_source, stop_gracefully, verify_domain_xml
from homelab_fd import observe_descriptor_disk, start_from_descriptor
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
