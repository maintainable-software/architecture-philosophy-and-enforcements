from pathlib import Path
import tempfile
import unittest

import homelab_counter_v1_vm as rehearsal
import homelab_counter_vm as machines


class RecoveryDiskIsolation(unittest.TestCase):
    def test_shared_installer_filesystem_uuid_is_allowed_but_shared_host_disk_is_refused(self):
        source = {"domain": "original", "disk_serial": "counter-original", "marker_sha256": "source-marker",
                  "ssh_host_fingerprint": "source-key", "root_uuid": "image-root",
                  "host_file": {"device": 42, "inode": 101}}
        recovered = {"domain": "recovery", "disk_serial": "counter-copy", "marker_sha256": "copy-marker",
                     "ssh_host_fingerprint": "recovery-key", "root_uuid": "image-root",
                     "host_file": {"device": 42, "inode": 202}}
        rehearsal._require_independent(source, recovered)
        recovered["host_file"] = {"device": 42, "inode": 101}
        with self.assertRaisesRegex(RuntimeError, "source disk inode"):
            rehearsal._require_independent(source, recovered)

    def test_retry_reuses_its_own_allocation_and_refuses_a_different_payload(self):
        with tempfile.TemporaryDirectory() as temporary:
            drill = Path(temporary)
            directory = rehearsal._allocation(drill, {"payload": "original-export"})
            owner = machines._owner(directory)
            self.assertTrue(owner["disposable"])
            self.assertEqual(rehearsal._allocation(drill, {"payload": "original-export"}), directory)
            with self.assertRaisesRegex(RuntimeError, "another rehearsal"):
                rehearsal._allocation(drill, {"payload": "later-export"})
            self.assertEqual(machines._owner(directory), owner)

    def test_existing_enrolled_vm_is_rejected_before_it_can_be_started(self):
        with tempfile.TemporaryDirectory() as temporary:
            drill = Path(temporary)
            directory = drill / "v1-guest"
            directory.mkdir(mode=0o700)
            owner = machines._owner(directory, create=True)
            with self.assertRaisesRegex(RuntimeError, "another rehearsal"):
                rehearsal._allocation(drill, {"payload": "original-export"})
            self.assertEqual(machines._owner(directory), owner)


if __name__ == "__main__":
    unittest.main()
