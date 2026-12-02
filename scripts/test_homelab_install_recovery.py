"""Mounted-install recovery and boot-selection counterexamples using isolated fixtures."""

from contextlib import contextmanager, nullcontext
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from homelab_bootstrap import recover_mounted_builder, require_up_state
from homelab_install import observe_completed_installation, observe_os, original_installation_evidence, verify_artifacts
from homelab_observe_os import installation_process, observe, verify_boot_entry
from test_homelab_bootstrap import installation_fixture
from test_homelab_lifecycle import boot_identity


SYSTEM = "/nix/store/jwjg3pwlvrcqh614skjffvgq0ykm0hd0-nixos-system-builder-26.11.20261201.3fa8acb"
KERNEL = "/nix/store/150572f9hbcd2c30wnqlhs8cmbqjz0af-linux-6.18.66/bzImage"
INITRD = "/nix/store/zbkj4dyjvp8qszvapc1fcwswg9divcdl-initrd-linux-6.18.66/initrd"
PARAMETERS = ["console=tty0", "console=ttyS0,115200n8", "root=fstab", "loglevel=4", "lsm=landlock,yama,bpf"]
ENTRY = (
    "title NixOS\n"
    "version Generation 1 NixOS Zokor 26.11.20261201.3fa8acb (Linux 6.18.66), built on 2026-12-02\n"
    "linux /EFI/nixos/150572f9hbcd2c30wnqlhs8cmbqjz0af-linux-6.18.66-bzImage.efi\n"
    "initrd /EFI/nixos/zbkj4dyjvp8qszvapc1fcwswg9divcdl-initrd-linux-6.18.66-initrd.efi\n"
    "options init=" + SYSTEM + "/init " + " ".join(PARAMETERS) + "\nsort-key nixos"
).encode()
ENTRY_NAME = "nixos-973b764643aa817a00c6fb643a1d98605e0ded067d207ab93bd3c9a72005df9b.conf"


def write_file(root, absolute, data):
    path = root / absolute.lstrip("/")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def boot_fixture(root, *, entry=ENTRY, name=ENTRY_NAME):
    specification = dict(init=SYSTEM + "/init", toplevel=SYSTEM, kernel=KERNEL, initrd=INITRD,
                         system="x86_64-linux", kernelParams=PARAMETERS)
    write_file(root, SYSTEM + "/boot.json", json.dumps({"org.nixos.bootspec.v1": specification}).encode())
    for source, data in ((KERNEL, b"synthetic kernel"), (INITRD, b"synthetic initrd")):
        write_file(root, source, data)
        write_file(root, "/boot/EFI/nixos/" + source.removeprefix("/nix/store/").replace("/", "-") + ".efi", data)
    for binary in ("systemd/systemd-bootx64.efi", "BOOT/BOOTX64.EFI"):
        write_file(root, "/boot/EFI/" + binary, b"synthetic EFI binary")
    write_file(root, "/boot/loader/entries/" + name, entry)
    write_file(root, "/boot/loader/loader.conf", ("timeout 2\ndefault " + name + "\nconsole-mode keep\n").encode())


class BootSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        # Unit tests never read the workstation's real firmware variables.
        self.variables = patch("homelab_observe_os.Path.glob", return_value=[])
        self.variables.start()
        self.addCleanup(self.variables.stop)

    def test_exact_pinned_content_hash_entry_and_legacy_generation_name_select_same_closure(self):
        for name in (ENTRY_NAME, "nixos-generation-1.conf"):
            with self.subTest(name=name):
                boot_fixture(self.root, name=name)
                result = verify_boot_entry(self.root, SYSTEM)
                self.assertEqual(result["entry"], name)
                self.assertEqual(result["system"], SYSTEM)

    def test_unrelated_entry_or_wildcard_default_cannot_satisfy_boot_verification(self):
        boot_fixture(self.root)
        for default in ("unrelated.conf", "nixos-*.conf", "../entries/" + ENTRY_NAME, "nixos-generation-0.conf"):
            with self.subTest(default=default):
                write_file(self.root, "/boot/loader/loader.conf", ("default " + default).encode())
                with self.assertRaisesRegex(RuntimeError, "exact supported"):
                    verify_boot_entry(self.root, SYSTEM)

    def test_present_correct_entry_does_not_hide_default_selecting_stale_closure(self):
        boot_fixture(self.root)
        stale = ENTRY.replace(SYSTEM.encode(), ("/nix/store/" + "f" * 32 + "-stale-system").encode())
        name = "nixos-" + hashlib.sha256(stale).hexdigest() + ".conf"
        write_file(self.root, "/boot/loader/entries/" + name, stale)
        write_file(self.root, "/boot/loader/loader.conf", ("default " + name).encode())
        with self.assertRaisesRegex(RuntimeError, "boot options"):
            verify_boot_entry(self.root, SYSTEM)

    def test_entry_digest_detects_changed_content_even_when_init_is_correct(self):
        boot_fixture(self.root, entry=ENTRY + b"\n")
        with self.assertRaisesRegex(RuntimeError, "content hash"):
            verify_boot_entry(self.root, SYSTEM)

    def test_wrong_options_duplicate_fields_and_alternate_boot_mechanisms_refuse(self):
        for suffix in (b"\noptions init=" + SYSTEM.encode() + b"/init", b"\nefi /EFI/other.efi"):
            changed = ENTRY + suffix
            boot_fixture(self.root, entry=changed, name="nixos-generation-1.conf")
            with self.subTest(suffix=suffix), self.assertRaises(RuntimeError):
                verify_boot_entry(self.root, SYSTEM)
        boot_fixture(self.root, entry=ENTRY.replace(b"root=fstab", b"root=/dev/other"), name="nixos-generation-1.conf")
        with self.assertRaisesRegex(RuntimeError, "boot options"):
            verify_boot_entry(self.root, SYSTEM)

    def test_missing_or_changed_efi_kernel_and_initrd_refuse(self):
        for field in (KERNEL, INITRD):
            for change in ("missing", "contents"):
                boot_fixture(self.root)
                copied = self.root / ("boot/EFI/nixos/" + field.removeprefix("/nix/store/").replace("/", "-") + ".efi")
                if change == "missing":
                    copied.unlink()
                else:
                    copied.write_bytes(b"different closure")
                with self.subTest(field=field, change=change), self.assertRaises((RuntimeError, FileNotFoundError)):
                    verify_boot_entry(self.root, SYSTEM)

    def test_entry_path_traversal_and_boot_symlinks_refuse(self):
        boot_fixture(self.root, entry=ENTRY.replace(b"/EFI/nixos/", b"/EFI/nixos/../nixos/"), name="nixos-generation-1.conf")
        with self.assertRaisesRegex(RuntimeError, "different kernel"):
            verify_boot_entry(self.root, SYSTEM)
        boot_fixture(self.root)
        selected = self.root / "boot/loader/entries" / ENTRY_NAME
        selected.unlink()
        selected.symlink_to("/boot/loader/entries/" + ENTRY_NAME)
        with self.assertRaisesRegex(RuntimeError, "symlink"):
            verify_boot_entry(self.root, SYSTEM)

    def test_mount_observation_never_falls_back_to_workstation_store(self):
        boot_fixture(self.root)
        (self.root / SYSTEM.lstrip("/") / "boot.json").unlink()
        with self.assertRaises(FileNotFoundError):
            verify_boot_entry(self.root, SYSTEM)

    def test_firmware_next_boot_override_must_select_exact_verified_entry(self):
        boot_fixture(self.root)
        variable = self.root / "fixture-variable"
        variable.write_bytes(bytes(4) + ("nixos-generation-99.conf\0").encode("utf-16-le"))
        with patch("homelab_observe_os.Path.glob", return_value=[variable]), self.assertRaisesRegex(RuntimeError, "Firmware overrides"):
            verify_boot_entry(self.root, SYSTEM)


class MountedRecoveryTests(unittest.TestCase):
    def test_down_and_installers_only_still_refuse_started_intent(self):
        record, _ = installation_fixture("started")
        require_up_state(record, installers_only=False, recover_started=True)
        for options in (dict(installers_only=False), dict(installers_only=True, recover_started=True)):
            with self.subTest(options=options), self.assertRaises(RuntimeError):
                require_up_state(record, **options)

    def test_positive_proof_persists_original_release_before_existing_handoff_can_run(self):
        record, disk = installation_fixture("started")
        intent = record["guests"]["builder"]["installation"]
        mounted = intent.pop("mounted")
        mounted.update(consumed_intent_verified=True, installation_quiescent=True)
        domain = SimpleNamespace(isActive=lambda: True, state=lambda _: (1, 1))
        evidence = dict(operation_id="run-abcdefghij", report="/private/original-report", live_disk={"original": True})
        site, save, save_report, report = Mock(), Mock(), Mock(), {}
        site.image.return_value = nullcontext(77)
        with patch("homelab_bootstrap.original_installation_evidence", return_value=evidence), \
             patch("homelab_bootstrap.observe_completed_installation", return_value=mounted), \
             patch("homelab_bootstrap.verify_domain", return_value="installer"), \
             patch("homelab_bootstrap.observe_descriptor_disk", return_value=evidence["live_disk"]), \
             patch("homelab_bootstrap.install_first") as install, patch("homelab_bootstrap.build_artifacts") as build, \
             patch("homelab_bootstrap.start_from_descriptor") as start:
            recover_mounted_builder(Path("/private"), record, disk, domain, site, {}, {}, Path("/key"), save, report, save_report)
        self.assertEqual(intent["phase"], "verified")
        self.assertEqual(intent["revision"], "a" * 40)
        self.assertEqual(report["installation"]["recovered_from"], "run-abcdefghij")
        save.assert_called_once()
        install.assert_not_called()
        build.assert_not_called()
        start.assert_not_called()

    def test_every_failed_recovery_boundary_preserves_intent_and_never_enters_install_or_start(self):
        for boundary in ("journal", "domain", "fd", "mounted", "final-fd", "final-file"):
            record, disk = installation_fixture("started")
            before = deepcopy(record)
            domain = SimpleNamespace(isActive=lambda: True, state=lambda _: (1, 1))
            site, save, save_report = Mock(), Mock(), Mock()
            site.image.return_value = nullcontext(77)
            evidence = dict(operation_id="run-abcdefghij", report="/private/original-report", live_disk={"original": True})
            with patch("homelab_bootstrap.original_installation_evidence", return_value=evidence) as original, \
                 patch("homelab_bootstrap.observe_completed_installation", return_value=before["guests"]["builder"]["installation"]["mounted"]) as observe_mounted, \
                 patch("homelab_bootstrap.verify_domain", return_value="installer") as verify, \
                 patch("homelab_bootstrap.observe_descriptor_disk", return_value=evidence["live_disk"]) as live, \
                 patch("homelab_bootstrap.install_first") as install, patch("homelab_bootstrap.build_artifacts") as build, \
                 patch("homelab_bootstrap.start_from_descriptor") as start, self.subTest(boundary=boundary):
                if boundary == "journal":
                    original.side_effect = RuntimeError("rejected original evidence")
                elif boundary == "domain":
                    verify.side_effect = RuntimeError("rejected domain")
                elif boundary == "fd":
                    live.return_value = {"changed": True}
                elif boundary == "mounted":
                    observe_mounted.side_effect = RuntimeError("rejected mounted proof")
                elif boundary == "final-fd":
                    live.side_effect = [evidence["live_disk"], {"changed": True}]
                else:
                    site.check_image.side_effect = [None, RuntimeError("rejected final image")]
                with self.assertRaises(RuntimeError):
                    recover_mounted_builder(Path("/private"), record, disk, domain, site, {}, {}, Path("/key"), save, {}, save_report)
                self.assertEqual(record, before)
                for mutation in (save, install, build, start):
                    mutation.assert_not_called()

    def test_inactive_started_guest_is_never_restarted_for_recovery(self):
        record, disk = installation_fixture("started")
        with patch("homelab_bootstrap.original_installation_evidence") as original, self.assertRaisesRegex(RuntimeError, "still-running"):
            recover_mounted_builder(Path("/private"), record, disk, SimpleNamespace(isActive=lambda: False),
                                    Mock(), {}, {}, Path("/key"), Mock(), {}, Mock())
        original.assert_not_called()

    def test_recovery_artifacts_are_rederived_from_stored_commit_and_cannot_be_substituted(self):
        record, _ = installation_fixture("started")
        intent = record["guests"]["builder"]["installation"]
        artifacts = intent["artifacts"]
        selections = {name: [name] for name in ("guard", "system", "installer")}
        with patch("homelab_install.artifact_selections", return_value=selections) as selected, \
             patch("homelab_install.evaluate_artifact", side_effect=lambda choice: artifacts[choice[0]]), \
             patch("homelab_install.guard_interpreter", return_value=artifacts["python"]):
            verify_artifacts(intent["descriptor"], artifacts, intent["revision"])
            selected.assert_called_once_with("builder", intent["descriptor"], "a" * 40)
            with self.assertRaisesRegex(RuntimeError, "committed contract"):
                verify_artifacts(intent["descriptor"], {**artifacts, "system": "/nix/store/" + "f" * 32 + "-wrong"}, intent["revision"])

    def test_stale_installer_identity_refuses_before_mounted_observer(self):
        record, disk = installation_fixture("started")
        observed = boot_identity(record)
        observed["boot_id"] = "88888888-8888-4888-8888-888888888888"
        with patch("homelab_install.private"), patch("homelab_install.tool_output", return_value="ssh-ed25519 fixture"), \
             patch("homelab_install.parse_identity", return_value=observed), patch("homelab_install.ssh_run"), \
             patch("homelab_install.observe_os") as remote, self.assertRaisesRegex(RuntimeError, "different installer"):
            observe_completed_installation(record, disk, {"ssh": {"operator": "ssh-ed25519 fixture"}}, Path("/key"), {"hosts": Path("/hosts")})
        remote.assert_not_called()


class OriginalJournalTests(unittest.TestCase):
    def setUp(self):
        self.state = Path("/private/operator-state")
        self.record, self.disk = installation_fixture("started")
        self.intent = self.record["guests"]["builder"]["installation"]
        self.intent["operation_id"] = "run-abcdefghij"
        self.roots = self.state / "lab/gcroots" / ("install-builder-" + "e" * 32)
        self.intent["artifacts"]["gcroots"] = str(self.roots)
        console = boot_identity(self.record)
        self.record["guests"]["builder"]["last_boot"] = console["boot_id"]
        self.directory = self.state / "operations/run-abcdefghij"
        self.report_path = self.directory / "lab-up-original.json"
        self.trust = self.state / "lab/installer-trust" / console["domain_uuid"] / console["boot_id"]
        self.documents = {
            self.directory / "record.json": dict(id="run-abcdefghij", operation="lab-up", status="incomplete",
                intent=f"Lab up; installers-only=False; revision {'a' * 40}; owned record {self.state / 'lab/record.json'}"),
            self.report_path: dict(operation_id="run-abcdefghij", action="up", status="needs-reconciliation",
                revision="a" * 40, lab_id=self.record["lab_id"], network_uuid=self.record["network"]["uuid"],
                guests=dict(builder=dict(uuid=console["domain_uuid"], console=console,
                    live_disk={"original": True}, installation=dict(phase="started", revision="a" * 40,
                                                                     artifacts=deepcopy(self.intent["artifacts"]))))),
            self.roots / "request.json": dict(revision="a" * 40, descriptor=deepcopy(self.intent["descriptor"])),
            self.trust / "identity.json": {name: value for name, value in console.items() if name not in ("status", "challenge")},
        }
        self.hosts = f"builder.lab.test,192.168.100.10 {console['ssh_host_key']}\n".encode()

    @contextmanager
    def original_files(self):
        with patch("homelab_install.private"), patch("homelab_install.read_json", side_effect=self.documents.__getitem__), \
             patch("homelab_install.read_bytes", side_effect=lambda _path: self.hosts), \
             patch("homelab_install.Path.glob", return_value=[self.report_path]), \
             patch("homelab_install.Path.exists", return_value=True), patch("homelab_install.check_gcroot", return_value=True), \
             patch("homelab_install.verify_artifacts") as artifacts:
            yield artifacts

    def test_existing_reconciled_run_and_build_request_retain_original_artifacts(self):
        with self.original_files() as artifacts:
            result = original_installation_evidence(self.state, self.record, self.disk)
        self.assertEqual(result["operation_id"], "run-abcdefghij")
        self.assertEqual(result["hosts"], self.trust / "known_hosts")
        artifacts.assert_called_once_with(self.intent["descriptor"], self.intent["artifacts"], "a" * 40)

    def test_unreconciled_or_wrong_original_operation_cannot_authorize_recovery(self):
        original = deepcopy(self.documents[self.directory / "record.json"])
        for field, value in (("status", "started"), ("status", "verified"), ("operation", "lab-down"),
                             ("id", "run-xxxxxxxxxx"), ("intent", "a different release or record")):
            self.documents[self.directory / "record.json"] = {**original, field: value}
            with self.subTest(field=field, value=value), self.original_files() as artifacts, self.assertRaises(RuntimeError):
                original_installation_evidence(self.state, self.record, self.disk)
            artifacts.assert_not_called()

    def test_changed_original_report_request_and_saved_trust_cannot_authorize_recovery(self):
        originals = deepcopy(self.documents)
        for change in ("report-revision", "report-guard", "request-descriptor", "saved-boot", "saved-hosts"):
            self.documents = deepcopy(originals)
            if change == "report-revision":
                self.documents[self.report_path]["revision"] = "b" * 40
            elif change == "report-guard":
                self.documents[self.report_path]["guests"]["builder"]["installation"]["artifacts"]["guard"] = "/wrong-guard"
            elif change == "request-descriptor":
                self.documents[self.roots / "request.json"]["descriptor"]["serial"] = "other-disk"
            elif change == "saved-boot":
                self.documents[self.trust / "identity.json"]["boot_id"] = "88888888-8888-4888-8888-888888888888"
            else:
                self.hosts = b"different pin\n"
            with self.subTest(change=change), self.original_files(), self.assertRaises(RuntimeError):
                original_installation_evidence(self.state, self.record, self.disk)


class RemoteRecoveryBoundaryTests(unittest.TestCase):
    def test_known_install_commands_refuse_but_benign_services_and_observer_argv_are_accepted(self):
        for argv in (["nixos-install", "--root", "/mnt"], ["bash", "-c", "exec /nix/store/example/bin/nixos-install --root /mnt"],
                     ["python3", "/nix/store/fixture-homelab-builder-guarded-disko"], ["nix-store", "--serve", "--write"]):
            with self.subTest(argv=argv):
                self.assertTrue(installation_process(argv))
        for argv in (["systemd-journald"], ["sshd-session"], ["nix-daemon", "--daemon"], ["python3", "-", json.dumps({"guard": "/nix/store/fixture-homelab-builder-guarded-disko"})]):
            with self.subTest(argv=argv):
                self.assertFalse(installation_process(argv))

    def test_lock_and_final_quiescence_failure_never_return_successful_mounted_proof(self):
        @contextmanager
        def proof(_expected):
            yield
            raise RuntimeError("writer appeared")

        with patch("homelab_observe_os.completed_installation", side_effect=proof), \
             patch("homelab_observe_os.observe_root", return_value={}), self.assertRaisesRegex(RuntimeError, "writer appeared"):
            observe({"recover_started": True})

    def test_successful_new_install_does_not_require_a_recovery_journal_or_consumed_lock(self):
        with patch("homelab_observe_os.completed_installation") as recovery, patch("homelab_observe_os.observe_root", return_value={"root": "/mnt"}):
            self.assertEqual(observe({"root": "/mnt"}), {"root": "/mnt"})
        recovery.assert_not_called()

    def test_remote_observer_rejection_is_distinct_from_ssh_transport_and_never_prints_output(self):
        descriptor = dict(domain_uuid="domain", role="builder")
        for code, message in ((1, "Authenticated remote"), (255, "Pinned installed-system SSH")):
            with patch("homelab_install.ssh_result", return_value=SimpleNamespace(returncode=code, stdout=b"private fixture", stderr=b"private fixture")), \
                 self.subTest(code=code), self.assertRaisesRegex(RuntimeError, message) as caught:
                observe_os([], "builder.lab.test", descriptor, {}, "192.168.100.1")
            self.assertNotIn("private fixture", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
