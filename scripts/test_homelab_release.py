"""Release decisions against pushed Git refs, private reports and a simulated target."""

import base64
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from homelab_disk_state import read_json, write_json
from homelab_qualification_report import Report, read_report
from homelab_release import ReleaseController
from homelab_release_git import ReleaseError
from homelab_release_lab import ROOT, RUNTIME_SOURCES, verify_runtime_sources


QUALIFICATION = runpy.run_path(str(Path(__file__).with_name("homelab-qualification.py")))
RELEASE_CLI = runpy.run_path(str(Path(__file__).with_name("homelab-release.py")))
REMOVED = {"guest_absent": True, "disk_absent": True}
FIXTURE_NAR = "sha256-" + base64.b64encode(bytes(32)).decode()
SYSTEM_NAR = "sha256-" + base64.b64encode(bytes([1]) * 32).decode()


def flake_lock(pin):
    return json.dumps({
        "root": "root",
        "nodes": {
            "root": {"inputs": {"nixpkgs": "nixpkgs"}},
            "nixpkgs": {"locked": {
                "type": "github", "owner": "NixOS", "repo": "nixpkgs", "rev": pin * 40, "narHash": FIXTURE_NAR,
            }},
        },
    }) + "\n"


def store_key(revision):
    return revision[:32].replace("e", "g")


def artifacts(revision, workload, system="nixos-system-app"):
    return {
        "target": "lab", "revision": revision, "workload": workload,
        "fixture": f"/nix/store/{store_key(revision)}-fixture-{workload}", "fixture_nar_hash": FIXTURE_NAR,
        "system": f"/nix/store/{store_key(revision)}-{system}", "system_nar_hash": SYSTEM_NAR,
    }


class RunnerInterrupted(BaseException):
    """Simulate loss of the controller before it can record the next transition."""


class FakeLab:
    def __init__(self, installed, tags):
        self.tags = tags
        self.calls = []
        self.preparation_tags = []
        self.verification_tags = []
        self.activation_tags = []
        self.hashes = {}
        self.boot = 0
        self.after_prepare = None
        self.interrupt_activation = False
        self.failed_smoke = None
        self.compatible_state = True
        self.retain(installed)
        self.running = installed

    def retain(self, manifest):
        for role in ("system", "fixture"):
            self.hashes[manifest[role]] = manifest[role + "_nar_hash"]

    def prepare(self, report, run):
        revision = report["inputs"]["candidate"]
        workload = report["inputs"]["target_inputs"]["candidate_workload"]
        manifest = artifacts(revision, workload)
        self.calls.append(("prepare", revision))
        self.preparation_tags.append(self.tags())
        self.retain(manifest)
        if self.after_prepare:
            self.after_prepare(manifest)
        return manifest

    def verify(self, manifest, run):
        self.calls.append(("verify", manifest["revision"]))
        self.verification_tags.append(self.tags())
        for role in ("system", "fixture"):
            if self.hashes.get(manifest[role]) != manifest[role + "_nar_hash"]:
                raise ReleaseError(f"Retained {role} NAR changed")

    def observe(self):
        revision = self.running["revision"]
        system = self.running["system"]
        self.calls.append(("observe", revision))
        return dict(revision=revision, system=system, profile=system, booted=system, boot_id=f"boot-{self.boot}")

    def activate(self, manifest, run):
        self.calls.append(("activate", manifest["revision"]))
        self.activation_tags.append(self.tags())
        self.running = manifest
        self.boot += 1
        if self.interrupt_activation:
            raise RunnerInterrupted()

    def smoke(self, manifest, observation, run):
        self.calls.append(("smoke", manifest["revision"]))
        if manifest["revision"] == self.failed_smoke:
            raise ReleaseError("Simulated production smoke failure")
        return {"revision": observation["revision"], "boot_id": observation["boot_id"]}

    def compatible(self, manifest, observation, run):
        self.calls.append(("compatible", manifest["revision"]))
        return self.compatible_state


class ReleasePolicyTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.origin = root / "fixture.git"
        self.checkout = root / "fixture"
        self.state = root / "state"
        self.state.mkdir(mode=0o700)
        self.qualifications = self.state / "qualifications"
        self.git(root, "init", "--bare", "--initial-branch=main", str(self.origin))
        self.git(root, "init", "--initial-branch=main", str(self.checkout))
        self.git(self.checkout, "remote", "add", "origin", str(self.origin))
        self.baseline = self.commit("chore: begin governed history", {
            "README.md": "# Fixture\n", "flake.lock": flake_lock("a"), "package-lock.json": "{}\n",
            "infra/tests/http-fixture-check.sh": "exit 0\n",
            "infra/tests/headless-fixture-check.sh": "exit 0\n",
        })
        self.push()
        installed = artifacts(self.baseline, "http")
        self.lab = FakeLab(installed, self.tags)
        self.controller = self.new_controller()
        installed.update(
            locks={"candidate_flake_lock_sha256": hashlib.sha256(flake_lock("a").encode()).hexdigest()},
            evidence={"observed": "simulated initial target"},
        )
        self.assertEqual(self.controller.initialize(self.baseline, installed)["status"], "adopted")
        self.lab.calls.clear()
        self.lab.verification_tags.clear()

    def new_controller(self):
        return ReleaseController(self.state, self.origin, "lab", self.lab, self.expected_inputs)

    def test_qualification_cannot_fall_back_to_a_fresh_install_after_acceptance(self):
        self.controller.verify_qualification_baseline()
        write_json(self.qualifications / "baseline.json", {"target": "lab", "revision": None})
        with self.assertRaisesRegex(ReleaseError, "differs from accepted release history"):
            self.controller.verify_qualification_baseline()

    def expected_inputs(self, revision, _workload):
        return QUALIFICATION["check_inputs"](self.qualifications, self.origin, "lab", revision)

    def git(self, directory, *arguments):
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        environment.update(
            GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0",
            GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z",
            GIT_ALLOW_PROTOCOL="file",
        )
        return subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture",
             "-c", "user.email=fixture@example.invalid", "-C", str(directory), *arguments],
            check=True, capture_output=True, text=True, env=environment, timeout=30,
        ).stdout.strip()

    def commit(self, subject, changes=None):
        for name, content in (changes or {}).items():
            path = self.checkout / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        self.git(self.checkout, "add", "--all")
        self.git(self.checkout, "commit", "--allow-empty", "-m", subject)
        return self.git(self.checkout, "rev-parse", "HEAD")

    def push(self):
        self.git(self.checkout, "push", "origin", "HEAD:refs/heads/main")

    def main(self):
        return self.git(self.origin, "rev-parse", "refs/heads/main")

    def tags(self):
        refs = self.git(self.origin, "for-each-ref", "--format=%(refname:strip=2) %(objectname)", "refs/tags")
        return dict(line.split() for line in refs.splitlines())

    def report(self, revision, run, *, workload="http", suite="passed"):
        inputs = self.expected_inputs(revision, workload)
        directory = self.qualifications / run
        directory.mkdir(mode=0o700)
        report = Report(directory, inputs, inputs["check_definitions"])
        tested = artifacts(revision, workload, system="qualification-system")
        build = {key: tested[key] for key in ("workload", "fixture", "fixture_nar_hash", "system")}
        write_json(directory / "paths.json", {
            tested["fixture"]: {"narHash": FIXTURE_NAR},
            tested["system"]: {"narHash": SYSTEM_NAR},
        })
        for check in inputs["check_definitions"]:
            if check == "build":
                report.record(check, "passed", **build, path_info="paths.json")
            elif check == "fresh-install" and inputs["accepted_baseline"]:
                seeded = artifacts(inputs["accepted_baseline"], inputs["target_inputs"]["baseline_workload"],
                                   system="qualification-system")
                report.record(check, "passed", **seeded)
            elif check in ("fresh-install", "upgrade"):
                report.record(check, "passed", **tested)
            elif check == "fixture-suite":
                report.record(check, suite)
            else:
                report.record(check, "passed")
        return report

    def pass_report(self, revision, run, *, workload="http"):
        self.assertEqual(self.report(revision, run, workload=workload).finish(REMOVED), "passed")

    def assert_no_cutover(self):
        self.assertEqual(self.tags(), {})
        self.assertFalse(any(action == "activate" for action, _ in self.lab.calls))
        self.assertEqual(self.lab.running["revision"], self.baseline)
        accepted = read_json(self.qualifications / "baseline.json")
        self.assertEqual(accepted["revision"], self.baseline)

    def test_registered_main_uses_the_locked_review_gate_and_queues_the_tested_merge(self):
        source_ref = "refs/heads/review/controlled"
        base_ref = "refs/heads/main"
        source = self.commit("fix: route a qualified review into main")
        self.git(self.checkout, "push", "origin", f"HEAD:{source_ref}")
        base_source, base, integrated = QUALIFICATION["review"](self.origin, source_ref, base_ref)
        self.assertEqual((base_source, base), (source, self.baseline))
        inputs = QUALIFICATION["check_inputs"](self.qualifications, self.origin, "lab", integrated, source_ref, base_ref)
        directory = self.qualifications / "merge"
        directory.mkdir(mode=0o700)
        report = Report(directory, inputs, inputs["check_definitions"])
        for check in inputs["check_definitions"]:
            report.record(check, "passed")
        self.assertEqual(report.finish(REMOVED), "passed")
        self.origin.chmod(0o700)
        release_dir = self.state / "releases/lab"
        config = dict(repository=self.controller.git.identity(), start=self.baseline, environment={},
                      tooling=str(ROOT), python=sys.executable)
        write_json(release_dir / "config.json", config)
        (release_dir / "events").mkdir(mode=0o700)

        tag_ref = f"refs/tags/release/lab/{self.baseline}"
        self.git(self.origin, "update-ref", tag_ref, self.baseline)
        for repository, denied_ref, denial in (
            (self.origin, base_ref, "Use release-merge"),
            (self.origin / "objects", base_ref, "Use release-merge"),
            (self.origin / "objects", tag_ref, "Release tags.*immutable"),
        ):
            with (
                self.subTest(repository=repository, base_ref=denied_ref),
                patch.dict(QUALIFICATION["main"].__globals__, {"root_directory": lambda: self.qualifications}),
                patch.dict(os.environ, {"HOMELAB_QUALIFICATION_REPOSITORY": str(repository)}),
                patch.object(sys, "argv", ["qualification", "merge", "lab", "merge", source_ref, denied_ref]),
                self.assertRaisesRegex(RuntimeError, denial),
            ):
                QUALIFICATION["main"]()
        self.assertEqual(self.main(), self.baseline)
        self.assertEqual(self.git(self.origin, "rev-parse", tag_ref), self.baseline)

        coordinator = RELEASE_CLI["Command"](self.state, config)
        actual_popen = subprocess.Popen

        def start_child(argv, *args, **kwargs):
            if "event" in argv and str(ROOT / "scripts/homelab-release.py") in argv:
                return Mock()
            return actual_popen(argv, *args, **kwargs)

        with patch("subprocess.Popen", side_effect=start_child):
            result = coordinator.merge("merge", source_ref)
        self.assertEqual(self.main(), integrated)
        self.assertEqual(result["revision"], integrated)
        event = read_json(release_dir / "events" / result["event"] / "event.json")
        self.assertEqual((event["kind"], event["old"], event["revision"], event["status"]),
                         ("main", self.baseline, integrated, "queued"))

    def test_promotion_rejects_changed_fixture_runtime_sources(self):
        sources = {f"infra/tests/{name}": (ROOT / "infra/tests" / name).read_text()
                   for names in RUNTIME_SOURCES.values() for name in names}
        matching = self.commit("test: stage trusted fixture sources", sources)
        self.push()
        for workload in ("http", "headless"):
            verify_runtime_sources(self.controller.git, matching, workload)
        changed_path = "infra/tests/http-fixture-caddy.patch"
        altered = self.commit("fix: change the fixture runtime without changing its payload",
                              {changed_path: sources[changed_path] + "\n"})
        self.push()
        with self.assertRaisesRegex(RuntimeError, "Qualified runtime differs.*http-fixture-caddy.patch"):
            verify_runtime_sources(self.controller.git, altered, "http")

    def test_mutation_reports_a_hold_to_the_shell_but_read_only_status_succeeds(self):
        release_dir = self.state / "releases/lab"
        write_json(release_dir / "config.json", {"tooling": str(ROOT)})
        command = Mock()
        command.journal.return_value = {"status": "held"}
        command.status.return_value = {"status": "held"}
        command.journaled.return_value = {"status": "held"}
        main = RELEASE_CLI["main"]
        with patch.dict(main.__globals__, {"state_directory": lambda: self.state, "Command": Mock(return_value=command)}):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["promote", "lab", self.baseline, "held"]), 1)
                self.assertEqual(main(["status", "lab"]), 0)
                self.assertEqual(main(["journaled", "promote", self.baseline, "held"]), 0)

    def test_scoped_fix_to_flake_lock_promotes_exact_tested_tip_with_tag_before_activation(self):
        candidate = self.commit("fix(nix): update pinned nixpkgs", {"flake.lock": flake_lock("b")})
        self.assertEqual(self.git(self.checkout, "diff", "--name-only", self.baseline, candidate), "flake.lock")
        self.push()
        self.pass_report(candidate, "lock-update")

        result = self.controller.promote(candidate, "lock-update", "http")

        self.assertEqual(result["status"], "accepted")
        self.assertEqual(self.main(), candidate)
        self.assertEqual(self.tags(), {f"release/lab/{candidate}": candidate})
        self.assertEqual(self.lab.calls, [
            ("prepare", candidate), ("verify", candidate), ("verify", self.baseline),
            ("observe", self.baseline), ("activate", candidate), ("observe", candidate),
            ("smoke", candidate), ("observe", candidate),
        ])
        self.assertEqual(self.lab.preparation_tags, [{}])
        self.assertEqual(self.lab.verification_tags, [{}, {}])
        self.assertEqual(self.lab.activation_tags, [{f"release/lab/{candidate}": candidate}])
        manifest = result["manifest"]
        self.assertEqual(manifest["baseline"], self.baseline)
        self.assertEqual(manifest["fixture"], f"/nix/store/{store_key(candidate)}-fixture-http")
        self.assertEqual(manifest["locks"]["candidate_flake_lock_sha256"],
                         hashlib.sha256(flake_lock("b").encode()).hexdigest())
        self.assertEqual(manifest["evidence"]["qualification"], str(self.qualifications / "lock-update/report.json"))
        self.assertEqual(read_json(Path(result["evidence"]))["smoke"], {"revision": candidate, "boot_id": "boot-1"})

    def test_qualifying_ancestor_authorizes_only_the_later_qualified_docs_tip(self):
        ancestor = self.commit("refactor(fixture): simplify fixture")
        tip = self.commit("docs: describe simplification", {"README.md": "# Simplified fixture\n"})
        self.push()
        self.pass_report(tip, "documented-tip")

        result = self.controller.promote(tip, "documented-tip", "http")

        self.assertEqual(result["status"], "accepted")
        self.assertEqual(self.main(), tip)
        self.assertEqual(self.tags(), {f"release/lab/{tip}": tip})
        self.assertIn(("activate", tip), self.lab.calls)
        self.assertNotIn(("activate", ancestor), self.lab.calls)

    def test_ineligible_batch_retains_its_passing_evidence_without_preparation(self):
        self.commit("chore: refresh metadata")
        tip = self.commit("docs: describe the update")
        self.push()
        self.pass_report(tip, "docs-only")

        result = self.controller.promote(tip, "docs-only", "http")

        self.assertEqual(result["status"], "ineligible")
        self.assertEqual(read_report(Path(result["evidence"]).parent)["status"], "passed")
        self.assertEqual(self.main(), tip)
        self.assertEqual(self.lab.calls, [])
        self.assert_no_cutover()

    def test_new_skipped_tip_blocks_older_green_run_and_keeps_history_for_next_push(self):
        candidate = self.commit("feat: introduce fixture change")
        self.push()
        older = self.report(candidate, "older")
        skipped = self.commit("docs: add directions\n\n[skip ci]")
        self.push()
        self.assertEqual(older.finish(REMOVED), "passed")

        self.assertEqual(self.controller.promote(skipped, "no-report", "http")["status"], "skipped")
        with self.assertRaisesRegex(ReleaseError, "Current main does not match the candidate"):
            self.controller.promote(candidate, "older", "http")
        self.assertEqual(self.main(), skipped)
        self.assertEqual(self.lab.calls, [])
        self.assert_no_cutover()

        new_tip = self.commit("docs: clarify the directions")
        self.push()
        self.pass_report(new_tip, "unskipped")
        self.assertEqual(self.controller.promote(new_tip, "unskipped", "http")["status"], "accepted")
        self.assertEqual(self.tags(), {f"release/lab/{new_tip}": new_tip})

    def test_two_green_runs_finishing_out_of_order_only_promote_current_main(self):
        earlier = self.commit("feat: add first change")
        self.push()
        older_report = self.report(earlier, "slow")
        latest = self.commit("fix: adjust latest change")
        self.push()
        self.pass_report(latest, "fast")
        self.assertEqual(self.controller.promote(latest, "fast", "http")["status"], "accepted")
        self.assertEqual(older_report.finish(REMOVED), "passed")
        calls = list(self.lab.calls)

        with self.assertRaisesRegex(ReleaseError, "Current main does not match the candidate"):
            self.controller.promote(earlier, "slow", "http")

        self.assertEqual(self.main(), latest)
        self.assertEqual(self.tags(), {f"release/lab/{latest}": latest})
        self.assertEqual(self.lab.calls, calls)
        self.assertEqual(self.lab.running["revision"], latest)

    def test_main_change_during_production_preparation_is_rechecked_before_verification_or_tagging(self):
        candidate = self.commit("fix: prepare a release")
        self.push()
        self.pass_report(candidate, "prepared")
        newer = self.commit("docs: a newer revision")

        def newer_push(_manifest):
            self.push()

        self.lab.after_prepare = newer_push
        with self.assertRaisesRegex(ReleaseError, "Current main does not match the candidate"):
            self.controller.promote(candidate, "prepared", "http")

        self.assertEqual(self.main(), newer)
        self.assertEqual(self.lab.calls, [("prepare", candidate)])
        self.assert_no_cutover()

    def test_nonsemantic_ancestor_blocks_passing_qualifying_tip(self):
        invalid = self.commit("assembled a local snapshot")
        tip = self.commit("fix: add a semantic tip")
        self.push()
        self.pass_report(tip, "invalid-history")

        with self.assertRaisesRegex(ReleaseError, f"Commit {invalid} requires a semantic header"):
            self.controller.promote(tip, "invalid-history", "http")

        self.assertEqual(self.lab.calls, [])
        self.assert_no_cutover()

    def test_report_for_an_outdated_accepted_baseline_requires_a_fresh_upgrade(self):
        first = self.commit("feat: first deployment")
        self.push()
        self.pass_report(first, "first")
        self.lab.interrupt_activation = True
        with self.assertRaises(RunnerInterrupted):
            self.controller.promote(first, "first", "http")
        self.lab.interrupt_activation = False
        tip = self.commit("fix: next deployment")
        self.push()
        self.pass_report(tip, "before-reconciliation")
        recovered = self.new_controller().promote(tip, "before-reconciliation", "http")
        self.assertEqual(recovered["status"], "reconciled")
        self.assertEqual(recovered["manifest"]["revision"], first)
        calls = list(self.lab.calls)

        with self.assertRaisesRegex(ReleaseError, "fresh rehearsal on the current baseline"):
            self.controller.promote(tip, "before-reconciliation", "http")

        self.assertEqual(self.tags(), {f"release/lab/{first}": first})
        self.assertEqual(self.lab.running["revision"], first)
        self.assertEqual(self.lab.calls, calls)
        self.pass_report(tip, "after-first")
        fresh = read_report(self.qualifications / "after-first")
        self.assertEqual(fresh["inputs"]["check_definitions"]["upgrade"]["starting_revision"], first)
        result = self.controller.promote(tip, "after-first", "http")
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["manifest"]["baseline"], first)

    def test_process_loss_after_creating_real_tag_reuses_it_and_activates_once(self):
        tip = self.commit("feat: release once")
        self.push()
        self.pass_report(tip, "retry")
        ensure_tag = self.controller.git.ensure_tag

        def stop_after_tag(target, revision):
            ensure_tag(target, revision)
            raise RunnerInterrupted()

        with patch.object(self.controller.git, "ensure_tag", side_effect=stop_after_tag):
            with self.assertRaises(RunnerInterrupted):
                self.controller.promote(tip, "retry", "http")

        original = {f"release/lab/{tip}": tip}
        self.assertEqual(self.tags(), original)
        self.assertEqual(self.lab.running["revision"], self.baseline)
        self.assertFalse(any(action == "activate" for action, _ in self.lab.calls))

        restarted = self.new_controller()
        self.assertEqual(restarted.promote(tip, "retry", "http")["status"], "accepted")
        self.assertEqual(restarted.promote(tip, "retry", "http")["status"], "already-accepted")
        self.assertEqual(self.tags(), original)
        self.assertEqual(self.lab.calls.count(("prepare", tip)), 1)
        self.assertEqual(self.lab.calls.count(("activate", tip)), 1)
        self.assertEqual(self.lab.activation_tags, [original])

    def test_process_loss_after_activation_reconciles_serving_boot_without_activating_again(self):
        tip = self.commit("feat: reconcile once")
        self.push()
        self.pass_report(tip, "reconcile")
        self.lab.interrupt_activation = True

        with self.assertRaises(RunnerInterrupted):
            self.controller.promote(tip, "reconcile", "http")

        self.assertEqual(self.lab.running["revision"], tip)
        self.assertEqual(self.new_controller().status()["status"], "reconciliation-required")
        self.assertEqual(self.new_controller().promote(tip, "reconcile", "http")["status"], "accepted")
        self.assertEqual(self.lab.calls.count(("activate", tip)), 1)
        self.assertEqual(self.lab.calls.count(("smoke", tip)), 1)
        self.assertEqual(self.tags(), {f"release/lab/{tip}": tip})

    def test_retry_after_a_failed_copy_requires_proof_the_switch_never_started(self):
        tip = self.commit("fix: retry a transfer failure")
        self.push()
        self.pass_report(tip, "unstarted")
        with patch.object(self.lab, "activate", side_effect=OSError("copy failed before switch")):
            held = self.controller.promote(tip, "unstarted", "http")

        self.assertEqual(held["status"], "held")
        self.assertEqual(self.lab.running["revision"], self.baseline)
        expected_tags = {f"release/lab/{tip}": tip}
        self.assertEqual(self.tags(), expected_tags)
        with patch.object(self.lab, "prove_unstarted", return_value=False, create=True):
            with self.assertRaisesRegex(ReleaseError, "switch was never issued"):
                self.controller.retry_unstarted(tip, "unstarted", "http")
        self.assertEqual(self.controller.status()["status"], "held")
        with patch.object(self.lab, "prove_unstarted", return_value=True, create=True):
            result = self.controller.retry_unstarted(tip, "unstarted", "http")

        self.assertEqual(result["status"], "accepted")
        self.assertEqual(self.tags(), expected_tags)
        self.assertEqual(self.lab.calls.count(("activate", tip)), 1)

    def test_held_reboot_accepts_via_smoke_without_reactivating_the_proven_new_boot(self):
        tip = self.commit("fix: reconcile a lost reboot acknowledgement")
        self.push()
        self.pass_report(tip, "lost-reboot-ack")
        activate = self.lab.activate

        def disconnect(manifest, run):
            activate(manifest, run)
            raise OSError("no reboot acknowledgement")

        with patch.object(self.lab, "activate", side_effect=disconnect):
            held = self.controller.promote(tip, "lost-reboot-ack", "http")

        self.assertEqual(held["state"]["accepted"]["revision"], self.baseline)
        self.assertEqual(held["state"]["serving"]["revision"], tip)
        accepted = self.controller.reconcile_live()
        self.assertEqual(accepted["state"]["accepted"]["revision"], tip)
        self.assertIsNone(accepted["state"]["hold"])
        self.assertEqual(self.lab.calls.count(("activate", tip)), 1)
        self.assertEqual(self.lab.calls.count(("smoke", tip)), 1)

    def test_conflicting_release_tag_is_preserved_and_prevents_activation(self):
        tip = self.commit("feat: correct tag target")
        self.push()
        self.pass_report(tip, "tag-conflict")
        tag = f"release/lab/{tip}"
        self.git(self.origin, "tag", tag, self.baseline)

        with self.assertRaisesRegex(ReleaseError, f"Conflicting release tag {tag}"):
            self.controller.promote(tip, "tag-conflict", "http")

        self.assertEqual(self.tags(), {tag: self.baseline})
        self.assertEqual(self.lab.activation_tags, [])
        self.assertEqual(self.lab.running["revision"], self.baseline)

    def test_malformed_report_is_rejected_before_preparation(self):
        tip = self.commit("fix: require well-formed evidence")
        self.push()
        self.pass_report(tip, "malformed")
        (self.qualifications / "malformed/report.json").write_text('{"status": "passed", "status": "failed"}')

        with self.assertRaisesRegex(ReleaseError, "Malformed qualification report.*duplicate key"):
            self.controller.promote(tip, "malformed", "http")

        self.assertEqual(self.lab.calls, [])
        self.assert_no_cutover()

    def test_failed_required_check_blocks_preparation_even_with_confirmed_teardown(self):
        tip = self.commit("fix: require successful checks")
        self.push()
        report = self.report(tip, "failed-suite", suite="failed")
        self.assertEqual(report.finish(REMOVED), "failed")

        with self.assertRaisesRegex(ReleaseError, "requires every trusted check"):
            self.controller.promote(tip, "failed-suite", "http")

        self.assertEqual(self.lab.calls, [])
        self.assert_no_cutover()

    def test_apparently_passing_report_requires_confirmed_guest_and_disk_teardown(self):
        tip = self.commit("fix: require confirmed cleanup")
        self.push()
        for asset in ("guest", "disk"):
            with self.subTest(asset=asset):
                run = f"unconfirmed-{asset}"
                self.pass_report(tip, run)
                directory = self.qualifications / run
                data = read_report(directory)
                data["teardown"][f"{asset}_absent"] = False
                write_json(directory / "report.json", data)

                with self.assertRaisesRegex(ReleaseError, "confirmed guest and disk teardown"):
                    self.controller.promote(tip, run, "http")

                self.assertEqual(self.lab.calls, [])
                self.assert_no_cutover()

    def test_changed_qualification_fixture_nar_blocks_preparation(self):
        tip = self.commit("fix: retain the tested fixture bytes")
        self.push()
        self.pass_report(tip, "changed-path-info")
        path = self.qualifications / "changed-path-info/paths.json"
        data = read_json(path)
        fixture = f"/nix/store/{store_key(tip)}-fixture-http"
        data[fixture]["narHash"] = SYSTEM_NAR
        write_json(path, data)

        with self.assertRaisesRegex(ReleaseError, "path info disagree on the tested fixture NAR"):
            self.controller.promote(tip, "changed-path-info", "http")

        self.assertEqual(self.lab.calls, [])
        self.assert_no_cutover()

    def test_changed_retained_system_nar_fails_verification_before_tagging(self):
        tip = self.commit("fix: retain the prepared system bytes")
        self.push()
        self.pass_report(tip, "changed-system")

        def corrupt_system(manifest):
            self.lab.hashes[manifest["system"]] = FIXTURE_NAR

        self.lab.after_prepare = corrupt_system
        with self.assertRaisesRegex(ReleaseError, "Retained system NAR changed"):
            self.controller.promote(tip, "changed-system", "http")

        self.assertEqual(self.lab.calls, [("prepare", tip), ("verify", tip)])
        self.assert_no_cutover()

    def test_failed_smoke_holds_serving_candidate_until_manual_rollback_and_new_fix(self):
        tip = self.commit("feat: change live release")
        self.push()
        self.pass_report(tip, "smoke-failure")
        self.lab.failed_smoke = tip

        held = self.controller.promote(tip, "smoke-failure", "http")

        self.assertEqual(held["status"], "held")
        self.assertEqual(held["state"]["hold"]["reason"], "smoke-failed")
        self.assertEqual(held["state"]["attempted"]["revision"], tip)
        self.assertEqual(held["state"]["serving"]["revision"], tip)
        self.assertEqual(held["state"]["accepted"]["revision"], self.baseline)
        self.assertEqual(self.controller.promote(tip, "smoke-failure", "http")["status"], "held")

        rolled_back = self.controller.rollback_previous("Live smoke rejected this release")

        self.assertEqual(rolled_back["status"], "rolled-back")
        self.assertEqual(self.lab.running["revision"], self.baseline)
        self.assertEqual(rolled_back["state"]["blocked_revisions"], [tip])
        self.assertEqual(self.tags(), {f"release/lab/{tip}": tip})
        self.assertEqual(self.lab.calls.count(("activate", tip)), 1)
        self.assertEqual(self.lab.calls.count(("activate", self.baseline)), 1)
        self.assertEqual(read_json(Path(rolled_back["evidence"]))["smoke"]["revision"], self.baseline)

        self.commit("docs: document smoke failure")
        self.push()
        with self.assertRaisesRegex(ReleaseError, "new fix or revert after the hold"):
            self.controller.resume("no-report", "http")
        fixed = self.commit("fix: correct failed smoke")
        self.push()
        self.pass_report(fixed, "reconciled-fix")
        self.assertEqual(self.controller.resume("reconciled-fix", "http")["status"], "resumed")
        self.assertEqual(self.controller.promote(fixed, "reconciled-fix", "http")["status"], "accepted")

    def test_accepted_headless_release_can_be_rolled_back_to_http_after_compatibility_check(self):
        tip = self.commit("feat: use the headless fixture", {"infra/tests/homelab-fixture": "headless\n"})
        self.push()
        self.pass_report(tip, "headless", workload="headless")
        self.assertEqual(self.controller.promote(tip, "headless", "headless")["status"], "accepted")
        self.lab.calls.clear()

        rolled_back = self.controller.rollback_previous("Rehearse release recovery after later bug report")

        self.assertEqual(rolled_back["status"], "rolled-back")
        self.assertEqual(rolled_back["state"]["accepted"]["workload"], "http")
        self.assertEqual(self.tags(), {f"release/lab/{tip}": tip})
        self.assertEqual(self.lab.calls, [
            ("observe", tip), ("compatible", self.baseline), ("verify", self.baseline), ("verify", tip),
            ("activate", self.baseline), ("observe", self.baseline), ("smoke", self.baseline),
            ("observe", self.baseline),
        ])

    def test_incompatible_state_holds_an_accepted_release_without_rolling_back(self):
        tip = self.commit("feat: introduce incompatible state")
        self.push()
        self.pass_report(tip, "incompatible")
        self.assertEqual(self.controller.promote(tip, "incompatible", "http")["status"], "accepted")
        self.lab.compatible_state = False
        self.lab.calls.clear()

        result = self.controller.rollback_previous("Previous generation cannot read this state")

        self.assertEqual(result["status"], "held")
        self.assertIn("incompatible with observed state", result["state"]["hold"]["detail"])
        self.assertEqual(result["state"]["accepted"]["revision"], tip)
        self.assertEqual(result["state"]["serving"]["revision"], tip)
        self.assertEqual(self.tags(), {f"release/lab/{tip}": tip})
        self.assertEqual(self.lab.calls, [("observe", tip), ("compatible", self.baseline), ("observe", tip)])


if __name__ == "__main__":
    unittest.main()
