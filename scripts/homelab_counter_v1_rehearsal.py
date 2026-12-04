"""Rehearse the retained counter v1 release on a separate disk using all acknowledged v2 data."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import homelab_counter_artifact as artifacts
import homelab_counter_guest as workload
import homelab_counter_v1_vm as recovery_vm
import homelab_counter_vm as machines
from homelab_counter_release import CounterRelease, digest, directory
from homelab_counter_reverse import reverse_database
from homelab_counter_v1_source import capture_source, verify_source
from homelab_disk_state import operation_context, private, read_json, require, state_directory, write_json
from homelab_qualification_resources import RUN_ID
from homelab_release import target_lock


def checked_file(record):
    path = Path(record["path"])
    private(path)
    require(digest(path) == record["sha256"], f"Recovery input checksum changed: {path}")
    return path


def rehearse(controller, operation, drill):
    capture_path = drill / "source.json"
    if capture_path.exists():
        capture = read_json(capture_path)
        verify_source(controller, operation, capture)
    else:
        capture = capture_source(controller, operation)
        write_json(capture_path, capture)
    export = checked_file(capture)
    reference = checked_file(capture["reference"])
    controller.verify_artifact(capture["retained"])

    manifest_path = drill / "payload.json"
    if manifest_path.exists():
        manifest = read_json(manifest_path)
    else:
        destination = operation / "recovered-v1.sqlite3"
        database = reverse_database(export, destination, reference)
        manifest = {"path": str(destination), "sha256": digest(destination), "database": database,
                    "source_sha256": capture["sha256"], "reference_sha256": capture["reference"]["sha256"]}
        write_json(manifest_path, manifest)
    require(manifest["source_sha256"] == capture["sha256"]
            and manifest["reference_sha256"] == capture["reference"]["sha256"]
            and manifest["database"] == {**capture["database"], "schema": 1},
            "The converted SQLite file does not describe this source capture")
    payload = checked_file(manifest)
    recovered = recovery_vm.rehearse(drill, operation, capture["retained"], payload,
                                     capture["before"]["identity"], controller.persistent)
    require(recovered["observed"]["database"] == manifest["database"],
            "The running v1 release does not serve the converted job set")
    source_after = verify_source(controller, operation, capture)
    result = {"status": "verified", "operation": operation.name, "source": str(capture_path),
              "payload": manifest, "recovery": recovered, "source_after": source_after}
    evidence = operation / "counter-v1-rehearsal.json"
    write_json(evidence, result)
    receipt = {"status": "verified", "operation": operation.name, "evidence": str(evidence),
               "sha256": digest(evidence), "v1_revision": capture["retained"]["revision"],
               "disk": recovered["identity"]["disk_serial"], "jobs": manifest["database"]["jobs"]}
    write_json(drill / "verified.json", receipt)
    return receipt


def run(lab, operation, rehearsal_id, park):
    require(RUN_ID.fullmatch(rehearsal_id), "Invalid rehearsal ID")
    root = lab / "counter"
    with target_lock(root, "counter"):
        drills = root / "v1-rehearsals"
        drill = drills / rehearsal_id
        if park:
            private(drill, directory=True)
            receipt = read_json(drill / "verified.json")
            require(digest(Path(receipt["evidence"])) == receipt["sha256"],
                    "The completed rehearsal evidence has changed")
            parked = recovery_vm.park(drill)
            evidence = operation / "park.json"
            write_json(evidence, parked)
            result = {"status": "parked", "disk": receipt["disk"], "evidence": str(evidence),
                      "rehearsal": receipt["evidence"]}
            write_json(drill / "parked.json", result)
            return result
        directory(drills)
        directory(drill)
        require(not (drill / "parked.json").exists(), "This rehearsal is parked; use a fresh rehearsal ID")
        controller = CounterRelease(root, artifacts, machines, workload)
        return rehearse(controller, operation, drill)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rehearsal_id")
    parser.add_argument("--park", action="store_true", help="Power down the verified rehearsal VM and retain its disk")
    args = parser.parse_args()
    os.umask(0o077)
    lab = state_directory()
    run_id, observation = operation_context(lab)
    result = run(lab, lab / "operations" / run_id, args.rehearsal_id, args.park)
    observation.write_text(json.dumps(result) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"Counter v1 rehearsal: {error}")
