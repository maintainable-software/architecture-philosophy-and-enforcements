"""Per-boot console-derived trust and strictly pinned SSH observations; never keyscan."""

import base64
import json
import os
from pathlib import Path
import re
import select
import subprocess
import time
import uuid

from homelab_disk_state import private, read_json, require, write_json
from homelab_disk_storage import command
from homelab_enrollment_store import new_private_file, private_directory
from homelab_installer_console import parse_identity, sanitized, verify_identity


def trust_boot(state, record, role, observed, save):
    verify_identity(observed, record, role)
    guest = record["guests"][role]
    identity = {key: value for key, value in observed.items() if key not in ("challenge", "status")}
    root = state / "lab/installer-trust"
    private_directory(root)
    domain = root / guest["uuid"]
    private_directory(domain)
    boot = domain / observed["boot_id"]
    private_directory(boot)
    path = boot / "identity.json"
    if path.exists() or path.is_symlink():
        require(read_json(path) == identity, "Installer identity/key drifted during the same boot; preserve and investigate")
    else:
        require(guest["last_boot"] != observed["boot_id"], "Current boot lost its trust record; do not silently reenroll")
        write_json(path, identity)
    info = record["configuration"]["guests"][role]
    hosts = boot / "known_hosts"
    expected = f"{info['hostname']},{info['ipv4']} {identity['ssh_host_key']}\n".encode()
    if hosts.exists() or hosts.is_symlink():
        private(hosts)
        require(hosts.read_bytes() == expected, "Installer known_hosts changed")
    else:
        new_private_file(hosts, expected)
    guest["last_boot"] = observed["boot_id"]
    save()
    return hosts


def ssh_options(known_hosts, key, *, authentication="publickey", log_level="ERROR",
                forwarding=False, proxy="none", host_alias=None):
    quoted_hosts = '"' + str(known_hosts).replace("\\", "\\\\").replace('"', '\\"') + '"'
    options = [
        "ssh", "-F", "/dev/null", "-T", "-i", str(key),
        "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
        "-o", "CertificateFile=none", "-o", "PreferredAuthentications=" + authentication,
        "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no",
        "-o", "StrictHostKeyChecking=yes", "-o", "CheckHostIP=yes",
        "-o", "GlobalKnownHostsFile=/dev/null", "-o", f"UserKnownHostsFile={quoted_hosts}",
        "-o", "HostKeyAlgorithms=ssh-ed25519", "-o", "UpdateHostKeys=no",
        "-o", "ProxyCommand=" + proxy, "-o", "ProxyJump=none", "-o", "CanonicalizeHostname=no",
        "-o", "ControlMaster=no", "-o", "ControlPath=none", "-o", "ForwardAgent=no",
        "-o", "ClearAllForwardings=" + ("no" if forwarding else "yes"),
        "-o", "RequestTTY=no", "-o", "PermitLocalCommand=no",
        "-o", "ConnectTimeout=10", "-o", "ConnectionAttempts=1",
        "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=2", "-o", "LogLevel=" + log_level,
    ]
    if host_alias is not None:
        options.extend(("-o", "HostKeyAlias=" + host_alias))
    return options


def ssh_result(options, hostname, script, *, timeout=90, user="root", input_data=None, input_limit=128 * 1024):
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith("SSH_") and key not in ("DISPLAY", "BASH_ENV", "ENV")}
    require(user in ("root", "operator", "deploy"), "Unexpected SSH account")
    require(input_data is None or len(input_data) <= input_limit, "SSH script input exceeds its bound")
    process = subprocess.Popen([*options, user + "@" + hostname, script],
                               stdin=subprocess.DEVNULL if input_data is None else subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env={**environment, "LC_ALL": "C"},
                               pass_fds=(9,) if os.environ.get("HOMELAB_OPERATION_ID") else ())
    output = {process.stdout: bytearray(), process.stderr: bytearray()}
    pending = list(output)
    deadline = time.monotonic() + timeout
    remaining = memoryview(input_data or b"")
    sending = process.stdin
    if sending is not None:
        os.set_blocking(sending.fileno(), False)
    try:
        while pending:
            require(time.monotonic() < deadline, "SSH observation exceeded its deadline")
            if sending is not None and not remaining:
                sending.close()
                sending = None
            ready, writable, _ = select.select(pending, [sending] if sending else [], [],
                                               max(0, min(0.25, deadline - time.monotonic())))
            if writable:
                try:
                    remaining = remaining[os.write(sending.fileno(), remaining[:4096]):]
                except BrokenPipeError:
                    sending.close()
                    sending = None
            for stream in ready:
                data = os.read(stream.fileno(), 16384)
                if data:
                    output[stream].extend(data)
                else:
                    pending.remove(stream)
            require(sum(len(data) for data in output.values()) < 1024**2, "SSH observation exceeded its output bound")
        process.wait(timeout=max(0.1, deadline - time.monotonic()))
        return subprocess.CompletedProcess(process.args, process.returncode, bytes(output[process.stdout]), bytes(output[process.stderr]))
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        process.stdout.close()
        process.stderr.close()
        if process.stdin is not None and not process.stdin.closed:
            process.stdin.close()


def ssh_run(options, hostname, script, *, timeout=90, user="root", input_data=None):
    result = ssh_result(options, hostname, script, timeout=timeout, user=user, input_data=input_data)
    require(result.returncode == 0, "Pinned installer SSH failed; no alternate authentication or host key was tried")
    return result.stdout.decode("utf-8")


def authentication_rejections(record, role, key, hosts, observed, report_dir):
    hostname = record["configuration"]["guests"][role]["hostname"]
    keyless = ssh_result(ssh_options(hosts, key, authentication="none", log_level="DEBUG1"), hostname, "true", timeout=30)
    transcript = sanitized(keyless.stderr)
    new_private_file(report_dir / f"{role}-keyless-{uuid.uuid4().hex}.log", transcript.encode())
    advertised = re.findall(r"Authentications that can continue: ([a-z0-9,@-]+)", transcript)
    require(keyless.returncode == 255 and advertised and all(methods == "publickey" for methods in advertised),
            "Installer must reject keyless access and advertise only public-key authentication")
    info = record["configuration"]["guests"][role]
    wrong = report_dir / f"{role}-wrong-host-{uuid.uuid4().hex}.known_hosts"
    blob = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + os.urandom(32)
    wrong_key = "ssh-ed25519 " + base64.b64encode(blob).decode()
    require(wrong_key != observed["ssh_host_key"], "Synthetic rejection key unexpectedly matches the host")
    new_private_file(wrong, f"{hostname},{info['ipv4']} {wrong_key}\n".encode())
    rejected = ssh_result(ssh_options(wrong, key), hostname, "true", timeout=30)
    new_private_file(report_dir / f"{role}-wrong-host-{uuid.uuid4().hex}.log", sanitized(rejected.stderr).encode())
    require(rejected.returncode == 255 and b"Host key verification failed" in rejected.stderr,
            "A deliberately incorrect installer host pin was not rejected")
    return dict(keyless_rejected=True, only_publickey_advertised=True, incorrect_host_key_rejected=True)


def verify_guest_disk(data, disk):
    devices = data["blockdevices"]
    roots = [device for device in devices if device.get("type") == "disk"]
    require(len(roots) == 1, "Installer must observe exactly one root disk, with backup detached")
    root = roots[0]
    require(root.get("serial") == disk["serial"] and root.get("size") == disk["logical_bytes"]
            and not root.get("children") and not root.get("fstype")
            and not any(root.get("mountpoints", [])),
            "Guest root serial/capacity/blank/unmounted state differs from the enrolled disk")
    return dict(serial=root["serial"], logical_bytes=root["size"], partitions=0, mounted=False)


def verify_installer_ssh(record, role, disk, observed, manifest, key, known_hosts, report_dir):
    # Verify the explicit file's public half before using it. Tool output is public;
    # neither Python nor the report reads or persists any private key bytes.
    private(key)
    public = command("ssh-keygen", "-y", "-P", "", "-f", key).split()
    require(len(public) >= 2 and " ".join(public[:2]) == manifest["ssh"]["operator"],
            "The selected operator key does not match public enrollment")
    options = ssh_options(known_hosts, key)
    hostname = record["configuration"]["guests"][role]["hostname"]
    challenge = os.urandom(32).hex()
    deadline = time.monotonic() + 90
    while True:
        try:
            remote = parse_identity(ssh_run(options, hostname, "homelab-installer-identity " + challenge), challenge)
            break
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)
    verify_identity(remote, record, role)
    require({k: v for k, v in remote.items() if k != "challenge"} ==
            {k: v for k, v in observed.items() if k != "challenge"},
            "SSH and console describe different installer boots")
    device = verify_guest_disk(json.loads(ssh_run(options, hostname,
        "lsblk --json --bytes --output NAME,SERIAL,SIZE,TYPE,FSTYPE,MOUNTPOINTS")), disk)
    routes = json.loads(ssh_run(options, hostname, "ip -json -4 route show"))
    expected = record["configuration"]["network"]
    interface = observed["network"]["interface"]
    defaults = [route for route in routes if route.get("dst") == "default"]
    require(len(defaults) == 1 and defaults[0].get("gateway") == expected["gateway"]
            and defaults[0].get("dev") == interface, "Installer default route does not use the project gateway")
    dns = {}
    for peer, info in record["configuration"]["guests"].items():
        addresses = sorted({line.split()[0] for line in ssh_run(options, hostname, "getent ahostsv4 " + info["hostname"]).splitlines() if line.split()})
        require(addresses == [info["ipv4"]], "Installer DNS resolves an unexpected address")
        route = json.loads(ssh_run(options, hostname, "ip -json -4 route get " + info["ipv4"]))
        # A guest's own reserved address has a local route through lo.
        require(len(route) == 1 and route[0].get("dev") == ("lo" if peer == role else interface),
                "Installer peer route is unexpected")
        dns[peer] = addresses
    return dict(boot_id=remote["boot_id"], fingerprint=remote["ssh_host_key_fingerprint"],
                disk=device, default_gateway=defaults[0]["gateway"], dns=dns,
                authentication=authentication_rejections(record, role, key, known_hosts, observed, report_dir))
