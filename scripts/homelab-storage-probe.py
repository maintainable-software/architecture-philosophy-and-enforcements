"""Journal-owned, synthetic storage proof. Never operates on a host block device."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import signal
import stat
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET


REPO = Path(__file__).resolve().parent.parent
VIRSH = ("virsh", "--connect", "qemu:///system")
SIZE = 256 * 1024**2
LOG_LIMIT = 1024**2
OWNER_NS = "urn:nixos-homelab:storage-probe"
CHECKS = (
    "mount-recheck", "private-modes-before", "private-modes-after", "offline-open-before", "exclusive-lock",
    "guest-write", "guest-verify", "cold-boots", "sparse-growth", "image-integrity",
    "offline-open-after", "unrelated-uid-denial", "cleanup",
)


class Failed(RuntimeError):
    """An executed check observed behavior that does not meet its requirement."""


def command(*args, timeout=30, check=True):
    result = subprocess.run(
        [str(arg) for arg in args], stdin=subprocess.DEVNULL, capture_output=True,
        text=True, timeout=timeout, env={**os.environ, "LC_ALL": "C"},
        # Retain the journal lock while a local child outlives this supervisor.
        pass_fds=(9,),
    )
    if check and result.returncode:
        raise RuntimeError(f"{args[0]} exited {result.returncode}: "
                           f"{(result.stderr + result.stdout)[-4096:]}")
    return result


def file_identity(path):
    info = path.lstat()
    return dict(device=info.st_dev, inode=info.st_ino, uid=info.st_uid, gid=info.st_gid,
                mode=stat.S_IMODE(info.st_mode), kind=stat.S_IFMT(info.st_mode),
                size=info.st_size, allocated=info.st_blocks * 512)


def mounted(path):
    parent = path
    while not parent.exists():
        parent = parent.parent
    return json.loads(command(
        "findmnt", "--json", "--target", parent,
        "--output", "TARGET,SOURCE,FSTYPE,MAJ:MIN,FSROOT,OPTIONS",
    ).stdout)["filesystems"][0]


class Probe:
    def __init__(self, args):
        self.args = args
        self.run_id = os.environ["HOMELAB_OPERATION_ID"]
        self.observation = Path(os.environ["HOMELAB_OBSERVATION_FILE"])
        self.report_dir = self.observation.parent / "storage-probe"
        self.report_dir.mkdir(mode=0o700)
        if stat.S_IMODE(self.report_dir.stat().st_mode) != 0o700:
            raise RuntimeError("Operator state cannot enforce a private report directory.")
        self.token = uuid.uuid4().hex
        self.serial = "hp" + self.token[:18]
        self.disk_dir = args.image_dir / f".probe-{self.token}"
        self.disk = self.disk_dir / "disk.qcow2"
        self.resources = []
        self.domains = []
        self.data = dict(
            operation_id=self.run_id, revision=args.revision, status="running",
            worktree=args.worktree, token=self.token, serial=self.serial,
            image=str(self.disk), virtual_bytes=SIZE, expected_mount=args.mount,
            operator_uid=os.geteuid(), operator_gid=os.getegid(),
            resources=self.resources, domains=self.domains,
            checks={name: {"status": "unavailable", "detail": "Not reached."} for name in CHECKS},
        )
        self.save()

    def save(self):
        temporary = self.report_dir / "report.next"
        with temporary.open("w") as stream:
            json.dump(self.data, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.report_dir / "report.json")

    def check(self, name, action, *args):
        try:
            observation = action(*args)
            result = dict(status="passed", observation=observation)
        except InterruptedError:
            raise
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired, ET.ParseError) as error:
            result = dict(status="failed" if isinstance(error, Failed) else "unavailable",
                          detail=str(error))
            observation = None
        self.data["checks"][name] = result
        self.save()
        print(f"[{result['status'].upper()}] {name}: "
              f"{result.get('detail', 'observed; see private report')}", flush=True)
        return observation

    def recheck_mount(self, needs_space=True):
        current = mounted(self.args.image_dir)
        if current != self.args.mount or current["target"] == "/":
            raise RuntimeError("Selected mount changed or resolves to root; no image write allowed.")
        if self.args.image_dir.resolve() != self.args.image_dir:
            raise RuntimeError("Image directory changed resolution since diagnostics.")
        space = os.statvfs(Path(current["target"]))
        if needs_space and space.f_bavail * space.f_frsize < 512 * 1024**2:
            raise RuntimeError("The selected volume has less than 512 MiB available.")
        return current

    def own(self, path):
        item = dict(path=str(path), identity=file_identity(path))
        self.resources.append(item)
        self.save()
        return item

    def same_file(self, item):
        current = file_identity(Path(item["path"]))
        if any(current[key] != item["identity"][key] for key in ("device", "inode", "kind")):
            raise RuntimeError(f"Ownership identity changed at {item['path']}; refusing to touch it.")
        return current

    def make_directory(self, path):
        # Record each newly created ancestor; cleanup uses rmdir, never recursion.
        missing = []
        parent = path
        while not parent.exists():
            missing.append(parent)
            parent = parent.parent
        for directory in reversed(missing):
            self.recheck_mount()
            directory.mkdir(mode=0o700)
            self.own(directory)

    def artifact(self):
        self.data["preparation_report"] = str(self.observation.parent / "storage-preparation.json")
        self.save()
        result = subprocess.run(
            ["python3", "-B", str(REPO / "scripts/homelab-storage-prepare.py")],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, timeout=1800, pass_fds=(9,),
        )
        if result.returncode:
            raise RuntimeError(f"Guest preparation exited {result.returncode}; see the preparation report.")
        value = result.stdout.strip()
        path = Path(value)
        if not path.is_relative_to("/nix/store") or not all(
            (path / name).is_file() for name in ("kernel", "initrd", "dac-control.raw")
        ):
            raise RuntimeError("Preparation did not return the pinned kernel/initrd artifact.")
        self.data["artifact"] = str(path)
        self.save()
        return path

    def create_disk(self):
        if self.disk_dir.exists() or self.disk_dir.is_symlink():
            raise RuntimeError("Unique probe directory already exists; refusing to reuse it.")
        self.make_directory(self.disk_dir)
        self.recheck_mount()
        descriptor = os.open(self.disk, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            self.disk_resource = self.own(self.disk)
        finally:
            os.close(descriptor)
        command("qemu-img", "create", "-f", "qcow2", "-o", "preallocation=off,lazy_refcounts=off",
                self.disk, str(SIZE))
        self.data["initial_image"] = self.same_file(self.disk_resource)
        self.save()

    def modes(self):
        directory, disk = file_identity(self.disk_dir), self.same_file(self.disk_resource)
        self.data["requested_modes"] = {"directory": "0700", "disk": "0600"}
        self.data["observed_modes"] = {"directory": directory, "disk": disk}
        if directory["mode"] != 0o700 or disk["mode"] != 0o600:
            raise Failed("The selected filesystem did not enforce directory 0700 / disk 0600.")
        if directory["uid"] != os.geteuid() or disk["uid"] != os.geteuid():
            raise Failed("The private directory or disk no longer belongs to the operator.")
        return self.data["observed_modes"]

    def offline_open(self):
        self.same_file(self.disk_resource)
        # qemu-io defaults to a write-capable open. 'quit' never writes guest data.
        result = command("qemu-io", "-f", "qcow2", "-c", "quit", self.disk)
        return dict(returncode=result.returncode, command="qemu-io -f qcow2 -c quit IMAGE")

    def live_lock(self):
        if self.data["checks"]["offline-open-before"]["status"] != "passed":
            raise RuntimeError("The same write-capable offline open has not succeeded.")
        result = command("qemu-io", "-f", "qcow2", "-c", "quit", self.disk, check=False)
        output = result.stderr + result.stdout
        if not result.returncode:
            raise Failed("A second write-capable open succeeded while QEMU held the image.")
        if not re.search(r'Failed to get (?:shared )?"write" lock', output, re.IGNORECASE):
            raise RuntimeError(f"Open failed without a lock-specific refusal: {output[-4096:]}")
        return dict(returncode=result.returncode, refusal=output[-4096:])

    def domain(self, purpose, disk, artifact=None, uid=None, gid=None):
        item = dict(uuid=str(uuid.uuid4()), name=f"homelab-probe-{self.token[:16]}-{purpose}",
                    disk=str(disk), purpose=purpose)
        root = ET.Element("domain", type="kvm")
        ET.SubElement(root, "name").text = item["name"]
        ET.SubElement(root, "uuid").text = item["uuid"]
        metadata = ET.SubElement(root, "metadata")
        ET.SubElement(metadata, f"{{{OWNER_NS}}}probe", run=self.run_id, token=self.token)
        ET.SubElement(root, "memory", unit="MiB").text = "512"
        ET.SubElement(root, "vcpu").text = "1"
        os_node = ET.SubElement(root, "os")
        ET.SubElement(os_node, "type", arch="x86_64", machine="pc").text = "hvm"
        if artifact:
            ET.SubElement(os_node, "kernel").text = str(artifact / "kernel")
            ET.SubElement(os_node, "initrd").text = str(artifact / "initrd")
            ET.SubElement(os_node, "cmdline").text = (
                f"console=ttyS0,115200 panic=1 quiet rdinit=/init probe.phase={purpose} "
                f"probe.serial={self.serial} probe.marker={self.token}"
            )
        for event in ("on_poweroff", "on_reboot", "on_crash"):
            ET.SubElement(root, event).text = "destroy"
        if uid is not None:
            security = ET.SubElement(root, "seclabel", type="static", model="dac", relabel="no")
            ET.SubElement(security, "label").text = f"+{uid}:+{gid}"
        devices = ET.SubElement(root, "devices")
        image = ET.SubElement(devices, "disk", type="file", device="disk")
        ET.SubElement(image, "driver", name="qemu", type="qcow2" if artifact else "raw",
                      cache="writeback")
        source = ET.SubElement(image, "source", file=str(disk))
        ET.SubElement(source, "seclabel", model="dac", relabel="no")
        ET.SubElement(image, "target", dev="vda", bus="virtio")
        ET.SubElement(image, "serial").text = self.serial
        if purpose != "write":
            ET.SubElement(image, "readonly")
        ET.SubElement(devices, "memballoon", model="none")
        if artifact:
            log = self.report_dir / f"{purpose}.serial.log"
            log.touch(mode=0o600, exist_ok=False)
            serial = ET.SubElement(devices, "serial", type="file")
            source = ET.SubElement(serial, "source", path=str(log), append="off")
            ET.SubElement(source, "seclabel", model="dac", relabel="no")
            ET.SubElement(serial, "target", port="0")
            item["serial_log"] = str(log)
        xml = self.report_dir / f"{purpose}.xml"
        xml.write_text(ET.tostring(root, encoding="unicode"))
        item["xml"] = str(xml)
        self.domains.append(item)
        self.save()  # The UUID and path are durable before libvirt sees them.
        return item

    def live_domain(self, item):
        listed = command(*VIRSH, "list", "--all", "--uuid").stdout.split()
        if item["uuid"] not in listed:
            return None
        root = ET.fromstring(command(*VIRSH, "dumpxml", item["uuid"]).stdout)
        owner = root.find(f"./metadata/{{{OWNER_NS}}}probe")
        disks = [node.get("file") for node in root.findall("./devices/disk/source")]
        if (root.findtext("uuid") != item["uuid"] or root.findtext("name") != item["name"]
                or owner is None or owner.get("token") != self.token
                or owner.get("run") != self.run_id or disks != [item["disk"]]
                or root.findall("./devices/interface") or root.findall("./devices/filesystem")):
            raise RuntimeError("Domain ownership or isolation changed; refusing to operate on it.")
        return root

    def process_identity(self, item):
        matches = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                args = (entry / "cmdline").read_bytes().split(b"\0")
                if b"-uuid" not in args or args[args.index(b"-uuid") + 1].decode() != item["uuid"]:
                    continue
                values = dict(line.split(":", 1) for line in (entry / "status").read_text().splitlines())
                matches.append(dict(pid=int(entry.name), uid=values["Uid"].split(),
                                    gid=values["Gid"].split(), groups=values["Groups"].split(),
                                    capabilities=values["CapEff"].strip()))
            except (OSError, IndexError, KeyError, UnicodeError):
                continue
        if len(matches) != 1:
            raise RuntimeError("Cannot establish the actual QEMU process UID/GID unambiguously.")
        item["process"] = matches[0]
        root = self.live_domain(item)
        if root is None:
            raise RuntimeError("The QEMU process disappeared during identity inspection.")
        item["security_labels"] = [ET.tostring(node, encoding="unicode")
                                   for node in root.findall("seclabel")]
        item["runtime"] = dict(type=root.get("type"), emulator=root.findtext("./devices/emulator"),
                               no_interfaces=not root.findall("./devices/interface"),
                               no_shared_filesystems=not root.findall("./devices/filesystem"))
        if root.get("type") != "kvm":
            raise RuntimeError("The running domain is not a KVM domain.")
        self.save()
        return matches[0]

    def stop(self, item):
        if self.live_domain(item) is not None:
            command(*VIRSH, "destroy", item["uuid"])
        if self.live_domain(item) is not None:
            raise RuntimeError("Disposable domain remains active after destroy.")
        item["absent_after_cleanup"] = True
        self.save()

    def boot(self, phase, artifact):
        self.recheck_mount()
        self.same_file(self.disk_resource)
        item = self.domain(phase, self.disk, artifact)
        log = Path(item["serial_log"])
        try:
            command(*VIRSH, "create", item["xml"], "--paused")
            self.process_identity(item)
            if phase == "write":
                self.check("exclusive-lock", self.live_lock)
            command(*VIRSH, "resume", item["uuid"])
            deadline = time.monotonic() + 150
            while self.live_domain(item) is not None:
                if log.stat().st_size > LOG_LIMIT or time.monotonic() >= deadline:
                    raise RuntimeError("Guest exceeded the 150 second / 1 MiB serial output bound.")
                time.sleep(0.25)
            output = log.read_text(errors="replace")[:LOG_LIMIT]
            item["shutdown_observed"] = True
            if "HOMELAB_PROBE FAIL " in output:
                raise Failed("Guest rejected a fixture check; inspect the bounded serial log.")
            expected_hash = hashlib.sha256(bytes([0xA5]) * (16 * 1024**2)).hexdigest()
            proof = re.search(
                rf"^HOMELAB_PROBE PASS phase={phase} marker={self.token} "
                rf"sha256={expected_hash} boot_id=([0-9a-f-]{{36}})\r?$", output, re.MULTILINE,
            )
            if not proof:
                raise RuntimeError("Guest shut down without the expected persistence proof.")
            boot_id = str(uuid.UUID(proof[1]))
            identity = (f"HOMELAB_PROBE identity phase={phase} serial={self.serial} "
                        f"sectors=524288 boot_id={boot_id}")
            if identity not in output or (phase == "write" and
                    f"HOMELAB_PROBE blank serial={self.serial} bytes={SIZE}" not in output):
                raise Failed("Guest did not prove the expected disk identity, size and blank state.")
            return dict(boot_id=boot_id, marker=self.token, payload_sha256=expected_hash,
                        domain_uuid=item["uuid"], serial_log=str(log))
        finally:
            self.stop(item)
            # The guest contains only synthetic data. Bound retained diagnostic
            # output even after a broken guest floods its serial port.
            if log.stat().st_size > LOG_LIMIT:
                with log.open("r+b") as stream:
                    stream.truncate(LOG_LIMIT)

    def cold_boots(self, written, verified):
        if not written or not verified:
            raise RuntimeError("Both guest phases must pass before comparing boot IDs.")
        if written["boot_id"] == verified["boot_id"]:
            raise Failed("The two guests reported the same kernel boot ID.")
        return [written["boot_id"], verified["boot_id"]]

    def inspect_image(self):
        self.same_file(self.disk_resource)
        info = json.loads(command("qemu-img", "info", "--output=json", self.disk).stdout)
        extents = json.loads(command("qemu-img", "map", "--output=json", self.disk).stdout)
        check = command("qemu-img", "check", "--output=json", "-f", "qcow2", self.disk, check=False)
        self.data["offline_image"] = dict(info=info, extents=extents,
                                          check_output=check.stdout[-8192:], check_exit=check.returncode)
        if check.returncode:
            raise Failed(f"Offline qemu-img check failed: {check.stderr[-4096:]}")
        if info.get("format") != "qcow2" or info.get("virtual-size") != SIZE or "backing-filename" in info:
            raise Failed("Image format, size or standalone identity changed.")
        return self.data["offline_image"]

    def sparse_growth(self):
        initial = self.data["initial_image"]["allocated"]
        final = self.same_file(self.disk_resource)["allocated"]
        self.data["allocated_bytes"] = dict(initial=initial, final=final)
        if not initial < final < SIZE:
            raise Failed(f"Expected sparse growth below {SIZE} bytes; observed {initial} -> {final}.")
        return self.data["allocated_bytes"]

    def unrelated_uid(self, artifact):
        nobody = pwd.getpwnam("nobody")
        owner = self.same_file(self.disk_resource)
        if nobody.pw_uid in (0, os.geteuid(), owner["uid"]) or nobody.pw_gid == owner["gid"]:
            raise RuntimeError("The host nobody identity is not unrelated to the protected image owner.")
        # A 4 KiB public store fixture gives the unrelated process a real readable
        # control even when every ancestor of the candidate directory is private.
        # Never widen the candidate or assume write access to its mount root.
        control = (artifact / "dac-control.raw").resolve()
        control_info = file_identity(control)
        if (not control.is_relative_to("/nix/store") or control_info["kind"] != stat.S_IFREG
                or control_info["size"] != 4096 or not (control_info["mode"] & 0o004)):
            raise RuntimeError("The public DAC control is not a world-readable 4 KiB store fixture.")
        item = self.domain("dac-control", control, uid=nobody.pw_uid, gid=nobody.pw_gid)
        try:
            command(*VIRSH, "create", item["xml"], "--paused")
            actual = self.process_identity(item)
            if (any(int(value) != nobody.pw_uid for value in actual["uid"])
                    or any(int(value) != nobody.pw_gid for value in actual["gid"])
                    or int(actual["capabilities"], 16) != 0
                    or str(owner["gid"]) in actual["groups"]):
                raise RuntimeError("Control QEMU does not have the requested unrelated, unprivileged identity.")
            self.data["access_control"] = dict(identity=actual, control=file_identity(control),
                                                control_mount=mounted(control), image_mount=mounted(self.disk))
            # QMP executes the open in the already observed QEMU process. A failed
            # domain start or a directory mode observation alone is not this proof.
            request = json.dumps({"execute": "blockdev-add", "arguments": {
                "driver": "file", "filename": str(self.disk), "node-name": "protected-probe",
                "read-only": True,
            }})
            result = command(*VIRSH, "qemu-monitor-command", item["uuid"], request, check=False)
            try:
                reply = json.loads(result.stdout)
            except ValueError as error:
                raise RuntimeError(f"QMP open could not run: {result.stderr[-4096:]}") from error
            self.data["access_control"]["reply"] = reply
            if "return" in reply:
                raise Failed("Actual unrelated-UID QEMU opened the protected image: access is not private.")
            description = reply.get("error", {}).get("desc", "")
            if str(self.disk) not in description or "Permission denied" not in description:
                raise RuntimeError(f"QMP did not report EACCES for the protected image: {description}")
            return self.data["access_control"]
        finally:
            self.stop(item)

    def cleanup(self):
        errors = []
        for item in self.domains:
            try:
                self.stop(item)
            except (OSError, RuntimeError, subprocess.TimeoutExpired, ET.ParseError) as error:
                errors.append(str(error))
        # Never unlink a disk while a domain may still own it.
        if errors:
            raise RuntimeError("Domain cleanup incomplete; keep owned files: " + "; ".join(errors))
        if self.resources:
            self.recheck_mount(needs_space=False)
        for item in reversed(self.resources):
            path = Path(item["path"])
            try:
                if item.get("removed"):
                    continue
                identity = self.same_file(item)
                if identity["kind"] == stat.S_IFDIR:
                    path.rmdir()
                elif identity["kind"] == stat.S_IFREG:
                    path.unlink()
                else:
                    raise RuntimeError("Unexpected resource type; refusing cleanup.")
                item["removed"] = True
                self.save()
            except (OSError, RuntimeError) as error:
                errors.append(str(error))
        if errors:
            raise RuntimeError("Exact-path cleanup incomplete: " + "; ".join(errors))
        return dict(domains_absent=True, owned_files_removed=True)

    def run(self):
        try:
            if self.check("mount-recheck", self.recheck_mount) is None:
                return
            artifact = self.artifact()
            self.create_disk()
            self.check("private-modes-before", self.modes)
            self.check("offline-open-before", self.offline_open)
            written = self.check("guest-write", self.boot, "write", artifact)
            verified = self.check("guest-verify", self.boot, "verify", artifact) if written else None
            self.check("cold-boots", self.cold_boots, written, verified)
            self.check("offline-open-after", self.offline_open)
            self.check("image-integrity", self.inspect_image)
            self.check("sparse-growth", self.sparse_growth)
            self.check("unrelated-uid-denial", self.unrelated_uid, artifact)
            # Confirm libvirt's disk relabel=no preserved requested owner/modes.
            self.check("private-modes-after", self.modes)
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            self.data["interruption_or_setup_error"] = str(error)
            print(f"[UNAVAILABLE] Probe interrupted or could not start: {error}", flush=True)
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            self.check("cleanup", self.cleanup)
            passed = ("interruption_or_setup_error" not in self.data and all(
                value["status"] == "passed" for value in self.data["checks"].values()
            ))
            self.data["status"] = "passed" if passed else "not-accepted"
            self.save()
            self.observation.write_text(
                f"Storage probe {self.data['status']}; revision {self.args.revision}; "
                f"run {self.run_id}; image {self.disk}; report {self.report_dir / 'report.json'}.\n"
            )
            print(f"[INFO] Private probe report: {self.report_dir / 'report.json'}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image-dir", type=Path, required=True)
    parser.add_argument("--mount", type=json.loads, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--worktree", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if not os.environ.get("HOMELAB_OPERATION_ID") or not os.environ.get("HOMELAB_OBSERVATION_FILE"):
        parser.error("Enter through just doctor and its operation journal.")
    os.fstat(9)  # The journal's inherited lock must exist before any probe write.
    if (not args.image_dir.is_absolute() or args.image_dir.is_relative_to(REPO)
            or args.image_dir.is_relative_to("/nix/store") or args.image_dir.resolve() != args.image_dir
            or args.mount["target"] == "/"):
        parser.error("Use an absolute, mounted image directory outside the checkout, Nix store and root.")
    probe = Probe(args)

    def interrupt(signum, _frame):
        raise InterruptedError(f"Received signal {signum}; cleaning only recorded resources.")

    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    probe.run()
    return 0 if probe.data["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
