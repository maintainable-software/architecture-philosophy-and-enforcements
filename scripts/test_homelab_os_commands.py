"""Installed helper and independent command/target bindings, using local fixtures."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import re
import runpy
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import homelab_os_activate as activation
import homelab_os_dispatch as dispatch
import homelab_os_remote as remote
from homelab_os_build import command_reference


B = 'a923c1f029c43be0f122856e1005da63992005d5'
SYSTEM_B = '/nix/store/y16ygnay61dbvb2v7izicb4v86h8ji9y-nixos-system-app-26.11.20261201.3fa8acb'


@unittest.skipUnless(os.geteuid() == 0, 'Requires isolated root for root-owned installed-helper fixtures')
class InstalledActivationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = self.root / 'store'
        self.executable = self.store / ('ywaish98dd0c9rq0njnl01h8nnw3l7na-homelab-activate/bin/homelab-activate')
        self.executable.parent.mkdir(parents=True)
        self.executable.write_text('#!/bin/false\n')
        for path in (self.executable, self.executable.parent, self.executable.parent.parent):
            path.chmod(0o555)
        self.alias = self.root / 'run/current-system/sw/bin/homelab-activate'
        self.alias.parent.mkdir(parents=True)
        self.alias.symlink_to(self.executable)
        original_lstat = Path.lstat

        def relocated_ancestor(path):
            info = original_lstat(path)
            if path == self.root.parent:
                # The fixed production /run ancestry is not under /tmp. Only
                # this fixture ancestor's mode is relocated; helper metadata is real.
                values = list(info)
                values[0] = stat.S_IFDIR | 0o755
                return os.stat_result(values)
            return info

        for patcher in (patch.object(activation, 'INSTALLED', self.alias),
                        patch.object(activation, 'HELPER', re.compile(
                            re.escape(str(self.store)) + activation.HELPER.pattern.removeprefix('/nix/store'))),
                        patch.object(Path, 'lstat', relocated_ancestor)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_installed_alias_is_resolved_before_sudo_policy_and_exec_for_both_exact_actions(self):
        for action in ('switch', 'reboot'):
            with self.subTest(action=action), redirect_stdout(StringIO()), \
                 patch.object(activation.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as policy, \
                 patch.object(activation.os, 'execv') as execute:
                activation.activate(action, SYSTEM_B, B)
            arguments = [str(self.executable), action, SYSTEM_B, B]
            self.assertEqual(policy.call_args.args[0], ['/run/wrappers/bin/sudo', '-n', '-l', '--', *arguments])
            execute.assert_called_once_with('/run/wrappers/bin/sudo',
                                            ['/run/wrappers/bin/sudo', '-n', '--', *arguments])
            self.assertNotIn(str(self.alias), policy.call_args.args[0])

    def test_policy_denial_never_executes_activation(self):
        with redirect_stdout(StringIO()), \
             patch.object(activation.subprocess, 'run', return_value=SimpleNamespace(returncode=1)), \
             patch.object(activation.os, 'execv') as execute, \
             self.assertRaisesRegex(RuntimeError, 'not permitted by sudo'):
            activation.activate('switch', SYSTEM_B, B)
        execute.assert_not_called()

    def test_unsafe_helper_metadata_is_rejected_before_any_sudo_call(self):
        for label, mode, owner in (('writable', 0o755, 0), ('unowned', 0o555, 1001), ('nonexecutable', 0o444, 0)):
            with self.subTest(label=label), patch.object(activation.subprocess, 'run') as policy:
                self.executable.chmod(mode)
                os.chown(self.executable, owner, 0)
                with self.assertRaises(RuntimeError):
                    activation.activate('switch', SYSTEM_B, B)
                policy.assert_not_called()
                os.chown(self.executable, 0, 0)
                self.executable.chmod(0o555)

    def test_malformed_store_helper_reference_is_refused(self):
        self.alias.unlink()
        self.alias.symlink_to(self.executable.parent)
        with patch.object(activation.subprocess, 'run') as policy, self.assertRaises(RuntimeError):
            activation.activate('switch', SYSTEM_B, B)
        policy.assert_not_called()

    def test_correct_store_spelling_does_not_authorize_a_directory_as_the_helper(self):
        self.executable.unlink()
        self.executable.mkdir(mode=0o555)
        with patch.object(activation.subprocess, 'run') as policy, self.assertRaises(RuntimeError):
            activation.activate('switch', SYSTEM_B, B)
        policy.assert_not_called()

    def test_caller_controlled_helper_outside_the_store_is_refused(self):
        self.alias.unlink()
        foreign = self.root / 'caller-controlled-homelab-activate'
        foreign.write_text('caller executable')
        foreign.chmod(0o555)
        self.alias.symlink_to(foreign)
        with patch.object(activation.subprocess, 'run') as policy, self.assertRaises(RuntimeError):
            activation.activate('switch', SYSTEM_B, B)
        policy.assert_not_called()


class CommandSourceTests(unittest.TestCase):
    def setUp(self):
        self.contract = dict(schema_version=1, target='lab', descriptor=None, revision='c' * 40,
                             command_revision='c' * 40, command_source='/nix/store/' + '1' * 32 + '-source',
                             command_nar_hash='sha256-Tc7Erp7EeM04/+dluQCYQ8U2SUUwQTcTp7DhCdDZer0=',
                             public_sha256={'identity.json': 'same-public'}, inventory_sha256='same-inventory',
                             manifest={'enrollment_id': 'same-enrollment'})

    def test_pure_source_reference_pins_full_command_revision_and_url_encodes_recursive_nar_hash(self):
        self.assertEqual(command_reference(self.contract),
                         'path:/nix/store/' + '1' * 32 + '-source?rev=' + 'c' * 40
                         + '&narHash=sha256-Tc7Erp7EeM04%2F%2BdluQCYQ8U2SUUwQTcTp7DhCdDZer0%3D')

    def test_missing_or_malformed_source_revision_and_hash_are_rejected(self):
        for name, value in (('command_source', None), ('command_source', '/tmp/arbitrary-source'),
                            ('command_source', '/nix/store/' + '1' * 32 + '-source/../other'),
                            ('command_revision', 'abc123'), ('command_nar_hash', None),
                            ('command_nar_hash', 'sha256-' + 'A' * 42 + 'B=')):
            with self.subTest(name=name, value=value), self.assertRaises(RuntimeError):
                command_reference(dict(self.contract, **{name: value}))

    def test_malformed_activation_arguments_are_refused_before_resolving_any_executable(self):
        for action, system, revision in (('arbitrary', SYSTEM_B, B), ('switch', '/tmp/system', B),
                                         ('reboot', SYSTEM_B, 'short')):
            with self.subTest(action=action, system=system), patch.object(activation, 'installed_helper') as resolve, \
                 self.assertRaisesRegex(RuntimeError, 'exact OS activation request'):
                activation.activate(action, system, revision)
            resolve.assert_not_called()

    def test_registered_c_evaluates_full_b_snapshot_without_using_bs_command_implementation(self):
        with tempfile.TemporaryDirectory() as name:
            repository = Path(name)
            (repository / 'flake.lock').write_bytes(b'{}')
            candidate = dict(self.contract, revision=B, artifacts={'system': SYSTEM_B},
                             lock_sha256='44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a')
            selected = dict(contract=candidate, runner='/nix/store/selected', derivation='/nix/store/selected.drv')
            with patch.object(dispatch, 'evaluate_runner', return_value=selected) as evaluate:
                result = dispatch.select_native_runner(self.contract, command_reference(self.contract), repository, B)
            self.assertEqual(result['contract']['artifacts']['system'], SYSTEM_B)
            expression = evaluate.call_args.args[0]
            self.assertIn('(builtins.getFlake "path:/nix/store/' + '1' * 32 + '-source?rev=' + 'c' * 40, expression)
            self.assertIn('target = builtins.getFlake "git+' + repository.as_uri() + '?rev=' + B, expression)
            for field, invalid in (('command_revision', B), ('command_source', '/nix/store/' + '2' * 32 + '-source'),
                                    ('command_nar_hash', 'sha256-' + 'A' * 43 + '='), ('revision', 'f' * 40),
                                    ('manifest', {'enrollment_id': 'foreign'}), ('inventory_sha256', 'foreign'),
                                    ('public_sha256', {'identity.json': 'foreign'}), ('lock_sha256', 'wrong')):
                changed = dict(selected, contract=dict(candidate, **{field: invalid}))
                with self.subTest(field=field), patch.object(dispatch, 'evaluate_runner', return_value=changed), \
                     self.assertRaisesRegex(RuntimeError, 'registered command source or exact target'):
                    dispatch.select_native_runner(self.contract, command_reference(self.contract), repository, B)


class CommandRefreshTests(unittest.TestCase):
    def test_refresh_prepares_only_c_dispatch_runner_without_a_target_b_input(self):
        revision = 'c' * 40
        manifest = {'enrollment_id': 'same-enrollment'}
        requested = dict(revision=revision, public_sha256={'identity.json': 'same-public'},
                          inventory_sha256='same-inventory')
        api = {'clean_command_revision': Mock(return_value=revision),
               'public_request': Mock(return_value=(manifest, requested))}
        selected = dict(runner='/nix/store/command-c', contract=dict(command_revision=revision))
        response = dict(runners={'dispatch': selected}, operation_id='run-ABCDEFGHIJ')
        with patch.object(remote, 'source_api', return_value=api), \
             patch.object(remote, 'connection', return_value={'expected': {}}), \
             patch.object(remote, 'deliver_source') as deliver, \
             patch.object(remote, 'evaluate_runner', return_value=selected) as evaluate, \
             patch.object(remote, 'run_builder', return_value=response) as build, \
             patch.object(remote, 'run_operator', side_effect=lambda peer, args, *rest, **kw: json.loads(args[-1])):
            remote.prepare_sources(Path('/unused'), revision, 'run-ABCDEFGHIJ', Path('/unused'), None, commands_only=True)
        self.assertEqual(deliver.call_count, 1)
        self.assertEqual(deliver.call_args.args[3]['revision'], revision)
        self.assertEqual(evaluate.call_count, 1)
        expected = json.loads(build.call_args.args[1][-1])
        self.assertEqual(set(expected['runners']), {'dispatch'})
        self.assertEqual(expected['revision'], revision)
        self.assertEqual(expected['command_revision'], revision)
        self.assertIsNone(expected['descriptor'])

    def test_journaled_refresh_selects_only_clean_c_and_never_uses_target_delivery_or_native_service(self):
        entry = runpy.run_path(str(Path(__file__).with_name('homelab-builder.py')))
        action = entry['run_operation']
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            args = SimpleNamespace(action='commands', revision='c' * 40)
            selected = dict(runner='/nix/store/command-c', contract={'command_revision': 'c' * 40})
            with patch.dict(action.__globals__, operation_context=Mock(return_value=('run-ABCDEFGHIJ', root / 'observation')),
                            clean_command_revision=Mock(return_value='c' * 40),
                            public_request=Mock(return_value=({}, {'public_sha256': {}})),
                            connection=Mock(return_value={'expected': {}}), make_bundle=Mock(), run_builder=Mock(),
                            write_observation=Mock()), \
                 patch.object(remote, 'prepare_sources', return_value=({}, selected)) as prepare, \
                 patch.object(dispatch, 'dispatch') as deploy, redirect_stdout(StringIO()):
                action(Path('/unused-state'), args)
                prepare.assert_called_once_with(Path('/unused-state'), 'c' * 40, 'run-ABCDEFGHIJ', root,
                                                 None, commands_only=True)
                action.__globals__['make_bundle'].assert_not_called()
                action.__globals__['run_builder'].assert_not_called()
                deploy.assert_not_called()
            report = json.loads((root / 'builder-operation.json').read_text())
            self.assertEqual(report['status'], 'verified')
            self.assertEqual(report['command_revision'], 'c' * 40)

    def test_command_refresh_refuses_another_revision_before_delivery_or_registration(self):
        api = {'clean_command_revision': Mock(return_value='c' * 40), 'public_request': Mock()}
        with patch.object(remote, 'source_api', return_value=api), \
             patch.object(remote, 'deliver_source') as deliver, patch.object(remote, 'run_operator') as register, \
             self.assertRaisesRegex(RuntimeError, 'exact clean command commit'):
            remote.prepare_sources(Path('/unused'), B, 'run-ABCDEFGHIJ', Path('/unused'), None, commands_only=True)
        api['public_request'].assert_not_called()
        deliver.assert_not_called()
        register.assert_not_called()


if __name__ == '__main__':
    unittest.main()
