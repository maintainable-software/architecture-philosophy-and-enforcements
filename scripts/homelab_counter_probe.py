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


DATABASE = Path("/var/lib/homelab-counter/counter.sqlite3")
FENCE = Path("/var/lib/homelab/counter-cutover/v1-fenced")
SERVICES = {"web": "serve", "worker": "worker"}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def database_state(path):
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
        return {"schema": version, "counts": list(counts[0][1:]), "jobs": jobs}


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


def observe(system, package):
    boot_id = system_identity(system)
    processes = {role: process_identity(role, package) for role in SERVICES}
    smoke = []
    for _ in range(2):
        response = subprocess.check_output(
            [package + "/bin/counter", "smoke", "http://127.0.0.1:8080", package], timeout=10)
        smoke.append(json.loads(response))
    return {"system": system, "boot_id": boot_id, **processes,
            "smoke": smoke, "database": database_state(DATABASE)}


def fenced_backup(system, staged_system=None):
    system_identity(system, staged_system)
    require(database_state(DATABASE)["schema"] == 1, "Pre-migration backup requires schema 1")
    FENCE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with FENCE.open("ab") as fence:
        os.fsync(fence.fileno())
    # Flush the marker and its newly created directory before stopping either writer.
    subprocess.run(["sync", "-f", str(FENCE)], check=True)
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
    for command in ("snapshot", "observe"):
        p = commands.add_parser(command)
        p.add_argument("system")
        p.add_argument("package")
        if command == "snapshot":
            p.add_argument("--staged-system")
    args = parser.parse_args()
    if args.command == "boot-idle":
        require_boot_idle()
    elif args.command == "snapshot":
        fenced_backup(args.system, args.staged_system)
    else:
        print(json.dumps(observe(args.system, args.package)))
