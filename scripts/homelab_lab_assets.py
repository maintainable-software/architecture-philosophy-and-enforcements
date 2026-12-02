"""Retain the public flake media and firmware; allocate only tiny private VARS files."""

import json
import os
from pathlib import Path
import re
import stat
import subprocess

from homelab_disk_state import REPO, private, require, same_identity
from homelab_disk_storage import command
from homelab_enrollment_store import new_private_file, private_directory


OUTPUTS = {"installer": ("lab-installer", "iso/homelab-installer-x86_64-linux.iso"),
           "firmware": ("lab-firmware", "FV/OVMF_CODE.fd")}


def check_gcroot(root, output, *, recorded):
    try:
        info = root.lstat()
    except FileNotFoundError:
        return False
    require(recorded, "Unrecorded asset GC root exists")
    require(stat.S_ISLNK(info.st_mode) and info.st_uid == os.geteuid()
            and info.st_gid == os.getegid() and os.readlink(root) == output,
            "Asset GC root differs from its recorded output or owner")
    return True


def retain_asset(directory, assets, name, package, relative, selected, save):
    output, output_name = selected["path"], selected["name"]
    root = directory / name
    # nix build treats --out-link as a prefix and suffixes non-"out" outputs.
    # Inspect the evaluated output name; never infer it from the store basename.
    build_root = root if output_name == "out" else directory / f"{name}-{output_name}"
    expected = dict(output=output, gcroot=str(root), file=str(Path(output) / relative))
    recorded = name in assets
    if recorded:
        require(assets[name] == expected,
                "Flake media changed since lab creation; preserve the running lab and reconcile explicitly")
    for candidate in {root, build_root}:
        check_gcroot(candidate, output, recorded=recorded)
    if not recorded:
        assets[name] = expected
        save()  # The canonical root and exact store result precede realization.
    result = subprocess.run(
        ["nix", "build", "--out-link", str(root), str(REPO) + f"#{package}^{output_name}"],
        cwd=REPO, stdin=subprocess.DEVNULL, timeout=1800, pass_fds=(9,),
    )
    require(result.returncode == 0, f"Unable to realize and retain {package}")
    require(check_gcroot(build_root, output, recorded=True) and Path(expected["file"]).is_file(),
            "Built asset does not match the recorded GC root")
    if build_root != root:
        # Preserve a correctly retained firmware-fd from an interrupted old run.
        # The exact store path has no derivation-output suffix under --add-root.
        check_gcroot(root, output, recorded=True)
        result = subprocess.run(
            ["nix-store", "--realise", output, "--add-root", str(root)],
            cwd=REPO, stdin=subprocess.DEVNULL, timeout=1800, pass_fds=(9,),
        )
        require(result.returncode == 0, f"Unable to register the canonical GC root for {package}")
    require(check_gcroot(root, output, recorded=True), "Canonical asset GC root was not created")


def retain_assets(state, record, save):
    directory = state / "lab/gcroots"
    private_directory(directory)
    for name, (package, relative) in OUTPUTS.items():
        selected = json.loads(command(
            "nix", "eval", "--json", str(REPO) + f"#packages.x86_64-linux.{package}",
            # An attribute set with outPath is coerced to a JSON string by Nix.
            "--apply", "drv: { path = drv.outPath; name = drv.outputName; }",
        ))
        require(isinstance(selected, dict), "Invalid flake output metadata: expected an object")
        require(isinstance(selected.get("path"), str)
                and re.fullmatch(r"/nix/store/[a-z0-9]{32}-[^/]+", selected["path"]),
                "Invalid flake output path")
        require(isinstance(selected.get("name"), str)
                and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", selected["name"]),
                "Invalid flake output name")
        retain_asset(directory, record["assets"], name, package, relative, selected, save)
    firmware = Path(record["assets"]["firmware"]["output"])
    for filename in ("OVMF_CODE.fd", "OVMF_VARS.fd"):
        path = firmware / "FV" / filename
        require(path.resolve().is_relative_to("/nix/store") and path.is_file(), "Invalid pinned split firmware")
    require((firmware / "FV/OVMF_VARS.fd").stat().st_size <= 4 * 1024**2, "Unexpected VARS template size")


def ensure_nvram(guest, record, save):
    path = Path(guest["nvram"])
    if guest["nvram_identity"] is None:
        require(not path.exists() and not path.is_symlink(),
                "Unrecorded NVRAM file exists; retain it and reconcile the interrupted creation")
        template = Path(record["assets"]["firmware"]["output"]) / "FV/OVMF_VARS.fd"
        new_private_file(path, template.read_bytes())
        guest["nvram_identity"] = private(path)
        save()
    else:
        same_identity(path, guest["nvram_identity"])


def check_nvram(guest):
    require(guest["nvram_identity"] is not None, "Domain NVRAM allocation is incomplete")
    same_identity(Path(guest["nvram"]), guest["nvram_identity"])
