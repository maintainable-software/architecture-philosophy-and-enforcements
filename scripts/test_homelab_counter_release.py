"""Counter-specific admission, continuity and interrupted promotion regression tests."""

import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest

from homelab_counter_release import CounterRelease, SELECTOR, TARGET, directory
from homelab_disk_state import read_json, write_json
from homelab_release import target_lock


SYSTEM = "/nix/store/" + "a" * 32 + "-system-"
FIXTURE = "/nix/store/" + "b" * 32 + "-counter-"
HASH = "sha256-" + "A" * 43 + "="


class Artifacts:
    def __init__(self):
        self.versions = {}

    def build(self, repository, revision, root):
        schema = self.versions[revision]
        return dict(system=SYSTEM + str(schema), fixture=FIXTURE + str(schema), revision=revision, schema=schema,
                    system_nar_hash=HASH, fixture_nar_hash=HASH, workload=TARGET)

    def verify(self, artifact, root):
        if artifact["fixture"] != FIXTURE + str(self.versions[artifact["revision"]]):
            raise RuntimeError("Unexpected package")

    def transfer(self, guest, artifact):
        pass

    def run_suite(self, repository, revision, guest):
        return {"revision": revision}


class Machines:
    def __init__(self):
        self.vms = {}

    def ensure(self, directory, run, *, disposable=False):
        directory.mkdir(mode=0o700, exist_ok=True)
        return self.vms.setdefault(directory, {"disk_serial": directory.name, "boot": 0, "system": SYSTEM + "0", "jobs": []})

    def connect(self, directory, run):
        return self.vms[directory]

    def identity(self, guest):
        return dict(domain="counter-guest", disk_serial=guest["disk_serial"], root_uuid="filesystem",
                    marker_sha256="marker", boot_id=str(guest["boot"]), system=guest["system"],
                    profile=guest.get("profile", guest["system"]), booted=guest["system"])

    def cleanup(self, directory):
        self.vms.pop(directory, None)
        return {"guest_absent": True, "disk_absent": True}


class Workload:
    def __init__(self):
        self.interrupt = False
        self.interrupt_before_reboot = False
        self.switches = 0

    def require_boot_idle(self, guest):
        pass

    def activate(self, guest, artifact):
        guest["profile"] = artifact["system"]
        if self.interrupt_before_reboot:
            raise RuntimeError("Interrupted after profile change")
        self.switches += 1
        guest["boot"] += 1
        guest["system"] = artifact["system"]
        guest["worker"] = True
        if self.interrupt:
            guest["worker"] = False
            raise RuntimeError("Lost worker during activation")

    def observe(self, guest, artifact, schema, expected_jobs=None):
        if not guest.get("worker") or guest["system"] != artifact["system"]:
            raise RuntimeError("Incomplete activation")
        jobs = guest["jobs"]
        if expected_jobs is not None and jobs != expected_jobs:
            raise RuntimeError("Unexpected counter rows")
        return {"database": {"counts": [len(jobs), len(jobs)], "jobs": jobs, "schema": schema}}

    def seed(self, guest, artifact):
        guest["jobs"] = [[72, 1]]
        return self.observe(guest, artifact, 1)

    def snapshot(self, guest, artifact, expected_jobs, destination, *, staged_system=None):
        destination.write_bytes(b"known original job")
        return {"path": str(destination), "sha256": hashlib.sha256(destination.read_bytes()).hexdigest()}


class CounterReleaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.run = directory(self.root / "operation")
        self.repo = self.root / "source.git"
        self.checkout = self.root / "work"
        self.git("init", "--bare", "-qb", "main", str(self.repo))
        self.git("init", "-qb", "main", str(self.checkout))
        self.git("-C", self.checkout, "config", "user.name", "Operator")
        self.git("-C", self.checkout, "config", "user.email", "operator@test.local")
        (self.checkout / "flake.lock").write_text("locked")
        self.commit("chore: begin governed history")
        self.artifacts = Artifacts()
        self.machines = Machines()
        self.workload = Workload()
        self.ctl = CounterRelease(self.root, self.artifacts, self.machines, self.workload)
        # Registration has already created the target state directory and lock.
        with target_lock(self.root, TARGET):
            pass

    def git(self, *args):
        return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL, text=True).strip()

    def commit(self, subject):
        self.git("-C", self.checkout, "add", ".")
        self.git("-C", self.checkout, "commit", "-qm", subject)
        self.git("-C", self.checkout, "push", "-q", self.repo, "main")
        return self.git("-C", self.checkout, "rev-parse", "HEAD")

    def release(self, schema):
        selector = self.checkout / SELECTOR
        selector.parent.mkdir(parents=True, exist_ok=True)
        selector.write_text(f"{schema}\n")
        revision = self.commit(f"feat: select counter v{schema}")
        self.artifacts.versions[revision] = schema
        self.ctl.qualify(revision, f"qualified-{schema}")
        return revision

    def accept_baseline(self):
        baseline = self.release(1)
        self.ctl.promote(baseline, "qualified-1", directory(self.run / "v1"))
        return baseline

    def test_promotes_original_disk_with_one_job_after_verified_cleanup(self):
        self.accept_baseline()
        revision = self.release(2)
        result = self.ctl.promote(revision, "qualified-2", directory(self.run / "v2"))
        accepted = read_json(Path(result["evidence"]))
        self.assertEqual(accepted["observed"]["database"], {"schema": 2, "counts": [1, 1], "jobs": [[72, 1]]})
        self.assertEqual(accepted["before"]["disk_serial"], accepted["identity"]["disk_serial"])
        self.assertEqual(Path(accepted["snapshot"]["path"]).read_bytes(), b"known original job")
        report = read_json(self.ctl.job("qualified-2") / "report.json")
        self.assertTrue(report["teardown"]["disk_absent"])
        self.assertEqual(report["checks"]["upgrade"]["evidence"]["observed"]["database"]["jobs"], [[72, 1]])
        self.assertEqual(self.git("-C", self.repo, "rev-parse", accepted["tag"]), revision)

    def test_incomplete_worker_holds_old_acceptance_until_same_boot_recovers(self):
        baseline = self.accept_baseline()
        revision = self.release(2)
        self.workload.interrupt = True
        with self.assertRaisesRegex(RuntimeError, "Lost worker"):
            self.ctl.promote(revision, "qualified-2", directory(self.run / "v2"))
        self.assertEqual(self.ctl.state()["accepted"]["artifact"]["revision"], baseline)
        with self.assertRaisesRegex(RuntimeError, "Incomplete activation"):
            self.ctl.continue_release(self.ctl.state(), directory(self.run / "unhealthy"))
        switches = self.workload.switches
        self.machines.vms[self.ctl.persistent]["worker"] = True
        result = self.ctl.continue_release(self.ctl.state(), directory(self.run / "reconcile"))
        self.assertEqual(result["revision"], revision)
        self.assertEqual(switches, self.workload.switches)
        self.assertIsNone(self.ctl.state()["hold"])

    def test_explicit_reconcile_resumes_a_staged_profile_on_the_original_boot(self):
        baseline = self.accept_baseline()
        revision = self.release(2)
        self.workload.interrupt_before_reboot = True
        with self.assertRaisesRegex(RuntimeError, "Interrupted after profile"):
            self.ctl.promote(revision, "qualified-2", directory(self.run / "v2"))
        self.workload.interrupt_before_reboot = False
        with self.assertRaisesRegex(RuntimeError, "exact candidate boot"):
            self.ctl.promote(revision, "qualified-2", directory(self.run / "retry"))
        self.assertEqual(self.ctl.state()["accepted"]["artifact"]["revision"], baseline)
        self.ctl.continue_release(self.ctl.state(), directory(self.run / "reconcile"), resume_original=True)
        self.assertEqual(self.ctl.state()["accepted"]["artifact"]["revision"], revision)
        self.assertIsNone(self.ctl.state()["hold"])

    def test_exception_cleaning_second_vm_keeps_report_failed(self):
        self.accept_baseline()
        cleanup = self.machines.cleanup

        def cleanup_except_upgrade(directory):
            if directory.name == "upgrade":
                raise RuntimeError("Upgrade disk removal unconfirmed")
            return cleanup(directory)

        self.machines.cleanup = cleanup_except_upgrade
        with self.assertRaisesRegex(RuntimeError, "disk removal unconfirmed"):
            self.release(2)
        report = read_json(self.ctl.job("qualified-2") / "report.json")
        self.assertFalse(report["teardown"]["disk_absent"])
        self.assertEqual(report["status"], "failed")

    def test_failed_cleanup_evidence_blocks_admission_before_tag_or_cutover(self):
        baseline = self.accept_baseline()
        revision = self.release(2)
        report = self.ctl.job("qualified-2") / "report.json"
        modified = read_json(report)
        modified["teardown"]["disk_absent"] = False
        write_json(report, modified)
        switches = self.workload.switches
        with self.assertRaisesRegex(RuntimeError, "confirmed guest and disk teardown"):
            self.ctl.promote(revision, "qualified-2", directory(self.run / "v2"))
        self.assertEqual(switches, self.workload.switches)
        self.assertEqual(self.ctl.state()["accepted"]["artifact"]["revision"], baseline)
        self.assertEqual(self.git("-C", self.repo, "tag", "--list", f"release/counter/{revision}"), "")


if __name__ == "__main__":
    unittest.main()
