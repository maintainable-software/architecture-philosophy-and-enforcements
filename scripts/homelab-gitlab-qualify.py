#!/usr/bin/env python3
"""Qualify the private GitLab test project's main commit in a disposable guest."""

import argparse
from importlib import import_module
import os
from pathlib import Path
import re
import subprocess
import sys

from homelab_disk_state import canonical, outside_checkout, private, read_bytes, read_json, require, write_json
from homelab_qualification_report import read_report
from homelab_qualification_resources import locked


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "git@gitlab.interactive-pioneers.com:jgsalomon/test-project.git"
BRANCH = "refs/heads/main"
BASELINE = {"target": "lab", "revision": None}


def operator_directory(path):
    canonical(path)
    outside_checkout(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(path, directory=True)
    return path


def git(repository, *args):
    # Only the fetch uses the workstation's SSH identity. The disposable guest
    # gets the commit's reachable objects through the dispatcher's Git pack.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0",
               GIT_SSH_COMMAND="ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o UpdateHostKeys=no -o ForwardAgent=no")
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null", "-C", repository, *args],
        env=env, stdin=subprocess.DEVNULL, text=True, timeout=90,
    ).strip()


def verify_result(directory, expected):
    report = read_report(directory)
    checks = report["checks"]
    required = set(expected["check_definitions"])
    require(report["status"] == "passed" and report["inputs"] == expected
            and required == set(report["required_checks"]) == set(checks)
            and all(check["result"] == "passed" for check in checks.values()),
            f"No passing qualification for these inputs in {directory}")
    teardown = read_json(directory / "teardown.json")
    require(report["teardown"] == teardown and teardown["guest_absent"] is True and teardown["disk_absent"] is True,
            "Guest and disk cleanup must both be confirmed")
    fresh = checks["fresh-install"]["evidence"]
    revision = expected["candidate"]
    require(fresh["workload"] == "http" and fresh["revision"] == revision
            and re.fullmatch(r"fresh-https-[0-9]+\.stdout", fresh["https_response"]),
            "Missing HTTPS observation for this HTTP fixture")
    require(read_bytes(directory / fresh["https_response"]) == (revision + "\n").encode("ascii"),
            "The pinned HTTPS endpoint did not return the pipeline SHA")


def qualify(job, revision):
    require(re.fullmatch(r"[1-9][0-9]{0,18}", job) and re.fullmatch(r"[0-9a-f]{40}", revision),
            "Expected a positive GitLab job ID and a full lowercase commit SHA")
    state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    state = operator_directory(state_home / "gitlab-runner-lab" / "qualification-controller")
    with locked(state / "request.lock", nonblocking=True):
        lab = operator_directory(state / "nixos-homelab")
        operator_directory(lab / "operations")
        runs = operator_directory(lab / "qualifications")
        baseline = runs / "baseline.json"
        if not baseline.exists():
            write_json(baseline, BASELINE)
        require(read_json(baseline) == BASELINE, "The GitLab test requires its own empty baseline")

        repository = operator_directory(state / "source.git")
        git(repository, "init", "--quiet", "--bare", "--template=")
        git(repository, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules", ORIGIN, "+" + BRANCH + ":" + BRANCH)
        require(git(repository, "rev-parse", BRANCH) == revision, "The requested SHA is not the GitLab main tip")

        dispatch = import_module("homelab-qualification")
        expected = dispatch.check_inputs(runs, repository, "lab", revision)
        require(expected["target_inputs"]["candidate_workload"] == "http", "This job qualifies the HTTP fixture")
        run_id = "gitlab-" + job
        directory = runs / run_id
        command = ["nix", "develop", str(ROOT), "--command", "env", f"XDG_STATE_HOME={state}",
                   f"HOMELAB_QUALIFICATION_REPOSITORY={repository}", "just"]
        options = {"cwd": ROOT, "stdout": sys.stderr, "stdin": subprocess.DEVNULL, "check": True}
        subprocess.run([*command, "qualification-reap"], **options)
        if not directory.exists():
            subprocess.run([*command, "qualify", "lab", revision, run_id], **options)

        # A repeated delivery can reuse evidence only for this job and current
        # controller inputs. GitLab gives a manual retry a new job ID.
        verify_result(directory, expected)
        require(git(repository, "ls-remote", "--exit-code", ORIGIN, BRANCH) == revision + "\t" + BRANCH,
                "GitLab main advanced while the job was qualifying")
        print("PASS", revision, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_id")
    parser.add_argument("sha")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        qualify(args.job_id, args.sha)
    except (OSError, RuntimeError, subprocess.SubprocessError, KeyError, ValueError) as error:
        print(f"GitLab qualification failed: {error}", file=sys.stderr)
        sys.exit(1)
