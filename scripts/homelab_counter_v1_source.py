"""Capture the authoritative v2 database for a separate v1 recovery rehearsal."""

import os
from pathlib import Path

from homelab_counter_backup import ONLINE_BACKUP, checked_database, sha256_file
from homelab_counter_probe import DATABASE, database_state
from homelab_disk_state import private, read_json, require, sync_directory, write_json


SERVICES = ("counter-web.service", "counter-worker.service")
SUPERVISOR = "homelab-counter-v1-capture.service"
COMPLETED = {"schema": 2, "counts": [2, 2], "jobs": [[1, 1], [2, 1]]}


def _readback(controller, operation, state):
    artifact = state["accepted"]["artifact"]
    serving = controller.smoke(state, artifact["revision"], operation)
    observed = serving["observed"]
    identity = serving["identity"]
    require(identity["revision"] == artifact["revision"] and observed["boot_id"] == identity["boot_id"],
            "The live counter boot differs from the accepted v2 release")
    require(observed["database"] == COMPLETED, "Expected completed jobs 1 and 2 on the original v2 counter")
    return serving


def verify_source(controller, operation, capture):
    """Reopen the original target under its release lock and confirm the same serving processes and jobs."""
    state = controller.state()
    require(controller.target == "counter" and sha256_file(controller.state_path) == capture["release_state_sha256"],
            "The original counter release state changed during the rehearsal")
    before = capture["before"]
    after = _readback(controller, operation, state)
    keys = ("domain", "disk_serial", "root_uuid", "marker_sha256", "boot_id", "system", "profile", "booted", "revision")
    require(all(before["identity"][key] == after["identity"][key] for key in keys)
            and before["observed"] == after["observed"],
            "The authoritative v2 boot, disk, services or counter data changed during the rehearsal")
    return after


def _capture_releases(controller, state):
    accepted = state["accepted"]
    require(controller.target == "counter" and accepted and not state["pending"] and not state["hold"],
            "The v1 rehearsal requires the settled original counter target")
    current, retained = accepted["artifact"], accepted["previous"]
    require(current["schema"] == 2 and retained and retained["schema"] == 1 and len(state["history"]) >= 2,
            "Expected accepted v2 and the previously accepted v1 counter")
    previous_record = state["history"][-2]
    evidence = Path(previous_record["evidence"])
    require(sha256_file(evidence) == previous_record["sha256"] and read_json(evidence)["artifact"] == retained,
            "The retained v1 artifact differs from its original acceptance record")
    for artifact in (current, retained):
        controller.verify_artifact(artifact)
    reference = accepted["snapshot"]
    path = Path(reference["path"])
    private(path)
    require(sha256_file(path) == reference["sha256"] and database_state(path) == reference["database"]
            == {"schema": 1, "counts": [1, 1], "jobs": [[1, 1]]},
            "The original schema-1 reference snapshot differs from the verified pre-migration backup")
    return current, retained, reference


def _frozen_copy(guest, before):
    """systemd owns thawing both cgroups even if the SSH session disappears or SQLite stays locked."""
    observed = before["observed"]
    guest.remote("original-writers-running", ["bash", "-euc", '''
        for unit in "$@"; do
          test "$(systemctl show "$unit" -P FreezerState)" = running
        done
    ''', "--", *SERVICES])
    bin_dir = "/run/current-system/sw/bin"
    thaw = "ExecStopPost=" + bin_dir + "/systemctl thaw " + " ".join(SERVICES)
    _, payload = guest.remote("original-frozen-copy", [
        "systemd-run", "--quiet", "--wait", "--pipe", "--collect", "--service-type=exec",
        "--expand-environment=no", "--unit=" + SUPERVISOR, "--property=RuntimeMaxSec=30s",
        "--property=TimeoutStopSec=10s", "--property=" + thaw, bin_dir + "/bash", "-euc", '''
            export PATH=/run/current-system/sw/bin
            test "$(cat /proc/sys/kernel/random/boot_id)" = "$1"
            test "$(readlink -f /run/current-system)" = "$2"
            test "$(systemctl show counter-web -P MainPID)" = "$3"
            test "$(systemctl show counter-worker -P MainPID)" = "$4"
            systemctl freeze counter-web.service counter-worker.service
            for unit in counter-web.service counter-worker.service; do
              state=$(systemctl show "$unit" -P FreezerState)
              test "$state" = frozen
              echo "$unit $state" >&2
            done
            exec python3 -c "$5" "$6"
        ''', "--", observed["boot_id"], observed["system"], str(observed["web"]["pid"]),
        str(observed["worker"]["pid"]), ONLINE_BACKUP, str(DATABASE),
    ], max_seconds=65)
    return payload


def capture_source(controller, operation):
    """The caller holds the original counter release lock for capture and subsequent verification."""
    state = controller.state()
    artifact, retained, reference = _capture_releases(controller, state)
    before = _readback(controller, operation, state)
    capture = {"artifact": artifact, "retained": retained, "reference": reference, "before": before,
               "release_state_sha256": sha256_file(controller.state_path)}
    write_json(operation / "source-before.json", capture)
    guest = controller.machines.connect(controller.persistent, operation, target=controller.target)
    try:
        payload = _frozen_copy(guest, before)
    finally:
        # A failed SSH client can return before the guest's bounded capture service finishes.
        guest.remote("confirm-writers-thawed", ["bash", "-euc", '''
            for i in $(seq 1 50); do
              web=$(systemctl show counter-web -P FreezerState)
              worker=$(systemctl show counter-worker -P FreezerState)
              if ! systemctl is-active --quiet "$1" && [[ $web == running && $worker == running ]]; then
                printf 'counter-web %s\ncounter-worker %s\n' "$web" "$worker"
                exit 0
              fi
              sleep 1
            done
            exit 1
        ''', "--", SUPERVISOR], max_seconds=60)
        capture["after"] = verify_source(controller, operation, capture)
        write_json(operation / "source-resumed.json", capture["after"])

    private(payload)
    data = checked_database(payload)
    require(data == before["observed"]["database"], "Frozen export differs from the accepted v2 jobs")
    with payload.open("rb") as stream:
        os.fsync(stream.fileno())
    sync_directory(payload.parent)
    return {**capture, "path": str(payload), "sha256": sha256_file(payload), "database": data,
            "freeze_evidence": str(payload.with_suffix(".stderr"))}
