set shell := ["bash", "-euo", "pipefail", "-c"]
set positional-arguments

# Inspect prerequisites and probe disposable storage; --read-only skips the probe.
doctor *args:
    @bash scripts/homelab-doctor.sh "$@"

# Allocate or validate lab disks; lab-up will compose this same journaled stage.
disks *args:
    @bash scripts/homelab-disks.sh "$@"

# Initialize or validate operator-held identities; --recover restores a matching kit.
enroll *args:
    @bash scripts/homelab-enroll.sh "$@"

# Install/resume the builder and verify the blank app; --installers-only bounds the first stage.
lab-up *args:
    @bash scripts/homelab-lab.sh up "$@"

# Gracefully stop owned guests; preserve disks, definitions, NVRAM and trust records.
lab-down *args:
    @bash scripts/homelab-lab.sh down "$@"

# Read-only owned-domain/network observations; safe while installers are active.
lab-status *args:
    @bash scripts/homelab-lab.sh status "$@"

# Prove descriptor-only startup with a tiny disposable image and paused domain.
lab-fd-smoke *args:
    @bash scripts/homelab-lab.sh fd-smoke "$@"

# Builder-led first app installation; --check-trust ends before private relay/disko.
provision target revision *args:
    @bash scripts/homelab-provision.sh "$@"

# Builder-native exact OS switch/reboot; workstation mode transfers and dispatches.
deploy target revision:
    @bash scripts/homelab-deploy.sh "$@"

# Receive an exact public Git commit in the installed builder's own filesystem.
builder-release target revision:
    @bash scripts/homelab-builder.sh release "$@"

# Refresh only registered immutable OS command tooling at the exact clean HEAD.
builder-commands target revision:
    @bash scripts/homelab-builder.sh commands "$@"

# Transfer automatically, then prove the exact local sandboxed nested KVM check.
test-infra revision from="":
    @bash scripts/homelab-builder.sh test-infra "$@"
