"""Enroll the lab's operator-held identities without touching guests or disks."""

import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import sys
import uuid

from homelab_disk_state import (
    REPO, canonical, identity, journal_ready, operation_context, private, read_lock,
    require, state_directory, write_json,
)
from homelab_enrollment_keys import KeyTools, PUBLIC_FILES
from homelab_enrollment_store import (
    BUNDLE_FILES, PublicSite, bundle, copy_missing, exists, matching_partial,
    native_private_site, new_private_file, private_directory, private_files,
    public_hashes, validate_record,
)


GUIDE = """
Normal initialization or validation: just enroll lab
Explicit interruption recovery:       just enroll lab --recover
Import an independently held kit:     just enroll lab --recover --recovery-kit /absolute/kit
Direct entry:                        bash scripts/homelab-enroll.sh lab [OPTIONS]

Run inside nix develop on nixos-project-setup with the implementation committed.
Only the exact public enrollment artifacts may be uncommitted. No command here
creates a guest, network, disk, SFTP service or Restic repository.

Private state follows XDG_STATE_HOME (default ~/.local/state), underneath
nixos-homelab. enrollment/lab holds the working keys and public snapshot;
recovery/lab is a complete independent copy usable without the working keys,
guests, or Restic. Both use operator-owned 0700 directories and 0600 files on
writable persistent Linux-native storage. Do not copy them into the checkout,
Nix store, an NTFS volume, or the backup repository they unlock. No permission
repair, key substitution, automatic rotation or global tool configuration occurs.

Published files are exactly infra/targets/lab/enrollment/{identity.json,
builder.sops.json,app.sops.json}. Commit these public artifacts after enrollment.
Builder and recovery age identities open the deployment SSH private credential;
app and recovery open the Restic password and separate backup SFTP credential.
The operator/deployment/backup-client SSH keys, installed builder/app SSH host
keys, and all three age identities are distinct. Later provisioning must deliver
the private host/age identities securely to their intended hosts, and the
deployment credential to the builder. Nothing private enters flake evaluation.

Reruns verify private-to-public bindings and decrypted sealed values, including
recovery-only access and rejection of the other host and an empty identity set.
They preserve existing keys, public bytes and ciphertext. Missing working files
are restored only from a fully verified matching recovery kit. Existing mismatches
are always refused; retain them for diagnosis instead of overwriting them.

After interruption, inspect homelab-operation.sh status and private custody.
Reconcile that journal run as incomplete after establishing that no command is
still running, then use --recover to publish or restore the same complete kit.
A partial public stage must match the kit byte for byte. An incomplete generation
without a complete matching kit cannot be continued here: preserve it and resolve
custody explicitly; this command will never replace it with a fresh identity.
If the default kit is lost, --recover can reconstruct it from a fully validated
working copy, or --recovery-kit can supply an independently retained matching kit.
The supplied kit is read-only and must already meet the same native custody rules.
"""


def command(*args):
    result = subprocess.run([str(arg) for arg in args], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    require(result.returncode == 0, f"{args[0]} failed; command output withheld")
    return result.stdout


def checkout(recovering):
    git = ("git", "-C", REPO, "-c", "core.fsmonitor=false")
    require(command(*git, "branch", "--show-current").strip() == b"nixos-project-setup",
            "Use branch nixos-project-setup")
    allowed = {f"infra/targets/lab/enrollment/{name}" for name in PUBLIC_FILES}
    changes = set()
    for query in (("diff", "--name-only", "-z"), ("diff", "--cached", "--name-only", "-z"),
                  ("ls-files", "--others", "--exclude-standard", "-z")):
        changes.update(item.decode() for item in command(*git, *query).split(b"\0") if item)
    for name in changes:
        components = Path(name).parts
        staging = recovering and len(components) == 5 and components[:3] == ("infra", "targets", "lab") \
            and components[3].startswith(".enrollment-") and components[4] in PUBLIC_FILES
        require(name in allowed or staging,
                "Commit the enrollment implementation first; only its exact public artifacts may be uncommitted")
    return command(*git, "rev-parse", "HEAD").decode().strip()


def custody_paths(state):
    return state / "enrollment/lab", state / "recovery/lab"


def preflight(args, state, site):
    """Reject unsafe custody and fresh collisions before entering the write journal."""
    native_private_site(state)
    for path in (state / "enrollment", state / "recovery"):
        native_private_site(path)
    working, recovery = custody_paths(state)
    for path in (working, recovery):
        native_private_site(path)
        private_files(path)
    final = site.read("enrollment")
    if not args.recover and final is None:
        require(not site.directories() and not exists(working) and not exists(recovery),
                "Existing or interrupted enrollment custody found; preserve it and use --recover. "
                "A fresh identity is never generated over existing state")
        return "initialize", None
    source = args.recovery_kit or (recovery if exists(recovery) else working)
    require(args.recover or source == recovery,
            "Recovery kit is missing; use --recover to reconstruct it from a complete working copy "
            "or --recover --recovery-kit /absolute/kit")
    native_private_site(source)
    files = private_files(source)
    require(set(files) == BUNDLE_FILES,
            "A complete matching kit is required: just enroll lab --recover --recovery-kit /absolute/kit")
    record = validate_record(files["record.json"])
    public = {name: files[f"public/{name}"] for name in PUBLIC_FILES}
    require(public_hashes(public) == record["public_sha256"], "Custody record and public snapshot disagree")
    site.matches(public, record["enrollment_id"], recovering=args.recover)
    require(args.recover or final is not None, "Missing public enrollment; use --recover")
    # Validate both destinations in full before restoring either. Keys and sealed
    # values are verified after the journal is held, before any custody writes.
    matching_partial(working, files)
    matching_partial(recovery, files)
    return "recover" if args.recover else "validate", source


def generate(working, revision, tools):
    private_directory(working.parent)
    require(not exists(working), "Fresh enrollment collided with existing working custody")
    private_directory(working)
    record = dict(schema_version=1, target="lab", enrollment_id=str(uuid.uuid4()),
                  revision=revision, phase="preparing", public_sha256=None)
    write_json(working / "record.json", record)
    private_directory(working / "keys")
    private_directory(working / "public")
    tools.generate(working / "keys")
    ssh, age, keys = tools.projections(working / "keys")
    public = tools.seal(dict(schema_version=1, target="lab", enrollment_id=record["enrollment_id"],
                             ssh=ssh, age=age), keys)
    for name, data in public.items():
        new_private_file(working / "public" / name, data)
    tools.verify(working / "keys", public, record["enrollment_id"])
    record.update(phase="ready", public_sha256=public_hashes(public))
    write_json(working / "record.json", record)
    return bundle(working, tools)


def safe_error(error):
    # JSON/Unicode/parser and subprocess exceptions can contain private values.
    return str(error) if isinstance(error, RuntimeError) else f"{type(error).__name__}; private diagnostics withheld"


def enroll(args, state):
    run_id, observation = operation_context(state)
    revision = checkout(args.recover)
    report_path = observation.parent / f"enrollment-{uuid.uuid4().hex}.json"
    report = dict(operation_id=run_id, revision=revision, target="lab", status="started")
    write_json(report_path, report)
    try:
        empty_config = observation.parent / f"enrollment-tools-{uuid.uuid4().hex}"
        private_directory(empty_config)
        tools = KeyTools(empty_config)
        working, recovery = custody_paths(state)
        with PublicSite() as site:
            action, source = preflight(args, state, site)
            if action == "initialize":
                record, files, public = generate(working, revision, tools)
            else:
                record, files, public = bundle(source, tools)
            # Recheck all destinations before the first copy or publication.
            matching_partial(working, files)
            matching_partial(recovery, files)
            site.matches(public, record["enrollment_id"], recovering=args.recover)
            copy_missing(recovery, files)
            bundle(recovery, tools)  # Prove the recovery copy works independently.
            copy_missing(working, files)
            bundle(working, tools)
            site.publish(public, record["enrollment_id"])
            working_record = validate_record(private_files(working)["record.json"])
            if working_record["phase"] != "published":
                working_record["phase"] = "published"
                write_json(working / "record.json", working_record)
            site.recheck()
            report.update(status="verified", action=action, enrollment_id=record["enrollment_id"],
                          public_sha256=public_hashes(public), working=str(working), recovery_kit=str(recovery),
                          checks=["native-private-custody", "distinct-private-to-public-bindings",
                                  "scoped-sops-values", "recovery-only-decryption",
                                  "other-host-and-empty-identities-rejected", "independent-recovery-copy",
                                  "exact-public-publication"])
            write_json(report_path, report)
            before = private(observation)
            descriptor = os.open(observation, os.O_WRONLY | os.O_NOFOLLOW)
            with os.fdopen(descriptor, "w") as stream:
                require(identity(os.fstat(stream.fileno())) == before, "Journal observation changed while opening")
                stream.truncate(0)
                stream.write(f"Lab enrollment {record['enrollment_id']} verified; revision {revision}; "
                             f"independent recovery custody {recovery}; evidence {report_path}.\n")
                stream.flush()
                os.fsync(stream.fileno())
            print(json.dumps(dict(status="verified", action=action, evidence=str(report_path)), indent=2))
    except (Exception, KeyboardInterrupt) as error:
        report.update(status="needs-reconciliation", error=safe_error(error))
        write_json(report_path, report)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=GUIDE,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", choices=("lab",))
    parser.add_argument("--recover", action="store_true", help="complete the same enrollment from a verified existing kit")
    parser.add_argument("--recovery-kit", type=Path, help="read-only matching native kit; requires --recover")
    args = parser.parse_args()
    if args.recovery_kit is not None and not args.recover:
        parser.error("--recovery-kit requires --recover")
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        for name in ("bash", "git", "jq", "flock", "sync", "findmnt", "ssh-keygen", "age-keygen", "sops"):
            require(shutil.which(name), f"Missing {name}; enter the pinned nix develop shell")
        revision = checkout(args.recover)
        base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
        state = canonical(Path(base) / "nixos-homelab")
        native_private_site(state)
        operations = state / "operations"
        native_private_site(operations)
        if args.recovery_kit is not None:
            args.recovery_kit = canonical(args.recovery_kit)
        inherited = bool(os.environ.get("HOMELAB_OPERATION_ID") or os.environ.get("HOMELAB_OBSERVATION_FILE"))
        if inherited:
            state_directory()
            operation_context(state)
            enroll(args, state)
            return 0
        with read_lock(state) if exists(operations) else nullcontext():
            if exists(operations / "current"):
                journal_ready(state)
            with PublicSite() as site:
                action, _ = preflight(args, state, site)
        # operation.sh creates missing native state with umask 077, takes its
        # existing exclusive lock, and persists the operation before reentry.
        return subprocess.call([
            "bash", str(REPO / "scripts/homelab-operation.sh"), "run", "lab-enroll",
            f"{action.capitalize()} lab identities and independent recovery custody; revision {revision}",
            "python3", "-B", str(Path(__file__).resolve()), *sys.argv[1:],
        ], stdin=subprocess.DEVNULL)
    except (Exception, KeyboardInterrupt) as error:
        print(f"Enrollment refused: {safe_error(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
