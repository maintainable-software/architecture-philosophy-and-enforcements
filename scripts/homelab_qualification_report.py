"""Persist trusted qualification attempts and gate a local review ref update."""

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from homelab_disk_state import private, sync_directory


RESULTS = frozenset({"passed", "failed", "unavailable", "canceled", "superseded"})
IN_PROGRESS = "in_progress"
REVIEW_FIELDS = (
    "project", "target", "candidate", "source", "base", "integrated",
    "accepted_baseline", "target_inputs", "check_definitions",
)
COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


class ReportError(RuntimeError):
    """The available evidence cannot authorize the operation."""


def _require(condition, message):
    if not condition:
        raise ReportError(message)


def _json(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, indent=2)


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key in qualification report")
    return result


def _report_path(directory):
    directory = Path(directory).absolute()
    try:
        private(directory, directory=True)
    except RuntimeError as error:
        raise ReportError(str(error)) from error
    return directory / "report.json"


def _write(path, value, *, create=False):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".report-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(_json(value) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            if create:
                # Publish the initial report exclusively, with all bytes already on disk.
                os.link(temporary, path)
            else:
                os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    sync_directory(path.parent)


def _check_names(names):
    _require(not isinstance(names, str), "Required checks must be a collection of names")
    names = list(names)
    _require(names and all(isinstance(name, str) and name for name in names),
             "At least one named check is required")
    _require(len(set(names)) == len(names), "Required check names must be unique")
    return sorted(names)


def _read(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                 and stat.S_IMODE(info.st_mode) == 0o600, "Report must be a private operator-owned file")
        try:
            data = json.load(stream, object_pairs_hook=_unique_keys)
            _json(data)
        except ValueError as error:
            raise ReportError(f"Malformed qualification report: {error}") from error
    _require(isinstance(data, dict) and type(data.get("version")) is int and data["version"] == 1,
             "Unknown qualification report version")
    _require(isinstance(data.get("inputs"), dict), "Missing qualification inputs")
    _require(isinstance(data.get("required_checks"), list), "Missing required check list")
    _check_names(data["required_checks"])
    _require(isinstance(data.get("checks"), dict), "Missing check results")
    for name, check in data["checks"].items():
        _require(name in data["required_checks"] and isinstance(check, dict)
                 and isinstance(check.get("result"), str) and check["result"] in RESULTS
                 and isinstance(check.get("evidence"), dict),
                 f"Invalid result for check {name}")
    status = data.get("status")
    _require(isinstance(status, str) and (status == IN_PROGRESS or status in RESULTS),
             "Invalid qualification status")
    if data["status"] == IN_PROGRESS:
        _require(data.get("teardown") is None, "In-progress report already contains teardown")
    else:
        _require(isinstance(data.get("teardown"), dict), "Missing teardown observations")
    return data


def read_report(directory):
    """Read an attempt's current report from its trusted private directory."""
    try:
        return _read(_report_path(directory))
    except OSError as error:
        raise ReportError(f"Qualification report unavailable: {error}") from error


def _verdict(data, teardown, *, canceled=False, superseded=False):
    dispositions = {check["result"] for check in data["checks"].values()}
    if superseded or "superseded" in dispositions:
        return "superseded"
    if canceled or "canceled" in dispositions:
        return "canceled"
    if (teardown.get("guest_absent") is not True or teardown.get("disk_absent") is not True
            or set(data["checks"]) != set(data["required_checks"]) or "failed" in dispositions):
        return "failed"
    if "unavailable" in dispositions:
        return "unavailable"
    return "passed"


def _finish(path, data, teardown, *, canceled=False, superseded=False):
    if data["status"] == IN_PROGRESS:
        _require(isinstance(teardown, dict), "Teardown observations must be an object")
        data["status"] = _verdict(data, teardown, canceled=canceled, superseded=superseded)
        data["teardown"] = teardown
        _write(path, data)
    return data["status"]


class Report:
    """Persist one attempt. The caller serializes the writer and recovery for its directory."""

    def __init__(self, directory, inputs, required_checks):
        self.path = _report_path(directory)
        _require(isinstance(inputs, dict), "Qualification inputs must be an object")
        _write(self.path, {
            "version": 1,
            "inputs": inputs,
            "required_checks": _check_names(required_checks),
            "checks": {},
            "teardown": None,
            "status": IN_PROGRESS,
        }, create=True)

    def record(self, name, result, **evidence):
        data = _read(self.path)
        _require(data["status"] == IN_PROGRESS, "Qualification report is already finished")
        _require(name in data["required_checks"], f"Undeclared check: {name}")
        _require(isinstance(result, str) and result in RESULTS, f"Invalid check result: {result}")
        check = {"result": result, "evidence": evidence}
        previous = data["checks"].get(name)
        if previous is not None:
            _require(_json(previous) == _json(check), f"Check result already exists: {name}")
            return
        data["checks"][name] = check
        _write(self.path, data)

    def finish(self, teardown, *, canceled=False, superseded=False):
        return _finish(self.path, _read(self.path), teardown, canceled=canceled, superseded=superseded)


def abandon(directory, teardown, *, superseded=False):
    """Finalize an interrupted attempt after independent cleanup, preserving terminal evidence."""
    try:
        path = _report_path(directory)
        data = _read(path)
    except FileNotFoundError:
        return None
    return _finish(path, data, teardown, canceled=True, superseded=superseded)


def validate_review(directory, expected_inputs):
    """Require passing evidence for an independently constructed current review input set."""
    _require(isinstance(expected_inputs, dict) and all(key in expected_inputs for key in REVIEW_FIELDS),
             "Trusted review inputs are incomplete")
    for key in ("project", "target"):
        _require(isinstance(expected_inputs[key], str) and expected_inputs[key], f"Invalid review {key}")
    for key in ("candidate", "source", "base", "integrated", "accepted_baseline"):
        value = expected_inputs[key]
        if key == "accepted_baseline" and value is None:
            continue
        _require(isinstance(value, str) and COMMIT.fullmatch(value), f"Invalid review {key} commit")
    definitions = expected_inputs["check_definitions"]
    _require(isinstance(definitions, dict), "Trusted check definitions must be an object")
    required_checks = _check_names(definitions)

    data = read_report(directory)
    _require(set(data["inputs"]) == set(expected_inputs), "Qualification input fields differ")
    for key, value in expected_inputs.items():
        _require(_json(data["inputs"][key]) == _json(value), f"Qualification input differs: {key}")
    _require(sorted(data["required_checks"]) == required_checks, "Required check list differs")
    _require(data["status"] == "passed", f"Qualification status is {data['status']}")
    _require(_verdict(data, data["teardown"]) == "passed",
             "Passing qualification requires every check and confirmed guest and disk teardown")
    return data


def _git(repo, *args, data=None, pass_fds=()):
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0")
    return subprocess.run(
        ["git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
        input=data, capture_output=True, text=True, env=environment, pass_fds=pass_fds,
    )


def merge_review(repo, *, source_ref, base_ref, directory, expected_inputs, ref_lock=None):
    """Advance the base ref once to the tested merge, conditional on both original refs."""
    validate_review(directory, expected_inputs)
    for ref in (source_ref, base_ref):
        _require(isinstance(ref, str) and ref.startswith("refs/") and "\0" not in ref
                 and _git(repo, "check-ref-format", ref).returncode == 0,
                 f"Expected a fully qualified Git ref: {ref}")
    _require(source_ref != base_ref, "Review source and base refs must differ")
    _require(_git(repo, "symbolic-ref", "--quiet", base_ref).returncode == 1,
             "Review base must be a direct Git ref")
    worktrees = _git(repo, "worktree", "list", "--porcelain", "-z")
    _require(worktrees.returncode == 0, "Could not inspect fixture worktrees")
    _require(f"branch {base_ref}" not in worktrees.stdout.split("\0"), "Review base is checked out")

    source = expected_inputs["source"]
    base = expected_inputs["base"]
    integrated = expected_inputs["integrated"]
    kind = _git(repo, "cat-file", "-t", integrated)
    _require(kind.returncode == 0 and kind.stdout.strip() == "commit", "Tested merge commit is missing")
    commit = _git(repo, "cat-file", "commit", integrated)
    parents = [line.removeprefix("parent ") for line in commit.stdout.partition("\n\n")[0].splitlines()
               if line.startswith("parent ")]
    _require(commit.returncode == 0 and source != base and parents == [base, source],
             "Tested merge commit must have the recorded base and source as its ordered parents")

    transaction = (
        f"start\nverify {source_ref} {source}\noption no-deref\n"
        f"update {base_ref} {integrated} {base}\nprepare\ncommit\n"
    )
    inherited = () if ref_lock is None else (ref_lock,)
    update = _git(repo, "update-ref", "--stdin", data=transaction, pass_fds=inherited)
    _require(update.returncode == 0, f"Review refs could not be updated: {update.stderr.strip()}")
    return integrated
