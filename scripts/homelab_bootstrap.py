"""Workstation composition of builder installation and the owned disk-only handoff."""

import os
from pathlib import Path
import time
import uuid

from homelab_disk_state import require
from homelab_disk_storage import GIB, inspect_image
from homelab_domain import domain_xml, stop_gracefully, verify_domain
from homelab_fd import observe_descriptor_disk, start_from_descriptor
from homelab_install import (
    build_artifacts, descriptor_for, install_first, observe_completed_installation, observe_os,
    original_installation_evidence, permanent_hosts, validate_installation,
)
from homelab_installer_ssh import ssh_options, ssh_result, ssh_run


def require_up_state(record, *, installers_only, recover_started=False):
    guests = record["guests"].values()
    if installers_only:
        require(all(guest["mode"] == "installer" and guest.get("installation") is None for guest in guests),
                "--installers-only cannot run after an installation intent exists")
    require(all((guest.get("installation") or {}).get("phase") != "started"
                or (recover_started and not installers_only and role == "builder")
                for role, guest in record["guests"].items()),
            "Installation was started but not proven complete; inspect remote work/disk and reconcile. No formatting retry.")


def resource_observation(inventory, site, *, starting_mib=0):
    allocated = 0
    for disk in inventory["disks"]:
        with site.image(disk) as descriptor:
            allocated += os.fstat(descriptor).st_blocks * 512
    growth = max(0, sum(disk["logical_bytes"] for disk in inventory["disks"]) - allocated)
    policy = inventory["policy"]
    required = growth + sum(policy[name] for name in ("second_release_bytes", "app_replacement_bytes", "margin_bytes"))
    available = site.available_bytes()
    memory = {line.split(":", 1)[0]: int(line.split()[1]) * 1024
              for line in Path("/proc/meminfo").read_text().splitlines() if len(line.split()) >= 2}
    stores = {}
    for path in ("/", "/nix/store"):
        space = os.statvfs(path)
        stores[path] = space.f_bavail * space.f_frsize
    require(available >= required, "Image volume no longer has the recorded growth and recovery headroom")
    require(memory["MemAvailable"] >= starting_mib * 1024**2 + 2 * GIB,
            "Insufficient available memory for this guest and operator headroom")
    require(stores["/"] >= GIB and stores["/nix/store"] >= 4 * GIB, "Insufficient native filesystem/store headroom")
    return dict(image_available_bytes=available, image_allocated_bytes=allocated, image_required_bytes=required,
                memory_available_bytes=memory["MemAvailable"], starting_mib=starting_mib, native_available_bytes=stores)


def bootstrap_builder(state, record, disk, observed, manifest, key, hosts, revision, operation,
                      report_dir, save, report, save_report):
    guest = record["guests"]["builder"]
    require(guest.get("installation") is None and guest["mode"] == "installer",
            "An existing installation intent cannot be formatted again")
    descriptor = descriptor_for(record, "builder", disk, observed)
    artifacts = build_artifacts(state, "builder", descriptor, revision, report_dir)
    intent = dict(phase="started", descriptor=descriptor, artifacts=artifacts, revision=revision,
                  operation_id=operation, marker=uuid.uuid4().hex)

    def begin():
        require(guest.get("installation") is None, "Installation intent appeared before formatting")
        guest["installation"] = intent
        save()
        report["installation"] = dict(phase="started", revision=revision, artifacts=artifacts)
        save_report()

    keys = state / "enrollment/lab/keys"
    mounted = install_first(
        descriptor=descriptor, artifacts=artifacts, revision=revision, manifest=manifest,
        key=key, credential="operator", known_hosts=hosts,
        sources=dict(host=keys / "builder_ssh_host_ed25519_key", age=keys / "builder.age"),
        gateway=record["configuration"]["network"]["gateway"], report_dir=report_dir, begin=begin,
    )
    intent.update(phase="verified", mounted=mounted)
    save()  # Successful installer exit AND mounted identity verification precede handoff.
    report["installation"].update(phase="verified", mounted=mounted)
    save_report()


def recover_mounted_builder(state, record, disk, domain, site, dac, manifest, key, save, report, save_report):
    """Promote only a proven completed original install; no installer/start path."""
    guest = record["guests"]["builder"]
    require(domain is not None and domain.isActive() and domain.state(0)[0] in (1, 2),
            "Mounted recovery requires the still-running original installer; preserve the started intent")
    require(verify_domain(domain, record, "builder", disk, dac) == "installer",
            "Mounted recovery requires the exact original installer domain")
    evidence = original_installation_evidence(state, record, disk)
    with site.image(disk) as descriptor:
        site.check_image(disk, descriptor)
        require(observe_descriptor_disk(domain, disk) == evidence["live_disk"],
                "Mounted recovery live descriptor differs from the original installation")
        mounted = observe_completed_installation(record, disk, manifest, key, evidence)
        verify_domain(domain, record, "builder", disk, dac)
        require(domain.isActive() and domain.state(0)[0] in (1, 2)
                and observe_descriptor_disk(domain, disk) == evidence["live_disk"],
                "Original installer domain or live descriptor changed during mounted verification")
        site.check_image(disk, descriptor)
        site.recheck()
    intent = guest["installation"]
    verified = {**intent, "phase": "verified", "mounted": mounted}
    validate_installation({**guest, "installation": verified}, "builder", disk, record)
    intent.update(verified)
    save()  # No state promotion or domain mutation precedes the complete proof.
    report.update(installation=dict(phase="verified", revision=intent["revision"], artifacts=intent["artifacts"],
                                    mounted=mounted, recovered_from=evidence["operation_id"],
                                    original_report=evidence["report"]))
    save_report()


def handoff_installed(conn, domain, record, role, disk, dac, save):
    """Complete only a proven installation; reusable by a later app orchestrator.

    A durable handoff phase covers the non-atomic boundary between record.json
    and libvirt's inactive definition. Neither a started intent nor a mismatched
    domain may enter this function. No public lifecycle command is nested.
    """
    guest = record["guests"][role]
    validate_installation(guest, role, disk, record)
    installation = guest.get("installation", {})
    require(installation.get("phase") in ("verified", "handoff", "booted"),
            "Installation is incomplete or ambiguous; formatting will not be retried")
    profile = verify_domain(domain, record, role, disk, dac)
    if profile == "installer":
        stop_gracefully(domain, lambda: verify_domain(domain, record, role, disk, dac))
        installation["phase"] = "handoff"
        save()
        require(not domain.isActive(), "Disk-only definition requires an inactive owned domain")
        verify_domain(domain, record, role, disk, dac)
        domain = conn.defineXML(domain_xml(record, role, disk, dac, mode="installed"))
        require(domain is not None, "Disk-only domain definition failed; handoff remains pending")
        require(verify_domain(domain, record, role, disk, dac) == "installed", "Disk-only profile was not observed")
    guest["mode"] = "installed"
    save()
    return domain


def start_installed(domain, record, role, disk, site, dac, *, backup_disk=None):
    require(record["guests"][role]["mode"] == "installed", "Installed startup requires completed domain handoff")
    verify_domain(domain, record, role, disk, dac)
    attachment = record.get("backup_volume") if role == "builder" else None
    require((attachment is None) == (backup_disk is None), "Builder backup volume must match startup intent")
    if not domain.isActive():
        with site.image(disk, writable=True) as descriptor:
            inspect_image(disk, descriptor, fresh=False)
            if attachment is None:
                start_from_descriptor(domain, record["guests"][role], disk, descriptor,
                                      lambda: site.check_image(disk, descriptor))
            else:
                with site.image(backup_disk, writable=True) as backup_fd:
                    inspect_image(backup_disk, backup_fd, fresh=False)

                    def recheck():
                        site.check_image(disk, descriptor)
                        site.check_image(backup_disk, backup_fd)

                    start_from_descriptor(domain, record["guests"][role], disk, descriptor, recheck,
                                          backup=(attachment, backup_disk, backup_fd))
    require(domain.state(0)[0] in (1, 2), "Installed guest is paused/crashed; preserve it for reconciliation")
    verify_domain(domain, record, role, disk, dac)
    if backup_disk is None:
        return observe_descriptor_disk(domain, disk)
    return observe_descriptor_disk(domain, disk, backup_disk)


def marker_script(value, *, create):
    require(len(value) == 32 and all(char in "0123456789abcdef" for char in value), "Invalid bootstrap marker")
    # Source is sent through stdin; argv contains no secret material.
    return ("import os, pathlib, stat\n"
            "p = pathlib.Path('/var/lib/homelab/bootstrap-marker')\n"
            "parent = p.parent.lstat()\n"
            "assert stat.S_ISDIR(parent.st_mode) and parent.st_uid == parent.st_gid == 0 and stat.S_IMODE(parent.st_mode) == 0o755\n"
            "expected = " + repr((value + "\n").encode()) + "\n"
            + ("try:\n f = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)\n"
               "except FileExistsError:\n pass\nelse:\n"
               " with os.fdopen(f, 'wb') as stream:\n  stream.write(expected)\n  stream.flush()\n  os.fsync(stream.fileno())\n"
               if create else "")
            + "s = p.lstat()\n"
            "assert stat.S_ISREG(s.st_mode) and stat.S_IMODE(s.st_mode) == 0o600 and s.st_uid == s.st_gid == 0 and s.st_nlink == 1\n"
            "f = os.open(p, os.O_RDONLY | os.O_NOFOLLOW)\n"
            "with os.fdopen(f, 'rb') as stream:\n assert stream.read(1024) == expected\n"
            "print('persistent-marker-verified')\n").encode()


def verify_installed(state, record, role, manifest, key, save, *, ssh_users=None):
    guest = record["guests"][role]
    installation = guest["installation"]
    initial = installation["phase"] != "booted"
    hostname = record["configuration"]["guests"][role]["hostname"]
    hosts = permanent_hosts(state / "lab/installed-trust", role, manifest,
                            record["configuration"]["guests"][role]["ipv4"])
    options = ssh_options(hosts, key)
    ssh_policy = {}
    if ssh_users is not None:
        ssh_policy["ssh_users"] = ssh_users
    elif role == "app":
        ssh_policy["builder_ipv4"] = record["configuration"]["guests"]["builder"]["ipv4"]
    deadline = time.monotonic() + 240
    while True:
        try:
            result = observe_os(options, hostname, installation["descriptor"], manifest,
                                record["configuration"]["network"]["gateway"],
                                artifacts=installation["artifacts"] if initial else None,
                                revision=installation["revision"] if initial else None,
                                **ssh_policy,
                                **({"backup_disk": record["backup_volume"]}
                                   if role == "builder" and record.get("backup_volume") else {}))
            break
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)
    denied = ssh_result(options, hostname, "true", user="root", timeout=30)
    require(denied.returncode == 255 and b"Permission denied" in denied.stderr,
            "Installed host did not demonstrate direct root SSH rejection")
    if role == "builder":
        output = ssh_run(options, hostname, "sudo -n /run/current-system/sw/bin/python3 -I -", user="operator",
                         input_data=marker_script(installation["marker"], create=initial))
        require(output.strip() == "persistent-marker-verified", "Builder persistent marker differs")
        result["persistent_marker_verified"] = True
    installation.update(phase="booted", last_observation=result)
    save()
    return result
