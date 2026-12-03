"""Durable intent for the lab's own libvirt resources; disk ownership stays in disks/."""

from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import uuid

from homelab_disk_state import REPO, private, read_json, require, write_json
from homelab_disk_storage import command
from homelab_enrollment_store import native_private_site, private_directory
from homelab_install import validate_installation


CONFIG = REPO / "infra/lab/installers.json"
PUBLIC_IDENTITY = REPO / "infra/targets/lab/enrollment/identity.json"


def now():
    return datetime.now(timezone.utc).isoformat()


def checkout():
    git = ("git", "-C", REPO, "-c", "core.fsmonitor=false")
    require(command(*git, "branch", "--show-current").strip() == "nixos-project-setup",
            "Use branch nixos-project-setup")
    require(not command(*git, "status", "--porcelain", "--untracked-files=normal").strip(),
            "Commit the lifecycle candidate before changing the lab")
    return command(*git, "rev-parse", "HEAD").strip()


def configuration():
    config = json.loads(CONFIG.read_text())
    require(set(config) == {"network", "guests"} and set(config["guests"]) == {"builder", "app"},
            "Installer inventory must describe exactly builder and app")
    net = config["network"]
    require(set(net) == {"name", "bridge", "subnet", "gateway", "dns_domain"}, "Invalid network inventory")
    subnet = ipaddress.IPv4Network(net["subnet"])
    require(subnet.is_private and subnet.prefixlen == 24 and net["dns_domain"] == "lab.test"
            and ipaddress.IPv4Address(net["gateway"]) in subnet.hosts(), "Invalid private lab subnet")
    require(re.fullmatch(r"[a-z][a-z0-9-]{0,40}", net["name"])
            and re.fullmatch(r"[a-z][a-z0-9-]{0,14}", net["bridge"]), "Invalid libvirt network/bridge name")
    for role, guest in config["guests"].items():
        require(set(guest) == {"name", "hostname", "ipv4", "memory_mib", "vcpus"}
                and re.fullmatch(r"[a-z][a-z0-9-]{0,40}", guest["name"])
                and guest["hostname"] == role + ".lab.test"
                and ipaddress.IPv4Address(guest["ipv4"]) in subnet.hosts()
                and (guest["vcpus"], guest["memory_mib"]) == ((4, 8192) if role == "builder" else (2, 4096)),
                "Invalid installer role, address or initial resource budget")
    require(len({net["gateway"], *(g["ipv4"] for g in config["guests"].values())}) == 3
            and len({g["name"] for g in config["guests"].values()}) == 2, "Duplicate lab address/name")
    return config


def enrollment(state):
    """Match only public custody records; never load private key bytes."""
    public = PUBLIC_IDENTITY.read_bytes()
    manifest = json.loads(public)
    require(manifest.get("schema_version") == 1 and manifest.get("target") == "lab",
            "Missing public lab enrollment")
    custody = state / "enrollment/lab"
    native_private_site(custody)
    record = read_json(custody / "record.json")
    require(record.get("phase") == "published" and record.get("enrollment_id") == manifest["enrollment_id"]
            and record.get("public_sha256", {}).get("identity.json") == hashlib.sha256(public).hexdigest(),
            "Public enrollment and local custody disagree; reconcile enrollment first")
    key = custody / "keys/operator_ed25519"
    private(custody / "keys", directory=True)
    private(key)  # ssh reads this key later; Python does not read or print it.
    return manifest, key


def load_lab(state):
    directory = state / "lab"
    if not directory.exists() and not directory.is_symlink():
        return None
    native_private_site(directory)
    path = directory / "record.json"
    require(path.exists() and not path.is_symlink(), "Lab state is partial; preserve it and reconcile")
    return read_json(path)


def backup_volume(state, disk):
    allocation = disk["allocation_id"]
    return dict(allocation_id=allocation, serial=disk["serial"], logical_bytes=disk["logical_bytes"],
                source=str(state / "lab" / f"fd-only-{allocation}.qcow2"),
                fdgroup="backup_" + uuid.UUID(allocation).hex)


def validate_lab(record, config, manifest, inventory, state):
    require(record.get("schema_version") == 1 and record.get("target") == "lab"
            and record.get("configuration") == config
            and record.get("enrollment_id") == manifest["enrollment_id"]
            and record.get("operator") == {"uid": os.geteuid(), "gid": os.getegid()},
            "Lab ownership/configuration changed; refuse implicit adoption or reconfiguration")
    require(str(uuid.UUID(record["lab_id"])) == record["lab_id"], "Invalid lab identity")
    emulator = Path(record["emulator"])
    require(emulator.is_absolute() and emulator.is_relative_to("/nix/store")
            and emulator.name == "qemu-system-x86_64", "Invalid pinned QEMU executable")
    require(set(record["guests"]) == {"builder", "app"}, "Unexpected owned domain roles")
    disks = {disk["role"]: disk for disk in inventory["disks"]}
    if record.get("backup_volume") is not None:
        require(record["backup_volume"] == backup_volume(state, disks["backup"])
                and disks["backup"]["phase"] == "ready"
                and record["guests"]["builder"].get("installation", {}).get("phase") == "booted",
                "Backup attachment differs from the owned volume or installed builder")
    identities = [record["network"]["uuid"]]
    macs = [record["network"]["mac"]]
    for role, guest in record["guests"].items():
        allocation = disks[role]["allocation_id"]
        require(guest["allocation_id"] == allocation
                and guest["fdgroup"] == role + "_" + uuid.UUID(allocation).hex
                and guest["source"] == str(state / "lab" / f"fd-only-{allocation}.qcow2")
                and guest["nvram"] == str(state / "lab" / f"{role}-{guest['uuid']}.vars.fd"),
                "Domain disk/mode intent changed; never attach an implicit replacement")
        validate_installation(guest, role, disks[role], record)
        identities.append(guest["uuid"])
        macs.append(guest["mac"])
    require(len(set(identities)) == 3 and all(str(uuid.UUID(item)) == item for item in identities)
            and len(set(macs)) == 3
            and all(re.fullmatch(r"52:54:00:(?:[0-9a-f]{2}:){2}[0-9a-f]{2}", item) for item in macs),
            "Duplicate or invalid libvirt identity")


def new_lab(config, manifest, inventory, state, operation, revision, emulator):
    def mac():
        return "52:54:00:" + ":".join(f"{byte:02x}" for byte in os.urandom(3))

    guests = {}
    for disk in inventory["disks"]:
        role = disk["role"]
        if role == "backup":
            continue
        domain_id = str(uuid.uuid4())
        allocation = disk["allocation_id"]
        guests[role] = dict(uuid=domain_id, mac=mac(), allocation_id=allocation, mode="installer",
                            fdgroup=role + "_" + uuid.UUID(allocation).hex,
                            source=str(state / "lab" / f"fd-only-{allocation}.qcow2"),
                            nvram=str(state / "lab" / f"{role}-{domain_id}.vars.fd"),
                            nvram_identity=None, last_boot=None)
    record = dict(schema_version=1, target="lab", lab_id=str(uuid.uuid4()),
                  operator=dict(uid=os.geteuid(), gid=os.getegid()), enrollment_id=manifest["enrollment_id"],
                  configuration=config, network=dict(uuid=str(uuid.uuid4()), mac=mac()), guests=guests,
                  assets={}, emulator=emulator, created_at=now(), revision=revision, intent_operation=operation)
    validate_lab(record, config, manifest, inventory, state)
    private_directory(state / "lab")
    save_lab(state, record, operation)
    return record


def save_lab(state, record, operation):
    record.update(last_operation=operation, updated_at=now())
    write_json(state / "lab/record.json", record)


def write_observation(path, message):
    private(path)
    descriptor = os.open(path, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "w") as stream:
        stream.write(message + "\n")
        stream.flush()
        os.fsync(stream.fileno())
