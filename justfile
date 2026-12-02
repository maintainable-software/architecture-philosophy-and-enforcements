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
