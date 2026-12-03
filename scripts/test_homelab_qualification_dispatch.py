import concurrent.futures
from contextlib import contextmanager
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
