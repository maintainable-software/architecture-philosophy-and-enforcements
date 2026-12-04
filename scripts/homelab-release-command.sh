#!/usr/bin/env bash
set -euo pipefail

scripts_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
action=$1
shift
if [[ $1 != counter ]]; then
  if [[ $action == qualify ]]; then
    exec python3 -B "$scripts_dir/homelab-qualification.py" qualify "$@"
  fi
  exec python3 -B "$scripts_dir/homelab-release.py" "$action" "$@"
fi
shift
counter=(python3 -B "$scripts_dir/homelab_counter_release.py" "$action" "$@")
case "$action" in
  status|smoke) exec "${counter[@]}" ;;
  qualify|promote|cleanup|reconcile)
    exec bash "$scripts_dir/homelab-operation.sh" run "counter-$action" "Dedicated counter target $action $*" "${counter[@]}" ;;
  *) exit 2 ;;
esac
