"""Install and verify a fenced v1 SQLite restore through the replacement's pinned SSH."""

import json

import homelab_counter_artifact as artifacts
import homelab_counter_vm as machines
from homelab_counter_guest import PROBE
from homelab_counter_probe import DATABASE, FENCE, database_state
from homelab_counter_release import booted, digest
from homelab_disk_state import require


def install_fenced(guest, artifact):
    system = artifact["system"]
    identity = machines.identity(guest)
    if not booted(identity, system):
        require(identity["revision"] is None, "Refusing to install on a previously deployed workload disk")
        guest.remote("fence-before-release", ["bash", "-euc", '''
            test ! -e "$1"
            install -d -m 0700 "$(dirname "$2")"
            touch "$2"
            sync -f "$2"
        ''', "--", str(DATABASE), str(FENCE)])
        artifacts.transfer(guest, artifact)
        guest.select_boot_entry("recovered-release", system)
        guest.remote("boot-recovered-release", ["systemctl", "reboot"], allowed=(0, 255))
        guest.wait_boot("recovered-release", identity["boot_id"])
        identity = machines.identity(guest)
    require(booted(identity, system) and identity["revision"] == artifact["revision"],
            "Replacement did not boot the exact accepted release")
    return identity


def verify_writers_held(guest, label):
    _, observed = guest.remote(label, ["bash", "-euc", '''
      test -f "$1"
      for service in counter-web counter-worker; do
        systemctl cat "$service" | grep -Fx "ConditionPathExists=!$1"
        state=$(systemctl show "$service" -P ActiveState)
        pid=$(systemctl show "$service" -P MainPID)
        started=$(systemctl show "$service" -P ExecMainStartTimestampMonotonic)
        test "$state" = inactive
        test "$pid" = 0
        test "$started" = 0
        printf '%s state=%s pid=%s started=%s\n' "$service" "$state" "$pid" "$started"
      done
    ''', "--", str(FENCE)])
    return str(observed)


def restore(guest, source, manifest):
    before = verify_writers_held(guest, "before-restore")
    guest.remote("restore-scheduled-database", ["bash", "-euc", '''
        umask 077
        dest=$1
        dir=$(dirname "$dest")
        install -d -m 0700 -o homelab-counter -g homelab-counter "$dir"
        for suffix in -wal -shm -journal; do test ! -e "$dest$suffix"; done
        if test ! -e "$dest"; then
          tmp=$(mktemp "$dir/.restore-XXXXXXXX")
          trap 'rm -f -- "$tmp"' EXIT
          cat >"$tmp"
          test "$(sha256sum "$tmp" | cut -d' ' -f1)" = "$2"
          chown homelab-counter:homelab-counter "$tmp"
          sync -f "$tmp"
          ln "$tmp" "$dest"
          rm -- "$tmp"
          sync -f "$dir"
        else
          cat >/dev/null
        fi
        test "$(sha256sum "$dest" | cut -d' ' -f1)" = "$2"
    ''', "--", str(DATABASE), manifest["sha256"]], input_path=source)
    _, exported = guest.remote("independent-restored-read", ["cat", str(DATABASE)])
    database = database_state(exported)
    require(digest(exported) == manifest["sha256"] and database == manifest["database"],
            "Restored SQLite integrity, bytes, or rows differ from the scheduled snapshot")
    after = verify_writers_held(guest, "after-restore")
    return {"database": database, "sha256": digest(exported), "path": str(exported),
            "writers_before": before, "writers_after": after}


def release_writers(guest, restored):
    # On a retry after the fence was removed the worker may already have completed job 2.
    # Only the still-fenced disk must continue to match the byte-for-byte pre-write readback.
    pending = restored["database"]
    complete = {**pending, "counts": [2, 2], "jobs": [[job_id, 1] for job_id, _ in pending["jobs"]]}
    check_current_rows = """
import json, sys
from pathlib import Path
probe = {"__name__": "counter_probe"}
exec(compile(sys.stdin.buffer.read(), "counter_probe.py", "exec"), probe)
if probe["database_state"](Path(sys.argv[1])) not in json.loads(sys.argv[2]):
    sys.exit('Unfenced SQLite rows differ from both recorded recovery states')
"""
    guest.remote("release-writers", ["bash", "-euc", '''
        if test -f "$1"; then
          test "$(sha256sum "$2" | cut -d' ' -f1)" = "$3"
          test "$(systemctl show counter-web -P MainPID)" = 0
          test "$(systemctl show counter-worker -P MainPID)" = 0
          rm -- "$1"
          sync -f "$(dirname "$1")"
        else
          python3 -c "$4" "$2" "$5"
        fi
        systemctl start counter-web counter-worker
    ''', "--", str(FENCE), str(DATABASE), restored["sha256"], check_current_rows, json.dumps([pending, complete])],
        input_path=PROBE)


def request_reboot(guest, boot_id):
    # A previous invocation may have submitted reboot and lost its SSH reply.
    # Check inside the same session before sending another request for this boot.
    guest.remote("recovery-reboot", ["bash", "-euc", r'''
        test "$(cat /proc/sys/kernel/random/boot_id)" = "$1" || exit 0
        test "$(systemctl show -P SystemState)" != stopping || exit 0
        test ! -f /run/systemd/shutdown/scheduled || exit 0
        jobs=$(systemctl list-jobs --no-legend --no-pager)
        if grep -Eq ' (reboot|shutdown|poweroff|kexec|halt|soft-reboot)\.target | systemd-reboot\.service ' <<<"$jobs"; then
          exit 0
        fi
        systemctl reboot
    ''', "--", boot_id], allowed=(0, 255))
