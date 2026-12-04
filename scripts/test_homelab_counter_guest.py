"""Regression checks for the persistent counter's pre-migration and live evidence."""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from homelab_counter_guest import snapshot
from homelab_counter_probe import database_state, process_identity, require_boot_idle, system_identity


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

    def test_active_worker_must_execute_the_qualified_package(self):
        with patch("subprocess.run"), patch("subprocess.check_output", return_value=b"123"), \
                patch.object(Path, "read_bytes", return_value=b"python\0/v1/lib/counter/counter.py\0worker\0"):
            with self.assertRaisesRegex(RuntimeError, "running a different counter"):
                process_identity("worker", "/v2")


if __name__ == "__main__":
    unittest.main()
