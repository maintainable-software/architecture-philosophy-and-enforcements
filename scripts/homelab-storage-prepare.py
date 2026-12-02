"""Prepare the pinned probe, substituting all upstream inputs before small builds."""

import json
import os
from pathlib import Path
import re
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


def store_path(name, *, derivation=False):
    # Nix JSON v4 uses store basenames, never arbitrary relative paths.
    if (not isinstance(name, str) or
            not re.fullmatch(r"[0123456789abcdfghijklmnpqrsvwxyz]{32}-[A-Za-z0-9+._?=-]+", name) or
            name.endswith(".drv") != derivation):
        raise RuntimeError("Expected a concrete Nix store basename.")
    return f"/nix/store/{name}"


def derivations(paths):
    if not paths or any(not isinstance(path, str) or
                        store_path(path.removeprefix("/nix/store/"), derivation=True) != path
                        for path in paths):
        raise RuntimeError("Expected explicit derivation paths in /nix/store.")
    document = json.loads(command("nix", "derivation", "show", *paths).stdout)
    if (not isinstance(document, dict) or document.get("version") != 4 or
            not isinstance(document.get("derivations"), dict)):
        raise RuntimeError("Expected pinned Nix derivation JSON version 4.")
    graph = {}
    for name, node in document["derivations"].items():
        if not isinstance(node, dict) or node.get("version") != 4:
            raise RuntimeError("Expected pinned Nix derivation JSON version 4 nodes.")
        graph[store_path(name, derivation=True)] = node
    if set(graph) != set(paths):
        raise RuntimeError("Nix did not return the exact requested derivation graph.")
    return graph


def selected_outputs(node, names):
    outputs = node.get("outputs")
    if not isinstance(outputs, dict):
        raise RuntimeError("Derivation outputs are unresolved; refusing to build.")
    paths = []
    for name in names:
        if not isinstance(name, str) or not name or not isinstance(outputs.get(name), dict):
            raise RuntimeError("Input references an unresolved derivation output.")
        paths.append(store_path(outputs[name].get("path")))
    return paths


def prepare(report, report_path):
    output_path = command("nix", "eval", *LOCKED, "--raw", f"{TARGET}.outPath").stdout.strip()
    if store_path(output_path.removeprefix("/nix/store/")) != output_path:
        raise RuntimeError("The probe output must use the existing /nix/store.")
    output = Path(output_path)
    report["output"] = str(output)
    if all((output / name).is_file() for name in ("kernel", "initrd", "dac-control.raw")):
        report["already_present"] = True
        return output

    # Read just the five repo build nodes and their immediate upstream inputs.
    # Do not realize (or recurse into) the kernel's compiler/source dependency tree.
    root = command("nix", "eval", *LOCKED, "--raw", f"{TARGET}.drvPath").stdout.strip()
    builds = json.loads(command("nix", "eval", *LOCKED, "--json", f"{TARGET}.probeBuilds").stdout)
    if not isinstance(builds, list) or not all(isinstance(path, str) for path in builds):
        raise RuntimeError("Expected explicit small probe derivation paths.")
    local = [root, *builds]
    if len(local) != 5 or len(set(local)) != 5:
        raise RuntimeError("Expected the five explicit small probe derivations.")
    graph = derivations(local)
    if selected_outputs(graph[root], ["out"]) != [str(output)]:
        raise RuntimeError("Probe derivation output does not match the evaluated artifact.")
    upstream = {}
    for node in graph.values():
        node_inputs = node.get("inputs")
        if not isinstance(node_inputs, dict) or not isinstance(node_inputs.get("drvs"), dict):
            raise RuntimeError("Expected static derivation inputs; refusing to build.")
        for name, reference in node_inputs["drvs"].items():
            derivation = store_path(name, derivation=True)
            if (not isinstance(reference, dict) or reference.get("dynamicOutputs") != {} or
                    not isinstance(reference.get("outputs"), list) or not reference["outputs"] or
                    not all(isinstance(output, str) and output for output in reference["outputs"])):
                raise RuntimeError("Unsupported dynamic or unresolved input; refusing to build.")
            if derivation in graph:
                selected_outputs(graph[derivation], reference["outputs"])
            else:
                upstream.setdefault(derivation, set()).update(reference["outputs"])
    descriptions = derivations(list(upstream))
    inputs = sorted({path for drv, outputs in upstream.items()
                     for path in selected_outputs(descriptions[drv], outputs)})
    if not inputs:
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
