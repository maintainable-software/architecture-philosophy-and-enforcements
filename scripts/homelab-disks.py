"""Create or validate the operator's lab disks, independently or inside lab-up's journal."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

from homelab_disk_state import (
    IDENTITY_KEYS, REPO, canonical, identity, journal_ready, operation_context, private, read_json,
    read_lock, require, state_directory, sync_directory, write_json,
)
from homelab_disk_storage import (
    GIB, command, inspect_image, mounted, select_proof,
)
from homelab_disk_paths import ImageSite, directory_paths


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
Only the exact attested filesystem root may be shared. Its ancestors remain
trusted; every image-directory descendant is private and pinned by identity.
On first allocation the complete descendant chain must be absent; unexpected
existing directories are preserved and refused. Mount IDs are session-local;
the inventory pins the filesystem UUID and root/directory/file identities.
Shared-root renames can interrupt allocation. They cannot redirect writes to
replacement files; ambiguous objects are retained for reconciliation. Fresh
mkdir success plus private ownership, emptiness and mount checks attests a
directory at first open, not its historical provenance before that capture.

Inventory paths are descriptive, not authorization for later path-based VM
attachment. Step 1.5 must pass the checked image FD to libvirt using fdgroup,
associate and start on the same connection, and repeat that on every cold start.
This command implements no guest attachment.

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
    require(inventory.get("schema_version") == 2 and inventory.get("target") == "lab"
            and inventory.get("operator") == {"uid": os.geteuid(), "gid": os.getegid()}
            and inventory.get("image_dir") == str(image_dir) and inventory.get("mount") == mount
            and inventory.get("policy") == policy,
            "Inventory does not match this operator, image directory, mount or sizing")
    require(isinstance(inventory.get("mount_anchor"), dict)
            and set(inventory["mount_anchor"]) == set(IDENTITY_KEYS), "Invalid mount root identity")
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
    missing = False
    for entry in inventory["directories"]:
        recorded = entry["identity"]
        require(recorded is None or (not missing and isinstance(recorded, dict)
                and set(recorded) == set(IDENTITY_KEYS)), "Invalid directory identity or creation order")
        missing = missing or recorded is None
    require(not missing or all(disk["phase"] == "planned" for disk in disks),
            "An image cannot be recorded beneath incomplete directories")


def new_inventory(site, policy, proof, operation_id, revision):
    image_dir = site.image_dir
    directories = site.new_directories()
    disks = []
    for role, prefix in ROLE_PREFIX.items():
        allocation = uuid.uuid4()
        disks.append(dict(allocation_id=str(allocation), role=role, serial=prefix + allocation.hex[:16],
                          path=str(image_dir / f"{role}-{allocation}.qcow2"),
                          logical_bytes=policy[f"{role}_bytes"], phase="planned", file_identity=None,
                          intent_operation=operation_id, creation_operation=None))
    return dict(schema_version=2, target="lab", created_at=now(), revision=revision,
                operator=dict(uid=os.geteuid(), gid=os.getegid()), image_dir=str(image_dir), mount=site.mount,
                mount_anchor=site.anchor_identity,
                doctor_proof=proof, policy=policy, directories=directories, disks=disks,
                sizing_basis=dict(initial_app_data_bytes=0,
                                  reason="New standalone app image; no existing guest data is adopted. "
                                         "Default backup allowance equals the complete 32 GiB app capacity. "
                                         "Release/replacement/margin are conservative allowances, not measured usage.",
                                  available_bytes_before=site.available_bytes()))


def observe_disks(inventory, site):
    observations = {}
    for disk in inventory["disks"]:
        if disk["phase"] == "planned":
            site.require_absent_image(disk)
        else:
            with site.image(disk) as descriptor:
                observations[disk["role"]] = inspect_image(disk, descriptor, fresh=disk["phase"] == "initializing")
    return observations


def capacity(inventory, observations, site):
    logical = sum(disk["logical_bytes"] for disk in inventory["disks"])
    allocated = sum(item["allocated_bytes"] for item in observations.values())
    growth = sum(max(0, disk["logical_bytes"] - observations.get(disk["role"], {}).get("allocated_bytes", 0))
                 for disk in inventory["disks"])
    policy = inventory["policy"]
    required = growth + policy["second_release_bytes"] + policy["app_replacement_bytes"] + policy["margin_bytes"]
    available = site.available_bytes()
    return dict(available_bytes=available, disk_allocated_bytes=allocated, disk_logical_bytes=logical,
                remaining_logical_growth_bytes=growth, second_release_bytes=policy["second_release_bytes"],
                app_replacement_bytes=policy["app_replacement_bytes"], margin_bytes=policy["margin_bytes"],
                required_available_bytes=required, surplus_bytes=available - required,
                sufficient=available >= required, physically_reserved=False)


def require_capacity(budget):
    require(budget["sufficient"],
            f"Selected volume has {budget['available_bytes']} available bytes; "
            f"{budget['required_available_bytes']} are needed for remaining growth and allowances")


def create_image(disk, inventory, site, save):
    """Initialize only the file descriptor exclusively created in this invocation."""
    with site.new_image(disk) as descriptor:
        # Capture the created inode, never a pathname that another user can replace.
        disk["file_identity"] = identity(os.fstat(descriptor))
        os.fsync(descriptor)
        os.fsync(site.descriptors[-1])
        disk["creation_operation"] = inventory["last_operation"]
        disk["phase"] = "initializing"
        save()  # Persist ownership before QEMU can write the qcow2 header.
        site.check_image(disk, descriptor)
        command("qemu-img", "create", "-f", "qcow2", "-o", "preallocation=off,lazy_refcounts=off",
                f"/proc/self/fd/{descriptor}", str(disk["logical_bytes"]), descriptors=(descriptor,))
        os.fsync(descriptor)
        site.check_image(disk, descriptor)
        observed = inspect_image(disk, descriptor, fresh=True)
        site.check_image(disk, descriptor)
        return observed


def ensure_disks(args, state):
    """Reusable stage: caller must already hold the homelab operation journal."""
    operation_id, observation = operation_context(state)
    revision = checkout()
    report_path = observation.parent / f"disk-allocation-{uuid.uuid4().hex}.json"
    report = dict(operation_id=operation_id, revision=revision, status="started",
                  inventory=str(state / "disks/inventory.json"), started_at=now())
    write_json(report_path, report)
    try:
        with inspect_configuration(args, state) as (inventory, site, policy, proof):
            if inventory is None:
                inventory = new_inventory(site, policy, proof, operation_id, revision)
                validate_inventory(inventory, site.image_dir, site.mount, policy)
                site.bind(inventory)
            observations = observe_disks(inventory, site)
            report["capacity_before"] = capacity(inventory, observations, site)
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
            site.create_directories(save)
            for disk in inventory["disks"]:
                site.recheck()
                require_capacity(capacity(inventory, observations, site))
                if disk["phase"] == "planned":
                    observed = create_image(disk, inventory, site, save)
                else:
                    with site.image(disk) as descriptor:
                        observed = inspect_image(disk, descriptor, fresh=disk["phase"] == "initializing")
                observations[disk["role"]] = observed
                disk["observation"] = observed
                disk["phase"] = "ready"
                save()
            # Reopen every recorded name through the pinned chain before success.
            for disk in inventory["disks"]:
                with site.image(disk):
                    pass
            report.update(capacity_after=capacity(inventory, observations, site), disks=inventory["disks"],
                          doctor_proof=proof, mount=site.mount, mount_anchor=site.anchor_identity,
                          session_mount_id=site.mount_id)
            require_capacity(report["capacity_after"])
            site.recheck()
            report.update(status="verified", completed_at=now())
            write_json(report_path, report)
            # This stage's observation; a composed caller records its final result afterwards.
            descriptor = os.open(observation, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
            with os.fdopen(descriptor, "w") as stream:
                stream.write(f"Lab disk inventory verified; revision {revision}; "
                             f"inventory {directory / 'inventory.json'}; evidence {report_path}.\n")
                stream.flush()
                os.fsync(stream.fileno())
            site.recheck()
            print(json.dumps(dict(status="verified", inventory=report["inventory"], evidence=str(report_path),
                                  capacity=report["capacity_after"]), indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        report.update(status="needs-reconciliation", error=str(error), stopped_at=now())
        write_json(report_path, report)
        print(f"Private allocation report: {report_path}", file=sys.stderr)
        raise


@contextmanager
def inspect_configuration(args, state):
    inventory = load_inventory(state)
    image_dir, target, policy = configuration(args, inventory)
    mount = mounted(image_dir, target)
    if inventory:
        validate_inventory(inventory, image_dir, mount, policy)
    proof = select_proof(state, image_dir, mount, args.doctor_run,
                         inventory["doctor_proof"] if inventory else None)
    with ImageSite(image_dir, mount) as site:
        if inventory:
            site.bind(inventory)
        else:
            site.new_directories()
        yield inventory, site, policy, proof


def validate_disks(args, state):
    with inspect_configuration(args, state) as (inventory, site, _, proof):
        require(inventory is not None, "No lab disk inventory exists")
        observations = observe_disks(inventory, site)
        budget = capacity(inventory, observations, site)
        complete = all(disk["phase"] == "ready" for disk in inventory["disks"])
        site.recheck()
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
            with inspect_configuration(args, state) as (inventory, site, _, proof):
                revision = checkout()
                image_dir, mount = site.image_dir, site.mount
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
