#!/usr/bin/env bash
set -euo pipefail
command_umask=$(umask)
umask 077

usage() {
  cat <<'USAGE'
Usage: homelab-operation.sh status
       homelab-operation.sh run OPERATION INTENT COMMAND [ARG ...]
       homelab-operation.sh reconcile RUN_ID verified|incomplete OBSERVATION

Run on the operator workstation. COMMAND receives HOMELAB_OPERATION_ID and
HOMELAB_OBSERVATION_FILE. After checking its effect, it writes a short,
nonsecret observation to that file and exits successfully. Its stdout passes
through. Reconcile an interrupted run only after inspecting the actual lab.
USAGE
}

die() { printf '%s\n' "$*" >&2; exit 1; }

operations="${XDG_STATE_HOME:-$HOME/.local/state}/nixos-homelab/operations"

read_current() {
  IFS= read -r run_id < "$operations/current" || die 'Cannot read the current run ID.'
  [[ $run_id =~ ^run-[[:alnum:]]{10}$ ]] || die 'Invalid current run ID.'
  run_dir="$operations/$run_id"
  [[ -f "$run_dir/record.json" ]] || die "Missing record for $run_id."
}

show_status() {
  local local_lock=free
  if [[ -d "$operations" ]]; then
    if (flock --shared --nonblock --conflict-exit-code 75 9) 9<"$operations"; then
      local_lock=free
    elif [[ $? == 75 ]]; then
      local_lock=held
    else
      die 'Cannot inspect the lab operation lock.'
    fi
  fi
  if [[ -f "$operations/current" ]]; then
    read_current
    jq -e --arg lock "$local_lock" '. + {local_lock: $lock}' "$run_dir/record.json"
  else
    printf '{"status":"unrecorded","local_lock":"%s"}\n' "$local_lock"
  fi
}

lock_for_write() {
  # Children inherit the descriptor so an active local command keeps the lock
  # if its supervising shell dies. Remote work is checked during reconciliation.
  exec 9<"$operations"
  flock --exclusive --nonblock 9 || die 'Lab operation journal is busy. Inspect status and the active command.'
}

record_result() {
  local status=$1 observation=$2 command_exit=${3:-null}
  jq --arg status "$status" --arg observation "$observation" --argjson code "$command_exit" '
    .status = $status | .observation = $observation | .updated_at = (now | todateiso8601)
    | if $code == null then .reconciled_at = .updated_at else .command_exit = $code end
  ' "$run_dir/record.json" > "$run_dir/record.next"
  sync "$run_dir/record.next"
  mv -T -- "$run_dir/record.next" "$run_dir/record.json"
  sync "$run_dir"
}

run_operation() {
  local operation=$1 intent=$2 command_exit=0 observation
  shift 2
  [[ $operation =~ [^[:space:]] && $intent =~ [^[:space:]] ]] || die 'Supply an operation name and a nonsecret intent.'
  mkdir -p -- "$operations"
  lock_for_write
  if [[ -e "$operations/current" ]]; then
    read_current
    jq -e '.status == "verified" or .status == "incomplete"' "$run_dir/record.json" >/dev/null ||
      die "Reconcile $run_id against the live lab before starting another operation."
  fi

  run_dir=$(mktemp -d -- "$operations/run-XXXXXXXXXX")
  run_id=${run_dir##*/}
  jq -n --arg id "$run_id" --arg operation "$operation" --arg intent "$intent" '
    {id: $id, operation: $operation, intent: $intent, status: "started", started_at: (now | todateiso8601)}
  ' > "$run_dir/record.json"
  : > "$run_dir/observation.txt"
  printf '%s\n' "$run_id" > "$run_dir/current.next"
  mv -T -- "$run_dir/current.next" "$operations/current"
  sync -f "$operations"

  (
    umask "$command_umask"
    HOMELAB_OPERATION_ID="$run_id" HOMELAB_OBSERVATION_FILE="$run_dir/observation.txt" "$@"
  ) || command_exit=$?
  if (( command_exit != 0 )); then
    record_result needs-reconciliation "Command exited with status $command_exit. Inspect the target." "$command_exit"
    return "$command_exit"
  fi
  if [[ -f "$run_dir/observation.txt" ]]; then
    observation=$(<"$run_dir/observation.txt")
    if [[ $observation =~ [^[:space:]] ]]; then
      record_result verified "$observation" 0
      return
    fi
  fi
  record_result needs-reconciliation 'Command exited successfully without a verification observation.' 0
  die "Missing verification for $run_id. Inspect the target."
}

reconcile_operation() {
  local expected_id=$1 outcome=$2 observation=$3
  [[ $outcome == verified || $outcome == incomplete ]] || die 'Use verified or incomplete for the observed outcome.'
  [[ $observation =~ [^[:space:]] ]] || die 'Supply the observed state and its evidence.'
  [[ -f "$operations/current" ]] || die 'No recorded operation to reconcile.'
  lock_for_write
  read_current
  [[ $run_id == "$expected_id" ]] || die "Current run is $run_id. Inspect its record first."
  jq -e '.status == "started" or .status == "needs-reconciliation"' "$run_dir/record.json" >/dev/null ||
    die "Run $run_id already has a final outcome or its record is unreadable."
  record_result "$outcome" "$observation"
}

usage_error() { usage >&2; exit 2; }

[[ $operations == /* ]] || die 'Use an absolute XDG_STATE_HOME for operator state.'
case "${1:-}" in
  status)
    [[ $# == 1 ]] || usage_error
    show_status
    ;;
  run)
    [[ $# -ge 4 ]] || usage_error
    shift
    run_operation "$@"
    ;;
  reconcile)
    [[ $# == 4 ]] || usage_error
    shift
    reconcile_operation "$@"
    ;;
  -h|--help) usage ;;
  *) usage_error ;;
esac
