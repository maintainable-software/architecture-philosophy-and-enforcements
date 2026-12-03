"""Public installation artifacts and the network-only, guarded first-install transaction."""

import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import uuid

from homelab_disk_state import REPO, RUN_ID, private, read_bytes, read_json, require, write_json
from homelab_disk_storage import command
from homelab_enrollment_store import new_private_file, private_directory
from homelab_install_transport import install_over_forward, tool_output
from homelab_installer_console import parse_identity, verify_identity
from homelab_installer_ssh import authentication_rejections, ssh_options, ssh_result, ssh_run, verify_guest_disk
from homelab_lab_assets import check_gcroot


STORE_PATH = re.compile(r"/nix/store/[a-z0-9]{32}-[^/\s]+")
DESCRIPTOR_FIELDS = {"schema_version", "target", "role", "enrollment_id", "allocation_id", "serial",
                     "logical_bytes", "domain_uuid", "boot_id", "hostname", "mac", "ipv4", "ssh_host_key"}


def descriptor_for(record, role, disk, observed):
    verify_identity(observed, record, role)
    descriptor = dict(schema_version=1, target="lab", role=role, enrollment_id=record["enrollment_id"],
                      allocation_id=disk["allocation_id"], serial=disk["serial"], logical_bytes=disk["logical_bytes"],
                      domain_uuid=observed["domain_uuid"], boot_id=observed["boot_id"], hostname=observed["hostname"],
                      mac=observed["network"]["mac"], ipv4=observed["network"]["ipv4"], ssh_host_key=observed["ssh_host_key"])
    require(set(descriptor) == DESCRIPTOR_FIELDS, "Unexpected guarded installation descriptor")
    return descriptor


def validate_installation(guest, role, disk, record):
    installation = guest.get("installation")
    require(guest.get("mode") in ("installer", "installed"), "Unexpected guest boot mode")
    if installation is None:
        require(guest["mode"] == "installer", "Installed boot mode requires recorded installation evidence")
        return
    require(isinstance(installation, dict) and installation.get("phase") in ("started", "verified", "handoff", "booted"),
            "Installation outcome is missing or ambiguous; never select formatting")
    phase = installation["phase"]
    require((phase == "handoff") or guest["mode"] == ("installed" if phase == "booted" else "installer"),
            "Installation phase and domain mode disagree")
    descriptor = installation["descriptor"]
    require(set(descriptor) == DESCRIPTOR_FIELDS and descriptor["schema_version"] == 1
            and descriptor["target"] == "lab" and descriptor["role"] == role
            and descriptor["enrollment_id"] == record["enrollment_id"]
            and descriptor["domain_uuid"] == guest["uuid"] and descriptor["mac"] == guest["mac"]
            and descriptor["hostname"] == "homelab-installer"
            and str(uuid.UUID(descriptor["boot_id"])) == descriptor["boot_id"]
            and re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", descriptor["ssh_host_key"])
            and descriptor["ipv4"] == record["configuration"]["guests"][role]["ipv4"]
            and all(descriptor[field] == disk[field] for field in ("allocation_id", "serial", "logical_bytes")),
            "Installation intent differs from owned domain/disk identity")
    artifacts = installation["artifacts"]
    require(re.fullmatch(r"[0-9a-f]{40}", installation.get("revision", ""))
            and all(STORE_PATH.fullmatch(artifacts.get(name, "")) for name in ("guard", "system", "installer"))
            and re.fullmatch(r"/nix/store/[a-z0-9]{32}-[^/\s]+/bin/python3", artifacts.get("python", "")),
            "Invalid exact installation artifacts")
    if role == "builder":
        require(re.fullmatch(r"[0-9a-f]{32}", installation.get("marker", "")), "Missing persistent builder marker intent")
    if phase != "started":
        proof = installation.get("mounted", {})
        require(proof.get("root") == "/mnt" and proof.get("system") == artifacts["system"]
                and proof.get("revision") == installation["revision"]
                and proof.get("domain_uuid") == guest["uuid"] and proof.get("boot_id") == descriptor["boot_id"]
                and all(proof.get(name) is True for name in ("host_key_verified", "age_recipient_verified",
                                                            "permissions_verified", "bootloader_verified")),
                "Installation lacks successful mounted-system evidence")


def artifact_selections(role, descriptor, revision, *, recovery=False):
    require(set(descriptor) == DESCRIPTOR_FIELDS and descriptor["role"] == role
            and role in ("builder", "app"), "Unexpected public artifact descriptor")
    require(re.fullmatch(r"[0-9a-f]{40}", revision), "Bootstrap requires a full committed revision")
    require(not recovery or role == "app", "Recovery selects only the lab app system")
    require(command("git", "-C", REPO, "cat-file", "-t", revision).strip() == "commit", "Release commit is unavailable")
    source = "git+" + REPO.as_uri() + "?rev=" + revision
    expression = "(builtins.getFlake " + json.dumps(source) + ").lib.mkGuardedDisko { descriptor = builtins.fromJSON "
    expression += json.dumps(json.dumps(descriptor, sort_keys=True)) + "; }"
    host = "lab-recovery" if recovery else {"builder": "builder", "app": "lab"}[role]
    return {
        "system": [source + "#nixosConfigurations." + host + ".config.system.build.toplevel"],
        "guard": ["--expr", expression],
        "installer": ["--expr", "(builtins.getFlake " + json.dumps(source)
                      + ").inputs.nixos-anywhere.packages.x86_64-linux.default"],
    }


def evaluate_artifact(selection):
    evaluation = (["--expr", "(" + selection[1] + ").outPath"] if selection[0] == "--expr"
                  else [selection[0] + ".outPath"])
    output = command("nix", "eval", "--raw", "--no-write-lock-file", *evaluation).strip()
    require(STORE_PATH.fullmatch(output), "Unexpected bootstrap artifact path")
    return output


def guard_interpreter(guard):
    header = Path(guard).read_text().splitlines()[0]
    matched = re.fullmatch(r"#!(/nix/store/[a-z0-9]{32}-[^/\s]+/bin/python3) -I", header)
    require(matched is not None, "Guard does not expose the expected pinned Python interpreter")
    return matched[1]


def build_artifacts(state, role, descriptor, revision, report_dir, *, recovery=False):
    selections = artifact_selections(role, descriptor, revision, **({"recovery": True} if recovery else {}))
    roots = state / "lab/gcroots" / ("install-" + role + "-" + uuid.uuid4().hex)
    private_directory(roots)
    request = dict(revision=revision, descriptor=descriptor)
    if recovery:
        request["configuration"] = "lab-recovery"
    write_json(roots / "request.json", request)
    outputs = {}
    for name, selection in selections.items():
        output = evaluate_artifact(selection)
        root = roots / name
        require(not root.exists() and not root.is_symlink(), "Bootstrap GC root already exists")
        log_path = report_dir / ("build-" + role + "-" + name + "-" + uuid.uuid4().hex + ".log")
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as log:
            result = subprocess.run(["nix", "build", "--no-write-lock-file", "--option", "builders", "",
                                     "--out-link", str(root), *selection], stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=log, timeout=3600,
                                    pass_fds=(9,) if os.environ.get("HOMELAB_OPERATION_ID") else ())
        require(result.returncode == 0 and check_gcroot(root, output, recorded=True),
                "Exact bootstrap artifact build failed; inspect the private build log")
        outputs[name] = output
    outputs.update(python=guard_interpreter(outputs["guard"]), gcroots=str(roots))
    return outputs


def preflight(options, hostname, descriptor):
    expected = dict(guests={descriptor["role"]: dict(uuid=descriptor["domain_uuid"], mac=descriptor["mac"])},
                    configuration=dict(guests={descriptor["role"]: dict(ipv4=descriptor["ipv4"])}))
    challenge = os.urandom(32).hex()
    observed = parse_identity(ssh_run(options, hostname, "homelab-installer-identity " + challenge), challenge)
    verify_identity(observed, expected, descriptor["role"])
    require(all(observed[field] == descriptor[field] for field in ("hostname", "domain_uuid", "boot_id", "ssh_host_key")),
            "Installer boot or host pin changed before installation")
    verify_guest_disk(json.loads(ssh_run(options, hostname,
        "lsblk --json --bytes --output NAME,SERIAL,SIZE,TYPE,FSTYPE,MOUNTPOINTS")), descriptor)
    ssh_run(options, hostname, "test ! -e /run/homelab-provision/intent.json && test ! -L /run/homelab-provision/intent.json")


def observe_os(options, hostname, descriptor, manifest, gateway, *, root="/", artifacts=None, revision=None,
               recover_started=False, backup_disk=None, ssh_users=None, builder_ipv4=None):
    expected = dict(root=root, descriptor=descriptor, manifest=manifest, gateway=gateway,
                    system=artifacts["system"] if artifacts else None, revision=revision, recover_started=recover_started)
    if backup_disk is not None:
        expected["backup_disk"] = {key: backup_disk[key] for key in ("serial", "logical_bytes")}
    if ssh_users is not None:
        expected["ssh_users"] = ssh_users
    if builder_ipv4 is not None:
        expected["builder_ipv4"] = builder_ipv4
    python = artifacts["python"] if root == "/mnt" else "/run/current-system/sw/bin/python3"
    script = ("sudo -n " if root == "/" else "") + shlex.join([python, "-I", "-", json.dumps(expected)])
    remote = ssh_result(options, hostname, script, user="operator" if root == "/" else "root",
                        input_data=Path(__file__).with_name("homelab_observe_os.py").read_bytes())
    require(remote.returncode != 255, "Pinned installed-system SSH failed; no alternate authentication or host key was tried")
    require(remote.returncode == 0, "Authenticated remote installed-system observer rejected the inspection; private output withheld")
    result = json.loads(remote.stdout)
    require(result.get("schema_version") == 1 and result.get("domain_uuid") == descriptor["domain_uuid"]
            and result.get("role") == descriptor["role"] and result.get("root") == root
            and all(result.get(field) is True for field in ("host_key_verified", "age_recipient_verified",
                                                           "permissions_verified", "bootloader_verified")),
            "Incomplete installed-system observation")
    require(not recover_started or (result.get("consumed_intent_verified") is True
                                    and result.get("installation_quiescent") is True),
            "Mounted recovery lacks consumed-intent and quiescence proof")
    return result


def verify_artifacts(descriptor, artifacts, revision, *, compiled=None, recovery=False):
    """Re-derive public artifact paths from the original full commit, never HEAD."""
    if compiled is not None:
        require(not recovery, "Recovery must rederive its committed artifact paths on the workstation")
        # A credentialed builder runs an operator-selected immutable Nix output.
        # Its compiled contract has already evaluated these exact derivations;
        # it must not evaluate or execute build-writable source with credentials.
        path = Path(compiled)
        require(str(path).startswith("/nix/store/") and path.resolve() == path
                and path.stat().st_uid == 0 and not path.stat().st_mode & 0o222,
                "Compiled installer contract must be immutable in the Nix store")
        contract = json.loads(path.read_text())
        require(contract.get("schema_version") == 1 and contract.get("revision") == revision
                and contract.get("descriptor") == descriptor
                and all(artifacts.get(name) == contract["artifacts"].get(name)
                        for name in ("system", "guard", "installer")),
                "Installation artifacts differ from the immutable exact-source contract")
        require(artifacts.get("python") == guard_interpreter(artifacts["guard"]), "Guard interpreter changed")
        return
    selection_options = {"recovery": True} if recovery else {}
    for name, selection in artifact_selections(descriptor["role"], descriptor, revision, **selection_options).items():
        require(artifacts.get(name) == evaluate_artifact(selection), "Installation artifact differs from its committed contract")
    require(artifacts.get("python") == guard_interpreter(artifacts["guard"]), "Guard interpreter changed")


def original_installation_evidence(state, record, disk):
    """Read the original journal/report and retained build request without repair."""
    guest = record["guests"]["builder"]
    validate_installation(guest, "builder", disk, record)
    installation = guest["installation"]
    require(installation["phase"] == "started" and guest["mode"] == "installer",
            "Mounted recovery only handles an existing started builder installation")
    operation = installation.get("operation_id", "")
    require(RUN_ID.fullmatch(operation), "Started installation has no original operation")
    directory = state / "operations" / operation
    private(directory, directory=True)
    journal = read_json(directory / "record.json")
    revision, artifacts, descriptor = installation["revision"], installation["artifacts"], installation["descriptor"]
    expected_intent = f"Lab up; installers-only=False; revision {revision}; owned record {state / 'lab/record.json'}"
    require(journal.get("id") == operation and journal.get("operation") == "lab-up"
            and journal.get("status") == "incomplete" and journal.get("intent") == expected_intent,
            "Original installation operation must be reconciled incomplete with its exact release intent")
    reports = list(directory.glob("lab-up-*.json"))
    require(len(reports) == 1, "Original installation report is missing or ambiguous")
    report = read_json(reports[0])
    require(report.get("operation_id") == operation and report.get("action") == "up"
            and report.get("status") in ("started", "needs-reconciliation")
            and report.get("revision") == revision and report.get("lab_id") == record["lab_id"]
            and report.get("network_uuid") == record["network"]["uuid"], "Original installation report identity differs")
    proof = report["guests"]["builder"]
    require(proof.get("uuid") == guest["uuid"]
            and proof.get("installation") == dict(phase="started", revision=revision, artifacts=artifacts)
            and descriptor_for(record, "builder", disk, proof["console"]) == descriptor,
            "Original installation report differs from the durable descriptor or artifacts")
    roots = Path(artifacts["gcroots"])
    require(roots.parent == state / "lab/gcroots" and re.fullmatch(r"install-builder-[0-9a-f]{32}", roots.name),
            "Original installation GC roots are outside the recorded build directory")
    private(roots, directory=True)
    require(read_json(roots / "request.json") == dict(revision=revision, descriptor=descriptor),
            "Original installation build request differs")
    for name in ("guard", "system", "installer"):
        require(check_gcroot(roots / name, artifacts[name], recorded=True) and Path(artifacts[name]).exists(),
                "Original installation artifact retention is incomplete")
    verify_artifacts(descriptor, artifacts, revision)
    trust = state / "lab/installer-trust" / descriptor["domain_uuid"] / descriptor["boot_id"]
    identity = read_json(trust / "identity.json")
    require(guest["last_boot"] == descriptor["boot_id"]
            and identity == {name: value for name, value in proof["console"].items() if name not in ("status", "challenge")},
            "Original installer trust record differs from the consumed installation")
    hosts = trust / "known_hosts"
    expected_hosts = f"builder.lab.test,{descriptor['ipv4']} {descriptor['ssh_host_key']}\n"
    require(read_bytes(hosts).decode() == expected_hosts, "Original installer known_hosts differs")
    return dict(operation_id=operation, report=str(reports[0]), live_disk=proof["live_disk"], hosts=hosts)


def observe_completed_installation(record, disk, manifest, key, evidence):
    installation = record["guests"]["builder"]["installation"]
    descriptor, artifacts = installation["descriptor"], installation["artifacts"]
    private(key)
    require(" ".join(tool_output("ssh-keygen", "-y", "-P", "", "-f", key).split()[:2]) == manifest["ssh"]["operator"],
            "Recovery operator credential differs from enrollment")
    options = ssh_options(evidence["hosts"], key)
    hostname = record["configuration"]["guests"]["builder"]["hostname"]
    challenge = os.urandom(32).hex()
    observed = parse_identity(ssh_run(options, hostname, "homelab-installer-identity " + challenge), challenge)
    require(descriptor_for(record, "builder", disk, observed) == descriptor,
            "Mounted recovery reached a different installer boot or key")
    return observe_os(options, hostname, descriptor, manifest, record["configuration"]["network"]["gateway"],
                      root="/mnt", artifacts=artifacts, revision=installation["revision"], recover_started=True)


def install_first(*, descriptor, artifacts, revision, manifest, key, credential, known_hosts,
                  sources, gateway, report_dir, begin, compiled=None, private_temporary_root=None,
                  authentication_proof=None, recovery=False):
    """Caller has positively enrolled this blank boot; no implicit retries are allowed."""
    role = descriptor["role"]
    hostname = role + ".lab.test"
    # Re-derive all selections from the exact commit before any key staging or
    # destructive invocation. A caller cannot substitute raw disko, another
    # role's system, a stale per-boot guard or different installer tooling.
    verification_options = {"recovery": True} if recovery else {}
    verify_artifacts(descriptor, artifacts, revision, compiled=compiled, **verification_options)
    require(credential in ("operator", "deployment"), "Unexpected bootstrap credential")
    private(key)
    require(" ".join(tool_output("ssh-keygen", "-y", "-P", "", "-f", key).split()[:2]) == manifest["ssh"][credential],
            "Bootstrap credential differs from enrollment")
    private(known_hosts)
    require(known_hosts.read_text() == f"{hostname},{descriptor['ipv4']} {descriptor['ssh_host_key']}\n",
            "Installer trust file differs from the verified descriptor")
    negative_record = dict(configuration=dict(guests={role: dict(hostname=hostname, ipv4=descriptor["ipv4"])}))
    rejected = authentication_rejections(negative_record, role, key, known_hosts, descriptor, report_dir)
    if authentication_proof is not None:
        authentication_proof(rejected)
    return install_over_forward(
        hostname=hostname, known_hosts=known_hosts, key=key, manifest=manifest, descriptor=descriptor,
        sources=sources, artifacts=artifacts, log_path=report_dir / (role + "-install-" + uuid.uuid4().hex + ".log"),
        preflight=lambda options: preflight(options, hostname, descriptor), begin=begin,
        private_temporary_root=private_temporary_root,
        observe=lambda options: observe_os(options, hostname, descriptor, manifest, gateway, root="/mnt",
                                           artifacts=artifacts, revision=revision),
    )


def permanent_hosts(directory, role, manifest, address):
    private_directory(directory)
    path = directory / (role + ".known_hosts")
    expected = f"{role}.lab.test,{address} {manifest['ssh'][role + '_host']}\n".encode()
    if path.exists() or path.is_symlink():
        private(path)
        require(path.read_bytes() == expected, "Permanent installed-host pin changed")
    else:
        new_private_file(path, expected)
    return path
