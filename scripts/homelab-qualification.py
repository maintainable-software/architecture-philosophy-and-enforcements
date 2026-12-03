#!/usr/bin/env python3
"""Workstation entry point for disposable qualification and local review."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

from homelab_disk_state import read_json, require, write_json
from homelab_qualification_guest import Guest
from homelab_qualification_report import Report, abandon, merge_review, read_report
from homelab_qualification_resources import PROJECT, RUN_ID, capacity, claim, locked, read_owner, root_directory, teardown


ROOT = Path(__file__).resolve().parents[1]
SYSTEM = ROOT / "infra/lab/qualification-system.nix"
SHA = re.compile(r"[0-9a-f]{40}")
FIXTURE_SELECTOR = "infra/tests/homelab-fixture"
FIXTURE_HOOKS = {
    "http": "infra/tests/http-fixture-check.sh",
    "headless": "infra/tests/headless-fixture-check.sh",
}
REPOSITORY_CHECKS = {
    "npm-install": ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund",
                    "--fetch-retries=1", "--fetch-timeout=20000"],
    "eslint": ["node", "node_modules/eslint/bin/eslint.js", ".", "--max-warnings=0"],
    "node-architecture": ["node", "--test", "eslint-local-rules.test.js", "eslint-boundaries.test.js"],
    "docs": ["python3", "scripts/validate-docs.py"],
    "python": ["python3", "-m", "unittest", "discover", "-s", "scripts", "-p", "test_*.py"],
    "skills": ["bash", "scripts/sync-skills.sh", "--check"],
    "skills-tests": ["bash", "scripts/test-sync-skills.sh"],
    "operation-journal": ["bash", "scripts/test-homelab-operation.sh"],
}


class Canceled(RuntimeError):
    pass


class CommandFailed(RuntimeError):
    def __init__(self, label, status):
        super().__init__(f"{label} exited {status}")
        self.evidence = {"exit": status, "stdout": label + ".stdout", "stderr": label + ".stderr"}


class Run:
    def __init__(self, directory, report=None):
        self.directory = directory
        self.report = report
        self.interrupted = False

    def tick(self):
        if self.interrupted or cancellation(self.directory):
            raise Canceled("Qualification cancellation requested")
        (self.directory / "heartbeat").touch()

    def exec(self, label, arguments, *, input_path=None, allowed=(0,), max_seconds=None):
        self.tick()
        deadline = time.monotonic() + (max_seconds or 1800)
        output = self.directory / (label + ".stdout")
        errors = self.directory / (label + ".stderr")
        with output.open("xb") as stdout, errors.open("xb") as stderr:
            input_stream = input_path.open("rb") if input_path else None
            try:
                with subprocess.Popen(arguments, stdin=input_stream or subprocess.DEVNULL,
                                      stdout=stdout, stderr=stderr, start_new_session=True,
                                      env=command_environment()) as process:
                    try:
                        while process.poll() is None:
                            self.tick()
                            if max(os.fstat(stdout.fileno()).st_size, os.fstat(stderr.fileno()).st_size) > 512 * 1024**2:
                                raise RuntimeError(f"{label} exceeded its output budget")
                            if time.monotonic() >= deadline:
                                raise TimeoutError(f"{label} timed out")
                            time.sleep(0.25)
                    except BaseException:
                        if process.poll() is None:
                            os.killpg(process.pid, signal.SIGKILL)
                            process.wait()
                        raise
            finally:
                if input_stream is not None:
                    input_stream.close()
        if process.returncode not in allowed:
            raise CommandFailed(label, process.returncode)
        return process.returncode, output

    def checked(self, name, action):
        from homelab_qualification_scans import ScanError

        try:
            evidence = action()
            self.tick()
        except Canceled:
            self.report.record(name, "canceled")
            raise
        except ScanError as error:
            outcome = error.result["outcome"]
            status = "failed" if outcome == "failed" else "unavailable"
            self.report.record(name, status, **error.result)
            raise
        except CommandFailed as error:
            self.report.record(name, "failed", **error.evidence)
            raise
        except (OSError, TimeoutError) as error:
            self.report.record(name, "unavailable", detail=str(error))
            raise
        except (RuntimeError, ValueError, KeyError) as error:
            self.report.record(name, "failed", detail=str(error))
            raise
        self.report.record(name, "passed", **evidence)
        return evidence


def command_environment():
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith(("GIT_", "SSH_", "GITLEAKS_", "TRIVY_"))
                   and key not in {"BASH_ENV", "ENV", "NODE_OPTIONS", "NIX_CONFIG"}}
    environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0")
    return environment


def git(repository, *arguments, data=None):
    result = subprocess.run(
        ["git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null", "-C", str(repository), *arguments],
        input=data, capture_output=True, timeout=30, env=command_environment(),
    )
    require(result.returncode == 0, f"Trusted Git {arguments[0]} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def ref_revision(repository, ref):
    require(ref.startswith("refs/"), "Use a fully qualified local Git ref")
    git(repository, "check-ref-format", ref)
    return git(repository, "rev-parse", "--verify", ref + "^{commit}").decode().strip()


def review(repository, source_ref, base_ref, candidate=None):
    require(source_ref and base_ref and source_ref != base_ref, "Set both distinct review refs")
    base = ref_revision(repository, base_ref)
    source = ref_revision(repository, source_ref)
    require(base != source, "Review source and base are identical")
    tree = git(repository, "merge-tree", "--write-tree", base, source).decode().strip()
    require(SHA.fullmatch(tree), "Could not resolve a clean review integration tree")
    if candidate is None:
        candidate = git(repository, "-c", "user.name=Homelab Qualification",
                        "-c", "user.email=qualification@localhost", "commit-tree", tree,
                        "-p", base, "-p", source, "-m", "test: integrate current review").decode().strip()
    expected = f"{tree} {base} {source}"
    require(git(repository, "show", "-s", "--format=%T %P", candidate).decode().strip() == expected,
            "Candidate is not the integration of the current review source and base")
    return source, base, candidate


def digest(data):
    return hashlib.sha256(data).hexdigest()


def nixpkgs_pin(lock):
    data = json.loads(lock)
    node = data["nodes"][data["root"]]["inputs"]["nixpkgs"]
    locked_input = data["nodes"][node]["locked"]
    require(locked_input["type"] == "github" and locked_input["owner"] == "NixOS"
            and locked_input["repo"] == "nixpkgs" and SHA.fullmatch(locked_input["rev"]),
            "Qualification requires an official locked NixOS/nixpkgs input")
    return {key: locked_input[key] for key in ("rev", "narHash")}


def fixture_workload(repository, revision):
    entry = git(repository, "ls-tree", "-z", revision, "--", FIXTURE_SELECTOR)
    if not entry:
        return "http"
    require(re.fullmatch(rb"100(?:644|755) blob [0-9a-f]{40}\t" + FIXTURE_SELECTOR.encode() + b"\0", entry),
            "The tracked fixture selector must be a regular file")
    value = git(repository, "show", f"{revision}:{FIXTURE_SELECTOR}")
    for workload in FIXTURE_HOOKS:
        if value == (workload + "\n").encode():
            return workload
    raise RuntimeError("The tracked fixture selector must contain exactly http or headless followed by a newline")


def check_inputs(root, repository, target, revision, source_ref=None, base_ref=None, *, boot_recovery=False):
    require(target == "lab", "Only lab is enrolled for qualification")
    require(SHA.fullmatch(revision) and git(repository, "cat-file", "-t", revision) == b"commit\n",
            "Use the full candidate Git commit SHA")
    source = base = integrated = None
    if source_ref or base_ref:
        source, base, integrated = review(repository, source_ref, base_ref, revision)
    baseline = read_json(root / "baseline.json")
    require(baseline["target"] == target, "Wrong accepted qualification target")
    accepted = baseline["revision"]
    baseline_workload = None
    if accepted:
        require(SHA.fullmatch(accepted) and baseline["fixture"].startswith("/nix/store/")
                and digest(Path(baseline["evidence"]).read_bytes()) == baseline["evidence_sha256"],
                "Accepted baseline evidence is invalid")
        baseline_workload = baseline.get("workload", "http")
        require(baseline_workload == fixture_workload(repository, accepted),
                "Accepted baseline workload differs from its Git commit")
    candidate_workload = fixture_workload(repository, revision)
    baseline_lock = git(repository, "show", f"{accepted}:flake.lock") if accepted else None
    candidate_lock = git(repository, "show", f"{revision}:flake.lock")
    dependencies = git(repository, "show", f"{revision}:package-lock.json")
    hook_path = FIXTURE_HOOKS[candidate_workload]
    hook = git(repository, "show", f"{revision}:{hook_path}")
    trusted = ["homelab-qualification.py", "homelab_qualification_guest.py", "homelab_qualification_report.py",
               "homelab_qualification_resources.py", "homelab_qualification_scans.py"]
    definitions = {name: digest((ROOT / "scripts" / name).read_bytes()) for name in trusted}
    definitions[SYSTEM.name] = digest(SYSTEM.read_bytes())
    checks = {name: arguments for name, arguments in REPOSITORY_CHECKS.items()}
    if "package-lock.json" not in git(repository, "ls-tree", "--name-only", revision).decode().splitlines():
        raise RuntimeError("Missing tracked dependency lock")
    checks.update({
        "allocation": {"owner_schema": 1, "network": "restricted-slirp", "slots": 1},
        "sources": {"scope": "exact Git candidate and accepted baseline", "definition": definitions},
        "nixpkgs-inputs": {"scope": "verified runner, baseline and candidate pins", "definition": definitions},
        "build": {"fixture": candidate_workload, "definition": definitions},
        "gitleaks": {"scope": "commits reachable from exact candidate", "definition": definitions},
        "trivy": {"scope": ["npm lock"] + (["HTTP fixture runtime"] if candidate_workload == "http" else []),
                  "definition": definitions},
        "fixture-hook": {"path": hook_path, "sha256": digest(hook)},
        "fresh-install": {"fixture": baseline_workload or candidate_workload, "definition": definitions},
        "fixture-suite": {"fixture": candidate_workload, "definition": definitions},
    })
    if accepted:
        checks["upgrade"] = {"starting_revision": accepted, "starting_workload": baseline_workload,
                             "fixture": candidate_workload, "definition": definitions}
    if boot_recovery:
        require(accepted, "The failed boot drill requires an accepted baseline")
        require(revision != accepted, "The failed boot drill requires a candidate distinct from the baseline")
        checks["boot-recovery"] = {"starting_revision": accepted, "starting_workload": baseline_workload,
                                   "method": "GRUB one-time boot and owned libvirt reset", "definition": definitions}
    return {
        "project": PROJECT, "target": target, "candidate": revision, "source": source, "base": base,
        "integrated": integrated, "accepted_baseline": accepted,
        "target_inputs": {
            "repository": str(repository), "source_ref": source_ref, "base_ref": base_ref,
            "baseline": baseline, "baseline_nixpkgs": nixpkgs_pin(baseline_lock) if baseline_lock else None,
            "baseline_workload": baseline_workload, "candidate_workload": candidate_workload,
            "baseline_flake_lock_sha256": digest(baseline_lock) if baseline_lock else None,
            "candidate_flake_lock_sha256": digest(candidate_lock), "npm_lock_sha256": digest(dependencies),
            "candidate_nixpkgs": nixpkgs_pin(candidate_lock), "runner_nixpkgs": nixpkgs_pin((ROOT / "flake.lock").read_bytes()),
        },
        "check_definitions": checks,
    }


def prefetch(run, label, pin):
    _, output = run.exec(label, ["nix", "flake", "prefetch", "--json",
                                 "github:NixOS/nixpkgs/" + pin["rev"]])
    fetched = json.loads(output.read_text())
    require(fetched["hash"] == pin["narHash"], "Locked Nixpkgs source digest changed")
    return fetched["storePath"]


def prepare_nixpkgs(run, guest, target, runner_path):
    runner = target["runner_nixpkgs"]
    fetched = {(runner["rev"], runner["narHash"]): runner_path}
    sources = {"runner": runner_path}
    for role in ("baseline", "candidate"):
        pin = target[role + "_nixpkgs"]
        if pin is None:
            continue
        key = (pin["rev"], pin["narHash"])
        if key not in fetched:
            path = prefetch(run, role + "-nixpkgs", pin)
            guest.add_nixpkgs(role, path)
            fetched[key] = path
        sources[role] = fetched[key]
    return sources


def cancellation(directory):
    try:
        return read_json(directory / "cancel.json")["reason"]
    except FileNotFoundError:
        return None


def request_cancel(directory, reason):
    with locked(directory / "decision.lock"):
        if cancellation(directory) is None:
            write_json(directory / "cancel.json", {"reason": reason, "requested_at": time.time()})


def cancel_predecessors(root, directory, inputs):
    if not inputs["source"]:
        return
    current = inputs["target_inputs"]
    for previous in root.iterdir():
        if previous == directory or not RUN_ID.fullmatch(previous.name) or not previous.is_dir():
            continue
        with locked(previous / "decision.lock"):
            if not (previous / "report.json").is_file() or cancellation(previous):
                continue
            report = read_report(previous)
            earlier = report["inputs"]
            target = earlier["target_inputs"]
            if (report["status"] == "in_progress" and earlier["target"] == inputs["target"]
                and all(target[key] == current[key] for key in ("repository", "source_ref", "base_ref"))
                and (earlier["source"], earlier["base"]) != (inputs["source"], inputs["base"])):
                write_json(previous / "cancel.json", {"reason": "superseded", "requested_at": time.time(),
                                                     "successor": directory.name})


def admit(root, repository, run, inputs):
    target = inputs["target_inputs"]
    with locked(root / "review-submit.lock"):
        # A contender becomes visible to the cancellation sweep only while it
        # holds the same lock as the ref recheck and admission.
        run.report = Report(run.directory, inputs, inputs["check_definitions"])
        run.tick()
        if target["source_ref"]:
            review(repository, target["source_ref"], target["base_ref"], inputs["candidate"])
        cancel_predecessors(root, run.directory, inputs)


@contextmanager
def queued(root, run):
    with (root / "capacity.lock").open("a+b") as queue:
        while True:
            run.tick()
            try:
                fcntl.flock(queue, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.25)
        while any((directory / "assets").exists() for directory in root.iterdir()
                  if RUN_ID.fullmatch(directory.name)):
            run.tick()
            reap(root)
            time.sleep(0.25)
        yield


def run_checks(run, owner, repository, inputs):
    from homelab_qualification_scans import gitleaks, trivy

    candidate = inputs["candidate"]
    accepted = inputs["accepted_baseline"]
    target = inputs["target_inputs"]
    workload = target["candidate_workload"]
    baseline_workload = target["baseline_workload"]
    recovery = "boot-recovery" in inputs["check_definitions"]
    guest = Guest(run, owner, SYSTEM, include_http="http" in (workload, baseline_workload), boot_recovery=recovery)
    candidate_lock = run.directory / "package-lock.json"
    candidate_lock.write_bytes(git(repository, "show", f"{candidate}:package-lock.json"))

    def allocation():
        measured = capacity(run.directory)
        runner_nixpkgs = prefetch(run, "runner-nixpkgs", target["runner_nixpkgs"])
        return {**measured, **guest.prepare(runner_nixpkgs), "nixpkgs": runner_nixpkgs,
                "owner": owner, "network_boundary": "QEMU slirp restrict=on, loopback ingress only"}

    allocated = run.checked("allocation", allocation)
    def stage_sources():
        guest.send_sources(repository, candidate, accepted)
        return {"candidate": candidate, "accepted_baseline": accepted}

    run.checked("sources", stage_sources)
    run.checked("fixture-hook", lambda: guest.check("fixture-hook", ["bash", FIXTURE_HOOKS[workload]]))
    run.checked("gitleaks", lambda: gitleaks(run, repository, candidate))
    for name, arguments in REPOSITORY_CHECKS.items():
        forward = ("npm",) if name == "npm-install" else ()
        run.checked(name, lambda: guest.check(name, arguments, forward=forward))

    nixpkgs = run.checked("nixpkgs-inputs", lambda: prepare_nixpkgs(
        run, guest, target, allocated["nixpkgs"]))
    marker = guest.seed_marker()
    boot = allocated["boot"]
    candidate_outputs = run.checked("build", lambda: guest.build(
        "candidate", candidate, nixpkgs["candidate"], workload))
    run.checked("trivy", lambda: trivy(run, candidate_lock,
                                      guest.stage_runtime(candidate_outputs["system"]) if workload == "http" else None))

    first = accepted or candidate
    def install_fresh():
        starting = (guest.build("baseline", accepted, nixpkgs["baseline"], baseline_workload)
                    if accepted else candidate_outputs)
        if accepted:
            require(starting["fixture"] == target["baseline"]["fixture"],
                    "Seeded fixture output differs from the accepted baseline")
        return guest.install("fresh", first, starting, boot, marker)

    fresh = run.checked("fresh-install", install_fresh)
    installed = fresh
    if accepted:
        def upgrade():
            installed = guest.install("upgrade", candidate, candidate_outputs, fresh["boot_id"], marker)
            require(installed["root_uuid"] == fresh["root_uuid"], "Upgrade used a different root filesystem")
            return installed

        installed = run.checked("upgrade", upgrade)
    run.checked("fixture-suite", lambda: guest.fixture_suite(workload))
    if recovery:
        run.checked("boot-recovery", lambda: guest.recover_failed_boot(fresh, installed))


def qualify(root, repository, args):
    inputs = check_inputs(root, repository, args.target, args.revision, args.source_ref, args.base_ref,
                          boot_recovery=args.boot_recovery)
    with claim(root, args.run_id, args.lease_seconds) as (directory, owner):
        run = Run(directory)
        previous_handlers = {sig: signal.signal(sig, lambda *_: setattr(run, "interrupted", True))
                             for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            admit(root, repository, run, inputs)
            with queued(root, run):
                try:
                    run_checks(run, owner, repository, inputs)
                except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                    print(str(error), file=sys.stderr)
                finally:
                    destroy_and_finish(directory, owner, run.report, run.interrupted)
        except Canceled:
            destroy_and_finish(directory, owner, run.report, canceled=True)
        except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            if run.report is None:
                raise
            print(str(error), file=sys.stderr)
            destroy_and_finish(directory, owner, run.report, run.interrupted)
        finally:
            for sig, previous in previous_handlers.items():
                signal.signal(sig, previous)
        state = read_report(directory)["status"]
        print(f"{state} {directory / 'report.json'}")
        return int(state != "passed")


def destroy_and_finish(directory, owner, report, canceled):
    try:
        destroyed = teardown(directory, owner)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        destroyed = {"guest_absent": False, "disk_absent": False, "detail": str(error)}
    with locked(directory / "decision.lock"):
        reason = cancellation(directory)
        report.finish(destroyed, canceled=canceled or bool(reason), superseded=reason == "superseded")


def cleanup(directory, reason):
    owner = read_owner(directory)
    request_cancel(directory, reason)
    with locked(directory / "runner.lock"):
        observation = teardown(directory, owner)
        abandon(directory, observation, superseded=cancellation(directory) == "superseded")
    return observation


def reap(root):
    recovered = []
    for directory in sorted(root.iterdir()):
        if not directory.is_dir() or not RUN_ID.fullmatch(directory.name):
            continue
        owner = read_owner(directory)
        if time.time() - (directory / "heartbeat").stat().st_mtime < owner["lease_seconds"]:
            continue
        try:
            with locked(directory / "runner.lock", nonblocking=True):
                if (directory / "teardown.json").exists() and not (directory / "assets").exists():
                    if not (directory / "report.json").is_file() or read_report(directory)["status"] != "in_progress":
                        continue
                request_cancel(directory, "expired")
                observation = teardown(directory, owner)
                abandon(directory, observation, superseded=cancellation(directory) == "superseded")
                recovered.append(observation)
        except BlockingIOError:
            continue
    return recovered


def merge_current_review(root, repository, target, run_id, source_ref, base_ref, *, boot_recovery=False, ref_lock=None):
    require(RUN_ID.fullmatch(run_id), "Invalid qualification run ID")
    directory = root / run_id
    with locked(directory / "decision.lock"):
        require(not cancellation(directory), "The review run was canceled")
        data = read_report(directory)
        expected = check_inputs(root, repository, target, data["inputs"]["candidate"], source_ref, base_ref,
                                boot_recovery=boot_recovery)
        return merge_review(repository, source_ref=source_ref, base_ref=base_ref, directory=directory,
                            expected_inputs=expected, ref_lock=ref_lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    qualify_parser = commands.add_parser("qualify")
    qualify_parser.add_argument("target")
    qualify_parser.add_argument("revision")
    qualify_parser.add_argument("run_id")
    qualify_parser.add_argument("--source-ref")
    qualify_parser.add_argument("--base-ref")
    qualify_parser.add_argument("--boot-recovery", action="store_true",
                                help="Rehearse a failed one-time boot and recover the accepted baseline")
    qualify_parser.add_argument("--lease-seconds", type=int, default=120, choices=range(5, 3601),
                                metavar="SECONDS")
    cleanup_parser = commands.add_parser("cleanup")
    cleanup_parser.add_argument("run_id")
    commands.add_parser("reap")
    integrate = commands.add_parser("integrate")
    integrate.add_argument("source_ref")
    integrate.add_argument("base_ref")
    merge = commands.add_parser("merge")
    merge.add_argument("target")
    merge.add_argument("run_id")
    merge.add_argument("source_ref")
    merge.add_argument("base_ref")
    merge.add_argument("--boot-recovery", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    root = root_directory()
    if hasattr(args, "run_id"):
        require(RUN_ID.fullmatch(args.run_id), "Invalid qualification run ID")
        directory = root / args.run_id
    if args.action == "cleanup":
        print(json.dumps(cleanup(directory, "operator")))
        return 0
    if args.action == "reap":
        print(json.dumps(reap(root)))
        return 0
    repository = Path(os.environ.get("HOMELAB_QUALIFICATION_REPOSITORY", ROOT)).resolve(strict=True)
    if args.action == "qualify":
        return qualify(root, repository, args)
    if args.action == "integrate":
        print(review(repository, args.source_ref, args.base_ref)[2])
    if args.action == "merge":
        registration = root.parent / "releases/lab/config.json"
        protected = None
        if args.base_ref == "refs/heads/main":
            protected = "Use release-merge for the registered fixture repository's main"
        elif args.base_ref.startswith("refs/tags/release/"):
            protected = "Release tags in the registered fixture repository are immutable"
        if protected and registration.exists():
            common = git(repository, "rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip()
            require(Path(common).resolve(strict=True) != Path(read_json(registration)["repository"]["path"]),
                    protected)
        print(merge_current_review(root, repository, args.target, args.run_id, args.source_ref, args.base_ref,
                                   boot_recovery=args.boot_recovery))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"qualification: {error}", file=sys.stderr)
        sys.exit(1)
