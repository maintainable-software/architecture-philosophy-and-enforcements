"""Own the persistent counter VM and each independently seeded rehearsal disk."""

import hashlib
import os
from pathlib import Path
import uuid

from homelab_disk_state import canonical, outside_checkout, private, read_json, require, write_json
from homelab_gitlab_target import _assets, _attempt, _check_disk, _guest, _identity, dispatch
from homelab_qualification_guest import SEED
from homelab_qualification_resources import LIBVIRT, PROJECT, capacity, domain_xml, owned_domain, ports, teardown, virsh


TARGETS = ("counter", "counter-partial", "counter-recovery")


def _names(domain, disposable, target):
    require(target in TARGETS, "Unknown counter target")
    suffix = "counter-qual-" + domain.hex if disposable else target
    return {
        "name": "nixos-homelab-" + suffix, "run_id": suffix,
        "hostname": suffix + ".test", "disk_serial": "counter-" + domain.hex[:12],
    }


def _owner(directory, *, create=False, disposable=False, target="counter"):
    path = directory / "owner.json"
    if create and not os.path.lexists(path):
        require(not any(directory.iterdir()), "Counter VM directory already contains unregistered state")
        domain = uuid.uuid4()
        ssh, https = ports()
        write_json(path, {
            "domain": str(domain), "connection": LIBVIRT, "project": PROJECT,
            "disposable": disposable, "target": target, **_names(domain, disposable, target),
            "network": "10.78.0.0/24", "ipv4": "10.78.0.15", "ssh_port": ssh, "https_port": https,
        })
    owner = read_json(path)
    role = owner.get("disposable")
    require(type(role) is bool and owner["project"] == PROJECT and owner["connection"] == LIBVIRT,
            "Unexpected counter VM owner")
    require(owner.get("target", "counter") == target, "Counter VM belongs to a different target")
    names = _names(uuid.UUID(owner["domain"]), role, target)
    require(all(owner[key] == value for key, value in names.items()), "Counter VM identity mismatch")
    require(not create or role == disposable, "Counter VM role differs from the requested role")
    return owner


def _directory(path, *, create=False):
    directory = canonical(Path(path))
    outside_checkout(directory)
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(directory, directory=True)
    return directory


def _observe(guest):
    observer = _guest(guest.directory, guest.owner, _attempt(guest.run.directory, "identity"))
    return _identity(observer, guest.directory)


def identity(guest):
    """Verify the host file, libvirt disk and pinned guest's filesystem marker together."""
    directory, owner = guest.directory, guest.owner
    require(_owner(directory, target=owner.get("target", "counter")) == owner, "Recorded counter owner changed")
    _check_disk(directory / "assets")
    require(owned_domain(directory, owner) and virsh("domstate", owner["domain"]).strip() == "running",
            "Counter VM is not running on its owned disk")
    return _observe(guest)


def ensure(directory, run_directory, *, disposable=False, target="counter"):
    """Start an enrolled target or establish the identities for its first boot."""
    directory = _directory(directory, create=True)
    run = _attempt(_directory(run_directory, create=True), "counter-start")
    owner = _owner(directory, create=True, disposable=disposable, target=target)
    require(not (directory / "teardown.json").exists(), "A completed disposable allocation cannot be reused")
    anchor = directory / "anchor.json"
    if anchor.exists():
        _check_disk(directory / "assets")
    runner_pin = dispatch.nixpkgs_pin((dispatch.ROOT / "flake.lock").read_bytes())
    _assets(directory, owner, run, runner_pin)
    present = owned_domain(directory, owner)
    if not present:
        require(owner["name"] not in virsh("list", "--all", "--name").split(),
                "Counter VM name already belongs to another domain")
        capacity(directory)
        definition = run.directory / "domain.xml"
        definition.write_text(domain_xml(directory, owner))
        virsh("create" if disposable else "define", str(definition))
        require(owned_domain(directory, owner), "Libvirt did not retain the counter disk and owner")
    if virsh("domstate", owner["domain"]).strip() == "shut off":
        capacity(directory)
        virsh("start", owner["domain"])
    guest = _guest(directory, owner, run)
    guest.wait_boot("counter")
    if not anchor.exists():
        marker = run.directory / "enrollment-marker"
        marker.write_text("Counter disk " + owner["domain"] + "\n")
        guest.remote("enroll-disk", ["bash", "-euc", '''
          if test -e "$1"; then cmp - "$1"; else (set -C; cat > "$1"); fi
        ''', "--", SEED + "/marker"], input_path=marker)
        _, root = guest.remote("enroll-filesystem", ["findmnt", "-rn", "-o", "UUID", "/"])
        root_uuid = root.read_text().strip()
        require(str(uuid.UUID(root_uuid)) == root_uuid, "Missing counter filesystem UUID")
        write_json(anchor, {"root_uuid": root_uuid, "marker_sha256": hashlib.sha256(marker.read_bytes()).hexdigest()})
    identity(guest)
    return guest


def connect(directory, run_directory, *, target="counter"):
    """Open pinned SSH to the enrolled, running counter VM for an observation."""
    directory = _directory(directory)
    owner = _owner(directory, target=target)
    require(not owner["disposable"], "Cannot connect to a disposable VM as a persistent counter target")
    guest = _guest(directory, owner, _attempt(_directory(run_directory, create=True), "counter-read"))
    identity(guest)
    return guest


def cleanup(directory, *, target="counter"):
    """Destroy only the recorded disposable VM and verify its disk and domain disappeared."""
    directory = _directory(directory)
    owner = _owner(directory, target=target)
    require(owner["disposable"], "The persistent counter disk cannot be cleaned up")
    if os.path.lexists(directory / "assets"):
        _check_disk(directory / "assets")
    return teardown(directory, owner)
