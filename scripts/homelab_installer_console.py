"""Bounded, non-seizing trusted-console challenge for the temporary installer key."""

import base64
import hashlib
import json
import os
import pty
import re
import select
import subprocess
import time
import uuid

from homelab_disk_state import require
from homelab_enrollment_store import new_private_file


PREFIX = "HOMELAB_INSTALLER_IDENTITY_V1 "
ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
PROMPT = re.compile(r"(?:^|\n)(?:\[)?nixos@homelab-installer[^\r\n]*\$ ")


def sanitized(data):
    text = ANSI.sub("", data.decode("utf-8", errors="replace").replace("\r", ""))
    return "".join(char for char in text if char in "\n\t" or char.isprintable())


def parse_identity(text, challenge):
    require(text.endswith("\n") or "\n" in text, "Incomplete console identity response")
    lines = text.splitlines(keepends=True)
    records = [line for line in lines if line.startswith(PREFIX)]
    require(len(records) == 1 and records[0].endswith("\n"), "Expected exactly one complete console identity record")

    def unique_fields(pairs):
        value = {}
        for key, item in pairs:
            require(key not in value, "Duplicate console identity field")
            value[key] = item
        return value

    record = json.loads(records[0][len(PREFIX):], object_pairs_hook=unique_fields)
    require(isinstance(record, dict) and record.get("status") == "ready" and record.get("challenge") == challenge,
            "Console identity is not ready or does not answer this fresh challenge")
    return record


def verify_identity(identity, record, role):
    guest = record["guests"][role]
    info = record["configuration"]["guests"][role]
    require(set(identity) == {"status", "challenge", "hostname", "domain_uuid", "boot_id", "network", "ssh_host_key", "ssh_host_key_fingerprint"}
            and identity["hostname"] == "homelab-installer" and identity["domain_uuid"] == guest["uuid"]
            and str(uuid.UUID(identity["boot_id"])) == identity["boot_id"]
            and uuid.UUID(identity["boot_id"]).int != 0, "Console domain, hostname or boot identity mismatch")
    network = identity["network"]
    require(set(network) == {"interface", "mac", "ipv4"} and network["mac"] == guest["mac"]
            and network["ipv4"] == info["ipv4"] and re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", network["interface"]),
            "Console MAC/reserved address mismatch")
    fields = identity["ssh_host_key"].split(" ")
    require(len(fields) == 2 and fields[0] == "ssh-ed25519", "Expected a single Ed25519 host public key")
    blob = base64.b64decode(fields[1], validate=True)
    require(len(blob) == 51 and blob[:19] == b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20",
            "Invalid Ed25519 public key wire format")
    fingerprint = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    require(identity["ssh_host_key_fingerprint"] == fingerprint, "Console host key fingerprint mismatch")


def console_identity(guest, log_path, timeout=240):
    challenge = os.urandom(32).hex()
    master, slave = pty.openpty()
    process = None
    received = bytearray()
    deadline = time.monotonic() + timeout
    next_wakeup = time.monotonic()
    issued = False
    command_offset = 0
    try:
        process = subprocess.Popen(
            ["virsh", "--connect", "qemu:///system", "console", guest["uuid"], "--safe"],
            stdin=slave, stdout=slave, stderr=slave, start_new_session=True, close_fds=True,
            env={**os.environ, "LC_ALL": "C", "TERM": "dumb"},
        )
        os.close(slave)
        slave = -1
        os.set_blocking(master, False)
        while time.monotonic() < deadline:
            require(process.poll() is None, "Safe console attachment ended; another session may own it")
            if select.select([master], [], [], 0.25)[0]:
                try:
                    chunk = os.read(master, 16384)
                except BlockingIOError:
                    chunk = b""
                received.extend(chunk)
                require(len(received) <= 1024**2, "Console output exceeded the one MiB bound")
            text = sanitized(received)
            if not issued:
                if PROMPT.search(text):
                    command_offset = len(received)
                    os.write(master, ("sudo -n homelab-installer-identity " + challenge + "\n").encode())
                    issued = True
                    deadline = min(deadline, time.monotonic() + 75)
                elif time.monotonic() >= next_wakeup:
                    # A newline only; never seize the console or interrupt another command.
                    os.write(master, b"\n")
                    next_wakeup = time.monotonic() + 5
            else:
                response = sanitized(received[command_offset:])
                if any(line.startswith(PREFIX) for line in response.splitlines()) and PROMPT.search(response):
                    return parse_identity(response, challenge)
        raise RuntimeError("Trusted console did not reach the nixos prompt and complete a challenge within its deadline")
    finally:
        if process is not None:
            try:
                os.write(master, b"\x1d")  # virsh detach; leave the guest's nixos shell intact.
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        os.close(master)
        if slave >= 0:
            os.close(slave)
        new_private_file(log_path, sanitized(received).encode())
