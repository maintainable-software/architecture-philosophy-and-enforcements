"""Accepted storage evidence and read-only inspection of standalone lab images."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

from homelab_disk_state import (
    RUN_ID, canonical, identity, outside_checkout, private, read_bytes, read_json,
    require, safe_ancestors, same_identity,
)


GIB = 1024**3
MOUNT_FIELDS = ("target", "source", "fstype", "maj:min", "fsroot", "options")
PROBE_CHECKS = (
    "mount-recheck", "private-modes-before", "private-modes-after", "offline-open-before",
    "exclusive-lock", "guest-write", "guest-verify", "cold-boots", "sparse-growth",
    "image-integrity", "offline-open-after", "unrelated-uid-denial", "cleanup",
)


def command(*args, descriptors=()):
    inherited = (9,) if os.environ.get("HOMELAB_OPERATION_ID") else ()
    result = subprocess.run(
        [str(arg) for arg in args], stdin=subprocess.DEVNULL, capture_output=True,
        text=True, timeout=60, pass_fds=tuple(set((*inherited, *descriptors))),
        env={**os.environ, "LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0"},
    )
    require(result.returncode == 0,
            f"{args[0]} exited {result.returncode}: {(result.stderr + result.stdout)[-4096:]}")
    return result.stdout


def mounted(image_dir, target):
    canonical(image_dir)
    safe_ancestors(image_dir)
    outside_checkout(image_dir)
    canonical(target)
    require(target != Path("/") and image_dir != target and image_dir.is_relative_to(target),
            "Image directory must be below the explicitly selected non-root mount")
    parent = image_dir
    while not parent.exists():
        parent = parent.parent
    result = json.loads(command(
        "findmnt", "--json", "--target", parent,
        "--output", "TARGET,SOURCE,FSTYPE,MAJ:MIN,FSROOT,OPTIONS,UUID",
    ))["filesystems"]
    require(len(result) == 1, "Expected one mounted filesystem for the image directory")
    mount = result[0]
    require(mount["target"] == str(target) and mount.get("uuid")
            and os.stat(target).st_dev != os.stat("/").st_dev,
            "Selected mount is missing, lacks a filesystem UUID, or uses the OS root filesystem")
    require("rw" in mount["options"].split(",") and not os.statvfs(parent).f_flag & os.ST_RDONLY,
            "Selected image volume is read-only")
    require(os.access(parent, os.W_OK | os.X_OK, effective_ids=True),
            "Operator cannot write/traverse the selected image volume")
    return mount


def available_bytes(image_dir):
    parent = image_dir
    while not parent.exists():
        parent = parent.parent
    space = os.statvfs(parent)
    return space.f_bavail * space.f_frsize


def doctor_proof(state, run_id, image_dir, mount):
    require(isinstance(run_id, str) and RUN_ID.fullmatch(run_id), "Invalid doctor operation ID")
    run = state / "operations" / run_id
    private(run, directory=True)
    record = read_json(run / "record.json")
    require(record.get("id") == run_id and record.get("operation") == "doctor-storage-probe"
            and record.get("status") == "verified" and record.get("command_exit") == 0,
            f"{run_id} is not a successful verified doctor operation")
    private(run / "storage-probe", directory=True)
    report_path = run / "storage-probe/report.json"
    data = read_bytes(report_path)
    report = json.loads(data)
    require(isinstance(report, dict), "Expected a doctor report object")
    require(report.get("operation_id") == run_id and report.get("status") == "passed"
            and report.get("worktree") == "" and re.fullmatch(r"[0-9a-f]{40}", report.get("revision", ""))
            and "interruption_or_setup_error" not in report,
            "Doctor evidence is incomplete, interrupted, or from an uncommitted candidate")
    require(report.get("operator_uid") == os.geteuid() and report.get("operator_gid") == os.getegid(),
            "Doctor did not test the current operator identity")
    token = report.get("token", "")
    require(re.fullmatch(r"[0-9a-f]{32}", token)
            and report.get("image") == str(image_dir / f".probe-{token}/disk.qcow2")
            and report.get("expected_mount") == {key: mount[key] for key in MOUNT_FIELDS},
            "Doctor did not accept this exact image directory and current mount identity/options")
    checks = report.get("checks", {})
    require(isinstance(checks, dict) and all(isinstance(checks.get(name), dict)
            and checks[name].get("status") == "passed" for name in PROBE_CHECKS),
            "Doctor lacks a required passing storage check")
    boots = checks["cold-boots"].get("observation", [])
    require(len(boots) == 2 and len(set(boots)) == 2
            and all(re.fullmatch(r"[0-9a-f-]{36}", boot) for boot in boots),
            "Doctor lacks two distinct guest cold boots")
    domains = report.get("domains", [])
    require(isinstance(domains, list) and all(isinstance(item, dict) for item in domains),
            "Expected doctor domain evidence")
    guests = [item for item in domains if item.get("purpose") in ("write", "verify")]
    require(len(guests) == 2 and {item["purpose"] for item in guests} == {"write", "verify"}
            and all(item.get("runtime", {}).get("type") == "kvm"
                    and item.get("process", {}).get("pid", 0) > 0
                    and item.get("shutdown_event") == {"guest": True, "reason": "guest-shutdown"}
                    for item in guests),
            "Doctor lacks its actual libvirt guest/process/shutdown evidence")
    require(domains and all(item.get("absent_after_cleanup") is True for item in domains)
            and report.get("resources") and all(item.get("removed") is True for item in report["resources"]),
            "Doctor did not remove all of its disposable resources")
    for phase in ("before", "after"):
        observed = checks[f"private-modes-{phase}"]["observation"]
        require(observed["directory"]["mode"] == 0o700 and observed["disk"]["mode"] == 0o600
                and all(observed[kind]["uid"] == os.geteuid() for kind in ("directory", "disk")),
                "Doctor did not observe private operator-owned storage")
    try:
        capabilities = ET.fromstring(command("virsh", "--readonly", "--connect", "qemu:///system", "capabilities"))
    except ET.ParseError as error:
        raise RuntimeError("Cannot read the current libvirt security identity") from error
    label = capabilities.findtext("./host/secmodel[model='dac']/baselabel[@type='kvm']", "")
    require(re.fullmatch(r"\+?[0-9]+:\+?[0-9]+", label) is not None,
            "Current libvirt does not advertise an explicit KVM DAC identity")
    qemu_uid, qemu_gid = (int(value) for value in label.split(":"))
    require(all(item["process"].get("uid") == [str(qemu_uid)] * 4
                and item["process"].get("gid") == [str(qemu_gid)] * 4 for item in guests),
            "Current libvirt QEMU identity differs from the accepted guest proof; repeat doctor")
    return dict(operation_id=run_id, revision=report["revision"], report=str(report_path),
                sha256=hashlib.sha256(data).hexdigest(), qemu_dac=dict(uid=qemu_uid, gid=qemu_gid))


def select_proof(state, image_dir, mount, requested=None, pinned=None):
    if pinned:
        require(requested in (None, pinned["operation_id"]),
                "Existing inventory pins another doctor proof; do not silently replace it")
        proof = doctor_proof(state, pinned["operation_id"], image_dir, mount)
        require(proof == pinned, "Pinned doctor evidence changed; preserve state and reconcile")
        return proof
    if requested:
        return doctor_proof(state, requested, image_dir, mount)
    current = read_bytes(state / "operations/current").decode().strip()
    try:
        return doctor_proof(state, current, image_dir, mount)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        pass
    matches = []
    for run in sorted((state / "operations").glob("run-*")):
        try:
            matches.append(doctor_proof(state, run.name, image_dir, mount))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            continue
    require(len(matches) == 1,
            f"Found {len(matches)} matching accepted doctor proofs; run doctor for this site "
            "or select an existing verified proof with --doctor-run RUN_ID")
    return matches[0]


def standalone_header(descriptor, logical_bytes):
    # Inspect before QEMU can follow a backing file or external data-file extension.
    header = os.pread(descriptor, 104, 0)
    number = lambda start, end: int.from_bytes(header[start:end], "big")
    version = number(4, 8)
    require(len(header) >= (104 if version == 3 else 72) and header[:4] == b"QFI\xfb"
            and version in (2, 3) and number(8, 16) == 0 and number(16, 20) == 0
            and number(24, 32) == logical_bytes and number(32, 36) == 0
            and (version == 2 or not number(72, 80) & (1 << 2)),
            "Expected a standalone, unencrypted qcow2 of the recorded logical size; "
            "backing chains and external data files are forbidden")


def inspect_image(disk, fresh=False):
    path = Path(disk["path"])
    same_identity(path, disk["file_identity"])
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        before = os.fstat(descriptor)
        require(identity(before) == disk["file_identity"] and before.st_nlink == 1,
                f"Image identity changed while opening {path}")
        standalone_header(descriptor, disk["logical_bytes"])
        name = f"/proc/self/fd/{descriptor}"
        info = json.loads(command("qemu-img", "info", "-f", "qcow2", "--output=json", name,
                                  descriptors=(descriptor,)))
        require(info["format"] == "qcow2" and info["virtual-size"] == disk["logical_bytes"]
                and not info.get("backing-filename") and not info.get("full-backing-filename"),
                f"Unexpected image format, capacity or backing file at {path}")
        checked = json.loads(command("qemu-img", "check", "-f", "qcow2", "--output=json", name,
                                     descriptors=(descriptor,)))
        require(not any(checked.get(key, 0) for key in ("check-errors", "corruptions", "leaks")),
                f"qcow2 consistency check failed at {path}; no repair was attempted")
        if fresh:
            extents = json.loads(command("qemu-img", "map", "-f", "qcow2", "--output=json", name,
                                         descriptors=(descriptor,)))
            position = 0
            for extent in extents:
                require(extent["start"] == position and extent.get("zero") is True
                        and extent.get("data") is False and extent.get("depth") == 0,
                        f"Incomplete creation contains unexpected guest data at {path}; preserve and reconcile")
                position += extent["length"]
            require(position == disk["logical_bytes"] and 0 < before.st_blocks * 512 < position,
                    "Fresh image did not prove zero guest data and sparse physical allocation")
        after = os.fstat(descriptor)
        require((before.st_size, before.st_mtime_ns, before.st_blocks) ==
                (after.st_size, after.st_mtime_ns, after.st_blocks),
                f"Image changed during offline inspection: {path}")
        same_identity(path, disk["file_identity"])
        return dict(allocated_bytes=after.st_blocks * 512, file_bytes=after.st_size,
                    qemu_actual_bytes=info["actual-size"], logical_bytes=info["virtual-size"],
                    consistency="passed", creation_zero_check="passed" if fresh else "not-required-for-reuse")
    finally:
        os.close(descriptor)
