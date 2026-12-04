"""Qualify and promote an immutable counter release on its dedicated local target."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

from homelab_disk_state import operation_context, private, read_json, state_directory, sync_directory, write_json
from homelab_qualification_report import Report, abandon, read_report
from homelab_qualification_resources import PROJECT, RUN_ID
from homelab_release import _artifacts, target_lock
from homelab_release_git import ReleaseGit, require


TARGET = "counter"
SELECTOR = "infra/targets/counter/schema"
DISK_FIELDS = ("domain", "disk_serial", "root_uuid", "marker_sha256")
CLOSURE_FIELDS = ("system", "profile", "booted")
HERE = Path(__file__).resolve().parent


def directory(path):
    if not path.exists():
        path.mkdir(mode=0o700)
        sync_directory(path.parent)
    private(path, directory=True)
    return path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def passing_report(job, inputs):
    report = read_report(job)
    checks = set(inputs["check_definitions"])
    require(report["inputs"] == inputs, "Counter qualification inputs changed; qualify the current tip and baseline")
    require(report["status"] == "passed" and checks == set(report["checks"]) == set(report["required_checks"])
            and all(item["result"] == "passed" for item in report["checks"].values())
            and all(report["teardown"].get(key) is True for key in ("guest_absent", "disk_absent")),
            "Promotion requires passing checks and confirmed guest and disk teardown")
    expected = {"fresh", "upgrade"} if inputs["accepted_baseline"] else {"fresh"}
    machines = report["teardown"].get("machines", {})
    require(set(machines) == expected
            and all(item.get(key) is True for item in machines.values() for key in ("guest_absent", "disk_absent")),
            "Missing per-VM proof of guest and disk teardown")
    return report


def disk(identity):
    return {field: identity[field] for field in DISK_FIELDS}


def booted(identity, system):
    return all(identity[field] == system for field in CLOSURE_FIELDS)


def one_completed(observation, expected_jobs=None):
    data = observation["database"]
    jobs = data["jobs"]
    require(data["counts"] == [1, 1] and len(jobs) == 1 and len(jobs[0]) == 2
            and type(jobs[0][0]) is int and jobs[0][0] > 0 and jobs[0][1] == 1,
            "Expected one identified, completed job")
    if expected_jobs is not None:
        require(jobs == expected_jobs, "The original completed job did not survive")
    return jobs


def verify_pending_seed(seeded, completed_jobs, boot_id):
    database = seeded["database"]
    jobs = database["jobs"]
    require(seeded["boot_id"] == boot_id and database["schema"] == 1 and database["counts"] == [2, 1]
            and len(jobs) == 2 and jobs[:1] == completed_jobs and jobs[1][1] == 0
            and jobs[1][0] > completed_jobs[0][0], "Expected the original completed job and a second pending job")
    return jobs


def verify_partial_boot(partial, seeded, boot_id):
    require(partial["boot_id"] == boot_id and partial["schema_cookie"] == seeded["schema_cookie"] + 1
            and partial["database"] == {**seeded["database"], "schema": 2},
            "The partial boot must apply one SQLite schema change and retain both original jobs")


def verify_completed_recovery(observed, partial):
    jobs = [[job_id, 1] for job_id, _ in partial["database"]["jobs"]]
    require(observed["database"] == {"schema": 2, "counts": [2, 2], "jobs": jobs}
            and observed["boot_id"] == partial["boot_id"] and observed["schema_cookie"] == partial["schema_cookie"],
            "Reconciled v2 must complete the original pending job once on the same migrated schema")


class CounterRelease:
    def __init__(self, root, artifacts, machines, workload, target=TARGET):
        self.target = target
        self.root = root
        self.git = ReleaseGit(root / "source.git")
        self.artifacts = artifacts
        self.machines = machines
        self.workload = workload
        self.persistent = root / "persistent"
        self.state_path = root / "releases" / target / "state.json"

    def state(self):
        if not self.state_path.exists():
            return {"version": 1, "repository": self.git.identity(), "accepted": None,
                    "pending": None, "hold": None, "history": []}
        state = read_json(self.state_path)
        require(state["version"] == 1 and state["repository"] == self.git.identity(),
                "The registered counter release repository changed")
        if state["accepted"]:
            last = state["history"][-1]
            record = Path(last["evidence"])
            require(last["sha256"] == digest(record) and state["accepted"] == read_json(record),
                    "Accepted state and retained acceptance evidence differ")
        return state

    def schema(self, revision):
        selector = self.git.file(revision, SELECTOR)
        require(selector in (b"1\n", b"2\n"), "Counter release must select schema 1 or 2")
        return int(selector)

    def inputs(self, revision, accepted):
        schema = self.schema(revision)
        if accepted:
            require(accepted["artifact"]["schema"] == 1 and schema == 2,
                    "The counter upgrade rehearsal requires installed v1 and candidate v2")
        else:
            require(schema == 1, "The first counter release must establish the v1 baseline")
        checks = ["build", "repository-and-counter-suite", "fresh-install"]
        if accepted:
            checks.append("upgrade")
        # A qualification also binds the controller that interpreted the observed state.
        tools = {name: digest(HERE / name) for name in (
            "homelab_counter_artifact.py", "homelab_counter_guest.py", "homelab_counter_vm.py",
            "homelab_counter_probe.py", "homelab_counter_release.py",
        )}
        tools["qualification-system.nix"] = digest(HERE.parent / "infra/lab/qualification-system.nix")
        return dict(project=PROJECT, target=self.target, candidate=revision, source=None, base=None, integrated=None,
                    accepted_baseline=accepted["artifact"]["revision"] if accepted else None,
                    target_inputs={"repository": self.git.identity(), "schema": schema, "tools": tools,
                                   "flake_lock_sha256": hashlib.sha256(self.git.file(revision, "flake.lock")).hexdigest(),
                                   "accepted_run": accepted["qualification"] if accepted else None},
                    check_definitions={name: 1 for name in checks})

    def artifact_root(self, revision):
        self.git.commit(revision)
        return directory(directory(self.root / "artifacts") / revision)

    def verify_artifact(self, manifest):
        revision = manifest["revision"]
        _artifacts(manifest, self.target, revision, TARGET)
        require(manifest["schema"] == self.schema(revision), "Artifact does not match the governed schema")
        self.artifacts.verify(manifest, self.artifact_root(revision))

    def job(self, run_id):
        require(isinstance(run_id, str) and RUN_ID.fullmatch(run_id), "Invalid counter qualification run ID")
        return self.root / "qualifications" / run_id

    def cleanup(self, run_id):
        job = self.job(run_id)
        private(job, directory=True)
        report = read_report(job)
        machines = {}
        for label in ("fresh", "upgrade"):
            vm = job / label
            if vm.exists():
                machines[label] = self.machines.cleanup(vm, target=self.target)
        result = {key: all(item.get(key) is True for item in machines.values())
                  for key in ("guest_absent", "disk_absent")}
        result["machines"] = machines
        if report["status"] == "in_progress":
            abandon(job, result)
        require(result["guest_absent"] and result["disk_absent"], "Counter qualification teardown is incomplete")
        return result

    def exercise(self, job, label, candidate, baseline, report):
        guest = self.machines.ensure(job / label, job, disposable=True, target=self.target)
        original = self.machines.identity(guest)
        if label == "fresh":
            suite = self.artifacts.run_suite(self.git.path, candidate["revision"], guest)
            report.record("repository-and-counter-suite", "passed", **suite)
        snapshot = None
        jobs = None
        pending_seed = None
        evidence = {}
        if baseline:
            self.artifacts.transfer(guest, baseline)
            self.workload.activate(guest, baseline)
            seeded = self.workload.seed(guest, baseline)
            jobs = one_completed(seeded)
            if self.target == "counter-partial":
                pending_seed = self.workload.seed_pending(guest, baseline, jobs)
                jobs = verify_pending_seed(pending_seed, jobs, seeded["boot_id"])
            snapshot = self.workload.snapshot(guest, baseline, jobs, job / "disposable-v1.sqlite3")
        self.artifacts.transfer(guest, candidate)
        self.workload.activate(guest, candidate, worker_held=pending_seed is not None)
        if pending_seed:
            identity = self.machines.identity(guest)
            require(disk(identity) == disk(original) and booted(identity, candidate["system"])
                    and identity["boot_id"] != pending_seed["boot_id"], "Partial upgrade did not boot on its v1 disk")
            partial = self.workload.observe(guest, candidate, 2, expected_jobs=jobs, worker_held=True)
            verify_partial_boot(partial, pending_seed, identity["boot_id"])
            evidence["partial_activation"] = {"seeded_v1": pending_seed, "identity": identity, "observed": partial}
            observed = self.workload.resume_worker(guest, candidate, jobs, expected_boot=partial["boot_id"],
                                                   expected_schema_cookie=partial["schema_cookie"])
            verify_completed_recovery(observed, partial)
        else:
            expected = jobs if baseline else []
            observed = self.workload.observe(guest, candidate, candidate["schema"], expected_jobs=expected)
        after = self.machines.identity(guest)
        require(disk(after) == disk(original) and booted(after, candidate["system"])
                and after["boot_id"] != original["boot_id"], "The rehearsal did not boot the candidate on the same disk")
        if pending_seed:
            require(after["boot_id"] == observed["boot_id"], "Boot changed during disposable worker recovery")
        elif baseline:
            one_completed(observed, jobs)
        else:
            require(observed["database"]["counts"] == [0, 0] and observed["database"]["jobs"] == [],
                    "Fresh installation did not start with an empty counter")
        report.record("upgrade" if baseline else "fresh-install", "passed", artifact=candidate,
                      before=original, after=after, observed=observed, baseline=baseline, snapshot=snapshot, **evidence)

    def qualify(self, revision, run_id):
        state = self.state()
        self.git.assert_tip(revision)
        require(not self.git.skipped(revision) and not state["pending"] and not state["hold"],
                "Qualification needs an unskipped main tip and a settled target")
        accepted = state["accepted"]
        inputs = self.inputs(revision, accepted)
        if accepted:
            self.git.require_ancestor(accepted["artifact"]["revision"], revision)
            self.verify_artifact(accepted["artifact"])
        job = self.job(run_id)
        directory(job.parent)
        if job.exists():
            passing_report(job, inputs)
            return {"status": "qualified", "report": str(job / "report.json")}
        directory(job)
        report = Report(job, inputs, inputs["check_definitions"])
        results = {}
        phases = [("fresh", None)]
        if accepted:
            phases.append(("upgrade", accepted["artifact"]))
        try:
            candidate = self.artifacts.build(self.git.path, revision, self.artifact_root(revision))
            candidate = {**candidate, "target": self.target}
            self.verify_artifact(candidate)
            report.record("build", "passed", artifact=candidate)
            for label, baseline in phases:
                try:
                    self.exercise(job, label, candidate, baseline, report)
                finally:
                    if (job / label).exists():
                        results[label] = self.machines.cleanup(job / label, target=self.target)
                require(all(results[label].get(key) is True for key in ("guest_absent", "disk_absent")),
                        f"Teardown of the {label} counter VM is incomplete")
            self.git.assert_tip(revision)
        finally:
            complete = set(results) == {label for label, _ in phases}
            teardown = {key: complete and all(item.get(key) is True for item in results.values())
                        for key in ("guest_absent", "disk_absent")}
            teardown["machines"] = results
            report.finish(teardown)
        passing_report(job, inputs)
        return {"status": "qualified", "report": str(job / "report.json")}

    def qualified(self, revision, run_id, accepted):
        job = self.job(run_id)
        report = passing_report(job, self.inputs(revision, accepted))
        candidate = report["checks"]["build"]["evidence"]["artifact"]
        self.verify_artifact(candidate)
        require(candidate["revision"] == revision, "Build evidence identifies a different candidate")
        for check in ("fresh-install", "upgrade") if accepted else ("fresh-install",):
            require(report["checks"][check]["evidence"]["artifact"] == candidate,
                    "Rehearsal and immutable release artifact disagree")
        return candidate, digest(job / "report.json")

    def promote(self, revision, run_id, operation):
        state = self.state()
        if state["pending"]:
            pending = state["pending"]
            require((pending["artifact"]["revision"], pending["qualification"]) == (revision, run_id),
                    "Reconcile the original counter release before another promotion")
            return self.continue_release(state, operation)
        self.git.assert_tip(revision)
        require(not state["hold"] and not self.git.skipped(revision), "Promotion is held or main requests a skip")
        accepted = state["accepted"]
        if accepted and accepted["artifact"]["revision"] == revision:
            require(accepted["qualification"] == run_id, "Run ID differs from the accepted qualification")
            self.smoke(state, revision, operation)
            return {"status": "already-accepted", "revision": revision, **state["history"][-1]}
        candidate, report_hash = self.qualified(revision, run_id, accepted)
        if accepted:
            governed_start = state["governed_start"]
            current = self.smoke(state, accepted["artifact"]["revision"], operation)
            one_completed(current["observed"], accepted["observed"]["database"]["jobs"])
        else:
            governed_start = self.git._git("rev-parse", "--verify", revision + "^").strip()
            state["governed_start"] = governed_start
        require(self.git.eligible(governed_start, accepted["artifact"]["revision"] if accepted else None, revision),
                "Main history contains no eligible counter release")
        pending = {"artifact": candidate, "qualification": run_id, "report_sha256": report_hash,
                   "operation": str(operation), "phase": "prepared", "tag": self.git.tag(self.target, revision)}
        state["pending"] = pending
        write_json(self.state_path, state)
        return self.continue_release(state, operation)

    def resume_original_boot(self, guest, initial, pending, previous, jobs):
        before, candidate = pending["before"], pending["artifact"]
        require(disk(initial) == disk(before) and initial["boot_id"] == before["boot_id"]
                and initial["system"] == initial["booted"] == before["system"]
                and initial["profile"] in (before["system"], candidate["system"]),
                "Cannot resume activation from an unknown boot or system profile")
        # Only an explicit reconcile may retry the same issued boot selection.
        # A partial switch is idempotent while both the boot and data are still v1.
        self.require_pending_tip(pending)
        self.workload.require_boot_idle(guest)
        if previous:
            snapshot = pending["snapshot"]
            path = Path(snapshot["path"])
            require(digest(path) == snapshot["sha256"], "The retained pre-migration snapshot changed")
            verified = self.workload.snapshot(guest, previous, jobs, path, staged_system=candidate["system"])
            require(verified == snapshot, "The fenced database differs from its verified cutover snapshot")
        self.workload.activate(guest, candidate, worker_held="seeded_pending" in pending)

    def require_pending_tip(self, pending):
        revision = pending["artifact"]["revision"]
        self.git.assert_tip(revision)
        ref = "refs/tags/" + pending["tag"]
        require(self.git._git("show-ref", "--hash", "--verify", ref).strip() == revision,
                "The pending release tag changed before recovery")

    def finish_partial_activation(self, guest, state, identity, operation, *, reconcile):
        """Stop on the first observation of partial v2. Only explicit reconciliation starts its worker."""
        pending = state["pending"]
        artifact = pending["artifact"]
        seeded = pending["seeded_pending"]
        jobs = seeded["database"]["jobs"]
        if pending["phase"] == "activation-requested":
            partial = self.workload.observe(guest, artifact, 2, expected_jobs=jobs, worker_held=True)
            verify_partial_boot(partial, seeded, identity["boot_id"])
            proof = Path(pending["operation"]) / "counter-partial-activation.json"
            write_json(proof, {"accepted": state["accepted"]["artifact"]["revision"], "candidate": artifact,
                               "qualification": pending["qualification"], "identity": identity,
                               "seeded_v1": seeded, "snapshot": pending["snapshot"], "observed": partial})
            pending.update(phase="worker-held", partial={"evidence": str(proof), "sha256": digest(proof)})
            state["hold"] = {"reason": "Qualified v2 web is serving while its worker is held",
                             "operation": str(operation), "phase": pending["phase"]}
            write_json(self.state_path, state)
            return None

        proof = Path(pending["partial"]["evidence"])
        require(digest(proof) == pending["partial"]["sha256"], "Partial activation evidence changed")
        held = read_json(proof)
        require(held["candidate"] == artifact and held["accepted"] == state["accepted"]["artifact"]["revision"]
                and held["seeded_v1"] == seeded and held["identity"]["boot_id"] == identity["boot_id"]
                and disk(held["identity"]) == disk(identity), "Recovery differs from the recorded partial activation")
        if not reconcile:
            return None
        self.require_pending_tip(pending)
        require(digest(Path(pending["snapshot"]["path"])) == pending["snapshot"]["sha256"],
                "The retained pre-migration snapshot changed")
        if pending["phase"] == "worker-held":
            current = self.workload.observe(guest, artifact, 2, expected_jobs=jobs, worker_held=True)
            require(current["boot_id"] == identity["boot_id"] and current["schema_cookie"] == held["observed"]["schema_cookie"],
                    "The partial boot or schema changed before worker recovery")
            pending["phase"] = "resuming-worker"
            write_json(self.state_path, state)
        require(pending["phase"] == "resuming-worker", "Unknown partial activation phase")
        observed = self.workload.resume_worker(guest, artifact, jobs, expected_boot=held["observed"]["boot_id"],
                                               expected_schema_cookie=held["observed"]["schema_cookie"])
        verify_completed_recovery(observed, held["observed"])
        return observed

    def continue_release(self, state, operation, *, resume_original=False):
        pending = state["pending"]
        require(pending is not None, "There is no interrupted counter promotion to reconcile")
        accepted = state["accepted"]
        candidate = pending["artifact"]
        rev = candidate["revision"]
        previous = accepted["artifact"] if accepted else None
        try:
            checked, report_hash = self.qualified(rev, pending["qualification"], accepted)
            require((checked, report_hash) == (candidate, pending["report_sha256"]),
                    "The pending release's qualification evidence changed")
            if previous:
                self.verify_artifact(previous)
            if pending["phase"] == "prepared":
                self.git.assert_tip(rev)
                require(self.git.ensure_tag(self.target, rev) == pending["tag"], "Release tag differs from recorded intent")
                if previous:
                    guest = self.machines.connect(self.persistent, operation, target=self.target)
                else:
                    guest = self.machines.ensure(self.persistent, operation, target=self.target)
                before = self.machines.identity(guest)
                if accepted:
                    require(disk(before) == disk(accepted["identity"]) and booted(before, previous["system"]),
                            "Pre-migration guest differs from the accepted release")
                self.artifacts.transfer(guest, candidate)
                phase = "ready-for-snapshot" if previous else "ready-to-activate"
                if previous and self.target == "counter-partial":
                    phase = "preparing-pending-job"
                pending.update(before=before, phase=phase)
                write_json(self.state_path, state)
            guest = self.machines.connect(self.persistent, operation, target=self.target)
            before = pending["before"]
            initial = self.machines.identity(guest)
            require(disk(initial) == disk(before), "The recorded counter disk identity changed")
            jobs = accepted["observed"]["database"]["jobs"] if accepted else None
            if pending["phase"] == "preparing-pending-job":
                self.git.assert_tip(rev)
                require(booted(initial, previous["system"]) and initial["boot_id"] == before["boot_id"],
                        "The accepted v1 boot changed before pending job preparation")
                seeded = self.workload.seed_pending(guest, previous, jobs)
                verify_pending_seed(seeded, jobs, before["boot_id"])
                pending.update(seeded_pending=seeded, phase="ready-for-snapshot")
                write_json(self.state_path, state)
            if "seeded_pending" in pending:
                jobs = pending["seeded_pending"]["database"]["jobs"]
            if pending["phase"] == "ready-for-snapshot":
                self.git.assert_tip(rev)
                require(booted(initial, previous["system"]) and initial["boot_id"] == before["boot_id"],
                        "The baseline boot changed before migration")
                path = Path(pending["operation"]) / "pre-migration.sqlite3"
                snapshot = self.workload.snapshot(guest, previous, jobs, path)
                require(Path(snapshot["path"]) == path and snapshot["sha256"] == digest(path),
                        "The saved pre-migration snapshot cannot be verified")
                pending.update(snapshot=snapshot, phase="ready-to-activate")
                write_json(self.state_path, state)
            if pending["phase"] == "activation-requested" and resume_original and not booted(initial, candidate["system"]):
                self.resume_original_boot(guest, initial, pending, previous, jobs)
            if pending["phase"] == "ready-to-activate":
                self.git.assert_tip(rev)
                require(booted(initial, before["system"]) and initial["boot_id"] == before["boot_id"],
                        "Original target state changed before activation")
                if previous:
                    snapshot = pending["snapshot"]
                    require(digest(Path(snapshot["path"])) == snapshot["sha256"], "Verified snapshot changed")
                pending["phase"] = "activation-requested"
                write_json(self.state_path, state)
                self.workload.activate(guest, candidate, worker_held="seeded_pending" in pending)
            require(pending["phase"] in ("activation-requested", "worker-held", "resuming-worker"),
                    "Unknown counter promotion phase")
            identity = self.machines.identity(guest)
            require(booted(identity, candidate["system"]) and identity["boot_id"] != before["boot_id"]
                    and disk(identity) == disk(before), "The exact candidate boot on the original disk is unconfirmed")
            if "seeded_pending" in pending:
                observed = self.finish_partial_activation(guest, state, identity, operation, reconcile=resume_original)
                if observed is None:
                    return {"status": "held", "accepted": previous["revision"], "candidate": rev,
                            "phase": pending["phase"], **pending["partial"]}
            else:
                if previous is None:
                    seeded = self.workload.seed(guest, candidate)
                    jobs = one_completed(seeded)
                observed = self.workload.observe(guest, candidate, candidate["schema"], expected_jobs=jobs)
                one_completed(observed, jobs)
            after = self.machines.identity(guest)
            require(disk(after) == disk(identity) and booted(after, candidate["system"])
                    and after["boot_id"] == identity["boot_id"], "Target changed during read-only live smoke")
            evidence = operation / "counter-acceptance.json"
            record = {"artifact": candidate, "identity": after, "observed": observed,
                      "qualification": pending["qualification"], "qualification_sha256": report_hash,
                      "tag": pending["tag"], "before": before, "snapshot": pending.get("snapshot"),
                      "previous": previous, "operation": operation.name}
            if "partial" in pending:
                record["partial_activation"] = pending["partial"]
            write_json(evidence, record)
            state["history"].append({"evidence": str(evidence), "sha256": digest(evidence)})
            state.update(accepted=record, pending=None, hold=None)
            write_json(self.state_path, state)
            return {"status": "accepted", "revision": rev, "evidence": str(evidence)}
        except Exception as error:
            state["hold"] = {"reason": str(error), "operation": str(operation), "phase": pending["phase"]}
            write_json(self.state_path, state)
            raise

    def smoke(self, state, revision, operation):
        accepted = state["accepted"]
        require(accepted and accepted["artifact"]["revision"] == revision, "Requested release is not the accepted counter")
        artifact = accepted["artifact"]
        guest = self.machines.connect(self.persistent, operation, target=self.target)
        before = self.machines.identity(guest)
        require(disk(before) == disk(accepted["identity"]) and booted(before, artifact["system"]),
                "The counter is not running its accepted release on the recorded disk")
        observation = self.workload.observe(guest, artifact, artifact["schema"])
        after = self.machines.identity(guest)
        require(disk(before) == disk(after) and before["boot_id"] == after["boot_id"] and booted(after, artifact["system"]),
                "The counter boot changed during read-only smoke")
        return {"status": "serving", "revision": revision, "observed": observation, "identity": after}

    def rollback(self, reason, operation):
        state = self.state()
        require(not state["pending"] and not state["hold"], "Counter rollback requires a settled target")
        accepted = state["accepted"]
        require(accepted and accepted["previous"], "There is no previous accepted counter release")
        previous = accepted["previous"]
        self.verify_artifact(previous)
        revision = accepted["artifact"]["revision"]
        serving = self.smoke(state, revision, operation)
        live_schema = serving["observed"]["database"]["schema"]
        previous_schema = previous["schema"]
        # Current qualification admits only v1 followed by v2. A compatible pair
        # would require a separate, qualified activation and recovery path.
        require(live_schema > previous_schema, "Compatible counter rollback is not implemented")
        evidence = operation / "counter-rollback.json"
        result = {
            "status": "refused",
            "reason": f"Live SQLite schema {live_schema} is newer than retained counter schema {previous_schema}",
            "accepted": revision, "previous": previous["revision"],
            "live_schema": live_schema, "previous_schema": previous_schema, "evidence": str(evidence),
        }
        write_json(evidence, {**result, "requested_reason": reason, "serving": serving, "retained": previous})
        return result

    def status(self, operation):
        state = self.state()
        result = {"accepted": state["accepted"], "pending": state["pending"], "hold": state["hold"],
                  "status": "held" if state["pending"] or state["hold"] else "ready"}
        if self.persistent.exists():
            guest = self.machines.connect(self.persistent, operation, target=self.target)
            result["live"] = self.machines.identity(guest)
            pending = state["pending"]
            if pending and pending["phase"] == "worker-held":
                result["partial"] = self.workload.observe(guest, pending["artifact"], 2,
                                                          expected_jobs=pending["seeded_pending"]["database"]["jobs"],
                                                          worker_held=True)
            if state["accepted"] and not state["pending"]:
                result["serving"] = self.smoke(state, state["accepted"]["artifact"]["revision"], operation)
        return result


def main():
    import homelab_counter_vm as machines

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=machines.TARGETS, default=TARGET)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("qualify", "promote", "smoke", "reconcile", "status", "cleanup", "rollback"):
        command = commands.add_parser(name)
        if name in ("qualify", "promote", "smoke"):
            command.add_argument("revision")
        if name in ("qualify", "promote", "cleanup"):
            command.add_argument("run_id")
        if name == "rollback":
            command.add_argument("reason")
    args = parser.parse_args()
    import homelab_counter_artifact as artifacts
    import homelab_counter_guest as workload

    os.umask(0o077)
    lab = state_directory()
    root = lab / args.target
    private(root, directory=True)
    controller = CounterRelease(root, artifacts, machines, workload, args.target)
    if args.action in ("status", "smoke"):
        with tempfile.TemporaryDirectory(prefix="counter-status-") as tmp, target_lock(root, args.target):
            if args.action == "status":
                result = controller.status(Path(tmp))
            else:
                result = controller.smoke(controller.state(), args.revision, Path(tmp))
    else:
        operation_id, observation = operation_context(lab)
        operation = lab / "operations" / operation_id
        with target_lock(root, args.target):
            if args.action == "qualify":
                result = controller.qualify(args.revision, args.run_id)
            elif args.action == "promote":
                result = controller.promote(args.revision, args.run_id, operation)
            elif args.action == "cleanup":
                result = controller.cleanup(args.run_id)
            elif args.action == "rollback":
                result = controller.rollback(args.reason, operation)
            else:
                result = controller.continue_release(controller.state(), operation, resume_original=True)
        observation.write_text(json.dumps(result) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(f"Counter release: {error}")
