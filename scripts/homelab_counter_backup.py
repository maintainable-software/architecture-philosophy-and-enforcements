"""Schedule and verify the workstation's SQLite backups of the recovery counter."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

import homelab_counter_artifact as artifacts
import homelab_counter_guest as workload
import homelab_counter_vm as machines
from homelab_counter_probe import DATABASE, database_state
from homelab_counter_release import CounterRelease, booted, directory, disk
from homelab_disk_state import operation_context, private, read_json, require, state_directory, sync_directory, write_json
from homelab_release import target_lock


TARGET = "counter-recovery"
UNIT = "homelab-counter-recovery-backup"
TIMER = UNIT + ".timer"
HERE = Path(__file__).resolve()
# SQLite's backup API includes committed WAL data while the application runs.
ONLINE_BACKUP = """
from contextlib import closing
from pathlib import Path
import shutil, sqlite3, sys, tempfile
with tempfile.TemporaryDirectory() as work:
    snapshot = Path(work) / 'counter.sqlite3'
    with closing(sqlite3.connect(Path(sys.argv[1]).as_uri() + '?mode=ro', uri=True)) as src:
        with closing(sqlite3.connect(snapshot)) as dst:
            src.backup(dst)
            dst.execute('PRAGMA journal_mode=DELETE').fetchone()
    with snapshot.open('rb') as stream:
        shutil.copyfileobj(stream, sys.stdout.buffer)
"""


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def manifest_id(fields):
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def checked_database(payload):
    with payload.open("rb") as stream:
        header = stream.read(20)
    require(header[:16] == b"SQLite format 3\0" and header[18:20] == b"\1\1",
            "Expected a self-contained SQLite rollback-journal database")
    for suffix in ("-journal", "-wal", "-shm"):
        require(not os.path.lexists(str(payload) + suffix), "Unexpected sidecar on a counter snapshot")
    data = database_state(payload)
    jobs = data["jobs"]
    flags = [completed for _, completed in jobs]
    require(all(flag in (0, 1) for flag in flags) and data["counts"] == [len(jobs), sum(flags)],
            "Counter snapshot counts disagree with its jobs")
    return data


def load_snapshot(lab, snapshot_id):
    """Reopen and verify a published snapshot with only the workstation recovery kit."""
    require(re.fullmatch(r"[a-f0-9]{64}", snapshot_id), "Expected a full counter snapshot ID")
    folder = lab / "recovery" / TARGET / "snapshots" / snapshot_id
    private(folder, directory=True)
    metadata = read_json(folder / "manifest.json")
    fields = dict(metadata)
    require(fields.pop("snapshot_id", None) == snapshot_id and manifest_id(fields) == snapshot_id,
            "Counter snapshot manifest differs from the requested ID")
    require(fields["target"] == TARGET and fields["timer"] == TIMER
            and re.fullmatch(r"[a-f0-9]{40}", fields["revision"]), "Unexpected counter snapshot provenance")
    payload = folder / "counter.sqlite3"
    private(payload)
    require(sha256_file(payload) == fields["sha256"], "Counter snapshot checksum mismatch")
    require(checked_database(payload) == fields["database"], "Counter snapshot rows differ from manifest")
    return metadata, payload


def list_snapshots(lab):
    snapshots = lab / "recovery" / TARGET / "snapshots"
    if not os.path.lexists(snapshots):
        return []
    private(snapshots, directory=True)
    records = []
    for entry in snapshots.iterdir():
        manifest, _ = load_snapshot(lab, entry.name)
        records.append({key: manifest[key] for key in ("snapshot_id", "captured_at", "revision", "database")})
    return sorted(records, key=lambda record: record["captured_at"])


def publish(lab, source, fields):
    kit = directory(directory(lab / "recovery") / TARGET)
    snapshots = directory(kit / "snapshots")
    # Keep incomplete copies outside snapshots/ so every visible snapshot ID can be read.
    with tempfile.TemporaryDirectory(prefix=".staging-", dir=kit) as stage:
        folder = Path(stage)
        payload = folder / "counter.sqlite3"
        descriptor = os.open(payload, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "wb") as target, source.open("rb") as exported:
            shutil.copyfileobj(exported, target)
            target.flush()
            os.fsync(target.fileno())
        require(sha256_file(payload) == fields["sha256"] and checked_database(payload) == fields["database"],
                "Staged counter snapshot failed independent verification")
        snapshot_id = manifest_id(fields)
        write_json(folder / "manifest.json", {**fields, "snapshot_id": snapshot_id})
        folder.rename(snapshots / snapshot_id)
        sync_directory(snapshots)
        sync_directory(kit)
    return load_snapshot(lab, snapshot_id)[0]


def timer_trigger():
    invocation = os.environ.get("INVOCATION_ID", "")
    triggered = os.environ.get("TRIGGER_TIMER_REALTIME_USEC", "")
    require(os.environ.get("TRIGGER_UNIT") == TIMER and re.fullmatch(r"[0-9a-f]{32}", invocation)
            and triggered.isdigit(), "The systemd user calendar timer must trigger this backup")
    return {"timer": TIMER, "invocation": invocation, "triggered_usec": int(triggered)}


def capture(lab, operation, trigger):
    root = lab / TARGET
    controller = CounterRelease(root, artifacts, machines, workload, TARGET)
    with target_lock(root, TARGET):
        state = controller.state()
        accepted = state["accepted"]
        require(accepted and not state["pending"] and not state["hold"], "Backup requires a settled counter release")
        release = accepted["artifact"]
        guest = machines.connect(controller.persistent, operation, target=TARGET)
        before = machines.identity(guest)
        require(disk(before) == disk(accepted["identity"]) and booted(before, release["system"])
                and before["revision"] == release["revision"], "Backup source differs from the accepted disk or release")
        captured_at = utc_now()
        _, output = guest.remote("online-sqlite-backup", ["python3", "-c", ONLINE_BACKUP, str(DATABASE)],
                                 max_seconds=120)
        data = checked_database(output)
        require(data["schema"] == release["schema"], "Backup schema differs from the accepted counter release")
        after = machines.identity(guest)
        require(disk(after) == disk(before) and after["boot_id"] == before["boot_id"]
                and booted(after, release["system"]) and after["revision"] == release["revision"],
                "Counter disk, revision or boot changed during backup")
        fields = {"target": TARGET, "revision": release["revision"], "system": release["system"],
                  "package": release["fixture"], "disk": disk(before), "boot_id": before["boot_id"],
                  "captured_at": captured_at, "verified_at": utc_now(), "operation": operation.name,
                  "database": data, "sha256": sha256_file(output), **trigger}
        return publish(lab, output, fields)


def systemctl(*arguments, **kwargs):
    return subprocess.run(["systemctl", "--user", *arguments], check=True, text=True, **kwargs)


def configure_timer(lab, enable):
    schedule = directory(directory(directory(lab / "recovery") / TARGET) / "schedule")
    service = UNIT + ".service"
    # Use the pinned shell each time the timer fires, including after workstation reboot.
    def quote(value):
        return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'

    repo = HERE.parent.parent
    nix = Path("/run/current-system/sw/bin/nix")
    if not nix.is_file():
        nix = Path(shutil.which("nix"))
    command = [nix, "develop", repo, "--command", "python3", HERE, "capture"]
    exec_start = " ".join(quote(item).replace("$", "$$") for item in command)
    contents = {
        service: f"""[Unit]
Description=Back up the recovery counter database
[Service]
Type=oneshot
UMask=0077
Environment={quote("XDG_STATE_HOME=" + str(lab.parent))}
ExecStart={exec_start}
""",
        TIMER: f"""[Unit]
Description=Schedule backups of the recovery counter
[Timer]
OnCalendar=minutely
AccuracySec=1s
Persistent=true
Unit={service}
[Install]
WantedBy=timers.target
""",
    }
    for name in contents:
        unit = schedule / name
        loaded = systemctl("show", "-P", "FragmentPath", name, stdout=subprocess.PIPE).stdout.strip()
        require(not loaded or Path(loaded).resolve() == unit, f"A different {name} already belongs to the user manager")
    if enable:
        for name, body in contents.items():
            unit = schedule / name
            if os.path.lexists(unit):
                private(unit)
                require(unit.read_text() == body, f"Existing counter backup unit differs at {unit}")
            else:
                with unit.open("x") as stream:
                    stream.write(body)
                    stream.flush()
                    os.fsync(stream.fileno())
        sync_directory(schedule)
        systemctl("link", str(schedule / service), str(schedule / TIMER))
        systemctl("daemon-reload")
        systemctl("enable", "--now", TIMER)
        systemctl("is-active", "--quiet", TIMER)
    else:
        # Stop the linked timer before disable removes its unit file and reloads
        # the manager. A retry may find only a failed timer with no fragment.
        for name in (TIMER, service):
            if systemctl("show", "-P", "LoadState", name, stdout=subprocess.PIPE).stdout.strip() == "loaded":
                systemctl("stop", name)
            if systemctl("show", "-P", "ActiveState", name, stdout=subprocess.PIPE).stdout.strip() == "failed":
                systemctl("reset-failed", name)
        if systemctl("show", "-P", "FragmentPath", TIMER, stdout=subprocess.PIPE).stdout.strip():
            systemctl("disable", TIMER)
        for name in (TIMER, service):
            active = systemctl("show", "-P", "ActiveState", name, stdout=subprocess.PIPE).stdout.strip()
            require(active == "inactive", f"Expected {name} inactive, got {active}")
    return {"target": TARGET, "timer": TIMER, "enabled": enable}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("enable", "disable", "capture", "list"):
        commands.add_parser(name)
    commands.add_parser("verify").add_argument("snapshot_id")
    args = parser.parse_args()
    os.umask(0o077)
    lab = state_directory()
    if args.action == "verify":
        print(json.dumps(load_snapshot(lab, args.snapshot_id)[0], indent=2))
        return
    if args.action == "list":
        print(json.dumps(list_snapshots(lab), indent=2))
        return
    trigger = timer_trigger() if args.action == "capture" else {}
    if "HOMELAB_OPERATION_ID" not in os.environ:
        if args.action == "disable":
            # A published snapshot can become visible just before its service
            # releases the journal. Let that invocation finish its observation.
            deadline = time.monotonic() + 180
            while systemctl("show", "-P", "ActiveState", UNIT + ".service",
                            stdout=subprocess.PIPE).stdout.strip() in ("active", "activating", "deactivating"):
                require(time.monotonic() < deadline, "Scheduled counter backup is still running")
                time.sleep(0.25)
        os.execvp("bash", ["bash", str(HERE.with_name("homelab-operation.sh")), "run", UNIT,
                           f"{args.action} scheduled SQLite backup for {TARGET}",
                           sys.executable, str(HERE), args.action])
    run_id, observation = operation_context(lab)
    if args.action == "capture":
        result = capture(lab, lab / "operations" / run_id, trigger)
    else:
        result = configure_timer(lab, args.action == "enable")
    observation.write_text(json.dumps(result) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
