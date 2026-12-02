"""Open the single authoritative disk inventory without inspecting active images."""

from contextlib import contextmanager
import os
from pathlib import Path
import uuid

from homelab_disk_paths import ImageSite, directory_paths
from homelab_disk_state import IDENTITY_KEYS, canonical, private, read_json, require
from homelab_disk_storage import GIB, mounted, select_proof


ROLE_PREFIX = {"builder": "hbr-", "app": "hap-", "backup": "hbk-"}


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


