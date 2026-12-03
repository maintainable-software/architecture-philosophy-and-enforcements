import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import homelab_gitlab_target as target
from homelab_disk_state import private, write_json


class PersistentGitLabTargetTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def test_refuses_a_replacement_disk_at_the_enrolled_path(self):
        disk = self.directory / "system.qcow2"
        disk.touch(mode=0o600)
        write_json(self.directory / "disk.json", {"identity": private(disk)})
        other = self.directory / "other.qcow2"
        other.touch(mode=0o600)
        os.replace(other, disk)
        with self.assertRaisesRegex(RuntimeError, "Recorded identity changed"):
            target._check_disk(self.directory)

    def test_untrusted_gitlab_runtime_is_rejected_before_target_creation(self):
        git = Mock()
        git.file.return_value = b"different runtime definition"
        with patch.object(target, "ReleaseGit", return_value=git), patch.object(target, "_start") as start:
            with self.assertRaisesRegex(RuntimeError, "differs from the trusted production definition"):
                target.prepare(self.directory, self.directory, "a" * 40, None, self.directory)
        start.assert_not_called()

    def test_refuses_https_acceptance_when_a_different_closure_is_selected_for_the_next_boot(self):
        guest = Mock()
        manifest = {"revision": "a" * 40, "system": "/nix/store/current"}
        observation = {**manifest, "booted": manifest["system"], "profile": "/nix/store/other"}
        with patch.object(target, "_active_guest", return_value=guest), \
                patch.object(target, "_identity", return_value=observation), patch.object(target, "_smoke_https") as smoke:
            with self.assertRaisesRegex(RuntimeError, "running target closure"):
                target.observe(self.directory, manifest["revision"], manifest, self.directory)
        smoke.assert_not_called()

    def test_https_redirect_with_the_expected_revision_body_is_rejected(self):
        revision = "a" * 40
        body = self.directory / "persistent-https-0.body"
        body.write_text(revision + "\n")
        status = self.directory / "persistent-https-0.stdout"
        status.write_text("302")
        guest = Mock(owner={"https_port": 31044})
        guest.run.directory = self.directory
        guest.run.exec.return_value = 0, status
        with self.assertRaisesRegex(RuntimeError, "requires a 200 response"):
            target._smoke_https(guest, revision)
        command = guest.run.exec.call_args.args[1]
        self.assertIn("%{response_code}", command)
        self.assertNotIn("--location", command)

    def test_refuses_an_accepted_filesystem_with_a_changed_marker(self):
        boot_id = "a0ac4dd8-6c66-4a05-acab-e7d63f721515"
        closure = "/nix/store/" + "0" * 32 + "-nixos-system-gitlab-http"
        observation = self.directory / "observation"
        observation.write_text("\n".join([boot_id, closure, closure, closure, "gitlab-serial", "root-id", "changed"]))
        write_json(self.directory / "anchor.json", {"root_uuid": "root-id", "marker_sha256": "original"})
        guest = Mock(owner={"disk_serial": "gitlab-serial"})
        guest.remote.return_value = 0, observation
        with self.assertRaisesRegex(RuntimeError, "filesystem or marker changed"):
            target._identity(guest, self.directory)


if __name__ == "__main__":
    unittest.main()
