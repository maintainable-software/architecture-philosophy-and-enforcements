"""Synthetic public Git transfers and proof rejection; no lab, SSH or private material."""

from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import homelab_builder_release as release
from homelab_nested import execution_proof, input_installables, one_marker, outside_id


class PublicBundleTests(unittest.TestCase):
    def setUp(self):
        previous = os.umask(0o077)
        self.addCleanup(os.umask, previous)

    def test_an_older_commit_receives_a_clean_independent_checkout_without_changing_source_refs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            environment = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}

            def git(*args):
                result = subprocess.run(["git", "-C", str(source), *args], env=environment,
                                        capture_output=True, check=True, text=True)
                return result.stdout.strip()

            git("init", "--initial-branch=fixture-source")
            public = source / "infra/targets/lab/enrollment"
            public.mkdir(parents=True)
            (public / "identity.json").write_text('{"enrollment_id":"synthetic-enrollment"}\n')
            for name in ("app.sops.json", "builder.sops.json"):
                (public / name).write_text('{"synthetic_ciphertext":true}\n')
            (source / "flake.lock").write_text('{"synthetic_lock":1}\n')
            (source / "infra/lab").mkdir()
            (source / "infra/lab/installers.json").write_text('{"synthetic_inventory":1}\n')
            (source / "tracked.txt").write_text("first\n")
            git("add", ".")
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "first")
            revision = git("rev-parse", "HEAD")
            (source / "tracked.txt").write_text("second\n")
            git("add", ".")
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "second")
            refs = git("show-ref")
            entrypoint = runpy.run_path(str(Path(__file__).with_name("homelab-builder.py")))
            bundle_function = entrypoint["make_bundle"]
            bundle_function.__globals__["REPO"] = source
            manifest, expected = entrypoint["public_request"](revision)
            transfer = root / "transfer"
            transfer.mkdir()
            bundle, metadata = bundle_function(revision, transfer)
            expected.update(metadata, operation_id="run-ABCDEFGHIJ", enrollment_id=manifest["enrollment_id"])
            releases = root / "releases"
            releases.mkdir()
            with patch.object(release, "RELEASES", releases), \
                 patch.object(release, "builder_identity", return_value={"synthetic": True}), \
                 patch.object(release, "environment", return_value=environment), \
                 patch.object(release.grp, "getgrnam", return_value=SimpleNamespace(gr_gid=os.getegid())), \
                 patch.object(release.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(bundle.read_bytes()))):
                received = release.receive(expected)
            self.assertEqual(received["revision"], revision)
            checkout = releases / revision / "repository"
            self.assertEqual((checkout / "tracked.txt").read_text(), "first\n")
            self.assertFalse((checkout / ".git/objects/info/alternates").exists())
            self.assertEqual(git("show-ref"), refs)
            self.assertEqual(git("status", "--porcelain"), "")
            with patch.object(release, "environment", return_value=environment):
                release.verify_release(releases / revision, expected)
                (checkout / "tracked.txt").write_text("changed remotely\n")
                with self.assertRaisesRegex(RuntimeError, "checkout changed"):
                    release.verify_release(releases / revision, expected)

    def test_corrupt_bundle_is_rejected_before_a_repository_is_initialized(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            expected = dict(revision="a" * 40, operation_id="run-ABCDEFGHIJ", bundle_bytes=3,
                            bundle_sha256=hashlib.sha256(b"abc").hexdigest())
            with patch.object(release, "RELEASES", root), \
                 patch.object(release, "builder_identity", return_value={"synthetic": True}), \
                 patch.object(release.grp, "getgrnam", return_value=SimpleNamespace(gr_gid=os.getegid())), \
                 patch.object(release.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"abd"))), \
                 patch.object(release, "command") as command:
                with self.assertRaisesRegex(RuntimeError, "bundle digest differs"):
                    release.receive(expected)
            command.assert_not_called()
            self.assertFalse((root / expected["revision"]).exists())


class NestedInputTests(unittest.TestCase):
    def setUp(self):
        self.derivation = "/nix/store/11111111111111111111111111111111-vm-test-run-nested.drv"
        self.output = "/nix/store/22222222222222222222222222222222-vm-test-run-nested"
        self.record = dict(version=4, outputs={"out": {"path": Path(self.output).name}}, inputs={
            "drvs": {
                "33333333333333333333333333333333-bash.drv": {"outputs": ["out", "dev"], "dynamicOutputs": {}},
                "44444444444444444444444444444444-nixos-test-driver.drv": {"outputs": ["out"], "dynamicOutputs": {}},
                "55555555555555555555555555555555-stdenv-linux.drv": {"outputs": ["out"], "dynamicOutputs": {}},
            },
            "srcs": ["66666666666666666666666666666666-stdenv.sh",
                     "77777777777777777777777777777777-default-builder.sh"],
        })
        self.description = dict(version=4, derivations={Path(self.derivation).name: self.record})

    def test_selects_all_direct_outputs_including_normal_stdenv_and_source_objects(self):
        selected = input_installables(self.description, self.derivation, self.output)
        self.assertEqual(selected, [
            "/nix/store/33333333333333333333333333333333-bash.drv^dev,out",
            "/nix/store/44444444444444444444444444444444-nixos-test-driver.drv^out",
            "/nix/store/55555555555555555555555555555555-stdenv-linux.drv^out",
            "/nix/store/66666666666666666666666666666666-stdenv.sh",
            "/nix/store/77777777777777777777777777777777-default-builder.sh",
        ])

    def test_unknown_json_version_is_rejected_before_selecting_inputs(self):
        self.description["version"] = 5
        with self.assertRaisesRegex(RuntimeError, "Unsupported derivation JSON version"):
            input_installables(self.description, self.derivation, self.output)

    def test_metadata_for_a_different_final_derivation_is_rejected(self):
        self.description["derivations"] = {"88888888888888888888888888888888-other.drv": self.record}
        with self.assertRaisesRegex(RuntimeError, "does not name the exact nested check"):
            input_installables(self.description, self.derivation, self.output)

    def test_metadata_for_a_different_final_output_is_rejected(self):
        self.record["outputs"]["out"]["path"] = "88888888888888888888888888888888-other"
        with self.assertRaisesRegex(RuntimeError, "does not match the evaluated nested output"):
            input_installables(self.description, self.derivation, self.output)

    def test_dynamic_dependencies_require_explicit_support_before_preparation(self):
        dependency = self.record["inputs"]["drvs"]["33333333333333333333333333333333-bash.drv"]
        dependency["dynamicOutputs"] = {"out": {"outputs": ["out"], "dynamicOutputs": {}}}
        with self.assertRaisesRegex(RuntimeError, "Unsupported direct derivation dependency"):
            input_installables(self.description, self.derivation, self.output)

    def test_empty_wildcard_or_duplicate_output_selections_are_rejected(self):
        dependency = self.record["inputs"]["drvs"]["33333333333333333333333333333333-bash.drv"]
        for outputs in ([], ["*"], ["out", "out"], ["out,dev"], ["out^out"]):
            with self.subTest(outputs=outputs):
                dependency["outputs"] = outputs
                with self.assertRaisesRegex(RuntimeError, "Invalid direct derivation output selection"):
                    input_installables(self.description, self.derivation, self.output)

    def test_test_output_and_test_derivation_cannot_be_prepared_as_sources(self):
        for path in (self.derivation, self.output):
            with self.subTest(path=path):
                self.record["inputs"]["srcs"] = [Path(path).name]
                with self.assertRaisesRegex(RuntimeError, "must not realize the nested test itself"):
                    input_installables(self.description, self.derivation, self.output)

    def test_test_derivation_cannot_be_prepared_as_a_dependency(self):
        self.record["inputs"]["drvs"][Path(self.derivation).name] = {"outputs": ["out"], "dynamicOutputs": {}}
        with self.assertRaisesRegex(RuntimeError, "must not realize the nested test itself"):
            input_installables(self.description, self.derivation, self.output)

    def test_source_paths_cannot_smuggle_output_selectors_or_escape_the_store(self):
        for name in ("../outside", "/nix/store/66666666666666666666666666666666-source",
                     "66666666666666666666666666666666-source.drv^out", False):
            with self.subTest(name=name):
                self.record["inputs"]["srcs"] = [name]
                with self.assertRaisesRegex(RuntimeError, "Invalid direct input store name"):
                    input_installables(self.description, self.derivation, self.output)


class NestedEvidenceTests(unittest.TestCase):
    WORKERS = dict(group="nixbld", gid=30000, users={"nixbld1": 30001, "nixbld2": 30002})

    def test_uid_mapping_distinguishes_the_worker_when_both_namespace_local_uids_are_1000(self):
        host, markers = self.fixture()
        with tempfile.TemporaryDirectory() as temporary:
            log = self.log(Path(temporary), markers)
            proof = execution_proof(log, host, self.WORKERS)
        self.assertEqual(proof["guest"]["assertion"], "nested-guest-reached")

    def test_tcg_unchanged_namespace_and_missing_guest_assertion_each_fail(self):
        host, original = self.fixture()
        tcg = deepcopy(original)
        tcg["HOMELAB_QMP_ACCELERATOR"]["return"]["enabled"] = "tcg"
        unsandboxed = deepcopy(original)
        unsandboxed["HOMELAB_SANDBOX"]["namespaces"]["mnt"] = host["namespaces"]["mnt"]
        missing = deepcopy(original)
        del missing["HOMELAB_NESTED_ASSERTION"]
        for markers, error in ((tcg, "not KVM"), (unsandboxed, "sandbox namespaces"), (missing, "actual test marker")):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as temporary:
                log = self.log(Path(temporary), markers)
                with self.assertRaisesRegex(RuntimeError, error):
                    execution_proof(log, host, self.WORKERS)

    def test_uid_gid_and_device_access_each_bind_the_real_worker(self):
        host, original = self.fixture()
        for field, value, message in (
            ("uid_map", "1000 1000 1\n", "separate unprivileged"),
            ("uid_map", "1000 40000 1\n", "separate unprivileged"),
            ("gid_map", "100 999 1\n", "separate unprivileged"),
            ("kvm_opened_read_write", False, "open /dev/kvm"),
        ):
            markers = deepcopy(original)
            markers["HOMELAB_SANDBOX"][field] = value
            with self.subTest(field=field, value=value), tempfile.TemporaryDirectory() as temporary:
                with self.assertRaisesRegex(RuntimeError, message):
                    execution_proof(self.log(Path(temporary), markers), host, self.WORKERS)

    def test_identity_mapping_handles_ranges_and_rejects_missing_or_ambiguous_mappings(self):
        self.assertEqual(outside_id(1001, "1000 30001 32\n"), 30002)
        self.assertEqual(outside_id(30002, "0 0 4294967295\n"), 30002)
        for mapping in ("2000 30001 32\n", "1000 30001 32\n1001 40000 1\n"):
            with self.assertRaisesRegex(RuntimeError, "unique host mapping"):
                outside_id(1001, mapping)

    def test_whole_default_logger_lines_are_accepted_with_or_without_the_nix_prefix(self):
        for line in ('vm-test-run> HOMELAB_MARKER {"observed": true}', 'HOMELAB_MARKER {"observed": true}'):
            with self.subTest(line=line):
                self.assertEqual(one_marker("build diagnostic\n" + line + "\n", "HOMELAB_MARKER"),
                                 {"observed": True})

    def test_embedded_trailing_and_duplicate_marker_text_is_rejected(self):
        marker = 'HOMELAB_MARKER {"observed": true}'
        for log in ('script excerpt: ' + marker, marker + ' trailing', marker + '\n' + marker,
                    'vm-test-run> print("' + marker + '")'):
            with self.subTest(log=log):
                with self.assertRaisesRegex(RuntimeError, "Missing or ambiguous actual test marker"):
                    one_marker(log, "HOMELAB_MARKER")

    @staticmethod
    def fixture():
        host = dict(uid=1000, gid=999, namespaces={name: name + ":[1]" for name in release.NAMESPACES})
        return host, {
            "HOMELAB_SANDBOX": dict(uid=1000, gid=100, uid_map="1000 30001 1\n", gid_map="100 30000 1\n",
                                     kvm_opened_read_write=True,
                                     namespaces={name: name + ":[2]" for name in release.NAMESPACES}),
            "HOMELAB_QMP_ACCELERATOR": {"return": {"enabled": "kvm"}},
            "HOMELAB_NESTED_ASSERTION": dict(assertion="nested-guest-reached", architecture="x86_64",
                                               boot_id="312747ab-9971-409f-bac4-60b4bfe2caac"),
        }

    @staticmethod
    def log(root, markers):
        path = root / "synthetic.log"
        path.write_text("\n".join("homelab-nested-kvm> " + name + " " + json.dumps(value)
                                  for name, value in markers.items()))
        return path


class BuilderRootTests(unittest.TestCase):
    def test_path_only_lsblk_output_explicitly_requests_tree_for_parent_disk_proof(self):
        mount = dict(target="/", source="/dev/vda2", fstype="ext4", uuid="root-uuid")
        partition = dict(type="part", path="/dev/vda2", partlabel="homelab-builder-root", uuid="root-uuid")
        disk = dict(type="disk", path="/dev/vda", serial="enrolled-root", size=8192, children=[partition])

        def command(*args):
            if args[0] == "findmnt":
                return json.dumps(dict(filesystems=[mount]))
            # PATH alone does not imply the lsblk tree. This models its actual
            # flat result until the caller explicitly requests parentage.
            devices = [disk] if "--tree" in args else [{key: value for key, value in disk.items()
                                                       if key != "children"}, partition]
            return json.dumps(dict(blockdevices=devices))

        with patch.object(release, "command", side_effect=command):
            observed_mount, observed_disk = release.builder_root(dict(root_serial="enrolled-root", root_bytes=8192))
            self.assertEqual(observed_mount, [mount])
            self.assertEqual(observed_disk["serial"], "enrolled-root")
            disk["children"][0]["uuid"] = "foreign-uuid"
            with self.assertRaisesRegex(RuntimeError, "does not use its enrolled disk"):
                release.builder_root(dict(root_serial="enrolled-root", root_bytes=8192))


if __name__ == "__main__":
    unittest.main()
