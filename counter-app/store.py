"""SQLite transactions for the two counters and their durable jobs."""

import sqlite3
from contextlib import contextmanager


class CounterStore:
    def __init__(self, path, schema):
        self.path = path
        self.job_flag = {1: "done", 2: "completed"}[schema]
        with self.connection() as db:
            # Either process can start first. Serialize migration with all writers.
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > schema:
                raise ValueError(f"database schema {version} is newer than release schema {schema}")
            if version == 0:
                db.execute("""
                    CREATE TABLE counters (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        accepted INTEGER NOT NULL CHECK (accepted >= 0),
                        completed INTEGER NOT NULL CHECK (completed BETWEEN 0 AND accepted)
                    )
                """)
                db.execute("INSERT INTO counters VALUES (1, 0, 0)")
                db.execute("""
                    CREATE TABLE jobs (
                        id INTEGER PRIMARY KEY,
                        done INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1))
                    )
                """)
                db.execute("PRAGMA user_version = 1")
            if version < 2 and schema == 2:
                db.execute("ALTER TABLE jobs RENAME COLUMN done TO completed")
                db.execute("PRAGMA user_version = 2")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _counts(db):
        accepted, completed = db.execute(
            "SELECT accepted, completed FROM counters WHERE id = 1"
        ).fetchone()
        return {"accepted": accepted, "completed": completed}

    def read(self):
        with self.connection() as db:
            return self._counts(db)

    def accept(self):
        with self.connection() as db:
            db.execute("UPDATE counters SET accepted = accepted + 1 WHERE id = 1")
            db.execute("INSERT INTO jobs DEFAULT VALUES")
            return self._counts(db)

    def next_job(self):
        with self.connection() as db:
            row = db.execute(
                f"SELECT id FROM jobs WHERE {self.job_flag} = 0 ORDER BY id LIMIT 1"
            ).fetchone()
            return row[0] if row else None

    def complete(self, job_id):
        with self.connection() as db:
            # A retried completion can increment only while this job is pending.
            changed = db.execute(
                f"UPDATE jobs SET {self.job_flag} = 1 WHERE id = ? AND {self.job_flag} = 0",
                (job_id,),
            ).rowcount
            if changed:
                db.execute("UPDATE counters SET completed = completed + 1 WHERE id = 1")
