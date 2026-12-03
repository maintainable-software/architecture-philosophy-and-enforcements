"""Pinned peers and exact committed build outputs for the M6 infrastructure fixture."""

import json
import re
import shlex
import subprocess
import time

from homelab_builder_connection import connection
from homelab_disk_state import REPO, private, read_json, require
from homelab_installer_ssh import ssh_options, ssh_result
from homelab_lab_state import enrollment, load_lab
from homelab_os_remote import deliver_source, source_api


SW = "/run/current-system/sw/bin/"
SUDO = "/run/wrappers/bin/sudo"
STATE = SW + "homelab-state"
BACKUP = SW + "homelab-backup"
STORE = re.compile(r"/nix/store/[a-z0-9]{32}-nixos-system-(app|builder)-[A-Za-z0-9.+_-]+")
REVISION = re.compile(r"[0-9a-f]{40}")


class Lab:
    def __init__(self, state, operation, directory):
        self.state = state
        self.operation = operation
        self.directory = directory
        self.manifest, operator = enrollment(state)
        self.lab = load_lab(state)
        self.guests = self.lab["configuration"]["guests"]
        custody = read_json(state / "enrollment/lab/record.json")
        self.peer = connection(state, self.manifest, custody["public_sha256"])
        app = self.guests["app"]
        hosts = state / "lab/installed-trust/app.known_hosts"
        private(hosts)
        require(hosts.read_text() == f"{app['hostname']},{app['ipv4']} {self.manifest['ssh']['app_host']}\n",
                "Installed app host pin differs from enrollment")
        self.app_options = ssh_options(hosts, operator)

    def run(self, role, args, *, label=None, timeout=90, data=None, check=True):
        hostname = self.guests[role]["hostname"]
        options = self.peer["options"] if role == "builder" else self.app_options
        result = ssh_result(options, hostname, shlex.join(str(arg) for arg in args), timeout=timeout,
                            user="operator", input_data=data)
        if label is not None:
            for suffix, payload in ((".stdout", result.stdout), (".stderr", result.stderr)):
                with (self.directory / (label + suffix)).open("xb") as output:
                    output.write(payload)
        require(not check or result.returncode == 0, f"Pinned {role} {label or args[0]} failed with {result.returncode}"
                + (f". Evidence {self.directory / (label + '.stderr')}" if label else ""))
        return result

    def root(self, role, *args, **kwargs):
        return self.run(role, [SUDO, "-n", "--", *args], **kwargs)

    def observe_app(self):
        program = """
import json, pathlib, subprocess
def run(*words): return subprocess.check_output(words, text=True).strip()
def path(name): return str(pathlib.Path(name).resolve(strict=True))
release = json.loads(pathlib.Path('/etc/homelab-release.json').read_text())
data = dict(release=release, boot_id=pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            system=path('/run/current-system'), profile=path('/nix/var/nix/profiles/system'),
            booted=path('/run/booted-system'), disk=run('lsblk', '-bdno', 'SERIAL,SIZE', '/dev/vda').split(),
            filesystems=[run('findmnt','-nro','UUID','--mountpoint', p) for p in ('/','/boot')],
            marker=run('sha256sum','/home/deploy/.homelab/os-marker').split()[0],
            marker_meta=run('stat','-c','%i %u %g %a','/home/deploy/.homelab/os-marker').split())
print(json.dumps(data))
"""
        value = json.loads(self.root("app", SW + "python3", "-I", "-", data=program.encode()).stdout)
        role = self.lab["guests"]["app"]["installation"]["descriptor"]
        require(value["release"]["role"] == "app" and value["release"]["target"] == "lab"
                and value["release"]["enrollment_id"] == self.manifest["enrollment_id"]
                and value["disk"] == [role["serial"], str(role["logical_bytes"])],
                "Pinned peer is not the enrolled original app disk")
        return value

    def fixture(self, *args, executable=STATE, **kwargs):
        return self.root("app", executable, *args, **kwargs)

    def build(self, revision, role):
        api = source_api()
        current = api["clean_command_revision"]()
        manifest, requested = api["public_request"](revision)
        require(manifest == self.manifest, "Build revision does not match enrolled public identity")
        expected = dict(**requested, **self.peer["expected"], operation_id=self.operation, command_revision=current)
        receipt = deliver_source(api, self.peer, expected, requested, self.operation, self.directory)
        configuration = "builder" if role == "builder" else "lab-recovery"
        output = f"#nixosConfigurations.{configuration}.config.system.build.toplevel"
        local = f"git+{REPO.as_uri()}?rev={revision}{output}"
        expected_system = subprocess.check_output(["nix", "eval", "--raw", "--no-write-lock-file", local + ".outPath"],
                                                  timeout=180, text=True).strip()
        require(STORE.fullmatch(expected_system), "Invalid exact system evaluation")
        link = f"/var/lib/homelab/build/m6-{role}-{revision}"
        remote = f"git+file://{receipt['repository']}?rev={revision}{output}"
        result = self.run("builder", [SUDO, "-n", "-H", "-u", "build", "--", SW + "nix", "build", "--no-write-lock-file",
                                      "--print-out-paths", "--out-link", link, remote], label="builder-build", timeout=7200)
        require(result.stdout.decode().strip() == expected_system, "Builder and workstation evaluated different closures")
        return expected_system

    def copy_app(self, system):
        config = read_json(self.state / "releases/lab/config.json")
        program = """
import os, pathlib, sys, tempfile
os.environ['PATH'] = '/run/current-system/sw/bin:/run/wrappers/bin'
sys.path.insert(0, sys.argv[1] + '/scripts')
from homelab_os_deploy import copy_closure
base = pathlib.Path('/var/lib/homelab/deploy')
directory = tempfile.mkdtemp(prefix=sys.argv[3] + '-m6-copy-', dir=base)
print(directory, flush=True)
key = pathlib.Path('/etc/homelab/deployment-key-path').read_text().strip()
copy_closure(sys.argv[2], pathlib.Path(key), pathlib.Path('/etc/homelab/app-known-hosts'), pathlib.Path(directory))
"""
        return self.run("builder", [SUDO, "-n", "-H", "-u", "deploy", "--", SW + "python3", "-I", "-B", "-c", program,
                                    config["tooling"], system, self.operation], label="builder-copy", timeout=3700)

    def app_boot(self, system, revision, before):
        self.root("app", SW + "homelab-activate", "switch", system, revision, timeout=240, label="app-switch")
        self.root("app", SW + "systemctl", "--no-block", "reboot", check=False, label="app-reboot")
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            try:
                after = self.observe_app()
                require(after["boot_id"] != before["boot_id"], "New boot is pending")
                require(after["release"]["revision"] == revision
                        and all(after[key] == system for key in ("system", "profile", "booted")),
                        "New boot is not the requested generation")
                require(all(after[key] == before[key] for key in ("disk", "filesystems", "marker", "marker_meta")),
                        "Enrolled app disk or marker changed")
                return after
            except RuntimeError as error:
                last = error
                time.sleep(2)
        raise RuntimeError(f"Requested app generation was not observed after reboot: {last}")
