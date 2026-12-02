"""Public bundle export and normal installed-account permission regressions."""

import hashlib
from contextlib import redirect_stdout
import fcntl
from io import BytesIO
from io import StringIO
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import homelab_builder_release as builder_release
import homelab_os_bundle as transport
import homelab_os_dispatch as native
from homelab_os_dispatch import service_command, verified_bundle_snapshot
from homelab_os_remote import REGISTER


def descriptor_for(data, revision='a' * 40):
    return dict(schema_version=1, revision=revision, enrollment_id='synthetic-enrollment',
                lock_sha256='b' * 64, inventory_sha256='c' * 64,
                public_sha256={name: 'd' * 64 for name in builder_release.PUBLIC_FILES},
                bundle_bytes=len(data), bundle_sha256=hashlib.sha256(data).hexdigest())


class PublicExportTests(unittest.TestCase):
    def test_operator_snapshot_compares_descriptor_and_stream_before_using_bundle(self):
        data = b'public Git bundle fixture'
        original = descriptor_for(data)
        contract = dict(manifest={'enrollment_id': 'synthetic-enrollment'},
                        public_sha256=original['public_sha256'], inventory_sha256='c' * 64)
        cases = [('valid', original, data, None),
                 ('wrong-full-commit', dict(original, revision='e' * 40), data, 'full commit'),
                 ('different-enrollment', dict(original, enrollment_id='other'), data, 'different target'),
                 ('truncated', original, data[:-1], 'length differs'),
                 ('trailing', original, data + b'!', 'length differs'),
                 ('changed-digest', original, b'X' + data[1:], 'digest differs'),
                 ('over-limit', dict(original, bundle_bytes=transport.MAX_BUNDLE + 1), data, 'export bound')]
        for label, descriptor, payload, failure in cases:
            frame = json.dumps(descriptor).encode() + b'\n' + payload
            def export(arguments, **kwargs):
                self.assertEqual(arguments[:5], ['/run/wrappers/bin/sudo', '-n', '-u', 'build', '--'])
                kwargs['stdout'].write(frame)
                return SimpleNamespace(returncode=0)
            with self.subTest(label=label), tempfile.TemporaryDirectory() as name, \
                 patch.object(transport, 'export_command', return_value=[
                     '/run/wrappers/bin/sudo', '-n', '-u', 'build', '--',
                     '/nix/store/immutable/bin/homelab-os', 'export-bundle', 'a' * 40]), \
                 patch.object(transport.subprocess, 'run', side_effect=export):
                if failure:
                    with self.assertRaisesRegex(RuntimeError, failure):
                        transport.receive_bundle('a' * 40, contract, Path(name))
                else:
                    bundle, received = transport.receive_bundle('a' * 40, contract, Path(name))
                    self.assertEqual(bundle.read_bytes(), data)
                    self.assertEqual(received, original)
                    self.assertEqual(bundle.stat().st_mode & 0o777, 0o600)

    def test_invalid_revision_is_refused_before_any_release_path_is_opened(self):
        with patch.object(transport.os, 'open') as opened, self.assertRaisesRegex(RuntimeError, 'full target commit'):
            transport.export_bundle('../other', BytesIO())
        opened.assert_not_called()

    def test_export_command_requires_root_owned_immutable_installed_code(self):
        with tempfile.TemporaryDirectory() as name, patch.object(transport, 'ENTRY', Path(name) / 'homelab-os'), \
             self.assertRaises((OSError, RuntimeError)):
            # A user-created arbitrary helper cannot become the sudo target.
            transport.export_command('a' * 40)

    def test_service_uses_setuid_wrapper_and_holds_registration_lock_for_worker_lifetime(self):
        arguments = service_command('/nix/store/immutable/bin/homelab-os', 'deploy', {'revision': 'a' * 40})
        self.assertEqual(arguments[0], '/run/wrappers/bin/sudo')
        start = arguments.index('--') + 1
        self.assertEqual(arguments[start:start + 4], ['/run/current-system/sw/bin/flock', '--shared', '--nonblock',
                                                     '/var/lib/homelab/commands/.registration.lock'])


@unittest.skipUnless(os.geteuid() == 0 and hasattr(os, 'fork'), 'Requires isolated root with two synthetic UIDs')
class InstalledAccountPermissionTests(unittest.TestCase):
    def as_account(self, uid, gid, action):
        incoming, outgoing = os.pipe()
        child = os.fork()
        if child == 0:
            os.close(incoming)
            try:
                os.setgroups([])
                os.setgid(gid)
                os.setuid(uid)
                action()
            except BaseException as error:
                os.write(outgoing, repr(error).encode()[:2048])
                os._exit(1)
            os._exit(0)
        os.close(outgoing)
        with os.fdopen(incoming, 'rb') as stream:
            message = stream.read(2048).decode()
        _, status = os.waitpid(child, 0)
        self.assertEqual(status, 0, message)

    def test_operator_without_release_group_verifies_exact_snapshot_from_build_export(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            root.chmod(0o755)
            repository = root / 'source'
            repository.mkdir()
            enrollment = repository / 'infra/targets/lab/enrollment'
            enrollment.mkdir(parents=True)
            public = {key: ('public-' + key).encode() for key in builder_release.PUBLIC_FILES}
            for key, data in public.items():
                (enrollment / key).write_bytes(data)
            lock, inventory = b'{"version":7}\n', b'{"synthetic":true}\n'
            (repository / 'flake.lock').write_bytes(lock)
            (repository / 'infra/lab').mkdir()
            (repository / 'infra/lab/installers.json').write_bytes(inventory)
            # This committed file must remain data throughout public export and Git validation.
            (repository / 'untrusted.py').write_text('raise RuntimeError("mutable source executed")\n')
            clean = dict(PATH=os.environ['PATH'], HOME=str(root), LC_ALL='C', GIT_CONFIG_NOSYSTEM='1',
                         GIT_CONFIG_GLOBAL='/dev/null', GIT_NO_REPLACE_OBJECTS='1', GIT_TERMINAL_PROMPT='0')
            real_run = subprocess.run
            def git(*args):
                return real_run(['git', '-C', str(repository), *args], check=True, capture_output=True,
                                env=clean).stdout.decode().strip()
            git('init', '--initial-branch=nixos-project-setup')
            git('add', '.')
            git('-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-m', 'public fixture')
            revision = git('rev-parse', 'HEAD')
            releases = root / 'releases'
            release = releases / revision
            release.mkdir(parents=True)
            git('bundle', 'create', str(release / 'source.bundle'), 'refs/heads/nixos-project-setup')
            descriptor = descriptor_for((release / 'source.bundle').read_bytes(), revision)
            descriptor.update(lock_sha256=hashlib.sha256(lock).hexdigest(),
                              inventory_sha256=hashlib.sha256(inventory).hexdigest(),
                              public_sha256={key: hashlib.sha256(data).hexdigest() for key, data in public.items()})
            (release / 'source.json').write_text(json.dumps(descriptor))
            build_uid, build_gid, operator_uid, operator_gid = 1001, 1001, 1002, 1002
            for path in (releases, release):
                os.chown(path, build_uid, build_gid)
                path.chmod(0o750)
            for path in (release / 'source.bundle', release / 'source.json'):
                os.chown(path, build_uid, build_gid)
                path.chmod(0o640)
            with (root / 'public-export').open('wb') as output:
                def export_as_build():
                    with patch.object(transport, 'RELEASES', releases), \
                         patch.object(transport.pwd, 'getpwuid', return_value=SimpleNamespace(pw_name='build', pw_gid=build_gid)):
                        transport.export_bundle(revision, output)
                self.as_account(build_uid, build_gid, export_as_build)
            frame = (root / 'public-export').read_bytes()
            private = root / 'operator'
            private.mkdir(mode=0o700)
            os.chown(private, operator_uid, operator_gid)
            contract = dict(manifest={'enrollment_id': 'synthetic-enrollment'},
                            public_sha256=descriptor['public_sha256'], inventory_sha256=descriptor['inventory_sha256'])
            arguments = ['/run/wrappers/bin/sudo', '-n', '-u', 'build', '--',
                         '/nix/store/immutable/bin/homelab-os', 'export-bundle', revision]
            def verify_as_operator():
                with self.assertRaises(PermissionError):
                    (release / 'source.bundle').read_bytes()
                def exported(command, **kwargs):
                    if command[0] == '/run/wrappers/bin/sudo':
                        self.assertEqual(command, arguments)
                        kwargs['stdout'].write(frame)
                        return SimpleNamespace(returncode=0)
                    return real_run(command, **kwargs)
                with patch.object(transport, 'export_command', return_value=arguments), \
                     patch.object(transport, 'environment', return_value=clean), \
                     patch.object(builder_release, 'environment', return_value=clean), \
                     patch.object(transport.subprocess, 'run', side_effect=exported):
                    with verified_bundle_snapshot(revision, contract, private) as snapshot:
                        self.assertEqual((snapshot / 'flake.lock').read_bytes(), lock)
                        self.assertIn('mutable source executed', (snapshot / 'untrusted.py').read_text())
                    self.assertEqual((private / 'source.bundle').stat().st_uid, operator_uid)
                    self.assertEqual((private / 'source.bundle').stat().st_mode & 0o777, 0o600)
            self.as_account(operator_uid, operator_gid, verify_as_operator)


@unittest.skipUnless(os.geteuid() == 0, 'Requires isolated root for root-owned registration files')
class RegistrationRefreshTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = self.root / 'store'
        self.store.mkdir()
        self.commands = self.root / 'commands'
        self.commands.mkdir(mode=0o755)
        self.commands.chmod(0o755)
        self.nar_hash = 'sha256-' + 'A' * 43 + '='
        self.omit_source = False
        self.old = self.runner('1' * 32 + '-homelab-os', 'a' * 40, legacy=True)
        self.new = self.runner('2' * 32 + '-homelab-os', 'c' * 40)
        self.old_request = dict(runner=str(self.old[0]), enrollment_id='synthetic-enrollment',
                                public_sha256=self.old[1]['public_sha256'])
        (self.commands / 'registration.json').write_text(json.dumps(self.old_request))
        (self.commands / 'homelab-os').symlink_to(self.old[0] / 'bin/homelab-os')
        (self.commands / 'runner').symlink_to(self.old[0])
        (self.commands / 'justfile').write_text(
            'set shell := ["bash", "-euo", "pipefail", "-c"]\nset positional-arguments\n'
            'deploy target revision:\n    @/var/lib/homelab/commands/homelab-os dispatch "$1" "$2"\n')
        self.request = dict(runner=str(self.new[0]), contract=self.new[1], enrollment_id='synthetic-enrollment',
                            public_sha256=self.new[1]['public_sha256'])
        self.active = b'inactive\n'
        self.roots = []

    def runner(self, name, revision, *, legacy=False):
        path = self.store / name
        (path / 'bin').mkdir(parents=True)
        (path / 'bin/homelab-os').write_text('immutable fixture executable')
        (path / 'bin/homelab-os').chmod(0o555)
        (path / 'bin').chmod(0o555)
        path.chmod(0o555)
        contract = dict(schema_version=1, target='lab', descriptor=None, revision=revision, command_revision=revision,
                        manifest={'enrollment_id': 'synthetic-enrollment'}, inventory_sha256='c' * 64,
                        public_sha256={key: 'd' * 64 for key in builder_release.PUBLIC_FILES})
        if not legacy:
            source = self.store / ('3' * 32 + '-source')
            source.mkdir(mode=0o555)
            source.chmod(0o555)
            contract.update(command_source=str(source), command_nar_hash=self.nar_hash)
        contract_path = self.store / (name + '-homelab-os-contract.json')
        contract_path.write_text(json.dumps(contract))
        contract_path.chmod(0o444)
        return path, contract

    def register(self):
        def commands(arguments, **kwargs):
            if arguments[0].endswith('/systemctl'):
                return SimpleNamespace(stdout=self.active)
            if arguments[1:3] == ['--query', '--references']:
                path = arguments[3] + '-homelab-os-contract.json'
                contract = json.loads(Path(path).read_text())
                refs = [path]
                if 'command_source' in contract and not self.omit_source:
                    refs.append(contract['command_source'])
                return SimpleNamespace(stdout=('\n'.join(refs) + '\n').encode())
            if arguments[1:3] == ['hash', 'path']:
                return SimpleNamespace(stdout=(self.nar_hash + '\n').encode())
            self.assertEqual(arguments[1], '--add-root')
            self.roots.append(arguments[2])
            Path(arguments[2]).symlink_to(arguments[-1])
            return SimpleNamespace(stdout=b'')
        # Only absolute fixture roots are relocated; the registration algorithm
        # and fixed privileged command arguments are the production artifact.
        script = REGISTER.replace('/nix/store/', str(self.store) + '/').replace(
            "pathlib.Path('/var/lib/homelab/commands')", 'pathlib.Path(' + repr(str(self.commands)) + ')')
        output = StringIO()
        namespace = {'__name__': '__main__'}
        with patch('sys.argv', ['register', json.dumps(self.request)]), \
             patch('subprocess.run', side_effect=commands), redirect_stdout(output):
            try:
                exec(script, namespace)
            finally:
                if 'lock' in namespace:
                    os.close(namespace['lock'])
        return json.loads(output.getvalue())

    def test_command_refresh_preserves_legacy_registration_runner_and_roots_both_generations(self):
        self.assertEqual(self.register(), self.request)
        self.assertEqual((self.commands / 'homelab-os').resolve(), self.new[0] / 'bin/homelab-os')
        self.assertEqual((self.commands / 'runner').resolve(), self.new[0])
        self.assertEqual(json.loads((self.commands / 'registration.json').read_text()), self.request)
        self.assertEqual({Path(path).resolve() for path in self.roots}, {self.old[0], self.new[0]})

    def test_native_dispatch_uses_only_registered_contract_links_and_source_references(self):
        self.register()
        contract_path = Path(str(self.new[0]) + '-homelab-os-contract.json')
        fullmatch = re.fullmatch
        def relocated_pattern(pattern, value, *args, **kwargs):
            return fullmatch(pattern.replace('/nix/store/', re.escape(str(self.store)) + '/'), value, *args, **kwargs)
        def command(*arguments):
            if arguments[:3] == ('nix-store', '--query', '--references'):
                refs = [str(contract_path)]
                if not self.omit_source:
                    refs.append(self.new[1]['command_source'])
                return '\n'.join(refs)
            self.assertEqual(arguments[:5], ('nix', 'hash', 'path', '--type', 'sha256'))
            return self.nar_hash
        with patch.object(native, 'COMMANDS', self.commands), patch.object(re, 'fullmatch', relocated_pattern), \
             patch.object(native, 'command', side_effect=command), \
             patch.object(native, 'read_contract', side_effect=lambda path: json.loads(Path(path).read_text())):
            with native.registered_command_source(self.new[1], contract_path) as reference:
                self.assertIn('?rev=' + 'c' * 40 + '&narHash=', reference)
                with (self.commands / '.registration.lock').open('rb') as lock:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError, 'root registration'):
                with native.registered_command_source(dict(self.new[1], command_revision='d' * 40), contract_path):
                    self.fail('Foreign command contract reached native work')
            self.omit_source = True
            with self.assertRaisesRegex(RuntimeError, 'exact command source and contract'):
                with native.registered_command_source(self.new[1], contract_path):
                    self.fail('Unreferenced command source reached native work')
            self.omit_source = False
            (self.commands / 'runner').unlink()
            (self.commands / 'runner').symlink_to(self.old[0])
            with self.assertRaisesRegex(RuntimeError, 'registration links differ'):
                with native.registered_command_source(self.new[1], contract_path):
                    self.fail('Foreign command runner reached native work')

    def rewrite_new_contract(self):
        path = Path(str(self.new[0]) + '-homelab-os-contract.json')
        path.chmod(0o600)
        path.write_text(json.dumps(self.new[1]))
        path.chmod(0o444)

    def test_new_registration_without_command_source_binding_is_refused_without_changing_legacy(self):
        self.new[1].pop('command_source')
        self.rewrite_new_contract()
        with self.assertRaises(KeyError):
            self.register()
        self.assertEqual((self.commands / 'runner').resolve(), self.old[0])
        self.assertEqual(self.roots, [])

    def test_unknown_command_source_is_refused_before_changing_registration(self):
        self.new[1]['command_source'] = str(self.store / ('4' * 32 + '-source'))
        self.rewrite_new_contract()
        with self.assertRaises(FileNotFoundError):
            self.register()
        self.assertEqual((self.commands / 'runner').resolve(), self.old[0])
        self.assertEqual(self.roots, [])

    def test_source_absent_from_immutable_runner_references_is_refused(self):
        self.omit_source = True
        with self.assertRaises(AssertionError):
            self.register()
        self.assertEqual((self.commands / 'runner').resolve(), self.old[0])
        self.assertEqual(self.roots, [])

    def test_different_recursive_source_nar_hash_is_refused(self):
        self.new[1]['command_nar_hash'] = 'sha256-' + 'B' * 42 + 'A='
        self.rewrite_new_contract()
        with self.assertRaises(AssertionError):
            self.register()
        self.assertEqual((self.commands / 'runner').resolve(), self.old[0])
        self.assertEqual(self.roots, [])

    def test_active_operation_refuses_refresh_before_replacing_registration(self):
        self.active = b'activating\n'
        with self.assertRaises(AssertionError):
            self.register()
        self.assertEqual((self.commands / 'homelab-os').resolve(), self.old[0] / 'bin/homelab-os')
        self.assertEqual(json.loads((self.commands / 'registration.json').read_text()), self.old_request)
        self.assertEqual(self.roots, [])

    def test_worker_shared_lock_refuses_registration_even_before_unit_state_check(self):
        lock = self.commands / '.registration.lock'
        lock.touch(mode=0o644)
        with lock.open('rb') as stream:
            fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                self.register()
        self.assertEqual((self.commands / 'homelab-os').resolve(), self.old[0] / 'bin/homelab-os')
        self.assertEqual(self.roots, [])

    def test_conflicting_previous_link_is_preserved_and_refused(self):
        (self.commands / 'homelab-os').unlink()
        (self.commands / 'homelab-os').symlink_to(self.new[0] / 'bin/homelab-os')
        with self.assertRaises(AssertionError):
            self.register()
        self.assertEqual(json.loads((self.commands / 'registration.json').read_text()), self.old_request)
        self.assertEqual(self.roots, [])

    def test_request_cannot_misdescribe_the_immutable_runner(self):
        self.request['contract'] = dict(self.new[1], revision='e' * 40)
        with self.assertRaises(AssertionError):
            self.register()
        self.assertEqual((self.commands / 'homelab-os').resolve(), self.old[0] / 'bin/homelab-os')
        self.assertEqual(self.roots, [])


if __name__ == '__main__':
    unittest.main()
