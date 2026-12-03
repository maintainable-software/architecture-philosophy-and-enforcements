from importlib import import_module
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from homelab_disk_state import write_json
from homelab_qualification_report import Report


controller = import_module("homelab-gitlab-qualify")
SHA = "a" * 40


class GitLabQualificationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.expected = {"candidate": SHA, "check_definitions": {"fresh-install": {}}}

    def record_https_and_teardown(self, response):
        body = self.directory / "fresh-https-0.stdout"
        body.write_text(response)
        body.chmod(0o600)
        report = Report(self.directory, self.expected, ["fresh-install"])
        report.record("fresh-install", "passed", workload="http", revision=SHA, https_response=body.name)
        teardown = {"guest_absent": True, "disk_absent": True}
        write_json(self.directory / "teardown.json", teardown)
        report.finish(teardown)

    def test_confirms_the_https_response_and_actual_cleanup_record(self):
        self.record_https_and_teardown(SHA + "\n")
        controller.verify_result(self.directory, self.expected)

    def test_rejects_an_http_response_serving_another_revision(self):
        self.record_https_and_teardown("b" * 40 + "\n")
        with self.assertRaisesRegex(RuntimeError, "endpoint did not return"):
            controller.verify_result(self.directory, self.expected)

    def test_rejects_a_passing_report_when_disk_removal_is_unconfirmed(self):
        self.record_https_and_teardown(SHA + "\n")
        write_json(self.directory / "teardown.json", {"guest_absent": True, "disk_absent": False})
        with self.assertRaisesRegex(RuntimeError, "cleanup must both be confirmed"):
            controller.verify_result(self.directory, self.expected)

    def test_rejects_reuse_of_an_existing_job_for_a_different_sha(self):
        self.record_https_and_teardown(SHA + "\n")
        other = {**self.expected, "candidate": "b" * 40}
        with self.assertRaisesRegex(RuntimeError, "No passing qualification for these inputs"):
            controller.verify_result(self.directory, other)

    def test_rejects_a_ref_or_path_in_the_request_before_accessing_host_state(self):
        with patch.object(controller, "operator_directory") as state:
            for job, revision in (("../request", SHA), ("41", "main"), ("41", "@" + SHA)):
                with self.subTest(job=job, revision=revision), self.assertRaisesRegex(RuntimeError, "job ID"):
                    controller.qualify(job, revision)
        state.assert_not_called()


if __name__ == "__main__":
    unittest.main()
