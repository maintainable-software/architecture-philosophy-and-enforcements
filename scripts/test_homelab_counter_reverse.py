"""Verify lossless return to the counter's retained SQLite schema."""

from contextlib import closing
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest

from homelab_counter_reverse import reverse_database


store_path = Path(__file__).resolve().parents[1] / "counter-app" / "store.py"
store_spec = importlib.util.spec_from_file_location("counter_store", store_path)
store_module = importlib.util.module_from_spec(store_spec)
store_spec.loader.exec_module(store_module)
CounterStore = store_module.CounterStore


class ReverseDatabaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        self.source = directory / "v2.sqlite3"
        self.reference = directory / "retained-v1.sqlite3"
        self.destination = directory / "recovered-v1.sqlite3"
        CounterStore(self.reference, 1)

    def test_v1_opens_both_post_snapshot_jobs_with_their_original_ids_and_flags(self):
        source = CounterStore(self.source, 2)
        source.accept()
        source.complete(1)
        source.accept()
        original_bytes = self.source.read_bytes()
        reference_bytes = self.reference.read_bytes()

        result = reverse_database(self.source, self.destination, self.reference)

        self.assertEqual(result, {"schema": 1, "counts": [2, 1], "jobs": [[1, 1], [2, 0]]})
        recovered = CounterStore(self.destination, 1)
        self.assertEqual(recovered.read(), {"accepted": 2, "completed": 1})
        self.assertEqual(recovered.next_job(), 2)
        recovered.complete(2)
        self.assertEqual(recovered.read(), {"accepted": 2, "completed": 2})
        self.assertEqual(self.source.read_bytes(), original_bytes)
        self.assertEqual(self.reference.read_bytes(), reference_bytes)

    def test_rejects_an_export_whose_count_exceeds_its_acknowledged_jobs(self):
        CounterStore(self.source, 2).accept()
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("UPDATE counters SET accepted=2")

        with self.assertRaisesRegex(RuntimeError, "counts disagree"):
            reverse_database(self.source, self.destination, self.reference)
        self.assertFalse(self.destination.exists())

    def test_refuses_to_publish_an_unrecognized_schema_even_when_the_job_rows_match(self):
        CounterStore(self.source, 2)
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("CREATE TRIGGER unexpected AFTER INSERT ON jobs BEGIN DELETE FROM jobs; END")

        with self.assertRaisesRegex(RuntimeError, "differs from the retained v1 schema"):
            reverse_database(self.source, self.destination, self.reference)
        self.assertFalse(self.destination.exists())

    def test_existing_destination_including_the_source_cannot_be_overwritten(self):
        CounterStore(self.source, 2).accept()
        original_bytes = self.source.read_bytes()
        with self.assertRaises(FileExistsError):
            reverse_database(self.source, self.source, self.reference)
        self.assertEqual(self.source.read_bytes(), original_bytes)
