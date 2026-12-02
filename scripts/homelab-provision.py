"""One workstation journal around builder-led app installation and owned disk-only handoff."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import libvirt

from homelab_bootstrap import handoff_installed, resource_observation, start_installed, verify_installed
from homelab_disk_inventory import inspect_configuration
from homelab_disk_state import (
    REPO, journal_ready, operation_context, read_json, read_lock, require, state_directory, write_json,
)
from homelab_domain import lookup_domain, verify_domain
from homelab_fd import connection as hypervisor, observe_descriptor_disk
from homelab_install import descriptor_for, validate_installation
from homelab_installer_console import console_identity
from homelab_installer_ssh import trust_boot
from homelab_lab_state import configuration, enrollment, load_lab, now, save_lab, validate_lab, write_observation
from homelab_os_remote import prepare_sources, service, source_api, start_relay
from homelab_os_state import digest
from homelab_provision_relay import Channel, send_keys
from types import SimpleNamespace


def disk_arguments():
    return SimpleNamespace(image_dir=None, image_mount=None, doctor_run=None,
                           backup_gib=None, second_release_gib=None, margin_gib=None)


def request_for(selected, descriptor, operation, *, check_trust=False):
    contract = selected['contract']
    return dict(operation_id=operation, revision=contract['revision'], system=contract['artifacts']['system'],
                descriptor=descriptor, check_trust=check_trust)


def relay(state, peer, selected, descriptor, operation, directory, begin, *, check_trust):
    contract = selected['contract']
    bound = dict(operation_id=operation, revision=contract['revision'],
                 command_revision=contract['command_revision'], descriptor_sha256=digest(descriptor),
                 system=contract['artifacts']['system'])
    request = request_for(selected, descriptor, operation, check_trust=check_trust)
    with (directory / 'provision-builder.log').open('xb') as log:
        process = start_relay(peer, selected['runner'], request, log)
        channel = Channel(process.stdout, process.stdin, timeout=180)
        try:
            first = channel.receive()
            require(all(first.get(name) == value for name, value in bound.items()), 'Builder relay readiness differs')
            require(first.get('authentication') == dict(keyless_rejected=True, only_publickey_advertised=True,
                                                        incorrect_host_key_rejected=True)
                    and first.get('private_files_received') is False, 'Builder did not prove refusal before private input')
            if check_trust:
                require(first.get('stage') == 'trust-verified' and first.get('destructive_started') is False,
                        'Trust-only diagnostic entered an unexpected installation stage')
                process.stdin.close()
                require(process.wait(timeout=30) == 0, 'Trust diagnostic did not complete successfully')
                return first
            require(first.get('stage') == 'ready' and first.get('artifacts') == contract['artifacts'],
                    'Builder selected different installation artifacts')
            write_json(directory / 'relay-ready.json', first)
            # No app private file is opened before the authenticated builder's
            # app-ready message has passed every operation/descriptor binding.
            keys = state / 'enrollment/lab/keys'
            send_keys(channel, dict(host=keys / 'app_ssh_host_ed25519_key', age=keys / 'app.age'))
            started = channel.receive()
            require(started.get('stage') == 'begin' and all(started.get(name) == value for name, value in bound.items()),
                    'Builder destructive-intent request differs')
            installation = started['installation']
            require(installation.get('descriptor') == descriptor and installation.get('phase') == 'started'
                    and installation.get('revision') == contract['revision']
                    and installation.get('operation_id') == operation and installation.get('artifacts') == contract['artifacts'],
                    'Builder installation intent differs from the selected exact release')
            begin(installation)
            channel.send(dict(stage='intent-durable', **bound))
            channel.timeout = 7500
            completed = channel.receive()
            require(completed.get('stage') == 'mounted'
                    and all(completed.get(name) == value for name, value in bound.items())
                    and completed['installation']['phase'] == 'verified', 'Builder did not prove its mounted installation')
            require(completed['installation'] == dict(installation, phase='verified',
                                                       mounted=completed['installation'].get('mounted')),
                    'Builder changed the durable installation identity while installing')
            process.stdin.close()
            require(process.wait(timeout=30) == 0, 'Builder installation exited unsuccessfully after its result')
            return completed
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            process.stdout.close()
            if not process.stdin.closed:
                process.stdin.close()


def run(state, args):
    operation, observation = operation_context(state)
    source_api()['clean_command_revision']()
    directory = observation.parent
    report_path = directory / 'app-provision.json'
    report = dict(operation_id=operation, revision=args.revision, check_trust=args.check_trust,
                  recover_mounted=args.recover_mounted, status='started', started_at=now())
    save_report = lambda: write_json(report_path, report)
    save_report()
    manifest, operator_key = enrollment(state)
    record = load_lab(state)
    require(record is not None, 'Start and verify the installed builder and blank app first')
    save = lambda: save_lab(state, record, operation)
    try:
        with inspect_configuration(disk_arguments(), state) as (inventory, site, _, _), hypervisor() as conn:
            require(inventory is not None, 'Missing enrolled disk inventory')
            validate_lab(record, configuration(), manifest, inventory, state)
            require((record['guests']['builder'].get('installation') or {}).get('phase') == 'booted',
                    'Installed builder acceptance must precede application provision')
            disk = next(item for item in inventory['disks'] if item['role'] == 'app')
            dac = inventory['doctor_proof']['qemu_dac']
            domain = lookup_domain(conn, record, 'app', disk, dac)
            require(domain is not None, 'App domain is missing; use the owned lab lifecycle')
            guest = record['guests']['app']
            installation = guest.get('installation')
            report.update(lab_id=record['lab_id'], disk_allocation_id=disk['allocation_id'], domain_uuid=guest['uuid'])
            if installation is None:
                require(not args.recover_mounted and guest['mode'] == 'installer' and domain.isActive()
                        and domain.state(0)[0] in (1, 2), 'App must be the enrolled running blank installer')
                report['live_disk_before'] = observe_descriptor_disk(domain, disk)
                observed = console_identity(guest, directory / 'app-console.log')
                descriptor = descriptor_for(record, 'app', disk, observed)
                trust_boot(state, record, 'app', observed, save)
            else:
                require(not args.check_trust and installation['revision'] == args.revision,
                        'First-provision resumption must name the original release; use deploy for an installed app')
                descriptor = installation['descriptor']
                require((installation['phase'] == 'started') == args.recover_mounted,
                        'A started install requires explicit --recover-mounted; no formatting retry is allowed')
                if args.recover_mounted:
                    original = read_json(state / 'operations' / installation['operation_id'] / 'record.json')
                    require(original.get('id') == installation['operation_id']
                            and original.get('operation') == 'app-provision' and original.get('status') == 'incomplete',
                            'Reconcile the original journal incomplete after inspecting remote work before mounted recovery')
            verify_domain(domain, record, 'app', disk, dac)
            report['resources'] = resource_observation(inventory, site)
            report['descriptor'] = descriptor
            save_report()
            peer, selected = prepare_sources(state, args.revision, operation, directory, descriptor)
            report['runner'] = selected
            save_report()
            if installation is None:
                def begin(value):
                    require(guest.get('installation') is None, 'App intent appeared before the durable acknowledgement')
                    guest['installation'] = value
                    validate_installation(guest, 'app', disk, record)
                    save()
                    report['installation_intent'] = value
                    save_report()
                result = relay(state, peer, selected, descriptor, operation, directory, begin,
                               check_trust=args.check_trust)
                report['builder'] = result
                if args.check_trust:
                    report['live_disk_after'] = observe_descriptor_disk(domain, disk)
                    require(report['live_disk_before'] == report['live_disk_after'],
                            'App descriptor attachment changed during the trust diagnostic')
                    report.update(status='verified', result='builder-trust-only-no-private-relay-no-format')
                    save_report()
                    write_observation(observation, f"Builder app trust diagnostic passed without private relay or disko; evidence {report_path}.")
                    print(json.dumps(report, indent=2))
                    return
                guest['installation'] = result['installation']
                validate_installation(guest, 'app', disk, record)
                save()
            elif args.recover_mounted:
                request = request_for(selected, descriptor, operation)
                request['original_operation_id'] = installation['operation_id']
                result = service(peer, selected['runner'], 'recover-mounted', request, directory)
                require(result.get('status') == 'verified' and result.get('formatted') is False
                        and result['installation'] == dict(installation, phase='verified',
                                                            mounted=result['installation'].get('mounted')),
                        'Incomplete or changed mounted recovery evidence')
                guest['installation'] = result['installation']
                validate_installation(guest, 'app', disk, record)
                save()
                report['builder'] = result
            domain = handoff_installed(conn, domain, record, 'app', disk, dac, save)
            report['live_disk_after'] = start_installed(domain, record, 'app', disk, site, dac)
            report['installed'] = verify_installed(state, record, 'app', manifest, operator_key, save)
            report['builder_first_boot'] = service(peer, selected['runner'], 'finish',
                                                    request_for(selected, descriptor, operation), directory)
            require(report['builder_first_boot'].get('status') == 'verified', 'Builder has not verified installed app state')
            report['installation'] = guest['installation']
            report.update(status='verified', completed_at=now())
            save_report()
            site.recheck()
        write_observation(observation, f"Builder installed exact app {args.revision}; disk-only boot and persistent marker verified; evidence {report_path}.")
        print(json.dumps(dict(status='verified', revision=args.revision, evidence=str(report_path)), indent=2))
    except BaseException as error:
        report.update(status='needs-reconciliation', stopped_at=now(), error=type(error).__name__ + ': ' + str(error)[:2048])
        save_report()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', choices=('lab',))
    parser.add_argument('revision')
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument('--check-trust', action='store_true', help='same builder relay gate; no app private input or disko')
    flags.add_argument('--recover-mounted', action='store_true', help='prove a quiescent original consumed installation without reformatting')
    args = parser.parse_args()
    os.umask(0o077)
    state = state_directory()
    if os.environ.get('HOMELAB_OPERATION_ID'):
        run(state, args)
        return 0
    with read_lock(state):
        journal_ready(state)
        api = source_api()
        api['clean_command_revision']()
        api['public_request'](args.revision)
    intent = f"App provision lab {args.revision}; trust-only={args.check_trust}; mounted-recovery={args.recover_mounted}; enrolled app disk"
    return subprocess.call(['bash', str(REPO / 'scripts/homelab-operation.sh'), 'run', 'app-provision', intent,
                            'python3', '-B', str(Path(__file__).resolve()), *sys.argv[1:]], stdin=subprocess.DEVNULL)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError, libvirt.libvirtError) as error:
        print('App provision refused or incomplete: ' + str(error), file=sys.stderr)
        raise SystemExit(1)
