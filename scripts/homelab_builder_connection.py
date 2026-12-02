"""Installed-builder SSH using only enrolled operator custody and the existing host pin."""

import json
import os
from pathlib import Path
import shlex
import subprocess

from homelab_disk_state import private, read_json, require
from homelab_disk_storage import command
from homelab_installer_ssh import ssh_options
from homelab_lab_state import enrollment, load_lab


def connection(state, manifest, public_hashes):
    enrolled, key = enrollment(state)
    custody = read_json(state / "enrollment/lab/record.json")
    require(manifest == enrolled and public_hashes == custody["public_sha256"],
            "Requested revision does not match enrolled public custody")
    record = load_lab(state)
    require(record is not None and record.get("enrollment_id") == manifest["enrollment_id"]
            and record.get("operator") == dict(uid=os.geteuid(), gid=os.getegid()), "Builder ownership changed")
    installed = record["guests"]["builder"].get("installation", {})
    require(installed.get("phase") == "booted", "Finish and verify builder installation first")
    descriptor = installed["descriptor"]
    endpoint = record["configuration"]["guests"]["builder"]
    require(descriptor["enrollment_id"] == manifest["enrollment_id"]
            and descriptor["role"] == "builder" and descriptor["hostname"] == "homelab-installer"
            and descriptor["domain_uuid"] == record["guests"]["builder"]["uuid"]
            and endpoint["hostname"] == "builder.lab.test"
            and descriptor["ipv4"] == endpoint["ipv4"], "Installed builder reference changed")
    hosts = state / "lab/installed-trust/builder.known_hosts"
    private(hosts)
    require(hosts.read_text() == f"{endpoint['hostname']},{endpoint['ipv4']} {manifest['ssh']['builder_host']}\n",
            "Persistent builder host pin differs; do not reenroll it")
    public = command("ssh-keygen", "-y", "-P", "", "-f", key).split()
    require(" ".join(public[:2]) == manifest["ssh"]["operator"], "Operator key does not match enrollment")
    return dict(options=ssh_options(hosts, key), hostname=endpoint["hostname"],
                expected=dict(enrollment_id=manifest["enrollment_id"], host_key=manifest["ssh"]["builder_host"],
                              root_serial=descriptor["serial"], root_bytes=descriptor["logical_bytes"]))


def run_builder(peer, arguments, report_dir, name, *, input_stream=None, timeout=7200):
    """The operator changes account once. The receiver/test itself never runs sudo."""
    remote = shlex.join(["sudo", "-n", "-H", "-u", "build", "--", "/run/current-system/sw/bin/python3",
                         *arguments])
    clean_environment = {key: value for key, value in os.environ.items()
                         if not key.startswith(("SSH_", "GIT_", "NIX_", "PYTHON"))
                         and key not in ("BASH_ENV", "ENV", "DISPLAY")}
    stdout = report_dir / (name + ".json")
    stderr = report_dir / (name + ".log")
    with stdout.open("xb") as output, stderr.open("xb") as log:
        result = subprocess.run([*peer["options"], "operator@" + peer["hostname"], remote],
                                stdin=input_stream if input_stream is not None else subprocess.DEVNULL,
                                stdout=output, stderr=log, env=clean_environment,
                                timeout=timeout, pass_fds=(9,))
    require(result.returncode == 0, f"Builder {name} failed; inspect {stderr} and the remote operation before retrying")
    require(stdout.stat().st_size <= 1024**2, "Builder response exceeds its bound")
    response = json.loads(stdout.read_text())
    require(isinstance(response, dict), "Expected a builder report")
    return response
