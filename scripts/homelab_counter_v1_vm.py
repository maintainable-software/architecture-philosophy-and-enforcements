"""Rehearse the retained counter v1 release on a separate, privately owned disk."""

import json
from pathlib import Path
import subprocess
import tempfile
import time

import homelab_counter_guest as workload
import homelab_counter_recovery_guest as recovery
import homelab_counter_vm as machines
from homelab_counter_probe import database_state
from homelab_counter_release import booted, digest, disk
from homelab_disk_state import outside_checkout, private, read_json, require, sync_directory, write_json
from homelab_gitlab_target import _check_disk
from homelab_qualification_resources import owned_domain, virsh
from homelab_release import STORE_PATH


def _disk_evidence(directory, identity):
    owner = machines._owner(directory)
    require(owner["domain"] == identity["domain"] and owner["disk_serial"] == identity["disk_serial"],
            "Guest identity differs from its enrollment")
    assets = directory / "assets"
    host_file = _check_disk(assets)["identity"]
    pin = assets / "known_hosts"
    private(pin)
    fingerprint = subprocess.check_output(["ssh-keygen", "-lf", str(pin), "-E", "sha256"], text=True).splitlines()
    require(len(fingerprint) == 1, "Expected exactly one pinned SSH host key")
    return {**disk(identity), "path": str(assets / "system.qcow2"), "host_file": host_file,
            "ssh_host_fingerprint": fingerprint[0].split()[1]}


def _require_independent(source, recovered):
    # Both filesystems inherit the same UUID from the trusted installer image.
    for field in ("domain", "disk_serial", "marker_sha256", "ssh_host_fingerprint"):
        require(source[field] != recovered[field], f"Recovery guest shares the source {field}")
    require(any(source["host_file"][key] != recovered["host_file"][key] for key in ("device", "inode")),
            "Recovery guest uses the source disk inode")


def _check_backing(directory):
    image = (directory / "runner-image").resolve(strict=True)
    require(STORE_PATH.fullmatch(str(image)), "Recovery guest has no trusted installer image")
    backing = image / "nixos.qcow2"
    disk_path = directory / "assets/system.qcow2"
    _check_disk(directory / "assets")
    info = subprocess.check_output(["qemu-img", "info", "-U", "-f", "qcow2", "--output=json", disk_path])
    require(json.loads(info)["backing-filename"] == str(backing), "Recovery overlay has a different backing file")


def _allocation(drill, inputs):
    directory = drill / "v1-guest"
    if not directory.exists():
        with tempfile.TemporaryDirectory(dir=drill, prefix=".v1-allocation-") as staging:
            new = Path(staging) / "guest"
            new.mkdir(mode=0o700)
            owner = machines._owner(new, create=True, disposable=True)
            write_json(new / "rehearsal.json", {"owner": owner, "inputs": inputs})
            new.rename(directory)
            sync_directory(drill)
    private(directory, directory=True)
    owner = machines._owner(directory)
    require(owner["disposable"] and read_json(directory / "rehearsal.json") == {"owner": owner, "inputs": inputs},
            "VM allocation belongs to another rehearsal")
    if (directory / "assets").exists():
        _check_backing(directory)
    return directory


def rehearse(drill, operation, retained_artifact, payload, source_identity, source_directory):
    """Boot the exact retained v1 system and read both completed jobs on its own disk."""
    private(drill, directory=True)
    outside_checkout(drill)
    private(payload)
    require(retained_artifact["schema"] == 1 and retained_artifact["target"] == "counter",
            "Expected the original counter's retained v1 artifact")
    expected = {"schema": 1, "jobs": [[1, 1], [2, 1]], "counts": [2, 2]}
    require(database_state(payload) == expected, "Expected a v1 copy containing both completed original jobs")
    manifest = {"database": expected, "sha256": digest(payload)}
    source = _disk_evidence(source_directory, source_identity)
    directory = _allocation(drill, {"artifact": retained_artifact, "source_disk": source, "payload": manifest})
    guest = machines.ensure(directory, operation, disposable=True)
    _check_backing(directory)
    recovered = _disk_evidence(directory, machines.identity(guest))
    _require_independent(source, recovered)

    receipt = drill / "v1-fenced.json"
    if not receipt.exists():
        recovery.install_fenced(guest, retained_artifact)
        restored = recovery.restore(guest, payload, manifest)
        write_json(receipt, {"disk": recovered, "restored": restored})
    record = read_json(receipt)
    restored = record["restored"]
    require(record["disk"] == recovered and restored["database"] == expected
            and restored["sha256"] == manifest["sha256"] == digest(Path(restored["path"])),
            "Fenced readback differs from this recovery disk or payload")
    identity = machines.identity(guest)
    require(booted(identity, retained_artifact["system"]) and identity["revision"] == retained_artifact["revision"],
            "Recovery guest boot differs from the retained v1 system")
    recovery.release_writers(guest, restored)
    workload.await_completed(guest, retained_artifact, 2)
    observed = workload.observe(guest, retained_artifact, 1, expected_jobs=expected["jobs"])
    require(observed["boot_id"] == identity["boot_id"] and observed["database"] == expected,
            "Recovered v1 boot or jobs changed during verification")
    return {"source_disk": source, "recovery_disk": recovered, "identity": identity, "fenced": restored,
            "observed": observed, "directory": str(directory)}


def park(drill):
    """Power down the rehearsal's transient domain and preserve its identified overlay."""
    private(drill, directory=True)
    directory = drill / "v1-guest"
    owner = machines._owner(directory)
    record = read_json(drill / "v1-fenced.json")["disk"]
    binding = read_json(directory / "rehearsal.json")
    require(owner["disposable"] and binding["owner"] == owner and owner["domain"] == record["domain"]
            and owner["disk_serial"] == record["disk_serial"], "Refusing to park a different recovery guest")
    require(_disk_evidence(directory, record) == record, "Recovery disk changed before shutdown")
    _require_independent(binding["inputs"]["source_disk"], record)
    if owned_domain(directory, owner):
        state = virsh("domstate", owner["domain"]).strip()
        require(state in ("running", "in shutdown"), "Unexpected recovery VM state")
        if state == "running":
            virsh("shutdown", owner["domain"])
        deadline = time.monotonic() + 120
        while owner["domain"] in virsh("--readonly", "list", "--all", "--uuid").split():
            require(time.monotonic() < deadline, "Recovery VM has not shut down")
            time.sleep(1)
    _check_backing(directory)
    require(_check_disk(directory / "assets")["identity"] == record["host_file"],
            "Expected the verified v1 disk to remain after shutdown")
    return {"domain_absent": True, "disk_retained": True, "disk": record}
