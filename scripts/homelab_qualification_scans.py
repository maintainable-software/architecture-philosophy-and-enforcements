"""Run the qualification scanners on immutable inputs outside the guest."""

import hashlib
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path


GITLEAKS_FINDINGS = 42
EXIT_STATUSES = tuple(range(-255, 256))
CADDY_MODULE = "github.com/caddyserver/caddy/v2"


class ScanError(RuntimeError):
    def __init__(self, result):
        super().__init__(result["detail"])
        self.result = result


class Unavailable(RuntimeError):
    pass


def _environment(directory):
    return ["env", "-i", f"PATH={os.environ['PATH']}", f"HOME={directory}", "LC_ALL=C",
            "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_NO_REPLACE_OBJECTS=1",
            f"GIT_GRAFT_FILE={directory / 'no-grafts'}", "GIT_NO_LAZY_FETCH=1", "GIT_ATTR_NOSYSTEM=1"]


def _command(run, label, arguments, *, input_path=None, expected=(0,)):
    status, stdout = run.exec(label, arguments, input_path=input_path, allowed=EXIT_STATUSES,
                              max_seconds=300)
    if status not in expected:
        raise Unavailable(f"{label} exited with status {status}")
    return status, Path(stdout)


def _json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise Unavailable(f"Missing or unreadable scanner evidence in {path.name}") from error


def _failure(result, outcome, detail):
    return ScanError({**result, "outcome": outcome, "detail": detail})


def _history(run, environment, scratch, repo, revision):
    repository = str(repo.resolve())
    source = environment + ["git", "-C", repository]
    _, shallow = _command(run, "gitleaks-history-depth", source + ["rev-parse", "--is-shallow-repository"])
    if shallow.read_text().strip() != "false":
        raise Unavailable("Gitleaks requires complete Git history")
    object_format = {40: "sha1", 64: "sha256"}[len(revision)]
    bare = scratch / "history.git"
    git = environment + ["git"]
    _command(run, "gitleaks-history-init", git + ["init", "--bare", "--template=",
                                                  f"--object-format={object_format}", str(bare)])
    revision_input = scratch / "revision"
    revision_input.write_text(revision + "\n")
    # Copy only the candidate's reachable objects. Its worktree and Git configuration
    # are absent when Gitleaks asks Git for the patches.
    pack = scratch / "candidate.pack"
    _command(run, "gitleaks-history-pack", environment + [
        "bash", "-c", 'exec git -C "$1" pack-objects --stdout --revs > "$2"',
        "pack-qualification-history", repository, str(pack),
    ], input_path=revision_input)
    target = git + ["-C", str(bare)]
    try:
        _command(run, "gitleaks-history-index", target + ["index-pack", "--stdin", "--strict"],
                 input_path=pack)
    finally:
        pack.unlink(missing_ok=True)
    _, count = _command(run, "gitleaks-history-count", target + ["rev-list", "--count", revision + "^{commit}"])
    return bare, int(count.read_text())


def _gitleaks_findings(path):
    rows = _json(path)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise Unavailable("Gitleaks did not return a finding list")
    # File names, commit messages and author details can themselves contain secrets.
    fields = ("RuleID", "Commit", "StartLine", "EndLine")
    return [{field: row.get(field) for field in fields} for row in rows]


def gitleaks(run, repo, revision):
    result = {"scanner": "gitleaks", "revision": revision, "coverage": {
        "target": "Git patches for all commits reachable from the exact candidate",
        "rules": "Built-in defaults with repository suppressions disabled",
        "gaps": ["Commit messages, Git submodule histories and nested archives"],
    }}
    try:
        if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", revision):
            raise Unavailable("Gitleaks requires a full candidate object ID")
        with tempfile.TemporaryDirectory(prefix="gitleaks-", dir=run.directory) as directory:
            scratch = Path(directory)
            environment = _environment(scratch)
            scanner = environment + ["gitleaks"]
            _, version = _command(run, "gitleaks-version", scanner + ["version"])
            result["version"] = version.read_text().strip()
            bare, commits = _history(run, environment, scratch, Path(repo), revision)
            result["coverage"]["commit_count"] = commits
            config = scratch / "rules.toml"
            config.write_text("[extend]\nuseDefault = true\n")
            ignore = scratch / ".gitleaksignore"
            ignore.touch()
            raw = scratch / "raw.json"
            log_options = ("--full-history --root --diff-merges=first-parent --no-renames "
                           "--no-ext-diff --no-textconv --text " + revision)
            status, _ = _command(run, "gitleaks-scan", scanner + [
                "git", "--config", str(config), "--gitleaks-ignore-path", str(ignore),
                "--ignore-gitleaks-allow", "--exit-code", str(GITLEAKS_FINDINGS), "--redact=100",
                "--no-banner", "--no-color", "--log-level", "error", "--report-format", "json", "--report-path", str(raw),
                "--log-opts", log_options, str(bare),
            ], expected=EXIT_STATUSES)
            if raw.is_file():
                findings = _gitleaks_findings(raw)
                report = run.directory / "gitleaks.json"
                report.write_text(json.dumps(findings, indent=2) + "\n")
                result.update(report=report.name, finding_count=len(findings))
            if status not in (0, GITLEAKS_FINDINGS):
                raise Unavailable(f"Gitleaks could not complete its history scan (status {status})")
            if (run.directory / "gitleaks-scan.stderr").stat().st_size:
                raise Unavailable("Gitleaks logged an error while scanning Git history")
            if "finding_count" not in result or (status == GITLEAKS_FINDINGS) != bool(findings):
                raise Unavailable("Gitleaks exit status and report do not agree")
    except (OSError, ValueError, Unavailable) as error:
        raise _failure(result, "unavailable", str(error)) from error
    if findings:
        raise _failure(result, "failed", f"Gitleaks detected {len(findings)} committed secret findings")
    return {**result, "outcome": "passed"}


def _advisory_metadata(path, observed_at):
    payload = _json(path)
    try:
        updated = datetime.fromisoformat(payload["UpdatedAt"])
        downloaded = datetime.fromisoformat(payload["DownloadedAt"])
        next_update = datetime.fromisoformat(payload["NextUpdate"])
        if payload["Version"] != 2 or not updated <= downloaded <= observed_at or next_update <= updated:
            raise ValueError("Invalid database metadata")
    except (KeyError, TypeError, ValueError) as error:
        raise Unavailable("Trivy did not return usable advisory database metadata") from error
    return {"schema_version": payload["Version"], "updated_at": payload["UpdatedAt"],
            "downloaded_at": payload["DownloadedAt"], "next_update_at": payload["NextUpdate"],
            "observed_at": observed_at.isoformat(), "age_seconds": int((observed_at - updated).total_seconds())}


def _vulnerabilities(path, kind):
    payload = _json(path)
    if not isinstance(payload, dict) or payload.get("SchemaVersion") != 2:
        raise Unavailable(f"Trivy did not return a supported {kind} report")
    results = payload.get("Results") or []
    if len(results) != 1 or results[0].get("Type") != kind or results[0].get("Class") != "lang-pkgs":
        raise Unavailable(f"Trivy did not observe the expected {kind} dependency inventory")
    result = results[0]
    packages = result.get("Packages") or []
    if not packages:
        raise Unavailable(f"Trivy found no packages for the {kind} dependency inventory")
    package_scope = {}
    for package in packages:
        identifier = package.get("ID")
        if identifier:
            # A package present in both scopes is subject to the runtime gate.
            is_runtime = kind == "gobinary" or package.get("Dev") is not True
            package_scope[identifier] = package_scope.get(identifier, False) or is_runtime
    unversioned = [package["Name"] for package in packages if not package.get("Version")]
    if kind == "gobinary":
        names = {package.get("Name"): package.get("Version") for package in packages}
        if CADDY_MODULE not in names or not names.get("stdlib"):
            raise Unavailable("Trivy did not observe Caddy and its Go standard library in the executable")
    findings = result.get("Vulnerabilities") or []
    blockers = []
    for finding in findings:
        identifier = finding.get("PkgID")
        if identifier not in package_scope:
            raise Unavailable(f"Trivy reported a {kind} finding without an inventoried package")
        if (package_scope[identifier] and finding.get("Severity") in ("HIGH", "CRITICAL")
                and finding.get("FixedVersion")):
            blockers.append({key: finding[key] for key in ("VulnerabilityID", "PkgID", "Severity", "FixedVersion")})
    development_count = sum(package.get("Dev") is True for package in packages) if kind == "npm" else 0
    return {"status": "observed", "analyzer": kind, "report": path.name, "packages": len(packages),
            "development_packages": development_count, "unversioned_packages": unversioned,
            "findings": len(findings), "blocking_findings": blockers}


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _trivy_scan(run, scanner, mode, source, kind, report, options=()):
    _command(run, report.stem, scanner + [
        mode, "--scanners", "vuln", "--pkg-types", "library", "--offline-scan", "--skip-db-update",
        "--skip-java-db-update", "--skip-version-check", "--disable-telemetry", "--ignorefile", "",
        "--no-progress", "--list-all-pkgs", "--format", "json", "--output", str(report),
        *options, str(source),
    ])
    return _vulnerabilities(report, kind)


def trivy(run, lockfile, runtime):
    coverage = {
        "npm": {"status": "unavailable", "target": "package-lock.json", "includes_development": True},
        "nixos": {"status": "unsupported", "target": "NixOS package closure",
                  "detail": "Trivy has no NixOS package database analyzer"},
    }
    if runtime is not None:
        coverage.update({
            "proxy": {"status": "unavailable", "target": "Caddy executable"},
            "http": {"status": "unsupported", "target": "BusyBox executable",
                     "detail": "No Trivy advisory analyzer for the Nix-built BusyBox executable"},
        })
    result = {"scanner": "trivy", "policy": "Fixable HIGH or CRITICAL runtime findings block qualification",
              "advisory_policy": "Download the database for each run and use that copy for every scan",
              "coverage": coverage}
    try:
        if runtime is not None:
            for component in ("proxy", "http"):
                coverage[component].update({key: runtime[component][key] for key in ("store_path", "sha256")})
        with tempfile.TemporaryDirectory(prefix="trivy-", dir=run.directory) as directory:
            scratch = Path(directory)
            cache = scratch / "cache"
            scanner = _environment(scratch) + ["trivy", "--config", "", "--cache-dir", str(cache),
                                                "--timeout", "4m"]
            _, version = _command(run, "trivy-version", scanner + ["version", "--format", "json"])
            result["version"] = _json(version)["Version"]
            _command(run, "trivy-advisories", scanner + ["fs", "--download-db-only", "--no-progress",
                                                         "--skip-version-check", "--disable-telemetry"])
            result["advisory_database"] = _advisory_metadata(cache / "db" / "metadata.json", datetime.now(timezone.utc))

            scans = [("npm", "fs", Path(lockfile), scratch / "package-lock.json", "npm", ("--include-dev-deps",))]
            if runtime is not None:
                scans.append(("proxy", "rootfs", Path(runtime["proxy"]["binary"]), scratch / "caddy", "gobinary", ()))
            errors = []
            for component, mode, source, target, kind, options in scans:
                report = run.directory / f"trivy-{component}.json"
                try:
                    shutil.copyfile(source, target)
                    digest = _digest(target)
                    if component == "proxy":
                        if digest != coverage[component]["sha256"]:
                            raise Unavailable("Staged Caddy executable does not match the recorded digest")
                        # The Go analyzer selects executable files and reads their build metadata.
                        target.chmod(0o700)
                    coverage[component]["sha256"] = digest
                    coverage[component].update(_trivy_scan(run, scanner, mode, target, kind, report, options))
                except (KeyError, AttributeError, OSError, TypeError, ValueError, Unavailable) as error:
                    detail = str(error)
                    coverage[component]["detail"] = detail
                    if report.is_file():
                        coverage[component]["report"] = report.name
                    errors.append(f"{component}: {detail}")
            if errors:
                raise Unavailable("; ".join(errors))
    except (KeyError, AttributeError, OSError, TypeError, ValueError, Unavailable) as error:
        raise _failure(result, "unavailable", str(error)) from error
    blockers = [finding for component in coverage.values() for finding in component.get("blocking_findings", ())]
    if blockers:
        identifiers = ", ".join(f"{finding['VulnerabilityID']} ({finding['PkgID']})" for finding in blockers)
        raise _failure(result, "failed", "Trivy detected fixable HIGH or CRITICAL runtime findings: " + identifiers)
    return {**result, "outcome": "passed"}
