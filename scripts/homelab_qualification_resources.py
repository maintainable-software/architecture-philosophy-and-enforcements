"""Workstation-only qualification ownership and transient libvirt resources."""

import fcntl
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from contextlib import contextmanager

from homelab_disk_state import private, read_json, require, state_directory, sync_directory, write_json


PROJECT = "nixos-project-setup"
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
QEMU = "http://libvirt.org/schemas/domain/qemu/1.0"
OWNER = "urn:nixos-homelab:qualification:1"
LIBVIRT = "qemu:///session"
MEMORY_MIB = 3584
MIN_FREE_BYTES = 20 * 1024**3
ET.register_namespace("qemu", QEMU)
ET.register_namespace("qualification", OWNER)


def root_directory():
    root = state_directory() / "qualifications"
    root.mkdir(mode=0o700, exist_ok=True)
    private(root, directory=True)
    return root


@contextmanager
def locked(path, *, nonblocking=False):
    with path.open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
        yield


def ports():
    with socket.socket() as ssh, socket.socket() as https:
        ssh.bind(("127.0.0.1", 0))
        https.bind(("127.0.0.1", 0))
        return ssh.getsockname()[1], https.getsockname()[1]


@contextmanager
def claim(root, run_id, lease_seconds):
    require(RUN_ID.fullmatch(run_id), "Invalid qualification run ID")
    destination = root / run_id
    require(not destination.exists(), f"Qualification attempt already exists: {run_id}")
    domain = uuid.uuid4()
    ssh_port, https_port = ports()
    prefix = f"10.96.{domain.bytes[0]}"
    owner = {
        "project": PROJECT, "run_id": run_id, "domain": str(domain), "connection": LIBVIRT,
        "name": f"nixos-qual-{domain.hex}", "disk_serial": f"qual-{domain.hex[:15]}",
        "network": prefix + ".0/24", "ipv4": prefix + ".15",
        "hostname": f"qual-{domain.hex[:16]}.test",
        "ssh_port": ssh_port, "https_port": https_port, "lease_seconds": lease_seconds,
    }
    with tempfile.TemporaryDirectory(prefix=".claim-", dir=root) as staging:
        temporary = Path(staging) / "attempt"
        temporary.mkdir(mode=0o700)
        write_json(temporary / "owner.json", owner)
        (temporary / "heartbeat").touch()
        with locked(temporary / "runner.lock"):
            temporary.rename(destination)
            sync_directory(root)
            yield destination, owner


def read_owner(directory):
    private(directory, directory=True)
    owner = read_json(directory / "owner.json")
    require(owner["project"] == PROJECT and owner["run_id"] == directory.name
            and owner["connection"] == LIBVIRT, "Qualification ownership mismatch")
    return owner


def capacity(directory):
    with open("/proc/meminfo", encoding="ascii") as meminfo:
        available = next(int(line.split()[1]) for line in meminfo if line.startswith("MemAvailable:"))
    free = shutil.disk_usage(directory).free
    require(available >= (MEMORY_MIB + 2048) * 1024, "Insufficient measured memory for a disposable guest")
    require(free >= MIN_FREE_BYTES, "Insufficient measured space for the disposable disk")
    return {"memory_available_kib": available, "storage_free_bytes": free, "guest_memory_mib": MEMORY_MIB,
            "guest_vcpu": 2, "queue_slots": 1}


def domain_xml(directory, owner):
    assets = directory / "assets"
    domain = ET.Element("domain", type="kvm")
    ET.SubElement(domain, "name").text = owner["name"]
    ET.SubElement(domain, "uuid").text = owner["domain"]
    metadata = ET.SubElement(domain, "metadata")
    ET.SubElement(metadata, f"{{{OWNER}}}owner", project=owner["project"], run=owner["run_id"])
    ET.SubElement(domain, "memory", unit="MiB").text = str(MEMORY_MIB)
    ET.SubElement(domain, "vcpu").text = "2"
    ET.SubElement(domain, "cpu", mode="host-passthrough")
    features = ET.SubElement(domain, "features")
    ET.SubElement(features, "acpi")
    ET.SubElement(features, "apic")
    os_element = ET.SubElement(domain, "os")
    ET.SubElement(os_element, "type", arch="x86_64", machine="q35").text = "hvm"
    ET.SubElement(os_element, "boot", dev="hd")
    ET.SubElement(domain, "on_reboot").text = "restart"
    ET.SubElement(domain, "on_crash").text = "destroy"
    devices = ET.SubElement(domain, "devices")
    disk = ET.SubElement(devices, "disk", type="file", device="disk")
    ET.SubElement(disk, "driver", name="qemu", type="qcow2")
    ET.SubElement(disk, "source", file=str(assets / "system.qcow2"))
    ET.SubElement(disk, "target", dev="vda", bus="virtio")
    ET.SubElement(disk, "serial").text = owner["disk_serial"]
    seed = ET.SubElement(devices, "disk", type="file", device="cdrom")
    ET.SubElement(seed, "driver", name="qemu", type="raw")
    ET.SubElement(seed, "source", file=str(assets / "seed.iso"))
    ET.SubElement(seed, "target", dev="sda", bus="sata")
    ET.SubElement(seed, "readonly")
    serial = ET.SubElement(devices, "serial", type="file")
    ET.SubElement(serial, "source", path=str(assets / "console.log"))
    ET.SubElement(serial, "target", port="0")
    ET.SubElement(devices, "memballoon", model="none")
    ET.SubElement(devices, "video").append(ET.Element("model", type="none"))
    forwards = ",".join(
        f"hostfwd=tcp:127.0.0.1:{owner[key]}-{owner['ipv4']}:{guest}"
        for key, guest in (("ssh_port", 22), ("https_port", 443))
    )
    arguments = ET.SubElement(domain, f"{{{QEMU}}}commandline")
    for argument in (
        "-netdev", f"user,id=test,restrict=on,ipv6=off,net={owner['network']},"
        f"dhcpstart={owner['ipv4']},{forwards}", "-device", "virtio-net-pci,netdev=test,bus=pcie.0,addr=0x1e",
    ):
        ET.SubElement(arguments, f"{{{QEMU}}}arg", value=argument)
    return ET.tostring(domain, encoding="unicode")


def virsh(*arguments):
    result = subprocess.run(["virsh", "-c", LIBVIRT, *arguments], capture_output=True, text=True, timeout=30)
    require(result.returncode == 0, f"Disposable libvirt {arguments[0]} failed: {result.stderr.strip()}")
    return result.stdout


def start(directory, owner):
    definition = directory / "domain.xml"
    definition.write_text(domain_xml(directory, owner))
    virsh("create", str(definition))
    owned_domain(directory, owner)


def owned_domain(directory, owner):
    domain = owner["domain"]
    if domain not in virsh("list", "--all", "--uuid").split():
        return False
    xml = ET.fromstring(virsh("dumpxml", domain))
    marker = xml.find(f"metadata/{{{OWNER}}}owner")
    expect_disk = str(directory / "assets/system.qcow2")
    require(xml.findtext("uuid") == domain and xml.findtext("name") == owner["name"]
            and marker is not None
            and marker.attrib == {"project": PROJECT, "run": owner["run_id"]}
            and xml.findtext("devices/disk[@device='disk']/serial") == owner["disk_serial"]
            and xml.find("devices/disk[@device='disk']/source").get("file") == expect_disk,
            "Refusing to act on a domain with different ownership")
    return True


def teardown(directory, owner):
    assets = directory / "assets"
    if owned_domain(directory, owner):
        virsh("destroy", owner["domain"])
    require(not owned_domain(directory, owner), "Disposable domain is still present")
    if assets.exists():
        private(assets, directory=True)
        console = assets / "console.log"
        if console.is_file():
            with console.open("rb") as stream:
                # The guest can emit arbitrary serial output.
                stream.seek(max(0, console.stat().st_size - 256 * 1024))
                (directory / "console.log").write_bytes(stream.read())
        shutil.rmtree(assets)
        sync_directory(directory)
    disk_absent = not os.path.lexists(assets / "system.qcow2")
    require(disk_absent and not os.path.lexists(assets), "Disposable disk or seed still exists")
    observation = {"guest_absent": True, "disk_absent": disk_absent, "domain": owner["domain"],
                   "disk": str(assets / "system.qcow2"), "libvirt": LIBVIRT,
                   "observed_at": time.time()}
    write_json(directory / "teardown.json", observation)
    return observation
