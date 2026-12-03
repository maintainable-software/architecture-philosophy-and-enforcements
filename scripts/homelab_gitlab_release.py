"""Use the homelab release policy with the operator's dedicated GitLab HTTP target."""

import hashlib

from homelab_disk_state import private, read_bytes, read_json, require, write_json
from homelab_release import ReleaseController
from homelab_release_git import ReleaseGit


class GitLabMain(ReleaseGit):
    """Fetches are serialized by the request lock. Check the upstream tip at cutover."""

    def __init__(self, path, check_remote):
        super().__init__(path)
        self.check_remote = check_remote

    def assert_tip(self, revision):
        super().assert_tip(revision)
        self.check_remote(revision)

    def tag(self, target, revision):
        return super().tag("gitlab-http", revision)

    def ensure_tag(self, target, revision):
        self.assert_tip(revision)
        return super().ensure_tag(target, revision)


class PersistentHTTP:
    def __init__(self, directory, repository, operation):
        import homelab_gitlab_target

        self.guest = homelab_gitlab_target
        self.directory = directory
        self.repository = repository
        self.operation = operation

    def prepare(self, report, run):
        return self.guest.prepare(self.directory, self.repository, report["inputs"]["candidate"],
                                  report["checks"]["build"]["evidence"], run)

    def verify(self, manifest, run):
        self.guest.verify(self.directory, manifest, run)

    def activate(self, manifest, run):
        return self.guest.activate(self.directory, manifest["revision"], manifest, run)

    def observe(self):
        return self.guest.read_state(self.directory, self.operation)

    def smoke(self, manifest, observation, run):
        return self.guest.observe(self.directory, manifest["revision"], manifest, run)


def install_first(controller, revision, run_id, run, checked_report):
    """Journal the first activation. A retry of an issued switch only inspects the target."""
    require(checked_report["inputs"]["accepted_baseline"] is None
            and checked_report["inputs"]["candidate"] == revision, "First install needs this commit's fresh qualification")
    adapter = controller.adapter
    install_path = adapter.directory / "installation.json"
    install = read_json(install_path) if install_path.exists() else None
    if install and install["phase"] == "activating":
        require((install["revision"], install["run_id"]) == (revision, run_id),
                f"First installation is already pending. Reconcile the original job in {install_path}")
    if install is None or (install["revision"], install["run_id"]) != (revision, run_id):
        require(install is None or install["phase"] == "prepared", "Cannot supersede an issued first activation")
        controller.git.assert_tip(revision)
        manifest = adapter.prepare(checked_report, run)
        build = checked_report["checks"]["build"]["evidence"]
        require(manifest["fixture"] == build["fixture"] and manifest["fixture_nar_hash"] == build["fixture_nar_hash"],
                "The installed fixture must match the disposable build")
        report_path = controller.qualifications / run_id / "report.json"
        require(read_json(report_path) == checked_report, "First-install qualification changed during preparation")
        manifest["evidence"] = {"run_id": run_id, "qualification": str(report_path),
                                "qualification_sha256": hashlib.sha256(read_bytes(report_path)).hexdigest()}
        inputs = checked_report["inputs"]["target_inputs"]
        manifest["locks"] = {"candidate_flake_lock_sha256": inputs["candidate_flake_lock_sha256"]}
        install = {"revision": revision, "run_id": run_id, "manifest": manifest, "phase": "prepared"}
        write_json(install_path, install)
    manifest = install["manifest"]
    require(manifest["evidence"]["qualification_sha256"] ==
            hashlib.sha256(read_bytes(controller.qualifications / run_id / "report.json")).hexdigest(),
            "First-install qualification evidence changed")
    adapter.verify(manifest, run)
    if install["phase"] == "prepared":
        controller.git.assert_tip(revision)
        install["phase"] = "activating"
        write_json(install_path, install)
        adapter.activate(manifest, run)
    else:
        require(install["phase"] == "activating", "Unrecognized first-install phase")
    # initialize independently observes the boot, verifies artifacts, runs pinned
    # HTTPS smoke and durably records acceptance before publishing baseline.json.
    return controller.initialize(revision, manifest)


def deploy_fixture(state, repository, revision, run_id, operation_id, expected_inputs, verify_result, check_remote):
    lab = state / "nixos-homelab"
    operation = lab / "operations" / operation_id
    target = state / "persistent-target"
    target.mkdir(mode=0o700, exist_ok=True)
    private(target, directory=True)
    adapter = PersistentHTTP(target, repository, operation)
    git = GitLabMain(repository, check_remote)
    job = lab / "qualifications" / run_id

    def checked_inputs(sha, workload):
        inputs = expected_inputs(sha, workload)
        verify_result(job, inputs)
        return inputs

    controller = ReleaseController(lab, git, "lab", adapter, checked_inputs)
    if not controller.state_path.exists():
        report = verify_result(job, expected_inputs(revision, "http"))
        result = install_first(controller, revision, run_id, operation, report)
    else:
        state = controller.status()["state"]
        controller.initialize(state["governed_start"])  # Finish interrupted baseline publication if needed.
        pending = state["pending"]
        if pending and pending["phase"] == "activating":
            require((pending["manifest"]["revision"], pending["manifest"]["evidence"]["run_id"]) == (revision, run_id),
                    f"Reconcile the original activation first. See {controller.state_path}")
            if state["hold"] and state["hold"]["reason"] == "activation-unknown":
                result = controller.reconcile_live()
            else:
                result = controller.promote(revision, run_id, "http")
        else:
            result = controller.promote(revision, run_id, "http")
    require(result["status"] in {"adopted", "accepted", "already-accepted"},
            f"Persistent release is {result['status']}. Inspect {controller.state_path} and its recorded evidence.")
    manifest = result["state"]["accepted"]
    require(manifest["revision"] == revision and manifest["evidence"]["run_id"] == run_id,
            "The supplied job does not identify this accepted release")
    if result["status"] == "already-accepted":
        adapter.smoke(manifest, adapter.observe(), operation)
    evidence = result["state"]["history"][-1]["path"]
    return {"status": result["status"], "revision": revision, "baseline": manifest["baseline"],
            "tag": manifest["tag"], "evidence": evidence}
