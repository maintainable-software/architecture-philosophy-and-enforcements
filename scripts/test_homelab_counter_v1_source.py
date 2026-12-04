"""Regression checks for preserving the authoritative boot across v2 database export."""

import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from homelab_counter_v1_source import capture_source, verify_source
from homelab_counter_backup import sha256_file
from homelab_disk_state import read_json


def original_counter(folder):
    controller = Mock(target="counter")
    controller.state_path = folder / "release.json"
    controller.state_path.write_text('{"release":"v2"}')
    controller.state.return_value = {"accepted": {"artifact": {"revision": "v2"}}}
    controller.smoke.return_value = {
        "identity": {"revision": "v2", "domain": "original", "boot_id": "initial-boot", "system": "/v2",
                     "booted": "/v2", "profile": "/v2", "disk_serial": "original-disk",
                     "root_uuid": "filesystem", "marker_sha256": "enrolled-marker"},
        "observed": {"boot_id": "initial-boot", "web": {"pid": 432}, "worker": {"pid": 433},
                     "database": {"schema": 2, "counts": [2, 2], "jobs": [[1, 1], [2, 1]]}},
    }
    return controller


class OriginalCounterCaptureTests(unittest.TestCase):
    def test_lost_copy_reply_still_checks_both_writers_thawed_and_records_serving_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            operation = Path(temporary)
            controller = original_counter(operation)
            with patch("homelab_counter_v1_source._capture_releases", return_value=({}, {}, {})), \
                    patch("homelab_counter_v1_source._frozen_copy", side_effect=TimeoutError("SSH timed out")):
                with self.assertRaisesRegex(TimeoutError, "SSH timed out"):
                    capture_source(controller, operation)
            guest = controller.machines.connect.return_value
            self.assertEqual(guest.remote.call_args.args[0], "confirm-writers-thawed")
            self.assertEqual(read_json(operation / "source-resumed.json")["observed"]["worker"]["pid"], 433)
            self.assertEqual(controller.smoke.call_count, 2)

    def test_a_restarted_worker_cannot_pass_as_the_unchanged_original(self):
        with tempfile.TemporaryDirectory() as temporary:
            operation = Path(temporary)
            controller = original_counter(operation)
            capture = {"before": copy.deepcopy(controller.smoke.return_value),
                       "release_state_sha256": sha256_file(controller.state_path)}
            controller.smoke.return_value["observed"]["worker"]["pid"] = 901
            with self.assertRaisesRegex(RuntimeError, "services or counter data changed"):
                verify_source(controller, operation, capture)

    def test_refuses_a_different_pair_of_completed_jobs_before_freezing_the_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            operation = Path(temporary)
            controller = original_counter(operation)
            controller.smoke.return_value["observed"]["database"]["jobs"] = [[1, 1], [9, 1]]
            with patch("homelab_counter_v1_source._capture_releases", return_value=({}, {}, {})):
                with self.assertRaisesRegex(RuntimeError, "completed jobs 1 and 2"):
                    capture_source(controller, operation)
            controller.machines.connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
