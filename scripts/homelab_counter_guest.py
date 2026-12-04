"""Activate and verify the counter workload through the owned guest's pinned SSH."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import uuid

from homelab_counter_probe import database_state
from homelab_disk_state import require, sync_directory


PROBE = Path(__file__).with_name("homelab_counter_probe.py")


def _label(action):
    # A retry appends observations without overwriting an earlier command's output.
    return f"counter-{action}-{uuid.uuid4().hex[:12]}"


def activate(guest, outputs):
    system = outputs["system"]
    label = _label("activate")
    _, before = guest.remote(label + "-before", ["bash", "-euc", '''
      cat /proc/sys/kernel/random/boot_id
      readlink -f /run/current-system /run/booted-system /nix/var/nix/profiles/system
    '''])
    boot, current, booted, profile = before.read_text().splitlines()
    if not current == booted == profile == system:
        guest.select_boot_entry(label, system)
        guest.remote(label + "-reboot", ["systemctl", "reboot"], allowed=(0, 255))
        boot = guest.wait_boot(label, boot)
    guest.remote(label + "-ready", ["bash", "-euc", '''
      for attempt in $(seq 1 30); do
        if systemctl is-active --quiet counter-worker && "$1/bin/counter" smoke http://127.0.0.1:8080 "$1"; then
          exit 0
        fi
        sleep 1
      done
      exit 1
    ''', "--", outputs["fixture"]], max_seconds=45)
    return boot


def observe(guest, outputs, schema, expected_jobs=None):
    """Check both running services, twice-read HTTP counts and independently read SQLite rows."""
    _, proof = guest.remote(_label("observe"), [
        "python3", "-", "observe", outputs["system"], outputs["fixture"],
    ], input_path=PROBE)
    observation = json.loads(proof.read_text())
    database = observation["database"]
    require(database["schema"] == schema, f"Expected live database schema {schema}")
    jobs = database["jobs"]
    counts = [len(jobs), sum(completed for _, completed in jobs)]
    require(database["counts"] == counts, "Database counts disagree with durable job rows")
    require(all([sample["accepted"], sample["completed"]] == counts for sample in observation["smoke"]),
            "Repeated read-only smoke differs from database counts")
    if expected_jobs is not None:
        require(jobs == expected_jobs, "Observed jobs differ from the recorded counter baseline")
    return observation


def seed(guest, outputs):
    """Seed through the HTTP action once, also tolerating a previous interrupted seed."""
    before = observe(guest, outputs, 1)
    jobs = before["database"]["jobs"]
    require(len(jobs) <= 1, "Expected an empty or once-seeded v1 database")
    if not jobs:
        _, reply = guest.remote(_label("increment"), [
            "curl", "--noproxy", "*", "--silent", "--show-error", "--fail", "--max-time", "10",
            "--request", "POST", "--write-out", "\n%{http_code}", "http://127.0.0.1:8080/api/increment",
        ])
        payload, status = reply.read_text().rsplit("\n", 1)
        require(status == "202" and json.loads(payload) == {
            "accepted": 1, "completed": 0, "revision": outputs["fixture"],
        }, "The v1 increment did not acknowledge a single durable job")
    # Poll the read-only app endpoint. Once complete there is no race between HTTP and SQL reads.
    guest.remote(_label("await-job"), [
        "bash", "-euc", '''
          for attempt in $(seq 1 30); do
            if "$1/bin/counter" smoke http://127.0.0.1:8080 "$1" | jq -e '.accepted == 1 and .completed == 1'; then
              exit 0
            fi
            sleep 1
          done
          exit 1
        ''', "--", outputs["fixture"],
    ], max_seconds=45)
    result = observe(guest, outputs, 1)
    require(result["database"]["counts"] == [1, 1], "Expected exactly one completed job after seeding")
    return result


def require_boot_idle(guest):
    guest.remote(_label("boot-idle"), ["python3", "-", "boot-idle"], input_path=PROBE)


def snapshot(guest, outputs, expected_jobs, destination, *, staged_system=None):
    """Fence v1 durably and independently verify the backup outside the guest before cutover."""
    destination = Path(destination)
    require(len(expected_jobs) == 1 and expected_jobs[0][1] == 1, "Expected one completed seed job")
    command = ["python3", "-", "snapshot", outputs["system"], outputs["fixture"]]
    if staged_system is not None:
        command.extend(["--staged-system", staged_system])
    _, exported = guest.remote(_label("fenced-backup"), command, input_path=PROBE)
    expected = {"schema": 1, "counts": [1, 1], "jobs": expected_jobs}
    require(database_state(exported) == expected, "Pre-migration SQLite backup lost the baseline job")
    with exported.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if not destination.exists():
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as copy:
            temporary = Path(copy.name)
            try:
                with exported.open("rb") as stream:
                    shutil.copyfileobj(stream, copy)
                copy.flush()
                os.fsync(copy.fileno())
                os.link(temporary, destination)
                sync_directory(destination.parent)
            finally:
                temporary.unlink(missing_ok=True)
    require(database_state(destination) == expected, "Recorded snapshot differs from the v1 baseline")
    with destination.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == digest,
                "Pre-existing snapshot differs from the newly verified export")
    return {"path": str(destination.resolve()), "sha256": digest, "database": expected,
            "writers_fenced": True}
