import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from homelab_qualification_scans import (
    ScanError, Unavailable, _advisory_metadata, _gitleaks_findings, _vulnerabilities, gitleaks,
)


class LocalScanRun:
    def __init__(self, directory):
        self.directory = directory
        directory.mkdir()

    def exec(self, label, arguments, *, input_path=None, allowed=(0,), max_seconds=None):
        process = subprocess.run(arguments, input=input_path.read_bytes() if input_path else b"",
                                 capture_output=True, timeout=max_seconds)
        stdout = self.directory / f"{label}.stdout"
        stdout.write_bytes(process.stdout)
        (self.directory / f"{label}.stderr").write_bytes(process.stderr)
        if process.returncode not in allowed:
            process.check_returncode()
        return process.returncode, stdout


class ScannerEvidenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def evidence(self, payload):
        path = self.directory / "report.json"
        path.write_text(json.dumps(payload))
        return path

    def test_gitleaks_retains_location_without_candidate_text(self):
        path = self.evidence([{
            "RuleID": "github-pat", "Commit": "a" * 40, "StartLine": 7, "EndLine": 7,
            "Secret": "REDACTED", "Match": "candidate text", "Message": "candidate commit message",
            "File": "candidate-controlled-name", "Email": "candidate@example.com",
        }])

        findings = _gitleaks_findings(path)

        self.assertEqual(findings, [{"RuleID": "github-pat", "Commit": "a" * 40, "StartLine": 7, "EndLine": 7}])

    @unittest.skipUnless(shutil.which("gitleaks") and shutil.which("git"), "Requires local Gitleaks and Git")
    def test_gitleaks_checks_exact_history_and_ignores_candidate_suppressions(self):
        repo = self.directory / "candidate"
        repo.mkdir()

        def git(*args):
            return subprocess.check_output([
                "git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Scanner Test",
                "-c", "user.email=scanner@example.test", "-c", "commit.gpgsign=false", "-C", str(repo), *args,
            ], stderr=subprocess.PIPE, text=True).strip()

        git("init", "--template=", "-b", "main")
        git("commit", "--allow-empty", "-m", "clean base")
        clean = git("rev-parse", "HEAD")
        git("switch", "-c", "review")
        token = "gh" + "p_" + hashlib.sha256(b"qualification scanner synthetic credential").hexdigest()[:36]
        (repo / "credentials.env").write_text(f"github_token={token} # gitleaks:allow\n")
        (repo / ".gitattributes").write_text("credentials.env -diff\n")
        (repo / ".gitleaks.toml").write_text('title = "Empty policy"\n')
        git("add", ".")
        git("commit", "-m", "add synthetic credential")
        leaked = git("rev-parse", "HEAD")
        (repo / ".gitleaksignore").write_text(f"{leaked}:credentials.env:github-pat:1\n")
        git("rm", "credentials.env")
        git("add", ".gitleaksignore")
        git("commit", "-m", "remove synthetic credential")
        candidate = git("rev-parse", "HEAD")

        with patch.dict("os.environ", {"GITLEAKS_CONFIG": str(repo / ".gitleaks.toml")}):
            clean_report = gitleaks(LocalScanRun(self.directory / "clean"), repo, clean)
            with self.assertRaises(ScanError) as failure:
                gitleaks(LocalScanRun(self.directory / "failed"), repo, candidate)

        self.assertEqual(clean_report["outcome"], "passed")
        self.assertEqual(failure.exception.result["outcome"], "failed")
        self.assertEqual(failure.exception.result["coverage"]["commit_count"], 3)
        report = (self.directory / "failed" / "gitleaks.json").read_text()
        self.assertNotIn(token, report)
        self.assertEqual(json.loads(report), [{"RuleID": "github-pat", "Commit": leaked, "StartLine": 1, "EndLine": 1}])

    def test_trivy_records_development_findings_but_gates_fixable_runtime_findings(self):
        packages = [{"ID": "dev@1", "Name": "dev", "Version": "1", "Dev": True},
                    {"ID": "runtime@1", "Name": "runtime", "Version": "1"}]
        findings = [
            {"VulnerabilityID": "dev-critical", "PkgID": "dev@1", "Severity": "CRITICAL", "FixedVersion": "2"},
            {"VulnerabilityID": "runtime-high", "PkgID": "runtime@1", "Severity": "HIGH", "FixedVersion": "2"},
            {"VulnerabilityID": "runtime-unfixed", "PkgID": "runtime@1", "Severity": "CRITICAL"},
            {"VulnerabilityID": "runtime-medium", "PkgID": "runtime@1", "Severity": "MEDIUM", "FixedVersion": "2"},
        ]
        report = self.evidence({"SchemaVersion": 2, "Results": [
            {"Type": "npm", "Class": "lang-pkgs", "Packages": packages, "Vulnerabilities": findings},
        ]})

        evidence = _vulnerabilities(report, "npm")

        self.assertEqual(evidence["development_packages"], 1)
        self.assertEqual(evidence["findings"], 4)
        self.assertEqual(evidence["blocking_findings"], [findings[1]])

    def test_trivy_reports_unversioned_caddy_module_as_a_coverage_gap(self):
        report = self.evidence({"SchemaVersion": 2, "Results": [{
            "Type": "gobinary", "Class": "lang-pkgs",
            "Packages": [{"Name": "github.com/caddyserver/caddy/v2"},
                         {"Name": "stdlib", "Version": "v1.27.4"}],
        }]})

        evidence = _vulnerabilities(report, "gobinary")

        self.assertEqual(evidence["unversioned_packages"], ["github.com/caddyserver/caddy/v2"])
        self.assertEqual(evidence["findings"], 0)

    def test_trivy_missing_go_inventory_is_unavailable(self):
        report = self.evidence({"SchemaVersion": 2})

        with self.assertRaisesRegex(Unavailable, "expected gobinary dependency inventory"):
            _vulnerabilities(report, "gobinary")

    def test_trivy_finding_with_unknown_scope_is_unavailable(self):
        report = self.evidence({"SchemaVersion": 2, "Results": [{
            "Type": "npm", "Class": "lang-pkgs",
            "Packages": [{"ID": "known@1", "Name": "known", "Version": "1", "Dev": True}],
            "Vulnerabilities": [{"VulnerabilityID": "unexpected", "PkgID": "other@1", "Severity": "HIGH"}],
        }]})

        with self.assertRaisesRegex(Unavailable, "without an inventoried package"):
            _vulnerabilities(report, "npm")

    def test_trivy_advisory_age_uses_database_update_time(self):
        metadata = self.evidence({"Version": 2, "UpdatedAt": "2026-12-03T07:00:00Z",
                                  "DownloadedAt": "2026-12-03T10:00:00Z", "NextUpdate": "2026-12-04T07:00:00Z"})

        evidence = _advisory_metadata(metadata, datetime(2026, 12, 3, 11, tzinfo=timezone.utc))

        self.assertEqual(evidence["age_seconds"], 14_400)
        self.assertEqual(evidence["downloaded_at"], "2026-12-03T10:00:00Z")

    def test_trivy_missing_advisory_update_time_is_unavailable(self):
        metadata = self.evidence({"Version": 2, "DownloadedAt": "2026-12-03T10:00:00Z"})

        with self.assertRaisesRegex(Unavailable, "usable advisory database metadata"):
            _advisory_metadata(metadata, datetime(2026, 12, 3, 11, tzinfo=timezone.utc))


if __name__ == "__main__":
    unittest.main()
