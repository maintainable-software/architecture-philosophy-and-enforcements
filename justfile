set shell := ["bash", "-euo", "pipefail", "-c"]
set positional-arguments

# Inspect workstation prerequisites; storage proof is a separate, pending step.
doctor *args:
    @bash scripts/homelab-doctor.sh "$@"
