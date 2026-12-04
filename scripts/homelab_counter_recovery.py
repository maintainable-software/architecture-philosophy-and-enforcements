"""Rehearse counter disk loss using a named scheduled backup and the independent workstation kit."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys

import homelab_counter_artifact as artifacts
import homelab_counter_guest as workload
import homelab_counter_recovery_disk as disks
import homelab_counter_recovery_guest as recovery_guest
import homelab_counter_vm as machines
from homelab_counter_backup import TIMER, UNIT, load_snapshot, systemctl
from homelab_counter_release import CounterRelease, booted, digest, directory, disk
from homelab_disk_state import RUN_ID, operation_context, read_json, require, state_directory, write_json
from homelab_release import target_lock


TARGET = disks.TARGET


def check_seed(snapshot, seed, accepted):
    artifact = accepted["artifact"]
    require(artifact["schema"] == 1 and artifact["revision"] == seed["revision"] == snapshot["revision"]
            and artifact["system"] == snapshot["system"] and artifact["fixture"] == snapshot["package"],
            "Snapshot or independent seed record belongs to a different release")
    require(disk(accepted["identity"]) == disk(seed["identity"]) == snapshot["disk"]
            and seed["boot_id"] == snapshot["boot_id"], "Snapshot belongs to a different boot or disk")
    data = seed["database"]
    jobs = data["jobs"]
    require(data == snapshot["database"] and data["schema"] == 1 and data["counts"] == [2, 1]
            and len(jobs) == 2 and jobs[0][0] < jobs[1][0] and [done for _, done in jobs] == [1, 0],
            "Scheduled snapshot must contain exactly the independently recorded completed and pending IDs")


def verify_backup_receipt(lab, snapshot):
    operation = snapshot["operation"]
    require(RUN_ID.fullmatch(operation), "Invalid backup journal ID")
    record = read_json(lab / "operations" / operation / "record.json")
    require(record["id"] == operation and record["operation"] == UNIT and record["status"] == "verified"
            and record["command_exit"] == 0 and json.loads(record["observation"]) == snapshot,
            "Missing verified calendar backup journal receipt")


def timer_held():
    for unit in (TIMER, UNIT + ".service"):
        state = systemctl("show", "-P", "ActiveState", unit, stdout=subprocess.PIPE).stdout.strip()
        require(state == "inactive", f"Disable the backup schedule before restoring; {unit} is {state}")


def elapsed(start, end):
    seconds = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
    require(seconds >= 0, "Recovery timestamps are out of order")
    return seconds


class Recovery:
    def __init__(self, lab, operation, snapshot_id):
        self.lab = lab
        self.operation = operation
        self.snapshot, self.payload = load_snapshot(lab, snapshot_id)
        verify_backup_receipt(lab, self.snapshot)
        self.root = lab / TARGET
        self.controller = CounterRelease(self.root, artifacts, machines, workload, TARGET)
        self.state = self.controller.state()
        self.report = directory(directory(self.root / "recoveries") / snapshot_id)
        self.progress = self.report / "progress.json"
        self.data = read_json(self.progress) if self.progress.exists() else {}
        self.source = self.controller.persistent
        self.archive = self.report / "original"

    def record(self, **fields):
        self.data.update(fields)
        write_json(self.progress, self.data)

    def verify_source(self, guest):
        live = machines.identity(guest)
        require(disk(live) == self.snapshot["disk"] and live["boot_id"] == self.snapshot["boot_id"]
                and live["revision"] == self.snapshot["revision"] and booted(live, self.snapshot["system"]),
                "The source VM differs from the accepted disk or boot in the backup")
        return live

    def begin(self, artifact):
        accepted = self.state["accepted"]
        seed = read_json(self.root / "drill-seed.json")
        check_seed(self.snapshot, seed, accepted)
        self.controller.verify_artifact(artifact)
        hold = {"reason": "Restoring counter after disk loss", "snapshot_id": self.snapshot["snapshot_id"]}
        require(self.state["pending"] is None and self.state["hold"] in (None, hold), "Another operation holds the target")
        if not self.data:
            guest = machines.connect(self.source, self.operation, target=TARGET)
            self.verify_source(guest)
            workload.observe(guest, artifact, 1, expected_jobs=seed["database"]["jobs"], worker_held=True)
            kit = disks.preserve_enrollment(self.source, self.lab / "recovery" / TARGET, guest.owner)
            self.record(snapshot_id=self.snapshot["snapshot_id"], started=self.operation.name,
                        kit=str(kit), replacement_owner=disks.replacement_owner(guest.owner),
                        source_acceptance=self.state["history"][-1], phase="prepared")
        require(self.state["history"][-1] == self.data["source_acceptance"], "Original acceptance has changed")
        if self.state["hold"] is None:
            self.state["hold"] = hold
            write_json(self.controller.state_path, self.state)

    def detach(self, artifact, enrollment):
        if self.data["phase"] == "prepared":
            guest = machines.connect(self.source, self.operation, target=TARGET)
            self.verify_source(guest)
            if "outage_at" not in self.data:
                self.record(outage_at=disks.now())
            # Freeze source writes and recheck all acknowledged rows at outage.
            # Only the earlier scheduled payload is used for installation on the replacement.
            frozen = workload.snapshot(guest, artifact, self.snapshot["database"]["jobs"],
                                       self.operation / "source-at-outage.sqlite3")
            require(frozen["database"] == self.snapshot["database"], "Newer writes appeared after scheduled backup")
            self.record(phase="source-fenced", source_fenced=frozen)
        if self.data["phase"] == "source-fenced":
            disks.shutdown_and_archive(self.source, self.archive, enrollment, self.report,
                                       self.data["replacement_owner"])
            self.record(phase="source-detached", detached_at=disks.now())
        disks.verify_detached(self.archive, enrollment, self.source, self.data["replacement_owner"])

    def restore(self, artifact, kit):
        if self.data["phase"] != "source-detached":
            require(self.source.is_dir(), "Restored replacement enrollment has disappeared")
        blank = disks.prepare_replacement(self.source, kit, self.data["replacement_owner"])
        if "blank_disk" in self.data:
            require(blank == self.data["blank_disk"], "Restored image differs from the original blank-disk proof")
        guest = machines.ensure(self.source, self.operation, target=TARGET)
        identity = machines.identity(guest)
        require(identity["domain"] == self.data["replacement_owner"]["domain"]
                and identity["disk_serial"] != self.snapshot["disk"]["disk_serial"]
                and identity["marker_sha256"] != self.snapshot["disk"]["marker_sha256"],
                "Replacement identity collides with the source")
        if self.data["phase"] == "source-detached":
            identity = recovery_guest.install_fenced(guest, artifact)
            restored = recovery_guest.restore(guest, self.payload, self.snapshot)
            self.record(phase="restored-fenced", restored=restored, blank_disk=blank,
                        restored_identity=identity, restored_at=disks.now())
        require(disk(identity) == disk(self.data["restored_identity"]) and booted(identity, artifact["system"])
                and identity["revision"] == artifact["revision"], "Restored disk or serving revision has changed")
        return guest

    def resume(self, guest, artifact):
        observed = self.data["restored"]["database"]
        completed = [[job_id, 1] for job_id, _ in observed["jobs"]]
        if self.data["phase"] == "restored-fenced":
            recovery_guest.verify_writers_held(guest, "before-resume")
            self.record(phase="starting-services")
        if self.data["phase"] == "starting-services":
            recovery_guest.release_writers(guest, self.data["restored"])
            workload.await_completed(guest, artifact, 2)
            result = workload.observe(guest, artifact, 1, expected_jobs=completed)
            self.record(phase="reboot-requested", usable_at=disks.now(), resumed=result)
        before = self.data["resumed"]["boot_id"]
        guest_identity = machines.identity(guest)
        if guest_identity["boot_id"] == before:
            recovery_guest.request_reboot(guest, before)
            guest.wait_boot("recovery-reboot", before)
        workload.await_completed(guest, artifact, 2)
        after = workload.observe(guest, artifact, 1, expected_jobs=completed)
        live = machines.identity(guest)
        require(live["boot_id"] == after["boot_id"] != before and disk(live) == disk(self.data["restored_identity"])
                and live["revision"] == artifact["revision"] and booted(live, artifact["system"]),
                "Expected a distinct boot on the restored disk and accepted system")
        return live, after

    def run(self, hold):
        accepted = self.state["accepted"]
        require(accepted, "Recovery requires an accepted release")
        prior = accepted.get("recovery")
        if prior and prior.get("snapshot_id") == self.snapshot["snapshot_id"]:
            report = Path(prior["evidence"])
            require(digest(report) == prior["sha256"], "Prior recovery report differs from the accepted receipt")
            self.controller.smoke(self.state, self.snapshot["revision"], self.operation)
            if self.data.get("phase") != "complete":
                self.record(phase="complete", evidence=prior["evidence"])
            return read_json(Path(prior["evidence"]))
        timer_held()
        artifact = accepted["artifact"]
        self.begin(artifact)
        kit = Path(self.data["kit"])
        enrollment = read_json(kit / "enrollment.json")
        disks.pin_installer(kit, enrollment)
        self.detach(artifact, enrollment)
        guest = self.restore(artifact, kit)
        if hold:
            require(self.data["phase"] == "restored-fenced", "Writers have already been released")
            recovery_guest.verify_writers_held(guest, "hold-confirmation")
            return {"status": "restored-fenced", "snapshot_id": self.snapshot["snapshot_id"],
                    "evidence": str(self.progress), "restored": self.data["restored"]}
        live, after = self.resume(guest, artifact)
        disks.verify_detached(self.archive, enrollment, self.source, self.data["replacement_owner"])
        evidence = self.operation / "counter-recovery.json"
        result = {**self.data, "status": "verified", "phase": "complete", "snapshot": self.snapshot,
                  "archived_disk": str(self.archive / "assets/system.qcow2"),
                  "verified_at": disks.now(), "final_identity": live, "after_reboot": after,
                  "snapshot_age_seconds": elapsed(self.snapshot["captured_at"], self.data["outage_at"]),
                  "time_to_usable_seconds": elapsed(self.data["outage_at"], self.data["usable_at"]),
                  "operation": self.operation.name, "evidence": str(evidence)}
        write_json(evidence, result)
        record = {**accepted, "identity": live, "observed": after, "operation": self.operation.name,
                  "recovery": {"snapshot_id": self.snapshot["snapshot_id"], "evidence": str(evidence),
                               "sha256": digest(evidence)}}
        receipt = self.operation / "counter-acceptance.json"
        write_json(receipt, record)
        self.state["history"].append({"evidence": str(receipt), "sha256": digest(receipt)})
        self.state.update(accepted=record, hold=None)
        write_json(self.controller.state_path, self.state)
        self.record(phase="complete", evidence=str(evidence))
        return result



def status(lab):
    """Report durable recovery evidence beside fresh read-only libvirt observations."""
    import xml.etree.ElementTree as ET

    root = lab / TARGET
    state_path = root / "releases" / TARGET / "state.json"
    state = read_json(state_path) if state_path.exists() else {}
    accepted = state.get("accepted") or {}
    hold = state.get("hold") or {}
    snapshot_id = hold.get("snapshot_id") or (accepted.get("recovery") or {}).get("snapshot_id")
    progress = root / "recoveries" / str(snapshot_id) / "progress.json"
    if not snapshot_id:
        # The intent is published just before the release hold. Surface either side of that boundary.
        progress = max((root / "recoveries").glob("*/progress.json"),
                       key=lambda p: p.stat().st_mtime_ns, default=None)
    data = read_json(progress) if progress and progress.exists() else {}
    source = accepted.get("identity")
    if data:
        source = read_json(root / "drill-seed.json")["identity"]
    replacement = data.get("replacement_owner")
    enrolled_path = root / "persistent" / "owner.json"
    current = read_json(enrolled_path) if enrolled_path.exists() else None
    ids = set(disks.virsh("--readonly", "list", "--all", "--uuid").split())
    observed = {}
    for role, identity in (("original", source), ("replacement", replacement), ("enrollment", current)):
        if not identity:
            continue
        domain = identity["domain"]
        info = {"domain": domain, "expected_disk_serial": identity["disk_serial"], "domain_state": "absent"}
        if domain in ids:
            xml = ET.fromstring(disks.virsh("--readonly", "dumpxml", domain))
            drive = xml.find("devices/disk[@device='disk']")
            info.update(domain_state=disks.virsh("--readonly", "domstate", domain).strip(),
                        attached_file=drive.find("source").get("file"), attached_serial=drive.findtext("serial"))
        observed[role] = info
    saved = {k: data[k] for k in ("snapshot_id", "phase", "kit", "outage_at", "detached_at",
                                   "restored_at", "usable_at", "evidence") if k in data}
    return {"target": TARGET, "recorded": {"accepted_revision": accepted.get("artifact", {}).get("revision"),
            "accepted_identity": accepted.get("identity"), "release_hold": state.get("hold"), **saved,
            "progress_file": str(progress) if data else None},
            "live_libvirt": {"observed_at": disks.now(), "domains": observed}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot_id", nargs="?")
    parser.add_argument("--status", action="store_true", help="Read the saved phase and current domain mappings")
    parser.add_argument("--revision", help="Require this full accepted release revision")
    parser.add_argument("--hold", action="store_true", help="Leave the restored database fenced for independent inspection")
    args = parser.parse_args()
    os.umask(0o077)
    lab = state_directory()
    if args.status:
        require(not (args.snapshot_id or args.hold or args.revision), "Use --status alone")
        print(json.dumps(status(lab), indent=2))
        return
    require(args.snapshot_id, "Expected a scheduled snapshot ID")
    operation_id, observation = operation_context(lab)
    with target_lock(lab / TARGET, TARGET):
        recovery = Recovery(lab, lab / "operations" / operation_id, args.snapshot_id)
        if args.revision:
            require(recovery.snapshot["revision"] == args.revision, "Snapshot does not match requested revision")
        result = recovery.run(args.hold)
    summary = {k: result[k] for k in ("status", "snapshot_id", "evidence")}
    for key in ("snapshot_age_seconds", "time_to_usable_seconds"):
        if key in result:
            summary[key] = result[key]
    observation.write_text(json.dumps(summary) + "\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"Counter recovery: {error}")
