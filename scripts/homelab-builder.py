"""Journaled public release transfer and nested infrastructure proof on the installed builder."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from homelab_builder_connection import connection, run_builder
from homelab_builder_release import PUBLIC_FILES, RELEASES
from homelab_disk_state import (
    REPO, journal_ready, operation_context, read_lock, require, state_directory, write_json,
)
from homelab_lab_state import now, write_observation


COMMAND_GUIDE = """
just builder-release lab REV  transfer a full committed public revision to the builder
just builder-commands lab REV refresh registered OS tooling; REV must be clean HEAD
just test-infra REV           transfer it, then prove the exact nested KVM check locally

REV is a full 40-character commit available in this repository. The command
checkout must be clean on nixos-project-setup; REV need not be its current HEAD.
Only public committed Git objects cross the enrolled operator SSH connection.
No remote Git credentials, SSH agent, host checkout/store or libvirt access is used.
The installed builder host pin must already exist from completed lab-up.

The ordinary build account owns /var/lib/homelab/releases/REV/repository and
runs the daemon-backed Nix check. test-infra prepares the exact test derivation's
direct input outputs and sources with normal substitutes, then executes the
exact test without substitutions. An existing result without a matching
recorded local proof is rebuilt; an intact
same-revision proof is explicitly reported as reused. Upgrade FROM is reserved
for the later upgrade milestone and currently refused before any operation.

Both commands retain their private workstation evidence in the shared operation
journal. Builder logs/requests/results live under the release's runs/RUN_ID.
After interruption inspect the workstation record and remote lock, release and
run evidence before reconciling; no source tree or test output is silently reset.
builder-commands builds and registers only the immutable dispatch runner from
REV. It authenticates to the installed builder, preserves previous registered
runners and GC roots, and refuses an active native operation. It does not read
app deployment state, use app credentials, contact the app, or change its pending
candidate. Native deploy subsequently combines that registered command source
with the requested, already-staged complete target commit.
These commands do not install or activate an app release.
"""


def git(*args, repository=None):
    clean_environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    clean_environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                             GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0")
    result = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                             "-C", str(REPO if repository is None else repository), *[str(arg) for arg in args]],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
                            env=clean_environment,
                            pass_fds=(9,) if os.environ.get("HOMELAB_OPERATION_ID") else ())
    require(result.returncode == 0, "Public Git operation failed: " + result.stderr.decode(errors="replace")[-2048:])
    return result.stdout


def clean_command_revision():
    require(git("branch", "--show-current").decode().strip() == "nixos-project-setup", "Use branch nixos-project-setup")
    require(not git("status", "--porcelain", "--untracked-files=normal").strip(), "Commit the command candidate first")
    return git("rev-parse", "HEAD").decode().strip()


def public_request(revision):
    require(re.fullmatch(r"[0-9a-f]{40}", revision), "REV must be a full Git commit")
    require(git("cat-file", "-t", revision).strip() == b"commit", "Requested commit is unavailable")

    def blob(path):
        entry = git("ls-tree", revision, "--", path).decode().split()
        require(len(entry) == 4 and entry[0] in ("100644", "100755") and entry[1] == "blob" and entry[3] == path,
                "Missing regular public release input: " + path)
        return git("show", revision + ":" + path)

    public = {name: blob("infra/targets/lab/enrollment/" + name) for name in PUBLIC_FILES}
    manifest = json.loads(public["identity.json"])
    return manifest, dict(revision=revision, lock_sha256=hashlib.sha256(blob("flake.lock")).hexdigest(),
                          inventory_sha256=hashlib.sha256(blob("infra/lab/installers.json")).hexdigest(),
                          public_sha256={name: hashlib.sha256(data).hexdigest() for name, data in public.items()})


def make_bundle(revision, directory):
    """Use a private throwaway ref so any available full commit works without editing source refs."""
    bare = directory / "source.git"
    git("-c", "init.templateDir=", "init", "--bare", bare)
    git("fetch", "--no-tags", REPO, revision + ":refs/heads/nixos-project-setup", repository=bare)
    path = directory / "source.bundle"
    git("bundle", "create", path, "refs/heads/nixos-project-setup", repository=bare)
    with path.open("rb") as stream:
        sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
    return path, dict(bundle_sha256=sha256, bundle_bytes=path.stat().st_size)


def run_operation(state, args):
    operation, observation = operation_context(state)
    command_revision = clean_command_revision()
    manifest, requested = public_request(args.revision)
    peer = connection(state, manifest, requested["public_sha256"])
    expected = dict(**requested, **peer["expected"], operation_id=operation, command_revision=command_revision)
    directory = observation.parent
    report_path = directory / "builder-operation.json"
    report = dict(schema_version=1, operation_id=operation, action=args.action, status="started",
                  command_revision=command_revision, revision=args.revision, started_at=now())
    write_json(report_path, report)
    try:
        if args.action == 'commands':
            from homelab_os_remote import prepare_sources
            require(args.revision == command_revision, 'Command refresh requires the exact clean command commit')
            _, selected = prepare_sources(state, args.revision, operation, directory, None, commands_only=True)
            report.update(status='verified', runner=selected, completed_at=now())
            write_json(report_path, report)
            write_observation(observation, f"Builder command tooling {args.revision} registered; evidence {report_path}.")
            print(json.dumps(dict(status='verified', command_revision=args.revision, runner=selected['runner'],
                                  evidence=str(report_path)), indent=2))
            return
        bundle, transfer = make_bundle(args.revision, directory)
        receiver = (REPO / "scripts/homelab_builder_release.py").read_text()
        with bundle.open("rb") as stream:
            received = run_builder(peer, ["-I", "-c", receiver, json.dumps(dict(**expected, **transfer))],
                                   directory, "source-transfer", input_stream=stream, timeout=600)
        repository = RELEASES / args.revision / "repository"
        require(received.get("revision") == args.revision and received.get("operation_id") == operation
                and received.get("lock_sha256") == expected["lock_sha256"]
                and received.get("inventory_sha256") == expected["inventory_sha256"]
                and received.get("public_sha256") == expected["public_sha256"]
                and received.get("repository") == str(repository), "Builder source receipt differs from request")
        report["source"] = received
        write_json(report_path, report)
        if args.action == "test-infra":
            nested = run_builder(peer, ["-B", str(repository / "scripts/homelab_nested.py"), json.dumps(expected)],
                                 directory, "nested-test", timeout=7800)
            require(nested.get("status") == "passed" and nested.get("revision") == args.revision
                    and nested.get("operation_id") == operation
                    and nested.get("execution") in ("local", "reused-recorded-local-proof"),
                    "Builder did not return a qualified local nested proof")
            report["nested"] = nested
        report.update(status="verified", completed_at=now())
        write_json(report_path, report)
        message = ("Builder public revision received" if args.action == "release"
                   else "Builder nested check: " + report["nested"]["execution"])
        write_observation(observation, f"{message}; revision {args.revision}; evidence {report_path}.")
        print(json.dumps(dict(status="verified", revision=args.revision, repository=str(repository),
                              result=message, evidence=str(report_path)), indent=2))
    except BaseException as error:
        report.update(status="needs-reconciliation", stopped_at=now(), error=type(error).__name__ + ": " + str(error)[:2048])
        write_json(report_path, report)
        print(f"Builder operation retained for reconciliation: {report_path}", file=sys.stderr)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=COMMAND_GUIDE,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    actions = parser.add_subparsers(dest="action", required=True)
    release = actions.add_parser("release")
    release.add_argument("target", choices=("lab",))
    release.add_argument("revision")
    commands = actions.add_parser('commands')
    commands.add_argument('target', choices=('lab',))
    commands.add_argument('revision')
    nested = actions.add_parser("test-infra")
    nested.add_argument("revision")
    nested.add_argument("from_revision", nargs="?")
    args = parser.parse_args()
    require(not getattr(args, "from_revision", None), "Upgrade FROM is not implemented in the current OS-only nested unit")
    os.umask(0o077)
    state = state_directory()
    if os.environ.get("HOMELAB_OPERATION_ID") or os.environ.get("HOMELAB_OBSERVATION_FILE"):
        run_operation(state, args)
        return 0
    with read_lock(state):
        journal_ready(state)
        command_revision = clean_command_revision()
        require(args.action != 'commands' or args.revision == command_revision,
                'Command refresh requires the exact clean command commit')
        manifest, requested = public_request(args.revision)
        connection(state, manifest, requested["public_sha256"])
    intent = f"Builder {args.action}; public revision {args.revision}; target lab; ordinary build account"
    return subprocess.call(["bash", str(REPO / "scripts/homelab-operation.sh"), "run", "builder-" + args.action,
                            intent, "python3", "-B", str(Path(__file__).resolve()), *sys.argv[1:]],
                           stdin=subprocess.DEVNULL)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        print(f"Builder operation refused: {error}", file=sys.stderr)
        raise SystemExit(1)
