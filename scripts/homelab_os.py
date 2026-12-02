"""Immutable OS runner entrypoint; privileged role selection stays in the operator dispatcher."""

import json
import os
from pathlib import Path
import subprocess
import sys

from homelab_disk_state import require
from homelab_os_deploy import deploy, finish_install
from homelab_os_dispatch import dispatch
from homelab_os_bundle import export_bundle
from homelab_os_provision import provision, recover_mounted
from homelab_os_state import deploy_account, read_contract


def main(contract_path):
    os.umask(0o077)
    # A worker never inherits workstation journal FD assumptions, an SSH agent,
    # user Nix overrides or Python/Git startup configuration.
    for name in list(os.environ):
        if name.startswith(('SSH_', 'NIX_', 'GIT_', 'PYTHON', 'HOMELAB_')) or name in ('BASH_ENV', 'ENV', 'DISPLAY'):
            del os.environ[name]
    os.environ.update(NIX_REMOTE='daemon', NIX_USER_CONF_FILES='/dev/null', GIT_CONFIG_NOSYSTEM='1',
                      GIT_CONFIG_GLOBAL='/dev/null', GIT_NO_REPLACE_OBJECTS='1', GIT_TERMINAL_PROMPT='0', LC_ALL='C')
    try:
        contract = read_contract(contract_path)
        require(len(sys.argv) >= 2, 'Expected an OS action')
        action = sys.argv[1]
        if action == 'export-bundle':
            require(len(sys.argv) == 3, 'Usage: homelab-os export-bundle FULL_REVISION')
            export_bundle(sys.argv[2], sys.stdout.buffer)
            return 0
        if action == 'dispatch':
            require(len(sys.argv) in (4, 5) and sys.argv[2] == 'lab', 'Usage: homelab-os dispatch lab FULL_REVISION [OPERATION_ID]')
            return dispatch(contract, sys.argv[3], sys.argv[4] if len(sys.argv) == 5 else None,
                            contract_path=contract_path)
        require(len(sys.argv) == 3 and action in ('provision', 'recover-mounted', 'finish', 'deploy'),
                'Expected one bounded OS operation request')
        require(len(sys.argv[2]) < 32768, 'OS request exceeds its bound')
        request = json.loads(sys.argv[2])
        require(request.get('revision') == contract['revision']
                and request.get('system') == contract['artifacts']['system'], 'Requested release differs from immutable runner')
        require(os.environ.get('RUNTIME_DIRECTORY') == '/run/homelab-app' and os.environ.get('INVOCATION_ID'),
                'Credentialed OS work requires its supervised transient service')
        deploy_account(contract)
        if action == 'provision':
            provision(contract, contract_path, request, Path('/run/homelab-app'))
            return 0
        if action == 'recover-mounted':
            result = recover_mounted(contract, contract_path, request)
        elif action == 'finish':
            result = finish_install(contract, request['operation_id'])
        else:
            result = deploy(contract, request['operation_id'])
        print(json.dumps(result, sort_keys=True), flush=True)
        return 0
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print('OS operation refused or incomplete: ' + str(error)[:2048], file=sys.stderr)
        return 1
