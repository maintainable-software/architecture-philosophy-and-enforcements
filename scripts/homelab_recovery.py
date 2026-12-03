"""Install and restore an enrolled lab replacement with durable retry and handback."""

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
import uuid

import libvirt

from homelab_bootstrap import handoff_installed, start_installed, verify_installed
from homelab_disk_inventory import inspect_configuration
from homelab_disk_state import (
    REPO, RUN_ID, journal_ready, operation_context, private, read_bytes, read_json, read_lock, require,
    state_directory, write_json,
)
from homelab_enrollment_store import native_private_site, private_directory, validate_record
from homelab_fd import connection, observe_descriptor_disk
from homelab_install import (
    artifact_selections, build_artifacts, descriptor_for, evaluate_artifact, install_first, observe_os,
    tool_output, validate_installation, verify_artifacts,
)
from homelab_installer_console import console_identity, parse_identity
from homelab_installer_ssh import ssh_options, ssh_result, ssh_run, trust_boot
from homelab_lab_assets import check_gcroot
from homelab_lab_state import PUBLIC_IDENTITY, checkout, configuration, load_lab, now, validate_lab, write_observation
from homelab_network import lookup_network, verify_workstation_dns
from homelab_recovery_disk import DISK_ARGUMENTS, DiskHandoff, create, current


REVISION = re.compile(r"[a-f0-9]{40}")
DIGEST = re.compile(r"[a-f0-9]{64}")
RECORD = re.compile(rb"[A-Za-z0-9][A-Za-z0-9_.:-]{0,126}")
MAX_RECORDS = 1024**2
HOST = "app.lab.test"
SUDO = "/run/wrappers/bin/sudo"
ROOT_PYTHON = SUDO + " -n /run/current-system/sw/bin/python3 -I -"
SYSTEMCTL = "/run/current-system/sw/bin/systemctl"
FIXTURE = "/run/current-system/sw/bin/homelab-state"


def guest_state(action, payload):
    """Run on the pinned replacement under the fixture's directory lock."""
    import base64
    import fcntl
    import hashlib
    import json
    import os
    from pathlib import Path
    import stat
    import subprocess
    import sys
    import tempfile
    import time

    def require(condition, message):
        if not condition:
            raise RuntimeError(message)

    def exists(path):
        return os.path.lexists(path)

    def private_file(path, limit):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
                    and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1, "Unsafe staged file")
            data = stream.read(limit + 1)
        require(len(data) <= limit, "Staged file exceeds expected length")
        return data

    def private_dir(path):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0
                and stat.S_IMODE(info.st_mode) == 0o700, "Unsafe staged directory")

    def sync(path):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def write(path, data):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    def held_units():
        units = ("homelab-state.service", "homelab-backup.timer", "homelab-backup.service")
        command = "/run/current-system/sw/bin/systemctl"
        result = subprocess.run([command, "list-jobs", "--no-legend", "--no-pager"],
                                capture_output=True, text=True, timeout=10, check=True)
        require(not any(unit in result.stdout.split() for unit in units), "State writer or timer has a pending job")
        states = {}
        for unit in units:
            result = subprocess.run([command, "show", "--property=LoadState,ActiveState", unit],
                                    capture_output=True, text=True, timeout=10, check=True)
            require(set(result.stdout.splitlines()) == {"LoadState=loaded", "ActiveState=inactive"},
                    "State writer or timer is not held inactive")
            states[unit] = "inactive"
        require(not exists(Path("/run/homelab-state/serving.json")), "Fixture already published a serving marker")
        return states

    try:
        require(os.geteuid() == 0, "Restore requires administrative authority")
        root = Path("/var/lib/homelab")
        state = root / "state-fixture"
        ready = state / "ready"
        backup = root / "backup"
        repo_id = backup / "repository_id"
        expected = {name: base64.b64decode(payload[name], validate=True) for name in ("records", "format")}
        repo_bytes = (payload["repository_id"] + "\n").encode()
        lock = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            details = os.fstat(lock)
            require(details.st_uid == details.st_gid == 0 and not details.st_mode & 0o022,
                    "Unsafe fixture parent")
            deadline = time.monotonic() + 8
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    require(time.monotonic() < deadline, "State lock is busy")
                    time.sleep(0.1)
            require(not exists(root / "state-fixture.fence"), "Replacement has a persistent writer fence")
            published = exists(ready)
            require(not published or action == "release", "Replacement readiness gate is already present")
            states = {} if published else held_units()
            if action == "blank":
                require(not exists(state) and not exists(repo_id), "Replacement already contains state or repository pin")
                print(json.dumps(dict(ready=False, units=states)))
                return
            if action in ("stage", "interrupt") and not exists(state):
                staging = Path(tempfile.mkdtemp(prefix=".recovery-state-", dir=root))
                for name, data in expected.items():
                    write(staging / name, data)
                sync(staging)
                require(not exists(state), "Restore destination appeared while staging")
                os.rename(staging, state)
                os.fsync(lock)
            private_dir(state)
            require({item.name for item in state.iterdir()} == set(expected) | ({"ready"} if published else set()),
                    "Replacement stage contains unexpected files")
            for name, data in expected.items():
                require(private_file(state / name, len(data)) == data, "Replacement state differs from named snapshot")
            if action == "interrupt":
                # Exit after the data rename and fsync, before any ready file or
                # repository pin. A new SSH invocation must prove this state.
                sys.exit(75)
            if action == "release":
                require(not published or exists(repo_id), "Ready gate lost its verified repository pin")
                if not exists(backup):
                    backup.mkdir(mode=0o700)
                    os.fsync(lock)
                private_dir(backup)
                for path, data in ((repo_id, repo_bytes), (ready, b"ready\n")):
                    if not exists(path):
                        temporary = tempfile.NamedTemporaryFile(dir=root, prefix=".recovery-gate-", delete=False)
                        with temporary as stream:
                            stream.write(data)
                            stream.flush()
                            os.fsync(stream.fileno())
                        require(not exists(path), "A restore gate or repository pin appeared during publication")
                        os.rename(temporary.name, path)
                        sync(path.parent)
                        os.fsync(lock)
                    require(private_file(path, len(data)) == data, "Restore gate or repository pin differs")
                # A crash after ready is durable is recoverable while the
                # records still match the snapshot. No fixture data is rewritten.
            print(json.dumps(dict(ready=action == "release", units=states,
                                  records_sha256=hashlib.sha256(expected["records"]).hexdigest(),
                                  bytes={name: len(data) for name, data in expected.items()})))
        finally:
            os.close(lock)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as error:
        print("Guest restore check failed: " + str(error), file=sys.stderr)
        sys.exit(1)


def guest_anchor():
    """Return original public disk facts and the existing synthetic marker digest."""
    import hashlib
    import json
    import os
    from pathlib import Path
    import pwd
    import re
    import stat
    import subprocess
    import uuid

    root_uuid = subprocess.run(["/run/current-system/sw/bin/findmnt", "-rn", "-o", "UUID", "--mountpoint", "/"],
                               capture_output=True, text=True, check=True, timeout=10).stdout.strip()
    root_uuid = str(uuid.UUID(root_uuid))
    account = pwd.getpwnam("deploy")
    marker = Path(account.pw_dir) / ".homelab/os-marker"
    fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        data = stream.read(34)
        if not (stat.S_ISREG(info.st_mode) and info.st_uid == account.pw_uid and info.st_gid == account.pw_gid
                and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
                and re.fullmatch(rb"[0-9a-f]{32}\n", data)):
            raise ValueError("Enrolled synthetic marker changed")
    print(json.dumps(dict(root_uuid=root_uuid, marker=dict(sha256=hashlib.sha256(data).hexdigest(),
                                                           inode=info.st_ino, uid=info.st_uid, gid=info.st_gid))))


def remote_json(options, command, *, input_data=None):
    output = ssh_run(options, HOST, command, user="operator", input_data=input_data)
    result = json.loads(output)
    require(isinstance(result, dict), "Guest recovery observation is not an object")
    return result


def guest_program(function, *args):
    return (inspect.getsource(function) + "\n" + function.__name__ + "("
            + ", ".join(repr(arg) for arg in args) + ")\n").encode()


def recover_state(options, action, acceptance, files):
    payload = {name: base64.b64encode(data).decode() for name, data in files.items()}
    payload["repository_id"] = acceptance["repository_id"]
    result = ssh_result(options, HOST, ROOT_PYTHON, user="operator", timeout=60, input_limit=1536 * 1024,
                        input_data=guest_program(guest_state, action, payload))
    if action == "interrupt":
        require(result.returncode == 75 and result.stdout == b"" and result.stderr == b"",
                "Restore interruption did not reach the post-fsync hold boundary")
        return {"staging_exit": result.returncode, "ready_gate_published": False}
    require(result.returncode == 0, "Pinned guest restore refused: " + result.stderr.decode(errors="replace")[-512:])
    observation = json.loads(result.stdout)
    require(observation["ready"] is (action == "release"), "Unexpected restore gate observation")
    if action != "blank":
        require(observation["records_sha256"] == acceptance["files"]["records"]["sha256"]
                and observation["bytes"] == {name: len(data) for name, data in files.items()},
                "Replacement readback differs from the accepted snapshot")
    return observation


def fixture(options, action, value=None):
    args = [SUDO, "-n", FIXTURE, action]
    if value is not None:
        args.append(value)
    return remote_json(options, shlex.join(args))


def smoke(options, revision, expected=None, *, state_format=None):
    observed = fixture(options, "smoke", revision)
    require(observed["revision"] == revision and observed["ready"] is True and observed["fence"] is None
            and (expected is None or observed["records_sha256"] == expected)
            and (state_format is None or observed["format"] == state_format),
            "Fixture smoke differs from the verified release or restored state")
    return observed


def independent_kit(state):
    kit = state / "recovery/lab"
    native_private_site(kit)
    public = PUBLIC_IDENTITY.read_bytes()
    manifest = json.loads(public)
    record = validate_record(read_bytes(kit / "record.json"))
    require(manifest["schema_version"] == 1 and manifest["target"] == "lab"
            and record["enrollment_id"] == manifest["enrollment_id"]
            and record["public_sha256"]["identity.json"] == hashlib.sha256(public).hexdigest()
            and read_bytes(kit / "public/identity.json") == public,
            "Independent recovery kit differs from the enrolled public identity")
    keys = kit / "keys"
    private(keys, directory=True)
    key = keys / "operator_ed25519"
    sources = dict(host=keys / "app_ssh_host_ed25519_key", age=keys / "app.age")
    for path in (key, *sources.values()):
        private(path)
    for path, name in ((key, "operator"), (sources["host"], "app_host")):
        require(" ".join(tool_output("ssh-keygen", "-y", "-P", "", "-f", path).split()[:2]) == manifest["ssh"][name],
                "Independent recovery SSH key differs from enrollment")
    require(tool_output("age-keygen", "-y", sources["age"]) == manifest["age"]["app"],
            "Independent recovery age identity differs from enrollment")
    return manifest, key, sources


def verify_payload(directory, acceptance, manifest, revision, snapshot, exercise):
    private(directory, directory=True)
    require({item.name for item in directory.iterdir()} == {"records", "format", "manifest.json"},
            "Invalid fetched payload layout")
    public = read_json(directory / "manifest.json")
    require(all(acceptance.get(name) == value for name, value in public.items())
            and acceptance["schema_version"] == 1 and acceptance["target"] == "lab"
            and acceptance["enrollment_id"] == manifest["enrollment_id"] and acceptance["release"] == revision
            and DIGEST.fullmatch(acceptance["repository_id"])
            and DIGEST.fullmatch(acceptance["acceptance_snapshot_id"])
            and acceptance["snapshot_id"] == snapshot and acceptance["producer_exit"] == acceptance["backup_exit"] == 0
            and (not exercise or acceptance["trigger"] == "scheduled")
            and set(acceptance["files"]) == {"records", "format"},
            "Snapshot acceptance does not match the requested release, identity or recovery drill")
    created = datetime.fromisoformat(acceptance["created_at"])
    require(created.tzinfo is not None and created <= datetime.now(timezone.utc), "Snapshot time is invalid or in the future")
    files = {name: read_bytes(directory / name) for name in ("records", "format")}
    require(0 < len(files["records"]) <= MAX_RECORDS and files["records"].endswith(b"\n")
            and all(RECORD.fullmatch(line) for line in files["records"][:-1].split(b"\n"))
            and files["format"] in (b"1\n", b"2\n") and int(files["format"]) == acceptance["format"]
            and all(acceptance["files"][name] == dict(size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
                    for name, data in files.items()), "Snapshot payload failed independent format, size or checksum verification")
    return files


def snapshot_payload(state, attached, manifest, args, *, offline=False):
    record = attached.record
    intent = record["restore"]
    if offline or "acceptance" not in intent:
        started = now()
        start = time.monotonic()
        config = state / "recovery/m6-backup"
        private(config, directory=True)
        destination = attached.directory / ("snapshot-" + uuid.uuid4().hex)
        private_directory(destination)
        command = [sys.executable, "-B", str(REPO / "scripts/homelab_backup.py"), "fetch", "--config",
                   str(config), args.snapshot, str(destination)]
        log_path = attached.directory / (destination.name + ".log")
        with log_path.open("xb") as log:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=log, timeout=600, pass_fds=(9,))
        require(result.returncode == 0 and len(result.stdout) < 64 * 1024,
                f"Authenticated backup fetch failed; inspect {log_path}")
        acceptance = json.loads(result.stdout)
        files = verify_payload(destination, acceptance, manifest, args.revision, args.snapshot, intent["exercise"])
        if offline:
            require(acceptance == intent["acceptance"], "Snapshot acceptance changed across the original disk outage")
            intent["offline_fetch"] = dict(started_at=started, finished_at=now(), seconds=time.monotonic() - start,
                                           evidence=str(log_path))
        intent.update(acceptance=acceptance, payload_directory=destination.name)
        attached.save()
        return acceptance, files
    name = intent["payload_directory"]
    require(re.fullmatch(r"snapshot-[0-9a-f]{32}", name), "Invalid retained authenticated payload location")
    acceptance = intent["acceptance"]
    return acceptance, verify_payload(attached.directory / name, acceptance, manifest,
                                      args.revision, args.snapshot, intent["exercise"])


def original_options(state, attached, manifest, key):
    guests = attached.lab["configuration"]["guests"]
    path = state / "lab/installed-trust/app.known_hosts"
    require(read_bytes(path) == f"{HOST},{guests['app']['ipv4']} {manifest['ssh']['app_host']}\n".encode(),
            "Original installed trust pin differs from public enrollment")
    return ssh_options(path, key)


def ssh_users(record):
    config = record["configuration"]
    return ["operator@" + config["network"]["gateway"], "deploy@" + config["guests"]["builder"]["ipv4"]]


def installed(options, attached, manifest, revision, system, *, replacement, require_booted=False):
    record = attached.replacement if replacement else attached.lab
    descriptor = record["guests"]["app"]["installation"]["descriptor"]
    gateway = record["configuration"]["network"]["gateway"]
    observed = observe_os(options, HOST, descriptor, manifest, gateway, revision=revision,
                          artifacts={"system": system} if replacement or require_booted else None,
                          ssh_users=ssh_users(record))
    require(observed["system"] == system, "Serving system differs from the committed M6 closure")
    return observed


def capture_original(state, attached, manifest, key, acceptance):
    record, intent = attached.record, attached.record["restore"]
    domain, original = attached.domain()
    require(original and domain.isActive() and domain.state(0)[0] in (1, 2),
            "An active enrolled original app is required at failure rehearsal entry")
    attached.verify_assets()
    options = original_options(state, attached, manifest, key)
    observed = installed(options, attached, manifest, intent["revision"], intent["system"], replacement=False)
    serving = smoke(options, intent["revision"], state_format=acceptance["format"])
    require(serving["boot_id"] == observed["boot_id"], "Original smoke and installed observations disagree")
    anchor = remote_json(options, ROOT_PYTHON, input_data=guest_program(guest_anchor))
    failure_at = now()
    age = (datetime.fromisoformat(failure_at) - datetime.fromisoformat(acceptance["created_at"])).total_seconds()
    require(age >= 0, "Snapshot timestamp is after the beginning of the disk outage")
    record.update(original_xml=domain.XMLDesc(2), original_live_disk=observe_descriptor_disk(domain, attached.original),
                  original_serving=dict(installed=observed, fixture=serving, anchor=anchor),
                  failure_started_at=failure_at, phase="original-stopping")
    attached.save()


def verify_original_before_stop(state, attached, manifest, key):
    domain, original = attached.domain()
    require(original, "Original shutdown intent no longer has the original defined disk")
    if not domain.isActive():
        return
    record, intent = attached.record, attached.record["restore"]
    expected = record["original_serving"]
    options = original_options(state, attached, manifest, key)
    require(installed(options, attached, manifest, intent["revision"], intent["system"], replacement=False)
            == expected["installed"] and smoke(options, intent["revision"]) == expected["fixture"]
            and remote_json(options, ROOT_PYTHON, input_data=guest_program(guest_anchor)) == expected["anchor"],
            "Original live release, boot or fixture changed across the shutdown intent")


def install_replacement(state, attached, manifest, key, sources, operation):
    record = attached.record
    revision = record["restore"]["revision"]
    domain = attached.replacement_domain()
    guest, disk = attached.guest, attached.disk
    installation = guest.get("installation")
    report_dir = attached.directory
    private_directory(report_dir / "lab")
    private_directory(report_dir / "lab/gcroots")
    gateway = attached.lab["configuration"]["network"]["gateway"]
    if installation is None:
        attached.record_live(domain, "installer_disk")
        observed = console_identity(guest, report_dir / f"installer-console-{operation}.log")
        descriptor = descriptor_for(attached.replacement, "app", disk, observed)
        hosts = trust_boot(report_dir, attached.replacement, "app", observed, attached.save)
        artifacts = build_artifacts(report_dir, "app", descriptor, revision, report_dir, recovery=True)
        require(artifacts["system"] == record["restore"]["system"], "Replacement build differs from the original M6 release")
        installation = dict(phase="started", revision=revision, artifacts=artifacts, descriptor=descriptor,
                            operation_id=operation, known_hosts=str(hosts))

        def begin():
            attached.record_live(domain, "installer_disk")
            require("installation" not in guest, "Unexpected prior replacement installation")
            guest["installation"] = installation
            validate_installation(guest, "app", disk, attached.replacement)
            attached.save()

        mounted = install_first(descriptor=descriptor, artifacts=artifacts, revision=revision, manifest=manifest,
                                key=key, credential="operator", known_hosts=hosts, sources=sources,
                                gateway=gateway, report_dir=report_dir, begin=begin, recovery=True)
        installation.update(phase="verified", mounted=mounted)
        validate_installation(guest, "app", disk, attached.replacement)
        attached.save()
    elif installation["phase"] == "started":
        # No formatting retry, even if the starter was interrupted before it
        # could invoke the guard. Accept only the same boot's consumed intent.
        started_operation = installation["operation_id"]
        require(RUN_ID.fullmatch(started_operation), "Invalid recorded replacement installation operation")
        original = read_json(state / "operations" / started_operation / "record.json")
        require(original["id"] == installation["operation_id"] and original["status"] == "incomplete"
                and original["operation"] in ("recovery-restore", "recovery-test-recovery", "recovery-retry"),
                "Reconcile the original recovery installation incomplete before mounted verification")
        descriptor, artifacts = installation["descriptor"], installation["artifacts"]
        attached.record_live(domain, "installer_disk")
        verify_artifacts(descriptor, artifacts, revision, recovery=True)
        roots = Path(artifacts["gcroots"])
        require(roots.parent == report_dir / "lab/gcroots"
                and re.fullmatch(r"install-app-[0-9a-f]{32}", roots.name)
                and read_json(roots / "request.json")
                == dict(revision=revision, descriptor=descriptor, configuration="lab-recovery")
                and all(check_gcroot(roots / name, artifacts[name], recorded=True) and Path(artifacts[name]).exists()
                        for name in ("guard", "system", "installer")),
                "Retained replacement installation artifacts or request changed")
        hosts = Path(installation["known_hosts"])
        require(hosts == report_dir / "lab/installer-trust" / descriptor["domain_uuid"] / descriptor["boot_id"] / "known_hosts"
                and read_bytes(hosts) == f"{HOST},{descriptor['ipv4']} {descriptor['ssh_host_key']}\n".encode(),
                "Saved replacement installer trust differs")
        options = ssh_options(hosts, key)
        challenge = os.urandom(32).hex()
        observed = parse_identity(ssh_run(options, HOST, "homelab-installer-identity " + challenge), challenge)
        require(descriptor_for(attached.replacement, "app", disk, observed) == descriptor,
                "Mounted replacement verification reached a different installer boot")
        mounted = observe_os(options, HOST, descriptor, manifest, gateway, root="/mnt",
                             artifacts=artifacts, revision=revision, recover_started=True)
        attached.record_live(domain, "installer_disk")
        installation.update(phase="verified", mounted=mounted, recovered_mounted=True)
        validate_installation(guest, "app", disk, attached.replacement)
        attached.save()
    domain = handoff_installed(attached.conn, domain, attached.replacement, "app", disk, attached.dac, attached.save)
    start_installed(domain, attached.replacement, "app", disk, attached.site, attached.dac)
    attached.record_live(domain, "installed_disk")
    proof = verify_installed(report_dir, attached.replacement, "app", manifest, key, attached.save,
                             ssh_users=ssh_users(attached.replacement))
    require(proof["revision"] == revision and proof["system"] == record["restore"]["system"],
            "Replacement did not boot the selected exact system")
    options = ssh_options(report_dir / "lab/installed-trust/app.known_hosts", key)
    root_uuid = replacement_uuid(options)
    require(root_uuid != record["original_serving"]["anchor"]["root_uuid"],
            "Replacement reused the original root filesystem UUID")
    record.update(replacement_installed=proof, replacement_root_uuid=root_uuid, phase="replacement-installed")
    attached.save()


def replacement_options(attached, manifest, key):
    path = attached.directory / "lab/installed-trust/app.known_hosts"
    address = attached.lab["configuration"]["guests"]["app"]["ipv4"]
    require(read_bytes(path) == f"{HOST},{address} {manifest['ssh']['app_host']}\n".encode(),
            "Replacement installed trust pin differs from public enrollment")
    return ssh_options(path, key)


def replacement_uuid(options):
    observed = ssh_run(options, HOST, "findmnt -rn -o UUID --mountpoint /", user="operator").strip()
    require(str(uuid.UUID(observed)) == observed, "Replacement root filesystem UUID missing or malformed")
    return observed


def check_replacement(attached, options, manifest):
    domain, original = attached.domain()
    require(not original and domain.isActive(), "Expected an active relationship to the replacement disk only")
    attached.assert_original_detached()
    intent = attached.record["restore"]
    proof = installed(options, attached, manifest, intent["revision"], intent["system"], replacement=True)
    require(replacement_uuid(options) == attached.record["replacement_root_uuid"],
            "Replacement root filesystem UUID changed")
    return domain, proof


def stage_replacement(attached, options, acceptance, files):
    record = attached.record
    if record["phase"] == "replacement-installed":
        record["blank_hold"] = recover_state(options, "blank", acceptance, files)
        record["phase"] = "restore-stage-pending"
        attached.save()
    if record["restore"]["exercise"] and "interrupted_restore" not in record:
        # Publish no ready gate in the interrupted invocation. The independent
        # pinned follow-up proves no writer ran and confirms exact staged bytes.
        interrupted = recover_state(options, "interrupt", acceptance, files)
        interrupted["held_readback"] = recover_state(options, "verify", acceptance, files)
        require(fixture(options, "inspect") == dict(ready=False, format=None, fence=None, records_sha256=None),
                "Fixture exposed recovered state before its ready gate")
        record["interrupted_restore"] = interrupted
        attached.save()
    record["held_restore"] = recover_state(options, "stage", acceptance, files)
    record["phase"] = "restore-staged"
    attached.save()


def start_unit(options, unit):
    ssh_run(options, HOST, shlex.join([SUDO, "-n", SYSTEMCTL, "start", unit]), user="operator")


def release_replacement(attached, options, acceptance, files):
    record = attached.record
    if record["phase"] == "restore-staged":
        record["pre_release_held"] = recover_state(options, "verify", acceptance, files)
        record["phase"] = "release-pending"
        attached.save()
    record["release_readback"] = recover_state(options, "release", acceptance, files)
    start_unit(options, "homelab-state.service")
    usable = smoke(options, record["restore"]["revision"], acceptance["files"]["records"]["sha256"],
                   state_format=acceptance["format"])
    record.update(usable_smoke=usable, usable_at=now(), phase="replacement-serving")
    record["time_to_usable_seconds"] = (datetime.fromisoformat(record["usable_at"])
                                        - datetime.fromisoformat(record["failure_started_at"])).total_seconds()
    attached.save()


def record_and_reboot(attached, options, manifest, key, acceptance, files):
    record = attached.record
    revision = record["restore"]["revision"]
    marker = record["restore"]["marker"]
    marker_bytes = (marker + "\n").encode()
    extended = hashlib.sha256(files["records"] + marker_bytes).hexdigest()
    if record["phase"] == "replacement-serving":
        _, observed = check_replacement(attached, options, manifest)
        check = smoke(options, revision, state_format=acceptance["format"])
        require(check["records_sha256"] in (acceptance["files"]["records"]["sha256"], extended),
                "Replacement contains unexpected writes before the persistence check")
        if check["records_sha256"] != extended:
            require(fixture(options, "append", marker) == {"acknowledged": marker}, "Marker write was not acknowledged")
        record["marker_smoke"] = smoke(options, revision, extended, state_format=acceptance["format"])
        require(record["marker_smoke"]["boot_id"] == observed["boot_id"], "Replacement boot changed while appending")
        record["phase"] = "replacement-rebooting"
        attached.save()
    domain, original = attached.domain()
    require(not original, "Reboot selected the original instead of the replacement")
    previous = record["marker_smoke"]["boot_id"]
    if domain.isActive():
        _, current_boot = check_replacement(attached, options, manifest)
        if current_boot["boot_id"] == previous:
            record["replacement_before_reboot"] = attached.stop_replacement(domain)
            attached.save()
    start_installed(domain, attached.replacement, "app", attached.disk, attached.site, attached.dac)
    attached.record_live(domain, "rebooted_disk")
    booted = verify_installed(attached.directory, attached.replacement, "app", manifest, key, attached.save,
                              ssh_users=ssh_users(attached.replacement))
    after = smoke(options, revision, extended, state_format=acceptance["format"])
    require(after["boot_id"] == booted["boot_id"] != previous
            and replacement_uuid(options) == record["replacement_root_uuid"],
            "New boot did not retain the restored root and synthetic append")
    start_unit(options, "homelab-backup.timer")
    record.update(reboot_smoke=after, replacement_rebooted=booted,
                  appended_marker_bytes=len(marker_bytes), phase="replacement-ready")
    attached.save()


def handback(state, attached, manifest, key):
    record = attached.record
    if record["phase"] == "replacement-ready":
        options = replacement_options(attached, manifest, key)
        domain, observed = check_replacement(attached, options, manifest)
        require(smoke(options, record["restore"]["revision"]) == record["reboot_smoke"]
                and observed["boot_id"] == record["reboot_smoke"]["boot_id"],
                "Replacement changed before verified handback")
        record["phase"] = "handback-stopping"
        attached.save()
    if record["phase"] == "handback-stopping":
        domain, original = attached.domain()
        require(not original, "Handback shutdown selected the original")
        record["replacement_offline"] = attached.stop_replacement(domain)
        record.update(replacement_shutdown_observed_at=now(), phase="handback-offline")
        attached.save()
    if record["phase"] == "handback-offline":
        domain, original = attached.domain()
        if original:
            # defineXML completed before the private record was synced.
            require(not domain.isActive(), "Original unexpectedly started during incomplete handback")
            attached.assert_original_detached(full=True)
            record["phase"] = "original-selected"
            attached.save()
        else:
            attached.return_original_definition(domain)
    require(record["phase"] in ("original-selected", "handed-back"),
            "Handback requires a verified replacement after restore and reboot; use retry to finish it")
    domain, original = attached.domain()
    require(original, "Handback did not recover the original enrolled definition")
    if record["phase"] == "handed-back":
        return
    live = attached.restart_original(domain)
    options = original_options(state, attached, manifest, key)
    # The credentials and expectation are identical to the already verified
    # original. Allow only transient cold-boot SSH readiness failures.
    deadline = time.monotonic() + 240
    intent = record["restore"]
    while True:
        try:
            observed = installed(options, attached, manifest, intent["revision"], intent["system"],
                                 replacement=False, require_booted=True)
            break
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)
    expected = record["original_serving"]
    marker = remote_json(options, ROOT_PYTHON, input_data=guest_program(guest_anchor))
    serving = smoke(options, intent["revision"], expected["fixture"]["records_sha256"],
                    state_format=expected["fixture"]["format"])
    require(marker == expected["anchor"] and serving["boot_id"] == observed["boot_id"] != expected["installed"]["boot_id"]
            and domain.XMLDesc(2) == record["original_xml"], "Original disk, marker, fixture, boot or definition changed")
    record.update(handback=dict(installed=observed, fixture=serving, anchor=marker, live_disk=live),
                  phase="handed-back", handed_back_at=now())
    attached.save()


def restore(state, args, attached, manifest, key, sources, operation):
    record = attached.record
    if "restore" not in record:
        require(args.action in ("restore", "test-recovery") and record["phase"] == "prepared",
                "No matching restore intent; prepare the replacement and use restore or test-recovery")
        descriptor = attached.lab["guests"]["app"]["installation"]["descriptor"]
        system = evaluate_artifact(artifact_selections("app", descriptor, args.revision, recovery=True)["system"])
        record["restore"] = dict(revision=args.revision, snapshot=args.snapshot, system=system,
                                 exercise=args.action == "test-recovery", marker="restored-" + uuid.uuid4().hex)
        attached.save()
    intent = record["restore"]
    require(intent["revision"] == args.revision and intent["snapshot"] == args.snapshot,
            "Restore inputs differ from the durable drill revision or snapshot")
    if args.action == "handback" or record["phase"] in ("handback-stopping", "handback-offline", "original-selected"):
        handback(state, attached, manifest, key)
        return
    if record["phase"] == "handed-back":
        require(args.action == "retry", "Drill already handed back; prepare a new blank for another restore")
        return
    if record["phase"] != "prepared":
        require(args.action == "retry", "An existing recovery is pending; use retry with the same revision and snapshot")
    acceptance, files = snapshot_payload(state, attached, manifest, args)
    require(len(files["records"]) + len(intent["marker"]) + 1 <= MAX_RECORDS,
            "Snapshot has insufficient space for the synthetic reboot check")
    if record["phase"] == "prepared":
        capture_original(state, attached, manifest, key, acceptance)
    if record["phase"] == "original-stopping":
        verify_original_before_stop(state, attached, manifest, key)
        attached.stop_original()
    if record["phase"] == "original-offline":
        attached.assert_original_detached()
        record["phase"] = "replacement-selected"
        attached.save()
    if record["phase"] == "replacement-selected":
        if "offline_fetch" not in intent:
            attached.replacement_domain()
            _, original = attached.domain()
            require(not original, "Original disk is still selected during the recovery fetch")
            attached.assert_original_detached()
            acceptance, files = snapshot_payload(state, attached, manifest, args, offline=True)
            attached.assert_original_detached()
        install_replacement(state, attached, manifest, key, sources, operation)
    options = replacement_options(attached, manifest, key)
    if record["phase"] in ("replacement-installed", "restore-stage-pending", "restore-staged", "release-pending"):
        check_replacement(attached, options, manifest)
    if record["phase"] in ("replacement-installed", "restore-stage-pending"):
        stage_replacement(attached, options, acceptance, files)
    if record["phase"] in ("restore-staged", "release-pending"):
        release_replacement(attached, options, acceptance, files)
    if record["phase"] in ("replacement-serving", "replacement-rebooting"):
        record_and_reboot(attached, options, manifest, key, acceptance, files)
    require(record["phase"] == "replacement-ready", "Replacement did not reach verified readiness")
    if intent["exercise"]:
        require("interrupted_restore" in record, "Recovery drill lacks interrupted-stage evidence")
        handback(state, attached, manifest, key)


def run(state, args):
    operation, observation = operation_context(state)
    command_revision = checkout()
    manifest, key, sources = independent_kit(state)
    lab = load_lab(state)
    require(lab is not None, "Missing enrolled lab record")
    with inspect_configuration(DISK_ARGUMENTS, state) as (inventory, site, _, _), connection() as conn:
        require(inventory is not None, "Missing enrolled disk inventory")
        validate_lab(lab, configuration(), manifest, inventory, state)
        network = lookup_network(conn, lab)
        require(network is not None and network.isActive(), "Owned NAT network must remain active")
        verify_workstation_dns(lab)
        directory, record = current(state)
        if args.action in ("prepare-blank", "test-recovery") and (record is None or record["phase"] == "handed-back"):
            directory, record = create(state, operation, lab, inventory)
        require(record is not None, "Allocate a verified replacement first with prepare-blank lab")
        report_path = directory / "record.json"

        def save():
            record.update(updated_at=now(), last_operation=operation, command_revision=command_revision)
            write_json(report_path, record)

        attached = DiskHandoff(conn, site, inventory, lab, directory, record, save)
        try:
            if args.action == "prepare-blank" or (args.action in ("test-recovery", "retry") and record["phase"] == "planned"):
                attached.prepare()
            if args.action != "prepare-blank":
                restore(state, args, attached, manifest, key, sources, operation)
            site.recheck()
            if "last_error" in record:
                del record["last_error"]
            save()
        except BaseException as error:
            record["last_error"] = dict(operation=operation, time=now(), message=type(error).__name__ + ": " + str(error)[:1024])
            save()
            raise
    phase = record["phase"]
    message = f"Lab recovery {phase}; drill {record['drill_id']}; private evidence {report_path}."
    write_observation(observation, message)
    print(json.dumps(dict(status="verified", phase=phase, evidence=str(report_path))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("prepare-blank", "status", "restore", "test-recovery", "retry", "handback"):
        entry = commands.add_parser(action)
        entry.add_argument("target", choices=("lab",))
        if action not in ("prepare-blank", "status"):
            entry.add_argument("revision")
            entry.add_argument("snapshot")
    args = parser.parse_args()
    os.umask(0o077)
    state = state_directory()
    if args.action == "status":
        with read_lock(state):
            directory, record = current(state)
            report = dict(phase="unrecorded") if record is None else dict(
                phase=record["phase"], drill_id=record["drill_id"], evidence=str(directory / "record.json"))
            print(json.dumps(report))
        return 0
    if hasattr(args, "revision"):
        require(REVISION.fullmatch(args.revision) and DIGEST.fullmatch(args.snapshot),
                "Use the full committed release revision and full payload snapshot ID")
    if os.environ.get("HOMELAB_OPERATION_ID") or os.environ.get("HOMELAB_OBSERVATION_FILE"):
        run(state, args)
        return 0
    with read_lock(state):
        journal_ready(state)
        checkout()
    intent = f"Lab recovery {args.action}"
    if hasattr(args, "revision"):
        intent += f" revision {args.revision}; snapshot {args.snapshot}"
    return subprocess.call(["bash", str(REPO / "scripts/homelab-operation.sh"), "run", "recovery-" + args.action,
                            intent, sys.executable, "-B", str(Path(__file__).resolve()), *sys.argv[1:]],
                           stdin=subprocess.DEVNULL)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError,
            libvirt.libvirtError, KeyboardInterrupt) as error:
        print(f"Lab recovery refused or needs reconciliation: {error}", file=sys.stderr)
        raise SystemExit(1)
