"""Generate and verify lab identities and their narrowly scoped SOPS documents."""

import base64
import json
import os
from pathlib import Path
import re
import secrets
import subprocess

from homelab_disk_state import identity, private, read_bytes, require, sync_directory


SSH_FILES = {
    "operator": "operator_ed25519",
    "deployment": "deployment_ed25519",
    "builder_host": "builder_ssh_host_ed25519_key",
    "app_host": "app_ssh_host_ed25519_key",
    "backup_sftp": "backup_sftp_ed25519",
}
AGE_FILES = {role: f"{role}.age" for role in ("builder", "app", "recovery")}
KEY_FILES = {*SSH_FILES.values(), *AGE_FILES.values(), "restic-password"}
PUBLIC_FILES = {"identity.json", "builder.sops.json", "app.sops.json"}
SEALED_FIELDS = {
    "builder": {"deployment_ssh_private_key"},
    "app": {"restic_password", "backup_sftp_private_key"},
}


def encoded(value):
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def object_json(data):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            require(key not in value, "Duplicate JSON field in enrollment material")
            value[key] = item
        return value

    value = json.loads(data, object_pairs_hook=unique)
    require(isinstance(value, dict), "Enrollment material must contain a JSON object")
    return value


class KeyTools:
    """Subprocess output stays in memory; diagnostics can never echo private input."""

    def __init__(self, empty_config):
        private(empty_config, directory=True)
        require(not any(empty_config.iterdir()), "Enrollment tool configuration must be empty")
        # HOME is deliberately absent. SOPS otherwise also loads ~/.ssh identities,
        # even when SOPS_AGE_KEY_FILE was explicitly supplied. No user/provider
        # environment, agent socket, key command or global configuration is inherited.
        self.environment = {
            "PATH": os.environ.get("PATH", ""), "LANG": "C", "LC_ALL": "C",
            "XDG_CONFIG_HOME": str(empty_config),
        }

    def run(self, *args, data=None, age_key=None, succeeds=True):
        environment = self.environment.copy()
        descriptors = [9]  # A still-running child retains the operation lock.
        descriptor = None
        try:
            if age_key is not None:
                before = private(age_key)
                descriptor = os.open(age_key, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                require(identity(os.fstat(descriptor)) == before, "Age identity changed while opening")
                environment["SOPS_AGE_KEY_FILE"] = f"/proc/self/fd/{descriptor}"
                descriptors.append(descriptor)
            result = subprocess.run(
                [str(arg) for arg in args], input=data if data is not None else b"",
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment,
                cwd=self.environment["XDG_CONFIG_HOME"], pass_fds=tuple(descriptors), timeout=60,
            )
        finally:
            if descriptor is not None:
                os.close(descriptor)
        if succeeds:
            require(result.returncode == 0, f"{Path(args[0]).name} failed; private output withheld")
            return result.stdout
        require(result.returncode != 0, "A SOPS document decrypted with an unauthorized identity")
        return b""

    def generate(self, directory):
        private(directory, directory=True)
        require(not any(directory.iterdir()), "Refusing to generate into an existing identity directory")
        for role, name in SSH_FILES.items():
            path = directory / name
            self.run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"homelab-lab-{role}", "-f", path)
            private(path)
            private(Path(str(path) + ".pub"))
            # Derive the authoritative projection from the private key later.
            Path(str(path) + ".pub").unlink()
        for name in AGE_FILES.values():
            self.run("age-keygen", "-o", directory / name)
            private(directory / name)
        descriptor = os.open(directory / "restic-password", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(secrets.token_hex(32).encode() + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        for name in KEY_FILES:
            descriptor = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        sync_directory(directory)

    def projections(self, directory):
        require({item.name for item in directory.iterdir()} == KEY_FILES,
                "Identity directory has missing or unexpected files")
        keys = {name: read_bytes(directory / name) for name in KEY_FILES}
        ssh = {}
        for role, name in SSH_FILES.items():
            public = self.run("ssh-keygen", "-y", "-P", "", "-f", directory / name).decode().strip()
            parts = public.split()
            require(len(parts) >= 2 and parts[0] == "ssh-ed25519", "Expected an Ed25519 SSH identity")
            blob = base64.b64decode(parts[1], validate=True)
            require(len(blob) == 51 and blob[:19] == b"\0\0\0\x0bssh-ed25519\0\0\0\x20",
                    "Invalid Ed25519 SSH public key")
            ssh[role] = " ".join(parts[:2])
        age = {}
        for role, name in AGE_FILES.items():
            public = self.run("age-keygen", "-y", data=keys[name]).decode().strip()
            require(re.fullmatch(r"age1[0-9a-z]{58}", public), "Expected one native X25519 age identity")
            age[role] = public
        require(len(set(ssh.values())) == len(ssh) and len(set(age.values())) == len(age),
                "Lab roles must have distinct identities")
        require(re.fullmatch(rb"[0-9a-f]{64}\n", keys["restic-password"]), "Invalid Restic credential")
        return ssh, age, keys

    def seal(self, identity, keys):
        result = {"identity.json": encoded(identity)}
        for role, values in sealed_values(keys).items():
            name = f"{role}.sops.json"
            recipients = ",".join(identity["age"][item] for item in (role, "recovery"))
            result[name] = self.run(
                "sops", "--config", "/dev/null", "encrypt", "--input-type", "json", "--output-type", "json",
                "--filename-override", name, "--age", recipients, data=encoded(values),
            )
        return result

    def verify(self, directory, public, enrollment_id):
        ssh, age, keys = self.projections(directory)
        require(object_json(public["identity.json"]) == dict(
            schema_version=1, target="lab", enrollment_id=enrollment_id, ssh=ssh, age=age,
        ), "Private identities do not match the public enrollment")
        expected = sealed_values(keys)
        for role in ("builder", "app"):
            cipher = public[f"{role}.sops.json"]
            validate_cipher(cipher, role, age)
            command = ("sops", "--config", "/dev/null", "decrypt", "--input-type", "json", "--output-type", "json",
                       "--filename-override", f"{role}.sops.json")
            for recipient in (role, "recovery"):
                plain = self.run(*command, data=cipher, age_key=directory / AGE_FILES[recipient])
                require(object_json(plain) == expected[role], "Sealed values do not match the enrolled credentials")
            other = "app" if role == "builder" else "builder"
            self.run(*command, data=cipher, age_key=directory / AGE_FILES[other], succeeds=False)
            self.run(*command, data=cipher, succeeds=False)


def sealed_values(keys):
    return {
        "builder": {"deployment_ssh_private_key": keys[SSH_FILES["deployment"]].decode()},
        "app": {"restic_password": keys["restic-password"].decode().rstrip("\n"),
                "backup_sftp_private_key": keys[SSH_FILES["backup_sftp"]].decode()},
    }


def validate_cipher(data, role, age):
    document = object_json(data)
    require(set(document) == SEALED_FIELDS[role] | {"sops"}, "Unexpected SOPS document fields")
    for field in SEALED_FIELDS[role]:
        require(isinstance(document[field], str) and document[field].startswith("ENC[AES256_GCM,")
                and document[field].endswith(",type:str]"), "SOPS value is not sealed")
    metadata = document["sops"]
    providers = {"kms", "gcp_kms", "hckms", "azure_kv", "hc_vault", "pgp"}
    require(isinstance(metadata, dict) and set(metadata) <= providers | {
        "age", "lastmodified", "mac", "unencrypted_suffix", "version",
    } and all(not metadata.get(provider) for provider in providers), "Only age recipients are permitted")
    recipients = metadata.get("age")
    require(isinstance(recipients, list) and len(recipients) == 2
            and all(isinstance(item, dict) and set(item) == {"recipient", "enc"} for item in recipients)
            and {item["recipient"] for item in recipients} == {age[role], age["recovery"]},
            "SOPS recipient scope does not match the target and recovery identities")
    require(metadata.get("unencrypted_suffix") == "_unencrypted"
            and isinstance(metadata.get("mac"), str) and metadata["mac"].startswith("ENC[AES256_GCM,"),
            "Unexpected SOPS encryption policy")
