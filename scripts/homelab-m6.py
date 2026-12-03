"""Journaled workstation commands for the dedicated backup and state fixture."""

import argparse
import json
import os
import subprocess
import sys

from homelab_disk_inventory import load_inventory
from homelab_disk_state import REPO, RUN_ID, operation_context, read_json, require, state_directory, write_json
from homelab_enrollment_store import private_directory
from homelab_lab_state import write_observation
from homelab_m6_backup_lab import accepted_backups, configure, manual_backup, volume
from homelab_m6_lab import Lab, REVISION, SW
from homelab_m6_release import activate, release_path


JOURNAL = REPO / "scripts/homelab-operation.sh"
REFUSED = {"refused", "hook-failed", "backup-failed"}


def require_original(state):
    base = state / "recovery-drill/lab"
    path = base / "current.json"
    if path.exists() or path.is_symlink():
        run = read_json(path)["drill_id"]
        require(RUN_ID.fullmatch(run) and read_json(base / run / "record.json")["phase"] in ("prepared", "handed-back"),
                "A replacement drill owns the app identity until verified handback")


def install_builder(lab, revision):
    require(REVISION.fullmatch(revision), "Use a full committed builder revision")
    system = lab.build(revision, "builder")
    lab.root("builder", SW + "nix-env", "--profile", "/nix/var/nix/profiles/system", "--set", system)
    lab.root("builder", system + "/bin/switch-to-configuration", "switch", label="builder-switch", timeout=240)
    observed = json.loads(lab.run("builder", [SW + "cat", "/etc/homelab-release.json"]).stdout)
    paths = lab.run("builder", [SW + "readlink", "-f", "/run/current-system", "/nix/var/nix/profiles/system"])
    require(observed["revision"] == revision and observed["role"] == "builder"
            and observed["enrollment_id"] == lab.manifest["enrollment_id"]
            and paths.stdout.decode().splitlines() == [system, system], "Builder did not switch to the exact enrolled closure")
    return dict(status="verified", system=system, revision=revision)


def execute(state, args):
    operation, observation = operation_context(state)
    require_original(state)
    private_directory(state / "m6")
    private_directory(state / "m6/lab")
    lab = Lab(state, operation, observation.parent)
    if args.action == "builder":
        result = install_builder(lab, args.revision)
    elif args.action == "volume":
        result = volume(lab, args.mode == "attach")
    elif args.action == "repository":
        result = configure(lab, args.mode == "init")
    elif args.action == "release":
        result = activate(lab, args.revision)
    elif args.action == "rollback":
        result = activate(lab, None, rollback=True, reason=args.reason)
    else:
        current = read_json(release_path(state))
        require(current["pending"] is None and current["accepted"] is not None, "Finish the pending fixture transition first")
        require(lab.observe_app()["release"]["revision"] == current["accepted"]["revision"], "Backup peer revision drifted")
        result = manual_backup(lab)
    report = observation.parent / "m6-result.json"
    write_json(report, result)
    write_observation(observation, f"M6 {args.action} {result['status']}; evidence {report}.")
    print(json.dumps(result))


def intent(state, args):
    if args.action in ("builder", "release"):
        return f"lab exact {args.action} release {args.revision}"
    if args.action in ("volume", "repository"):
        disk = next(disk for disk in load_inventory(state)["disks"] if disk["role"] == "backup")
        return f"lab {args.mode} backup disk {disk['allocation_id']} {disk['serial']}"
    release = read_json(release_path(state))
    key = "previous" if args.action == "rollback" else "accepted"
    return f"lab {args.action} {(release[key] or {}).get('revision', 'unavailable')}"


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    for action in ("builder", "volume", "repository", "release", "rollback", "backup", "snapshots"):
        child = subparsers.add_parser(action)
        child.add_argument("target", choices=("lab",))
        if action in ("builder", "release"):
            child.add_argument("revision")
        if action == "volume":
            child.add_argument("mode", choices=("attach", "detach"))
        if action == "repository":
            child.add_argument("mode", choices=("init", "start"))
        if action == "rollback":
            child.add_argument("reason")
    args = parser.parse_args(argv)
    state = state_directory()
    if args.action == "snapshots":
        print(json.dumps(accepted_backups(state), indent=2))
        return 0
    if os.environ.get("HOMELAB_OPERATION_ID"):
        execute(state, args)
        return 0
    if args.action == "rollback" and not os.path.lexists(release_path(state)):
        return subprocess.call([sys.executable, "-B", str(REPO / "scripts/homelab-release.py"), *argv])
    result = subprocess.run(["bash", str(JOURNAL), "run", "m6-" + args.action, intent(state, args),
                             sys.executable, "-B", __file__, *argv], stdout=subprocess.PIPE, text=True)
    if result.returncode:
        return result.returncode
    outcome = json.loads(result.stdout)
    if outcome["status"] in REFUSED:
        print(json.dumps(outcome, indent=2), file=sys.stderr)
        return 1
    print(outcome["snapshot_id"] if args.action == "backup" else json.dumps(outcome, indent=2))
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main(sys.argv[1:]))
    except (RuntimeError, ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        print(f"Homelab M6: {error}", file=sys.stderr)
        sys.exit(1)
