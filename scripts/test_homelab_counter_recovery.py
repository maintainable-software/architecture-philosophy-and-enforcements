"""Disk-loss rehearsal guards and replacement allocation."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import uuid

import homelab_counter_recovery_disk as disks
import homelab_counter_vm as machines
from homelab_counter_release import disk
from homelab_counter_recovery import check_seed
from homelab_disk_state import private, write_json
from homelab_qualification_resources import LIBVIRT, PROJECT


class RecoverySourceTests(unittest.TestCase):
    def setUp(self):
        self.identity = {"domain": "original", "disk_serial": "source-disk", "root_uuid": "filesystem",
                         "marker_sha256": "source-marker", "boot_id": "original-boot"}
        revision = "d" * 40
        self.accepted = {"identity": self.identity, "artifact": {"schema": 1, "revision": revision,
                                                                 "system": "system", "fixture": "package"}}
        self.seed = {"revision": revision, "identity": self.identity, "boot_id": "original-boot",
                     "database": {"schema": 1, "jobs": [[10, 1], [21, 0]], "counts": [2, 1]}}
        self.snapshot = {"revision": revision, "disk": disk(self.identity), "boot_id": "original-boot",
                         "system": "system", "package": "package", "database": self.seed["database"]}

    def test_requires_both_original_job_ids_before_outage(self):
        check_seed(self.snapshot, self.seed, self.accepted)
        self.snapshot["database"] = {"schema": 1, "jobs": [[10, 1], [23, 0]], "counts": [2, 1]}
        with self.assertRaisesRegex(RuntimeError, "independently recorded"):
            check_seed(self.snapshot, self.seed, self.accepted)

    def test_refuses_a_snapshot_from_another_disk(self):
        self.snapshot["disk"]["disk_serial"] = "other-disk"
        with self.assertRaisesRegex(RuntimeError, "different boot or disk"):
            check_seed(self.snapshot, self.seed, self.accepted)


@unittest.skipUnless(shutil.which("qemu-img"), "qemu-img required to exercise qcow2 allocation")
class ReplacementDiskTests(unittest.TestCase):
    def test_installs_base_after_blank_readback_and_refuses_a_substituted_replacement(self):
        old_mask = os.umask(0o077)
        self.addCleanup(os.umask, old_mask)
        with tempfile.TemporaryDirectory() as test_dir:
            root = Path(test_dir).resolve()
            persistent, kit, image = root / "persistent", root / "kit", root / "installer"
            kit.mkdir(mode=0o700)
            image.mkdir(mode=0o700)
            sample = root / "fixture.raw"
            sample.write_bytes(b"fixture installation media" + bytes(1024 * 1024))
            subprocess.run(["qemu-img", "convert", "-f", "raw", "-O", "qcow2", sample, image / "nixos.qcow2"],
                           check=True)
            size = json.loads(subprocess.check_output(
                ["qemu-img", "info", "--output=json", image / "nixos.qcow2"]))["virtual-size"]
            source_id = uuid.uuid4()
            original = {"project": PROJECT, "connection": LIBVIRT, "domain": str(source_id),
                        "target": disks.TARGET, "disposable": False, **machines._names(source_id, False, disks.TARGET)}
            owner = disks.replacement_owner(original)
            for name in disks.CREDENTIALS:
                (kit / name).write_text("test-only enrollment")
            write_json(kit / "enrollment.json", {"owner": original, "logical_bytes": size, "image": str(image),
                       "source_disk": {"runner_nixpkgs": "test-installer", "identity": private(sample)},
                       "credential_sha256": {name: hashlib.sha256(b"test-only enrollment").hexdigest()
                                             for name in disks.CREDENTIALS}})
            with patch.object(disks, "capacity"):
                proof = disks.prepare_replacement(persistent, kit, owner)
            self.assertEqual(proof["blank"]["creation_zero_check"], "passed")
            self.assertEqual(proof["serial"], owner["disk_serial"])
            self.assertNotEqual(proof["serial"], original["disk_serial"])
            self.assertEqual(disks.prepare_replacement(persistent, kit, owner), proof)
            destination = persistent / "assets/system.qcow2"
            replacement = root / "another.qcow2"
            shutil.copyfile(destination, replacement)
            replacement.replace(destination)
            with self.assertRaisesRegex(RuntimeError, "identity changed"):
                disks.prepare_replacement(persistent, kit, owner)


class OriginalDiskAttachmentTests(unittest.TestCase):
    def test_refuses_a_second_domain_with_a_backing_store_on_original_disk(self):
        with tempfile.TemporaryDirectory() as test_dir:
            original = Path(test_dir) / "original.qcow2"
            original.touch()
            enrolled = Path(test_dir) / "persistent"
            xml = f"""<domain><devices><disk><source file="/unrelated/overlay.qcow2"/>
                <backingStore><source file="{original}"/></backingStore></disk></devices></domain>"""
            with patch.object(disks, "virsh", side_effect=["other-domain", "<domain/>", xml]):
                with self.assertRaisesRegex(RuntimeError, "backing chain"):
                    disks.require_no_disk_users(original, enrolled, {"domain": "replacement", "disk_serial": "new"})

    def test_refuses_an_inactive_domain_with_a_dangling_original_enrollment_path(self):
        with tempfile.TemporaryDirectory() as test_dir:
            archived = Path(test_dir) / "original.qcow2"
            archived.touch()
            enrolled = Path(test_dir) / "persistent"
            former_path = enrolled / "assets/system.qcow2"
            xml = f'<domain><devices><disk><source file="{former_path}"/></disk></devices></domain>'
            with patch.object(disks, "virsh", side_effect=["other-domain", "<domain/>", xml]):
                with self.assertRaisesRegex(RuntimeError, "enrollment path"):
                    disks.require_no_disk_users(archived, enrolled, {"domain": "replacement", "disk_serial": "new"})
