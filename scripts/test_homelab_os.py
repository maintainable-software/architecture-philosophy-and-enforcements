"""OS installation/deployment failure boundaries using only synthetic local inputs."""

from contextlib import nullcontext
from copy import deepcopy
import json
import os
from pathlib import Path
import runpy
import socket
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from homelab_install_transport import install_over_forward
import homelab_os_deploy as deployment
from homelab_os_dispatch import service_command
from homelab_os_state import bind_target, digest, source_files
from homelab_provision_relay import Channel, MAX_MESSAGE


class RelayBoundaryTests(unittest.TestCase):
    def test_strict_preflight_refusal_never_calls_the_lazy_private_source(self):
        sources = Mock()
        with patch('homelab_install_transport.temporary_tree') as temporary, \
             self.assertRaisesRegex(RuntimeError, 'wrong pin'):
            install_over_forward(hostname='app.lab.test', known_hosts=Path('/public/pin'), key=Path('/runtime/deploy'),
                                 manifest={}, descriptor={}, sources=sources, artifacts={}, log_path=Path('/unused'),
                                 preflight=Mock(side_effect=RuntimeError('wrong pin')), begin=Mock(), observe=Mock())
        sources.assert_not_called()
        temporary.assert_not_called()

    def test_private_provider_follows_both_authenticated_preflights_and_begin_must_finish_before_disko(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            events = []
            sources = lambda _: events.append('private-relay') or {'host': root / 'host', 'age': root / 'age'}
            process = SimpleNamespace(poll=lambda: None)
            forward = dict(options=['authenticated-unix-socket'], process=process, proxy='/fixed/proxy', path='/fixed/tools')
            def begin():
                events.append('durable-intent')
                raise RuntimeError('workstation acknowledgement absent')
            with patch('homelab_install_transport.temporary_tree', side_effect=lambda **_: nullcontext(root)), \
                 patch('homelab_install_transport.verified_forward', return_value=nullcontext(forward)), \
                 patch('homelab_install_transport.stage_identity', side_effect=lambda *_: events.append('stage') or root), \
                 patch('homelab_install_transport.subprocess.Popen') as spawn, \
                 self.assertRaisesRegex(RuntimeError, 'acknowledgement absent'):
                install_over_forward(hostname='app.lab.test', known_hosts=Path('/pin'), key=Path('/deploy'),
                                     manifest={}, descriptor={'role': 'app'}, sources=sources,
                                     artifacts={'installer': '/nix/store/tool', 'guard': '/nix/store/guard', 'system': '/nix/store/system'},
                                     log_path=root / 'install.log', preflight=lambda _: events.append('preflight'),
                                     begin=begin, observe=Mock())
            self.assertEqual(events, ['preflight', 'preflight', 'private-relay', 'stage', 'durable-intent'])
            spawn.assert_not_called()

    def test_frame_length_bound_rejects_before_reading_the_claimed_payload(self):
        sending, receiving = socket.socketpair()
        with sending, receiving:
            sending.sendall((MAX_MESSAGE + 1).to_bytes(4, 'big'))
            with receiving.makefile('rb', buffering=0) as incoming, receiving.makefile('wb', buffering=0) as outgoing:
                with self.assertRaisesRegex(RuntimeError, 'message exceeds'):
                    Channel(incoming, outgoing, timeout=1).receive()

    def test_frame_round_trip_preserves_public_operation_binding(self):
        message = dict(operation_id='run-ABCDEFGHIJ', descriptor_sha256='a' * 64, stage='intent-durable')
        left, right = socket.socketpair()
        with left, right:
            with left.makefile('rb', buffering=0) as left_in, left.makefile('wb', buffering=0) as left_out, \
                 right.makefile('rb', buffering=0) as right_in, right.makefile('wb', buffering=0) as right_out:
                Channel(left_in, left_out, timeout=1).send(message)
                self.assertEqual(Channel(right_in, right_out, timeout=1).receive(), message)

    def test_service_supervision_owns_runtime_cleanup_and_all_child_processes(self):
        command = service_command('/nix/store/immutable/bin/homelab-os', 'provision', {'operation_id': 'run-ABCDEFGHIJ'})
        self.assertIn('--unit=homelab-os-app', command)
        self.assertIn('--property=RuntimeDirectory=homelab-app', command)
        self.assertIn('--property=RuntimeDirectoryMode=0700', command)
        self.assertIn('--property=KillMode=control-group', command)
        self.assertIn('--property=RuntimeMaxSec=3h', command)
        self.assertIn('--uid=deploy', command)
        self.assertNotIn('build', command)


class WorkstationGateTests(unittest.TestCase):
    def test_mismatched_readiness_and_wrong_pin_proof_cannot_open_app_private_files(self):
        entry = runpy.run_path(str(Path(__file__).with_name('homelab-provision.py')))
        relay = entry['relay']
        contract = dict(revision='a' * 40, command_revision='b' * 40, artifacts={'system': '/nix/store/system'})
        descriptor = {'role': 'app', 'serial': 'hap-synthetic'}
        selected = dict(contract=contract, runner='/nix/store/runner')
        ready = dict(operation_id='run-ABCDEFGHIJ', revision='a' * 40, command_revision='b' * 40,
                     descriptor_sha256=digest(descriptor), system='/nix/store/system', stage='ready',
                     artifacts=contract['artifacts'], private_files_received=False,
                     authentication=dict(keyless_rejected=True, only_publickey_advertised=True,
                                         incorrect_host_key_rejected=True))
        wrong_binding = deepcopy(ready)
        wrong_binding['descriptor_sha256'] = 'f' * 64
        wrong_pin = deepcopy(ready)
        wrong_pin['authentication']['incorrect_host_key_rejected'] = False
        for response in (wrong_binding, wrong_pin):
            process = Mock()
            process.poll.return_value = 0
            channel = Mock()
            channel.receive.return_value = response
            with self.subTest(response=response), tempfile.TemporaryDirectory() as name, \
                 patch.dict(relay.__globals__, Channel=Mock(return_value=channel),
                            start_relay=Mock(return_value=process), send_keys=Mock()):
                with self.assertRaises(RuntimeError):
                    relay(Path('/unused'), {}, selected, descriptor, 'run-ABCDEFGHIJ', Path(name), Mock(), check_trust=False)
                relay.__globals__['send_keys'].assert_not_called()
                channel.send.assert_not_called()


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.previous_umask = os.umask(0o077)
        self.addCleanup(os.umask, self.previous_umask)
        self.contract = dict(revision='b' * 40, command_revision='b' * 40, swappiness=20,
                             manifest={'enrollment_id': 'enrolled'}, public_sha256={'identity.json': 'digest'},
                             inventory_sha256='inventory', artifacts={'system': '/nix/store/system-b'})
        self.before = dict(system='/nix/store/system-a', profile='/nix/store/system-a', booted='/nix/store/system-a',
                           revision='a' * 40, boot_id='boot-a', disk={'serial': 'hap-original'},
                           marker={'value': 'c' * 32, 'inode': 42})
        self.value = dict(phase='booted', enrollment_id='enrolled', public_sha256={'identity.json': 'digest'},
                          inventory_sha256='inventory', marker='c' * 32, descriptor={},
                          accepted=deepcopy(self.before), accepted_revision='a' * 40)

    def invoke(self, root, observations, *, copy=None, activate=None, reboot=None):
        report = dict(system='/nix/store/system-b', revision='b' * 40)
        with patch.object(deployment, 'target_lock', return_value=nullcontext()), \
             patch.object(deployment, 'target', return_value=self.value), \
             patch.object(deployment, 'new_run', return_value=(root, report)), \
             patch.object(deployment, 'installed_hosts', return_value=Path('/private/hosts')), \
             patch.object(deployment, 'credential', return_value=Path('/runtime/key')), \
             patch.object(deployment, 'observe', side_effect=observations), \
             patch.object(deployment, 'copy_closure', copy or Mock()), \
             patch.object(deployment, 'activate', activate or Mock()), \
             patch.object(deployment, 'wait_observation', reboot or Mock()), \
             patch.object(deployment, 'save_target'):
            return deployment.deploy(self.contract, 'run-ABCDEFGHIJ')

    def test_failed_closure_copy_retains_candidate_intent_and_never_activates(self):
        activate = Mock()
        with tempfile.TemporaryDirectory() as name, self.assertRaisesRegex(RuntimeError, 'copy refused'):
            self.invoke(Path(name), [self.before], copy=Mock(side_effect=RuntimeError('copy refused')), activate=activate)
        activate.assert_not_called()
        self.assertEqual(self.value['accepted_revision'], 'a' * 40)
        self.assertEqual(self.value['deployment']['system'], '/nix/store/system-b')

    def test_repeat_of_fully_booted_candidate_preserves_marker_without_copy_or_reboot(self):
        current = dict(self.before, system='/nix/store/system-b', profile='/nix/store/system-b',
                       booted='/nix/store/system-b', revision='b' * 40, boot_id='boot-b')
        self.value.update(accepted=current, accepted_revision='b' * 40)
        copy, activate, reboot = Mock(), Mock(), Mock()
        with tempfile.TemporaryDirectory() as name:
            result = self.invoke(Path(name), [current, current], copy=copy, activate=activate, reboot=reboot)
        self.assertEqual(result['execution'], 'already-current')
        self.assertEqual(result['after']['marker'], self.before['marker'])
        copy.assert_not_called()
        activate.assert_not_called()
        reboot.assert_not_called()

    def test_successful_switch_is_followed_by_exact_reboot_proof_and_preserves_original_marker(self):
        switched = dict(self.before, system='/nix/store/system-b', profile='/nix/store/system-b', revision='b' * 40)
        booted = dict(switched, booted='/nix/store/system-b', boot_id='boot-b')
        activation = Mock()
        with tempfile.TemporaryDirectory() as name:
            result = self.invoke(Path(name), [self.before, switched], activate=activation, reboot=Mock(return_value=booted))
        self.assertEqual([call.args[1] for call in activation.call_args_list], ['switch', 'reboot'])
        self.assertEqual(result['after']['system'], '/nix/store/system-b')
        self.assertEqual(self.value['accepted_revision'], 'b' * 40)
        self.assertNotIn('deployment', self.value)
        self.assertEqual(self.value['accepted']['marker'], self.before['marker'])

    def test_retained_exact_candidate_resumes_with_new_command_revision_and_original_reboot_evidence(self):
        self.contract['command_revision'] = 'c' * 40
        self.value['deployment'] = dict(operation_id='run-OLD1234567', revision='b' * 40,
                                        system='/nix/store/system-b', before=deepcopy(self.before))
        switched = dict(self.before, system='/nix/store/system-b', profile='/nix/store/system-b', revision='b' * 40)
        booted = dict(switched, booted='/nix/store/system-b', boot_id='boot-b')
        activation, reboot = Mock(), Mock(return_value=booted)
        with tempfile.TemporaryDirectory() as name:
            result = self.invoke(Path(name), [self.before, switched], activate=activation, reboot=reboot)
        self.assertEqual(result['execution'], 'switched-and-rebooted')
        self.assertEqual([call.args[1] for call in activation.call_args_list], ['switch', 'reboot'])
        self.assertTrue(all(call.args[2]['revision'] == 'b' * 40 for call in activation.call_args_list))
        self.assertEqual(reboot.call_args.kwargs['previous_boot'], 'boot-a')
        self.assertEqual(self.value['accepted']['marker'], self.before['marker'])
        self.assertNotIn('deployment', self.value)

    def test_activation_failure_keeps_bounded_action_output_and_exact_request_without_ssh_context(self):
        response = SimpleNamespace(returncode=1, stdout=b'x' * 5000,
                                   stderr=b'sudo: canonical helper denied\n')
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            with patch.object(deployment, 'ssh_result', return_value=response) as ssh, \
                 self.assertRaisesRegex(RuntimeError, 'did not return success'):
                deployment.activate(['private-ssh-context'], 'switch', self.contract, root)
            details = json.loads((root / 'activation-switch.json').read_text())
            self.assertEqual(details['returncode'], 1)
            self.assertEqual(details['action'], 'switch')
            self.assertEqual(details['revision'], 'b' * 40)
            self.assertTrue(details['stdout_truncated'])
            self.assertEqual(len(details['stdout']), 4096)
            self.assertIn('canonical helper denied', details['stderr'])
            self.assertNotIn('private-ssh-context', json.dumps(details))
            self.assertEqual((root / 'activation-switch.json').stat().st_mode & 0o777, 0o600)
            self.assertEqual(ssh.call_args.kwargs['user'], 'deploy')
            self.assertIn('installed_helper', ssh.call_args.kwargs['input_data'].decode())

    def test_missing_activation_exit_is_recorded_as_unresolved_without_guessing_success(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            with patch.object(deployment, 'ssh_result', side_effect=RuntimeError('connection lost')), \
                 self.assertRaisesRegex(RuntimeError, 'connection lost'):
                deployment.activate([], 'reboot', self.contract, root)
            details = json.loads((root / 'activation-reboot.json').read_text())
            self.assertEqual(details['status'], 'no-exit-observed')
            self.assertNotIn('returncode', details)

    def test_unchanged_boot_id_never_satisfies_reboot_verification(self):
        with patch.object(deployment, 'observe', return_value={'boot_id': 'unchanged'}), \
             patch.object(deployment.time, 'monotonic', side_effect=[0, 241]), \
             self.assertRaisesRegex(RuntimeError, 'not rebooted'):
            deployment.wait_observation(self.contract, self.value, [], previous_boot='unchanged')

    def test_changed_marker_or_disk_is_rejected(self):
        for field in ('marker', 'disk'):
            changed = dict(self.before, **{field: {'unexpected': True}})
            with self.subTest(field=field), self.assertRaisesRegex(RuntimeError, 'persistent marker'):
                deployment.verify_persistence(self.before, changed)

    def test_pending_different_candidate_cannot_be_overwritten(self):
        self.value['deployment'] = dict(revision='f' * 40, system='/nix/store/other')
        with patch.object(deployment, 'target_lock', return_value=nullcontext()), \
             patch.object(deployment, 'target', return_value=self.value), \
             patch.object(deployment, 'credential') as key, \
             self.assertRaisesRegex(RuntimeError, 'unfinished deployment'):
            deployment.deploy(self.contract, 'run-ABCDEFGHIJ')
        key.assert_not_called()

    def test_ssh_ng_uses_only_fixed_config_for_handshake_and_scopes_signature_exception(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            def copied(arguments, **kwargs):
                self.assertEqual(arguments, ['nix', 'copy', '--no-check-sigs', '--to',
                                             'ssh-ng://deploy@app.lab.test?remote-store=daemon&max-connections=1',
                                             '/nix/store/exact-system'])
                self.assertEqual(kwargs['env']['NIX_SSHOPTS'], '-F ' + str(root / 'ssh_config'))
                self.assertNotIn('SSH_AUTH_SOCK', kwargs['env'])
                text = (root / 'ssh_config').read_text()
                for line in ('StrictHostKeyChecking yes', 'IdentityAgent none', 'HostKeyAlgorithms ssh-ed25519',
                             'IdentityFile /runtime/deploy', 'UserKnownHostsFile /private/hosts'):
                    self.assertIn(line, text)
                self.assertNotIn('require-sigs', ' '.join(arguments))
                return SimpleNamespace(returncode=0)
            with patch.object(deployment, 'temporary_tree', return_value=nullcontext(root)), \
                 patch.object(deployment.subprocess, 'run', side_effect=copied), \
                 patch.dict(os.environ, NIX_SSHOPTS='-oPermitLocalCommand=no', SSH_AUTH_SOCK='/unwanted/agent'):
                deployment.copy_closure('/nix/store/exact-system', Path('/runtime/deploy'), Path('/private/hosts'), root)


class SourceIdentityTests(unittest.TestCase):
    def test_source_tree_comparison_rejects_linked_files_without_running_source(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / 'tracked').write_text('public source')
            self.assertEqual(set(source_files(root)), {'tracked'})
            (root / 'linked').symlink_to(root / 'tracked')
            with self.assertRaisesRegex(RuntimeError, 'linked or special'):
                source_files(root)

    def test_target_binding_uses_enrollment_hashes_not_original_enrollment_revision(self):
        contract = dict(manifest={'enrollment_id': 'same-enrollment'}, public_sha256={'identity.json': 'same'},
                        inventory_sha256='same-inventory', revision='b' * 40)
        value = dict(enrollment_id='same-enrollment', public_sha256={'identity.json': 'same'},
                     inventory_sha256='same-inventory', revision='a' * 40, marker='c' * 32)
        self.assertIs(bind_target(value, contract), value)
        value['public_sha256'] = {'identity.json': 'changed'}
        with self.assertRaisesRegex(RuntimeError, 'different enrollment'):
            bind_target(value, contract)


if __name__ == '__main__':
    unittest.main()
