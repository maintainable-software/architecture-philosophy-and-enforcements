"""One app installation from the builder; relay and destructive intent are explicit gates."""

import sys
import uuid

from homelab_disk_state import private, require, write_json
from homelab_install import install_first, observe_os, verify_artifacts
from homelab_installer_console import parse_identity
from homelab_installer_ssh import ssh_options, ssh_run
from homelab_os_state import (
    artifacts, bind_target, credential, digest, installer_hosts, new_run,
    save_target, target, target_lock,
)
from homelab_provision_relay import Channel, receive_keys


class TrustChecked(Exception):
    """The diagnostic deliberately ends at the same authenticated relay gate."""


def binding(contract, request):
    descriptor = contract['descriptor']
    require(isinstance(descriptor, dict) and descriptor.get('role') == 'app'
            and request['descriptor'] == descriptor, 'App descriptor differs from the immutable runner')
    return dict(operation_id=request['operation_id'], revision=contract['revision'],
                command_revision=contract['command_revision'], descriptor_sha256=digest(descriptor),
                system=contract['artifacts']['system'])


def provision(contract, compiled, request, runtime):
    channel = Channel(sys.stdin.buffer, sys.stdout.buffer, timeout=180)
    bound = binding(contract, request)
    private(runtime, directory=True)
    with target_lock():
        previous = target()
        require(previous is None, 'An app install intent already exists; use mounted recovery or finish first boot')
        directory, report = new_run(request['operation_id'], 'provision', contract)
        key = credential(contract)
        descriptor = contract['descriptor']
        hosts = installer_hosts(directory, descriptor)
        selected = artifacts(contract)
        value = dict(schema_version=1, phase='started', enrollment_id=contract['manifest']['enrollment_id'],
                     public_sha256=contract['public_sha256'], inventory_sha256=contract['inventory_sha256'],
                     revision=contract['revision'], command_revision=contract['command_revision'],
                     operation_id=request['operation_id'], descriptor=descriptor, artifacts=selected,
                     marker=uuid.uuid4().hex, compiled_contract=str(compiled))
        report.update(binding=bound, private_files_received=False, destructive_started=False)
        write_json(directory / 'report.json', report)

        def authentication(proof):
            report['authentication'] = proof
            write_json(directory / 'report.json', report)

        def sources(scratch):
            # This callback is reached only after wrong-pin refusal and both
            # direct and authenticated UNIX-forward identity/blank-disk checks.
            report['relay_gate_verified'] = True
            write_json(directory / 'report.json', report)
            if request.get('check_trust'):
                raise TrustChecked()
            channel.send(dict(stage='ready', **bound, artifacts=selected,
                              authentication=report['authentication'], private_files_received=False))
            inputs = receive_keys(channel, scratch)
            report['private_files_received'] = True
            write_json(directory / 'report.json', report)
            return inputs

        def begin():
            save_target(value)
            channel.send(dict(stage='begin', **bound, installation=value))
            require(channel.receive() == dict(stage='intent-durable', **bound),
                    'Workstation did not acknowledge the exact durable installation intent')
            report['destructive_started'] = True
            write_json(directory / 'report.json', report)

        try:
            mounted = install_first(
                descriptor=descriptor, artifacts=selected, revision=contract['revision'],
                manifest=contract['manifest'], key=key, credential='deployment', known_hosts=hosts,
                sources=sources, gateway=contract['inventory']['network']['gateway'],
                report_dir=directory, begin=begin, compiled=compiled,
                private_temporary_root=runtime, authentication_proof=authentication,
            )
            value.update(phase='verified', mounted=mounted)
            save_target(value)
            report.update(status='verified', mounted=mounted)
            write_json(directory / 'report.json', report)
            channel.send(dict(stage='mounted', **bound, installation=value,
                              evidence=str(directory / 'report.json')))
        except TrustChecked:
            report.update(status='verified', result='trust-only-no-private-input-no-disko')
            write_json(directory / 'report.json', report)
            channel.send(dict(stage='trust-verified', **bound, authentication=report['authentication'],
                              private_files_received=False, destructive_started=False,
                              evidence=str(directory / 'report.json')))
        except BaseException as error:
            report.update(status='needs-reconciliation', error=type(error).__name__)
            write_json(directory / 'report.json', report)
            raise


def recover_mounted(contract, compiled, request):
    bound = binding(contract, request)
    with target_lock():
        value = bind_target(target(), contract)
        require(value['phase'] in ('started', 'verified') and value['descriptor'] == contract['descriptor']
                and value['revision'] == contract['revision'] and value['artifacts'] == artifacts(contract),
                'Mounted recovery must match the original consumed app installation')
        require(request.get('original_operation_id') == value['operation_id'],
                'Mounted recovery differs from the original builder operation')
        directory, report = new_run(request['operation_id'], 'recover-mounted', contract)
        hosts = installer_hosts(directory, value['descriptor'])
        options = ssh_options(hosts, credential(contract))
        verify_artifacts(value['descriptor'], value['artifacts'], value['revision'], compiled=compiled)
        challenge = uuid.uuid4().hex
        observed = parse_identity(ssh_run(options, 'app.lab.test', 'homelab-installer-identity ' + challenge), challenge)
        descriptor = value['descriptor']
        require(all(observed[field] == descriptor[field] for field in ('domain_uuid', 'boot_id', 'hostname', 'ssh_host_key'))
                and observed['network']['mac'] == descriptor['mac']
                and observed['network']['ipv4'] == descriptor['ipv4'], 'Original installer boot or trust changed')
        mounted = observe_os(options, 'app.lab.test', descriptor, contract['manifest'],
                             contract['inventory']['network']['gateway'], root='/mnt',
                             artifacts=value['artifacts'], revision=value['revision'], recover_started=True)
        value.update(phase='verified', mounted=mounted)
        save_target(value)
        report.update(status='verified', binding=bound, mounted=mounted, formatted=False, private_files_received=False)
        write_json(directory / 'report.json', report)
        return dict(**report, installation=value, evidence=str(directory / 'report.json'))
