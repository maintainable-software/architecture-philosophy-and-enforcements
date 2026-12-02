"""Create or validate the operator's lab disks, independently or inside lab-up's journal."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

from homelab_disk_state import (
    IDENTITY_KEYS, REPO, canonical, identity, journal_ready, operation_context, private, read_json,
    read_lock, require, same_identity, state_directory, sync_directory, write_json,
)
from homelab_disk_storage import (
    GIB, available_bytes, command, inspect_image, mounted, select_proof,
)


ROLE_PREFIX = {"builder": "hbr-", "app": "hap-", "backup": "hbk-"}
COMMAND_GUIDE = """
First allocation or idempotent rerun: just disks ensure
Read-only inspection:                just disks validate
Direct entry:                        bash scripts/homelab-disks.sh ACTION [OPTIONS]

Run inside nix develop. The eventual lab-up composes this same stage; running
disks separately is not an additional bootstrap prerequisite. An inherited
homelab-operation.sh journal is validated and reused, otherwise ensure opens it.

The current matching verified doctor proof is selected automatically, or the
only matching successful proof in the journal. --doctor-run disambiguates.
The inventory pins its SHA-256, operator/QEMU identity and mount, including the
current filesystem UUID. It lives at nixos-homelab/disks/inventory.json beneath
XDG_STATE_HOME (default ~/.local/state). Reports live under the operation run.
No alternate filesystem, permission repair, file adoption or disk resizing is
implicit. Existing sizing and resource identities must match the inventory.

Initial logical sizes: builder 80 GiB, app 32 GiB, separate backup 32 GiB.
The app dataset starts empty; the full 32 GiB app capacity is a conservative
initial backup allowance. Add 32 GiB for another app-sized release, 32 GiB for
an app replacement and 16 GiB metadata/filesystem margin. The empty baseline
therefore requires about 224 GiB available for growth plus these allowances.
This budget is not measured release/retention usage or a physical reservation.
Reports separate current free bytes, allocated bytes and remaining growth;
existing physical allocation is subtracted from growth on every rerun.

After interruption, inspect the inventory, operation report and actual files.
Reconcile the prior journal operation before ensure. A still-absent planned
file may be created; a recorded, fully initialized partial may be validated.
An ambiguous or invalid partial is retained and blocks progress. Initialization
is never repeated on an existing file. A replacement needs a new UUID/serial.
Ready disks may contain installed systems/data: reuse does not require blank
content. Offline checks never force shared access or repair a qcow2 image.
This command creates no domain, network, pool, guest filesystem or backup service.
"""


def now():
    return datetime.now(timezone.utc).isoformat()


def checkout():
    git = ("git", "-C", REPO, "-c", "core.fsmonitor=false")
    require(command(*git, "branch", "--show-current").strip() == "nixos-project-setup",
            "Use branch nixos-project-setup")
    require(not command(*git, "status", "--porcelain", "--untracked-files=normal").strip(),
            "Commit the allocator candidate before operating on persistent lab disks")
    return command(*git, "rev-parse", "HEAD").strip()


def directory_paths(image_dir, target):
    require(image_dir != target and image_dir.is_relative_to(target), "Image directory is outside its mount")
    paths = []
    directory = image_dir
    while directory != target:
        paths.append(directory)
        directory = directory.parent
    return list(reversed(paths))


def load_inventory(state):
    directory = state / "disks"
    path = directory / "inventory.json"
    if directory.exists() or directory.is_symlink():
        private(directory, directory=True)
        if path.exists() or path.is_symlink():
            return read_json(path)
        require(not any(directory.iterdir()),
                f"Inventory is missing but {directory} is not empty; preserve and reconcile")
    return None


def configuration(args, inventory):
    image_dir = canonical(args.image_dir or (inventory or {}).get("image_dir")
                          or "/mnt/ssd/nixos-homelab/images")
    target = canonical(args.image_mount or (inventory or {}).get("mount", {}).get("target") or "/mnt/ssd")
    policy = dict(builder_bytes=80 * GIB, app_bytes=32 * GIB, backup_bytes=32 * GIB,
                  second_release_bytes=32 * GIB, app_replacement_bytes=32 * GIB, margin_bytes=16 * GIB)
    if inventory:
        policy = inventory["policy"].copy()
    for arg, key, minimum in ((args.backup_gib, "backup_bytes", 1),
                              (args.second_release_gib, "second_release_bytes", 32),
                              (args.margin_gib, "margin_bytes", 16)):
        if arg is not None:
            require(arg >= minimum, f"{key} requires at least {minimum} GiB")
            require(not inventory or policy[key] == arg * GIB,
                    "Existing inventory sizing is immutable here; this command never resizes disks")
            policy[key] = arg * GIB
    require(set(policy) == {"builder_bytes", "app_bytes", "backup_bytes", "second_release_bytes",
                           "app_replacement_bytes", "margin_bytes"}
            and all(type(value) is int and value > 0 and value % GIB == 0 for value in policy.values())
            and policy["builder_bytes"] == 80 * GIB and policy["app_bytes"] == 32 * GIB
            and policy["app_replacement_bytes"] == 32 * GIB
            and policy["second_release_bytes"] >= 32 * GIB and policy["margin_bytes"] >= 16 * GIB,
            "Unsupported or unsafe disk capacity policy")
    return image_dir, target, policy


def validate_inventory(inventory, image_dir, mount, policy):
    require(inventory.get("schema_version") == 1 and inventory.get("target") == "lab"
            and inventory.get("operator") == {"uid": os.geteuid(), "gid": os.getegid()}
            and inventory.get("image_dir") == str(image_dir) and inventory.get("mount") == mount
            and inventory.get("policy") == policy,
            "Inventory does not match this operator, image directory, mount or sizing")
    disks = inventory["disks"]
    require(len(disks) == 3 and {disk["role"] for disk in disks} == set(ROLE_PREFIX),
            "Inventory must contain exactly builder, app and backup allocations")
    for disk in disks:
        allocation = uuid.UUID(disk["allocation_id"])
        require(str(allocation) == disk["allocation_id"] and allocation.version == 4
                and disk["serial"] == ROLE_PREFIX[disk["role"]] + allocation.hex[:16]
                and disk["path"] == str(image_dir / f"{disk['role']}-{allocation}.qcow2")
                and disk["logical_bytes"] == policy[f"{disk['role']}_bytes"]
                and disk["phase"] in ("planned", "initializing", "ready"),
                "Invalid allocation UUID, serial, path, capacity or phase")
        recorded = disk["file_identity"]
        require((disk["phase"] == "planned" and recorded is None) or
                (disk["phase"] != "planned" and isinstance(recorded, dict)
                 and set(recorded) == set(IDENTITY_KEYS)), "Invalid image ownership record")
    for key in ("allocation_id", "serial", "path"):
        require(len({disk[key] for disk in disks}) == 3, f"Duplicate disk {key}")
    expected = [str(path) for path in directory_paths(image_dir, Path(mount["target"]))]
    require([entry["path"] for entry in inventory["directories"]] == expected,
            "Inventory directory paths do not match the selected site")


def new_inventory(image_dir, mount, policy, proof, operation_id, revision):
    if image_dir.exists():
        private(image_dir, directory=True)
        require(not any(image_dir.iterdir()),
                "Image directory is nonempty without an inventory; no files will be adopted")
    directories = []
    for path in directory_paths(image_dir, Path(mount["target"])):
        directories.append(dict(path=str(path), identity=private(path, directory=True) if path.exists() else None))
    disks = []
    for role, prefix in ROLE_PREFIX.items():
        allocation = uuid.uuid4()
        disks.append(dict(allocation_id=str(allocation), role=role, serial=prefix + allocation.hex[:16],
                          path=str(image_dir / f"{role}-{allocation}.qcow2"),
                          logical_bytes=policy[f"{role}_bytes"], phase="planned", file_identity=None,
                          intent_operation=operation_id, creation_operation=None))
    return dict(schema_version=1, target="lab", created_at=now(), revision=revision,
                operator=dict(uid=os.geteuid(), gid=os.getegid()), image_dir=str(image_dir), mount=mount,
                doctor_proof=proof, policy=policy, directories=directories, disks=disks,
                sizing_basis=dict(initial_app_data_bytes=0,
                                  reason="New standalone app image; no existing guest data is adopted. "
                                         "Default backup allowance equals the complete 32 GiB app capacity. "
                                         "Release/replacement/margin are conservative allowances, not measured usage.",
                                  available_bytes_before=available_bytes(image_dir)))


def recheck_site(inventory):
    image_dir = Path(inventory["image_dir"])
    require(mounted(image_dir, Path(inventory["mount"]["target"])) == inventory["mount"],
            "Mounted volume identity/options changed; no further allocation allowed")
    for entry in inventory["directories"]:
        path = Path(entry["path"])
        if entry["identity"] is None:
            require(not path.exists() and not path.is_symlink(),
                    f"Unrecorded directory appeared at {path}; preserve and reconcile")
        else:
            same_identity(path, entry["identity"], directory=True)


def observe_disks(inventory):
    observations = {}
    for disk in inventory["disks"]:
        if disk["phase"] == "planned":
            path = Path(disk["path"])
            require(not path.exists() and not path.is_symlink(),
                    f"Unrecorded image appeared at {path}; preserve and reconcile")
        else:
            observations[disk["role"]] = inspect_image(disk, fresh=disk["phase"] == "initializing")
    return observations


def capacity(inventory, observations):
    logical = sum(disk["logical_bytes"] for disk in inventory["disks"])
    allocated = sum(item["allocated_bytes"] for item in observations.values())
    growth = sum(max(0, disk["logical_bytes"] - observations.get(disk["role"], {}).get("allocated_bytes", 0))
                 for disk in inventory["disks"])
    policy = inventory["policy"]
    required = growth + policy["second_release_bytes"] + policy["app_replacement_bytes"] + policy["margin_bytes"]
    available = available_bytes(Path(inventory["image_dir"]))
    return dict(available_bytes=available, disk_allocated_bytes=allocated, disk_logical_bytes=logical,
                remaining_logical_growth_bytes=growth, second_release_bytes=policy["second_release_bytes"],
                app_replacement_bytes=policy["app_replacement_bytes"], margin_bytes=policy["margin_bytes"],
                required_available_bytes=required, surplus_bytes=available - required,
                sufficient=available >= required, physically_reserved=False)


def require_capacity(budget):
    require(budget["sufficient"],
            f"Selected volume has {budget['available_bytes']} available bytes; "
            f"{budget['required_available_bytes']} are needed for remaining growth and allowances")


def create_directories(inventory, save):
    for entry in inventory["directories"]:
        if entry["identity"] is not None:
            continue
        recheck_site(inventory)
        path = Path(entry["path"])
        path.mkdir(mode=0o700)
        sync_directory(path.parent)
        entry["identity"] = private(path, directory=True)
        save()


def create_image(disk, inventory, save):
    """Initialize only the file descriptor exclusively created in this invocation."""
    recheck_site(inventory)
    directory = Path(inventory["image_dir"])
    parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    descriptor = None
    try:
        require(identity(os.fstat(parent)) == inventory["directories"][-1]["identity"],
                "Image directory changed while opening it")
        descriptor = os.open(Path(disk["path"]).name,
                             os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=parent)
        os.fsync(descriptor)
        os.fsync(parent)
        disk["file_identity"] = private(Path(disk["path"]))
        require(identity(os.fstat(descriptor)) == disk["file_identity"], "New image identity changed")
        disk["creation_operation"] = inventory["last_operation"]
        disk["phase"] = "initializing"
        save()  # Persist ownership before QEMU can write the qcow2 header.
        recheck_site(inventory)
        command("qemu-img", "create", "-f", "qcow2", "-o", "preallocation=off,lazy_refcounts=off",
                f"/proc/self/fd/{descriptor}", str(disk["logical_bytes"]), descriptors=(descriptor,))
        os.fsync(descriptor)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent)


def ensure_disks(args, state):
    """Reusable stage: caller must already hold the homelab operation journal."""
    operation_id, observation = operation_context(state)
    revision = checkout()
    report_path = observation.parent / f"disk-allocation-{uuid.uuid4().hex}.json"
    report = dict(operation_id=operation_id, revision=revision, status="started",
                  inventory=str(state / "disks/inventory.json"), started_at=now())
    write_json(report_path, report)
    try:
        inventory, image_dir, mount, policy, proof = inspect_configuration(args, state)
        if inventory is None:
            inventory = new_inventory(image_dir, mount, policy, proof, operation_id, revision)
            validate_inventory(inventory, image_dir, mount, policy)
        recheck_site(inventory)
        observations = observe_disks(inventory)
        report["capacity_before"] = capacity(inventory, observations)
        require_capacity(report["capacity_before"])
        directory = state / "disks"
        if not directory.exists():
            directory.mkdir(mode=0o700)
            sync_directory(state)
        private(directory, directory=True)

        def save():
            inventory["updated_at"] = now()
            inventory["last_operation"] = operation_id
            write_json(directory / "inventory.json", inventory)

        save()  # All UUIDs, paths, sizing and directory/file intents precede creation.
        create_directories(inventory, save)
        for disk in inventory["disks"]:
            recheck_site(inventory)
            require_capacity(capacity(inventory, observations))
            if disk["phase"] == "planned":
                create_image(disk, inventory, save)
            observed = inspect_image(disk, fresh=disk["phase"] == "initializing")
            observations[disk["role"]] = observed
            disk["observation"] = observed
            disk["phase"] = "ready"
            save()
        recheck_site(inventory)
        report.update(capacity_after=capacity(inventory, observations), disks=inventory["disks"],
                      doctor_proof=proof, mount=mount)
        require_capacity(report["capacity_after"])
        report.update(status="verified", completed_at=now())
        write_json(report_path, report)
        # This is this stage's observation. A composed caller records its final result afterwards.
        descriptor = os.open(observation, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "w") as stream:
            stream.write(f"Lab disk inventory verified; revision {revision}; "
                         f"inventory {directory / 'inventory.json'}; evidence {report_path}.\n")
            stream.flush()
            os.fsync(stream.fileno())
        print(json.dumps(dict(status="verified", inventory=report["inventory"], evidence=str(report_path),
                              capacity=report["capacity_after"]), indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        report.update(status="needs-reconciliation", error=str(error), stopped_at=now())
        write_json(report_path, report)
        print(f"Private allocation report: {report_path}", file=sys.stderr)
        raise


def inspect_configuration(args, state):
    inventory = load_inventory(state)
    image_dir, target, policy = configuration(args, inventory)
    mount = mounted(image_dir, target)
    if inventory:
        validate_inventory(inventory, image_dir, mount, policy)
    proof = select_proof(state, image_dir, mount, args.doctor_run,
                         inventory["doctor_proof"] if inventory else None)
    return inventory, image_dir, mount, policy, proof


def validate_disks(args, state):
    inventory, _, _, _, proof = inspect_configuration(args, state)
    require(inventory is not None, "No lab disk inventory exists")
    recheck_site(inventory)
    observations = observe_disks(inventory)
    budget = capacity(inventory, observations)
    complete = all(disk["phase"] == "ready" for disk in inventory["disks"])
    print(json.dumps(dict(status="verified" if complete and budget["sufficient"] else "incomplete",
                          inventory=str(state / "disks/inventory.json"), doctor_proof=proof,
                          disks=inventory["disks"], current_observations=observations, capacity=budget), indent=2))
    require(complete, "Allocation is incomplete; inspect the inventory and reconcile the prior operation before ensure")
    require_capacity(budget)


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=COMMAND_GUIDE,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("ensure", "validate"), nargs="?", default="ensure")
    parser.add_argument("--image-dir", type=Path, help="first-run default: /mnt/ssd/nixos-homelab/images; otherwise inventory")
    parser.add_argument("--image-mount", type=Path, help="first-run default: /mnt/ssd; otherwise inventory")
    parser.add_argument("--doctor-run", help="select a verified storage proof if automatic selection is ambiguous")
    parser.add_argument("--backup-gib", type=int, help="initial sparse backup capacity (default 32 GiB); never resizes")
    parser.add_argument("--second-release-gib", type=int, help="initial additional release allowance (default/minimum 32)")
    parser.add_argument("--margin-gib", type=int, help="initial filesystem/metadata margin (default/minimum 16)")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        state = state_directory()
        inherited = bool(os.environ.get("HOMELAB_OPERATION_ID") or os.environ.get("HOMELAB_OBSERVATION_FILE"))
        if inherited:
            operation_context(state)
            if args.action == "validate":
                validate_disks(args, state)
            else:
                ensure_disks(args, state)
            return 0
        with read_lock(state):
            if args.action == "validate":
                validate_disks(args, state)
                return 0
            journal_ready(state)
            inventory, image_dir, mount, _, proof = inspect_configuration(args, state)
            revision = checkout()
            identities = ",".join(disk["allocation_id"] for disk in inventory["disks"]) if inventory else "new UUIDs before creation"
        intent = (f"Ensure lab disks at {image_dir}; filesystem {mount['uuid']}; "
                  f"doctor {proof['operation_id']}; revision {revision}; allocations {identities}; "
                  f"inventory {state / 'disks/inventory.json'}")
        arguments = list(sys.argv[1:])
        if args.doctor_run is None:
            # The journal's current record changes before the child starts.
            arguments.extend(("--doctor-run", proof["operation_id"]))
        return subprocess.call([
            "bash", str(REPO / "scripts/homelab-operation.sh"), "run", "lab-disks", intent,
            "python3", "-B", str(Path(__file__).resolve()), *arguments,
        ], stdin=subprocess.DEVNULL)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        print(f"Disk allocation refused: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
