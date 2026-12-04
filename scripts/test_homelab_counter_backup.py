"""Verify timer provenance and offline recovery of a WAL-backed counter snapshot."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from homelab_counter_backup import (
    ONLINE_BACKUP, TARGET, TIMER, UNIT, checked_database, configure_timer, list_snapshots, load_snapshot,
    publish, sha256_file, timer_trigger,
)


class ScheduledBackupTests(unittest.TestCase):
    def test_calendar_backup_recovers_committed_wal_jobs_after_the_source_disappears(self):
        with tempfile.TemporaryDirectory() as temporary:
            lab = Path(temporary)
            original = lab / "live.sqlite3"
            exported = lab / "export.sqlite3"
            with closing(sqlite3.connect(original)) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript("""
                    PRAGMA user_version=1;
                    CREATE TABLE counters(id, accepted, completed);
                    INSERT INTO counters VALUES (1, 2, 1);
                    CREATE TABLE jobs(id, done);
                    INSERT INTO jobs VALUES (14, 1), (18, 0);
                """)
                self.assertGreater(Path(str(original) + "-wal").stat().st_size, 0)
                with exported.open("wb") as stream:
                    subprocess.run([sys.executable, "-c", ONLINE_BACKUP, str(original)], stdout=stream, check=True)
            original.unlink()
            expected = {"schema": 1, "counts": [2, 1], "jobs": [[14, 1], [18, 0]]}
            fields = {"target": TARGET, "timer": TIMER, "revision": "a" * 40,
                      "captured_at": "2026-12-04T11:00:00+00:00", "database": expected, "sha256": sha256_file(exported)}
            manifest = publish(lab, exported, fields)
            exported.unlink()
            restored, payload = load_snapshot(lab, manifest["snapshot_id"])
            self.assertEqual(restored["database"], expected)
            self.assertEqual(checked_database(payload), expected)
            self.assertEqual(list_snapshots(lab), [{"snapshot_id": manifest["snapshot_id"],
                             "captured_at": fields["captured_at"], "revision": "a" * 40, "database": expected}])
            self.assertEqual(sorted(path.name for path in payload.parent.iterdir()), ["counter.sqlite3", "manifest.json"])

            sidecar = payload.with_name("counter.sqlite3-wal")
            sidecar.write_bytes(b"stale WAL")
            with self.assertRaisesRegex(RuntimeError, "Unexpected sidecar"):
                list_snapshots(lab)
            sidecar.unlink()

            payload.write_bytes(b"partial recovery payload")
            with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
                load_snapshot(lab, manifest["snapshot_id"])

            metadata = payload.with_name("manifest.json")
            metadata.write_text(json.dumps({**restored, "revision": "b" * 40}))
            with self.assertRaisesRegex(RuntimeError, "manifest differs"):
                load_snapshot(lab, manifest["snapshot_id"])

    def test_manual_service_start_cannot_claim_a_scheduled_snapshot(self):
        with patch.dict("os.environ", {"INVOCATION_ID": "a" * 32}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "timer must trigger"):
                timer_trigger()

    def disable_schedule(self, *, timer_loaded, timer_state):
        service = UNIT + ".service"
        active = {TIMER: timer_state, service: "inactive"}
        changes = []
        with tempfile.TemporaryDirectory() as temporary:
            lab = Path(temporary)
            schedule = lab / "recovery" / TARGET / "schedule"

            def systemctl(*args, **kwargs):
                command, unit = args[0], args[-1]
                if command == "show":
                    loaded = unit == service or timer_loaded
                    fields = {"FragmentPath": str(schedule / unit) if loaded else "",
                              "LoadState": "loaded" if loaded else "not-found", "ActiveState": active[unit]}
                    return subprocess.CompletedProcess(args, 0, stdout=fields[args[2]])
                changes.append(args)
                if command in ("stop", "reset-failed"):
                    active[unit] = "inactive"

            with patch("homelab_counter_backup.systemctl", side_effect=systemctl), \
                    patch("homelab_counter_backup.shutil.which", return_value="/usr/bin/nix"):
                result = configure_timer(lab, enable=False)
        self.assertFalse(result["enabled"])
        return [args for args in changes if args[-1] == TIMER]

    def test_running_timer_stops_before_disable_unlinks_its_unit(self):
        changes = self.disable_schedule(timer_loaded=True, timer_state="active")
        self.assertEqual(changes, [("stop", TIMER), ("disable", TIMER)])

    def test_disable_retry_clears_failed_timer_after_its_unit_was_unlinked(self):
        changes = self.disable_schedule(timer_loaded=False, timer_state="failed")
        self.assertEqual(changes, [("reset-failed", TIMER)])


if __name__ == "__main__":
    unittest.main()
