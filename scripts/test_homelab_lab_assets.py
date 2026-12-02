"""Temporary filesystem regressions for Nix's nondefault output root naming.

The external Nix boundary creates the documented firmware-fd symlink, never an
unsuffixed firmware link for nix build. Actual Nix registration is verified
separately against the pinned assets; these tests never touch operator state.
"""

from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from homelab_disk_state import REPO
from homelab_lab_assets import retain_asset, retain_assets


class AssetRetentionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "gcroots"
        self.directory.mkdir(mode=0o700)
        self.output = Path(temporary.name) / "OVMF-202611-fd"
        (self.output / "FV").mkdir(parents=True)
        (self.output / "FV/OVMF_CODE.fd").write_bytes(b"synthetic firmware")
        self.root = self.directory / "firmware"
        self.build_root = self.directory / "firmware-fd"
        self.selected = dict(path=str(self.output), name="fd")
        self.expected = dict(output=str(self.output), gcroot=str(self.root),
                             file=str(self.output / "FV/OVMF_CODE.fd"))
        self.assets = {}
        self.saved = []

    def retain(self):
        retain_asset(self.directory, self.assets, "firmware", "lab-firmware", "FV/OVMF_CODE.fd",
                     self.selected, lambda: self.saved.append(deepcopy(self.assets)))

    def nix_boundary(self, args, **kwargs):
        self.assertEqual(kwargs["pass_fds"], (9,))
        self.assertEqual(self.assets["firmware"], self.expected)
        if args[:2] == ["nix", "build"]:
            self.assertEqual(args, ["nix", "build", "--out-link", str(self.root),
                                    str(REPO) + "#lab-firmware^fd"])
            # This is Nix's actual fd-output spelling, including on an old run.
            if not self.build_root.is_symlink():
                self.build_root.symlink_to(self.output)
        else:
            self.assertEqual(args, ["nix-store", "--realise", str(self.output),
                                    "--add-root", str(self.root)])
            self.assertEqual(os.readlink(self.build_root), str(self.output))
            if not self.root.is_symlink():
                self.root.symlink_to(self.output)
        return SimpleNamespace(returncode=0)

    def test_initial_fd_output_registers_canonical_root_after_recording_the_pin(self):
        with patch("homelab_lab_assets.subprocess.run", side_effect=self.nix_boundary) as run:
            self.retain()
        self.assertEqual(self.saved, [{"firmware": self.expected}])
        self.assertEqual(os.readlink(self.root), str(self.output))
        self.assertEqual(os.readlink(self.build_root), str(self.output))
        self.assertEqual(run.call_count, 2)

    def test_recorded_legacy_fd_link_recovers_and_repeats_without_changing_the_pin(self):
        self.assets["firmware"] = deepcopy(self.expected)
        self.build_root.symlink_to(self.output)
        self.assertFalse(self.root.is_symlink())
        with patch("homelab_lab_assets.subprocess.run", side_effect=self.nix_boundary) as run:
            self.retain()
            self.retain()
        self.assertEqual(self.assets, {"firmware": self.expected})
        self.assertEqual(self.saved, [])
        self.assertEqual(os.readlink(self.root), str(self.output))
        self.assertEqual(os.readlink(self.build_root), str(self.output))
        self.assertEqual(run.call_count, 4)

    def test_conflicting_canonical_or_fd_link_is_never_replaced(self):
        self.assets["firmware"] = deepcopy(self.expected)
        for root in (self.root, self.build_root):
            with self.subTest(root=root.name):
                # A dangling conflicting target must also be refused.
                root.symlink_to(self.output.with_name("other-output"))
                with patch("homelab_lab_assets.subprocess.run") as run:
                    with self.assertRaisesRegex(RuntimeError, "recorded output or owner"):
                        self.retain()
                    run.assert_not_called()
                self.assertEqual(os.readlink(root), str(self.output.with_name("other-output")))
                root.unlink()

    def test_unrecorded_correct_canonical_or_fd_link_is_not_adopted(self):
        for root in (self.root, self.build_root):
            with self.subTest(root=root.name):
                root.symlink_to(self.output)
                with patch("homelab_lab_assets.subprocess.run") as run:
                    with self.assertRaisesRegex(RuntimeError, "Unrecorded asset GC root"):
                        self.retain()
                    run.assert_not_called()
                self.assertEqual(self.assets, {})
                self.assertEqual(self.saved, [])
                root.unlink()

    def test_regular_file_at_either_root_is_preserved_and_refused(self):
        self.assets["firmware"] = deepcopy(self.expected)
        for root in (self.root, self.build_root):
            with self.subTest(root=root.name):
                root.write_bytes(b"retain this unrelated file")
                with patch("homelab_lab_assets.subprocess.run") as run:
                    with self.assertRaisesRegex(RuntimeError, "recorded output or owner"):
                        self.retain()
                    run.assert_not_called()
                self.assertEqual(root.read_bytes(), b"retain this unrelated file")
                root.unlink()

    def test_correct_fd_target_owned_by_another_operator_is_refused(self):
        self.assets["firmware"] = deepcopy(self.expected)
        self.build_root.symlink_to(self.output)
        with patch("homelab_lab_assets.os.geteuid", return_value=os.geteuid() + 1):
            with patch("homelab_lab_assets.subprocess.run") as run:
                with self.assertRaisesRegex(RuntimeError, "recorded output or owner"):
                    self.retain()
                run.assert_not_called()

    def test_changed_recorded_pin_is_refused_before_nix_runs(self):
        self.assets["firmware"] = {**self.expected, "output": str(self.output.with_name("old-output"))}
        with patch("homelab_lab_assets.subprocess.run") as run:
            with self.assertRaisesRegex(RuntimeError, "Flake media changed"):
                self.retain()
            run.assert_not_called()

    def test_successful_build_without_its_fd_root_is_not_accepted(self):
        with patch("homelab_lab_assets.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
            with self.assertRaisesRegex(RuntimeError, "Built asset does not match"):
                self.retain()
        self.assertEqual(run.call_count, 1)
        self.assertFalse(self.root.is_symlink())

    def test_default_out_output_needs_only_its_unsuffixed_build_root(self):
        output = self.output / "FV"
        root = self.directory / "installer"
        assets = {}
        save = Mock()

        def build(args, **_kwargs):
            self.assertEqual(args, ["nix", "build", "--out-link", str(root),
                                    str(REPO) + "#lab-installer^out"])
            save.assert_called_once_with()
            root.symlink_to(output)
            return SimpleNamespace(returncode=0)

        with patch("homelab_lab_assets.subprocess.run", side_effect=build) as run:
            retain_asset(self.directory, assets, "installer", "lab-installer", "OVMF_CODE.fd",
                         dict(path=str(output), name="out"), save)
        self.assertEqual(os.readlink(root), str(output))
        self.assertEqual(run.call_count, 1)

    def test_invalid_evaluated_metadata_is_refused_before_recording_or_realization(self):
        output = "/nix/store/" + "a" * 32 + "-OVMF-fd"
        (self.directory.parent / "lab").mkdir(mode=0o700)
        for selected, error in (
            (output, "expected an object"),  # Nix's old outPath projection.
            ({}, "Invalid flake output path"),
            ({"path": None, "name": "fd"}, "Invalid flake output path"),
            ({"path": output}, "Invalid flake output name"),
            ({"path": output, "name": 1}, "Invalid flake output name"),
        ):
            with self.subTest(selected=selected):
                record, save = {"assets": {}}, Mock()
                with patch("homelab_lab_assets.command", return_value=json.dumps(selected)):
                    with patch("homelab_lab_assets.subprocess.run") as run:
                        with self.assertRaisesRegex(RuntimeError, error):
                            retain_assets(self.directory.parent, record, save)
                        run.assert_not_called()
                save.assert_not_called()
                self.assertEqual(record, {"assets": {}})


if __name__ == "__main__":
    unittest.main()
