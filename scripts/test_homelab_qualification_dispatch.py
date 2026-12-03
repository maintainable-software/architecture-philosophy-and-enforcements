import concurrent.futures
from contextlib import contextmanager
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, call, patch


MODULE = Path(__file__).with_name("homelab-qualification.py")
SPEC = importlib.util.spec_from_file_location("qualification_dispatch", MODULE)
dispatch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dispatch)


class QualificationWorkloadTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "repository"
        self.repo.mkdir()
        self.selector = self.repo / dispatch.FIXTURE_SELECTOR
        self.selector.parent.mkdir(parents=True)
        for hook in dispatch.FIXTURE_HOOKS.values():
            (self.repo / hook).write_text("exit 0\n")
        for lock in ("flake.lock", "package-lock.json"):
            (self.repo / lock).write_bytes((dispatch.ROOT / lock).read_bytes())
        self.git("init", "--template=")
        self.git("config", "user.name", "Qualification Test")
        self.git("config", "user.email", "qualification@example.test")
        self.git("config", "commit.gpgsign", "false")
        self.baseline = self.commit("test: original HTTP fixture")

    def git(self, *args):
        return dispatch.git(self.repo, *args).decode().strip()

    def commit(self, subject):
        self.git("add", ".")
        self.git("commit", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def baseline_record(self, **fields):
        observation = self.root / "observation"
        observation.write_bytes(b"accepted release\n")
        payload = {
            "target": "lab",
            "revision": self.baseline,
            "fixture": "/nix/store/accepted-http",
            "evidence": str(observation),
            "evidence_sha256": hashlib.sha256(b"accepted release\n").hexdigest(),
            **fields,
        }
        dispatch.write_json(self.root / "baseline.json", payload)

    def test_candidate_workload_is_selected_from_git_independently_of_the_baseline(self):
        self.baseline_record()
        self.selector.write_text("headless\n")
        candidate = self.commit("feat: run headless fixture")
        self.selector.write_text("http\n")

        inputs = dispatch.check_inputs(self.root, self.repo, "lab", candidate)

        self.assertEqual(inputs["target_inputs"]["baseline_workload"], "http")
        self.assertEqual(inputs["target_inputs"]["candidate_workload"], "headless")
        self.assertEqual(inputs["check_definitions"]["fixture-hook"]["path"], "infra/tests/headless-fixture-check.sh")
        self.assertEqual(inputs["check_definitions"]["trivy"]["scope"], ["npm lock"])
        self.assertEqual(inputs["check_definitions"]["fresh-install"]["fixture"], "http")
        self.assertEqual(inputs["check_definitions"]["upgrade"]["fixture"], "headless")

    def test_baseline_workload_must_agree_with_the_accepted_commit(self):
        self.baseline_record(workload="headless")

        with self.assertRaisesRegex(RuntimeError, "Accepted baseline workload differs"):
            dispatch.check_inputs(self.root, self.repo, "lab", self.baseline)

    def test_tracked_selector_symlinks_are_rejected(self):
        self.selector.symlink_to("headless")
        candidate = self.commit("test: symlink selector")

        with self.assertRaisesRegex(RuntimeError, "must be a regular file"):
            dispatch.fixture_workload(self.repo, candidate)

    def test_unknown_selector_values_are_rejected(self):
        self.selector.write_text("unknown\n")
        candidate = self.commit("test: unknown selector")

        with self.assertRaisesRegex(RuntimeError, "must contain exactly http or headless"):
            dispatch.fixture_workload(self.repo, candidate)

    def test_failed_boot_drill_requires_an_accepted_baseline(self):
        self.baseline_record(revision=None)

        with self.assertRaisesRegex(RuntimeError, "drill requires an accepted baseline"):
            dispatch.check_inputs(self.root, self.repo, "lab", self.baseline, boot_recovery=True)

    def test_headless_marker_from_an_earlier_boot_is_rejected(self):
        revision = "a" * 40
        log = self.root / "marker.stdout"
        log.write_text(f"{revision}\nprevious-boot\n")
        run = Mock(directory=self.root)
        guest = dispatch.Guest(run, {"ssh_port": 2222}, self.root / "system.nix", include_http=False)
        guest.remote = Mock(return_value=(0, log))

        with self.assertRaisesRegex(RuntimeError, "expected revision and current boot ID"):
            guest.smoke_headless("upgrade", revision, "current-boot")


class NixpkgsInputsTest(unittest.TestCase):
    def test_refuses_a_different_hash_for_the_runner_revision(self):
        with tempfile.TemporaryDirectory() as work:
            response = Path(work) / "prefetch.json"
            response.write_text(json.dumps({"hash": "sha256-actual", "storePath": "/nix/store/runner"}))
            run = Mock()
            run.exec.return_value = (0, response)
            guest = Mock()
            runner = {"rev": "a" * 40, "narHash": "sha256-actual"}
            candidate = {**runner, "narHash": "sha256-wrong"}
            target = {"runner_nixpkgs": runner, "baseline_nixpkgs": runner, "candidate_nixpkgs": candidate}

            with self.assertRaisesRegex(RuntimeError, "Locked Nixpkgs source digest changed"):
                dispatch.prepare_nixpkgs(run, guest, target, "/nix/store/runner")

            self.assertEqual(run.exec.call_args.args[0], "candidate-nixpkgs")
            guest.add_nixpkgs.assert_not_called()

    def test_imports_distinct_baseline_and_candidate_sources_under_distinct_logs(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            run = Mock()
            run.directory = root
            owner = {"ssh_port": 2222}
            guest = dispatch.Guest(run, owner, root / "system.nix")
            guest.remote = Mock()
            runner = {"rev": "a" * 40, "narHash": "sha256-runner"}
            baseline = {"rev": "b" * 40, "narHash": "sha256-baseline"}
            candidate = {"rev": "c" * 40, "narHash": "sha256-candidate"}
            target = {"runner_nixpkgs": runner, "baseline_nixpkgs": baseline, "candidate_nixpkgs": candidate}

            def export(label, arguments):
                path = root / (label + ".stdout")
                path.touch(exist_ok=False)
                return 0, path

            run.exec.side_effect = export
            with patch.object(dispatch, "prefetch", side_effect=["/nix/store/baseline", "/nix/store/candidate"]):
                sources = dispatch.prepare_nixpkgs(run, guest, target, "/nix/store/runner")

            self.assertEqual(sources, {"runner": "/nix/store/runner", "baseline": "/nix/store/baseline",
                                       "candidate": "/nix/store/candidate"})
            self.assertEqual(guest.remote.call_args_list, [
                call("baseline-nixpkgs-import", ["nix-store", "--import"],
                     input_path=root / "baseline-nixpkgs-export.stdout"),
                call("candidate-nixpkgs-import", ["nix-store", "--import"],
                     input_path=root / "candidate-nixpkgs-export.stdout"),
            ])


class ReviewAdmissionTest(unittest.TestCase):
    def test_older_submission_cannot_cancel_its_waiting_successor(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            old_path, new_path = root / "old", root / "new"
            old_path.mkdir(mode=0o700)
            new_path.mkdir(mode=0o700)
            old = dispatch.Run(old_path)
            new = dispatch.Run(new_path)
            first_revision, second_revision = "a" * 40, "b" * 40
            common = {
                "target": "lab", "base": "c" * 40,
                "target_inputs": {"repository": str(root), "source_ref": "refs/heads/review",
                                  "base_ref": "refs/heads/main"},
                "check_definitions": {"allocation": {}},
            }
            earlier = {**common, "candidate": first_revision, "source": first_revision}
            successor = {**common, "candidate": second_revision, "source": second_revision}
            earlier_verified = threading.Event()
            successor_waits = threading.Event()
            original_lock = dispatch.locked

            @contextmanager
            def observe_lock(path, **options):
                if path.name == "review-submit.lock" and earlier_verified.is_set():
                    successor_waits.set()
                with original_lock(path, **options):
                    yield

            def current_review(repository, source_ref, base_ref, candidate):
                if candidate == first_revision:
                    earlier_verified.set()
                    self.assertTrue(successor_waits.wait(5))
                    self.assertFalse((new_path / "report.json").exists())

            with patch.object(dispatch, "review", side_effect=current_review), patch.object(
                    dispatch, "locked", side_effect=observe_lock):
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    earlier_submit = pool.submit(dispatch.admit, root, root, old, earlier)
                    self.assertTrue(earlier_verified.wait(5))
                    later_submit = pool.submit(dispatch.admit, root, root, new, successor)
                    earlier_submit.result(timeout=5)
                    later_submit.result(timeout=5)

            self.assertEqual(dispatch.cancellation(old_path), "superseded")
            self.assertIsNone(dispatch.cancellation(new_path))
