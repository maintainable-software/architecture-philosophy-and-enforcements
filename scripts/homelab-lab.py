"""Journaled builder bootstrap and owned persistent/blank-installer lifecycle."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import uuid
import xml.etree.ElementTree as ET

try:
    import libvirt
except ImportError:
    raise SystemExit("Lab lifecycle needs libvirt-python. Re-enter this candidate's nix develop shell.") from None

from homelab_disk_inventory import inspect_configuration, load_inventory
from homelab_bootstrap import (
    bootstrap_builder, handoff_installed, recover_mounted_builder, require_up_state, resource_observation,
    start_installed, verify_installed,
)
from homelab_disk_state import (
    REPO, journal_ready, operation_context, read_lock, require, state_directory, write_json,
)
from homelab_disk_storage import inspect_image
from homelab_domain import domain_xml, lookup_domain, stop_gracefully, verify_domain
from homelab_enrollment_store import native_private_site
from homelab_fd import connection, observe_descriptor_disk, start_from_descriptor
from homelab_fd_smoke import fd_smoke, retire_failed_smoke
from homelab_installer_console import console_identity, verify_identity
from homelab_installer_ssh import trust_boot, verify_installer_ssh
from homelab_lab_assets import ensure_nvram, retain_assets
from homelab_lab_state import (
    checkout, configuration, enrollment, load_lab, new_lab, now, save_lab, validate_lab, write_observation,
)
from homelab_network import ensure_network, lookup_network, verify_workstation_dns


COMMAND_GUIDE = """
Run inside the pinned nix develop shell (Python now includes libvirt-python):
  just lab-fd-smoke                  tiny disposable descriptor-only proof
  just lab-up                        install/resume builder; preserve blank app
  just lab-up --installers-only      boot/verify both temporary installers
  just lab-status                    read-only ownership/runtime observation
  just lab-down                      graceful ACPI shutdown, preserving state
Direct entry: bash scripts/homelab-lab.sh ACTION [OPTIONS]
Retire a reconciled disposable definition after inspecting its evidence:
  bash scripts/homelab-lab.sh fd-smoke-retire --from-run RUN_ID \\
    --expect-uuid UUID --confirmed-xml /absolute/private/evidence/domain.xml
For an explicitly confirmed paused/prelaunch fixture, also provide:
    --paused-prelaunch --confirmed-live-xml /absolute/private/evidence/live.xml \\
    --confirmed-proof /absolute/private/evidence/reconciliation.json

Flagless up bootstraps the builder from the exact clean committed revision,
through console-pinned SSH and the one-time guarded disko executable. Its
permanent host/age identities pass through private tmpfs after strict SSH checks.
Successful installation is inspected before graceful shutdown and an inactive
disk-only definition change; installed SSH uses the enrolled operator account.
The app remains a blank installer. --installers-only is allowed only before
either role has an installation intent. M6 backup-volume changes use the separate
journaled volume command.
The actual nested KVM test is a separate acceptance step on the installed builder.

The source inventory is infra/lab/installers.json. Private network/domain UUIDs,
MACs, creation intent, assets, tiny native-filesystem VARS and per-boot installer
known_hosts live under nixos-homelab/lab in XDG_STATE_HOME (default ~/.local/state).
Enrolled installed-host trust is separate. Disk ownership stays in disks/inventory.json.
Media/firmware are resolved from this committed flake and retained by explicit
GC roots under lab/gcroots; nix build may need substitutes/build time on first use.
The initial up composes the existing journaled allocator if disks are absent;
running just disks ensure separately is not a bootstrap prerequisite.

Every blank-installer cold start checks the exact standalone sparse root for
zero guest data. Installed roots receive offline image-integrity checks only
while inactive. Each start associates its checked O_RDWR descriptor on that SAME libvirt
connection. XML uses an absent descriptive filename, never the disk path.
Existing active domains use exact live XML/QMP/SSH observations; offline disk
inspection is never forced through QEMU locks. Do not run disks ensure/validate
blindly while either guest is active. Only the recorded network/bridge is exempt
from subnet conflicts. Libvirt registers lab.test with systemd-resolved; no host
resolver, permissions, service or firewall configuration is edited by this CLI.

fd-smoke owns a 16 MiB sparse synthetic image under its private operation run,
not an enrolled root. It tests missing-group refusal on two fresh connections,
paused startup through the production bridge, /dev/fdset and live file-node
observations and a QEMU marker write on each cold boot (zero -> 0x5A -> 0xA5).
After flush/quit, qemu-img decodes exactly 4096 bytes through the original held
image FD into a private capture FD; Python checks the new pattern and rejects
the previous and wrong patterns. Empty HMP output never counts as content proof.
No guest instruction executes and no enrolled image receives a marker write.
Successful cleanup uses QMP quit for the paused disposable process, undefines only
its exact owned UUID, and removes only its owned image. This is not guest ACPI
evidence. The proof and failure resources stay beneath operations/RUN_ID/.
Its normal entry is supervised by a 240-second timeout (then a five-second kill
grace); timeout retains recorded resources for reconciliation.

fd-smoke-retire accepts only an earlier lab-fd-smoke run reconciled incomplete,
one recorded fixture without completed proof boots, its confirmed UUID and a
private XML snapshot under that run or operator reports. It requires the exact
inactive owned domain XML, no name/UUID collision, and the same image inode. It
refuses every active domain by default. Explicit --paused-prelaunch additionally
requires separate exact inactive/live XML captures and --confirmed-proof naming
the reconciled fixture, paused/user state, QMP prelaunch status, descriptor graph
and image inode. It journals freshly matching evidence before QMP quit, rechecks
shutoff state and the original inactive XML before undefining, and never writes
a marker during recovery. It never starts a guest or removes an image. The
original synthetic image, record and failure evidence remain in place; a new
journaled run retains the retirement proof. A mismatch refuses before mutation.
It is not a smoke pass.

up/down/fd-smoke/fd-smoke-retire acquire homelab-operation.sh once. Any failure retains partial
owned state and writes bounded private evidence in that run. Before retry:
  bash scripts/homelab-operation.sh status
  just lab-status
Inspect that run's report, actual domain/network state and private record. Keep
the operation open while the outcome is uncertain. After establishing a stable
state, use homelab-operation.sh reconcile RUN_ID incomplete OBSERVATION, then
repeat the intended command. A console held by another user is never seized.
An install-started record never retries formatting. After its original journal
has been reconciled incomplete, ordinary up may prove the already completed
mounted builder using its original release, installer boot, consumed guard
intent, quiescent disk and exact domain/descriptor. Any missing proof refuses
without changing the guest or installation intent. No path resets it or reruns
disko. A verified installation or pending disk-only handoff
resumes through exact definition checks. Routine installed up verifies the
current enrolled role/system and persistent marker, not its original generation.
down never force-stops a paused/hung guest, removes definitions or deletes disks,
NVRAM, identities or GC roots. It leaves the owned NAT network active for repeat.
An absent/ambiguous record or foreign same-name resource is retained and refused.
"""


def disk_arguments(doctor_run=None):
    return SimpleNamespace(image_dir=None, image_mount=None, doctor_run=doctor_run,
                           backup_gib=None, second_release_gib=None, margin_gib=None)


def ensure_initial_disks(state, config, record, conn, doctor_run):
    inventory = load_inventory(state)
    if inventory is not None and all(disk["phase"] == "ready" for disk in inventory["disks"]):
        return
    # The allocator inspects every image offline. Never compose it across an
    # active/ambiguous partial lab; leave that state for explicit reconciliation.
    names = {guest["name"] for guest in config["guests"].values()}
    for domain in conn.listAllDomains(0):
        require(domain.name() not in names,
                "Incomplete disk allocation coexists with a lab-named domain; inspect before running the offline allocator")
    require(record is None, "Existing lab has incomplete disk inventory; preserve and reconcile")
    args = ["python3", "-B", str(REPO / "scripts/homelab-disks.py"), "ensure"]
    if doctor_run:
        args.extend(("--doctor-run", doctor_run))
    result = subprocess.run(args, stdin=subprocess.DEVNULL, pass_fds=(9,), timeout=300)
    require(result.returncode == 0, "The journaled initial disk allocation failed")


def observe_domains(conn, record, inventory):
    observations = {}
    disks = {disk["role"]: disk for disk in inventory["disks"]}
    dac = inventory["doctor_proof"]["qemu_dac"]
    for role, guest in record["guests"].items():
        domain = lookup_domain(conn, record, role, disks[role], dac)
        observed = dict(uuid=guest["uuid"], mode=guest["mode"],
                        installation_phase=(guest.get("installation") or {}).get("phase"),
                        defined=domain is not None, active=bool(domain and domain.isActive()))
        if domain is not None:
            observed["state"] = domain.state(0)
            if domain.isActive():
                backup = disks["backup"] if role == "builder" and record.get("backup_volume") else None
                observed["disk"] = observe_descriptor_disk(domain, disks[role], backup)
        observations[role] = observed
    return observations


def status(state, args):
    record = load_lab(state)
    if record is None:
        print(json.dumps(dict(status="unrecorded", message="No lifecycle record; this does not assert resource absence.")))
        return
    manifest, _ = enrollment(state)
    with inspect_configuration(disk_arguments(args.doctor_run), state) as (inventory, site, _, _), connection() as conn:
        require(inventory is not None, "Lab record exists without its disk inventory")
        validate_lab(record, configuration(), manifest, inventory, state)
        network = lookup_network(conn, record)
        network_observed = dict(uuid=record["network"]["uuid"], defined=network is not None,
                                active=bool(network and network.isActive()))
        observations = observe_domains(conn, record, inventory)
        site.recheck()
    print(json.dumps(dict(status="observed", lab_id=record["lab_id"], domains=observations,
                          network=network_observed), indent=2))


def lab_up(state, args, operation, revision, report, save_report, report_dir):
    config = configuration()
    manifest, key = enrollment(state)
    record = load_lab(state)
    with connection() as conn:
        ensure_initial_disks(state, config, record, conn, args.doctor_run)
        with inspect_configuration(disk_arguments(args.doctor_run), state) as (inventory, site, _, _):
            require(inventory is not None, "Disk allocation did not create its authoritative inventory")
            if record is None:
                capabilities = ET.fromstring(conn.getCapabilities())
                emulator = capabilities.findtext("./guest/arch[@name='x86_64']/emulator")
                require(emulator and Path(emulator).is_absolute() and Path(emulator).resolve().is_relative_to("/nix/store"),
                        "Expected a store-owned x86_64 QEMU emulator")
                record = new_lab(config, manifest, inventory, state, operation, revision, str(Path(emulator).resolve()))
            validate_lab(record, config, manifest, inventory, state)
            require_up_state(record, installers_only=args.installers_only, recover_started=True)
            save = lambda: save_lab(state, record, operation)
            disks = {disk["role"]: disk for disk in inventory["disks"]}
            dac = inventory["doctor_proof"]["qemu_dac"]
            # Inspect all existing owned definitions before changing either guest.
            domains = {role: lookup_domain(conn, record, role, disks[role], dac) for role in record["guests"]}
            if (record["guests"]["builder"].get("installation") or {}).get("phase") == "started":
                network = lookup_network(conn, record)
                require(network is not None and network.isActive(), "Mounted recovery requires the original active network")
                report.update(lab_id=record["lab_id"], network_uuid=network.UUIDString(), guests={"builder": {}})
                recover_mounted_builder(state, record, disks["builder"], domains["builder"], site, dac,
                                        manifest, key, save, report["guests"]["builder"], save_report)
            retain_assets(state, record, save)
            network = ensure_network(conn, record)
            report.update(lab_id=record["lab_id"], network_uuid=network.UUIDString())
            report.setdefault("guests", {})
            save_report()
            for role in ("builder", "app"):
                guest = record["guests"][role]
                disk = disks[role]
                ensure_nvram(guest, record, save)
                domain = domains[role]
                if domain is None:
                    # Durable UUID/metadata/disk intent and VARS identity already exist.
                    domain = conn.defineXML(domain_xml(record, role, disk, dac))
                    require(domain is not None, "Failed to define the recorded installer domain")
                verify_domain(domain, record, role, disk, dac)
                report["guests"].setdefault(role, {}).update(uuid=guest["uuid"])
                if guest.get("installation") is not None:
                    domain = handoff_installed(conn, domain, record, role, disk, dac, save)
                    report["guests"][role]["resources"] = resource_observation(
                        inventory, site, starting_mib=0 if domain.isActive() else config["guests"][role]["memory_mib"])
                    backup = disks["backup"] if role == "builder" and record.get("backup_volume") else None
                    report["guests"][role]["live_disk"] = start_installed(domain, record, role, disk, site, dac,
                                                                         backup_disk=backup)
                    report["guests"][role]["installed"] = verify_installed(state, record, role, manifest, key, save)
                    save_report()
                    continue
                if not domain.isActive():
                    require(disk["phase"] == "ready", "Installer root allocation is incomplete")
                    report["guests"][role]["resources"] = resource_observation(
                        inventory, site, starting_mib=config["guests"][role]["memory_mib"])
                    with site.image(disk, writable=True) as descriptor:
                        blank = inspect_image(disk, descriptor, fresh=True)
                        report["guests"][role]["blank_before_start"] = blank
                        save_report()
                        start_from_descriptor(domain, guest, disk, descriptor,
                                              lambda: site.check_image(disk, descriptor))
                else:
                    require(domain.state(0)[0] in (1, 2), "Owned installer is paused/crashed; preserve and reconcile")
                    report["guests"][role]["reused_active"] = True
                verify_domain(domain, record, role, disk, dac)
                report["guests"][role]["live_disk"] = observe_descriptor_disk(domain, disk)
                save_report()
                print(f"Verifying {role} installer through its trusted console and pinned SSH...", file=sys.stderr, flush=True)
                observed = console_identity(guest, report_dir / f"{role}-console-{uuid.uuid4().hex}.log")
                verify_identity(observed, record, role)
                hosts = trust_boot(state, record, role, observed, save)
                report["guests"][role]["ssh"] = verify_installer_ssh(record, role, disk, observed, manifest, key, hosts, report_dir)
                report["guests"][role]["console"] = observed
                verify_domain(domain, record, role, disk, dac)
                save_report()
                if role == "builder" and not args.installers_only:
                    report["guests"][role]["resources_before_install"] = resource_observation(inventory, site)
                    print("Building and installing the exact committed builder system...", file=sys.stderr, flush=True)
                    bootstrap_builder(state, record, disk, observed, manifest, key, hosts, revision, operation,
                                      report_dir, save, report["guests"][role], save_report)
                    domain = handoff_installed(conn, domain, record, role, disk, dac, save)
                    report["guests"][role]["live_disk"] = start_installed(domain, record, role, disk, site, dac)
                    report["guests"][role]["installed"] = verify_installed(state, record, role, manifest, key, save)
                    save_report()
            report["workstation_dns"] = verify_workstation_dns(record)
            site.recheck()
    return ("Both blank installers ready; builder installation and nested KVM proof are pending."
            if args.installers_only else "Installed builder and owned app state verified; nested KVM acceptance remains separate.")


def lab_down(state, args, operation, report, save_report):
    record = load_lab(state)
    require(record is not None, "No lab record exists; no domains were stopped")
    manifest, _ = enrollment(state)
    with inspect_configuration(disk_arguments(args.doctor_run), state) as (inventory, site, _, _), connection() as conn:
        require(inventory is not None, "Lab record is missing the authoritative disk inventory")
        validate_lab(record, configuration(), manifest, inventory, state)
        require_up_state(record, installers_only=False)  # Do not stop a possibly live interrupted disko job.
        lookup_network(conn, record)  # Verify any same-name/UUID resource; leave the NAT alive.
        disks = {disk["role"]: disk for disk in inventory["disks"]}
        dac = inventory["doctor_proof"]["qemu_dac"]
        # Inspect both before stopping either, so foreign/drifted objects block mutations.
        domains = {role: lookup_domain(conn, record, role, disks[role], dac) for role in record["guests"]}
        report["guests"] = {}
        for role in ("app", "builder"):
            domain = domains[role]
            observed = "not-defined" if domain is None else stop_gracefully(
                domain, lambda: verify_domain(domain, record, role, disks[role], dac))
            report["guests"][role] = dict(uuid=record["guests"][role]["uuid"], shutdown=observed)
            save_report()
        site.recheck()
        save_lab(state, record, operation)
    return "Owned lab guests are inactive; running guests stopped via ACPI; disks, definitions, NVRAM, trust and NAT retained."


def run_operation(state, args):
    operation, observation = operation_context(state)
    revision = checkout()
    native_private_site(state)
    report_path = observation.parent / f"lab-{args.action}-{uuid.uuid4().hex}.json"
    report = dict(operation_id=operation, revision=revision, action=args.action, status="started", started_at=now())
    save = lambda: write_json(report_path, report)
    save()
    try:
        if args.action == "fd-smoke":
            report["proof"] = fd_smoke(state, operation, observation.parent, revision)
            message = "Disposable descriptor-only startup passed twice; no enrolled disks opened."
        elif args.action == "fd-smoke-retire":
            report["proof"] = retire_failed_smoke(state, args.from_run, args.expect_uuid, args.confirmed_xml,
                                                  operation, observation.parent, paused_prelaunch=args.paused_prelaunch,
                                                  confirmed_live_xml=args.confirmed_live_xml, confirmed_proof=args.confirmed_proof)
            message = "Confirmed disposable definition retired; original synthetic image and evidence retained."
        elif args.action == "up":
            message = lab_up(state, args, operation, revision, report, save, observation.parent)
        else:
            message = lab_down(state, args, operation, report, save)
        report.update(status="verified", completed_at=now(), result=message)
        save()
        write_observation(observation, f"{message} Revision {revision}; evidence {report_path}.")
        print(json.dumps(dict(status="verified", result=message, evidence=str(report_path)), indent=2))
    except BaseException as error:
        report.update(status="needs-reconciliation", stopped_at=now(), error=type(error).__name__ + ": " + str(error)[:2048])
        save()
        print(f"Partial state retained. Private lifecycle report: {report_path}", file=sys.stderr)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=COMMAND_GUIDE,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("up", "down", "status", "fd-smoke", "fd-smoke-retire"))
    parser.add_argument("--installers-only", action="store_true", help="bounded blank installers only, before any installation intent")
    parser.add_argument("--doctor-run", help="select accepted storage proof for a first disk allocation")
    parser.add_argument("--from-run", help="original reconciled smoke run for fd-smoke-retire")
    parser.add_argument("--expect-uuid", help="confirmed disposable UUID for fd-smoke-retire")
    parser.add_argument("--confirmed-xml", type=Path, help="private confirmed inactive XML for fd-smoke-retire")
    parser.add_argument("--paused-prelaunch", action="store_true", help="explicitly retire only the proven paused/prelaunch disposable")
    parser.add_argument("--confirmed-live-xml", type=Path, help="separate private live XML for paused retirement")
    parser.add_argument("--confirmed-proof", type=Path, help="private reconciliation proof for paused retirement")
    args = parser.parse_args()
    require(not args.installers_only or args.action == "up", "--installers-only belongs to up")
    retirement = (args.from_run, args.expect_uuid, args.confirmed_xml)
    require(all(retirement) if args.action == "fd-smoke-retire" else not any(retirement),
            "fd-smoke-retire requires --from-run, --expect-uuid and --confirmed-xml; other actions do not accept them")
    paused_retirement = (args.paused_prelaunch, args.confirmed_live_xml, args.confirmed_proof)
    require(not any(paused_retirement) or (args.action == "fd-smoke-retire" and all(paused_retirement)),
            "--paused-prelaunch, --confirmed-live-xml and --confirmed-proof belong together to fd-smoke-retire")
    os.umask(0o077)
    state = state_directory()
    if args.action == "status":
        with read_lock(state):
            status(state, args)
        return 0
    if os.environ.get("HOMELAB_OPERATION_ID") or os.environ.get("HOMELAB_OBSERVATION_FILE"):
        run_operation(state, args)
        return 0
    with read_lock(state):
        journal_ready(state)
        revision = checkout()
        native_private_site(state)
    intent = f"Lab {args.action}; installers-only={args.installers_only}; revision {revision}; owned record {state / 'lab/record.json'}"
    if args.action == "fd-smoke-retire":
        intent += f"; original run {args.from_run}; confirmed disposable UUID {args.expect_uuid}; XML {args.confirmed_xml}"
        if args.paused_prelaunch:
            intent += f"; paused/prelaunch recovery; live XML {args.confirmed_live_xml}; reconciliation proof {args.confirmed_proof}"
    child = ["python3", "-B", str(Path(__file__).resolve()), *sys.argv[1:]]
    if args.action in ("fd-smoke", "fd-smoke-retire"):
        child = ["timeout", "--signal=TERM", "--kill-after=5s", "240s", *child]
    return subprocess.call(["bash", str(REPO / "scripts/homelab-operation.sh"), "run", "lab-" + args.action,
                            intent, *child], stdin=subprocess.DEVNULL)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, libvirt.libvirtError, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        print(f"Lab lifecycle refused: {error}", file=sys.stderr)
        raise SystemExit(1)
