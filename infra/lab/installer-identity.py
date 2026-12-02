#!@python@ -I
"""Report this boot's public identity for a trusted local console challenge.

Invoke with sudo -n from virsh console <recorded-domain-uuid> --safe. The caller
must create a fresh 32-byte random challenge, accept only its matching response,
and compare the UUID, MAC, and address with its recorded domain/network before
pinning the returned key. Network execution is not an enrollment trust source.

One HOMELAB_INSTALLER_IDENTITY_V1 JSON line is emitted: status ready (exit 0),
or failed with a fixed reason (exit 1; invalid invocation exits 2). A valid
challenge is echoed on both outcomes; invalid input is never echoed. Readiness
is bounded to 60 seconds. No host private key is read and no file is written.
"""

import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time


PREFIX = "HOMELAB_INSTALLER_IDENTITY_V1 "
IP = "@ip@"
SYSTEMCTL = "@systemctl@"
PUBLIC_KEY = Path("/etc/ssh/ssh_host_ed25519_key.pub")
UUID_PATTERN = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")


class NotReady(Exception):
    """A fixed, nonsecret readiness reason suitable for the console protocol."""


def emit(record):
    # A leading newline separates the record from a shell prompt. The host
    # parser must still reject truncated or interleaved serial-console lines.
    print("\n" + PREFIX + json.dumps(record, separators=(",", ":")), flush=True)


def read_uuid(path):
    value = Path(path).read_text(encoding="ascii").strip().lower()
    if not UUID_PATTERN.fullmatch(value) or value == "00000000-0000-0000-0000-000000000000":
        raise NotReady("identity-unavailable")
    return value


def public_host_key():
    fields = PUBLIC_KEY.read_text(encoding="ascii").split()
    if len(fields) < 2 or fields[0] != "ssh-ed25519":
        raise NotReady("invalid-public-host-key")
    try:
        blob = base64.b64decode(fields[1], validate=True)
    except ValueError:
        raise NotReady("invalid-public-host-key") from None
    # An Ed25519 SSH wire key is a length-prefixed algorithm and 32-byte key.
    if len(blob) != 51 or blob[:19] != b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20":
        raise NotReady("invalid-public-host-key")
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")
    return " ".join(fields[:2]), "SHA256:" + digest


def command_timeout(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise NotReady("readiness-timeout")
    return min(2, remaining)


def active_network(deadline):
    result = subprocess.run(
        [IP, "-json", "-4", "address", "show", "up", "scope", "global"],
        check=False, capture_output=True, timeout=command_timeout(deadline),
    )
    if result.returncode != 0:
        raise NotReady("network-unavailable")
    candidates = []
    for link in json.loads(result.stdout):
        interface = link["ifname"]
        driver = Path("/sys/class/net") / interface / "device/driver"
        if driver.resolve().name != "virtio_net" or link.get("operstate") != "UP":
            continue
        addresses = [
            address["local"] for address in link.get("addr_info", [])
            if address.get("family") == "inet" and address.get("scope") == "global"
        ]
        for address in addresses:
            ipv4 = ipaddress.IPv4Address(address)
            if ipv4.is_unspecified or ipv4.is_loopback or ipv4.is_link_local or ipv4.is_multicast:
                raise NotReady("invalid-network-address")
            mac = link["address"].lower()
            if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac):
                raise NotReady("invalid-network-address")
            candidates.append({"interface": interface, "mac": mac, "ipv4": str(ipv4)})
    if not candidates:
        raise NotReady("network-not-ready")
    if len(candidates) != 1:
        raise NotReady("ambiguous-network")
    return candidates[0]


def boot_identity(deadline):
    active = subprocess.run(
        [SYSTEMCTL, "is-active", "--quiet", "sshd.service"],
        check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=command_timeout(deadline),
    )
    if active.returncode != 0:
        raise NotReady("ssh-not-ready")
    key, fingerprint = public_host_key()
    return {
        "hostname": socket.gethostname(),
        "domain_uuid": read_uuid("/sys/class/dmi/id/product_uuid"),
        "boot_id": read_uuid("/proc/sys/kernel/random/boot_id"),
        "network": active_network(deadline),
        "ssh_host_key": key,
        "ssh_host_key_fingerprint": fingerprint,
    }


def main():
    if len(sys.argv) != 2 or not re.fullmatch(r"[0-9a-f]{64}", sys.argv[1]):
        emit({"status": "failed", "challenge": None, "reason": "invalid-challenge"})
        return 2
    challenge = sys.argv[1]
    if os.geteuid() != 0:
        emit({"status": "failed", "challenge": challenge, "reason": "root-required"})
        return 2
    deadline = time.monotonic() + 60
    reason = "readiness-timeout"
    while time.monotonic() < deadline:
        try:
            identity = boot_identity(deadline)
            emit({"status": "ready", "challenge": challenge, **identity})
            return 0
        except NotReady as error:
            reason = str(error)
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
            # Do not echo raw command output, exceptions, or local file content.
            reason = "inspection-unavailable"
        time.sleep(min(1, max(0, deadline - time.monotonic())))
    emit({"status": "failed", "challenge": challenge, "reason": reason})
    return 1


if __name__ == "__main__":
    sys.exit(main())
