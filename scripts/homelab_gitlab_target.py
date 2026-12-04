"""Dedicated persistent HTTP test VM for the workstation GitLab controller."""

import hashlib
from importlib import import_module
import json
from pathlib import Path
import shutil
import tempfile
import time
import uuid

from homelab_disk_state import outside_checkout, private, read_bytes, read_json, require, same_identity, write_json
from homelab_qualification_guest import Guest, RUNNER_NIX, SEED
from homelab_qualification_resources import (
    LIBVIRT, PROJECT, capacity, domain_xml, owned_domain, ports, virsh,
)
from homelab_release import NAR_HASH, STORE_PATH
from homelab_release_git import ReleaseGit
from homelab_release_lab import ROOT, RUNTIME_SOURCES, verify_runtime_sources


dispatch = import_module("homelab-qualification")
NAME = "nixos-gitlab-http"
HOSTNAME = "gitlab-http.test"
ROOTS = SEED + "/release-roots/"


def _attempt(run_directory, label):
    private(run_directory, directory=True)
    return dispatch.Run(Path(tempfile.mkdtemp(prefix=label + "-", dir=run_directory)))


def _owner(directory, *, create=False):
    private(directory, directory=True)
    outside_checkout(directory)
    path = directory / "owner.json"
    if create and not path.exists():
        identity = uuid.uuid4()
        ssh, https = ports()
        write_json(path, dict(project=PROJECT, name=NAME, run_id="gitlab-http", domain=str(identity),
                              hostname=HOSTNAME, disk_serial="gitlab-" + identity.hex[:13], connection=LIBVIRT,
                              network="10.77.0.0/24", ipv4="10.77.0.15", ssh_port=ssh, https_port=https))
    owner = read_json(path)
    require((owner["project"], owner["name"], owner["hostname"], owner["connection"], owner["run_id"])
            == (PROJECT, NAME, HOSTNAME, LIBVIRT, "gitlab-http"), "Unexpected persistent target owner")
    return owner


def _assets(directory, owner, run, runner_pin):
    assets = directory / "assets"
    if not assets.exists():
        require(not owned_domain(directory, owner), "Owned target is missing its disk or identities")
        capacity(directory)
        pin = dispatch.prefetch(run, "runner-nixpkgs", runner_pin)
        _, image_output = run.exec("runner-image", ["nix", "build", "--print-out-paths", "--out-link",
                                    str(directory / "runner-image"), "-f", str(dispatch.SYSTEM),
                                    "--arg", "nixpkgs", pin, "--arg", "image", "true"])
        image = image_output.read_text().strip()
        require(STORE_PATH.fullmatch(image), "Unexpected runner image store path")
        # Publish the disk and its identity together. An interrupted creation can start again.
        with tempfile.TemporaryDirectory(prefix=".create-", dir=directory) as staging:
            temporary = Path(staging) / "assets"
            temporary.mkdir(mode=0o700)
            media = Path(staging) / "media"
            media.mkdir(mode=0o700)
            disk = temporary / "system.qcow2"
            run.exec("create-disk", ["qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b",
                                     image + "/nixos.qcow2", str(disk)])
            for label, key in (("operator", temporary / "operator"), ("host", media / "ssh_host_ed25519_key")):
                run.exec(label + "-key", ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)])
            shutil.copyfile(temporary / "operator.pub", media / "authorized_keys")
            host_key = " ".join((media / "ssh_host_ed25519_key.pub").read_text().split()[:2])
            (temporary / "known_hosts").write_text(f"[127.0.0.1]:{owner['ssh_port']} {host_key}\n")
            run.exec("fixture-tls", ["openssl", "req", "-x509", "-newkey", "ed25519", "-nodes", "-days", "365",
                                     "-subj", f"/CN={owner['hostname']}", "-addext", f"subjectAltName=DNS:{owner['hostname']}",
                                     "-keyout", str(media / "server.key"), "-out", str(media / "server.crt")])
            shutil.copyfile(media / "server.crt", temporary / "fixture.crt")
            (media / "synthetic-secret").write_text(uuid.uuid4().hex + "\n")
            run.exec("identity-media", ["xorriso", "-as", "mkisofs", "-quiet", "-R", "-V", "HOMELABRUN",
                                        "-o", str(temporary / "seed.iso"), str(media)])
            write_json(temporary / "disk.json", dict(identity=private(disk), runner_nixpkgs=pin))
            temporary.rename(assets)
    return _check_disk(assets)


def _check_disk(assets):
    record = read_json(assets / "disk.json")
    same_identity(assets / "system.qcow2", record["identity"])
    return record


def _guest(directory, owner, run):
    # Guest keeps its SSH pins next to the disk. Its command logs belong to this operation.
    guest = Guest(dispatch.Run(directory), owner, dispatch.SYSTEM)
    guest.run = run
    guest.ca = directory / "assets/fixture.crt"
    return guest


def _active_guest(directory, run):
    owner = _owner(directory)
    _check_disk(directory / "assets")
    require(owned_domain(directory, owner) and virsh("domstate", owner["domain"]).strip() == "running",
            "Persistent GitLab target is not running on its enrolled disk")
    return _guest(directory, owner, run)


def _marker(owner):
    return "Persistent GitLab fixture " + owner["domain"] + "\n"


def _start(directory, run):
    owner = _owner(directory, create=True)
    runner_pin = dispatch.nixpkgs_pin((ROOT / "flake.lock").read_bytes())
    disk = _assets(directory, owner, run, runner_pin)
    if not owned_domain(directory, owner):
        definition = run.directory / "domain.xml"
        definition.write_text(domain_xml(directory, owner))
        virsh("define", str(definition))
        require(owned_domain(directory, owner), "Persistent libvirt definition did not retain ownership")
    if virsh("domstate", owner["domain"]).strip() == "shut off":
        virsh("start", owner["domain"])
    guest = _active_guest(directory, run)
    guest.wait_boot("target")
    anchor = directory / "anchor.json"
    # A missing marker on an enrolled disk must be reported, even on a retry.
    if not anchor.exists():
        marker = run.directory / "marker-input"
        marker.write_text(_marker(owner))
        guest.remote("seed-marker", ["bash", "-euc", '''
          if test -e "$1"; then cmp - "$1"; else (set -C; cat > "$1"); fi
        ''', "--", SEED + "/marker"], input_path=marker)
        _, root = guest.remote("initial-root", ["findmnt", "-rn", "-o", "UUID", "/"])
        root_uuid = root.read_text().strip()
        require(str(uuid.UUID(root_uuid)) == root_uuid, "Missing root filesystem UUID")
        write_json(anchor, {"root_uuid": root_uuid, "marker_sha256": hashlib.sha256(marker.read_bytes()).hexdigest()})
    _identity(guest, directory)
    return guest, disk


def _identity(guest, directory):
    _, result = guest.remote("target-identity", ["bash", "-euc", '''
      cat /proc/sys/kernel/random/boot_id
      readlink -f /run/current-system /nix/var/nix/profiles/system /run/booted-system
      lsblk -dno SERIAL /dev/vda
      findmnt -rn -o UUID /
      sha256sum "$1/marker" | cut -d ' ' -f1
      if test -f /etc/homelab-qualification-revision; then cat /etc/homelab-qualification-revision; fi
    ''', "--", SEED])
    boot_id, system, profile, booted, serial, root, marker, *revision = result.read_text().splitlines()
    require(str(uuid.UUID(boot_id)) == boot_id and serial == guest.owner["disk_serial"]
            and {"root_uuid": root, "marker_sha256": marker} == read_json(directory / "anchor.json"),
            "Persistent guest disk, filesystem or marker changed")
    require(all(STORE_PATH.fullmatch(path) for path in (system, profile, booted)) and len(revision) <= 1,
            "Unexpected target system identity")
    return dict(domain=guest.owner["domain"], disk_serial=serial, root_uuid=root, marker_sha256=marker,
                boot_id=boot_id, system=system, profile=profile, booted=booted,
                revision=revision[0] if revision else None, identity_evidence=str(result))


def read_state(directory, run_directory):
    run = _attempt(run_directory, "identity")
    return _identity(_active_guest(directory, run), directory)


def prepare(directory, repository, revision, qualified_fixture, run_directory):
    git = ReleaseGit(repository)
    verify_runtime_sources(git, revision, "http")
    candidate_pin = dispatch.nixpkgs_pin(git.file(revision, "flake.lock"))
    run = _attempt(run_directory, "prepare")
    guest, disk = _start(directory, run)
    pin = dispatch.prefetch(run, "candidate-nixpkgs", candidate_pin)
    if pin != disk["runner_nixpkgs"]:
        guest.add_nixpkgs("candidate", pin)
    destination = SEED + "/" + revision + "/infra/tests/"
    guest.remote("create-source", ["mkdir", "-p", destination, ROOTS + revision])
    guest.remote("runner-definition", ["tee", RUNNER_NIX], input_path=dispatch.SYSTEM)
    for name in RUNTIME_SOURCES["http"]:
        guest.remote("source-" + name, ["tee", destination + name], input_path=ROOT / "infra/tests" / name)
    outputs = guest.build("candidate", revision, pin, "http")
    path_info = run.directory / outputs["path_info"]
    paths = json.loads(path_info.read_bytes())
    outputs.update(revision=revision, target="lab", domain=guest.owner["domain"], disk_serial=guest.owner["disk_serial"],
                   system_nar_hash=paths[outputs["system"]]["narHash"], path_info=str(path_info))
    require(all(outputs[field] == qualified_fixture[field] for field in ("workload", "fixture", "fixture_nar_hash")),
            "Persistent build differs from the exact qualified fixture")
    for role in ("system", "fixture"):
        guest.remote("retain-" + role, ["nix-store", "--add-root", ROOTS + revision + "/" + role,
                                      "--realise", outputs[role]])
    return outputs


def verify(directory, outputs, run_directory):
    run = _attempt(run_directory, "verify")
    guest = _active_guest(directory, run)
    revision = outputs["revision"]
    require(dispatch.SHA.fullmatch(revision), "Unexpected revision in persistent target manifest")
    for role in ("system", "fixture"):
        path = outputs[role]
        require(STORE_PATH.fullmatch(path) and NAR_HASH.fullmatch(outputs[role + "_nar_hash"]),
                "Invalid artifact identity")
        _, rooted = guest.remote("root-" + role, ["readlink", "-f", ROOTS + revision + "/" + role])
        require(rooted.read_text().strip() == path, f"Persistent {role} root changed")
        _, info = guest.remote("hash-" + role, ["nix", "path-info", "--json", path])
        require(json.loads(info.read_bytes())[path]["narHash"] == outputs[role + "_nar_hash"],
                f"Persistent {role} NAR hash differs")


def activate(directory, revision, outputs, run_directory):
    require(revision == outputs["revision"], "Manifest revision differs from activation request")
    verify(directory, outputs, run_directory)
    run = _attempt(run_directory, "activate")
    guest = _active_guest(directory, run)
    before = _identity(guest, directory)
    guest.select_boot_entry("candidate", outputs["system"])
    guest.remote("candidate-reboot", ["systemctl", "reboot"], allowed=(0, 255))
    guest.wait_boot("candidate", before["boot_id"])
    # The release controller records a failed smoke independently of an interrupted switch.
    return read_state(directory, run_directory)


def _smoke_https(guest, revision):
    owner = guest.owner
    address = f"{HOSTNAME}:443:127.0.0.1:{owner['https_port']}"
    for retry in range(10):
        label = f"persistent-https-{retry}"
        body = guest.run.directory / (label + ".body")
        status, response_code = guest.run.exec(label, [
            "curl", "-q", "--noproxy", "*", "--proto", "=https", "--silent", "--show-error",
            "--connect-timeout", "3", "--max-time", "8", "--max-filesize", "4096",
            "--connect-to", address, "--cacert", str(guest.ca), "--output", str(body),
            "--write-out", "%{response_code}", f"https://{HOSTNAME}/",
        ], allowed=(0, 7, 28, 35, 52, 56))
        if status == 0:
            require(response_code.read_bytes() == b"200", "Persistent HTTPS smoke requires a 200 response")
            require(read_bytes(body) == (revision + "\n").encode("ascii"),
                    "Persistent HTTPS endpoint is serving another revision")
            return dict(https_status=200, https_status_evidence=str(response_code),
                        https_response=body.name, https_evidence=str(body))
        time.sleep(1)
    raise RuntimeError(f"No pinned HTTPS response for the persistent target. See {guest.run.directory}")


def observe(directory, revision, outputs, run_directory):
    require(revision == outputs["revision"], "Manifest revision differs from observation request")
    run = _attempt(run_directory, "smoke")
    guest = _active_guest(directory, run)
    observed = _identity(guest, directory)
    require(observed["revision"] == revision and all(observed[key] == outputs["system"]
            for key in ("system", "booted", "profile")), "Unexpected revision or running target closure")
    return {**observed, **_smoke_https(guest, revision)}
