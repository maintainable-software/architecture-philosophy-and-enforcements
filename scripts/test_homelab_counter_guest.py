"""Regression checks for the persistent counter's pre-migration and live evidence."""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from homelab_counter_guest import seed_pending, snapshot
from homelab_counter_probe import (
    database_state, process_identity, read_database, require_boot_idle, resume_worker, system_identity,
)


class CounterGuestTests(unittest.TestCase):
    def test_staged_candidate_can_change_the_profile_only(self):
        with patch.object(Path, "resolve", side_effect=[Path("/v1"), Path("/v1"), Path("/v2")]), \
                patch.object(Path, "read_text", return_value="boot"):
            self.assertEqual(system_identity("/v1", staged_system="/v2"), "boot")
        with patch.object(Path, "resolve", side_effect=[Path("/v2")]):
            with self.assertRaisesRegex(RuntimeError, "current-system"):
                system_identity("/v1", staged_system="/v2")

    def test_queued_reboot_prevents_retrying_the_boot_selection(self):
        with patch("subprocess.check_output", side_effect=["running", "79 reboot.target start waiting"]):
            with self.assertRaisesRegex(RuntimeError, "pending shutdown"):
                require_boot_idle()

    def test_backup_cannot_replace_the_previously_verified_job(self):
        with tempfile.TemporaryDirectory() as working:
            directory = Path(working)
            source, saved = directory / "guest.sqlite3", directory / "saved.sqlite3"
            with closing(sqlite3.connect(source)) as db, db:
                db.executescript("""
                    PRAGMA user_version=1;
                    CREATE TABLE counters (id, accepted, completed);
                    INSERT INTO counters VALUES (1, 1, 1);
                    CREATE TABLE jobs (id, done);
                    INSERT INTO jobs VALUES (17, 1);
                """)
            guest = Mock()
            guest.remote.return_value = (0, source)
            release = {"system": "/qualified-system", "fixture": "/qualified-counter"}
            report = snapshot(guest, release, [[17, 1]], saved)
            self.assertEqual(report["database"], {"schema": 1, "counts": [1, 1], "jobs": [[17, 1]]})
            self.assertEqual(snapshot(guest, release, [[17, 1]], saved), report)
            with closing(sqlite3.connect(source)) as db, db:
                db.execute("UPDATE jobs SET id=23")
            with self.assertRaisesRegex(RuntimeError, "lost the baseline job"):
                snapshot(guest, release, [[17, 1]], saved)
            self.assertEqual(database_state(saved)["jobs"], [[17, 1]])

    def test_migrated_version_number_requires_the_new_job_column(self):
        with tempfile.TemporaryDirectory() as working:
            path = Path(working) / "database"
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript("PRAGMA user_version=2; CREATE TABLE jobs (id, done);")
            with self.assertRaisesRegex(RuntimeError, "columns disagree"):
                database_state(path)

    def test_snapshot_retains_the_exact_completed_and_pending_ids(self):
        with tempfile.TemporaryDirectory() as working:
            directory = Path(working)
            source = directory / "guest.sqlite3"
            with closing(sqlite3.connect(source)) as db, db:
                db.executescript("""
                    PRAGMA user_version=1;
                    CREATE TABLE counters (id, accepted, completed);
                    INSERT INTO counters VALUES (1, 2, 1);
                    CREATE TABLE jobs (id, done);
                    INSERT INTO jobs VALUES (17, 1), (23, 0);
                """)
            guest = Mock()
            guest.remote.return_value = (0, source)
            outputs = {"system": "/qualified-system", "fixture": "/qualified-counter"}
            snapshot(guest, outputs, [[17, 1], [23, 0]], directory / "snapshot.sqlite3")
            self.assertEqual(database_state(directory / "snapshot.sqlite3"),
                             {"schema": 1, "counts": [2, 1], "jobs": [[17, 1], [23, 0]]})

    def test_schema_cookie_records_one_rename_and_survives_worker_completion(self):
        with tempfile.TemporaryDirectory() as working:
            path = Path(working) / "database"
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript("""
                    PRAGMA user_version=1;
                    CREATE TABLE counters (id, accepted, completed);
                    INSERT INTO counters VALUES (1, 2, 1);
                    CREATE TABLE jobs (id, done);
                    INSERT INTO jobs VALUES (17, 1), (23, 0);
                """)
            _, before = read_database(path)
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript("ALTER TABLE jobs RENAME COLUMN done TO completed; PRAGMA user_version=2;")
            _, migrated = read_database(path)
            self.assertEqual(migrated, before + 1)
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript("UPDATE jobs SET completed=1; UPDATE counters SET completed=2;")
            self.assertEqual(read_database(path)[1], migrated)

    def test_retried_pending_seed_uses_the_durable_job_without_posting_again(self):
        observed = {"database": {"jobs": [[17, 1], [23, 0]]}}
        outputs = {"system": "/v1", "fixture": "/package"}
        with patch("homelab_counter_guest.observe", return_value=observed), \
                patch("homelab_counter_guest.increment") as post:
            self.assertEqual(seed_pending(Mock(), outputs, [[17, 1]]), observed)
            post.assert_not_called()

    def test_rebooted_candidate_cannot_release_another_boots_worker_hold(self):
        with patch("homelab_counter_probe.system_identity", return_value="different-boot"), \
                patch("subprocess.run") as command:
            with self.assertRaisesRegex(RuntimeError, "boot changed"):
                resume_worker("/v2", "/package", [[17, 1], [23, 0]], "partial-boot", 3)
            command.assert_not_called()

    def test_worker_recovery_rejects_replaced_pending_id_before_removing_hold(self):
        with tempfile.TemporaryDirectory() as working:
            fence = Path(working) / "v1-fenced"
            hold = Path(working) / "worker-held"
            fence.touch()
            hold.touch()
            database = {"schema": 2, "counts": [2, 1], "jobs": [[17, 1], [24, 0]]}
            with patch("homelab_counter_probe.FENCE", fence), patch("homelab_counter_probe.WORKER_HOLD", hold), \
                    patch("homelab_counter_probe.system_identity", return_value="partial-boot"), \
                    patch("homelab_counter_probe.process_identity"), patch("subprocess.run") as command, \
                    patch("homelab_counter_probe.read_database", return_value=(database, 3)):
                with self.assertRaisesRegex(RuntimeError, "different schema or job set"):
                    resume_worker("/v2", "/package", [[17, 1], [23, 0]], "partial-boot", 3)
            self.assertTrue(hold.is_file())
            command.assert_not_called()

    def test_schema_changed_on_the_same_boot_prevents_replaying_worker_start(self):
        with patch("homelab_counter_probe.system_identity", return_value="partial-boot"), \
                patch("homelab_counter_probe.process_identity"), patch("homelab_counter_probe.FENCE") as fence, \
                patch("homelab_counter_probe.read_database", return_value=({}, 4)), \
                patch("subprocess.run") as command:
            fence.is_file.return_value = True
            with self.assertRaisesRegex(RuntimeError, "schema changed"):
                resume_worker("/v2", "/package", [[17, 1], [23, 0]], "partial-boot", 3)
            command.assert_not_called()

    def test_active_worker_must_execute_the_qualified_package(self):
        with patch("subprocess.run"), patch("subprocess.check_output", return_value=b"123"), \
                patch.object(Path, "read_bytes", return_value=b"python\0/v1/lib/counter/counter.py\0worker\0"):
            with self.assertRaisesRegex(RuntimeError, "running a different counter"):
                process_identity("worker", "/v2")


if __name__ == "__main__":
    unittest.main()
