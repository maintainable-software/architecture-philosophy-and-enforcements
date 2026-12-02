#!/usr/bin/env bash
set -euo pipefail

command -v python3 >/dev/null || {
  printf '%s\n' 'Disk allocation requires the pinned tools. Enter nix develop first.' >&2
  exit 1
}
exec python3 -B "$(dirname -- "${BASH_SOURCE[0]}")/homelab-disks.py" "$@"
