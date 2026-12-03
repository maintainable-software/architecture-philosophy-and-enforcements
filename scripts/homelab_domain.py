"""Exact installer/disk-only profiles and ownership checks before every domain action."""

from pathlib import Path
import time
import xml.etree.ElementTree as ET

from homelab_disk_state import require
from homelab_lab_assets import check_nvram
from homelab_network import OWNER_NS, owner_attributes


def backup_attachment(record, role, mode):
    return record.get("backup_volume") if role == "builder" and mode == "installed" else None


def add_disk(devices, disk, target, boot_order):
    image = ET.SubElement(devices, "disk", type="file", device="disk")
    ET.SubElement(image, "driver", name="qemu", type="qcow2", cache="writeback", io="threads")
    ET.SubElement(image, "source", file=disk["source"], fdgroup=disk["fdgroup"])
    ET.SubElement(image, "backingStore")
    ET.SubElement(image, "target", dev=target, bus="virtio")
    ET.SubElement(image, "serial").text = disk["serial"]
    if boot_order is not None:
        ET.SubElement(image, "boot", order=boot_order)


def domain_xml(record, role, disk, dac, *, mode=None):
    guest = record["guests"][role]
    mode = mode or guest.get("mode", "installer")
    require(mode in ("installer", "installed"), "Unexpected domain boot profile")
    info = record["configuration"]["guests"][role]
    root = ET.Element("domain", type="kvm")
    ET.SubElement(root, "name").text = info["name"]
    ET.SubElement(root, "uuid").text = guest["uuid"]
    ET.SubElement(ET.SubElement(root, "metadata"), f"{{{OWNER_NS}}}owner",
                  **owner_attributes(record, role), allocation=disk["allocation_id"])
    ET.SubElement(root, "memory", unit="MiB").text = str(info["memory_mib"])
    ET.SubElement(root, "vcpu", placement="static").text = str(info["vcpus"])
    os_node = ET.SubElement(root, "os")
    ET.SubElement(os_node, "type", arch="x86_64", machine="pc-q35-11.1").text = "hvm"
    ET.SubElement(os_node, "loader", readonly="yes", secure="no", type="pflash").text = record["assets"]["firmware"]["file"]
    template = str(Path(record["assets"]["firmware"]["output"]) / "FV/OVMF_VARS.fd")
    ET.SubElement(os_node, "nvram", format="raw", template=template, templateFormat="raw").text = guest["nvram"]
    ET.SubElement(ET.SubElement(root, "features"), "acpi")
    cpu = ET.SubElement(root, "cpu", mode="host-passthrough", check="none", migratable="off")
    if role == "builder":
        ET.SubElement(cpu, "feature", policy="require", name="svm")
    ET.SubElement(root, "clock", offset="utc")
    for event, action in (("on_poweroff", "destroy"), ("on_reboot", "restart"), ("on_crash", "destroy")):
        ET.SubElement(root, event).text = action
    # Keep the already attested QEMU DAC identity, without relabelling private
    # VARS or store artifacts. This is per-domain, never a daemon/host change.
    security = ET.SubElement(root, "seclabel", type="static", model="dac", relabel="no")
    ET.SubElement(security, "label").text = f"+{dac['uid']}:+{dac['gid']}"
    devices = ET.SubElement(root, "devices")
    ET.SubElement(devices, "emulator").text = record["emulator"]
    add_disk(devices, {**guest, "serial": disk["serial"]}, "vda", "2" if mode == "installer" else "1")
    backup = backup_attachment(record, role, mode)
    if backup is not None:
        add_disk(devices, backup, "vdb", None)
    if mode == "installer":
        cdrom = ET.SubElement(devices, "disk", type="file", device="cdrom")
        ET.SubElement(cdrom, "driver", name="qemu", type="raw")
        ET.SubElement(cdrom, "source", file=record["assets"]["installer"]["file"])
        ET.SubElement(cdrom, "target", dev="sda", bus="sata")
        ET.SubElement(cdrom, "readonly")
        ET.SubElement(cdrom, "boot", order="1")
    interface = ET.SubElement(devices, "interface", type="network")
    ET.SubElement(interface, "mac", address=guest["mac"])
    ET.SubElement(interface, "source", network=record["configuration"]["network"]["name"])
    ET.SubElement(interface, "model", type="virtio")
    ET.SubElement(devices, "controller", type="usb", model="none")
    serial = ET.SubElement(devices, "serial", type="pty")
    ET.SubElement(serial, "target", type="isa-serial", port="0")
    ET.SubElement(ET.SubElement(devices, "console", type="pty"), "target", type="serial", port="0")
    # These are the pinned Q35 defaults also emitted by libvirt normalization.
    ET.SubElement(devices, "input", type="mouse", bus="ps2")
    ET.SubElement(devices, "input", type="keyboard", bus="ps2")
    ET.SubElement(devices, "audio", id="1", type="none")
    ET.SubElement(devices, "watchdog", model="itco", action="reset")
    ET.SubElement(devices, "memballoon", model="none")
    return ET.tostring(root, encoding="unicode")


def memory_kib(node):
    require(node is not None, "Missing domain memory")
    units = {"KiB": 1, "MiB": 1024, "GiB": 1024**2, "bytes": 1 / 1024}
    require(node.get("unit", "KiB") in units, "Unknown memory units")
    return int(node.text) * units[node.get("unit", "KiB")]


def exact_source(node, attributes):
    # libvirt emits a runtime block-chain index; it is not an attachment path.
    actual = {} if node is None else {key: value for key, value in node.attrib.items() if key != "index"}
    require(node is not None and actual == attributes and not list(node)
            and (node.get("index") is None or node.get("index").isdigit()),
            "Domain disk source changed; refuse pathname fallback or backing/source extensions")


def optional_alias(node, name):
    """Only the observed libvirt alias may decorate these otherwise empty devices."""
    children = list(node)
    return not children or (len(children) == 1 and children[0].tag == "alias"
                            and children[0].attrib == dict(name=name) and not list(children[0])
                            and not (children[0].text or "").strip())


def verify_disk(image, disk, target, boot_order):
    require({child.tag for child in image} <= {"driver", "source", "backingStore", "target", "serial", "boot", "alias", "address"},
            "Unexpected disk mirroring, sharing, encryption or attachment policy")
    boot = image.find("boot")
    require(image.attrib == dict(type="file", device="disk") and image.find("driver").attrib ==
            dict(name="qemu", type="qcow2", cache="writeback", io="threads")
            and image.find("target").attrib == dict(dev=target, bus="virtio")
            and image.findtext("serial") == disk["serial"]
            and (boot.attrib if boot is not None else None) == (dict(order=boot_order) if boot_order else None),
            "Disk type, serial, access or boot order changed")
    exact_source(image.find("source"), dict(file=disk["source"], fdgroup=disk["fdgroup"]))
    backing = image.find("backingStore")
    require(backing is not None and not backing.attrib and not list(backing), "Disk must have no backing chain")


def verify_domain_xml(xml, record, role, disk, dac, *, mode=None):
    root = ET.fromstring(xml)
    guest = record["guests"][role]
    mode = mode or guest.get("mode", "installer")
    require(mode in ("installer", "installed"), "Unexpected domain boot profile")
    info = record["configuration"]["guests"][role]
    owner = root.find(f"./metadata/{{{OWNER_NS}}}owner")
    require(root.get("type") == "kvm" and root.findtext("uuid") == guest["uuid"]
            and root.findtext("name") == info["name"] and owner is not None
            and owner.attrib == {**owner_attributes(record, role), "allocation": disk["allocation_id"]},
            "Foreign or changed domain ownership; no resource will be adopted")
    require({child.tag for child in root} <= {"name", "uuid", "metadata", "memory", "currentMemory", "vcpu", "os", "features", "cpu", "clock", "on_poweroff", "on_reboot", "on_crash", "devices", "seclabel", "resource"},
            "Unexpected domain execution policy")
    resources = root.findall("resource")
    require(not resources or (len(resources) == 1 and not resources[0].attrib
            and len(list(resources[0])) == 1 and resources[0][0].tag == "partition"
            and not resources[0][0].attrib and not list(resources[0][0])
            and resources[0][0].text == "/machine" and not (resources[0].text or "").strip()),
            "Unexpected domain resource partition or priority")
    require(memory_kib(root.find("memory")) == info["memory_mib"] * 1024
            and memory_kib(root.find("currentMemory") if root.find("currentMemory") is not None else root.find("memory")) == info["memory_mib"] * 1024
            and int(root.findtext("vcpu")) == info["vcpus"], "Domain resource budget changed")
    os_node = root.find("os")
    require(os_node is not None and {child.tag for child in os_node} == {"type", "loader", "nvram"}
            and os_node.find("type").attrib == dict(arch="x86_64", machine="pc-q35-11.1")
            and os_node.findtext("type") == "hvm", "Unexpected firmware/boot policy")
    loader = os_node.find("loader")
    require(loader.text == record["assets"]["firmware"]["file"]
            and loader.get("readonly") == "yes" and loader.get("secure") == "no" and loader.get("type") == "pflash"
            and os_node.findtext("nvram") == guest["nvram"]
            and os_node.find("nvram").attrib == dict(format="raw", templateFormat="raw",
                template=str(Path(record["assets"]["firmware"]["output"]) / "FV/OVMF_VARS.fd")), "Pinned firmware or NVRAM changed")
    require(root.find("features") is not None and {child.tag for child in root.find("features")} == {"acpi"},
            "Expected ACPI-only feature configuration")
    cpu = root.find("cpu")
    require(cpu is not None and cpu.get("mode") == "host-passthrough" and cpu.get("migratable") == "off"
            and (role != "builder" or any(f.attrib == dict(policy="require", name="svm") for f in cpu.findall("feature"))),
            "CPU passthrough/nested AMD virtualization changed")
    for event, action in (("on_poweroff", "destroy"), ("on_reboot", "restart"), ("on_crash", "destroy")):
        require(root.findtext(event) == action, "Domain lifecycle policy changed")
    labels = root.findall("seclabel")
    require(len(labels) == 1 and labels[0].attrib == dict(type="static", model="dac", relabel="no")
            and labels[0].findtext("label") == f"+{dac['uid']}:+{dac['gid']}", "QEMU security identity changed")
    devices = root.find("devices")
    require(devices is not None and {child.tag for child in devices} <=
            {"emulator", "disk", "controller", "interface", "serial", "console", "input", "audio", "watchdog", "memballoon"},
            "Unexpected shared filesystem, socket, host device or other guest device")
    inputs = devices.findall("input")
    require(len(inputs) == 2 and sorted(node.get("type", "") for node in inputs) == ["keyboard", "mouse"]
            and all(node.attrib == dict(type=node.get("type"), bus="ps2")
                    and optional_alias(node, {"mouse": "input0", "keyboard": "input1"}.get(node.get("type")))
                    for node in inputs),
            "Unexpected input device")
    for kind, attributes in (("audio", dict(id="1", type="none")), ("watchdog", dict(model="itco", action="reset"))):
        nodes = devices.findall(kind)
        require(len(nodes) == 1 and nodes[0].attrib == attributes
                and (optional_alias(nodes[0], "watchdog0") if kind == "watchdog" else not list(nodes[0])),
                f"Unexpected {kind} device")
    require(devices.findtext("emulator") == record["emulator"], "Recorded QEMU executable changed")
    images = devices.findall("disk")
    backup = backup_attachment(record, role, mode)
    count = 2 if mode == "installer" or backup is not None else 1
    require(len(images) == count, "Domain has an unexpected disk or installer attachment")
    roots = [image for image in images if image.get("device") == "disk"]
    media = [image for image in images if image.get("device") == "cdrom"]
    require(len(roots) == (2 if backup is not None else 1) and len(media) == (1 if mode == "installer" else 0),
            "Unexpected domain disk roles")
    verify_disk(roots[0], {**guest, "serial": disk["serial"]}, "vda", "2" if mode == "installer" else "1")
    if backup is not None:
        verify_disk(roots[1], backup, "vdb", None)
    if mode == "installer":
        cdrom = media[0]
        require({child.tag for child in cdrom} <= {"driver", "source", "backingStore", "target", "readonly", "boot", "alias", "address"}
                and cdrom.get("type") == "file" and cdrom.find("driver").attrib == dict(name="qemu", type="raw")
                and cdrom.find("target").attrib == dict(dev="sda", bus="sata")
                and cdrom.find("readonly") is not None and cdrom.find("boot").get("order") == "1", "Installer media changed")
        exact_source(cdrom.find("source"), dict(file=record["assets"]["installer"]["file"]))
    interfaces = devices.findall("interface")
    require(len(interfaces) == 1 and interfaces[0].get("type") == "network"
            and interfaces[0].find("mac").get("address") == guest["mac"]
            and interfaces[0].find("model").get("type") == "virtio"
            and interfaces[0].find("source").get("network") == record["configuration"]["network"]["name"]
            and not interfaces[0].findall("filterref"), "Domain network attachment changed")
    source = interfaces[0].find("source")
    require(set(source.attrib) <= {"network", "bridge", "portid"}
            and source.get("bridge", record["configuration"]["network"]["bridge"]) == record["configuration"]["network"]["bridge"],
            "Live network interface uses an unexpected bridge")
    for kind, target_type in (("serial", "isa-serial"), ("console", "serial")):
        nodes = devices.findall(kind)
        require(len(nodes) == 1 and nodes[0].get("type") == "pty"
                and nodes[0].find("target").get("type") == target_type
                and nodes[0].find("target").get("port") == "0", "Trusted PTY console changed")
    require(devices.find("memballoon").get("model") == "none", "Unexpected balloon device")


def verify_domain(domain, record, role, disk, dac):
    require(domain.UUIDString() == record["guests"][role]["uuid"] and domain.isPersistent()
            and not domain.autostart() and not domain.hasManagedSaveImage(0),
            "Domain persistence, autostart or managed-save policy changed")
    inactive = domain.XMLDesc(2)  # VIR_DOMAIN_XML_INACTIVE
    profile = "installer" if ET.fromstring(inactive).find("./devices/disk[@device='cdrom']") is not None else "installed"
    guest = record["guests"][role]
    allowed = {guest.get("mode", "installer")}
    if (guest.get("installation") or {}).get("phase") == "handoff":
        allowed = {"installer", "installed"}
    require(profile in allowed, "Domain boot profile differs from durable handoff intent")
    verify_domain_xml(inactive, record, role, disk, dac, mode=profile)
    if domain.isActive():
        verify_domain_xml(domain.XMLDesc(0), record, role, disk, dac, mode=profile)
    source = Path(record["guests"][role]["source"])
    require(not source.exists() and not source.is_symlink(), "Descriptor-only descriptive filename must remain absent")
    check_nvram(record["guests"][role])
    return profile


def lookup_domain(connection, record, role, disk, dac):
    guest = record["guests"][role]
    named = record["configuration"]["guests"][role]["name"]
    found = [domain for domain in connection.listAllDomains(0)
             if domain.name() == named or domain.UUIDString() == guest["uuid"]]
    require(len(found) <= 1, "Domain name/UUID collision; preserve both resources")
    if found:
        verify_domain(found[0], record, role, disk, dac)
        return found[0]
    return None


def stop_gracefully(domain, verify, timeout=180):
    verify()
    if not domain.isActive():
        return "already-shutoff"
    require(domain.state(0)[0] in (1, 2), "Owned guest is not running; preserve paused/crashed state for reconciliation")
    domain.shutdownFlags(1)  # VIR_DOMAIN_SHUTDOWN_ACPI_POWER_BTN, never destroy/managed-save
    deadline = time.monotonic() + timeout
    while domain.isActive() and time.monotonic() < deadline:
        verify()
        time.sleep(1)
    require(not domain.isActive(), "Graceful shutdown timed out; guest and disks were retained, no force-stop attempted")
    require(tuple(domain.state(0)) == (5, 1),
            "Guest stopped without libvirt's normal shutdown reason; preserve and inspect")
    verify()
    return "acpi-shutoff"
