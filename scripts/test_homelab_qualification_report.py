"""Qualification decisions and ref updates in an isolated local fixture repository."""

import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import homelab_qualification_report as qualification


REMOVED = {"guest_absent": True, "disk_absent": True}
BASE_REF = "refs/heads/main"
SOURCE_REF = "refs/heads/review"


class AttemptTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.directory / "report.json"

    def test_retains_incremental_check_output_in_an_exclusively_created_private_report(self):
        report = qualification.Report(self.directory, {"project": "fixture"}, {"suite", "scan"})
        report.record("suite", "passed", output="/nix/store/tested-fixture", exit_status=0)
        before = self.path.read_bytes()

        with self.assertRaises(FileExistsError):
            qualification.Report(self.directory, {"project": "different"}, {"suite"})

        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        data = qualification.read_report(self.directory)
        self.assertEqual(data["status"], "in_progress")
        self.assertEqual(data["required_checks"], ["scan", "suite"])
        self.assertEqual(data["checks"], {
            "suite": {"result": "passed", "evidence": {"output": "/nix/store/tested-fixture", "exit_status": 0}},
        })

    def test_a_check_retry_cannot_replace_the_recorded_disposition(self):
        report = qualification.Report(self.directory, {}, {"suite"})
        report.record("suite", "failed", exit_status=1)
        before = self.path.read_bytes()
        report.record("suite", "failed", exit_status=1)

        with self.assertRaisesRegex(qualification.ReportError, "Check result already exists"):
            report.record("suite", "passed", exit_status=0)

        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(report.finish(REMOVED), "failed")

    def test_an_unavailable_required_check_keeps_the_attempt_unavailable(self):
        report = qualification.Report(self.directory, {}, {"scan"})
        report.record("scan", "unavailable", reason="advisory database unavailable")

        self.assertEqual(report.finish(REMOVED), "unavailable")

    def test_a_missing_required_check_fails_after_confirmed_teardown(self):
        report = qualification.Report(self.directory, {}, {"scan", "suite"})
        report.record("suite", "passed")

        self.assertEqual(report.finish(REMOVED), "failed")

    def test_pass_requires_independent_confirmation_of_both_guest_and_disk_removal(self):
        for teardown in ({"guest_absent": True}, {"disk_absent": True},
                         {"guest_absent": True, "disk_absent": 1}):
            with self.subTest(teardown=teardown), tempfile.TemporaryDirectory() as directory:
                report = qualification.Report(Path(directory), {}, {"suite"})
                report.record("suite", "passed")

                self.assertEqual(report.finish(teardown), "failed")

    def test_a_recovered_waiting_attempt_keeps_its_superseded_verdict_after_the_old_runner_returns(self):
        report = qualification.Report(self.directory, {}, {"suite"})
        self.assertEqual(qualification.read_report(self.directory)["status"], "in_progress")

        self.assertEqual(qualification.abandon(self.directory, REMOVED, superseded=True), "superseded")
        self.assertEqual(report.finish(REMOVED), "superseded")
        with self.assertRaisesRegex(qualification.ReportError, "already finished"):
            report.record("suite", "passed")

        data = qualification.read_report(self.directory)
        self.assertEqual(data["teardown"], REMOVED)
        self.assertEqual(data["checks"], {})

    def test_repeated_cleanup_preserves_a_terminal_pass_and_handles_an_absent_report(self):
        self.assertIsNone(qualification.abandon(self.directory, REMOVED))
        report = qualification.Report(self.directory, {}, {"suite"})
        report.record("suite", "passed")
        self.assertEqual(report.finish(REMOVED), "passed")
        before = self.path.read_bytes()

        self.assertEqual(qualification.abandon(self.directory, {}, superseded=True), "passed")
        self.assertEqual(self.path.read_bytes(), before)


class MergeTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = directory / "fixture.git"
        self.repo.mkdir()
        self.directory = directory / "attempt"
        self.directory.mkdir(mode=0o700)
        self.git("init", "--bare")
        self.tree = self.git("mktree", data="")
        self.baseline = self.commit("feat: A")
        self.base = self.commit("docs: current main", self.baseline)
        self.source = self.commit("fix: review candidate", self.baseline)
        self.integrated = self.commit("merge review", self.base, self.source)
        self.git("update-ref", BASE_REF, self.base)
        self.git("update-ref", SOURCE_REF, self.source)
        self.inputs = {
            "project": "fixture", "target": "lab", "candidate": self.integrated,
            "source": self.source, "base": self.base, "integrated": self.integrated,
            "accepted_baseline": self.baseline, "target_inputs": {"fixture": "http", "revision_count": 1},
            "check_definitions": {"fixture-suite": {"command": "./test-fixture"}},
        }

    def git(self, *args, data=None):
        result = subprocess.run(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
             "-C", str(self.repo), *args], input=data, capture_output=True, check=True, text=True,
            env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
        )
        return result.stdout.strip()

    def commit(self, subject, *parents):
        return self.git("commit-tree", self.tree, "-m", subject,
                        *(argument for parent in parents for argument in ("-p", parent)))

    def merge(self):
        return qualification.merge_review(self.repo, source_ref=SOURCE_REF, base_ref=BASE_REF,
                                          directory=self.directory, expected_inputs=self.inputs)

    def passing_report(self):
        report = qualification.Report(self.directory, self.inputs, {"fixture-suite"})
        report.record("fixture-suite", "passed", exit_status=0)
        self.assertEqual(report.finish(REMOVED), "passed")

    def test_a_current_pass_merges_the_tested_commit_and_cannot_be_replayed(self):
        self.passing_report()

        self.assertEqual(self.merge(), self.integrated)
        self.assertEqual(self.git("rev-parse", BASE_REF), self.integrated)
        self.assertEqual(self.git("rev-parse", SOURCE_REF), self.source)
        with self.assertRaisesRegex(qualification.ReportError, BASE_REF):
            self.merge()
        self.assertEqual(self.git("rev-parse", BASE_REF), self.integrated)

    def test_a_failed_fixture_check_cannot_update_main(self):
        report = qualification.Report(self.directory, self.inputs, {"fixture-suite"})
        report.record("fixture-suite", "failed", exit_status=1)
        self.assertEqual(report.finish(REMOVED), "failed")

        with self.assertRaisesRegex(qualification.ReportError, "status is failed"):
            self.merge()

        self.assertEqual(self.git("rev-parse", BASE_REF), self.base)

    def test_an_incomplete_attempt_cannot_merge_while_a_check_waits(self):
        qualification.Report(self.directory, self.inputs, {"fixture-suite"})

        with self.assertRaisesRegex(qualification.ReportError, "status is in_progress"):
            self.merge()

        self.assertEqual(self.git("rev-parse", BASE_REF), self.base)

    def test_a_canceled_or_superseded_check_cannot_merge_after_teardown(self):
        for disposition in ("canceled", "superseded", "unavailable"):
            with self.subTest(disposition=disposition):
                report = qualification.Report(self.directory, self.inputs, {"fixture-suite"})
                report.record("fixture-suite", disposition)
                self.assertEqual(report.finish(REMOVED), disposition)

                with self.assertRaisesRegex(qualification.ReportError, f"status is {disposition}"):
                    self.merge()

                self.assertEqual(self.git("rev-parse", BASE_REF), self.base)
                (self.directory / "report.json").unlink()

    def test_missing_evidence_cannot_authorize_a_merge(self):
        with self.assertRaisesRegex(qualification.ReportError, "report unavailable"):
            self.merge()

        self.assertEqual(self.git("rev-parse", BASE_REF), self.base)

    def test_validation_requires_exact_current_identity_and_definitions(self):
        self.passing_report()
        for field, changed in {
            "project": "other", "target": "other", "candidate": self.source, "source": self.base,
            "base": self.source, "integrated": self.source, "accepted_baseline": self.source,
            "target_inputs": {"fixture": "http", "revision_count": True},
            "check_definitions": {"fixture-suite": {"command": "true"}},
        }.items():
            with self.subTest(field=field):
                with self.assertRaisesRegex(qualification.ReportError, f"input differs: {field}"):
                    qualification.validate_review(self.directory, {**self.inputs, field: changed})

    def test_a_pass_claim_with_a_missing_check_or_unconfirmed_teardown_is_rejected(self):
        self.passing_report()
        path = self.directory / "report.json"
        good = qualification.read_report(self.directory)
        for field, changed in {"checks": {}, "teardown": {"guest_absent": True}}.items():
            with self.subTest(field=field):
                path.write_text(json.dumps({**good, field: changed}), encoding="utf-8")

                with self.assertRaisesRegex(qualification.ReportError, "requires every check"):
                    self.merge()

                self.assertEqual(self.git("rev-parse", BASE_REF), self.base)

    def test_a_shortened_check_list_cannot_authorize_a_merge(self):
        self.inputs["check_definitions"]["scanner"] = {"command": "secret-scan"}
        self.passing_report()

        with self.assertRaisesRegex(qualification.ReportError, "Required check list differs"):
            self.merge()

        self.assertEqual(self.git("rev-parse", BASE_REF), self.base)

    def test_reversing_the_tested_merge_parents_cannot_authorize_a_merge(self):
        self.inputs["candidate"] = self.inputs["integrated"] = self.commit("reversed merge", self.source, self.base)
        self.passing_report()

        with self.assertRaisesRegex(qualification.ReportError, "ordered parents"):
            self.merge()

        self.assertEqual(self.git("rev-parse", BASE_REF), self.base)

    def test_a_source_advance_immediately_before_the_ref_transaction_blocks_the_merge(self):
        self.passing_report()
        newer = self.commit("fix: updated candidate", self.source)
        original_git = qualification._git

        def move_source(repo, *args, **kwargs):
            if args[0] == "update-ref":
                self.git("update-ref", SOURCE_REF, newer, self.source)
            return original_git(repo, *args, **kwargs)

        with patch.object(qualification, "_git", side_effect=move_source):
            with self.assertRaisesRegex(qualification.ReportError, SOURCE_REF):
                self.merge()

        self.assertEqual(self.git("rev-parse", BASE_REF), self.base)
        self.assertEqual(self.git("rev-parse", SOURCE_REF), newer)

    def test_a_base_advance_immediately_before_the_ref_transaction_preserves_the_new_base(self):
        self.passing_report()
        newer = self.commit("docs: updated main", self.base)
        original_git = qualification._git

        def move_base(repo, *args, **kwargs):
            if args[0] == "update-ref":
                self.git("update-ref", BASE_REF, newer, self.base)
            return original_git(repo, *args, **kwargs)

        with patch.object(qualification, "_git", side_effect=move_base):
            with self.assertRaisesRegex(qualification.ReportError, BASE_REF):
                self.merge()

        self.assertEqual(self.git("rev-parse", BASE_REF), newer)
        self.assertEqual(self.git("rev-parse", SOURCE_REF), self.source)


if __name__ == "__main__":
    unittest.main()
