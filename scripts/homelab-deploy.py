"""Optional workstation delivery/dispatch for the independent builder-native OS command."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from homelab_builder_connection import connection
from homelab_disk_state import REPO, journal_ready, operation_context, read_lock, require, state_directory, write_json
from homelab_lab_state import now, write_observation
from homelab_os_remote import deliver_source, run_operator, source_api


def run(state, revision):
    operation, observation = operation_context(state)
    api = source_api()
    command_revision = api['clean_command_revision']()
    manifest, requested = api['public_request'](revision)
    peer = connection(state, manifest, requested['public_sha256'])
    expected = dict(**requested, **peer['expected'], operation_id=operation, command_revision=command_revision)
    directory = observation.parent
    path = directory / 'app-deploy.json'
    report = dict(operation_id=operation, revision=revision, command_revision=command_revision,
                  status='started', started_at=now())
    write_json(path, report)
    try:
        report['source'] = deliver_source(api, peer, expected, requested, operation, directory)
        write_json(path, report)
        result = run_operator(peer, ['/var/lib/homelab/commands/homelab-os', 'dispatch', 'lab', revision, operation],
                              directory, 'native-deploy', timeout=18400)
        require(result.get('operation_id') == operation and result.get('revision') == revision
                and result.get('status') == 'verified'
                and result.get('after', {}).get('system') == result.get('system')
                and result['after']['system'] == result['after']['profile'] == result['after']['booted'],
                'Builder did not verify the exact deployed and booted candidate')
        report.update(status='verified', builder=result, completed_at=now())
        write_json(path, report)
        write_observation(observation, f"Builder-native app deployment {revision} verified; evidence {path}.")
        print(json.dumps(dict(status='verified', revision=revision, evidence=str(path), builder=result), indent=2))
    except BaseException as error:
        report.update(status='needs-reconciliation', error=type(error).__name__ + ': ' + str(error)[:2048])
        write_json(path, report)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', choices=('lab',))
    parser.add_argument('revision')
    args = parser.parse_args()
    os.umask(0o077)
    state = state_directory()
    if os.environ.get('HOMELAB_OPERATION_ID'):
        run(state, args.revision)
        return 0
    with read_lock(state):
        journal_ready(state)
        source_api()['clean_command_revision']()
        source_api()['public_request'](args.revision)
    return subprocess.call(['bash', str(REPO / 'scripts/homelab-operation.sh'), 'run', 'app-deploy',
                            'Builder-native app deployment lab ' + args.revision,
                            'python3', '-B', str(Path(__file__).resolve()), *sys.argv[1:]], stdin=subprocess.DEVNULL)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print('App deployment refused or incomplete: ' + str(error), file=sys.stderr)
        raise SystemExit(1)
