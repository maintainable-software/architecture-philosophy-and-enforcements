"""Isolated bootstrap failure boundaries; never contact libvirt, SSH or enrolled keys."""

from contextlib import nullcontext
from copy import deepcopy
import os
import json
from pathlib import Path
import stat
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from homelab_bootstrap import handoff_installed, require_up_state, start_installed, verify_installed
from homelab_domain import domain_xml, verify_domain_xml
from homelab_install import descriptor_for, validate_installation
from homelab_install_transport import install_over_forward, stage_identity
from homelab_installer_ssh import ssh_options
from homelab_observe_os import in_root, network_identity
from homelab_ssh_proxy import relay
from test_homelab_lifecycle import boot_identity, fixture


def installation_fixture(phase="verified"):
    record, disk = fixture()
    for guest in record["guests"].values():
        guest["mode"] = "installer"
    guest = record["guests"]["builder"]
    descriptor = descriptor_for(record, "builder", disk, boot_identity(record))
    artifacts = dict(system="/nix/store/" + "a" * 32 + "-system-a", guard="/nix/store/" + "b" * 32 + "-guard",
                     python="/nix/store/" + "c" * 32 + "-python/bin/python3",
                     installer="/nix/store/" + "d" * 32 + "-nixos-anywhere")
    proof = dict(root="/mnt", system=artifacts["system"], revision="a" * 40, domain_uuid=guest["uuid"],
                 boot_id=descriptor["boot_id"], host_key_verified=True, age_recipient_verified=True,
                 permissions_verified=True, bootloader_verified=True)
    guest["installation"] = dict(phase=phase, descriptor=descriptor, artifacts=artifacts,
                                 revision="a" * 40, mounted=proof, marker="e" * 32)
    if phase == "booted":
        guest["mode"] = "installed"
    return record, disk


class InstallationIntentTests(unittest.TestCase):
    def test_allocation_readiness_cannot_make_a_started_installation_retryable(self):
        record, disk = installation_fixture("started")
        disk["phase"] = "ready"
        validate_installation(record["guests"]["builder"], "builder", disk, record)
        with self.assertRaisesRegex(RuntimeError, "No formatting retry"):
            require_up_state(record, installers_only=False)
        with self.assertRaisesRegex(RuntimeError, "installation intent"):
            require_up_state(record, installers_only=True)

    def test_installers_only_refuses_verified_and_installed_roles(self):
        for phase in ("verified", "handoff", "booted"):
            record, _ = installation_fixture(phase)
            with self.subTest(phase=phase), self.assertRaisesRegex(RuntimeError, "installation intent"):
                require_up_state(record, installers_only=True)
            require_up_state(record, installers_only=False)

    def test_handoff_requires_actual_successful_mounted_system_evidence(self):
        record, disk = installation_fixture()
        for field in ("host_key_verified", "age_recipient_verified", "permissions_verified", "bootloader_verified"):
            changed = deepcopy(record)
            changed["guests"]["builder"]["installation"]["mounted"][field] = False
            with self.subTest(field=field), self.assertRaisesRegex(RuntimeError, "mounted-system evidence"):
                validate_installation(changed["guests"]["builder"], "builder", disk, changed)

    def test_handoff_intent_is_saved_before_inactive_disk_only_redefinition(self):
        record, disk = installation_fixture()
        guest = record["guests"]["builder"]
        installer = SimpleNamespace(profile="installer", isActive=lambda: False)
        installed = SimpleNamespace(profile="installed", isActive=lambda: False)
        events = []
        conn = Mock()

        def define(xml):
            self.assertEqual(guest["installation"]["phase"], "handoff")
            self.assertEqual(guest["mode"], "installer")
            tree = ET.fromstring(xml)
            self.assertEqual(len(tree.findall("./devices/disk")), 1)
            self.assertEqual(tree.find("./devices/disk/boot").attrib, dict(order="1"))
            events.append("define")
            return installed

        conn.defineXML.side_effect = define
        with patch("homelab_bootstrap.verify_domain", side_effect=lambda domain, *_: domain.profile), \
             patch("homelab_bootstrap.stop_gracefully", side_effect=lambda *_: events.append("shutdown")):
            result = handoff_installed(conn, installer, record, "builder", disk, dict(uid=0, gid=0),
                                       lambda: events.append("save:" + guest["mode"] + ":" + guest["installation"]["phase"]))
        self.assertIs(result, installed)
        self.assertEqual(events, ["shutdown", "save:installer:handoff", "define", "save:installed:handoff"])

    def test_started_or_failed_shutdown_never_redefines_a_domain(self):
        for phase in ("started", "verified"):
            record, disk = installation_fixture(phase)
            conn = Mock()
            with patch("homelab_bootstrap.verify_domain", return_value="installer"), \
                 patch("homelab_bootstrap.stop_gracefully", side_effect=RuntimeError("shutdown failed")), \
                 self.subTest(phase=phase), self.assertRaises(RuntimeError):
                handoff_installed(conn, Mock(), record, "builder", disk, dict(uid=0, gid=0), Mock())
            conn.defineXML.assert_not_called()

    def test_routine_installed_verification_accepts_a_later_generation_without_recreating_marker(self):
        record, _ = installation_fixture("booted")
        record["configuration"]["network"]["gateway"] = "192.168.100.1"
        observed = dict(system="/nix/store/" + "f" * 32 + "-system-b", revision="b" * 40)
        with patch("homelab_bootstrap.permanent_hosts", return_value=Path("/private/hosts")), \
             patch("homelab_bootstrap.observe_os", return_value=observed) as observe, \
             patch("homelab_bootstrap.ssh_result", return_value=SimpleNamespace(returncode=255, stderr=b"Permission denied (publickey).")), \
             patch("homelab_bootstrap.ssh_run", return_value="persistent-marker-verified\n") as remote:
            result = verify_installed(Path("/private"), record, "builder", {}, Path("/private/key"), Mock())
        self.assertIsNone(observe.call_args.kwargs["artifacts"])
        self.assertIsNone(observe.call_args.kwargs["revision"])
        self.assertNotIn(b"O_CREAT", remote.call_args.kwargs["input_data"])
        self.assertEqual(result["revision"], "b" * 40)


class InstalledDomainTests(unittest.TestCase):
    def test_installed_profile_has_no_media_and_rejects_reintroduced_media_or_other_serial(self):
        record, disk = installation_fixture("booted")
        xml = domain_xml(record, "builder", disk, dict(uid=0, gid=0))
        verify_domain_xml(xml, record, "builder", disk, dict(uid=0, gid=0))
        for change in ("media", "serial", "boot", "path"):
            tree = ET.fromstring(xml)
            if change == "media":
                ET.SubElement(tree.find("devices"), "disk", type="file", device="cdrom")
            elif change == "serial":
                tree.find("./devices/disk/serial").text = "hbk-other"
            elif change == "boot":
                tree.find("./devices/disk/boot").set("order", "2")
            else:
                tree.find("./devices/disk/source").set("file", "/real/path.qcow2")
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                verify_domain_xml(ET.tostring(tree), record, "builder", disk, dict(uid=0, gid=0))

    def test_installed_cold_start_checks_integrity_without_zero_data_scan(self):
        record, disk = installation_fixture("booted")
        active = [False]
        domain = SimpleNamespace(isActive=lambda: active[0], state=lambda _: (1, 1))
        site = Mock()
        site.image.return_value = nullcontext(77)
        with patch("homelab_bootstrap.verify_domain"), patch("homelab_bootstrap.inspect_image") as inspect, \
             patch("homelab_bootstrap.start_from_descriptor", side_effect=lambda *_: active.__setitem__(0, True)), \
             patch("homelab_bootstrap.observe_descriptor_disk", return_value={"fd": True}):
            self.assertEqual(start_installed(domain, record, "builder", disk, site, {}), {"fd": True})
        inspect.assert_called_once_with(disk, 77, fresh=False)


class FirstInstallTransportTests(unittest.TestCase):
    def test_wrong_trust_refuses_before_creating_staging_or_reading_role_identities(self):
        with patch("homelab_install_transport.temporary_tree") as temporary, \
             patch("homelab_install_transport.stage_identity") as stage, self.assertRaisesRegex(RuntimeError, "wrong pin"):
            install_over_forward(hostname="builder.lab.test", known_hosts=Path("/hosts"), key=Path("/key"),
                                 manifest={}, descriptor={}, sources={}, artifacts={}, log_path=Path("/log"),
                                 preflight=Mock(side_effect=RuntimeError("wrong pin")), begin=Mock(), observe=Mock())
        temporary.assert_not_called()
        stage.assert_not_called()

    def test_payload_preserves_public_directory_modes_and_restricts_only_secret_files(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            sources = {}
            for role in ("host", "age"):
                source = root / role
                source.write_bytes(b"synthetic-private-fixture\n")
                source.chmod(0o600)
                sources[role] = source
            manifest = dict(ssh=dict(builder_host="ssh-ed25519 EXPECTED"), age=dict(builder="age1fixture"))
            with patch("homelab_install_transport.tool_output", side_effect=["ssh-ed25519 EXPECTED", "age1fixture"]):
                payload = stage_identity(root, sources, manifest, "builder")
            for path in ("", "etc", "etc/ssh", "var", "var/lib"):
                self.assertEqual(stat.S_IMODE((payload / path).stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE((payload / "var/lib/sops-nix").stat().st_mode), 0o700)
            for path in ("etc/ssh/ssh_host_ed25519_key", "var/lib/sops-nix/key.txt"):
                self.assertEqual(stat.S_IMODE((payload / path).stat().st_mode), 0o600)

    def test_consumed_intent_precedes_exact_disk_install_phases_and_every_transfer_uses_fixed_proxy(self):
        events = []
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            forward = dict(options=["fixed-ssh"], proxy="/fixed/proxy", path="/fixed/bin", process=Mock(poll=lambda: None))
            child = Mock(wait=lambda **_: 0, poll=lambda: 0)
            args = dict(hostname="builder.lab.test", known_hosts=root / "hosts", key=root / "key", manifest={},
                        descriptor=dict(role="builder"), sources={}, artifacts=dict(guard="/guard", system="/system", installer="/installer"),
                        log_path=root / "install.log", preflight=lambda *_: events.append("preflight"),
                        begin=lambda: events.append("intent"), observe=lambda *_: events.append("observe"))
            with patch("homelab_install_transport.temporary_tree", side_effect=lambda **_: nullcontext(root)), \
                 patch("homelab_install_transport.verified_forward", return_value=nullcontext(forward)), \
                 patch("homelab_install_transport.stage_identity", return_value=root / "payload"), \
                 patch("homelab_install_transport.subprocess.Popen", side_effect=lambda *a, **k: (events.append("spawn"), child)[1]) as spawn:
                install_over_forward(**args)
            self.assertEqual(events, ["preflight", "preflight", "intent", "spawn", "observe"])
            argv = spawn.call_args.args[0]
            self.assertEqual(argv[argv.index("--phases") + 1], "disko,install")
            self.assertEqual(argv[argv.index("--store-paths") + 1:argv.index("--store-paths") + 3], ["/guard", "/system"])
            self.assertIn("--no-substitute-on-destination", argv)
            self.assertIn("ProxyCommand=/fixed/proxy", argv)
            self.assertEqual(spawn.call_args.kwargs["env"]["TMPDIR"], str(root))
            self.assertFalse(any(value in argv for value in ("--copy-host-keys", "--debug", "--force-kexec", "--flake")))

    def test_outer_forwarding_is_explicit_and_inner_pin_precedes_upstream_permissive_options(self):
        outer = ssh_options(Path("/hosts"), Path("/key"), forwarding=True)
        inner = ssh_options(Path("/hosts"), Path("/key"), proxy="/fixed/proxy", host_alias="builder.lab.test")
        self.assertIn("ClearAllForwardings=no", outer)
        self.assertIn("ClearAllForwardings=yes", inner)
        combined = inner + ["-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null"]
        self.assertLess(combined.index("StrictHostKeyChecking=yes"), combined.index("StrictHostKeyChecking=no"))
        self.assertIn("ProxyCommand=/fixed/proxy", inner)
        self.assertIn("RequestTTY=no", inner)

    def test_replaced_unix_socket_is_refused_before_any_stream_relay(self):
        info = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o600, st_uid=os.geteuid(), st_dev=1, st_ino=2)
        peer = Mock()
        peer.getsockopt.return_value = struct.pack("3i", 999, os.geteuid(), os.getegid())
        with patch("homelab_ssh_proxy.os.lstat", return_value=info), \
             patch("homelab_ssh_proxy.socket.socket", return_value=nullcontext(peer)), \
             patch("homelab_ssh_proxy.selectors.DefaultSelector") as selector, self.assertRaisesRegex(RuntimeError, "authenticated session"):
            relay("/private/socket", 123)
        selector.assert_not_called()
        peer.sendall.assert_not_called()


class MountedRootObservationTests(unittest.TestCase):
    def test_installed_network_projection_retains_mac_and_filters_ipv6_in_python(self):
        descriptor = dict(mac="52:54:00:11:22:33", ipv4="192.168.100.10")

        def query(*args):
            if "route" in args:
                return json.dumps([dict(gateway="192.168.100.1", dev="enp1s0")])
            link = dict(ifname="enp1s0", address=descriptor["mac"], addr_info=[
                dict(family="inet6", scope="global", local="2001:db8::10"),
                dict(family="inet", scope="global", local=descriptor["ipv4"]),
            ])
            if "-4" in args:
                del link["address"]
            return json.dumps([link])

        with patch("homelab_observe_os.command", side_effect=query):
            self.assertEqual(network_identity(descriptor, "192.168.100.1"),
                             ("enp1s0", "52:54:00:11:22:33", "192.168.100.10"))

    def test_absolute_installed_symlink_is_resolved_inside_mounted_root(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / "nix/var/nix/profiles").mkdir(parents=True)
            (root / "nix/var/nix/profiles/system").symlink_to("/nix/store/installed-system")
            self.assertEqual(in_root(root, "/nix/var/nix/profiles/system"), root / "nix/store/installed-system")
            (root / "escape").symlink_to("../outside")
            with self.assertRaisesRegex(RuntimeError, "escapes"):
                in_root(root, "/escape")


if __name__ == "__main__":
    unittest.main()
