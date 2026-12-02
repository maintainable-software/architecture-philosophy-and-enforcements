"""Retain the public flake media and firmware; allocate only tiny private VARS files."""

import os
from pathlib import Path
import re
import subprocess

from homelab_disk_state import REPO, private, require, same_identity
from homelab_disk_storage import command
from homelab_enrollment_store import new_private_file, private_directory


OUTPUTS = {"installer": ("lab-installer", "iso/homelab-installer-x86_64-linux.iso"),
           "firmware": ("lab-firmware", "FV/OVMF_CODE.fd")}


def retain_assets(state, record, save):
    directory = state / "lab/gcroots"
    private_directory(directory)
    for name, (package, relative) in OUTPUTS.items():
        output = command("nix", "eval", "--raw", str(REPO) + f"#packages.x86_64-linux.{package}.outPath").strip()
        require(re.fullmatch(r"/nix/store/[a-z0-9]{32}-[^/]+", output), "Invalid flake output path")
        root = directory / name
        expected = dict(output=output, gcroot=str(root), file=str(Path(output) / relative))
        if name in record["assets"]:
            require(record["assets"][name] == expected,
                    "Flake media changed since lab creation; preserve the running lab and reconcile explicitly")
        else:
            require(not root.exists() and not root.is_symlink(), "Unrecorded asset GC root exists")
            record["assets"][name] = expected
            save()  # The root and exact store result are recorded before realization.
        if root.is_symlink():
            require(root.lstat().st_uid == os.geteuid() and os.readlink(root) == output,
                    "Asset GC root differs from its recorded output")
        else:
            require(not root.exists(), "Asset root was replaced by a file")
        # A retained output is not necessarily still registered with the GC.
        # Re-register the same link using Nix, without ever changing its target.
        result = subprocess.run(
            ["nix", "build", "--out-link", str(root), str(REPO) + "#" + package],
            cwd=REPO, stdin=subprocess.DEVNULL, timeout=1800, pass_fds=(9,),
        )
        require(result.returncode == 0, f"Unable to realize and retain {package}")
        require(root.is_symlink() and os.readlink(root) == output and Path(expected["file"]).is_file(),
                "Built asset does not match the recorded GC root")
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
