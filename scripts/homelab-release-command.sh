#!/usr/bin/env bash
set -euo pipefail

scripts_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
action=$1
shift
target=$1
if [[ $target != counter && $target != counter-partial && $target != counter-recovery ]]; then
  case "$action" in
    qualify) exec python3 -B "$scripts_dir/homelab-qualification.py" qualify "$@" ;;
    rollback) exec python3 -B "$scripts_dir/homelab-m6.py" rollback "$@" ;;
    *) exec python3 -B "$scripts_dir/homelab-release.py" "$action" "$@" ;;
  esac
fi
shift
counter=(python3 -B "$scripts_dir/homelab_counter_release.py" --target "$target" "$action" "$@")
journal=(bash "$scripts_dir/homelab-operation.sh" run "$target-$action" "Dedicated $target target $action $*")
case "$action" in
  status|smoke) exec "${counter[@]}" ;;
  qualify|promote|cleanup|reconcile) exec "${journal[@]}" "${counter[@]}" ;;
  rollback)
    # Journal a verified refusal, then report the unsuccessful rollback to the caller.
    outcome=$("${journal[@]}" "${counter[@]}")
    status=$(jq -er '.status' <<<"$outcome")
    if [[ $status == refused ]]; then
      printf '%s\n' "$outcome" >&2
      exit 1
    fi
    printf '%s\n' "$outcome" ;;
  *) exit 2 ;;
esac
