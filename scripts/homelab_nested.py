"""Run the exact nested check locally as build and retain evidence of real execution."""

import grp
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import time
import uuid

from homelab_builder_release import (
    NAMESPACES, RELEASES, builder_identity, builder_lock, command, digest,
    environment, require, verify_release, write_record,
)


CHECK = "checks.x86_64-linux.nested-kvm"
STORE_NAME = re.compile(r"[0-9abcdfghijklmnpqrsvwxyz]{32}-[A-Za-z0-9+._?=-]+")
STORE_PATH = re.compile(r"/nix/store/" + STORE_NAME.pattern)


def input_installables(description, derivation, output):
    """Select only the exact test's direct inputs from pinned Nix 2.35 JSON v4."""
    require(isinstance(description, dict) and description.get("version") == 4,
            "Unsupported derivation JSON version")
    records = description.get("derivations")
    require(isinstance(records, dict) and set(records) == {Path(derivation).name},
            "Derivation metadata does not name the exact nested check")
    record = records[Path(derivation).name]
    require(isinstance(record, dict) and record.get("version") == 4
            and record.get("outputs") == {"out": {"path": Path(output).name}},
            "Derivation metadata does not match the evaluated nested output")
    inputs = record.get("inputs")
    require(isinstance(inputs, dict) and set(inputs) == {"drvs", "srcs"}
            and isinstance(inputs["drvs"], dict) and isinstance(inputs["srcs"], list),
            "Unsupported nested input metadata")

    def store_path(name):
        require(isinstance(name, str) and STORE_NAME.fullmatch(name), "Invalid direct input store name")
        path = "/nix/store/" + name
        require(path not in (derivation, output), "Preparation must not realize the nested test itself")
        return path

    installables = []
    for name, dependency in sorted(inputs["drvs"].items()):
        path = store_path(name)
        require(path.endswith(".drv") and isinstance(dependency, dict)
                and set(dependency) == {"outputs", "dynamicOutputs"} and dependency["dynamicOutputs"] == {},
                "Unsupported direct derivation dependency")
        outputs = dependency["outputs"]
        require(isinstance(outputs, list) and outputs
                and all(isinstance(item, str) and re.fullmatch(r"[A-Za-z0-9_+-]+", item) for item in outputs)
                and len(set(outputs)) == len(outputs), "Invalid direct derivation output selection")
        installables.append(path + "^" + ",".join(sorted(outputs)))
    # Bare source paths are store objects, not derivation output selections.
    installables.extend(sorted(store_path(name) for name in inputs["srcs"]))
    require(installables, "Nested test has no direct inputs to prepare")
    return installables


def nix_policy():
    """Use the installed daemon and its system config, with no user Nix overrides."""
    settings = json.loads(command("nix", "config", "show", "--json"))
    values = {name: entry["value"] for name, entry in settings.items()}
    require(values.get("sandbox") is True and values.get("sandbox-fallback") is False
            and values.get("builders") == "" and values.get("trusted-users") == ["root"]
            and "build" in values.get("allowed-users", [])
            and values.get("max-jobs") == 1 and values.get("cores") == 4,
            "Installed daemon policy must require sandboxing, local builders and an untrusted build account")
    require(values.get("sandbox-paths", {}).get("/dev/kvm") == {"source": "/dev/kvm", "optional": False}
            and {"kvm", "nixos-test"} <= set(values.get("system-features", [])),
            "Installed sandbox lacks KVM/test configuration")
    # This client is deliberately untrusted and nonroot. Nix's client default
    # for build-users-group is empty in that context, even when the root daemon
    # uses nixbld. Bind the execution proof to the installed public accounts.
    workers = worker_accounts()
    device = Path("/dev/kvm").stat()
    require(stat.S_ISCHR(device.st_mode) and stat.S_IMODE(device.st_mode) == 0o660
            and device.st_uid == 0 and device.st_gid == workers["gid"],
            "KVM must be accessible through the Nix workers' primary group")
    store = json.loads(command("nix", "store", "info", "--store", "daemon", "--json"))
    require(store.get("trusted") is False, "Daemon did not confirm an untrusted build client")
    require(command("systemctl", "is-active", "nix-daemon.service") == "active", "Nix daemon is inactive")
    return dict(settings={name: values[name] for name in (
        "sandbox", "sandbox-fallback", "builders", "trusted-users", "allowed-users", "build-users-group",
        "sandbox-paths", "system-features", "max-jobs", "cores")},
        daemon=store, workers=workers, nix_version=command("nix", "--version"),
        kvm=dict(uid=device.st_uid, gid=device.st_gid, mode=oct(stat.S_IMODE(device.st_mode))))


def worker_accounts():
    group = grp.getgrnam("nixbld")
    accounts = [pwd.getpwnam(name) for name in group.gr_mem]
    require(accounts and group.gr_gid != 0
            and all(account.pw_uid not in (0, os.geteuid()) and account.pw_gid == group.gr_gid
                    for account in accounts)
            and len({account.pw_uid for account in accounts}) == len(accounts),
            "Installed nixbld group does not name distinct unprivileged workers")
    return dict(group=group.gr_name, gid=group.gr_gid,
                users={account.pw_name: account.pw_uid for account in accounts})


def outside_id(value, mapping):
    rows = [tuple(map(int, line.split())) for line in mapping.splitlines()]
    require(rows and all(len(row) == 3 and row[2] > 0 and min(row[:2]) >= 0 for row in rows),
            "Malformed sandbox identity mapping")
    matches = [outside + value - inside for inside, outside, count in rows if inside <= value < inside + count]
    require(len(matches) == 1, "Sandbox identity has no unique host mapping")
    return matches[0]


def resources():
    memory = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    disk = os.statvfs(RELEASES)
    return dict(mem_available_kib=int(memory["MemAvailable"].split()[0]),
                mem_total_kib=int(memory["MemTotal"].split()[0]),
                disk_available_bytes=disk.f_bavail * disk.f_frsize)


def build(arguments, log_path, lock, *, timeout=3600):
    """Keep default -L build output, including markers, in this run's new log."""
    with log_path.open("xb") as log:
        process = subprocess.Popen(["nix", "build", "--store", "daemon", "--option", "builders", "",
                                    "--no-update-lock-file", "--no-write-lock-file", "--print-build-logs",
                                    *arguments],
                                   env=environment(), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                   pass_fds=(lock,))
        try:
            result = process.wait(timeout=timeout)
        except BaseException:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            raise
    # Keep SSH alive via its transport-level keepalives while Nix runs. The
    # bounded log is copied after the process finishes, including on failure.
    require(log_path.stat().st_size <= 64 * 1024**2, "Build log exceeds its evidence bound")
    with log_path.open("rb") as stream:
        while block := stream.read(1024**2):
            sys.stderr.buffer.write(block)
    sys.stderr.flush()
    require(result == 0, f"Nested stage failed with exit {result}; inspect {log_path}")


def one_marker(log, name):
    # Default Nix logging prefixes a driver's whole stdout line with "name> ".
    # Reject quoted script text, fragments, trailing text and duplicate markers.
    values = re.findall(r"^(?:[^\s>]+> )?" + re.escape(name) + r" (\{[^\r\n]*\})\r?$", log, re.MULTILINE)
    require(len(values) == 1, "Missing or ambiguous actual test marker: " + name)
    return json.loads(values[0])


def execution_proof(log_path, host, workers):
    log = log_path.read_text(errors="replace")
    sandbox = one_marker(log, "HOMELAB_SANDBOX")
    accelerator = one_marker(log, "HOMELAB_QMP_ACCELERATOR")
    guest = one_marker(log, "HOMELAB_NESTED_ASSERTION")
    # Sandboxed UIDs can be remapped (often to 1000), so comparing namespace-
    # local numeric UIDs would falsely reject a normal build account with UID 1000.
    mapped_uid = outside_id(sandbox["uid"], sandbox["uid_map"])
    mapped_gid = outside_id(sandbox["gid"], sandbox["gid_map"])
    require(mapped_uid in workers["users"].values() and mapped_uid not in (0, host["uid"])
            and mapped_gid == workers["gid"] and mapped_gid != host["gid"],
            "Test driver did not run as a separate unprivileged Nix worker")
    require(sandbox.get("kvm_opened_read_write") is True,
            "Actual sandbox worker did not open /dev/kvm read-write")
    require(all(sandbox["namespaces"][name] != host["namespaces"][name] for name in NAMESPACES),
            "Test driver did not enter the required Linux sandbox namespaces")
    require(accelerator["return"]["enabled"] == "kvm", "Actual QMP accelerator was not KVM")
    require(guest["assertion"] == "nested-guest-reached" and guest["architecture"] == "x86_64",
            "Guest boot assertion did not pass")
    require(str(uuid.UUID(guest["boot_id"])) == guest["boot_id"], "Invalid nested guest boot ID")
    return dict(sandbox=sandbox, qmp=accelerator, guest=guest)


def previous_proof(release, expected, derivation, output, host):
    index = release / "nested-proof.json"
    if not index.exists():
        return None
    require(not index.is_symlink(), "Nested proof index must be a regular file")
    previous = json.loads(index.read_text())
    require(previous.get("status") == "passed" and previous.get("execution") == "local"
            and previous.get("revision") == expected["revision"]
            and previous.get("lock_sha256") == expected["lock_sha256"]
            and previous.get("inventory_sha256") == expected["inventory_sha256"]
            and previous.get("public_sha256") == expected["public_sha256"]
            and previous.get("derivation") == derivation and previous.get("output") == output
            and previous.get("builder", {}).get("root_disk") == host["root_disk"],
            "Recorded nested proof does not match this revision/derivation/builder")
    log = Path(previous["build_log"])
    require(log.parent.parent == release / "runs" and log.name == "nested-build.log"
            and log.resolve() == log and digest(log) == previous["build_log_sha256"],
            "Recorded local test log changed or is unavailable")
    require(execution_proof(log, previous["builder"], previous["nix"]["workers"]) == previous["proof"],
            "Recorded test evidence changed")
    return previous


def run_nested(expected):
    os.umask(0o027)
    host = builder_identity(expected)
    release = RELEASES / expected["revision"]
    with builder_lock() as lock:
        repository = verify_release(release, expected)
        policy = nix_policy()
        before = resources()
        require(before["mem_available_kib"] >= 2 * 1024**2 and before["disk_available_bytes"] >= 4 * 1024**3,
                "Insufficient builder capacity; serialize heavy stages and inspect memory/disk use")
        runs = release / "runs"
        runs.mkdir(exist_ok=True)
        run = runs / expected["operation_id"]
        run.mkdir()
        source = "git+" + repository.as_uri() + "?rev=" + expected["revision"]
        selection = source + "#" + CHECK
        evaluation = ["nix", "eval", "--store", "daemon", "--raw", "--no-update-lock-file", "--no-write-lock-file"]
        derivation = command(*evaluation, selection + ".drvPath")
        output = command(*evaluation, selection + ".outPath")
        require(STORE_PATH.fullmatch(derivation) and derivation.endswith(".drv") and STORE_PATH.fullmatch(output),
                "Unexpected exact nested derivation/output")
        contract = json.loads(command("nix", "eval", "--store", "daemon", "--json", "--no-update-lock-file",
                                      "--no-write-lock-file", selection, "--apply",
                                      "x: { inherit (x.config.rawTestDerivation) "
                                      "preferLocalBuild allowSubstitutes requiredSystemFeatures; }"))
        require(contract == dict(preferLocalBuild=True, allowSubstitutes=False, requiredSystemFeatures=["kvm", "nixos-test"]),
                "Nested derivation no longer requires the exact local KVM contract")
        description = json.loads(command("nix", "derivation", "show", "--store", "daemon", derivation))
        inputs = input_installables(description, derivation, output)
        write_record(run / "derivation.json", description)
        write_record(run / "request.json", dict(**expected, pid=os.getpid(), builder=host, nix=policy, resources=before,
                                               derivation=derivation, output=output, contract=contract,
                                               input_installables=inputs))
        valid = subprocess.run(["nix-store", "--check-validity", output], env=environment(),
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=60).returncode == 0
        previous = previous_proof(release, expected, derivation, output, host) if valid else None
        if previous is not None:
            result = dict(schema_version=1, status="passed", execution="reused-recorded-local-proof",
                          operation_id=expected["operation_id"], revision=expected["revision"],
                          source_proof=str(release / "nested-proof.json"), previous_operation_id=previous["operation_id"],
                          derivation=derivation, output=output, builder=host, proof=previous["proof"])
            write_record(run / "result.json", result)
            return result
        # Prepare every selected direct output, including normal stdenv, with
        # substitutes. The driver's no-cc stdenv alone does not provide these.
        # No test output is selected until the separate no-substitute invocation.
        build([*inputs, "--out-link", str(run / "input")], run / "prepare-inputs.log", lock)
        prepared = resources()
        require(prepared["mem_available_kib"] >= 2 * 1024**2
                and prepared["disk_available_bytes"] >= 4 * 1024**3,
                "Insufficient builder capacity after preparing test inputs")
        started = time.time()
        arguments = [derivation + "^out", "--no-substitute", "--out-link", str(run / "result")]
        if valid:
            arguments.append("--rebuild")
        build(arguments, run / "nested-build.log", lock)
        require((run / "result").is_symlink() and (run / "result").resolve() == Path(output),
                "Actual nested result differs from the evaluated output")
        proof = execution_proof(run / "nested-build.log", host, policy["workers"])
        after = builder_identity(expected)
        require(after["boot_id"] == host["boot_id"] and after["root_disk"] == host["root_disk"],
                "Builder rebooted or changed root during the test")
        verify_release(release, expected)
        result = dict(schema_version=1, status="passed", execution="local", operation_id=expected["operation_id"],
                      revision=expected["revision"], lock_sha256=expected["lock_sha256"],
                      inventory_sha256=expected["inventory_sha256"],
                      public_sha256=expected["public_sha256"], derivation=derivation, output=output,
                      rebuilt_existing=valid, builder=host, nix=policy, proof=proof,
                      elapsed_seconds=round(time.time() - started, 3), resources_before=before,
                      resources_prepared=prepared, resources_after=resources(),
                      build_log=str(run / "nested-build.log"), build_log_sha256=digest(run / "nested-build.log"))
        write_record(run / "result.json", result)
        temporary = release / (".nested-proof-" + expected["operation_id"] + ".json")
        write_record(temporary, result)
        os.replace(temporary, release / "nested-proof.json")
        return result


if __name__ == "__main__":
    try:
        print(json.dumps(run_nested(json.loads(sys.argv[1]))))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"Builder nested test refused: {error}", file=sys.stderr)
        raise SystemExit(1)
