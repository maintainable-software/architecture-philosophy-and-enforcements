"""Build the approved counter sources, retain the tested Nix outputs and deliver them over pinned SSH."""

from importlib import import_module
import json
from pathlib import Path
import shlex
import subprocess
import tempfile

from homelab_disk_state import private, require, write_json
from homelab_qualification_scans import gitleaks, trivy
from homelab_release import NAR_HASH, STORE_PATH
from homelab_release_git import ReleaseGit


qualification = import_module("homelab-qualification")
ROOT = qualification.ROOT
SELECTOR = "infra/targets/counter/schema"


def approved_source(repository, revision):
    git = ReleaseGit(repository)
    git.commit(revision)
    # Only the two packaged releases and their reviewed build/check expressions
    # are evaluated on the workstation. Repository scripts run in the disposable VM.
    for name in ("counter-app", "flake.nix", "flake.lock"):
        trusted = qualification.git(ROOT, "rev-parse", f"HEAD:{name}")
        require(qualification.git(repository, "rev-parse", f"{revision}:{name}") == trusted,
                f"Counter release changes the reviewed {name}")
    value = git.file(revision, SELECTOR)
    require(value in (b"1\n", b"2\n"), "Counter release must select schema 1 or 2")
    return int(value), Path(repository).as_uri().replace("file:", "git+file:", 1) + "?rev=" + revision


def build(repository, revision, root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(root, directory=True)
    schema, url = approved_source(repository, revision)
    run = qualification.Run(Path(tempfile.mkdtemp(prefix="build-", dir=root)))
    pin = qualification.nixpkgs_pin(ReleaseGit(repository).file(revision, "flake.lock"))
    nixpkgs = qualification.prefetch(run, "nixpkgs", pin)
    _, info = run.exec("source", ["nix", "flake", "prefetch", "--json", url])
    source = json.loads(info.read_bytes())
    require(source["locked"]["rev"] == revision and STORE_PATH.fullmatch(source["storePath"]),
            "Unexpected counter source revision")
    arguments = ["-f", str(qualification.SYSTEM), "--arg", "nixpkgs", nixpkgs, "--arg", "source",
                 source["storePath"], "--argstr", "workload", "counter", "--argstr", "hostname", "counter.test",
                 "--argstr", "revision", revision, "--arg", "counterSchema", str(schema)]
    outputs = {"workload": "counter", "schema": schema, "revision": revision}
    for role in ("system", "fixture"):
        _, result = run.exec(role, ["nix", "build", "--print-out-paths", "--out-link", str(root / role),
                                    *arguments, role])
        outputs[role] = result.read_text().strip()
        require(STORE_PATH.fullmatch(outputs[role]), f"Invalid counter {role} output")
    _, info = run.exec("path-info", ["nix", "path-info", "--json", outputs["system"], outputs["fixture"]])
    paths = json.loads(info.read_bytes())
    for role in ("system", "fixture"):
        outputs[role + "_nar_hash"] = paths[outputs[role]]["narHash"]
    verify(outputs, root)
    write_json(run.directory / "outputs.json", outputs)
    return outputs


def verify(outputs, root):
    for role in ("system", "fixture"):
        path = outputs[role]
        require(STORE_PATH.fullmatch(path) and str((root / role).resolve(strict=True)) == path,
                f"Retained {role} differs from the qualified store path")
        expected = outputs[role + "_nar_hash"]
        info = subprocess.check_output(["nix", "path-info", "--json", path])
        require(NAR_HASH.fullmatch(expected) and json.loads(info)[path]["narHash"] == expected,
                f"Retained {role} NAR hash differs from qualification")


def transfer(guest, outputs):
    # The installer image already contains most system paths. Nix transfers
    # only missing dependencies through the target's pinned SSH transport.
    revision = outputs["revision"]
    require(qualification.SHA.fullmatch(revision), "Unexpected counter release revision")
    run = qualification.Run(Path(tempfile.mkdtemp(prefix="transfer-", dir=guest.run.directory)))
    options = shlex.join(guest.ssh[1:])
    run.exec("closure", ["env", "NIX_SSHOPTS=" + options, "nix", "copy", "--to", "ssh://root@127.0.0.1",
                         outputs["system"], outputs["fixture"]])
    for role in ("system", "fixture"):
        path = outputs[role]
        prefix = "counter-" + revision + "-" + role
        guest.remote(prefix + "-root", ["nix-store", "--add-root", "/var/lib/homelab/qualification/roots/"
                                       + revision + "/" + role, "--realise", path])
        _, info = guest.remote(prefix + "-info", ["nix", "path-info", "--json", path])
        require(json.loads(info.read_bytes())[path]["narHash"] == outputs[role + "_nar_hash"],
                f"Guest {role} differs from the qualified NAR")


def run_suite(repository, revision, guest):
    _, url = approved_source(repository, revision)
    run = guest.run
    guest.send_sources(repository, revision, None)
    results = {}
    for name, command in qualification.REPOSITORY_CHECKS.items():
        forward = ("npm",) if name == "npm-install" else ()
        results[name] = guest.check(name, command, forward=forward)
    results["gitleaks"] = gitleaks(run, repository, revision)
    lock = run.directory / "package-lock.json"
    lock.write_bytes(ReleaseGit(repository).file(revision, "package-lock.json"))
    results["trivy"] = trivy(run, lock, None)
    check = url + "#checks.x86_64-linux.counter"
    # Realise first, then force a fresh sandbox execution even when already cached.
    _, check_path = run.exec("counter-check-path", ["nix", "build", "--no-link", "--print-out-paths", check])
    run.exec("counter-browser", ["nix", "build", "-L", "--no-link", "--rebuild", check])
    results["browser"] = {"output": check_path.read_text().strip(),
                          "log": str(run.directory / "counter-browser.stderr")}
    return results
