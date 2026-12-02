"""Confine pinned nixos-anywhere's SSH, key-copy and store transfers to one verified boot."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

from homelab_disk_state import identity, private, require
from homelab_disk_storage import command
from homelab_enrollment_store import NATIVE_FILESYSTEMS
from homelab_installer_ssh import ssh_options, ssh_run


def environment():
    # Keep the caller's HOME; it is never repurposed as a staging directory.
    return {name: value for name, value in os.environ.items()
            if not name.startswith("SSH_") and name not in (
                "DISPLAY", "BASH_ENV", "ENV", "NIX_SSHOPTS", "NIX_SSH", "SHELLOPTS", "BASHOPTS")}


def tool_output(*args):
    result = subprocess.run([str(arg) for arg in args], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
                            env={**environment(), "LC_ALL": "C"},
                            pass_fds=(9,) if os.environ.get("HOMELAB_OPERATION_ID") else ())
    require(result.returncode == 0 and len(result.stdout) < 32768,
            "Identity projection failed; private tool output withheld")
    return result.stdout.decode().strip()


@contextmanager
def temporary_tree(*, secrets, base=None):
    base = Path(base if base is not None else ("/dev/shm" if secrets else "/tmp")).resolve(strict=True)
    mounts = json.loads(command("findmnt", "--json", "--target", base, "--output", "FSTYPE,OPTIONS"))["filesystems"]
    require(len(mounts) == 1 and "rw" in mounts[0]["options"].split(","), "Temporary filesystem is not writable")
    kind, options = mounts[0]["fstype"], mounts[0]["options"].split(",")
    require(kind == "tmpfs" if secrets else kind in NATIVE_FILESYSTEMS | {"tmpfs"},
            "Secrets require tmpfs; public transport helpers require a native filesystem")
    require(secrets or "noexec" not in options, "Public SSH helper filesystem must allow execution")
    with tempfile.TemporaryDirectory(prefix="hl-install-" if secrets else "hl-ssh-", dir=base) as name:
        path = Path(name)
        private(path, directory=True)
        require(not re.search(r"\s", str(path)), "SSH helper paths cannot contain whitespace")
        yield path


def new_file(path, data, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fchmod(stream.fileno(), mode)


def stage_identity(root, sources, manifest, role):
    """Only these two private files may enter the root payload; no secret is returned."""
    require(set(sources) == {"host", "age"} and role in ("builder", "app"), "Unexpected identity staging inputs")
    payload = root / "payload"
    for relative, mode in (("", 0o755), ("etc", 0o755), ("etc/ssh", 0o755),
                           ("var", 0o755), ("var/lib", 0o755), ("var/lib/sops-nix", 0o700)):
        directory = payload / relative
        directory.mkdir(mode=mode)
        directory.chmod(mode)  # Only our freshly created payload directories.
    destinations = {"host": payload / "etc/ssh/ssh_host_ed25519_key", "age": payload / "var/lib/sops-nix/key.txt"}
    for name, source in sources.items():
        before = private(source)
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            require(identity(os.fstat(stream.fileno())) == before, "Enrolled identity changed while opening")
            data = stream.read(16385)
            require(0 < len(data) <= 16384, "Enrolled identity has an unexpected size")
            new_file(destinations[name], data)
            require(identity(os.fstat(stream.fileno())) == before, "Enrolled identity changed while staging")
        private(destinations[name])
    public = tool_output("ssh-keygen", "-y", "-P", "", "-f", destinations["host"]).split()
    require(" ".join(public[:2]) == manifest["ssh"][role + "_host"], "Staged host identity differs from public enrollment")
    require(tool_output("age-keygen", "-y", destinations["age"]) == manifest["age"][role],
            "Staged age identity differs from public enrollment")
    return payload


def stop_process(process):
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            process.wait(timeout=5)
            return
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)


@contextmanager
def verified_forward(hostname, known_hosts, key, scratch, helpers):
    """There is no TCP listener to be replaced after the outer connection dies."""
    socket_path = scratch / "ssh.sock"
    require(len(os.fsencode(socket_path)) < 104, "Private UNIX forwarding path is too long")
    real_ssh = str(Path(shutil.which("ssh") or "").resolve(strict=True))
    require(real_ssh.startswith("/nix/store/"), "Use the pinned OpenSSH executable")
    outer_options = ssh_options(known_hosts, key, forwarding=True)
    outer_options[0] = real_ssh
    process = subprocess.Popen([
        *outer_options, "-N", "-o", "ExitOnForwardFailure=yes", "-o", "StreamLocalBindUnlink=no",
        "-o", "StreamLocalBindMask=0177", "-L", str(socket_path) + ":127.0.0.1:22", "root@" + hostname,
    ], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        env=environment(), start_new_session=True,
        pass_fds=(9,) if os.environ.get("HOMELAB_OPERATION_ID") else ())
    try:
        deadline = time.monotonic() + 20
        while not socket_path.exists():
            require(process.poll() is None and time.monotonic() < deadline,
                    "Strict installer forward failed; no secret was staged")
            time.sleep(0.1)
        info = socket_path.lstat()
        require(stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o600, "Unexpected private forward permissions")
        python = str(Path(sys.executable).resolve(strict=True))
        proxy = helpers / "proxy"
        source = Path(__file__).with_name("homelab_ssh_proxy.py").read_text()
        new_file(proxy, ("#!" + python + " -I\n" + source + "\n").encode(), 0o700)
        # A separate executable holds fixed arguments. ProxyCommand itself has
        # no whitespace, so nixos-anywhere's flattened NIX_SSHOPTS preserves it.
        launcher = helpers / "connect"
        new_file(launcher, ("#!" + python + " -I\nimport os\nos.execv(" + repr(str(proxy))
                 + ", " + repr([str(proxy), str(socket_path), str(process.pid)]) + ")\n").encode(), 0o700)
        inner = ssh_options(known_hosts, key, proxy=str(launcher), host_alias=hostname)
        inner[0] = real_ssh
        ssh_run(inner, hostname, "true", timeout=30)
        # The pinned package puts its runtime tools before PATH but OpenSSH
        # after PATH. This wrapper also covers ssh-copy-id and Nix's ssh child.
        # Nix supplies PermitLocalCommand=yes and LocalCommand=echo started for
        # connection readiness. Omit only this wrapper's earlier prohibition;
        # regular SSH, the outer forward and our direct probes keep it.
        wrapper_options = inner.copy()
        local_command = wrapper_options.index("PermitLocalCommand=no")
        del wrapper_options[local_command - 1:local_command + 1]
        wrapper = helpers / "ssh"
        new_file(wrapper, ("#!" + python + " -I\nimport os, sys\nos.execv(" + repr(real_ssh)
                 + ", " + repr(wrapper_options) + " + sys.argv[1:])\n").encode(), 0o700)
        yield dict(options=inner, proxy=str(launcher), path=str(helpers), process=process)
        require(process.poll() is None, "Authenticated installer forwarding ended unexpectedly")
    finally:
        stop_process(process)
        process.stderr.close()


def install_over_forward(*, hostname, known_hosts, key, manifest, descriptor, sources,
                         artifacts, log_path, preflight, begin, observe, private_temporary_root=None):
    """Network-only primitive: no libvirt, disk allocation or journal acquisition.

    The caller owns durable intent through begin(), and supplies custody paths
    for exactly the selected role. A failed/interrupted execution must never be
    retried as a fresh installation by the caller.
    """
    preflight(ssh_options(known_hosts, key))  # Strict rejection precedes staging/forwarding.
    with temporary_tree(secrets=True, base=private_temporary_root) as scratch, temporary_tree(secrets=False) as helpers:
        with verified_forward(hostname, known_hosts, key, scratch, helpers) as forward:
            preflight(forward["options"])
            custody = sources(scratch) if callable(sources) else sources
            payload = stage_identity(scratch, custody, manifest, descriptor["role"])
            require(forward["process"].poll() is None, "Verified forwarding ended before installation")
            args = [artifacts["installer"] + "/bin/nixos-anywhere", "--build-on", "local", "--phases", "disko,install",
                    "--store-paths", artifacts["guard"], artifacts["system"],
                    "--no-substitute-on-destination", "-i", str(key), "--extra-files", str(payload),
                    "--ssh-option", "ProxyCommand=" + forward["proxy"], "root@" + hostname]
            child_env = {**environment(), "TMPDIR": str(scratch), "LC_ALL": "C",
                         "PATH": forward["path"] + os.pathsep + os.environ.get("PATH", "")}
            log_fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(log_fd, "wb") as log:
                begin()  # Durable install-started intent must precede any disko action.
                process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                           env=child_env, start_new_session=True,
                                           pass_fds=(9,) if os.environ.get("HOMELAB_OPERATION_ID") else ())
                try:
                    require(process.wait(timeout=7200) == 0,
                            "First installation failed; preserve the consumed intent and inspect the private log")
                finally:
                    stop_process(process)
                log.flush()
                os.fsync(log.fileno())
            return observe(forward["options"])
