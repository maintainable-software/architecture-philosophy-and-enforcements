import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from homelab_disk_state import read_json, write_json
from homelab_gitlab_release import GitLabMain, install_first


class FirstGitLabInstallationTest(unittest.TestCase):
    def setUp(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run = state / "run"
        self.run.mkdir(mode=0o700)
        self.job = "gitlab-123"
        self.revision = "a" * 40
        self.controller = Mock()
        self.controller.git = Mock(spec=GitLabMain)
        self.controller.qualifications = state
        self.controller.adapter.directory = state
        self.installation = state / "installation.json"
        build = {"fixture": "/nix/store/test-fixture", "fixture_nar_hash": "qualified-hash"}
        self.controller.adapter.prepare.return_value = {"revision": self.revision, **build}
        self.report = {"inputs": {"accepted_baseline": None, "candidate": self.revision,
                                  "target_inputs": {"candidate_flake_lock_sha256": "a"}},
                       "checks": {"build": {"evidence": build}}}
        (state / self.job).mkdir(mode=0o700)
        write_json(state / self.job / "report.json", self.report)

    def install(self):
        return install_first(self.controller, self.revision, self.job, self.run, self.report)

    def test_interrupted_first_switch_can_be_observed_after_main_moves_without_reissuing_activation(self):
        self.controller.adapter.activate.side_effect = RuntimeError("operator lost contact")
        with self.assertRaisesRegex(RuntimeError, "lost contact"):
            self.install()
        self.assertEqual(read_json(self.installation)["phase"], "activating")
        self.controller.initialize.assert_not_called()
        self.controller.git.assert_tip.reset_mock()
        self.controller.git.assert_tip.side_effect = RuntimeError("main has moved")
        self.install()
        self.controller.git.assert_tip.assert_not_called()
        self.controller.adapter.activate.assert_called_once()
        self.controller.adapter.prepare.assert_called_once()
        self.controller.initialize.assert_called_once()
        governed_start, manifest = self.controller.initialize.call_args.args
        self.assertEqual(governed_start, self.revision)
        self.assertEqual(manifest["evidence"]["run_id"], self.job)
        evidence = Path(manifest["evidence"]["qualification"])
        self.assertEqual(manifest["evidence"]["qualification_sha256"], hashlib.sha256(evidence.read_bytes()).hexdigest())

    def test_main_advancing_during_preparation_keeps_the_target_at_its_pre_switch_state(self):
        self.controller.git.assert_tip.side_effect = [None, RuntimeError("main advanced")]
        with self.assertRaisesRegex(RuntimeError, "main advanced"):
            self.install()
        self.controller.adapter.activate.assert_not_called()
        self.controller.initialize.assert_not_called()
        self.assertEqual(read_json(self.installation)["phase"], "prepared")

    def test_newly_qualified_tip_can_replace_a_preparation_whose_switch_was_never_issued(self):
        self.controller.git.assert_tip.side_effect = [None, RuntimeError("main advanced")]
        with self.assertRaisesRegex(RuntimeError, "main advanced"):
            self.install()
        next_revision = "b" * 40
        next_job = "gitlab-456"
        report_directory = self.controller.qualifications / next_job
        report_directory.mkdir(mode=0o700)
        next_report = {**self.report, "inputs": {**self.report["inputs"], "candidate": next_revision}}
        write_json(report_directory / "report.json", next_report)
        build = next_report["checks"]["build"]["evidence"]
        self.controller.adapter.prepare.return_value = {"revision": next_revision, **build}
        self.controller.git.assert_tip.side_effect = None
        install_first(self.controller, next_revision, next_job, self.run, next_report)
        self.controller.adapter.activate.assert_called_once()
        manifest, _ = self.controller.adapter.activate.call_args.args
        self.assertEqual(manifest["revision"], next_revision)
        self.assertEqual(manifest["evidence"]["run_id"], next_job)


if __name__ == "__main__":
    unittest.main()
