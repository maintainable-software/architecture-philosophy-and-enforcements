"""Private replacement allocation and verified libvirt disk handoff for M6."""

from copy import deepcopy
from datetime import datetime
import hashlib
import os
from pathlib import Path
import stat
from types import SimpleNamespace
import uuid

from homelab_bootstrap import resource_observation, start_installed
from homelab_disk_inventory import ROLE_PREFIX
from homelab_disk_state import RUN_ID, identity, private, read_json, require, write_json
from homelab_disk_storage import command, inspect_image
from homelab_domain import domain_xml, lookup_domain, stop_gracefully, verify_domain
from homelab_enrollment_store import exists, private_directory
from homelab_fd import observe_descriptor_disk, start_from_descriptor
from homelab_install import validate_installation
from homelab_lab_assets import check_gcroot, ensure_nvram
from homelab_lab_state import now


DISK_ARGUMENTS = SimpleNamespace(image_dir=None, image_mount=None, doctor_run=None,
                                 backup_gib=None, second_release_gib=None, margin_gib=None)
PHASES = ("planned", "prepared", "original-stopping", "original-offline",
          "replacement-selected", "replacement-installed", "restore-stage-pending", "restore-staged",
          "release-pending", "replacement-serving", "replacement-rebooting",
          "replacement-ready", "handback-stopping", "handback-offline",
          "original-selected", "handed-back")


def current(state):
    directory = state / "recovery-drill/lab"
    path = directory / "current.json"
    if not exists(path):
        return None, None
    private(directory, directory=True)
    pointer = read_json(path)
    drill_id = pointer.get("drill_id", "")
    require(set(pointer) == {"drill_id"} and RUN_ID.fullmatch(drill_id),
            "Invalid active recovery drill pointer")
    directory = directory / drill_id
    private(directory, directory=True)
    record = read_json(directory / "record.json")
    require(record.get("schema_version") == 1 and record.get("target") == "lab"
            and record.get("drill_id") == drill_id and record.get("phase") in PHASES,
            "Invalid active recovery drill record")
    return directory, record


def create(state, operation, lab, inventory):
    root = state / "recovery-drill/lab"
    private_directory(root.parent)
    private_directory(root)
    directory = root / operation
    require(not exists(directory), "Recovery drill directory already exists")
    private_directory(directory)
    allocation = uuid.uuid4()
    disk = dict(role="app", allocation_id=str(allocation), serial=ROLE_PREFIX["app"] + allocation.hex[:16],
                path=str(Path(inventory["image_dir"]) / f"app-recovery-{allocation}.qcow2"),
                logical_bytes=inventory["policy"]["app_replacement_bytes"], phase="planned", file_identity=None)
    original = lab["guests"]["app"]
    guest = dict(uuid=original["uuid"], mac=original["mac"], allocation_id=disk["allocation_id"],
                 fdgroup="app_" + allocation.hex, mode="installer",
                 source=str(directory / f"fd-only-{allocation}.qcow2"), nvram=str(directory / "replacement.vars.fd"),
                 nvram_identity=None, last_boot=None)
    record = dict(schema_version=1, target="lab", drill_id=operation, phase="planned", created_at=now(),
                  lab_id=lab["lab_id"], enrollment_id=lab["enrollment_id"],
                  original_allocation_id=original["allocation_id"], replacement_disk=disk, replacement_guest=guest)
    write_json(directory / "record.json", record)
    write_json(root / "current.json", dict(drill_id=operation))
    return directory, record


def image_observation(descriptor):
    info = os.fstat(descriptor)
    return dict(identity=identity(info), file_bytes=info.st_size, allocated_bytes=info.st_blocks * 512,
                mtime_ns=info.st_mtime_ns, ctime_ns=info.st_ctime_ns)


def file_digest(path):
    before = private(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        require(identity(os.fstat(stream.fileno())) == before, "Preserved file changed during open")
        return hashlib.file_digest(stream, "sha256").hexdigest()


class DiskHandoff:
    """Bind the original and the replacement on the same attested image site."""

    def __init__(self, conn, site, inventory, lab, directory, record, save):
        self.conn = conn
        self.site = site
        self.inventory = inventory
        self.lab = lab
        self.directory = directory
        self.record = record
        self.save = save
        self.original = next(disk for disk in inventory["disks"] if disk["role"] == "app")
        self.dac = inventory["doctor_proof"]["qemu_dac"]
        self.disk = record["replacement_disk"]
        self.guest = record["replacement_guest"]
        self.replacement = deepcopy(lab)
        self.replacement["guests"]["app"] = self.guest
        self.validate()

    def validate(self):
        record, guest, disk = self.record, self.guest, self.disk
        original = self.lab["guests"]["app"]
        allocation = uuid.UUID(disk["allocation_id"])
        require(record["lab_id"] == self.lab["lab_id"]
                and record["enrollment_id"] == self.lab["enrollment_id"]
                and record["original_allocation_id"] == self.original["allocation_id"]
                and (original.get("installation") or {}).get("phase") == "booted",
                "Recovery does not match the enrolled installed app")
        require(str(allocation) == disk["allocation_id"] and allocation.version == 4
                and disk["role"] == "app" and disk["serial"] == ROLE_PREFIX["app"] + allocation.hex[:16]
                and disk["path"] == str(self.site.image_dir / f"app-recovery-{allocation}.qcow2")
                and disk["logical_bytes"] == self.inventory["policy"]["app_replacement_bytes"]
                and disk["phase"] in ("planned", "initializing", "ready")
                and all(disk[field] != enrolled[field] for enrolled in self.inventory["disks"]
                        for field in ("path", "serial", "allocation_id")),
                "Replacement allocation differs from its owned recovery layout")
        require((disk["phase"] == "planned" and disk["file_identity"] is None)
                or (disk["phase"] != "planned" and disk["file_identity"]["kind"] == stat.S_IFREG
                    and all(disk["file_identity"] != enrolled["file_identity"] for enrolled in self.inventory["disks"])),
                "Replacement inode is missing or aliases an enrolled disk")
        require((guest["uuid"], guest["mac"]) == (original["uuid"], original["mac"])
                and guest["allocation_id"] == disk["allocation_id"]
                and guest["fdgroup"] == "app_" + allocation.hex
                and guest["source"] == str(self.directory / f"fd-only-{allocation}.qcow2")
                and guest["nvram"] == str(self.directory / "replacement.vars.fd")
                and (guest["nvram_identity"] is None or guest["nvram_identity"] != original["nvram_identity"]),
                "Replacement domain, disk source or NVRAM is invalid")
        validate_installation(guest, "app", disk, self.replacement)

    def verify_assets(self):
        for name in ("firmware", "installer"):
            asset = self.lab["assets"][name]
            require(check_gcroot(Path(asset["gcroot"]), asset["output"], recorded=True)
                    and Path(asset["file"]).is_file(), "Enrolled installer or firmware is missing")

    def prepare(self):
        require(self.record["phase"] in ("planned", "prepared"), "Recovery has already selected a replacement")
        domain = lookup_domain(self.conn, self.lab, "app", self.original, self.dac)
        require(domain is not None, "Original enrolled app definition is missing")
        self.verify_assets()
        self.record["capacity_at_preparation"] = resource_observation(self.inventory, self.site)
        self.save()
        if self.disk["phase"] == "planned":
            with self.site.new_image(self.disk) as descriptor:
                self.disk.update(phase="initializing", file_identity=identity(os.fstat(descriptor)))
                os.fsync(descriptor)
                os.fsync(self.site.descriptors[-1])
                self.save()
                self.site.check_image(self.disk, descriptor)
                command("qemu-img", "create", "-f", "qcow2", "-o", "preallocation=off,lazy_refcounts=off",
                        f"/proc/self/fd/{descriptor}", str(self.disk["logical_bytes"]), descriptors=(descriptor,))
                os.fsync(descriptor)
        with self.site.image(self.disk) as descriptor:
            self.record["blank_image"] = inspect_image(self.disk, descriptor, fresh=True)
        self.disk["phase"] = "ready"
        self.save()
        ensure_nvram(self.guest, self.replacement, self.save)
        self.record["phase"] = "prepared"
        self.save()

    def domain(self):
        """Classify the single persistent definition by its verified disk/profile."""
        info = self.lab["configuration"]["guests"]["app"]
        domains = self.conn.listAllDomains(0)
        matches = [domain for domain in domains
                   if domain.name() == info["name"] or domain.UUIDString() == self.guest["uuid"]]
        require(len(matches) == 1, "Enrolled app definition is missing or collides with another domain")
        domain = matches[0]
        expected = self.record.get("original_xml")
        xml = domain.XMLDesc(2)
        original = expected is None or xml == expected
        if original:
            verify_domain(domain, self.lab, "app", self.original, self.dac)
        else:
            verify_domain(domain, self.replacement, "app", self.disk, self.dac)
        # A second attachment under another name cannot share a preserved
        # image or present the same root serial, even if inactive.
        reservations = (self.original["path"], self.original["serial"], self.disk["path"], self.disk["serial"],
                        self.guest["fdgroup"], self.lab["guests"]["app"]["fdgroup"])
        for peer in domains:
            if peer.UUIDString() == domain.UUIDString():
                continue
            flags = (0, 2) if peer.isActive() and peer.isPersistent() else (0,)
            for flag in flags:
                require(not any(item in peer.XMLDesc(flag) for item in reservations),
                        "An unrelated domain references one of the recovery allocations")
        return domain, original

    def original_offline_proof(self):
        with self.site.image(self.original) as descriptor:
            check = inspect_image(self.original, descriptor)
            before = image_observation(descriptor)
            with os.fdopen(os.dup(descriptor), "rb") as stream:
                sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
            require(image_observation(descriptor) == before, "Original image changed during offline digest")
        return dict(image=before, sha256=sha256, qcow2=check,
                    nvram_sha256=file_digest(Path(self.lab["guests"]["app"]["nvram"])))

    def assert_original_detached(self, *, full=False):
        expected = self.record["original_offline"]
        with self.site.image(self.original) as descriptor:
            require(image_observation(descriptor) == expected["image"], "Preserved offline original disk changed")
        require(file_digest(Path(self.lab["guests"]["app"]["nvram"])) == expected["nvram_sha256"],
                "Preserved original NVRAM changed")
        if full:
            require(self.original_offline_proof() == expected, "Preserved original disk bytes changed")

    def stop_original(self):
        domain, original = self.domain()
        require(original and self.record["phase"] == "original-stopping", "Original shutdown lacks durable intent")

        def verify():
            require(verify_domain(domain, self.lab, "app", self.original, self.dac) == "installed"
                    and domain.XMLDesc(2) == self.record["original_xml"], "Original domain definition changed")
            if domain.isActive():
                require(observe_descriptor_disk(domain, self.original) == self.record["original_live_disk"],
                        "Original live disk graph changed before shutdown")

        stop_gracefully(domain, verify)
        require(tuple(domain.state(0)) == (5, 1), "Original disk requires proof of a normal shutdown")
        if "original_shutdown_observed_at" not in self.record:
            observed = now()
            snapshot = self.record["restore"]["acceptance"]["created_at"]
            self.record.update(original_shutdown_observed_at=observed, snapshot_age_seconds=(
                datetime.fromisoformat(observed) - datetime.fromisoformat(snapshot)).total_seconds())
            self.save()
        self.record["original_offline"] = self.original_offline_proof()
        self.record["phase"] = "original-offline"
        self.save()

    def replacement_domain(self):
        domain, original = self.domain()
        require(self.record["phase"] == "replacement-selected", "Replacement startup lacks durable selection")
        self.assert_original_detached()
        if original:
            require(not domain.isActive(), "Original guest is still running")
            self.record["capacity_at_replacement_start"] = resource_observation(
                self.inventory, self.site, starting_mib=self.lab["configuration"]["guests"]["app"]["memory_mib"])
            self.save()
            domain = self.conn.defineXML(domain_xml(self.replacement, "app", self.disk, self.dac))
            require(domain is not None, "Could not switch the inactive definition to the replacement")
        verify_domain(domain, self.replacement, "app", self.disk, self.dac)
        if not domain.isActive() and self.guest.get("installation") is None:
            require(self.guest["mode"] == "installer", "Blank replacement requires the installer profile")
            with self.site.image(self.disk, writable=True) as descriptor:
                self.record["blank_before_start"] = inspect_image(self.disk, descriptor, fresh=True)
                self.save()
                start_from_descriptor(domain, self.guest, self.disk, descriptor,
                                      lambda: self.site.check_image(self.disk, descriptor))
        verify_domain(domain, self.replacement, "app", self.disk, self.dac)
        return domain

    def record_live(self, domain, name):
        require(domain.isActive() and domain.state(0)[0] in (1, 2), "Replacement guest is not running normally")
        verify_domain(domain, self.replacement, "app", self.disk, self.dac)
        self.assert_original_detached()
        previous = self.record.get(name)
        proof = observe_descriptor_disk(domain, self.disk)
        if previous is not None:
            require(proof == previous, f"Live replacement disk graph changed at {name}")
        self.record[name] = proof
        with self.site.image(self.disk) as descriptor:
            self.record.setdefault("replacement_resources", {})[name] = dict(
                image=image_observation(descriptor), disk_available_bytes=self.site.available_bytes(),
                app_memory_kib=domain.info()[1], app_vcpus=domain.info()[3],
                memory_available_kib=int(next(line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines()
                                              if line.startswith("MemAvailable:"))))
        self.save()

    def stop_replacement(self, domain):
        def verify():
            verify_domain(domain, self.replacement, "app", self.disk, self.dac)
            self.assert_original_detached()
            if domain.isActive():
                observe_descriptor_disk(domain, self.disk)

        stop_gracefully(domain, verify)
        require(tuple(domain.state(0)) == (5, 1), "Replacement did not stop gracefully")
        with self.site.image(self.disk) as descriptor:
            return image_observation(descriptor)

    def return_original_definition(self, domain):
        self.assert_original_detached(full=True)
        require(not domain.isActive() and self.record["phase"] == "handback-offline",
                "Original reattachment requires durable handback and a shutoff replacement")
        restored = self.conn.defineXML(self.record["original_xml"])
        require(restored is not None and not restored.isActive()
                and restored.XMLDesc(2) == self.record["original_xml"],
                "The original inactive definition was not restored exactly")
        verify_domain(restored, self.lab, "app", self.original, self.dac)
        self.record["phase"] = "original-selected"
        self.save()
        return restored

    def restart_original(self, domain):
        require(self.record["phase"] == "original-selected", "Original startup lacks durable handback intent")
        require(domain.XMLDesc(2) == self.record["original_xml"], "Original inactive definition changed during handback")
        if not domain.isActive():
            self.assert_original_detached()
        return start_installed(domain, self.lab, "app", self.original, self.site, self.dac)
