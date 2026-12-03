"""Enroll the backup attachment and keep Restic recovery custody on the workstation."""

from copy import deepcopy
import json
import os
import re
from types import SimpleNamespace
import uuid

from homelab_bootstrap import start_installed, verify_installed
from homelab_disk_inventory import inspect_configuration
from homelab_disk_state import private, read_bytes, read_json, require, write_json
from homelab_domain import domain_xml, lookup_domain, stop_gracefully, verify_domain
from homelab_enrollment_store import new_private_file, private_directory
from homelab_fd import connection
from homelab_install_transport import tool_output
from homelab_lab_state import backup_volume, configuration, enrollment, load_lab, save_lab, validate_lab
from homelab_m6_lab import BACKUP, SW
from homelab_backup import fetch, list_accepted, operator_repository


SHA256 = re.compile(r"[0-9a-f]{64}")
VOLUME = "/var/lib/homelab/backup/volume.json"
APP_PIN = "/var/lib/homelab/backup/repository_id"
VOLUME_CONTROL = SW + "homelab-backup-volume"


def backup_kit(state):
    return state / "recovery/m6-backup"


def disk_arguments():
    return SimpleNamespace(image_dir=None, image_mount=None, doctor_run=None, backup_gib=None,
                           second_release_gib=None, margin_gib=None)


def volume(lab, attach):
    report_path = lab.directory / "backup-attachment.json"
    record = load_lab(lab.state)
    manifest, key = enrollment(lab.state)
    with inspect_configuration(disk_arguments(), lab.state) as (inventory, site, _, _), connection() as conn:
        validate_lab(record, configuration(), manifest, inventory, lab.state)
        disks = {disk["role"]: disk for disk in inventory["disks"]}
        root, backup = disks["builder"], disks["backup"]
        profile = deepcopy(record)
        if attach:
            profile["backup_volume"] = backup_volume(lab.state, backup)
        else:
            profile.pop("backup_volume", None)
        validate_lab(profile, configuration(), manifest, inventory, lab.state)
        dac = inventory["doctor_proof"]["qemu_dac"]
        domain = lookup_domain(conn, record, "builder", root, dac)
        require(domain is not None, "Missing enrolled builder domain")
        report = dict(operation=lab.operation, phase="intent", attach=attach, disk=backup_volume(lab.state, backup),
                      before=domain.XMLDesc(2))
        write_json(report_path, report)
        if profile != record:
            stop_gracefully(domain, lambda: verify_domain(domain, record, "builder", root, dac))
            report.update(phase="stopped", intended_xml=domain_xml(profile, "builder", root, dac))
            write_json(report_path, report)
            domain = conn.defineXML(report["intended_xml"])
            require(domain is not None, "Could not redefine the enrolled inactive builder")
            verify_domain(domain, profile, "builder", root, dac)
            save_lab(lab.state, profile, lab.operation)
        save = lambda: save_lab(lab.state, profile, lab.operation)
        report["live_disk"] = start_installed(domain, profile, "builder", root, site, dac,
                                              backup_disk=backup if attach else None)
        report["installed"] = verify_installed(lab.state, profile, "builder", manifest, key, save)
        report.update(status="verified", phase="booted", evidence=str(report_path))
        write_json(report_path, report)
        return dict(status="verified", attached=attach, serial=backup["serial"],
                    allocation_id=backup["allocation_id"], builder_boot=report["installed"]["boot_id"],
                    evidence=str(report_path))


def install_remote_file(lab, role, path, data):
    program = """
import os, pathlib, stat, sys
path = pathlib.Path(sys.argv[1])
data = sys.stdin.buffer.read(4097)
parent = path.parent.lstat()
assert parent.st_uid == parent.st_gid == 0 and stat.S_ISDIR(parent.st_mode) and stat.S_IMODE(parent.st_mode) == 0o700
assert 0 < len(data) <= 4096
if os.path.lexists(path):
    i = path.lstat()
    assert i.st_uid == i.st_gid == 0 and i.st_nlink == 1 and stat.S_ISREG(i.st_mode) and stat.S_IMODE(i.st_mode) == 0o600
    assert path.read_bytes() == data
else:
    import tempfile
    with tempfile.NamedTemporaryFile(dir=path.parent) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
        os.link(f.name, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    os.fsync(fd)
    os.close(fd)
"""
    lab.root(role, SW + "python3", "-I", "-c", program, path, data=data)


def write_matching(path, data):
    if path.exists() or path.is_symlink():
        require(read_bytes(path) == data, f"Preserve and reconcile changed backup custody at {path}")
    else:
        new_private_file(path, data)


def repo_config(lab, initialize):
    directory = backup_kit(lab.state)
    source = lab.state / "recovery/lab/keys"
    private(source, directory=True)
    key = source / "backup_sftp_ed25519"
    private(key)
    public = " ".join(tool_output("ssh-keygen", "-y", "-P", "", "-f", key).split()[:2])
    require(public == lab.manifest["ssh"]["backup_sftp"], "Recovery backup key differs from enrollment")
    private_directory(directory)
    builder = lab.guests["builder"]
    alias = "[" + builder["hostname"] + "]:2222"
    write_matching(directory / "known_hosts", f"{alias} {lab.manifest['ssh']['builder_host']}\n".encode())
    settings = {
        "HostName": builder["ipv4"], "Port": "2222", "User": "homelab-backup", "HostKeyAlias": alias,
        "IdentityFile": str(key), "IdentitiesOnly": "yes", "IdentityAgent": "none", "CertificateFile": "none",
        "BatchMode": "yes", "PasswordAuthentication": "no", "KbdInteractiveAuthentication": "no",
        "HostKeyAlgorithms": "ssh-ed25519", "StrictHostKeyChecking": "yes", "CheckHostIP": "no",
        "UserKnownHostsFile": str(directory / "known_hosts"), "GlobalKnownHostsFile": "/dev/null",
        "UpdateHostKeys": "no", "ClearAllForwardings": "yes", "ProxyCommand": "none", "ProxyJump": "none",
        "ControlMaster": "no", "ControlPath": "none", "ConnectTimeout": "8",
    }
    require(all(not any(c.isspace() for c in value) for value in settings.values()), "Unexpected whitespace in SSH config")
    ssh_config = "Host homelab-backup\n" + "".join(f"  {name} {value}\n" for name, value in settings.items())
    write_matching(directory / "ssh_config", ssh_config.encode())
    write_matching(directory / "restic_password", read_bytes(source / "restic-password"))
    write_matching(directory / "enrollment_id", (lab.manifest["enrollment_id"] + "\n").encode())
    path = directory / "repository_id"
    if initialize and not path.exists():
        repo, _ = operator_repository(SimpleNamespace(config=directory, action="repository-init"))
        started = directory / "initialization.json"
        if started.exists():
            require(read_json(started)["volume"] == lab.lab["backup_volume"], "Repository initialization volume changed")
        else:
            write_json(started, dict(volume=lab.lab["backup_volume"], operation=lab.operation))
        proof = VOLUME_CONTROL + " guard && contents=$(ls -A -- /srv/homelab-backups/repository) && test -z \"$contents\""
        lab.root("builder", SW + "bash", "-euc", proof, label="empty-repository")
        repo.run("init")
        write_matching(path, (repo.identity() + "\n").encode())
    repository, _ = operator_repository(SimpleNamespace(config=directory, action="list"))
    return repository.identity()


def configure(lab, initialize):
    attachment = lab.lab.get("backup_volume")
    require(attachment is not None, "Attach the enrolled dedicated backup allocation first")
    path = lab.state / "m6/lab/volume.json"
    if not path.exists():
        require(initialize, "Backup volume has no recorded initialization intent")
        write_json(path, dict(serial=attachment["serial"], size_bytes=attachment["logical_bytes"],
                              filesystem_uuid=str(uuid.uuid4())))
    expected = read_json(path)
    require(expected["serial"] == attachment["serial"] and expected["size_bytes"] == attachment["logical_bytes"],
            "Backup volume identity differs from workstation intent")
    install_remote_file(lab, "builder", VOLUME, (json.dumps(expected, sort_keys=True) + "\n").encode())
    if initialize:
        lab.root("builder", VOLUME_CONTROL, "format", label="format-volume", timeout=180)
    lab.root("builder", VOLUME_CONTROL, "start", label="start-volume")
    lab.root("builder", VOLUME_CONTROL, "guard", label="mount-guard")
    repo_id = repo_config(lab, initialize)
    return dict(status="verified", repository_id=repo_id, volume=expected, kit=str(backup_kit(lab.state)))


def pin_app(lab):
    pin = read_bytes(backup_kit(lab.state) / "repository_id")
    require(SHA256.fullmatch(pin.decode().strip()), "Recovery kit has no valid repository identity")
    install_remote_file(lab, "app", APP_PIN, pin)


def operator_repo(state):
    return operator_repository(SimpleNamespace(config=backup_kit(state), action="list"))


def accepted_backups(state):
    return list_accepted(*operator_repo(state))


def manual_backup(lab):
    result = lab.root("app", BACKUP, "manual", label="manual-backup", check=False, timeout=600)
    if result.returncode:
        return dict(status="backup-failed", exit=result.returncode, evidence=str(lab.directory / "manual-backup.stderr"))
    observed = json.loads(result.stdout)
    restored = lab.directory / "independent-readback"
    restored.mkdir(mode=0o700)
    restored_backup = fetch(*operator_repo(lab.state), observed["snapshot_id"], restored)
    require(observed == restored_backup, "App and independent Restic acceptance disagree")
    return dict(status="accepted", **restored_backup)
