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


def activate(guest, outputs, *, worker_held=False):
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
        if { [[ $2 == held ]] || systemctl is-active --quiet counter-worker; } &&
            "$1/bin/counter" smoke http://127.0.0.1:8080 "$1"; then
          exit 0
        fi
        sleep 1
      done
      exit 1
    ''', "--", outputs["fixture"], "held" if worker_held else "running"], max_seconds=45)
    return boot


def observe(guest, outputs, schema, expected_jobs=None, *, worker_held=False):
    """Verify live services (or the explicit hold), HTTP counts, and independent SQLite rows."""
    command = ["python3", "-", "observe", outputs["system"], outputs["fixture"]]
    if worker_held:
        command.append("--worker-held")
    _, proof = guest.remote(_label("observe"), command, input_path=PROBE)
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


def increment(guest, outputs, accepted, completed):
    _, reply = guest.remote(_label("increment"), [
        "curl", "--noproxy", "*", "--silent", "--show-error", "--fail", "--max-time", "10",
        "--request", "POST", "--write-out", "\n%{http_code}", "http://127.0.0.1:8080/api/increment",
    ])
    payload, status = reply.read_text().rsplit("\n", 1)
    require(status == "202" and json.loads(payload) == {
        "accepted": accepted, "completed": completed, "revision": outputs["fixture"],
    }, "The v1 increment did not acknowledge the expected durable job")


def await_completed(guest, outputs, total):
    guest.remote(_label("await-job"), [
        "bash", "-euc", '''
          for attempt in $(seq 1 30); do
            if "$1/bin/counter" smoke http://127.0.0.1:8080 "$1" |
                jq -e --argjson n "$2" '.accepted == $n and .completed == $n'; then
              exit 0
            fi
            sleep 1
          done
          exit 1
        ''', "--", outputs["fixture"], str(total),
    ], max_seconds=45)


def seed(guest, outputs):
    """Seed through the HTTP action once, also tolerating a previous interrupted seed."""
    before = observe(guest, outputs, 1)
    jobs = before["database"]["jobs"]
    require(len(jobs) <= 1, "Expected an empty or once-seeded v1 database")
    if not jobs:
        increment(guest, outputs, 1, 0)
    await_completed(guest, outputs, 1)
    result = observe(guest, outputs, 1)
    require(result["database"]["counts"] == [1, 1], "Expected exactly one completed job after seeding")
    return result


def seed_pending(guest, outputs, completed_jobs):
    """Hold the v1 worker and identify exactly one new durable job, including after a retry."""
    require(len(completed_jobs) == 1 and completed_jobs[0][1] == 1, "Expected one completed v1 baseline job")
    guest.remote(_label("hold-worker"), ["python3", "-", "hold-worker", outputs["system"], outputs["fixture"]],
                 input_path=PROBE)
    before = observe(guest, outputs, 1, worker_held=True)
    if before["database"]["jobs"] == completed_jobs:
        increment(guest, outputs, 2, 1)
        before = observe(guest, outputs, 1, worker_held=True)
    jobs = before["database"]["jobs"]
    require(len(jobs) == 2 and jobs[:1] == completed_jobs and jobs[1][1] == 0
            and jobs[1][0] > jobs[0][0], "Expected the original completed ID and one new pending ID")
    return before


def resume_worker(guest, outputs, pending_jobs, *, expected_boot, expected_schema_cookie):
    require(len(pending_jobs) == 2 and [done for _, done in pending_jobs] == [1, 0],
            "Expected one completed and one pending job for worker recovery")
    guest.remote(_label("resume-worker"), [
        "python3", "-", "resume-worker", outputs["system"], outputs["fixture"],
        json.dumps(pending_jobs), expected_boot, str(expected_schema_cookie),
    ], input_path=PROBE)
    await_completed(guest, outputs, 2)
    return observe(guest, outputs, 2, expected_jobs=[[job_id, 1] for job_id, _ in pending_jobs])


def require_boot_idle(guest):
    guest.remote(_label("boot-idle"), ["python3", "-", "boot-idle"], input_path=PROBE)


def snapshot(guest, outputs, expected_jobs, destination, *, staged_system=None):
    """Fence v1 durably and independently verify the backup outside the guest before cutover."""
    destination = Path(destination)
    flags = [completed for _, completed in expected_jobs]
    require(flags in ([1], [1, 0]), "Expected a completed seed job, optionally followed by a pending job")
    command = ["python3", "-", "snapshot", outputs["system"], outputs["fixture"]]
    if staged_system is not None:
        command.extend(["--staged-system", staged_system])
    _, exported = guest.remote(_label("fenced-backup"), command, input_path=PROBE)
    expected = {"schema": 1, "counts": [len(flags), sum(flags)], "jobs": expected_jobs}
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
