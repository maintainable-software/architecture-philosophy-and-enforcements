"""Synthetic public-input and failure-boundary tests; never inspect a real disk."""

from contextlib import ExitStack, contextmanager, nullcontext
import base64
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "homelab_install_guard", Path(__file__).resolve().parents[1] / "infra/lab/install-guard.py")
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)


def key(byte):
    return "ssh-ed25519 " + base64.b64encode(
        b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes([byte]) * 32).decode()


def public_fixture():
    descriptor = dict(schema_version=1, target="lab", role="builder",
                      enrollment_id="11111111-1111-4111-8111-111111111111",
                      allocation_id="22222222-2222-4222-8222-222222222222", serial="hbr-2222222222224222",
                      logical_bytes=85899345920, domain_uuid="33333333-3333-4333-8333-333333333333",
                      boot_id="44444444-4444-4444-8444-444444444444", hostname="homelab-installer",
                      mac="52:54:00:11:22:33", ipv4="192.168.100.10", ssh_host_key=key(1))
    enrollment = dict(schema_version=1, target="lab", enrollment_id=descriptor["enrollment_id"],
                      ssh=dict(builder_host=key(2), app_host=key(3)))
    inventory = dict(guests=dict(builder=dict(ipv4="192.168.100.10"), app=dict(ipv4="192.168.100.20")))
    return descriptor, enrollment, inventory


def blank_disk():
    return dict(type="disk", path="/dev/selected-by-enrolled-identity", serial="hbr-2222222222224222",
                size=85899345920, ro=False, fstype=None, pttype=None, mountpoints=[None])


class PublicDescriptorTests(unittest.TestCase):
    def test_boot_identity_preserves_mac_data_without_admitting_ipv6_as_the_role_address(self):
        descriptor, _, _ = public_fixture()

        def network(*args):
            link = dict(ifname="enp1s0", address=descriptor["mac"], addr_info=[
                dict(family="inet6", scope="global", local="2001:db8::10"),
                dict(family="inet", scope="global", local=descriptor["ipv4"]),
            ])
            if "-4" in args:
                del link["address"]
            return [link]

        with patch.object(guard.socket, "gethostname", return_value="homelab-installer"), \
             patch.object(guard.Path, "read_text", side_effect=[descriptor["domain_uuid"], descriptor["boot_id"], descriptor["ssh_host_key"]]), \
             patch.object(guard.Path, "resolve", return_value=Path("/drivers/virtio_net")), \
             patch.object(guard, "command_json", side_effect=network) as query:
            guard.verify_boot_identity(descriptor)
        query.assert_called_once_with(guard.IP, "-json", "address", "show", "up", "scope", "global")

    def test_role_allocation_and_temporary_host_identity_form_one_descriptor(self):
        descriptor, enrollment, inventory = public_fixture()
        guard.validate_descriptor(descriptor, enrollment, inventory)

    def test_an_extra_private_field_is_refused(self):
        descriptor, enrollment, inventory = public_fixture()
        descriptor["private_key"] = "synthetic-not-a-credential"
        with self.assertRaisesRegex(RuntimeError, "descriptor fields"):
            guard.validate_descriptor(descriptor, enrollment, inventory)

    def test_wrong_role_serial_capacity_and_network_are_refused(self):
        descriptor, enrollment, inventory = public_fixture()
        for field, value, reason in (("serial", "hap-2222222222224222", "serial"),
                                     ("logical_bytes", 34359738368, "capacity"),
                                     ("ipv4", "192.168.100.20", "address"),
                                     ("hostname", "builder", "hostname")):
            with self.subTest(field=field), self.assertRaisesRegex(RuntimeError, reason):
                guard.validate_descriptor({**descriptor, field: value}, enrollment, inventory)

    def test_installed_host_key_cannot_be_an_installer_pin(self):
        descriptor, enrollment, inventory = public_fixture()
        descriptor["ssh_host_key"] = enrollment["ssh"]["builder_host"]
        with self.assertRaisesRegex(RuntimeError, "temporary"):
            guard.validate_descriptor(descriptor, enrollment, inventory)

    def test_duplicate_json_fields_are_refused(self):
        with self.assertRaisesRegex(RuntimeError, "Duplicate"):
            json.loads('{"role":"builder","role":"app"}', object_pairs_hook=guard.unique_fields)


class WholeDiskTests(unittest.TestCase):
    def test_iso_and_loop_devices_do_not_choose_the_root_disk(self):
        descriptor, _, _ = public_fixture()
        disk = blank_disk()
        devices = [dict(type="rom", path="/dev/sr0"), dict(type="loop", path="/dev/loop0"), disk]
        self.assertEqual(guard.select_whole_disk(dict(blockdevices=devices), descriptor), disk)

    def test_a_second_whole_disk_is_refused_even_when_one_serial_matches(self):
        descriptor, _, _ = public_fixture()
        devices = [blank_disk(), {**blank_disk(), "serial": "hbk-different"}]
        with self.assertRaisesRegex(RuntimeError, "exactly one"):
            guard.select_whole_disk(dict(blockdevices=devices), descriptor)

    def test_readonly_partitioned_signed_or_mounted_disk_is_refused(self):
        descriptor, _, _ = public_fixture()
        for field, value in (("ro", True), ("children", [dict(type="part")]),
                              ("fstype", "ext4"), ("pttype", "gpt"), ("mountpoints", ["/mnt"])):
            with self.subTest(field=field), self.assertRaisesRegex(RuntimeError, "writable, unpartitioned"):
                guard.select_whole_disk(dict(blockdevices=[{**blank_disk(), field: value}]), descriptor)

    def test_an_unexpected_device_mapping_is_refused(self):
        descriptor, _, _ = public_fixture()
        with self.assertRaisesRegex(RuntimeError, "topology"):
            guard.select_whole_disk(dict(blockdevices=[blank_disk(), dict(type="crypt")]), descriptor)


class CompleteZeroScanTests(unittest.TestCase):
    def test_zero_contents_include_the_partial_final_chunk(self):
        size = 8 * 1024 * 1024 + 3
        with tempfile.TemporaryFile() as disk:
            disk.truncate(size)
            guard.verify_zero_contents(disk.fileno(), size)

    def test_nonzero_final_byte_is_refused(self):
        size = 8 * 1024 * 1024 + 3
        with tempfile.TemporaryFile() as disk:
            disk.truncate(size)
            disk.seek(size - 1)
            disk.write(b"X")
            disk.flush()
            with self.assertRaisesRegex(RuntimeError, "nonzero"):
                guard.verify_zero_contents(disk.fileno(), size)

    def test_short_and_long_devices_are_refused(self):
        for actual, expected, reason in ((4, 5, "ended"), (6, 5, "extends")):
            with self.subTest(actual=actual), tempfile.TemporaryFile() as disk:
                disk.truncate(actual)
                with self.assertRaisesRegex(RuntimeError, reason):
                    guard.verify_zero_contents(disk.fileno(), expected)


@contextmanager
def mocked_provisioning(enrollment, inventory):
    """Replace only live boundaries; no block-device or root-state access."""
    with ExitStack() as stack:
        stack.enter_context(patch.object(guard, "REVISION", "a" * 40))
        stack.enter_context(patch.object(guard.os, "geteuid", return_value=0))
        stack.enter_context(patch.object(guard, "read_json", side_effect=[enrollment, inventory]))
        stack.enter_context(patch.object(guard, "provisioning_lock", return_value=nullcontext(99)))
        mocks = {}
        for name in ("verify_boot_identity", "inspect_disk", "verify_open_device", "verify_zero_contents", "consume_intent"):
            mocks[name] = stack.enter_context(patch.object(guard, name))
        stack.enter_context(patch.object(guard.os, "open", return_value=71))
        stack.enter_context(patch.object(guard.os, "close"))
        stack.enter_context(patch.object(guard.os, "set_inheritable"))
        mocks["execute"] = stack.enter_context(patch.object(guard.os, "execve"))
        yield mocks


class DestructiveBoundaryTests(unittest.TestCase):
    def test_changed_identity_after_zero_scan_never_consumes_intent_or_executes_disko(self):
        descriptor, enrollment, inventory = public_fixture()
        with mocked_provisioning(enrollment, inventory) as mocks:
            before = dict(path="/dev/synthetic", rdev=1, inode=2)
            mocks["inspect_disk"].side_effect = [before, {**before, "inode": 3}]
            with self.assertRaisesRegex(RuntimeError, "changed during"):
                guard.provision(descriptor)
            mocks["verify_zero_contents"].assert_called_once_with(71, 85899345920)
            mocks["consume_intent"].assert_not_called()
            mocks["execute"].assert_not_called()

    def test_nonzero_disk_never_consumes_intent_or_executes_disko(self):
        descriptor, enrollment, inventory = public_fixture()
        with mocked_provisioning(enrollment, inventory) as mocks:
            mocks["inspect_disk"].return_value = dict(path="/dev/synthetic")
            mocks["verify_zero_contents"].side_effect = RuntimeError("nonzero final byte")
            with self.assertRaisesRegex(RuntimeError, "nonzero"):
                guard.provision(descriptor)
            mocks["consume_intent"].assert_not_called()
            mocks["execute"].assert_not_called()

    def test_successful_preflight_consumes_intent_before_entire_disko_executable(self):
        descriptor, enrollment, inventory = public_fixture()
        with mocked_provisioning(enrollment, inventory) as mocks:
            observed = dict(path="/dev/synthetic")
            mocks["inspect_disk"].return_value = observed
            steps = []
            mocks["consume_intent"].side_effect = lambda *args: steps.append("intent")
            mocks["execute"].side_effect = lambda *args: steps.append("disko")
            guard.provision(descriptor)
            self.assertEqual(steps, ["intent", "disko"])
            mocks["execute"].assert_called_once_with(guard.RAW_DISKO,
                [guard.RAW_DISKO, "--yes-wipe-all-disks"], guard.ENVIRONMENT)

    def test_existing_intent_is_never_overwritten_for_a_retry(self):
        descriptor, _, _ = public_fixture()
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            guard.consume_intent(directory, descriptor, dict(path="/dev/synthetic"))
            first = (directory / "intent.json").read_bytes()
            with self.assertRaises(FileExistsError):
                guard.consume_intent(directory, {**descriptor, "role": "app"}, {})
            self.assertEqual((directory / "intent.json").read_bytes(), first)


if __name__ == "__main__":
    unittest.main()
