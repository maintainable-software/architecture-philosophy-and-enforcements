"""Workstation adapter for the enrolled builder, app, and read-only fixture smoke."""

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import time
import uuid

from homelab_builder_connection import connection
from homelab_disk_state import operation_context, private, read_json, require, write_json
from homelab_installer_ssh import ssh_options, ssh_result
from homelab_lab_state import enrollment, load_lab


ROOT = Path(__file__).resolve().parents[1]
TOOLS = "/run/current-system/sw/bin"
SUDO = "/run/wrappers/bin/sudo"
APP = "app.lab.test"
STORE = re.compile(r"/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-nixos-system-app-[A-Za-z0-9.+_-]+")
SHA = re.compile(r"[0-9a-f]{40}")
RUNTIME_SOURCES = {
    "http": ("http-fixture.nix", "http-fixture-caddy.nix", "http-fixture-caddy.patch"),
    "headless": ("headless-fixture.nix",),
}
REMOTE = ("import sys; sys.path.insert(0, sys.argv.pop(1)); "
          "from homelab_release_builder import entry; entry()")
OBSERVE = r'''
set -euo pipefail
cat /etc/homelab-release.json
cat /proc/sys/kernel/random/boot_id
readlink -f /run/current-system /nix/var/nix/profiles/system /run/booted-system
lsblk -bdno SERIAL,SIZE /dev/vda
findmnt -rn -o UUID /
findmnt -rn -o UUID /boot
sudo -n sha256sum /home/deploy/.homelab/os-marker
sudo -n stat -c '%i %u %g %a' /home/deploy/.homelab/os-marker
'''
HEADLESS_SMOKE = r'''
set -euo pipefail
systemctl is-active --quiet homelab-fixture-headless.service
cat /run/homelab-fixture-headless/revision /run/homelab-fixture-headless/boot-id
test -z "$(ss -H -ltn 'sport = :443 or sport = :8080')"
'''


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def verify_runtime_sources(git, revision, workload):
    for name in RUNTIME_SOURCES[workload]:
        path = f"infra/tests/{name}"
        require(git.file(revision, path) == (ROOT / path).read_bytes(),
                f"Qualified runtime differs from the trusted production definition at {path}")


def import_tooling(peer, source):
    """Deliver only the operator's immutable tooling, never a fixture Git tree."""
    remote = shlex.join([SUDO, "-n", TOOLS + "/nix-store", "--import"])
    result = subprocess.run(["nix-store", "--export", str(source)], stdin=subprocess.DEVNULL,
                            capture_output=True, check=True, timeout=60)
    require(len(result.stdout) < 16 * 1024**2, "Trusted tooling exceeds its import bound")
    receipt = subprocess.run([*peer["options"], "operator@" + peer["hostname"], remote],
                             input=result.stdout, capture_output=True, timeout=120)
    require(receipt.returncode == 0 and receipt.stdout.decode().strip() == str(source),
            "Builder did not import the exact immutable tooling")


class Lab:
    def __init__(self, state, config):
        self.state = state
        self.config = config
        self.manifest, operator_key = enrollment(state)
        custody = read_json(state / "enrollment/lab/record.json")
        self.peer = connection(state, self.manifest, custody["public_sha256"])
        self.lab = load_lab(state)
        endpoint = self.lab["configuration"]["guests"]["app"]
        hosts = state / "lab/installed-trust/app.known_hosts"
        private(hosts)
        require(hosts.read_text() == f"{APP},{endpoint['ipv4']} {self.manifest['ssh']['app_host']}\n",
                "The installed app host pin changed")
        self.options = ssh_options(hosts, operator_key)
        self.source = Path(config["tooling"])
        require(self.source == ROOT, "Run the controller from its registered immutable tooling")

    def builder(self, action, request, evidence=None, *, timeout=60):
        script = shlex.join([TOOLS + "/python3", "-I", "-B", "-c", REMOTE,
                             str(self.source / "scripts"), action, json.dumps(request, sort_keys=True)])
        result = ssh_result(self.peer["options"], self.peer["hostname"], script,
                            user="operator", timeout=timeout)
        if evidence is not None:
            evidence.with_suffix(".stderr").write_bytes(result.stderr)
            evidence.with_suffix(".stdout").write_bytes(result.stdout)
        require(result.returncode == 0, "Pinned builder " + action + " failed" +
                (f". See {evidence.with_suffix('.stderr')}" if evidence is not None else ""))
        return json.loads(result.stdout)

    def install(self):
        import_tooling(self.peer, self.source)
        require(self.builder("retain-tooling", {})["retained"], "Builder did not root trusted tooling")

    def adopt(self, repository):
        baseline = read_json(self.state / "qualifications/baseline.json")
        evidence = Path(baseline["evidence"])
        raw = evidence.read_bytes()
        require(sha256(raw) == baseline["evidence_sha256"], "M4 baseline evidence changed")
        previous = json.loads(raw)
        observed = self.observe()
        require(self.anchor(observed) == self.config["anchor"], "Enrolled disk or marker drifted at adoption")
        app = previous["app"]
        require(app["release"]["revision"] == observed["revision"] == baseline["revision"]
                and app["paths"]["running"] == observed["system"] == observed["profile"] == observed["booted"]
                and previous["builder_https"]["response"] == observed["revision"],
                "M4 evidence differs from the enrolled release")
        paths = {"system": observed["system"], "fixture": baseline["fixture"]}
        hashes = self.builder("hash", paths)
        from homelab_release_git import ReleaseGit
        git = ReleaseGit(repository)
        revision = baseline["revision"]
        return dict(target="lab", revision=revision, workload="http", adopted=True, **paths,
                    system_nar_hash=hashes["system"], fixture_nar_hash=hashes["fixture"],
                    locks={"candidate_flake_lock_sha256": sha256(git.file(revision, "flake.lock"))},
                    evidence={"imported": str(evidence), "imported_sha256": sha256(raw)}, baseline=None)

    def observe(self):
        result = ssh_result(self.options, APP, shlex.join([TOOLS + "/bash", "-euc", OBSERVE]),
                            user="operator", timeout=20)
        require(result.returncode == 0, "Pinned application observation failed")
        release, boot_id, system, profile, booted, disk, root, esp, marker, marker_meta = (
            result.stdout.decode().splitlines()
        )
        identity = json.loads(release)
        require(identity.get("schema_version") == 1 and identity.get("role") == "app" and identity.get("target") == "lab"
                and identity.get("enrollment_id") == self.manifest["enrollment_id"] and SHA.fullmatch(identity["revision"])
                and str(uuid.UUID(boot_id)) == boot_id and all(STORE.fullmatch(p) for p in (system, profile, booted)),
                "App observation differs from its enrolled release identity")
        observed = dict(revision=identity["revision"], boot_id=boot_id, system=system, profile=profile, booted=booted,
                        disk=disk.split(), filesystem_uuids={"/": root, "/boot": esp},
                        marker_sha256=marker.split()[0], marker_meta=marker_meta.split())
        require(self.anchor(observed) == self.config["anchor"], "Enrolled app disk, filesystem or synthetic marker changed")
        require(self.builder("quiescent", {})["quiescent"], "Builder activation is still running")
        return observed

    @staticmethod
    def anchor(observed):
        return {key: observed[key] for key in ("disk", "filesystem_uuids", "marker_sha256", "marker_meta")}

    def prepare(self, report, run_dir):
        revision = report["inputs"]["candidate"]
        build = report["checks"]["build"]["evidence"]
        pin = report["inputs"]["target_inputs"]["candidate_nixpkgs"]
        operation = os.environ.get("HOMELAB_OPERATION_ID") or "plan-" + uuid.uuid4().hex
        return self.builder("prepare", dict(revision=revision, pin=pin, operation=operation,
                                            **{key: build[key] for key in ("workload", "fixture", "fixture_nar_hash")}),
                            run_dir / "builder-build", timeout=8050)

    def verify(self, manifest, run_dir):
        require(self.builder("verify", {"manifest": manifest})["verified"], "Missing builder root verification")

    def prove_unstarted(self, manifest, run_dir):
        request = {key: manifest[key] for key in ("system", "revision")}
        evidence = self.builder("activation-evidence", request, run_dir / "builder-attempts")
        records = evidence["records"]
        return bool(records) and all(record["status"] == "copy" for record in records)

    def activate(self, manifest, run_dir):
        operation, _ = operation_context(self.state)
        before = self.observe()
        self.builder("activate", dict(manifest=manifest, operation=operation,
                                      interrupt=self.drill("interrupt", manifest)),
                     run_dir / "builder-activation", timeout=4850)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            try:
                after = self.observe()
                if after["boot_id"] != before["boot_id"] and all(after[key] == manifest["system"]
                                                               for key in ("system", "profile", "booted")):
                    return
            except (RuntimeError, ValueError, OSError):
                pass
            time.sleep(2)
        raise RuntimeError("The exact candidate did not return on a new pinned app boot")

    def smoke(self, manifest, observation, run_dir):
        expected = manifest["revision"]
        require(observation["revision"] == expected and observation["system"] == observation["profile"]
                == observation["booted"] == manifest["system"], "The expected release is not fully booted")
        if manifest["workload"] == "http":
            ca = Path(self.config["ca"])
            require(sha256(ca.read_bytes()) == self.config["ca_sha256"], "Pinned fixture authority changed")
            arguments = [TOOLS + "/curl", "-q", "--noproxy", "*", "--proto", "=https",
                         "--cacert", "/dev/stdin", "--connect-timeout", "5", "--max-time", "10",
                         "--fail", "--silent", "--show-error", f"https://{APP}/"]
            result = ssh_result(self.peer["options"], self.peer["hostname"], shlex.join(arguments),
                                user="operator", timeout=18, input_data=ca.read_bytes())
            reply = [expected]
        else:
            result = ssh_result(self.options, APP, shlex.join([TOOLS + "/bash", "-euc", HEADLESS_SMOKE]),
                                user="operator", timeout=15)
            reply = [expected, observation["boot_id"]]
        actual = result.stdout.decode().splitlines()
        test_failure = self.drill("smoke", manifest)
        if test_failure:
            reply[0] = "0" * 40
        details = dict(revision=expected, boot_id=observation["boot_id"], workload=manifest["workload"],
                       response=actual, exit=result.returncode, peer="builder" if len(reply) == 1 else "app")
        if test_failure:
            details["drill_wrong_expected_revision"] = reply[0]
        if run_dir is not None:
            write_json(run_dir / "live-smoke.json", details)
            (run_dir / "live-smoke.stderr").write_bytes(result.stderr)
        require(result.returncode == 0 and actual == reply, f"Live {manifest['workload']} smoke failed")
        return details

    def compatible(self, manifest, observation, run_dir):
        # Both declared workloads are stateless. The independently observed
        # enrolled filesystem and existing synthetic marker must still agree.
        return manifest["workload"] in ("http", "headless") and self.anchor(observation) == self.config["anchor"]

    def drill(self, action, manifest):
        path = self.state / "releases/lab/drill.json"
        return path.exists() and read_json(path) == {"action": action, "revision": manifest["revision"]}
