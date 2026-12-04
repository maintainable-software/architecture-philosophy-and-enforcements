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
