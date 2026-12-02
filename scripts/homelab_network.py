"""Create and reuse exactly one recorded project NAT network without host configuration edits."""

import ipaddress
import json
import socket
import time
import xml.etree.ElementTree as ET

from homelab_disk_state import require
from homelab_disk_storage import command


OWNER_NS = "urn:nixos-homelab:libvirt:1"


def owner_attributes(record, role):
    return dict(lab=record["lab_id"], enrollment=record["enrollment_id"], role=role)


def network_xml(record):
    config = record["configuration"]["network"]
    subnet = ipaddress.IPv4Network(config["subnet"])
    root = ET.Element("network")
    ET.SubElement(root, "name").text = config["name"]
    ET.SubElement(root, "uuid").text = record["network"]["uuid"]
    ET.SubElement(ET.SubElement(root, "metadata"), f"{{{OWNER_NS}}}owner", **owner_attributes(record, "network"))
    ET.SubElement(root, "forward", mode="nat")
    ET.SubElement(root, "bridge", name=config["bridge"], stp="on", delay="0")
    ET.SubElement(root, "mac", address=record["network"]["mac"])
    ET.SubElement(root, "domain", name=config["dns_domain"], localOnly="yes", register="yes")
    dns = ET.SubElement(root, "dns", enable="yes")
    dhcp = ET.SubElement(ET.SubElement(root, "ip", address=config["gateway"], netmask=str(subnet.netmask)), "dhcp")
    for role, guest in record["guests"].items():
        info = record["configuration"]["guests"][role]
        ET.SubElement(dhcp, "host", mac=guest["mac"], ip=info["ipv4"], name=info["hostname"])
        host = ET.SubElement(dns, "host", ip=info["ipv4"])
        ET.SubElement(host, "hostname").text = info["hostname"]
    return ET.tostring(root, encoding="unicode")


def verify_network(network, record):
    config = record["configuration"]["network"]
    require(network.UUIDString() == record["network"]["uuid"] and network.name() == config["name"]
            and network.isPersistent() and not network.autostart(), "Network identity, persistence or autostart drifted")
    for flags in ({0, 1} if network.isActive() else {0}):  # VIR_NETWORK_XML_INACTIVE = 1
        root = ET.fromstring(network.XMLDesc(flags))
        owner = root.find(f"./metadata/{{{OWNER_NS}}}owner")
        require(owner is not None and owner.attrib == owner_attributes(record, "network")
                and root.findtext("uuid") == record["network"]["uuid"] and root.findtext("name") == config["name"],
                "Foreign network metadata; no resource will be adopted")
        require({child.tag for child in root} <= {"name", "uuid", "metadata", "forward", "bridge", "mac", "domain", "dns", "ip"},
                "Unexpected network features")
        bridge, domain, forward = root.find("bridge"), root.find("domain"), root.find("forward")
        require(bridge is not None and bridge.attrib == dict(name=config["bridge"], stp="on", delay="0")
                and domain is not None and domain.attrib == dict(name=config["dns_domain"], localOnly="yes", register="yes")
                and forward is not None and forward.attrib == {"mode": "nat"}
                and {child.tag for child in forward} <= {"nat"}
                and root.find("mac").get("address") == record["network"]["mac"], "Network routing semantics changed")
        ips = root.findall("ip")
        require(len(ips) == 1 and ips[0].attrib == dict(address=config["gateway"], netmask=str(ipaddress.IPv4Network(config["subnet"]).netmask))
                and {child.tag for child in ips[0]} == {"dhcp"}
                and {child.tag for child in ips[0].find("dhcp")} == {"host"}, "Unexpected IP/DHCP configuration")
        expected = sorted((g["mac"], record["configuration"]["guests"][r]["ipv4"],
                           record["configuration"]["guests"][r]["hostname"]) for r, g in record["guests"].items())
        require(sorted((h.get("mac"), h.get("ip"), h.get("name")) for h in ips[0].findall("./dhcp/host")) == expected,
                "DHCP reservations differ from the private inventory")
        dns = root.find("dns")
        require(dns is not None and dns.attrib == {"enable": "yes"} and {child.tag for child in dns} == {"host"}
                and sorted((h.get("ip"), tuple(n.text for n in h.findall("hostname"))) for h in dns) ==
                sorted((address, (hostname,)) for _, address, hostname in expected), "DNS host records changed")


def lookup_network(connection, record):
    named = record["configuration"]["network"]["name"]
    found = [network for network in connection.listAllNetworks(0)
             if network.name() == named or network.UUIDString() == record["network"]["uuid"]]
    require(len(found) <= 1, "Network name/UUID collision; preserve both resources")
    if found:
        verify_network(found[0], record)
        return found[0]
    return None


def check_network_conflicts(connection, record, own=None):
    """The already verified owned bridge is exempt; unrelated overlaps still fail."""
    config = record["configuration"]["network"]
    subnet = ipaddress.IPv4Network(config["subnet"])
    for network in connection.listAllNetworks(0):
        if own is not None and network.UUIDString() == own.UUIDString():
            continue
        root = ET.fromstring(network.XMLDesc(0))
        require(root.find("domain") is None or root.find("domain").get("name") != config["dns_domain"],
                "Another libvirt network already owns lab.test")
        require(root.find("bridge") is None or root.find("bridge").get("name") != config["bridge"],
                "Another libvirt network uses the selected bridge")
        for node in root.findall("ip"):
            if node.get("family", "ipv4") != "ipv4":
                continue
            other = ipaddress.IPv4Network(node.get("address") + "/" + (node.get("netmask") or node.get("prefix", "24")), strict=False)
            require(not subnet.overlaps(other), f"Selected subnet overlaps libvirt network {network.name()}")
    owned_active = own is not None and own.isActive()
    links = json.loads(command("ip", "-json", "link", "show"))
    matching = [link for link in links if link["ifname"] == config["bridge"]]
    require(not matching or (owned_active and len(matching) == 1 and matching[0]["address"] == record["network"]["mac"]),
            "Unowned host bridge name collision")
    for route in json.loads(command("ip", "-json", "-4", "route", "show", "table", "all")):
        destination = route.get("dst", "default")
        if destination == "default":
            continue
        other = ipaddress.IPv4Network(destination, strict=False)
        if not subnet.overlaps(other):
            continue
        require(owned_active and route.get("dev") == config["bridge"] and other.subnet_of(subnet),
                "Selected private subnet overlaps a workstation/LAN/VPN route")


def ensure_network(connection, record):
    network = lookup_network(connection, record)
    check_network_conflicts(connection, record, network)
    if network is None:
        network = connection.networkDefineXML(network_xml(record))
        require(network is not None, "Failed to define the recorded network")
        verify_network(network, record)
    if not network.isActive():
        network.create()
    verify_network(network, record)
    return network


def verify_workstation_dns(record):
    observations = {}
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        try:
            for role, info in record["configuration"]["guests"].items():
                addresses = sorted({item[4][0] for item in socket.getaddrinfo(info["hostname"], 22, socket.AF_INET, socket.SOCK_STREAM)})
                require(addresses == [info["ipv4"]], "Workstation DNS does not resolve the reserved lab address")
                route = json.loads(command("ip", "-json", "-4", "route", "get", info["ipv4"]))
                require(len(route) == 1 and route[0].get("dev") == record["configuration"]["network"]["bridge"],
                        "Workstation lab route uses another interface")
                observations[role] = dict(addresses=addresses, interface=route[0]["dev"])
            return observations
        except (socket.gaierror, RuntimeError):
            time.sleep(1)
    raise RuntimeError("Workstation lab.test DNS/routes did not become ready; inspect resolved/network state")
