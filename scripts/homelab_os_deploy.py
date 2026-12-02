"""Builder-native app closure transfer, exact switch, reboot and persistent proof."""

import json
import os
from pathlib import Path
import shlex
import subprocess
import time

from homelab_disk_state import require, write_json
from homelab_install_transport import environment, new_file, temporary_tree
from homelab_installer_console import sanitized
from homelab_installer_ssh import ssh_options, ssh_result
from homelab_os_state import (
    bind_target, credential, installed_hosts, new_run, save_target, target, target_lock,
)


def observe(contract, value, options, *, exact=False, booted=False, create=False):
    request = dict(descriptor=value['descriptor'], enrollment_id=value['enrollment_id'],
                   gateway=contract['inventory']['network']['gateway'],
                   host_key=contract['manifest']['ssh']['app_host'], marker=value['marker'],
                   require_booted=booted, create_marker=create)
    if exact:
        request.update(system=contract['artifacts']['system'], revision=contract['revision'],
                       swappiness=contract['swappiness'])
    elif value.get('deployment'):
        request['pending_system'] = value['deployment']['system']
    script = shlex.join(['/run/current-system/sw/bin/python3', '-I', '-', json.dumps(request)])
    result = ssh_result(options, 'app.lab.test', script, user='deploy', timeout=60,
                        input_data=Path(__file__).with_name('homelab_os_observe.py').read_bytes())
    require(result.returncode == 0, 'Pinned app observation failed; inspect retained operation state')
    return json.loads(result.stdout)


def wait_observation(contract, value, options, *, previous_boot=None, create=False):
    deadline = time.monotonic() + 240
    while True:
        try:
            result = observe(contract, value, options, exact=True, booted=True, create=create)
            require(previous_boot is None or result['boot_id'] != previous_boot, 'App has not rebooted yet')
            return result
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)


def verify_persistence(before, after):
    require(before['disk'] == after['disk'] and before['marker'] == after['marker'],
            'Deployment changed the enrolled disk or persistent marker')


def copy_closure(system, key, hosts, directory):
    with temporary_tree(secrets=False) as helper:
        # Pinned Nix 2.35.6 supplies its exact echo-started LocalCommand on
        # argv. Config defaults permit that override; NIX_SSHOPTS contains only
        # this fixed -F reference, never a conflicting command-line prohibition.
        config = helper / 'ssh_config'
        settings = {
            'HostName': 'app.lab.test', 'User': 'deploy', 'HostKeyAlias': 'app.lab.test',
            'IdentityFile': str(key), 'CertificateFile': 'none', 'IdentitiesOnly': 'yes',
            'IdentityAgent': 'none', 'AddKeysToAgent': 'no', 'ForwardAgent': 'no',
            'BatchMode': 'yes', 'PasswordAuthentication': 'no', 'KbdInteractiveAuthentication': 'no',
            'PreferredAuthentications': 'publickey', 'StrictHostKeyChecking': 'yes', 'CheckHostIP': 'yes',
            'UserKnownHostsFile': str(hosts), 'GlobalKnownHostsFile': '/dev/null',
            'HostKeyAlgorithms': 'ssh-ed25519', 'UpdateHostKeys': 'no', 'VerifyHostKeyDNS': 'no',
            'ProxyCommand': 'none', 'ProxyJump': 'none', 'CanonicalizeHostname': 'no',
            'ControlMaster': 'no', 'ControlPath': 'none', 'ControlPersist': 'no', 'RequestTTY': 'no',
            'PermitLocalCommand': 'no', 'LocalCommand': 'false', 'ClearAllForwardings': 'yes',
            'ConnectionAttempts': '1', 'ConnectTimeout': '10', 'ServerAliveInterval': '10', 'ServerAliveCountMax': '2',
        }
        require(all(not any(char.isspace() for char in value) for value in settings.values()),
                'Unexpected whitespace in fixed SSH transport inputs')
        new_file(config, ('Host app.lab.test\n' + ''.join('  ' + name + ' ' + value + '\n'
                                                        for name, value in settings.items())).encode())
        child = {**environment(), 'NIX_SSHOPTS': shlex.join(['-F', str(config)]),
                 'NIX_REMOTE': 'daemon', 'NIX_USER_CONF_FILES': '/dev/null'}
        with (directory / 'copy.log').open('xb') as log:
            result = subprocess.run(['nix', 'copy', '--no-check-sigs', '--to',
                                     'ssh-ng://deploy@app.lab.test?remote-store=daemon&max-connections=1', system],
                                    env=child, stdin=subprocess.DEVNULL, stdout=log, stderr=log, timeout=3600)
        require(result.returncode == 0, 'Exact app closure transfer failed; activation was not requested')


def activate(options, action, contract, directory):
    require(action in ('switch', 'reboot'), 'Expected switch or reboot')
    script = shlex.join(['/run/current-system/sw/bin/python3', '-I', '-', action,
                         contract['artifacts']['system'], contract['revision']])
    details = dict(action=action, system=contract['artifacts']['system'], revision=contract['revision'],
                   status='no-exit-observed')
    try:
        result = ssh_result(options, 'app.lab.test', script, user='deploy', timeout=180,
                            input_data=Path(__file__).with_name('homelab_os_activate.py').read_bytes())
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        details['error'] = type(error).__name__
        write_json(directory / ('activation-' + action + '.json'), details)
        raise
    # Only the bounded response to the fixed public action is retained, in this
    # private operation directory. Never serialize SSH argv or the environment.
    details.update(status='returned', returncode=result.returncode,
                   stdout=sanitized(result.stdout[-4096:]), stderr=sanitized(result.stderr[-4096:]),
                   stdout_truncated=len(result.stdout) > 4096, stderr_truncated=len(result.stderr) > 4096)
    write_json(directory / ('activation-' + action + '.json'), details)
    # The helper queues reboot only after it has verified current/profile. Its
    # exit must be observed; a dropped SSH result remains unresolved for retry.
    require(result.returncode == 0, 'App activation/reboot command did not return success')


def finish_install(contract, operation):
    with target_lock():
        value = bind_target(target(), contract)
        require(value['phase'] in ('verified', 'booted') and value['revision'] == contract['revision']
                and value['artifacts']['system'] == contract['artifacts']['system'],
                'First app boot must finish the original verified installation')
        directory, report = new_run(operation, 'first-boot', contract)
        report['descriptor'] = value['descriptor']
        options = ssh_options(installed_hosts(contract), credential(contract))
        observed = wait_observation(contract, value, options, create=value['phase'] != 'booted')
        if value.get('accepted'):
            verify_persistence(value['accepted'], observed)
        denied = ssh_result(options, 'app.lab.test', 'true', user='root', timeout=30)
        require(denied.returncode == 255 and b'Permission denied' in denied.stderr,
                'Installed app did not reject direct root login')
        value.update(phase='booted', accepted=observed, accepted_revision=contract['revision'])
        save_target(value)
        report.update(status='verified', after=observed, direct_root_rejected=True)
        write_json(directory / 'report.json', report)
        return dict(**report, evidence=str(directory / 'report.json'))


def deploy(contract, operation):
    with target_lock():
        value = bind_target(target(), contract)
        require(value['phase'] == 'booted' and value.get('accepted'), 'Complete verified first boot before deployment')
        pending = value.get('deployment')
        require(pending is None or (pending['revision'] == contract['revision']
                                   and pending['system'] == contract['artifacts']['system']),
                'An unfinished deployment must be reconciled or completed at its original candidate')
        directory, report = new_run(operation, 'deploy', contract)
        report['descriptor'] = value['descriptor']
        options = ssh_options(installed_hosts(contract), credential(contract))
        try:
            before = observe(contract, value, options)
            verify_persistence(value['accepted'], before)
            candidate = contract['artifacts']['system']
            require(before['system'] in (value['accepted']['system'], candidate),
                    'App generation changed outside the recorded deployment; preserve and reconcile')
            report['before'] = before
            write_json(directory / 'report.json', report)
            if before['system'] == before['booted'] == candidate and before['revision'] == contract['revision']:
                after = observe(contract, value, options, exact=True, booted=True)
                if pending:
                    require(after['boot_id'] != pending['before']['boot_id'], 'Unfinished candidate has no reboot evidence')
                execution = 'already-current'
            else:
                if pending is None:
                    pending = dict(operation_id=operation, revision=contract['revision'], system=candidate, before=before)
                    value['deployment'] = pending
                    save_target(value)  # Durable candidate intent before copy or activation.
                copy_closure(candidate, credential(contract), installed_hosts(contract), directory)
                activate(options, 'switch', contract, directory)
                switched = observe(contract, value, options, exact=True)
                verify_persistence(pending['before'], switched)
                report['switched'] = switched
                write_json(directory / 'report.json', report)
                activate(options, 'reboot', contract, directory)
                after = wait_observation(contract, value, options, previous_boot=switched['boot_id'])
                execution = 'switched-and-rebooted'
            verify_persistence(value['accepted'], after)
            value.update(accepted=after, accepted_revision=contract['revision'])
            value.pop('deployment', None)
            save_target(value)
            report.update(status='verified', execution=execution, after=after)
            write_json(directory / 'report.json', report)
            return dict(**report, evidence=str(directory / 'report.json'))
        except BaseException as error:
            report.update(status='needs-reconciliation', error=type(error).__name__)
            write_json(directory / 'report.json', report)
            raise
