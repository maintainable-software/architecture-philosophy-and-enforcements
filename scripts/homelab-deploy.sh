#!/usr/bin/env bash
set -euo pipefail
if [[ -f /var/lib/homelab/commands/registration.json ]]; then
  exec /var/lib/homelab/commands/homelab-os dispatch "$@"
fi
exec python3 -B "$(dirname -- "${BASH_SOURCE[0]}")/homelab-deploy.py" "$@"
