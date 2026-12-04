import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import homelab_counter_vm as vm
from homelab_disk_state import private, write_json


class CounterDiskOwnership(unittest.TestCase):
    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.directory = Path(state.name)

    def test_cleanup_refuses_the_persistent_counter_before_contacting_libvirt(self):
        vm._owner(self.directory, create=True)
        with patch.object(vm, "teardown") as teardown:
            with self.assertRaisesRegex(RuntimeError, "persistent counter"):
                vm.cleanup(self.directory)
            teardown.assert_not_called()

    def test_disposable_flag_alone_cannot_reclassify_a_persistent_disk(self):
        owner = vm._owner(self.directory, create=True)
        write_json(self.directory / "owner.json", {**owner, "disposable": True})
        with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
            vm.cleanup(self.directory)

    def test_partial_target_has_a_separate_persistent_domain_and_rejects_default_target_access(self):
        owner = vm._owner(self.directory, create=True, target="counter-partial")
        self.assertEqual(owner["name"], "nixos-homelab-counter-partial")
        with self.assertRaisesRegex(RuntimeError, "different target"):
            vm.connect(self.directory, self.directory)

    def test_recovery_disk_is_bound_to_its_own_persistent_domain(self):
        owner = vm._owner(self.directory, create=True, target="counter-recovery")
        self.assertEqual(owner["name"], "nixos-homelab-counter-recovery")
        for other in ("counter", "counter-partial"):
            with self.subTest(target=other), self.assertRaisesRegex(RuntimeError, "different target"):
                vm.connect(self.directory, self.directory, target=other)
        with self.assertRaisesRegex(RuntimeError, "persistent counter"):
            vm.cleanup(self.directory, target="counter-recovery")

    def test_only_the_qualifying_target_can_clean_up_its_disposable_counter(self):
        owner = vm._owner(self.directory, create=True, disposable=True, target="counter-partial")
        with patch.object(vm, "teardown") as teardown:
            with self.assertRaisesRegex(RuntimeError, "different target"):
                vm.cleanup(self.directory)
            teardown.assert_not_called()
            vm.cleanup(self.directory, target="counter-partial")
            teardown.assert_called_once_with(self.directory, owner)

    def test_existing_counter_enrollment_without_target_stays_bound_to_the_original_name(self):
        owner = vm._owner(self.directory, create=True)
        del owner["target"]
        write_json(self.directory / "owner.json", owner)
        self.assertEqual(vm._owner(self.directory)["name"], "nixos-homelab-counter")
        with self.assertRaisesRegex(RuntimeError, "different target"):
            vm._owner(self.directory, create=True, target="counter-partial")

    def test_cleanup_preserves_a_replacement_disk_at_a_disposable_path(self):
        vm._owner(self.directory, create=True, disposable=True)
        assets = self.directory / "assets"
        assets.mkdir(mode=0o700)
        disk = assets / "system.qcow2"
        disk.touch(mode=0o600)
        write_json(assets / "disk.json", {"identity": private(disk)})
        replacement = assets / "replacement"
        replacement.touch(mode=0o600)
        os.replace(replacement, disk)
        with self.assertRaisesRegex(RuntimeError, "Recorded identity changed"):
            vm.cleanup(self.directory)
        self.assertTrue(disk.exists())

    def test_enrollment_preserves_an_unregistered_nonempty_directory(self):
        disk = self.directory / "system.qcow2"
        disk.touch(mode=0o600)
        with self.assertRaisesRegex(RuntimeError, "unregistered state"):
            vm._owner(self.directory, create=True)
        self.assertFalse((self.directory / "owner.json").exists())
