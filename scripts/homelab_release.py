"""Per-target release decisions, durable cutover intent and manual recovery."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from homelab_disk_state import private, read_bytes, read_json, sync_directory, write_json
from homelab_qualification_report import read_report
from homelab_qualification_resources import PROJECT, RUN_ID
from homelab_release_git import COMMIT, TARGET, ReleaseError, ReleaseGit, require


STORE_PATH = re.compile(r"/nix/store/[0123456789abcdfghijklmnpqrsvwxyz]{32}-[A-Za-z0-9+._?=-]+")
NAR_HASH = re.compile(r"sha256-[A-Za-z0-9+/]{43}=")
ARTIFACT_FIELDS = ("target", "revision", "workload", "fixture", "fixture_nar_hash", "system", "system_nar_hash")
LOCK_FIELDS = ("candidate_flake_lock_sha256", "baseline_flake_lock_sha256", "npm_lock_sha256",
               "candidate_nixpkgs", "baseline_nixpkgs", "runner_nixpkgs")
PATH_FIELDS = ("system", "profile", "booted")
EVIDENCE_ERRORS = (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


def _match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _directory(path):
    private(path.parent, directory=True)
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    else:
        sync_directory(path.parent)
    private(path, directory=True)
    return path


def target_lock_path(state_root, target):
    require(_match(TARGET, target), "Invalid release target")
    directory = _directory(_directory(Path(state_root) / "releases") / target)
    path = directory / "lock"
    descriptor = os.open(path, os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW, 0o600)
    try:
        private(path)
        sync_directory(directory)
    finally:
        os.close(descriptor)
    return path


@contextmanager
def target_lock(state_root, target):
    """Use the same stable inode for main ref updates, promotion and manual rollback."""
    path = target_lock_path(state_root, target)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield descriptor
    finally:
        os.close(descriptor)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _reported_nar(path_info, store_path):
    if isinstance(path_info, list):
        matches = [item for item in path_info if isinstance(item, dict) and item.get("path") == store_path]
        require(len(matches) == 1, f"Qualification path info does not uniquely record {store_path}")
        entry = matches[0]
    else:
        require(isinstance(path_info, dict), "Invalid qualification path info")
        entry = path_info.get(store_path)
    require(isinstance(entry, dict) and _match(NAR_HASH, entry.get("narHash")),
            f"Qualification path info has no exact NAR hash for {store_path}")
    return entry["narHash"]


def _artifacts(manifest, target, revision, workload):
    require(isinstance(manifest, dict) and all(field in manifest for field in ARTIFACT_FIELDS),
            "Incomplete release artifact manifest")
    require(_match(COMMIT, revision) and _match(TARGET, workload)
            and (manifest["target"], manifest["revision"], manifest["workload"]) == (target, revision, workload),
            "Release artifact target, revision or workload differs")
    for role in ("system", "fixture"):
        require(_match(STORE_PATH, manifest[role]) and _match(NAR_HASH, manifest[role + "_nar_hash"]),
                f"Invalid exact release {role} path or NAR hash")
    return {field: manifest[field] for field in ARTIFACT_FIELDS}


def _complete(observation, manifest):
    return (observation["revision"] == manifest["revision"]
            and all(observation[field] == manifest["system"] for field in PATH_FIELDS))


class ReleaseController:
    def __init__(self, state_root, repository, target, adapter, expected_inputs):
        self.root = Path(state_root)
        private(self.root, directory=True)
        require(_match(TARGET, target), "Invalid release target")
        self.directory = self.root / "releases" / target
        self.state_path = self.directory / "state.json"
        self.qualifications = self.root / "qualifications"
        self.baseline_path = self.qualifications / "baseline.json"
        self.target = target
        self.git = repository if isinstance(repository, ReleaseGit) else ReleaseGit(repository)
        self.adapter = adapter
        self.expected_inputs = expected_inputs

    def _save(self, state):
        write_json(self.state_path, state)

    def _load(self):
        require(self.state_path.exists(), "Initialize this release target with its actual accepted revision")
        state = read_json(self.state_path)
        require(state.get("version") == 1 and state.get("target") == self.target
                and state.get("repository") == self.git.identity(), "Release target repository or state changed")
        return state

    def _run_directory(self, label):
        runs = _directory(self.directory / "attempts")
        run = Path(tempfile.mkdtemp(prefix=label + "-", dir=runs))
        sync_directory(runs)
        return run

    def _baseline(self):
        try:
            return read_json(self.baseline_path)
        except FileNotFoundError:
            return None

    def _accepted_baseline(self, state):
        release = state["accepted"]
        result = {"target": self.target, "revision": None}
        if release:
            evidence = state["history"][-1]
            require(evidence["manifest"] == release, "Accepted release history is inconsistent")
            result.update(revision=release["revision"], workload=release["workload"], fixture=release["fixture"],
                          evidence=evidence["path"], evidence_sha256=evidence["sha256"])
        return result

    def _sync_baseline(self, state):
        actual = self._baseline()
        expected = self._accepted_baseline(state)
        if actual != expected:
            require("baseline_transition" in state and actual == state["baseline_transition"],
                    "Private qualification baseline differs from release state; reconcile it before proceeding")
            write_json(self.baseline_path, expected)
        if "baseline_transition" in state:
            del state["baseline_transition"]
            self._save(state)

    def _observe(self):
        observation = self.adapter.observe()
        require(isinstance(observation, dict) and _match(COMMIT, observation.get("revision"))
                and isinstance(observation.get("boot_id"), str) and observation["boot_id"]
                and all(_match(STORE_PATH, observation.get(name)) for name in PATH_FIELDS),
                "Pinned observation does not identify a running revision, boot and profiles")
        return observation

    def _smoke(self, manifest, observation, run):
        require(_complete(observation, manifest), "Running, profile and booted closures differ from the recorded release")
        evidence = self.adapter.smoke(manifest, observation, run)
        require(isinstance(evidence, dict), "Production smoke returned no evidence")
        after = self._observe()
        require(_complete(after, manifest) and after["boot_id"] == observation["boot_id"],
                "Release or boot changed during read-only production smoke")
        return after, evidence

    def _result(self, status, state, **details):
        return {"status": status, "state": state, **details}

    def _record_acceptance(self, state, manifest, observation, smoke, run, status):
        evidence = run / "acceptance.json"
        write_json(evidence, {"status": status, "manifest": manifest, "observation": observation, "smoke": smoke,
                              "pending": state["pending"], "hold": state["hold"]})
        state["history"].append({"manifest": manifest, "path": str(evidence), "sha256": _sha(read_bytes(evidence))})
        state.update(accepted=manifest, serving=observation, pending=None, baseline_transition=self._baseline())
        state["fallback"] = next((entry["manifest"] for entry in reversed(state["history"][:-1])
                                  if entry["manifest"]["revision"] != manifest["revision"]
                                  and entry["manifest"]["revision"] not in state["blocked_revisions"]), None)
        self._save(state)
        self._sync_baseline(state)
        return self._result(status, state, manifest=manifest, evidence=str(evidence))

    def initialize(self, governed_start, accepted=None):
        with target_lock(self.root, self.target):
            _directory(self.qualifications)
            if self.state_path.exists():
                state = self._load()
                require(governed_start == state["governed_start"], "Governed history start is already recorded")
                if accepted is not None:
                    require(state["accepted"] and all(accepted.get(field) == state["accepted"][field]
                                                      for field in ARTIFACT_FIELDS),
                            "Target is already initialized with a different accepted release")
                self._sync_baseline(state)
                return self._result("initialized", state)
            tip = self.git.tip()
            self.git.require_ancestor(governed_start, tip)
            baseline = self._baseline()
            state = {"version": 1, "target": self.target, "repository": self.git.identity(),
                     "governed_start": governed_start, "accepted": None, "fallback": None, "attempted": None,
                     "serving": None, "pending": None, "hold": None, "blocked_revisions": [], "history": []}
            observation = self._observe()
            require(all(observation[field] == observation["system"] for field in PATH_FIELDS),
                    "Initial target does not have one known running, profile and booted closure")
            state.update(starting=observation, serving=observation)
            if accepted is None:
                require(baseline is None or (baseline.get("target") == self.target and baseline.get("revision") is None),
                        "Existing qualification baseline requires adopting the observed accepted release")
                state["baseline_transition"] = baseline
                self._save(state)
                self._sync_baseline(state)
                return self._result("initialized", state)
            revision, workload = accepted.get("revision"), accepted.get("workload")
            manifest = _artifacts(accepted, self.target, revision, workload)
            self.git.require_ancestor(revision, tip)
            first_install = baseline == {"target": self.target, "revision": None} and governed_start == revision
            require(baseline is None or first_install or (baseline.get("target"), baseline.get("revision"),
                                         baseline.get("workload", "http"), baseline.get("fixture"))
                    == (self.target, revision, workload, manifest["fixture"]),
                    "Adoption differs from the existing accepted qualification baseline")
            require(isinstance(accepted.get("locks"), dict) and accepted["locks"]
                    and isinstance(accepted.get("evidence"), dict) and accepted["evidence"],
                    "Adoption requires independently recorded lock identities and evidence")
            manifest.update(locks=accepted["locks"], evidence=accepted["evidence"], baseline=None, tag=None, adopted=True)
            run = self._run_directory("adopt")
            self.adapter.verify(manifest, run)
            observed, smoke = self._smoke(manifest, observation, run)
            return self._record_acceptance(state, manifest, observed, smoke, run, "adopted")

    def status(self):
        with target_lock(self.root, self.target):
            state = self._load()
            if state["hold"]:
                return self._result("held", state)
            if state["pending"] and state["pending"]["phase"] == "activating":
                return self._result("reconciliation-required", state)
            return self._result("ready", state)

    def verify_qualification_baseline(self):
        with target_lock(self.root, self.target):
            require(self._baseline() == self._accepted_baseline(self._load()),
                    "Qualification baseline differs from accepted release history; reconcile the deployment")

    def _qualification(self, state, revision, run_id, workload):
        try:
            return self._validated_qualification(state, revision, run_id, workload)
        except ReleaseError:
            raise
        except EVIDENCE_ERRORS as error:
            raise ReleaseError(f"Cannot validate required qualification evidence: {error}") from error

    def _validated_qualification(self, state, revision, run_id, workload):
        require(_match(RUN_ID, run_id) and _match(TARGET, workload), "Invalid qualification run ID or workload")
        directory = self.qualifications / run_id
        expected = self.expected_inputs(revision, workload)
        baseline = self._accepted_baseline(state)
        target_inputs = expected["target_inputs"]
        require(expected.get("project") == PROJECT and expected.get("target") == self.target
                and expected.get("candidate") == revision and expected.get("accepted_baseline") == baseline["revision"]
                and all(expected[key] is None for key in ("source", "base", "integrated"))
                and target_inputs["baseline"] == baseline and target_inputs["candidate_workload"] == workload,
                "Trusted qualification inputs do not match current main, workload and accepted baseline")
        report_path = directory / "report.json"
        report_bytes = read_bytes(report_path)
        report = read_report(directory)
        require(read_bytes(report_path) == report_bytes, "Qualification report changed while reading it")
        require(report["inputs"] == expected, "Qualification inputs changed; run a fresh rehearsal on the current baseline")
        required = set(expected["check_definitions"])
        rehearsal = "upgrade" if baseline["revision"] else "fresh-install"
        require({"build", "fresh-install", "fixture-suite", rehearsal} <= required
                and required == set(report["required_checks"]) == set(report["checks"])
                and report["status"] == "passed" and all(check["result"] == "passed" for check in report["checks"].values())
                and report["teardown"]["guest_absent"] is True and report["teardown"]["disk_absent"] is True,
                "Promotion requires every trusted check and confirmed guest and disk teardown")
        build = report["checks"]["build"]["evidence"]
        tested = report["checks"][rehearsal]["evidence"]
        require(build.get("workload") == workload and _match(STORE_PATH, build.get("fixture"))
                and _match(STORE_PATH, build.get("system")) and tested.get("revision") == revision
                and tested.get("system") == build["system"] and tested.get("fixture") == build["fixture"]
                and tested.get("workload") == workload and tested.get("fixture_nar_hash") == build.get("fixture_nar_hash"),
                "Disposable rehearsal does not identify the exact tested workload and system")
        require(_match(RUN_ID, build.get("path_info")), "Qualification build is missing private path info")
        path_info = directory / build["path_info"]
        path_bytes = read_bytes(path_info)
        paths = json.loads(path_bytes)
        _reported_nar(paths, build["system"])
        require(_reported_nar(paths, build["fixture"]) == build.get("fixture_nar_hash"),
                "Qualification build and path info disagree on the tested fixture NAR")
        locks = {field: target_inputs[field] for field in LOCK_FIELDS}
        evidence = {"qualification": str(report_path), "qualification_sha256": _sha(report_bytes),
                    "path_info": str(path_info), "path_info_sha256": _sha(path_bytes), "run_id": run_id}
        return report, locks, evidence

    def _preflight(self, state, revision, run_id, workload):
        self.git.assert_tip(revision)
        if self.git.skipped(revision):
            return self._result("skipped", state), None
        accepted = state["accepted"]
        if accepted and accepted["revision"] == revision:
            require(accepted["workload"] == workload, "Accepted revision is recorded for a different workload")
            return self._result("already-accepted", state, manifest=accepted), None
        require(revision not in state["blocked_revisions"], "This revision was rolled back and is held from promotion")
        qualification = self._qualification(state, revision, run_id, workload)
        if not self.git.eligible(state["governed_start"], accepted["revision"] if accepted else None, revision):
            return self._result("ineligible", state, evidence=qualification[2]["qualification"]), None
        return None, qualification

    def _verify_retained(self, state, run, manifests):
        checked = set()
        for manifest in (*manifests, state["accepted"], state["fallback"]):
            if manifest and manifest["revision"] not in checked:
                self.adapter.verify(manifest, run)
                checked.add(manifest["revision"])

    def _held(self, state, reason, detail, tip, run, observation):
        if state["hold"] is None:
            state["hold"] = {"reason": reason, "main": tip, "recovered": False}
        evidence = run / "hold.json"
        write_json(evidence, {"reason": reason, "detail": detail, "observation": observation,
                              "pending": state["pending"], "attempted": state["attempted"]})
        state["hold"].update(detail=detail, evidence=str(evidence))
        state["serving"] = observation
        self._save(state)
        return self._result("held", state, evidence=str(evidence))

    def _observed_failure(self, state, reason, error, tip, run):
        try:
            observation = self._observe()
        except Exception as observe_error:
            return self._held(state, reason, f"{error}; pinned observation failed: {observe_error}", tip, run, None)
        return self._held(state, reason, str(error), tip, run, observation)

    def _finish_activation(self, state, manifest, observation, run, *, rollback=False, clear_hold=False):
        pending = state["pending"]
        try:
            if pending["phase"] == "activating":
                require(observation["boot_id"] != pending["before"]["boot_id"],
                        "Activation did not produce a new pinned boot")
            observed, smoke = self._smoke(manifest, observation, run)
        except Exception as error:
            return self._observed_failure(state, "smoke-failed", error, pending["main"], run)
        if rollback:
            state["hold"]["recovered"] = True
        if clear_hold:
            state["hold"] = None
        status = "rolled-back" if rollback else "accepted"
        return self._record_acceptance(state, manifest, observed, smoke, run, status)

    def _reconcile_promotion(self, state, requested, *, clear_hold=False):
        run = self._run_directory("reconcile")
        pending = state["pending"]
        manifest = pending["manifest"]
        try:
            observation = self._observe()
        except Exception as error:
            return self._held(state, "activation-unknown", str(error), pending["main"], run, None)
        if not _complete(observation, manifest):
            return self._held(state, "activation-unknown", "Interrupted activation did not prove the exact candidate boot",
                              pending["main"], run, observation)
        try:
            self._verify_retained(state, run, (manifest,))
        except Exception as error:
            return self._held(state, "artifact-check-failed", str(error), pending["main"], run, observation)
        result = self._finish_activation(state, manifest, observation, run, clear_hold=clear_hold)
        if result["status"] == "accepted" and manifest["revision"] != requested:
            result["status"] = "reconciled"
        return result

    def _activate(self, state, manifest, run, *, rollback=False):
        state["pending"].update(phase="activating", before=state["serving"])
        state["attempted"] = manifest
        self._save(state)
        try:
            self.adapter.activate(manifest, run)
            observation = self._observe()
        except Exception as error:
            return self._observed_failure(state, "activation-unknown", error, state["pending"]["main"], run)
        return self._finish_activation(state, manifest, observation, run, rollback=rollback)

    def promote(self, revision, run_id, workload):
        with target_lock(self.root, self.target):
            state = self._load()
            self._sync_baseline(state)
            if state["hold"]:
                return self._result("held", state)
            pending = state["pending"]
            if pending and pending["phase"] == "activating":
                return self._reconcile_promotion(state, revision)
            result, qualification = self._preflight(state, revision, run_id, workload)
            if result:
                return result
            run = self._run_directory("promote")
        report, locks, evidence = qualification
        build = report["checks"]["build"]["evidence"]
        reuse = pending and pending["kind"] == "promote" and pending["manifest"]["evidence"] == evidence
        try:
            prepared = pending["manifest"] if reuse else self.adapter.prepare(report, run)
        except EVIDENCE_ERRORS as error:
            raise ReleaseError(f"Cannot prepare the qualified release artifacts: {error}") from error
        manifest = _artifacts(prepared, self.target, revision, workload)
        require(manifest["fixture"] == build["fixture"] and manifest["fixture_nar_hash"] == build["fixture_nar_hash"],
                "Production preparation differs from the immutable qualified fixture")
        manifest.update(baseline=report["inputs"]["accepted_baseline"], locks=locks, evidence=evidence,
                        tag=self.git.tag(self.target, revision))
        write_json(run / "manifest.json", manifest)
        with target_lock(self.root, self.target):
            state = self._load()
            self._sync_baseline(state)
            if state["hold"]:
                return self._result("held", state)
            latest = state["pending"]
            if latest and latest["phase"] == "activating":
                return self._reconcile_promotion(state, revision)
            result, current = self._preflight(state, revision, run_id, workload)
            if result:
                return result
            require(current == qualification, "Qualification evidence changed during preparation")
            if latest and latest["manifest"]["revision"] == revision:
                require(all(manifest[field] == latest["manifest"][field] for field in ARTIFACT_FIELDS),
                        "Prepared artifacts conflict with the already recorded candidate")
            try:
                self._verify_retained(state, run, (manifest,))
            except EVIDENCE_ERRORS as error:
                raise ReleaseError(f"Cannot verify the exact retained release artifacts: {error}") from error
            try:
                observation = self._observe()
            except Exception as error:
                return self._held(state, "target-unknown", str(error), revision, run, None)
            expected = state["accepted"] or state["starting"]
            if not _complete(observation, expected):
                return self._held(state, "target-changed", "Target differs from the accepted or initial release",
                                  revision, run, observation)
            state["serving"] = observation
            state["pending"] = {"kind": "promote", "phase": "prepared", "manifest": manifest, "main": revision,
                                "path": str(run / "manifest.json")}
            self._save(state)
            require(self._qualification(state, revision, run_id, workload) == qualification,
                    "Qualification evidence changed immediately before tagging")
            self.git.ensure_tag(self.target, revision)
            state["pending"]["phase"] = "tagged"
            self._save(state)
            self.git.assert_tip(revision)
            return self._activate(state, manifest, run)

    def _known_observation(self, state, observation):
        suspect = (state["hold"] or {}).get("suspect")
        known = [item for item in (state["accepted"], state["fallback"], state["attempted"], state["starting"], suspect)
                 if item]
        return (any(observation["revision"] == item["revision"] and observation["system"] == item["system"]
                    for item in known)
                and all(observation[field] in {item["system"] for item in known} for field in PATH_FIELDS))

    def retry_unstarted(self, revision, run_id, workload):
        with target_lock(self.root, self.target):
            state = self._load()
            self._sync_baseline(state)
            pending = state["pending"]
            require(state["hold"] and state["hold"]["reason"] == "activation-unknown" and pending
                    and pending["kind"] == "promote" and pending["phase"] == "activating"
                    and pending["manifest"]["revision"] == revision,
                    "Retry requires an unresolved activation for this exact release")
            result, qualification = self._preflight(state, revision, run_id, workload)
            require(result is None and qualification[2] == pending["manifest"]["evidence"],
                    "Retry requires the original current passing qualification")
            before = pending["before"]
            observed = self._observe()
            require(observed == before, "Target differs from its pinned pre-activation observation")
            run = self._run_directory("retry")
            require(self.adapter.prove_unstarted(pending["manifest"], run),
                    "Builder records do not prove that the held switch was never issued")
            write_json(run / "reconciliation.json", {"prior_hold": state["hold"], "observation": observed,
                                                       "manifest": pending["manifest"]})
            state["hold"] = None
            pending["phase"] = "tagged"
            self._save(state)
        return self.promote(revision, run_id, workload)

    def reconcile_live(self):
        with target_lock(self.root, self.target):
            state = self._load()
            self._sync_baseline(state)
            pending = state["pending"]
            require(state["hold"] and state["hold"]["reason"] == "activation-unknown" and pending
                    and pending["kind"] == "promote" and pending["phase"] == "activating",
                    "There is no interrupted promotion to reconcile through a pinned boot")
            return self._reconcile_promotion(state, pending["manifest"]["revision"], clear_hold=True)

    def rollback_previous(self, reason):
        require(isinstance(reason, str) and reason.strip() and len(reason) <= 1024, "Record the reason for manual rollback")
        with target_lock(self.root, self.target):
            state = self._load()
            self._sync_baseline(state)
            pending = state["pending"]
            if state["hold"] and state["hold"]["recovered"]:
                return self._result("held", state)
            tip = self.git.tip()
            run = self._run_directory("rollback")
            unresolved = pending and pending["phase"] == "activating"
            destination = state["accepted"] if state["hold"] or unresolved else state["fallback"]
            suspect = state["attempted"] if unresolved else state["accepted"]
            if state["hold"] is None:
                state["hold"] = {"reason": reason, "main": tip, "recovered": False}
            hold = state["hold"]
            if "destination" not in hold:
                request = run / "request.json"
                write_json(request, {"reason": reason, "main": tip, "destination": destination, "suspect": suspect})
                hold.update(destination=destination, suspect=suspect, rollback_request=str(request))
                self._save(state)
            destination, suspect = hold["destination"], hold["suspect"]
            if destination is None:
                return self._held(state, "rollback-unavailable", "There is no previous accepted release to recover",
                                  tip, run, state["serving"])
            try:
                observation = self._observe()
                require(self._known_observation(state, observation), "Serving revision or boot/profile path is unknown")
                compatible = self.adapter.compatible(destination, observation, run)
                require(compatible is True, "Previous accepted release is incompatible with observed state")
                self._verify_retained(state, run, (destination, state["attempted"], suspect))
            except Exception as error:
                return self._observed_failure(state, "rollback-unavailable", error, tip, run)
            if pending and pending["kind"] == "rollback" and pending["phase"] == "activating":
                if _complete(observation, destination):
                    return self._finish_activation(state, destination, observation, run, rollback=True)
            if suspect and suspect["revision"] != destination["revision"]:
                if suspect["revision"] not in state["blocked_revisions"]:
                    state["blocked_revisions"].append(suspect["revision"])
            state["serving"] = observation
            state["pending"] = {"kind": "rollback", "phase": "prepared", "manifest": destination, "main": tip}
            self._save(state)
            if _complete(observation, destination):
                return self._finish_activation(state, destination, observation, run, rollback=True)
            return self._activate(state, destination, run, rollback=True)

    def resume(self, run_id, workload):
        with target_lock(self.root, self.target):
            state = self._load()
            self._sync_baseline(state)
            hold = state["hold"]
            require(hold and hold["recovered"] and state["pending"] is None,
                    "Recover the accepted release before resuming automation")
            tip = self.git.tip()
            require(not self.git.skipped(tip) and tip not in state["blocked_revisions"]
                    and self.git.reconciles(hold["main"], tip), "Current main requires a new fix or revert after the hold")
            self._qualification(state, tip, run_id, workload)
            require(self.git.eligible(state["governed_start"], state["accepted"]["revision"], tip),
                    "Current main does not contain a release-eligible change from the accepted revision")
            require(_complete(self._observe(), state["accepted"]), "Current target differs from the recovered release")
            run = self._run_directory("resume")
            evidence = run / "resume.json"
            write_json(evidence, {"revision": tip, "workload": workload, "run_id": run_id, "hold": hold})
            state["hold"] = None
            self._save(state)
            return self._result("resumed", state, revision=tip, evidence=str(evidence))
