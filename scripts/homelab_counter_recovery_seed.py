"""Record the two independently known jobs for the counter disk-loss rehearsal."""

import json
import os
import sys

import homelab_counter_guest as workload
import homelab_counter_vm as machines
from homelab_counter_release import CounterRelease, booted, disk, one_completed, verify_pending_seed
from homelab_disk_state import operation_context, read_json, require, state_directory, write_json
from homelab_release import target_lock


TARGET = "counter-recovery"


def seed():
    os.umask(0o077)
    lab = state_directory()
    run_id, observation = operation_context(lab)
    root = lab / TARGET
    with target_lock(root, TARGET):
        state = CounterRelease(root, None, machines, workload, TARGET).state()
        accepted = state["accepted"]
        require(accepted and not state["pending"] and not state["hold"], "A settled release is required")
        artifact = accepted["artifact"]
        require(artifact["schema"] == 1 and not accepted.get("recovery"),
                "The drill begins on the original v1 enrollment")
        baseline = one_completed(accepted["observed"])
        operation = lab / "operations" / run_id
        guest = machines.connect(root / "persistent", operation, target=TARGET)
        before = machines.identity(guest)
        require(disk(before) == disk(accepted["identity"]) and booted(before, artifact["system"])
                and before["revision"] == artifact["revision"], "Expected the accepted release on its original disk")
        path = root / "drill-seed.json"
        prior = read_json(path) if path.exists() else None
        if prior:
            require(prior["revision"] == artifact["revision"] and disk(prior["identity"]) == disk(before)
                    and prior["boot_id"] == before["boot_id"], "The recorded drill seed belongs to another boot or disk")
            observed = workload.observe(guest, artifact, 1, expected_jobs=prior["database"]["jobs"], worker_held=True)
        else:
            observed = workload.seed_pending(guest, artifact, baseline)
        verify_pending_seed(observed, baseline, before["boot_id"])
        after = machines.identity(guest)
        require(disk(after) == disk(before) and after["boot_id"] == before["boot_id"]
                and booted(after, artifact["system"]), "The counter changed during preparation")
        if prior:
            require(prior["database"] == observed["database"], "The recorded jobs have changed")
        else:
            write_json(path, {"operation": run_id, "revision": artifact["revision"], "identity": after,
                              "boot_id": after["boot_id"], "database": observed["database"]})
        write_json(operation / "counter-pending.json", observed)
        result = {"revision": artifact["revision"], "disk": after["disk_serial"],
                  "database": observed["database"], "evidence": str(path)}
        observation.write_text(json.dumps(result) + "\n")
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        seed()
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(f"Counter recovery seed: {error}")
