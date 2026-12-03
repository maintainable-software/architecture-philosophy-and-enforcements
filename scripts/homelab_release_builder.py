"""Build and retain trusted lab systems, and relay an exact activation as deploy."""

import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys

from homelab_disk_state import read_json, require, write_json
from homelab_enrollment_store import private_directory
from homelab_installer_ssh import ssh_options
from homelab_os_deploy import activate, copy_closure
from homelab_os_state import credential


ROOT = Path(__file__).resolve().parents[1]
TOOLS = "/run/current-system/sw/bin"
SUDO = "/run/wrappers/bin/sudo"
STORE = re.compile(r"/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-[A-Za-z0-9+._?=-]+")
SHA = re.compile(r"[0-9a-f]{40}")
UNIT = "homelab-os-app"
ACTIVATIONS = Path("/var/lib/homelab/deploy/m5-activations")


def command(*args, timeout=60):
    child = subprocess.run([str(arg) for arg in args], check=True, text=True, timeout=timeout,
                           stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, NIX_REMOTE="daemon", NIX_USER_CONF_FILES="/dev/null"))
    require(len(child.stdout) < 1024**2, "Unexpectedly large builder response")
    return child.stdout.strip()


def path_hash(path):
    require(STORE.fullmatch(path), "Expected an exact store output")
    value = json.loads(command(TOOLS + "/nix", "path-info", "--json", path))
    require(list(value) == [path], "Store lookup returned a different output")
    return value[path]["narHash"]


def root_output(path, anchor):
    if not anchor.is_symlink() and not anchor.exists():
        command(TOOLS + "/nix-store", "--add-root", anchor, "--indirect", "--realise", path)
    require(anchor.is_symlink() and os.readlink(anchor) == path, "Artifact root differs from its manifest")


def verify(manifest, directory):
    require(manifest["target"] == "lab" and SHA.fullmatch(manifest["revision"])
            and manifest["workload"] in ("http", "headless"), "Invalid lab manifest")
    for role in ("system", "fixture"):
        path = manifest[role]
        require(path_hash(path) == manifest[role + "_nar_hash"], "Store content differs from the release manifest")
        if directory is not None:
            root_output(path, directory / (role + "-" + Path(path).name))
    command(TOOLS + "/nix", "store", "verify", "--no-trust", manifest["system"], manifest["fixture"], timeout=180)
    system = Path(manifest["system"])
    release = json.loads((system / "etc/homelab-release.json").read_text())
    inventory = json.loads((ROOT / "infra/targets/lab/enrollment/identity.json").read_text())
    require(all(release[key] == expected for key, expected in {
        "target": "lab", "role": "app", "enrollment_id": inventory["enrollment_id"], "revision": manifest["revision"]
    }.items()), "Production closure describes a different target or revision")
    descriptor = system / "etc/homelab-workload.json"
    if descriptor.exists():
        require(json.loads(descriptor.read_text()) == {key: manifest[key] for key in ("workload", "revision", "fixture")},
                "Production system is not composed with the tested fixture output")
    else:
        require(manifest.get("adopted") is True and manifest["workload"] == "http",
                "Production closure is missing its workload descriptor")
    fixture = Path(manifest["fixture"]) / ("index.html" if manifest["workload"] == "http" else "revision")
    require(fixture.read_bytes() == (manifest["revision"] + "\n").encode(),
            "Fixture output contains a different revision")
    require(manifest["fixture"] in command(TOOLS + "/nix-store", "--query", "--requisites", system).splitlines(),
            "Production closure does not retain the tested fixture")
    return {"system": manifest["system"], "fixture": manifest["fixture"], "verified": True}


def prepare(request, roots):
    revision, workload, pin = (request[key] for key in ("revision", "workload", "pin"))
    require(SHA.fullmatch(revision) and workload in ("http", "headless") and SHA.fullmatch(pin["rev"]),
            "Invalid qualified workload request")
    source = json.loads(command(TOOLS + "/nix", "flake", "prefetch", "--json",
                                "github:NixOS/nixpkgs/" + pin["rev"], timeout=900))
    require(source["hash"] == pin["narHash"] and path_hash(source["storePath"]) == pin["narHash"],
            "Builder Nixpkgs differs from the qualified pin")
    # Evaluation only sees the immutable, operator-installed host and fixture
    # source. The build account receives no deployment credentials.
    prefix = roots / ("build-" + request["operation"])
    directory = Path(pwd.getpwnam("build").pw_dir) / ".homelab-release"
    command(SUDO, "-n", "-H", "-u", "build", "--", TOOLS + "/install", "-d", "-m", "0700", directory)
    outputs = command(SUDO, "-n", "-H", "-u", "build", "--", TOOLS + "/nix", "build",
                      "--out-link", directory / prefix.name, "--print-out-paths",
                      "--file", ROOT / "infra/lab/release-system.nix", "--arg", "nixpkgs", source["storePath"],
                      "--argstr", "revision", revision, "--argstr", "workload", workload, "system", "fixture",
                      timeout=7200).splitlines()
    require(len(outputs) == 2, "Trusted builder did not produce both required outputs")
    systems = [path for path in outputs if "-nixos-system-app-" in path]
    require(len(systems) == 1, "Trusted builder did not produce the application system")
    system = systems[0]
    fixture = next(path for path in outputs if path != system)
    manifest = dict(target="lab", revision=revision, workload=workload, system=system, fixture=fixture,
                    system_nar_hash=path_hash(system), fixture_nar_hash=path_hash(fixture))
    require(fixture == request["fixture"] and manifest["fixture_nar_hash"] == request["fixture_nar_hash"],
            "Trusted production build differs from the exact tested workload output")
    verify(manifest, roots)
    return manifest


def switch(request):
    manifest = request["manifest"]
    require(os.environ.get("INVOCATION_ID") and pwd.getpwuid(os.geteuid()).pw_name == "deploy",
            "Activation requires the supervised builder deploy account")
    identity = json.loads((ROOT / "infra/targets/lab/enrollment/identity.json").read_text())
    installed = json.loads(Path("/etc/homelab-release.json").read_text())
    require(installed["role"] == "builder" and installed["enrollment_id"] == identity["enrollment_id"],
            "Unexpected installed builder identity")
    verify(manifest, None)
    private_directory(ACTIVATIONS)
    directory = ACTIVATIONS / request["operation"]
    directory.mkdir(mode=0o700)
    report = dict(operation=request["operation"], revision=manifest["revision"], system=manifest["system"],
                  test_interrupt=request["interrupt"], status="copy")
    write_json(directory / "report.json", report)
    key = credential({"manifest": identity})
    hosts = Path("/etc/homelab/app-known-hosts")
    inventory = json.loads((ROOT / "infra/lab/installers.json").read_text())
    endpoint = inventory["guests"]["app"]
    require(hosts.read_text() == f"{endpoint['hostname']},{endpoint['ipv4']} {identity['ssh']['app_host']}\n",
            "Builder app pin changed")
    copy_closure(manifest["system"], key, hosts, directory)
    options = ssh_options(hosts, key)
    contract = dict(revision=manifest["revision"], artifacts={"system": manifest["system"]})
    report["status"] = "switch"
    write_json(directory / "report.json", report)
    activate(options, "switch", contract, directory)
    if request["interrupt"]:
        report["status"] = "interrupted-before-reboot"
        write_json(directory / "report.json", report)
        raise RuntimeError("Acceptance drill interrupted the operation after the real switch and before reboot")
    report["status"] = "reboot"
    write_json(directory / "report.json", report)
    try:
        activate(options, "reboot", contract, directory)
        report["status"] = "reboot-requested"
    except RuntimeError:
        receipt = read_json(directory / "activation-reboot.json")
        status = json.loads(receipt["stdout"].splitlines()[0]) if receipt.get("stdout") else {}
        require(receipt.get("returncode") == 255 and status.get("stage") == "sudo-policy"
                and status.get("action") == "reboot" and status.get("returncode") == 0,
                "The reboot request did not reach the enrolled activation helper")
        # A reboot may close SSH before it can return an exit code. The
        # workstation still requires a new pinned boot of this exact closure.
        report["status"] = "reboot-awaiting-boot-observation"
    write_json(directory / "report.json", report)
    return dict(report, evidence=str(directory / "report.json"))


def main(action, request):
    require(STORE.fullmatch(str(ROOT)) and ROOT.stat().st_uid == 0 and not ROOT.stat().st_mode & 0o222,
            "Builder requires immutable trusted release tooling")
    if action == "switch":
        return switch(request)
    if action == "read-activation-evidence":
        require(pwd.getpwuid(os.geteuid()).pw_name == "deploy", "Expected builder deploy account")
        records = []
        if ACTIVATIONS.exists():
            for record in ACTIVATIONS.glob("run-*/report.json"):
                value = read_json(record)
                if all(value[key] == request[key] for key in ("system", "revision")):
                    records.append(value)
        return {"records": records}
    require(pwd.getpwuid(os.geteuid()).pw_name == "operator", "Expected builder operator account")
    if action == "hash":
        return {key: path_hash(request[key]) for key in ("system", "fixture")}
    if action == "quiescent":
        status = command(TOOLS + "/systemctl", "show", "-p", "ActiveState", "--value", UNIT)
        return {"quiescent": status in ("inactive", "failed"), "unit_state": status}
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir) / ".homelab-release"
    private_directory(home)
    if action == "retain-tooling":
        root_output(str(ROOT), home / ("tooling-" + ROOT.name))
        return {"retained": True}
    if action == "prepare":
        return prepare(request, home)
    if action == "verify":
        return verify(request["manifest"], home)
    program = ("import sys; sys.path.insert(0, sys.argv.pop(1)); "
               "from homelab_release_builder import entry; entry()")
    if action == "activation-evidence":
        return json.loads(command(SUDO, "-n", "-H", "-u", "deploy", "--", TOOLS + "/python3", "-I", "-B",
                                  "-c", program, ROOT / "scripts", "read-activation-evidence", json.dumps(request)))
    require(action == "activate" and re.fullmatch(r"run-[0-9A-Za-z]{10}", request["operation"]),
            "Invalid builder activation operation")
    return json.loads(command(SUDO, "-n", TOOLS + "/systemd-run", "--quiet", "--pipe", "--wait", "--collect",
                              "--unit=" + UNIT, "--service-type=exec", "--uid=deploy", "--gid=deploy",
                              "--property=RuntimeMaxSec=75min", "--property=TimeoutStopSec=15s",
                              "--property=KillMode=control-group", "--property=UMask=0077", "--property=PrivateTmp=yes",
                              "--", TOOLS + "/python3", "-I", "-B", "-c", program, ROOT / "scripts",
                              "switch", json.dumps(request), timeout=4800))


def entry():
    os.umask(0o077)
    os.environ["PATH"] = TOOLS + ":/run/wrappers/bin"
    try:
        require(len(sys.argv) == 3 and len(sys.argv[2]) < 32768, "Expected one bounded builder request")
        print(json.dumps(main(sys.argv[1], json.loads(sys.argv[2])), sort_keys=True))
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print("Builder release operation failed: " + str(error)[:2048], file=sys.stderr)
        raise SystemExit(1)
