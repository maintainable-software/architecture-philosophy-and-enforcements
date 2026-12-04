"""Recover a schema-2 counter export into a separate schema-1 SQLite file."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile

from homelab_counter_backup import checked_database
from homelab_disk_state import require, sync_directory


def schema_definition(db):
    return db.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name"
    ).fetchall()


def reverse_database(source, destination, v1_reference):
    """Use the retained v1 snapshot for its schema and the v2 export for all rows."""
    before = checked_database(source)
    require(before["schema"] == 2, "Reverse migration requires a schema-2 export")
    require(checked_database(v1_reference)["schema"] == 1, "Expected a retained schema-1 reference")
    with closing(sqlite3.connect(v1_reference.resolve().as_uri() + "?mode=ro", uri=True)) as reference:
        expected_schema = schema_definition(reference)

    with tempfile.TemporaryDirectory(dir=destination.parent) as stage:
        payload = Path(stage) / "counter.sqlite3"
        payload.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original, \
                closing(sqlite3.connect(payload)) as recovery:
            original.backup(recovery)
            with recovery:
                recovery.execute("BEGIN IMMEDIATE")
                recovery.execute("ALTER TABLE jobs RENAME COLUMN completed TO done")
                recovery.execute("PRAGMA user_version=1")
                require(schema_definition(recovery) == expected_schema,
                        "Recovered schema differs from the retained v1 schema")

        after = checked_database(payload)
        require(after == {**before, "schema": 1}, "Reverse migration changed counter rows or counts")
        # Publish only a fully verified database, without replacing an earlier result.
        for suffix in ("-journal", "-wal", "-shm"):
            require(not os.path.lexists(str(destination) + suffix), "Unexpected destination SQLite sidecar")
        os.link(payload, destination)
    sync_directory(destination.parent)
    return after
