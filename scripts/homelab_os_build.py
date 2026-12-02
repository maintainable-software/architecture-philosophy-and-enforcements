"""Build operator-selected immutable OS runners as the ordinary builder account."""

import base64
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote

from homelab_builder_release import (
    RELEASES, builder_identity, builder_lock, command, environment, require, verify_release,
)


def runner_expression(command_repository, command_revision, target_repository, revision, descriptor):
    code = 'git+' + Path(command_repository).as_uri() + '?rev=' + command_revision
    return source_runner_expression(code, target_repository, revision, descriptor)


def command_reference(contract):
    source, revision, digest = (contract.get(name) for name in
                                ('command_source', 'command_revision', 'command_nar_hash'))
    require(isinstance(source, str)
            and re.fullmatch(r'/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-source', source),
            'Command source must be an exact immutable store source')
    require(isinstance(revision, str) and re.fullmatch(r'[0-9a-f]{40}', revision),
            'Command source requires its full commit')
    require(isinstance(digest, str) and re.fullmatch(r'sha256-[A-Za-z0-9+/]{43}=', digest),
            'Command source requires its recursive SHA256 NAR hash')
    require(base64.b64encode(base64.b64decode(digest[7:], validate=True)).decode() == digest[7:],
            'Command source NAR hash is not canonical')
    # A store path plus rev alone is unlocked. Pin the real recursive NAR hash
    # as well, preserving the complete command commit in pure local evaluation.
    return 'path:' + source + '?rev=' + revision + '&narHash=' + quote(digest, safe='')


def source_runner_expression(code, target_repository, revision, descriptor):
    target = 'git+' + Path(target_repository).as_uri() + '?rev=' + revision
    return ('(builtins.getFlake ' + json.dumps(code) + ').lib.mkOSRunner { target = builtins.getFlake '
            + json.dumps(target) + '; descriptor = builtins.fromJSON '
            + json.dumps(json.dumps(descriptor, sort_keys=True)) + '; }')


def evaluate_runner(expression, *, evaluator=command):
    return json.loads(evaluator('nix', 'eval', '--store', 'daemon', '--json', '--no-update-lock-file',
                              '--no-write-lock-file', '--expr', 'let runner = ' + expression
                              + '; in { runner = runner.outPath; derivation = runner.drvPath; contract = runner.osContract; }'))


def build_runners(expected):
    builder_identity(expected)
    with builder_lock() as lock:
        repository = verify_release(RELEASES / expected['revision'], expected)
        code_request = dict(expected, **expected['command_inputs'])
        code = verify_release(RELEASES / expected['command_revision'], code_request)
        directory = RELEASES / expected['revision'] / 'os-runners'
        directory.mkdir(mode=0o750, exist_ok=True)
        results = {}
        require(set(expected['runners']) in ({'dispatch'}, {'provision', 'dispatch'}),
                'Expected a dispatch runner or the provision/dispatch pair')
        for name in expected['runners']:
            descriptor = expected['descriptor'] if name == 'provision' else None
            expression = runner_expression(code, expected['command_revision'], repository, expected['revision'], descriptor)
            selected = evaluate_runner(expression)
            require(selected == expected['runners'][name], 'Builder OS runner evaluation differs from operator selection')
            with (directory / (expected['operation_id'] + '-' + name + '.log')).open('xb') as log:
                result = subprocess.run(['nix', 'build', '--store', 'daemon', '--no-update-lock-file',
                                         '--no-write-lock-file', '--out-link',
                                         str(directory / (expected['operation_id'] + '-' + name)),
                                         selected['derivation'] + '^out'], env=environment(),
                                        stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                        pass_fds=(lock,), timeout=7200)
            require(result.returncode == 0, 'Builder OS runner build failed; inspect retained build evidence')
            results[name] = selected
        return dict(operation_id=expected['operation_id'], revision=expected['revision'], runners=results)


if __name__ == '__main__':
    try:
        print(json.dumps(build_runners(json.loads(sys.argv[1]))))
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print('OS artifact build failed: ' + type(error).__name__, file=sys.stderr)
        raise SystemExit(1)
