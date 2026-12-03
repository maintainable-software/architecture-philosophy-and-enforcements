"""M6 state fixture tests against private temporary paths, without a guest."""

import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


FIXTURE = Path(__file__).resolve().parents[1] / "infra/tests/homelab-state.py"
RELEASE_A = "a" * 40
RELEASE_B = "b" * 40
RELEASE_C = "c" * 40
SEED = b"seed-alpha\nseed-beta\n"
BOOT = "4eee092e-c6e9-4ad9-b257-64d93c1ffe4d"
RUN = """
import os
from pathlib import Path
import runpy
import sys

program = runpy.run_path(sys.argv[1])["main"]
root = Path(sys.argv[2])
program.__globals__.update(
    ROOT=root / "state",
    RUNTIME=root / "runtime",
    CONTROLS=root / "controls",
    BOOT_ID=root / "boot-id",
    OWNER_UID=os.geteuid(),
)
sys.exit(program(sys.argv[3], int(sys.argv[4]), sys.argv[5:]))
"""


class FixtureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temporary = Path(temporary.name)
        self.root = self.temporary / "state"
        self.runtime = self.temporary / "runtime"
        self.controls = self.temporary / "controls"
        self.boot_id = self.temporary / "boot-id"
        self.state = self.root / "state-fixture"
        self.records = self.state / "records"
        self.format = self.state / "format"
        self.attempts = self.root / "state-fixture.migrations"
        for directory in (self.root, self.runtime, self.controls):
            directory.mkdir(mode=0o700)
        self.boot_id.write_text(BOOT + "\n")

    def command(self, *args, revision=RELEASE_A, format=1):
        return [sys.executable, "-c", RUN, str(FIXTURE), str(self.temporary), revision, str(format), *map(str, args)]

    def cli(self, *args, revision=RELEASE_A, format=1, check=True):
        return subprocess.run(
            self.command(*args, revision=revision, format=format), capture_output=True, text=True, check=check, timeout=8,
        )

    def expect_failure(self, message, *args, **kwargs):
        failed = self.cli(*args, **kwargs, check=False)
        self.assertEqual(failed.returncode, 1)
        self.assertIn(message, failed.stderr)
        self.assertEqual(failed.stdout, "")

    def new_stage(self):
        stage = self.temporary / "export"
        stage.mkdir(mode=0o700)
        return stage

    def test_start_and_smoke_refuse_to_initialize_state_before_ready(self):
        self.expect_failure("until its ready gate is published", "start")
        self.expect_failure("until its ready gate is published", "smoke", RELEASE_A)
        self.assertEqual(json.loads(self.cli("inspect").stdout),
                         {"ready": False, "format": None, "fence": None, "records_sha256": None})
        self.assertFalse(self.state.exists())
        self.assertFalse((self.runtime / "serving.json").exists())

    def test_compatible_releases_preserve_an_acknowledged_record_and_can_append_after_rollback(self):
        self.cli("seed")
        self.cli("start", revision=RELEASE_B)
        self.assertEqual(json.loads(self.cli("append", "marker-from-B", revision=RELEASE_B).stdout),
                         {"acknowledged": "marker-from-B"})
        (self.runtime / "serving.json").unlink()
        self.cli("start")
        self.assertEqual(json.loads(self.cli("smoke", RELEASE_A).stdout)["revision"], RELEASE_A)
        self.assertEqual(json.loads(self.cli("append", "marker-after-rollback").stdout),
                         {"acknowledged": "marker-after-rollback"})
        self.assertEqual(self.records.read_bytes(), b"seed-alpha\nseed-beta\nmarker-from-B\nmarker-after-rollback\n")
        self.expect_failure("requires absent state", "seed")

    def test_smoke_and_append_reject_a_stale_boot_marker(self):
        self.cli("seed")
        self.cli("start")
        self.boot_id.write_text("a89abe6a-7aa4-4420-897e-d16e26ca8c44\n")
        self.expect_failure("on the current boot", "smoke", RELEASE_A)
        self.expect_failure("on the current boot", "append", "unexpected")
        self.assertEqual(self.records.read_bytes(), SEED)

    def test_append_reports_no_acknowledgement_when_records_fsync_fails(self):
        self.cli("seed")
        self.cli("start")
        main = runpy.run_path(str(FIXTURE))["main"]
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(main.__globals__, ROOT=self.root, RUNTIME=self.runtime,
                        BOOT_ID=self.boot_id, OWNER_UID=os.geteuid()), \
                patch.object(os, "fsync", side_effect=OSError("test fsync failure")), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = main(RELEASE_A, 1, ["append", "not-acknowledged"])
        self.assertEqual(result, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("test fsync failure", stderr.getvalue())

    def test_persistent_fence_blocks_new_writes_and_allows_a_consistent_read_only_export(self):
        self.cli("seed")
        self.cli("start")
        self.cli("append", "before-fence")
        self.cli("fence", "run-before-migrate")
        self.cli("fence", "run-before-migrate")
        self.expect_failure("another operation", "fence", "run-other")
        self.expect_failure("writers are fenced", "append", "must-not-appear")
        self.expect_failure("token differs", "unfence", "run-other")
        stage = self.new_stage()
        self.cli("export", stage)
        self.assertEqual(sorted(entry.name for entry in stage.iterdir()), ["format", "records"])
        self.assertEqual((stage / "format").read_bytes(), b"1\n")
        self.assertEqual((stage / "records").read_bytes(), b"seed-alpha\nseed-beta\nbefore-fence\n")
        self.cli("unfence", "run-before-migrate")
        self.cli("append", "after-fence")
        self.assertEqual((stage / "records").read_bytes(), b"seed-alpha\nseed-beta\nbefore-fence\n")

    def test_export_failure_leaves_empty_stage_and_returns_failure(self):
        self.cli("seed")
        (self.controls / "export-mode").write_text("fail\n")
        stage = self.new_stage()
        self.expect_failure("export failed by drill request", "export", stage)
        self.assertEqual(list(stage.iterdir()), [])
        self.assertEqual(self.records.read_bytes(), SEED)

    def test_partial_export_cannot_present_a_complete_stage_or_return_success(self):
        self.cli("seed")
        (self.controls / "export-mode").write_text("partial\n")
        stage = self.new_stage()
        self.expect_failure("export stopped after writing records", "export", stage)
        self.assertEqual([entry.name for entry in stage.iterdir()], ["records"])
        self.assertEqual((stage / "records").read_bytes(), SEED)

    def test_migration_requires_the_target_release_and_its_own_fence(self):
        self.cli("seed")
        self.cli("fence", "run-migrate")
        self.expect_failure("format-2 release", "migrate", "run-migrate")
        self.expect_failure("operation's writer fence", "migrate", "run-other", revision=RELEASE_C, format=2)
        self.assertFalse(self.attempts.exists())
        self.assertEqual(self.format.read_bytes(), b"1\n")

    def test_failed_migration_can_retry_then_refuses_old_release_and_preserves_every_record(self):
        self.cli("seed")
        self.cli("start")
        self.cli("append", "before-migration")
        self.cli("fence", "run-migrate")
        failure = self.controls / "migration-mode"
        failure.write_text("fail\n")
        self.expect_failure("stopped before the format switch", "migrate", "run-migrate", revision=RELEASE_C, format=2)
        self.assertEqual(self.format.read_bytes(), b"1\n")
        self.assertEqual(self.records.read_bytes(), b"seed-alpha\nseed-beta\nbefore-migration\n")
        self.assertEqual(len(self.attempts.read_text().splitlines()), 1)
        self.expect_failure("writers are fenced", "append", "must-not-appear")

        failure.unlink()
        migrated = self.cli("migrate", "run-migrate", revision=RELEASE_C, format=2)
        self.assertEqual(json.loads(migrated.stdout), {"format": 2, "changed": True})
        retry = self.cli("migrate", "run-migrate", revision=RELEASE_C, format=2)
        self.assertEqual(json.loads(retry.stdout), {"format": 2, "changed": False})
        self.assertEqual(self.format.read_bytes(), b"2\n")
        self.expect_failure("state format 2 is incompatible", "smoke", RELEASE_A)
        self.expect_failure("on the current boot", "unfence", "run-migrate", revision=RELEASE_C, format=2)

        (self.runtime / "serving.json").unlink()
        self.cli("start", revision=RELEASE_C, format=2)
        self.cli("unfence", "run-migrate", revision=RELEASE_C, format=2)
        self.cli("append", "after-migration", revision=RELEASE_C, format=2)
        self.expect_failure("state format 2 is incompatible", "append", "old-write")
        self.assertEqual(self.records.read_bytes(), b"seed-alpha\nseed-beta\nbefore-migration\nafter-migration\n")

    def test_interrupted_staged_migration_releases_lock_without_ack_and_retries_with_same_fence(self):
        self.cli("seed")
        self.cli("start")
        self.cli("fence", "run-interrupted")
        delay = self.controls / "migration-mode"
        delay.write_text("delay\n")
        with subprocess.Popen(self.command("migrate", "run-interrupted", revision=RELEASE_C, format=2),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            try:
                deadline = time.monotonic() + 5
                while not (self.state / ".format.stage").exists() and process.poll() is None:
                    self.assertLess(time.monotonic(), deadline, "migration never reached the staged format")
                    time.sleep(0.01)
                self.assertIsNone(process.poll(), "migration exited before the deliberate interruption")
                self.expect_failure("writers are fenced", "append", "during-migration")
                inspected = json.loads(self.cli("inspect").stdout)
                self.assertEqual((inspected["format"], inspected["fence"]), (1, "run-interrupted"))
                self.expect_failure("already in progress", "unfence", "run-interrupted")
                self.expect_failure("already in progress", "migrate", "run-interrupted", revision=RELEASE_C, format=2)
            finally:
                if process.poll() is None:
                    process.kill()
                stdout, stderr = process.communicate(timeout=5)
        self.assertEqual((stdout, stderr), ("", ""))
        self.assertEqual(self.format.read_bytes(), b"1\n")
        self.assertEqual(self.records.read_bytes(), SEED)
        self.assertEqual(self.attempts.read_text().splitlines(), [
            '{"operation": "run-interrupted", "revision": "' + RELEASE_C + '", "from_format": 1, "to_format": 2}'
        ])
        self.assertEqual(json.loads(self.cli("inspect").stdout)["fence"], "run-interrupted")
        delay.unlink()
        self.cli("migrate", "run-interrupted", revision=RELEASE_C, format=2)
        self.assertEqual(self.format.read_bytes(), b"2\n")
        self.assertEqual(self.records.read_bytes(), SEED)
        self.assertFalse((self.state / ".format.stage").exists())

    def test_migration_refuses_to_commit_when_fence_changes_after_staging(self):
        self.cli("seed")
        self.cli("fence", "run-original")
        (self.controls / "migration-mode").write_text("delay\n")
        main = runpy.run_path(str(FIXTURE))["main"]
        stdout, stderr = io.StringIO(), io.StringIO()

        def replace_fence(seconds):
            self.assertEqual(seconds, 30)
            (self.root / "state-fixture.fence").write_text("run-replaced\n")

        with patch.dict(main.__globals__, ROOT=self.root, CONTROLS=self.controls, OWNER_UID=os.geteuid()), \
                patch.object(time, "sleep", side_effect=replace_fence), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = main(RELEASE_C, 2, ["migrate", "run-original"])

        self.assertEqual(result, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("writer fence changed while migration was staged", stderr.getvalue())
        self.assertEqual(self.format.read_bytes(), b"1\n")
        self.assertEqual(self.records.read_bytes(), SEED)


if __name__ == "__main__":
    unittest.main()
