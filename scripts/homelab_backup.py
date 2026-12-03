"""Capture fixture state and recover only independently verifiable Restic snapshots."""

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import uuid


STATE = Path("/var/lib/homelab/state-fixture")
FENCE = STATE.with_suffix(".fence")
CURRENT_SYSTEM = Path("/run/current-system")
PAYLOAD_FILES = ("records", "format", "manifest.json")
TRIGGERS = ("manual", "scheduled", "pre-change")
PAYLOAD_TAG = "homelab-m6-payload"
ACCEPTANCE_TAG = "homelab-m6-accepted"
MANIFEST_FIELDS = {
    "schema_version", "target", "enrollment_id", "repository_id", "release",
    "created_at", "trigger", "format", "files",
}
ACCEPTANCE_FIELDS = MANIFEST_FIELDS | {"snapshot_id", "producer_exit", "backup_exit"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def full_hash(value, length=64):
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None


def iso_time():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def private_directory(path):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700, f"Expected a private owner-only directory: {path}")


def private_file(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) in (0o400, 0o600) and info.st_nlink == 1,
            f"Expected a private owner-only regular file: {path}")
    return path


def identity_file(path, validator):
    raw = private_file(path).read_text()
    value = raw.removesuffix("\n")
    require(validator(value), f"Invalid pinned identity in {path}")
    return value


def enrollment_id(value):
    return isinstance(value, str) and re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", value,
    ) is not None


def write_json(path, value):
    with path.open("x", encoding="utf-8") as file:
        file.write(json.dumps(value, sort_keys=True) + "\n")
        file.flush()
        os.fsync(file.fileno())


def json_file(path):
    with path.open("rb") as file:
        data = file.read(32769)
    require(len(data) <= 32768, f"Oversized backup metadata: {path.name}")
    result = json.loads(data)
    require(isinstance(result, dict), f"Expected backup metadata object: {path.name}")
    return result


def subprocess_environment():
    return {"PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(Path.home()), "LC_ALL": "C"}


class Repository:
    def __init__(self, ssh_config, password_file, expected_id, log=None):
        self.expected_id = expected_id
        self.log = log
        ssh_command = shlex.join(["ssh", "-F", str(ssh_config), "-s", "homelab-backup", "sftp"])
        self.command = [
            "restic", "--repo", "sftp:homelab-backup:/repository", "--password-file", str(password_file),
            "--no-cache", "-o", f"sftp.command={ssh_command}",
        ]

    def run(self, *args, cwd=None):
        result = subprocess.run(
            [*self.command, *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
            env=subprocess_environment(), timeout=300,
        )
        if self.log is not None:
            self.log.write(f"restic {args[0]} exited {result.returncode}\n")
            self.log.write(result.stderr.decode(errors="replace"))
            self.log.flush()
        if result.returncode:
            if self.log is None:
                print(result.stderr.decode(errors="replace").rstrip(), file=sys.stderr)
            if args[0] == "backup" and self.log is not None:
                self.log.write(result.stdout.decode(errors="replace"))
            raise ValueError(f"Restic {args[0]} exited {result.returncode}")
        return result.stdout

    def identity(self):
        value = json.loads(self.run("cat", "config")).get("id")
        require(full_hash(value) and (self.expected_id is None or value == self.expected_id),
                "Restic repository does not match the pinned config ID")
        return value

    def checked(self, *args, cwd=None):
        require(self.expected_id is not None, "A pinned Restic config ID is required")
        self.identity()
        result = self.run(*args, cwd=cwd)
        self.identity()
        return result

    def backup(self, directory, names, *tags):
        output = self.checked("backup", "--json", "--host", "app.lab.test", "--force",
                              "--tag", ",".join(tags), "--", *names, cwd=directory)
        summaries = [event for event in map(json.loads, output.splitlines())
                     if event.get("message_type") == "summary"]
        require(len(summaries) == 1 and full_hash(summaries[0].get("snapshot_id")),
                "Restic backup did not report one full snapshot ID")
        return summaries[0]["snapshot_id"]

    def snapshots(self, tag):
        result = json.loads(self.checked("snapshots", "--json", "--tag", tag))
        require(isinstance(result, list) and all(isinstance(item, dict) and full_hash(item.get("id"))
                                                 for item in result), "Invalid Restic snapshot list")
        return result

    def restore(self, snapshot, directory, expected_names, expected_tags):
        output = self.checked("ls", "--json", snapshot)
        entries = [json.loads(line) for line in output.splitlines()]
        require(entries and (entries[0].get("id") == snapshot or entries[0].get("snapshot_id") == snapshot)
                and sorted(entries[0].get("tags", [])) == sorted(expected_tags)
                and entries[0].get("hostname") == "app.lab.test", "Snapshot identity or tags differ")
        paths = {f"/{name}" for name in expected_names}
        require(len(entries[1:]) == len(paths) and {entry.get("path") for entry in entries[1:]} == paths
                and all(entry.get("type") == "file" for entry in entries[1:]),
                "Restic snapshot does not contain exactly the expected regular files")
        self.checked("restore", "--verify", "--target", str(directory), snapshot)
        require({path.name for path in directory.iterdir()} == set(expected_names),
                "Restored files differ from the expected payload")
        for name in expected_names:
            path = directory / name
            require(stat.S_ISREG(path.lstat().st_mode), f"Restored {name} is not a regular file")
            path.chmod(0o600)


def file_record(path):
    require(stat.S_ISREG(path.lstat().st_mode), f"Expected a regular payload file: {path.name}")
    with path.open("rb") as file:
        return {"size_bytes": os.fstat(file.fileno()).st_size, "sha256": hashlib.file_digest(file, "sha256").hexdigest()}


def format_number(path):
    require(stat.S_ISREG(path.lstat().st_mode), "Fixture format is not a regular file")
    with path.open("rb") as file:
        raw = file.read(3)
    require(raw in (b"1\n", b"2\n"), "Unexpected fixture state format")
    return int(raw)


def manifest_fields(repository, enrollment, value):
    require(type(value.get("schema_version")) is int and value["schema_version"] == 1
            and value.get("target") == "lab" and value.get("enrollment_id") == enrollment
            and value.get("repository_id") == repository.expected_id
            and full_hash(value.get("release"), 40) and value.get("trigger") in TRIGGERS
            and type(value.get("format")) is int and value["format"] in (1, 2), "Invalid backup manifest identity")
    timestamp = value.get("created_at")
    require(isinstance(timestamp, str) and dt.datetime.fromisoformat(timestamp).utcoffset() == dt.timedelta(0),
            "Invalid backup manifest timestamp")
    files = value.get("files")
    require(isinstance(files, dict) and set(files) == {"records", "format"}
            and all(isinstance(record, dict) and set(record) == {"size_bytes", "sha256"}
                    and type(record["size_bytes"]) is int and record["size_bytes"] >= 0
                    and full_hash(record["sha256"]) for record in files.values()), "Invalid backup manifest checksums")


def verify_payload(directory, expected):
    actual = json_file(directory / "manifest.json")
    require(set(actual) == MANIFEST_FIELDS and actual == expected, "Restored manifest differs from acceptance")
    require(format_number(directory / "format") == expected["format"], "Restored fixture format differs")
    require({name: file_record(directory / name) for name in ("records", "format")} == expected["files"],
            "Restored fixture bytes differ from the manifest checksums")


def read_acceptance(repository, enrollment, marker_id, snapshot_id, directory):
    repository.restore(marker_id, directory, ("acceptance.json",), (ACCEPTANCE_TAG, f"snapshot-{snapshot_id}"))
    result = json_file(directory / "acceptance.json")
    require(set(result) == ACCEPTANCE_FIELDS and result["snapshot_id"] == snapshot_id
            and type(result["producer_exit"]) is int and result["producer_exit"] == 0
            and type(result["backup_exit"]) is int and result["backup_exit"] == 0, "Invalid backup acceptance marker")
    manifest_fields(repository, enrollment, result)
    return result


def installed_release(enrollment):
    system = CURRENT_SYSTEM.resolve(strict=True)
    require(system.parent == Path("/nix/store"), "Active release is outside the Nix store")
    marker = json_file(system / "etc/homelab-release.json")
    require(marker.get("schema_version") == 1 and marker.get("target") == "lab" and marker.get("role") == "app"
            and marker.get("enrollment_id") == enrollment and full_hash(marker.get("revision"), 40),
            "Active release differs from the enrolled app")
    return system, marker["revision"]


def fixture_ready():
    path = STATE / "ready"
    require(path.is_file() and not path.is_symlink() and path.stat().st_uid == 0
            and path.stat().st_size == 6 and path.read_bytes() == b"ready\n",
            "State fixture is not ready")


def export_payload(directory, trigger, log):
    fixture_ready()
    fence = private_file(FENCE).read_bytes() if trigger == "pre-change" else None
    if fence is None:
        require(not FENCE.exists() and not FENCE.is_symlink(), "Fixture writers are fenced for a state change")
    else:
        require(fence.endswith(b"\n") and 1 < len(fence) <= 256, "Expected the active fixture writer fence")
    producer = subprocess.run(["homelab-state", "export", str(directory)], stdin=subprocess.DEVNULL,
                              stdout=log, stderr=log, env=subprocess_environment(), timeout=120)
    log.write(f"Fixture export exited {producer.returncode}\n")
    require(producer.returncode == 0, "Fixture export failed")
    require({path.name for path in directory.iterdir()} == {"records", "format"}, "Fixture export is incomplete")
    fixture_ready()
    if fence is None:
        require(not FENCE.exists() and not FENCE.is_symlink(), "Fixture writers became fenced during export")
    else:
        require(private_file(FENCE).read_bytes() == fence, "Fixture writer fence changed during the pre-change export")
    return fence


def capture(args, run, repository):
    system, release = installed_release(args.enrollment_id)
    created_at = iso_time()
    with tempfile.TemporaryDirectory(prefix="stage-", dir=run) as temporary:
        stage = Path(temporary)
        payload = stage / "payload"
        payload.mkdir(mode=0o700)
        fence = export_payload(payload, args.trigger, repository.log)
        require(installed_release(args.enrollment_id) == (system, release), "App release changed during state export")
        manifest = {
            "schema_version": 1, "target": "lab", "enrollment_id": args.enrollment_id,
            "repository_id": repository.expected_id, "release": release, "created_at": created_at,
            "trigger": args.trigger, "format": format_number(payload / "format"),
            "files": {name: file_record(payload / name) for name in ("records", "format")},
        }
        manifest_fields(repository, args.enrollment_id, manifest)
        write_json(payload / "manifest.json", manifest)
        snapshot_id = repository.backup(payload, PAYLOAD_FILES, PAYLOAD_TAG, args.trigger)
        readback = stage / "readback"
        readback.mkdir(mode=0o700)
        repository.restore(snapshot_id, readback, PAYLOAD_FILES, (PAYLOAD_TAG, args.trigger))
        verify_payload(readback, manifest)
        if fence is not None:
            require(private_file(FENCE).read_bytes() == fence,
                    "Fixture writer fence changed before pre-change backup acceptance")
        marker = stage / "marker"
        marker.mkdir(mode=0o700)
        acceptance = dict(manifest, snapshot_id=snapshot_id, producer_exit=0, backup_exit=0)
        write_json(marker / "acceptance.json", acceptance)
        marker_id = repository.backup(marker, ("acceptance.json",), ACCEPTANCE_TAG, f"snapshot-{snapshot_id}")
        marker_readback = stage / "marker-readback"
        marker_readback.mkdir(mode=0o700)
        require(read_acceptance(repository, args.enrollment_id, marker_id, snapshot_id, marker_readback) == acceptance,
                "Restored acceptance marker differs")
        return dict(acceptance, acceptance_snapshot_id=marker_id)


def snapshot(args):
    require(os.geteuid() == 0 and enrollment_id(args.enrollment_id), "Root and an enrolled app are required")
    private_directory(args.state_dir)
    run = args.state_dir / "runs" / uuid.uuid4().hex
    run.parent.mkdir(mode=0o700, exist_ok=True)
    private_directory(run.parent)
    run.mkdir(mode=0o700)
    with (run / "run.log").open("x", encoding="utf-8", buffering=1) as log:
        try:
            lock = args.state_dir / "lock"
            fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "r+b"):
                private_file(lock)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                expected_id = identity_file(args.state_dir / "repository_id", full_hash)
                password_file = private_file(args.password_file.resolve(strict=True))
                repository = Repository(args.ssh_config, password_file, expected_id, log)
                result = capture(args, run, repository)
                write_json(run / "acceptance.json", result)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            log.write(f"{error}\n")
            raise ValueError(f"{error}; private diagnostics: {run / 'run.log'}") from error
    print(json.dumps(result, sort_keys=True))


def operator_repository(args):
    directory = args.config.absolute()
    private_directory(directory)
    enrollment = identity_file(directory / "enrollment_id", enrollment_id)
    pin = directory / "repository_id"
    pinned = pin.exists() or pin.is_symlink()
    if args.action == "repository-init":
        require(not pinned, "Repository initialization refused while a pin is present")
    expected_id = identity_file(pin, full_hash) if pinned else None
    require(expected_id is not None or args.action in ("repository-init", "repository-id"),
            "A pinned Restic config ID is required")
    return Repository(private_file(directory / "ssh_config"), private_file(directory / "restic_password"),
                      expected_id), enrollment


def fetch(repository, enrollment, snapshot_id, destination):
    require(full_hash(snapshot_id), "Expected a full payload snapshot ID")
    private_directory(destination)
    require(not any(destination.iterdir()), "Restore destination must be empty")
    tag = f"snapshot-{snapshot_id}"
    found = repository.snapshots(f"{ACCEPTANCE_TAG},{tag}")
    require(len(found) == 1, "Expected exactly one acceptance marker for the payload snapshot")
    marker_id = found[0]["id"]
    with tempfile.TemporaryDirectory(prefix=".homelab-fetch-", dir=destination.parent) as temporary:
        marker = Path(temporary) / "marker"
        marker.mkdir(mode=0o700)
        acceptance = read_acceptance(repository, enrollment, marker_id, snapshot_id, marker)
        stage = Path(temporary) / "payload"
        stage.mkdir(mode=0o700)
        repository.restore(snapshot_id, stage, PAYLOAD_FILES, (PAYLOAD_TAG, acceptance["trigger"]))
        manifest = {key: acceptance[key] for key in MANIFEST_FIELDS}
        verify_payload(stage, manifest)
        private_directory(destination)
        require(not any(destination.iterdir()), "Restore destination changed during fetch")
        stage.replace(destination)
    return dict(acceptance, acceptance_snapshot_id=marker_id)


def list_accepted(repository, enrollment):
    result = []
    with tempfile.TemporaryDirectory(prefix="homelab-acceptance-") as temporary:
        for entry in repository.snapshots(ACCEPTANCE_TAG):
            tags = entry.get("tags", [])
            references = [tag.removeprefix("snapshot-") for tag in tags if tag.startswith("snapshot-")]
            require(len(references) == 1 and full_hash(references[0]), "Invalid acceptance snapshot tag")
            with tempfile.TemporaryDirectory(dir=temporary) as marker:
                acceptance = read_acceptance(repository, enrollment, entry["id"], references[0], Path(marker))
            result.append(dict(acceptance, acceptance_snapshot_id=entry["id"]))
    require(len({item["snapshot_id"] for item in result}) == len(result), "Ambiguous backup acceptance markers")
    return sorted(result, key=lambda item: (item["created_at"], item["snapshot_id"]))


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    for name in ("repository-init", "repository-id", "fetch", "list"):
        command = subparsers.add_parser(name)
        command.add_argument("--config", required=True, type=Path)
        if name == "fetch":
            command.add_argument("snapshot_id")
            command.add_argument("destination", type=Path)
    command = subparsers.add_parser("snapshot")
    command.add_argument("--state-dir", required=True, type=Path)
    command.add_argument("--ssh-config", required=True, type=Path)
    command.add_argument("--password-file", required=True, type=Path)
    command.add_argument("--enrollment-id", required=True)
    command.add_argument("trigger", choices=TRIGGERS)
    return parser.parse_args()


def main():
    os.umask(0o077)
    args = arguments()
    try:
        if args.action == "snapshot":
            snapshot(args)
            return 0
        repository, enrollment = operator_repository(args)
        if args.action == "repository-init":
            repository.run("init")
        if args.action in ("repository-init", "repository-id"):
            print(repository.identity())
        elif args.action == "fetch":
            result = fetch(repository, enrollment, args.snapshot_id, args.destination.absolute())
            print(json.dumps(result, sort_keys=True))
        else:
            print(json.dumps(list_accepted(repository, enrollment), sort_keys=True))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Homelab backup refused or failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
