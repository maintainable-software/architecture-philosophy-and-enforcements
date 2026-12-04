"""Detach the scenario 4 source and install a standalone replacement from the operator's kit."""

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET

import homelab_counter_vm as machines
from homelab_disk_state import private, read_json, require, same_identity, sync_directory, write_json
from homelab_disk_storage import inspect_image
from homelab_gitlab_target import _check_disk
from homelab_qualification_resources import capacity, owned_domain, virsh
from homelab_release import STORE_PATH


TARGET = "counter-recovery"
CREDENTIALS = ("seed.iso", "operator", "operator.pub", "known_hosts", "fixture.crt")


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def preserve_enrollment(source, kit, owner):
    """The kit uses only workstation-held keys, seed media and a pristine Nix store image."""
    trusted_image = str((source / "runner-image").resolve(strict=True))
    require(STORE_PATH.fullmatch(trusted_image), "Unexpected runner image in enrolled counter")
    assets = source / "assets"
    record = _check_disk(assets)
    image = Path(trusted_image) / "nixos.qcow2"
    info = json.loads(subprocess.check_output(["qemu-img", "info", "-f", "qcow2", "--output=json", image]))
    require(info["format"] == "qcow2" and not info.get("backing-filename"), "Unexpected base image backing path")
    destination = kit / ("enrollment-" + owner["domain"])
    credentials = {}
    for name in CREDENTIALS:
        private(assets / name)
        credentials[name] = hashlib.sha256((assets / name).read_bytes()).hexdigest()
    manifest = {"owner": owner, "image": trusted_image, "logical_bytes": info["virtual-size"],
                "source_disk": record, "credential_sha256": credentials}
    if not destination.exists():
        with tempfile.TemporaryDirectory(dir=kit, prefix=".enrollment-") as staging:
            saved = Path(staging) / "kit"
            saved.mkdir(mode=0o700)
            for name in CREDENTIALS:
                shutil.copyfile(assets / name, saved / name)
            write_json(saved / "enrollment.json", manifest)
            saved.rename(destination)
            sync_directory(kit)
    require(read_json(destination / "enrollment.json") == manifest, "Recovery enrollment changed")
    for name in CREDENTIALS:
        private(destination / name)
        require((destination / name).read_bytes() == (assets / name).read_bytes(),
                f"Recovery kit differs from the enrolled {name}")
    pin_installer(destination, manifest)
    return destination


def pin_installer(kit, manifest):
    image = manifest["image"]
    root = kit / "runner-image"
    require(not os.path.lexists(root) or (root.is_symlink() and str(root.resolve(strict=True)) == image),
            "Recovery kit points to a different Nix store image")
    subprocess.run(["nix-store", "--add-root", str(root), "--realise", image], check=True,
                   stdout=subprocess.DEVNULL)
    require(root.is_symlink() and str(root.resolve(strict=True)) == image, "Kit could not retain the installer image")


def shutdown_and_archive(source, archive, manifest, report, replacement):
    owner = manifest["owner"]
    if not archive.exists():
        require(machines._owner(source, target=TARGET) == owner, "Refusing to detach another enrollment")
        _check_disk(source / "assets")
        require_no_disk_users(source / "assets/system.qcow2", source, replacement, ignore=owner["domain"])
        if owned_domain(source, owner):
            domain = owner["domain"]
            saved = report / "original-domain.xml"
            if not saved.exists():
                saved.write_text(virsh("dumpxml", "--inactive", domain))
            state = virsh("domstate", domain).strip()
            require(state in ("running", "in shutdown", "shut off"), "Unexpected source VM state")
            if state == "running":
                virsh("shutdown", domain)
            deadline = time.monotonic() + 120
            while virsh("domstate", domain).strip() != "shut off":
                require(time.monotonic() < deadline, "Source has not shut down")
                time.sleep(1)
            require(owned_domain(source, owner), "Source disk mapping changed at shutdown")
            virsh("undefine", domain)
        require((report / "original-domain.xml").is_file(), "Missing original domain definition")
        require_no_disk_users(source / "assets/system.qcow2", source, replacement)
        source.rename(archive)
        sync_directory(source.parent)
        sync_directory(archive.parent)
    verify_detached(archive, manifest, source, replacement)


def require_no_disk_users(original, enrollment, replacement, *, ignore=None):
    canonical = enrollment / "assets/system.qcow2"
    for domain in virsh("--readonly", "list", "--all", "--uuid").split():
        if domain == ignore:
            continue
        for arguments in (("dumpxml", domain), ("dumpxml", "--inactive", domain)):
            xml = ET.fromstring(virsh("--readonly", *arguments))
            for drive in xml.findall("devices/disk"):
                for node in drive.iter("source"):
                    name = node.get("file")
                    if not name:
                        continue
                    path = Path(name)
                    require(path.resolve() != original and not (path.exists() and path.samefile(original)),
                            "Original disk is still referenced by a libvirt disk or backing chain")
                    if path.resolve() == canonical:
                        require(domain == replacement["domain"] and drive.findtext("serial") == replacement["disk_serial"]
                                and node is drive.find("source") and path.is_file(),
                                "Another domain or backing chain references the original enrollment path")


def verify_detached(archive, manifest, enrollment, replacement):
    original = archive / "assets/system.qcow2"
    same_identity(original, manifest["source_disk"]["identity"])
    domain_ids = virsh("--readonly", "list", "--all", "--uuid").split()
    require(manifest["owner"]["domain"] not in domain_ids, "Original domain is still present")
    require_no_disk_users(original, enrollment, replacement)


def prepare_replacement(persistent, kit, owner):
    """Publish only a fully imaged allocation. Retries never format an existing enrollment."""
    manifest = read_json(kit / "enrollment.json")
    if not persistent.exists():
        capacity(persistent.parent)
        with tempfile.TemporaryDirectory(dir=persistent.parent, prefix=".counter-recovery-") as staging:
            target = Path(staging) / "persistent"
            target.mkdir(mode=0o700)
            assets = target / "assets"
            assets.mkdir(mode=0o700)
            disk = assets / "system.qcow2"
            size = manifest["logical_bytes"]
            subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", disk, str(size)], check=True)
            file_identity = private(disk)
            require(file_identity != manifest["source_disk"]["identity"], "Replacement reuses the source inode")
            with disk.open("rb") as stream:
                blank = inspect_image({"path": str(disk), "file_identity": file_identity,
                                       "logical_bytes": size}, stream.fileno(), fresh=True)
            image = Path(manifest["image"]) / "nixos.qcow2"
            subprocess.run(["qemu-img", "convert", "-n", "-c", "-f", "qcow2", "-O", "qcow2", image, disk],
                           check=True)
            subprocess.run(["qemu-img", "compare", "-q", "-f", "qcow2", "-F", "qcow2", image, disk], check=True)
            same_identity(disk, file_identity)
            for name in CREDENTIALS:
                private(kit / name)
                shutil.copyfile(kit / name, assets / name)
                checksum = hashlib.sha256((assets / name).read_bytes()).hexdigest()
                require(checksum == manifest["credential_sha256"][name], f"Recovery kit {name} has changed")
            (target / "runner-image").symlink_to(manifest["image"])
            write_json(assets / "disk.json", {"identity": file_identity,
                       "runner_nixpkgs": manifest["source_disk"]["runner_nixpkgs"]})
            write_json(target / "blank-disk.json", {"blank": blank, "identity": file_identity,
                       "serial": owner["disk_serial"], "image_compared": manifest["image"], "verified_at": now()})
            write_json(target / "owner.json", owner)
            target.rename(persistent)
            sync_directory(persistent.parent)
    require(machines._owner(persistent, target=TARGET) == owner, "Replacement owner differs from recovery intent")
    proof = read_json(persistent / "blank-disk.json")
    require(_check_disk(persistent / "assets")["identity"] == proof["identity"]
            and proof["blank"]["creation_zero_check"] == "passed" and proof["serial"] == owner["disk_serial"],
            "Replacement blank-disk proof is missing or belongs to another disk")
    return proof


def replacement_owner(original):
    domain = uuid.uuid4()
    # Only one VM uses the enrollment credentials and forwarded ports at a time.
    return {**original, "domain": str(domain), **machines._names(domain, False, TARGET)}
