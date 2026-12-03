#!/usr/bin/env python3
"""Trusted local receive, qualification and release commands for the enrolled lab."""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid

from homelab_disk_state import (
    canonical, operation_context, outside_checkout, private, read_json, require, state_directory, sync_directory,
    write_json,
)
from homelab_qualification_report import read_report
from homelab_qualification_resources import RUN_ID, locked
from homelab_release import ReleaseController, target_lock
from homelab_release_git import HEADER, MAIN, ReleaseError, ReleaseGit
from homelab_release_lab import Lab, sha256, verify_runtime_sources


ROOT = Path(__file__).resolve().parents[1]
SELF = Path("scripts/homelab-release.py")
JOURNAL = Path("scripts/homelab-operation.sh")
QUALIFY = Path("scripts/homelab-qualification.py")
REVIEW = "refs/heads/review/"
ZERO = "0" * 40
HEX = re.compile(r"[0-9a-f]{40}")
EVENT = re.compile(r"event-[0-9a-f]{32}")


def command(args, **options):
    return subprocess.run([str(x) for x in args], check=True, **options)


def qualification():
    spec = importlib.util.spec_from_file_location("homelab_workstation_qualification", ROOT / QUALIFY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def snapshot():
    commit = command(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    require(command(["git", "-C", ROOT, "branch", "--show-current"], capture_output=True, text=True).stdout.strip()
            == "nixos-project-setup", "Register M5 tooling from the implementation branch")
    with tempfile.TemporaryDirectory(prefix="homelab-tooling-") as work:
        tree = Path(work) / "homelab-release-tooling"
        tree.mkdir()
        data = command(["git", "-C", ROOT, "archive", commit], capture_output=True).stdout
        command(["tar", "-xf", "-", "-C", tree], input=data)
        store = command(["nix-store", "--add", tree], capture_output=True, text=True).stdout.strip()
    return commit, store


def anchor(evidence):
    app = evidence["app"]
    marker = app["marker"]
    return dict(disk=app["disk"], filesystem_uuids=app["filesystem_uuids"], marker_sha256=marker["sha256"],
                marker_meta=[str(marker["inode"]), str(marker["uid"]), str(marker["gid"]), marker["mode"].removeprefix("0o")])


def register(state, args):
    repository = canonical(Path(args.repository))
    outside_checkout(repository)
    private(repository, directory=True)
    git = ReleaseGit(repository)
    git.require_ancestor(args.start, git.tip())
    directory = state / "releases/lab"
    config_path = directory / "config.json"
    commit, source = snapshot()
    if config_path.exists():
        config = read_json(config_path)
        require(config["repository"] == git.identity() and config["start"] == args.start and config["ca"] == args.ca,
                "The release controller is already bound to another repository, start or CA")
        if not (directory / "state.json").exists():
            baseline = read_json(state / "qualifications/baseline.json")
            raw = Path(baseline["evidence"]).read_bytes()
            require(sha256(raw) == baseline["evidence_sha256"], "The accepted starting evidence changed")
            config["anchor"] = anchor(json.loads(raw))
    else:
        baseline = read_json(state / "qualifications/baseline.json")
        raw = Path(baseline["evidence"]).read_bytes()
        require(sha256(raw) == baseline["evidence_sha256"], "The accepted starting evidence changed")
        evidence = json.loads(raw)
        ca = canonical(Path(args.ca))
        require(sha256(ca.read_bytes()) == evidence["builder_https"]["pinned_root_pem_sha256"],
                "CA differs from the accepted pinned fixture observation")
        for parent in (directory.parent, directory, directory / "events", directory / "hooks"):
            parent.mkdir(mode=0o700, exist_ok=True)
            private(parent, directory=True)
        require(shutil.which("gitleaks") and shutil.which("trivy") and shutil.which("xorriso"),
                "Register inside the pinned nix develop environment")
        config = dict(tooling=source, commit=commit, repository=git.identity(), start=args.start, ca=str(ca),
                      ca_sha256=sha256(ca.read_bytes()), anchor=anchor(evidence), python=sys.executable,
                      environment={key: value for key, value in os.environ.items() if key in
                                   ("PATH", "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "SSL_CERT_FILE", "NIX_SSL_CERT_FILE")})
    config.update(tooling=source, commit=commit)
    link = directory / ("tooling-" + commit)
    if not link.is_symlink():
        command(["nix-store", "--add-root", link, "--indirect", "--realise", source], stdout=subprocess.DEVNULL)
    require(link.is_symlink() and os.readlink(link) == source, "Trusted tooling root differs from the selected commit")
    staged = directory / ("registration-" + commit + ".json")
    write_json(staged, config)
    return subprocess.run(["bash", str(Path(config["tooling"]) / JOURNAL), "run", "release-adopt",
                           f"Verify enrolled lab release tooling for {repository}", *launcher(config, "install", commit)],
                          cwd=config["tooling"], env=environment(config)).returncode


def environment(config):
    return {**config["environment"], "HOME": str(Path.home()), "LC_ALL": "C", "PYTHONDONTWRITEBYTECODE": "1"}


def launcher(config, *args):
    return [config["python"], "-B", str(Path(config["tooling"]) / SELF), *args]


def run_registered(config, *args):
    env = environment(config)
    inherited = ()
    if args[0] == "journaled":
        operation, observation = operation_context(state_directory())
        env.update(HOMELAB_OPERATION_ID=operation, HOMELAB_OBSERVATION_FILE=str(observation))
        inherited = (9,)
    return subprocess.run(launcher(config, *args), cwd=config["tooling"], env=env, pass_fds=inherited).returncode


class Command:
    def __init__(self, state, config):
        self.state = state
        self.config = config
        self.directory = state / "releases/lab"
        self.repository = Path(config["repository"]["path"])
        private(self.repository, directory=True)
        self.git = ReleaseGit(self.repository)
        require(self.git.identity() == config["repository"], "Registered fixture repository identity changed")

    def run_qualification(self, *args, **options):
        return command([self.config["python"], "-B", ROOT / QUALIFY, *args],
                       env={**environment(self.config), "HOMELAB_QUALIFICATION_REPOSITORY": str(self.repository)},
                       **options)

    def controller(self, *, recovery=False, live=None):
        qual = qualification()

        def expected(revision, workload):
            inputs = qual.check_inputs(self.state / "qualifications", self.repository, "lab", revision,
                                       boot_recovery=recovery)
            verify_runtime_sources(self.git, revision, inputs["target_inputs"]["candidate_workload"])
            return inputs

        return ReleaseController(self.state, self.repository, "lab", live or Lab(self.state, self.config), expected)

    def install(self):
        _, observation = operation_context(self.state)
        lab = Lab(self.state, self.config)
        with target_lock(self.state, "lab"):
            lab.install()
            write_json(self.directory / "config.json", self.config)
            link = self.directory / "current-tooling"
            replacement = self.directory / ("current-" + uuid.uuid4().hex)
            replacement.symlink_to(self.config["tooling"])
            os.replace(replacement, link)
            sync_directory(self.directory)
        controller = self.controller(live=lab)
        accepted = None if controller.state_path.exists() else lab.adopt(self.repository)
        result = controller.initialize(self.config["start"], accepted)
        directory = self.directory / "hooks"
        for name in ("pre-receive", "post-receive"):
            script = directory / name
            hook_config = dict(self.config, tooling=str(link))
            data = ("#!" + shutil.which("bash") + "\nexec "
                    + shlex.join(launcher(hook_config, name)) + "\n")
            if script.exists():
                require(script.read_text() == data, "The installed trusted receive hook changed")
            else:
                script.write_text(data)
                script.chmod(0o700)
        command(["git", "-C", self.repository, "config", "core.hooksPath", directory])
        prefix = ["env", *[f"{key}={value}" for key, value in environment(self.config).items()]]
        result["receivepack"] = shlex.join([*prefix, *launcher(self.config, "receive")])
        observation.write_text(f"Enrolled release {result['state']['accepted']['revision']} verified for {self.repository}.\n")
        return result

    def receive(self, repository):
        require(Path(repository).resolve(strict=True) == self.repository, "Receive request targets a different repository")
        with target_lock(self.state, "lab") as lock:
            return subprocess.run(["git", "receive-pack", str(self.repository)], env={
                **environment(self.config), "HOMELAB_TRUSTED_RECEIVE": str(self.repository)
            }, pass_fds=(lock,)).returncode

    def updates(self):
        require(os.environ.get("HOMELAB_TRUSTED_RECEIVE") == str(self.repository),
                "Use the registered fixture remote's receive-pack")
        raw = sys.stdin.buffer.read(64 * 1024 + 1)
        require(len(raw) <= 64 * 1024, "Receive event exceeds its limit")
        for line in raw.decode().splitlines():
            old, new, ref = line.split()
            require(HEX.fullmatch(old) and HEX.fullmatch(new), "Invalid received Git identities")
            yield old, new, ref

    def pre_receive(self):
        for old, new, ref in self.updates():
            if ref == MAIN:
                require(old != ZERO and new != ZERO, "Main is an existing protected ref")
                # Git's receive quarantine contains the newly pushed commits.
                command(["git", "--no-replace-objects", "-C", self.repository, "merge-base", "--is-ancestor", old, new],
                        stdout=subprocess.DEVNULL)
                messages = command(["git", "--no-replace-objects", "-C", self.repository, "log", "-z",
                                    "--format=%B", f"{old}..{new}"], capture_output=True, text=True).stdout
                require(all(HEADER.fullmatch(message.partition("\n")[0])
                            for message in messages.removesuffix("\0").split("\0")),
                        "Each commit entering main requires a semantic header")
            elif ref.startswith(REVIEW):
                require(ref != REVIEW, "Use a named review ref")
            else:
                require(ref.startswith("refs/tags/") and not ref.startswith("refs/tags/release/"),
                        "Only main, review refs and non-release tags accept pushes")

    def queue(self, old, revision, ref):
        kind = ("main" if ref == MAIN else ("review-close" if revision == ZERO else "review")
                if ref.startswith(REVIEW) else "tag")
        event = "event-" + uuid.uuid4().hex
        directory = self.directory / "events" / event
        directory.mkdir(mode=0o700)
        status = "ignored-tag" if kind == "tag" else "queued"
        write_json(directory / "event.json", dict(id=event, kind=kind, old=old, revision=revision, ref=ref, status=status))
        if kind != "tag":
            with (directory / "worker.log").open("xb") as log:
                subprocess.Popen(launcher(self.config, "event", event), cwd=ROOT, env=environment(self.config),
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        return event

    def post_receive(self):
        for update in self.updates():
            print("homelab release " + self.queue(*update), flush=True)

    def merge(self, run_id, source_ref):
        require(RUN_ID.fullmatch(run_id) and source_ref.startswith(REVIEW), "Use a trusted review ref and run ID")
        with target_lock(self.state, "lab") as lock:
            previous = self.git.tip()
            candidate = read_report(self.state / "qualifications" / run_id)["inputs"]["candidate"]
            self.git.eligible(self.config["start"], self.config["start"], candidate)
            merged = qualification().merge_current_review(self.state / "qualifications", self.repository,
                                                          "lab", run_id, source_ref, MAIN, ref_lock=lock)
            revision = self.git.tip()
            require(merged == revision and revision != previous, "Merge gate did not update main")
            return {"revision": revision, "event": self.queue(previous, revision, MAIN)}

    def close_review(self, ref, old):
        with target_lock(self.state, "lab"):
            updated = command(["git", "-C", self.repository, "for-each-ref", "--format=%(refname)", ref],
                              text=True, capture_output=True).stdout.splitlines()
            if ref in updated:
                return
            for directory in (self.state / "qualifications").iterdir():
                if not (directory / "report.json").is_file():
                    continue
                data = read_report(directory)
                inputs = data["inputs"]["target_inputs"]
                if (inputs["repository"] == str(self.repository) and inputs["source_ref"] == ref
                        and data["inputs"]["source"] == old and data["status"] == "in_progress"):
                    self.run_qualification("cleanup", directory.name)

    def event(self, event_id):
        require(EVENT.fullmatch(event_id), "Invalid receive event")
        directory = self.directory / "events" / event_id
        event = read_json(directory / "event.json")
        require(event["status"] == "queued", "Event is no longer queued")
        revision = event["revision"]
        report_id = event_id
        try:
            if event["kind"] == "main":
                if self.git.skipped(revision):
                    return self.event_result(directory, event, "skipped")
                extra = []
                drill = self.directory / "drill.json"
                if drill.exists() and read_json(drill) == {"action": "boot-recovery", "revision": revision}:
                    extra.append("--boot-recovery")
            elif event["kind"] == "review-close":
                self.close_review(event["ref"], event["old"])
                return self.event_result(directory, event, "review-closed")
            else:
                qual = qualification()
                if qual.ref_revision(self.repository, event["ref"]) != revision:
                    return self.event_result(directory, event, "superseded")
                _, _, revision = qual.review(self.repository, event["ref"], MAIN)
                extra = ["--source-ref", event["ref"], "--base-ref", MAIN]
            event.update(status="qualifying", run_id=report_id, candidate=revision)
            write_json(directory / "event.json", event)
            self.run_qualification("qualify", "lab", revision, report_id, *extra)
            if event["kind"] == "review":
                return self.event_result(directory, event, "review-qualified")
            with locked(self.directory / "journal-dispatch.lock"):
                result = self.journal("promote", f"Qualify and promote lab main {revision} from {report_id}",
                                      revision, report_id)
            return self.event_result(directory, event, result["status"], journal=result.get("journal"), result=result)
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
            print(error, file=sys.stderr, flush=True)
            return self.event_result(directory, event, "rejected", reason=str(error)[:2048])

    @staticmethod
    def event_result(directory, event, status, **fields):
        event.update(status=status, **fields)
        write_json(directory / "event.json", event)
        return event

    def inputs(self, run_id):
        require(RUN_ID.fullmatch(run_id), "Use a valid qualification run ID")
        report = read_report(self.state / "qualifications" / run_id)
        workload = report["inputs"]["target_inputs"]["candidate_workload"]
        return self.controller(recovery="boot-recovery" in report["required_checks"]), workload

    def journal(self, action, summary, *args):
        config = read_json(self.directory / "config.json")
        source = Path(config["tooling"])
        result = subprocess.run(["bash", str(source / JOURNAL), "run", "release-" + action, summary,
                                 *launcher(config, "journaled", action, *args)], cwd=source,
                                env=environment(config), text=True, stdout=subprocess.PIPE)
        require(result.returncode == 0, "Release operation requires journal reconciliation")
        return json.loads(result.stdout)

    def journaled(self, action, args):
        operation, observation = operation_context(self.state)
        if action in ("promote", "retry-unstarted"):
            revision, run_id = args
            controller, workload = self.inputs(run_id)
            release = controller.promote if action == "promote" else controller.retry_unstarted
            arguments = (revision, run_id, workload)
        elif action == "resume":
            run_id, = args
            controller, workload = self.inputs(run_id)
            release, arguments = controller.resume, (run_id, workload)
        else:
            controller = self.controller()
            release = controller.reconcile_live if action == "reconcile" else controller.rollback_previous
            arguments = args
        try:
            result = release(*arguments)
        except ReleaseError as error:
            result = controller.status()
            result.update(status="rejected", reason=str(error))
        state = result["state"]
        result["journal"] = operation
        serving = (state["serving"] or {}).get("revision")
        accepted = (state["accepted"] or {}).get("revision")
        if state["hold"] and serving is None:
            print(json.dumps(result, sort_keys=True), flush=True)
            raise RuntimeError("Pinned observation is unavailable. Reconcile this journal before the next operation")
        observation.write_text(f"Release {result['status']}. Serving {serving}. Accepted {accepted}. "
                               f"Evidence {self.directory / 'state.json'}.\n")
        return result

    def status(self, expected=None):
        lab = Lab(self.state, self.config)
        result = self.controller(live=lab).status()
        observed = lab.observe()
        result["live"] = observed
        if expected is not None:
            state = result["state"]
            manifests = [*filter(None, (state["attempted"], state["accepted"], state["fallback"]))]
            manifest = next((release for release in manifests if release["revision"] == expected), None)
            require(manifest is not None, "Revision is not a recorded release for lab")
            result = lab.smoke(manifest, observed, None)
            after = lab.observe()
            require(after == observed, "App changed during the read-only smoke")
        return result


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    arguments = {
        "init": ("target", "repository", "start", "ca"), "install": ("commit",), "receive": ("repository",),
        "pre-receive": (), "post-receive": (), "event": ("event_id",), "merge": ("target", "run_id", "source_ref"),
        "promote": ("target", "revision", "run_id"), "retry-unstarted": ("target", "revision", "run_id"),
        "rollback": ("target", "reason"), "resume": ("target", "run_id"), "reconcile": ("target",),
        "status": ("target",), "smoke": ("target", "revision"),
    }
    for action, names in arguments.items():
        child = actions.add_parser(action)
        for name in names:
            child.add_argument(name)
    journaled = actions.add_parser("journaled")
    journaled.add_argument("operation", choices=("promote", "retry-unstarted", "rollback", "resume", "reconcile"))
    journaled.add_argument("args", nargs="*")
    args = parser.parse_args(argv)
    require(getattr(args, "target", "lab") == "lab", "Only the enrolled lab target is registered")
    state = state_directory()
    if args.action == "init":
        return register(state, args)
    if args.action == "install":
        require(HEX.fullmatch(args.commit), "Use exact staged registration commit")
        config = read_json(state / "releases/lab" / ("registration-" + args.commit + ".json"))
    else:
        config = read_json(state / "releases/lab/config.json")
    if str(ROOT) != config["tooling"]:
        return run_registered(config, *argv)
    ctl = Command(state, config)
    if args.action == "receive":
        return ctl.receive(args.repository)
    if args.action == "pre-receive":
        ctl.pre_receive()
        return 0
    if args.action == "post-receive":
        ctl.post_receive()
        return 0
    if args.action == "event":
        result = ctl.event(args.event_id)
    elif args.action == "install":
        result = ctl.install()
    elif args.action == "merge":
        result = ctl.merge(args.run_id, args.source_ref)
    elif args.action == "journaled":
        result = ctl.journaled(args.operation, args.args)
    elif args.action in ("status", "smoke"):
        result = ctl.status(getattr(args, "revision", None))
    else:
        values = tuple(getattr(args, name) for name in arguments[args.action] if name != "target")
        result = ctl.journal(args.action, f"M5 {args.action} lab {' '.join(values)}", *values)
    print(json.dumps(result, indent=2, sort_keys=True))
    return int(args.action in ("promote", "retry-unstarted", "rollback", "resume", "reconcile")
               and result["status"] in ("held", "rejected"))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main(sys.argv[1:]))
    except (RuntimeError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f"release: {error}", file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(str(error.stderr)[:2048], file=sys.stderr)
        sys.exit(1)
