"""Prepare the pinned probe, substituting all upstream inputs before small builds."""

import json
import os
from pathlib import Path
import subprocess
import sys


REPO = Path(__file__).resolve().parent.parent
TARGET = f"{REPO}#packages.x86_64-linux.storage-probe"
LOCKED = ("--offline", "--no-update-lock-file", "--no-write-lock-file",
          "--option", "allow-import-from-derivation", "false")
GIB = 1024**3


def command(*args, timeout=60, check=True):
    result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            timeout=timeout, pass_fds=(9,), env={**os.environ, "LC_ALL": "C"})
    if check and result.returncode:
        raise RuntimeError(f"{args[0]} exited {result.returncode}: {result.stderr[-8192:]}")
    return result


def save(report, path):
    temporary = path.with_suffix(".next")
    with temporary.open("w") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def prepare(report, report_path):
    output = Path(command("nix", "eval", *LOCKED, "--raw", f"{TARGET}.outPath").stdout.strip())
    report["output"] = str(output)
    if not output.is_relative_to("/nix/store"):
        raise RuntimeError("The probe output must use the existing /nix/store.")
    if all((output / name).is_file() for name in ("kernel", "initrd", "dac-control.raw")):
        report["already_present"] = True
        return output

    # Read just the five repo build nodes and their immediate upstream inputs.
    # Do not realize (or recurse into) the kernel's compiler/source dependency tree.
    root = command("nix", "eval", *LOCKED, "--raw", f"{TARGET}.drvPath").stdout.strip()
    local = [root, *json.loads(command("nix", "eval", *LOCKED, "--json", f"{TARGET}.probeBuilds").stdout)]
    if len(set(local)) != 5:
        raise RuntimeError("Expected the five explicit small probe derivations.")
    graph = json.loads(command("nix", "derivation", "show", *local).stdout)
    if set(graph) != set(local):
        raise RuntimeError("Nix did not return the exact small-build graph.")
    upstream = {}
    for node in graph.values():
        for derivation, outputs in node["inputDrvs"].items():
            if derivation not in graph:
                if not isinstance(outputs, list):
                    raise RuntimeError("Unsupported dynamic upstream derivation; refusing to build.")
                upstream.setdefault(derivation, set()).update(outputs)
    descriptions = json.loads(command("nix", "derivation", "show", *upstream).stdout)
    inputs = sorted({descriptions[drv]["outputs"][name]["path"]
                     for drv, outputs in upstream.items() for name in outputs})
    if not inputs or any(not path.startswith("/nix/store/") or path.endswith(".drv") for path in inputs):
        raise RuntimeError("Upstream prerequisites must resolve to concrete store outputs.")
    report.update(small_derivations=local, upstream_outputs=inputs)
    report["stage"] = "measuring-upstream-closure"
    save(report, report_path)

    # Remote path-info downloads metadata only. Account for missing bytes, not
    # the size of prerequisites that already exist. Never build an upstream input.
    metadata = command("nix", "path-info", "--json", "--recursive", *inputs, check=False)
    if metadata.returncode:
        metadata = command("nix", "path-info", "--json", "--recursive", "--store",
                           "https://cache.nixos.org", *inputs, timeout=180)
    closure = json.loads(metadata.stdout)
    invalid = command("nix-store", "--check-validity", "--print-invalid", *closure, check=False)
    missing = invalid.stdout.split()
    if any(path not in closure for path in missing) or (invalid.returncode and not missing):
        raise RuntimeError(f"Cannot determine missing prerequisite bytes: {invalid.stderr[-4096:]}")
    missing_bytes = sum(closure[path]["narSize"] for path in missing)
    report.update(upstream_closure_bytes=sum(item["narSize"] for item in closure.values()),
                  missing_upstream_bytes=missing_bytes)
    config = json.loads(command("nix", "config", "show", "--json").stdout)
    # The pinned Nix uses state-dir/builds by default. Respect configured scratch
    # and account for its actual filesystem, including root or a small tmpfs.
    build_dir = Path(config["build-dir"]["value"] or
                     str(Path(os.environ.get("NIX_STATE_DIR", "/nix/var/nix")) / "builds"))
    parent = build_dir.resolve()
    while not parent.exists():
        parent = parent.parent
    report["build_directory"] = str(build_dir)
    budgets = {}
    for path, needed, purpose in ((Path("/"), 0, "OS reserve"),
                                  (Path("/nix/store"), 2 * missing_bytes + GIB // 8,
                                   "substitution and small outputs"),
                                  (parent, GIB // 2, "bounded small-build scratch")):
        device = os.stat(path).st_dev
        space = os.statvfs(path)
        budget = budgets.setdefault(device, dict(
            paths=[], required_bytes=0, available_bytes=space.f_bavail * space.f_frsize,
            reserve_bytes=5 * GIB if device == os.stat("/").st_dev else GIB // 2,
        ))
        budget["paths"].append(dict(path=str(path), purpose=purpose))
        budget["required_bytes"] += needed
    report["filesystem_budgets"] = list(budgets.values())
    for budget in budgets.values():
        if budget["available_bytes"] < budget["required_bytes"] + budget["reserve_bytes"]:
            raise RuntimeError("Insufficient space for missing substitutes, bounded scratch and "
                               "the OS/filesystem reserve; see preparation filesystem_budgets.")

    # Indirect GC roots keep these exact outputs alive until the five small
    # builds finish, so a concurrent GC cannot turn a missing input into a build.
    roots = Path(os.environ["HOMELAB_OBSERVATION_FILE"]).parent / "storage-preparation-roots"
    roots.mkdir(mode=0o700)
    try:
        report["stage"] = "substituting-upstream"
        save(report, report_path)
        print("[INFO] Substituting pinned probe prerequisites (source builds disabled).", file=sys.stderr, flush=True)
        command("nix", "build", "--max-jobs", "0", "--builders", "", "--option", "fallback", "false",
                "--option", "substituters", "https://cache.nixos.org/",
                "--out-link", str(roots / "input"), *inputs, timeout=900)
        command("nix", "path-info", *inputs)
        report["stage"] = "building-small-probe-derivations"
        save(report, report_path)
        print("[INFO] Building only the five small repository probe derivations.", file=sys.stderr, flush=True)
        command("nix", "build", "--offline", "--max-jobs", "1", "--builders", "",
                "--option", "build-dir", str(build_dir), "--option", "timeout", "120",
                "--option", "max-silent-time", "60", "--out-link",
                str(Path(os.environ["HOMELAB_OBSERVATION_FILE"]).parent / "storage-probe-artifact"),
                f"{root}^out", timeout=480)
        if not all((output / name).is_file() for name in ("kernel", "initrd", "dac-control.raw")):
            raise RuntimeError("Prepared artifact is missing a kernel, initrd or public control.")
        return output
    finally:
        for link in roots.iterdir():
            if not link.is_symlink() or os.readlink(link) not in inputs:
                raise RuntimeError("Unexpected preparation root; retain it for reconciliation.")
            link.unlink()
        roots.rmdir()


def main():
    os.umask(0o077)
    os.fstat(9)
    observation = Path(os.environ["HOMELAB_OBSERVATION_FILE"])
    report_path = observation.parent / "storage-preparation.json"
    report = dict(operation_id=os.environ["HOMELAB_OPERATION_ID"], status="unavailable", stage="evaluating")
    report["revision"] = command("git", "-C", str(REPO), "rev-parse", "--verify", "HEAD").stdout.strip()
    save(report, report_path)
    try:
        output = prepare(report, report_path)
        report["status"] = "passed"
        observation.write_text(f"Prepared pinned synthetic storage guest {output}; report {report_path}.\n")
        print(output)
        return 0
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        report["error"] = str(error)
        print(f"[UNAVAILABLE] Storage guest preparation: {error}", file=sys.stderr)
        return 1
    finally:
        save(report, report_path)


if __name__ == "__main__":
    raise SystemExit(main())
