"""Install and observe the HTTP fixture in an owned qualification guest."""

import hashlib
import json
import shlex
import shutil
import time

from homelab_disk_state import require
from homelab_qualification_resources import start


STORE = "/nix/store/"
SEED = "/var/lib/homelab/qualification"
RUNNER_NIX = SEED + "/qualification-system.nix"
CANDIDATE_DIR = "/home/check/repository"
TOOLS = "/run/current-system/sw/bin"


class Guest:
    def __init__(self, run, owner, system_definition):
        self.run = run
        self.directory = run.directory
        self.owner = owner
        self.system_definition = system_definition
        self.assets = self.directory / "assets"
        self.ca = self.directory / "test-ca.crt"
        self.ssh = ["ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                    "-o", "StrictHostKeyChecking=yes", "-o", "GlobalKnownHostsFile=/dev/null",
                    "-o", f"UserKnownHostsFile={self.assets}/known_hosts", "-o", "ConnectTimeout=3",
                    "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
                    "-o", "ForwardAgent=no", "-i", str(self.assets / "operator"),
                    "-p", str(owner["ssh_port"])]

    def prepare(self, nixpkgs):
        self.assets.mkdir(mode=0o700)
        _, image_output = self.run.exec("runner-image", [
            "nix", "build", "--out-link", str(self.assets / "runner-image"), "--print-out-paths",
            "-f", str(self.system_definition),
            "--arg", "nixpkgs", nixpkgs, "--arg", "image", "true",
        ])
        image = image_output.read_text().strip()
        require(image.startswith(STORE) and "\n" not in image, "Unexpected trusted disk image output")
        media = self.assets / "media"
        media.mkdir(mode=0o700)
        self.run.exec("create-disk", [
            "qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", image + "/nixos.qcow2",
            str(self.assets / "system.qcow2"),
        ])
        self.run.exec("operator-key", ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f",
                                      str(self.assets / "operator")])
        self.run.exec("host-key", ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f",
                                  str(media / "ssh_host_ed25519_key")])
        shutil.copyfile(self.assets / "operator.pub", media / "authorized_keys")
        host_key = (media / "ssh_host_ed25519_key.pub").read_text().split()[:2]
        (self.assets / "known_hosts").write_text(
            f"[127.0.0.1]:{self.owner['ssh_port']} {' '.join(host_key)}\n")
        self.run.exec("test-certificate", [
            "openssl", "req", "-x509", "-newkey", "ed25519", "-nodes", "-days", "2",
            "-subj", f"/CN={self.owner['hostname']}",
            "-addext", f"subjectAltName=DNS:{self.owner['hostname']}",
            "-keyout", str(media / "server.key"), "-out", str(media / "server.crt"),
        ])
        shutil.copyfile(media / "server.crt", self.ca)
        (media / "synthetic-secret").write_text("qualification fixture " + self.owner["domain"] + "\n")
        self.run.exec("identity-media", ["xorriso", "-as", "mkisofs", "-quiet", "-R",
                                       "-V", "HOMELABRUN", "-o", str(self.assets / "seed.iso"), str(media)])
        shutil.rmtree(media)
        start(self.directory, self.owner)
        boot = self.wait_boot("runner")
        _, isolation = self.remote("runner-isolation", ["bash", "-euc", r'''
          test ! -S /run/libvirt/libvirt-sock
          test -z "$(findmnt -rn -t 9p,virtiofs)"
          for endpoint in 192.168.100.10 192.168.100.20; do
            if timeout 2 bash -c 'exec 3<>/dev/tcp/"$1"/22' -- "$endpoint"; then exit 1; fi
            printf 'lab SSH endpoint unreachable %s\n' "$endpoint"
          done
        '''])
        return {"image": image, "boot": boot, "host_key": " ".join(host_key), "isolation": isolation.name}

    def remote(self, label, arguments, *, forward=(), **options):
        forwarding = ["-o", "ExitOnForwardFailure=yes"]
        for service in forward:
            forwarding += ["-R", {
                "nix": "127.0.0.1:443:cache.nixos.org:443",
                "npm": "127.0.0.2:443:registry.npmjs.org:443",
                "go": "127.0.0.3:443:proxy.golang.org:443",
                "go-sum": "127.0.0.4:443:sum.golang.org:443",
            }[service]]
        command = shlex.join(["env", "BASH_ENV=/dev/null", *arguments])
        return self.run.exec(label, [*self.ssh, *forwarding, "root@127.0.0.1", command], **options)

    def wait_boot(self, label, previous=None):
        for retry in range(75):
            status, reply = self.remote(f"{label}-boot-{retry}", ["cat", "/proc/sys/kernel/random/boot_id"],
                                        allowed=(0, 255), max_seconds=8)
            boot = reply.read_text().strip()
            if status == 0 and boot and boot != previous:
                return boot
            time.sleep(2)
        raise RuntimeError(f"No new pinned SSH boot for {label}")

    def send_sources(self, repository, candidate, baseline):
        wanted = self.directory / "git-wants"
        wanted.write_text(candidate + "\n" + (baseline + "\n" if baseline else ""))
        _, pack = self.run.exec("git-pack", ["git", "-C", str(repository), "pack-objects", "--stdout", "--revs"],
                                input_path=wanted)
        inputs = SEED + "/sources"
        self.remote("git-init", ["git", "init", "--bare", inputs])
        self.remote("git-import", ["git", "-C", inputs, "index-pack", "--stdin"], input_path=pack)
        self.remote("runner-definition", ["tee", RUNNER_NIX], input_path=self.system_definition)
        revisions = (baseline, candidate) if baseline and baseline != candidate else (candidate,)
        for revision in revisions:
            self.remote("checkout-" + revision, ["git", "-C", inputs, "worktree", "add",
                                                 "--detach", SEED + "/" + revision, revision])
        self.remote("check-repository", ["bash", "-euc", '''
          git -C "$1" update-ref refs/heads/qualification "$3"
          git clone --no-checkout --no-local "$1" "$2"
          git -C "$2" checkout --detach "$3"
          chown -R check:users "$2"
        ''', "--", inputs, CANDIDATE_DIR, candidate])
        pack.unlink()

    def check(self, label, arguments, *, forward=()):
        _, log = self.remote(label, [
            "runuser", "-u", "check", "--", "bash", "-euc", 'cd "$1"; shift; exec "$@"',
            "--", CANDIDATE_DIR, *arguments,
        ], forward=forward)
        return {"stdout": log.name}

    def add_nixpkgs(self, role, path):
        _, export = self.run.exec(f"{role}-nixpkgs-export", ["nix-store", "--export", path])
        self.remote(f"{role}-nixpkgs-import", ["nix-store", "--import"], input_path=export)
        export.unlink()

    def build(self, label, revision, nixpkgs):
        # The target configuration and its test keys come from the workstation.
        # Evaluation and build of the candidate fixture happen in the guest.
        common = [TOOLS + "/nix", "build", "--no-link", "--print-out-paths", "-f", RUNNER_NIX,
                  "--arg", "nixpkgs", nixpkgs, "--arg", "source", SEED + "/" + revision,
                  "--argstr", "revision", revision, "--argstr", "hostname", self.owner["hostname"],
                  "--argstr", "ipv4", self.owner["ipv4"]]
        outputs = {}
        for attribute in ("system", "fixture"):
            _, result = self.remote(f"{label}-{attribute}", common + [attribute], forward=("nix", "go", "go-sum"))
            output = result.read_text().strip()
            require(output.startswith(STORE) and "\n" not in output, f"Unexpected {attribute} output")
            outputs[attribute] = output
        _, result = self.remote(f"{label}-paths", [TOOLS + "/nix", "path-info", "--json",
                                                   outputs["system"], outputs["fixture"]])
        outputs["path_info"] = result.name
        return outputs

    def stage_runtime(self, system):
        _, result = self.remote("fixture-runtime", ["cat", system + "/etc/homelab-qualification-runtime"])
        commands = json.loads(result.read_text())
        runtime = {}
        for name in ("http", "proxy"):
            path = commands[name]
            require(path.startswith(STORE), "Fixture executable is outside the store")
            _, binary = self.remote("runtime-" + name, ["cat", "--", path])
            with binary.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            runtime[name] = {"store_path": path, "binary": str(binary), "sha256": digest}
        return runtime

    def seed_marker(self):
        marker = self.directory / "marker-input"
        marker.write_text("persistent qualification record " + self.owner["domain"] + "\n")
        self.remote("write-marker", ["tee", SEED + "/marker"], input_path=marker)
        return hashlib.sha256(marker.read_bytes()).hexdigest()

    def install(self, label, revision, outputs, previous_boot, marker_digest):
        system = outputs["system"]
        self.remote(f"{label}-profile", ["nix-env", "-p", "/nix/var/nix/profiles/system", "--set", system])
        self.remote(f"{label}-boot-entry", [system + "/bin/switch-to-configuration", "boot"])
        self.remote(f"{label}-reboot", ["systemctl", "reboot"], allowed=(0, 255))
        boot = self.wait_boot(label, previous_boot)
        _, result = self.remote(f"{label}-identity", ["bash", "-euc", '''
          printf '%s\n' "$(readlink -f /run/current-system)" "$(readlink -f /run/booted-system)" \
            "$(readlink -f /nix/var/nix/profiles/system)"
          cat /etc/homelab-qualification-revision
          lsblk -dno SERIAL /dev/vda
          findmnt -rn -o UUID /
          sha256sum "$1/marker" | cut -d ' ' -f1
        ''', "--", SEED])
        current, booted, profile, observed_revision, serial, root_uuid, marker = result.read_text().splitlines()
        require(current == booted == profile == system and observed_revision == revision
                and serial == self.owner["disk_serial"] and root_uuid and marker == marker_digest,
                f"Wrong revision, booted closure, disk, or marker after {label} reboot")
        for retry in range(10):
            status, response = self.curl(f"{label}-https-{retry}", self.owner["hostname"], ca=True,
                                         allowed=(0, 7, 28, 35, 52, 56))
            if status == 0:
                require(response.read_bytes() == (revision + "\n").encode(),
                        "Wrong revision from pinned HTTPS endpoint")
                break
            time.sleep(1)
        else:
            raise RuntimeError(f"No pinned HTTPS response for {label}")
        return {"boot_id": boot, "system": system, "fixture": outputs["fixture"], "revision": revision,
                "path_info": outputs["path_info"], "disk_serial": serial, "root_uuid": root_uuid,
                "marker_sha256": marker, "identity_log": result.name, "https_response": response.name}

    def curl(self, label, hostname, *, ca, allowed=(0,)):
        connect = f"{hostname}:443:127.0.0.1:{self.owner['https_port']}"
        arguments = ["curl", "-q", "--noproxy", "*", "--proto", "=https", "--silent", "--show-error",
                     "--fail", "--connect-timeout", "3", "--max-time", "8", "--connect-to", connect]
        if ca:
            arguments += ["--cacert", str(self.ca)]
        return self.run.exec(label, [*arguments, f"https://{hostname}/"], allowed=allowed)

    def fixture_suite(self):
        self.curl("fixture-wrong-ca", self.owner["hostname"], ca=False, allowed=(60,))
        self.curl("fixture-wrong-name", "untrusted.test", ca=True, allowed=(35, 60))
        _, result = self.remote("fixture-services", ["bash", "-euc", r'''
          http=homelab-fixture-http
          proxy=homelab-fixture-proxy
          systemctl is-active "$http" "$proxy"
          http_pid=$(systemctl show -p MainPID --value "$http")
          proxy_pid=$(systemctl show -p MainPID --value "$proxy")
          test "$(ps -o uid= -p "$http_pid" | xargs)" = "$(id -u "$http")"
          test "$(ps -o uid= -p "$proxy_pid" | xargs)" = "$(id -u "$proxy")"
          test "$(id -u "$http")" != "$(id -u "$proxy")"
          test "$(stat -c '%a:%U' /run/$http)" = "700:$http"
          test "$(stat -c '%a:%U' /run/$proxy)" = "700:$proxy"
          test "$(ss -H -ltn 'sport = :8080' | awk '{print $4}')" = "127.0.0.1:8080"
          secret="/run/credentials/$http.service/synthetic-secret"
          nsenter -t "$http_pid" -m -- runuser -u "$http" -- cat "$secret" |
            cmp - /var/lib/homelab/http-fixture/synthetic-secret
          if nsenter -t "$http_pid" -m -- runuser -u "$proxy" -- test -r "$secret"; then exit 1; fi
          printf '%s\n' 'distinct service identities, private paths, loopback upstream and credential access confirmed'
        '''])
        return {"stdout": result.name, "wrong_ca_exit": 60, "wrong_hostname_rejected": True}
