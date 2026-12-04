"""Read the counter's SQLite and systemd state, and create its fenced v1 backup."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time


DATABASE = Path("/var/lib/homelab-counter/counter.sqlite3")
FENCE = Path("/var/lib/homelab/counter-cutover/v1-fenced")
WORKER_HOLD = FENCE.with_name("worker-held")
SERVICES = {"web": "serve", "worker": "worker"}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def read_database(path):
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("BEGIN")
        require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "SQLite integrity check failed")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        require(version in (1, 2), f"Unknown counter schema {version}")
        flag = {1: "done", 2: "completed"}[version]
        columns = [row[1] for row in db.execute("PRAGMA table_info(jobs)")]
        require(columns == ["id", flag], "Job columns disagree with schema version")
        counts = db.execute("SELECT id, accepted, completed FROM counters ORDER BY id").fetchall()
        require(len(counts) == 1 and counts[0][0] == 1, "Invalid counter row")
        jobs = [list(row) for row in db.execute(f"SELECT id, {flag} FROM jobs ORDER BY id")]
        cookie = db.execute("PRAGMA schema_version").fetchone()[0]
        return {"schema": version, "counts": list(counts[0][1:]), "jobs": jobs}, cookie


def database_state(path):
    return read_database(path)[0]


def system_identity(expected, staged_system=None):
    links = ["/run/current-system", "/run/booted-system"]
    for link in links:
        require(str(Path(link).resolve(strict=True)) == expected, f"{link} differs from qualified system")
    profile = Path("/nix/var/nix/profiles/system").resolve(strict=True)
    require(str(profile) in (expected, staged_system), "Unexpected system profile")
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def require_boot_idle():
    state = subprocess.check_output(["systemctl", "show", "-P", "SystemState"], text=True).strip()
    require(state in ("running", "degraded"), f"System manager is {state}")
    jobs = subprocess.check_output(["systemctl", "list-jobs", "--no-legend", "--no-pager"], text=True)
    shutdown_units = {"reboot.target", "shutdown.target", "poweroff.target", "kexec.target",
                      "soft-reboot.target", "halt.target", "systemd-reboot.service"}
    require(not shutdown_units.intersection(jobs.split()), "The guest has a pending shutdown transaction")
    require(not Path("/run/systemd/shutdown/scheduled").exists(), "The guest has a scheduled shutdown")
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            argv = os.fsdecode(path.read_bytes()).split("\0")
        except (FileNotFoundError, ProcessLookupError):
            continue
        names = {Path(arg).name for arg in argv}
        changing_boot = {"switch-to-configuration", "install-bootloader", "grub-install",
                         "systemd-boot-builder.py", "install-grub.pl"}.intersection(names)
        require(not changing_boot and not ("nix-env" in names and "--set" in argv),
                f"Boot selection is still running in PID {path.parent.name}")


def process_identity(role, package):
    unit = f"counter-{role}.service"
    subprocess.run(["systemctl", "is-active", "--quiet", unit], check=True)
    pid = int(subprocess.check_output(["systemctl", "show", "-p", "MainPID", "--value", unit]))
    require(pid > 0, f"{unit} has no running main process")
    process = Path("/proc") / str(pid)
    command = (process / "cmdline").read_bytes().decode().rstrip("\0").split("\0")
    require(command[-2:] == [package + "/lib/counter/counter.py", SERVICES[role]],
            f"{unit} process {pid} is running a different counter")
    environment = (process / "environ").read_bytes().split(b"\0")
    for key, value in (("COUNTER_REVISION", package), ("COUNTER_DATABASE", str(DATABASE))):
        require(f"{key}={value}".encode() in environment, f"Unexpected {key} for {unit}")
    return {"package": package, "unit": unit, "pid": pid}


def held_worker():
    require(WORKER_HOLD.is_file(), "The worker hold is missing")
    unit = "counter-worker.service"
    state = subprocess.check_output(["systemctl", "show", unit, "-P", "ActiveState"], text=True).strip()
    pid = int(subprocess.check_output(["systemctl", "show", unit, "-P", "MainPID"]))
    require(state == "inactive" and pid == 0, "Held counter worker is still running")
    return {"unit": unit, "state": state, "pid": pid, "hold": str(WORKER_HOLD)}


def observe(system, package, worker_held=False):
    boot_id = system_identity(system)
    web = process_identity("web", package)
    worker = held_worker() if worker_held else process_identity("worker", package)
    smoke = []
    for _ in range(2):
        response = subprocess.check_output(
            [package + "/bin/counter", "smoke", "http://127.0.0.1:8080", package], timeout=10)
        smoke.append(json.loads(response))
    database, cookie = read_database(DATABASE)
    return {"system": system, "boot_id": boot_id, "web": web, "worker": worker,
            "smoke": smoke, "database": database, "schema_cookie": cookie}


def write_marker(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("ab") as marker:
        os.fsync(marker.fileno())
    subprocess.run(["sync", "-f", str(path)], check=True)


def hold_worker(system, package):
    system_identity(system)
    database = database_state(DATABASE)
    require(not FENCE.exists() and database["schema"] == 1,
            "Worker preparation requires the writable v1 database")
    unit = subprocess.check_output(["systemctl", "cat", "counter-worker"], text=True)
    require(f"ConditionPathExists=!{WORKER_HOLD}" in unit.splitlines(),
            "The enrolled worker unit cannot honor the persistent hold")
    if WORKER_HOLD.exists() and database["counts"] == [1, 1]:
        # A previous POST may have lost its reply. Drain the old web process
        # before re-reading the rows and deciding whether to submit it again.
        subprocess.run(["systemctl", "restart", "counter-web"], check=True)
        for _ in range(30):
            if subprocess.run([package + "/bin/counter", "smoke", "http://127.0.0.1:8080", package],
                              stdout=subprocess.DEVNULL, timeout=10).returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("The v1 web service did not return after retrying worker preparation")
    process_identity("web", package)
    write_marker(WORKER_HOLD)
    subprocess.run(["systemctl", "stop", "counter-worker"], check=True)
    held_worker()


def resume_worker(system, package, pending_jobs, expected_boot, expected_schema_cookie):
    require(system_identity(system) == expected_boot, "The partial-activation boot changed before worker recovery")
    process_identity("web", package)
    require(FENCE.is_file(), "Cannot resume without the original v1 writer fence")
    database, cookie = read_database(DATABASE)
    require(cookie == expected_schema_cookie, "The partial-activation database schema changed before worker recovery")
    final_jobs = [[job_id, 1] for job_id, _ in pending_jobs]
    require(database["schema"] == 2 and database["jobs"] in (pending_jobs, final_jobs)
            and database["counts"] == [2, sum(done for _, done in database["jobs"])],
            "Cannot resume a worker on a different schema or job set")
    if WORKER_HOLD.exists():
        held_worker()
        require(database["jobs"] == pending_jobs, "Held worker's pending job has changed")
        WORKER_HOLD.unlink()
        subprocess.run(["sync", "-f", str(WORKER_HOLD.parent)], check=True)
    # Repeating this start also recovers a disconnect between unlink and start.
    subprocess.run(["systemctl", "start", "counter-worker"], check=True)


def fenced_backup(system, staged_system=None):
    system_identity(system, staged_system)
    require(database_state(DATABASE)["schema"] == 1, "Pre-migration backup requires schema 1")
    write_marker(FENCE)
    units = [f"counter-{role}.service" for role in SERVICES]
    subprocess.run(["systemctl", "stop", *units], check=True)
    for unit in units:
        output = subprocess.check_output(["systemctl", "show", unit, "-P", "ActiveState"], text=True).strip()
        require(output == "inactive", f"Cannot take a snapshot with {unit} in state {output}")
    with tempfile.TemporaryDirectory() as temporary:
        backup = Path(temporary) / "snapshot.sqlite3"
        uri = DATABASE.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(backup)) as target:
            source.backup(target)
        require(database_state(backup) == database_state(DATABASE), "Fenced snapshot differs from source")
        with backup.open("rb") as stream:
            shutil.copyfileobj(stream, sys.stdout.buffer)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("boot-idle")
    for command in ("snapshot", "observe", "hold-worker", "resume-worker"):
        p = commands.add_parser(command)
        p.add_argument("system")
        p.add_argument("package")
        if command == "snapshot":
            p.add_argument("--staged-system")
        elif command == "observe":
            p.add_argument("--worker-held", action="store_true")
        elif command == "resume-worker":
            p.add_argument("pending_jobs", type=json.loads)
            p.add_argument("expected_boot")
            p.add_argument("expected_schema_cookie", type=int)
    args = parser.parse_args()
    if args.command == "boot-idle":
        require_boot_idle()
    elif args.command == "snapshot":
        fenced_backup(args.system, args.staged_system)
    elif args.command == "hold-worker":
        hold_worker(args.system, args.package)
    elif args.command == "resume-worker":
        resume_worker(args.system, args.package, args.pending_jobs, args.expected_boot, args.expected_schema_cookie)
    else:
        print(json.dumps(observe(args.system, args.package, args.worker_held)))
