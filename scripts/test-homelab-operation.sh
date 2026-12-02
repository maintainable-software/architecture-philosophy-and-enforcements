#!/usr/bin/env bash
set -euo pipefail

script=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/homelab-operation.sh
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

start_case() {
  printf 'Testing %s\n' "$1"
  fixture=$(mktemp -d -- "$work/case-XXXXXXXX")
  export XDG_STATE_HOME="$fixture/state"
  records="$XDG_STATE_HOME/nixos-homelab/operations"
}

journal() { bash "$script" "$@"; }

expect_rejection() {
  local expected=$1 message
  shift
  if message=$("$@" 2>&1); then
    printf 'Expected rejection, received success from %s\n' "$*" >&2
    exit 1
  fi
  [[ $message == *"$expected"* ]] || { printf 'Unexpected diagnostic: %s\n' "$message" >&2; exit 1; }
}

start_case 'a fresh session can inspect status without creating operator state'
journal status | jq -e '.status == "unrecorded" and .local_lock == "free"' >/dev/null
[[ ! -e "$XDG_STATE_HOME" ]]

start_case 'intent is visible before a command runs and verified evidence survives the next run'
result=$(umask 022; journal run backup 'lab, fixture snapshot' bash -euc '
  [[ $(umask) == 0022 ]]
  bash "$1" status > "$2/before.json"
  printf "snapshot-42\n"
  printf "Read fixture snapshot 42 back from the repository.\n" > "$HOMELAB_OBSERVATION_FILE"
' _ "$script" "$fixture")
[[ $result == snapshot-42 ]]
jq -e '.status == "started" and .operation == "backup" and .intent == "lab, fixture snapshot" and .local_lock == "held"' "$fixture/before.json" >/dev/null
run_id=$(jq -er .id "$fixture/before.json")
journal status | jq -e '.status == "verified" and .command_exit == 0 and .local_lock == "free"' >/dev/null
[[ $(stat -c %a "$records/$run_id") == 700 && $(stat -c %a "$records/$run_id/record.json") == 600 ]]
journal run stop 'lab, fixture guest' bash -euc 'echo "Guest is off." > "$HOMELAB_OBSERVATION_FILE"'
jq -e '.observation == "Read fixture snapshot 42 back from the repository."' "$records/$run_id/record.json" >/dev/null

start_case 'a nonzero command exit remains unresolved even when it wrote an observation'
exit_code=0
journal run deploy 'lab, release B' bash -c 'echo "Activation started." > "$HOMELAB_OBSERVATION_FILE"; exit 23' || exit_code=$?
[[ $exit_code == 23 ]]
journal status | jq -e '.status == "needs-reconciliation" and .command_exit == 23' >/dev/null
run_id=$(journal status | jq -er .id)
expect_rejection "Reconcile $run_id" journal run deploy 'lab, release B' touch "$fixture/replayed"
expect_rejection "Current run is $run_id" journal reconcile wrong-id incomplete 'Checked fixture.'
journal reconcile "$run_id" incomplete 'Old generation A is healthy. The deployment has stopped.'
journal status | jq -e '.status == "incomplete" and .command_exit == 23 and .reconciled_at != null' >/dev/null
expect_rejection 'already has a final outcome' journal reconcile "$run_id" verified 'Release B is active.'
[[ ! -e "$fixture/replayed" ]]
journal run deploy 'lab, checked retry of release B' bash -euc 'echo "Observed B." > "$HOMELAB_OBSERVATION_FILE"'
journal status | jq -e '.status == "verified" and .observation == "Observed B."' >/dev/null
jq -e '.status == "incomplete"' "$records/$run_id/record.json" >/dev/null

start_case 'successful exit with blank evidence requires reconciliation'
expect_rejection 'Missing verification' journal run provision 'lab, fixture disk' bash -c 'printf " \n" > "$HOMELAB_OBSERVATION_FILE"'
journal status | jq -e '.status == "needs-reconciliation" and .command_exit == 0' >/dev/null

start_case 'a killed supervisor leaves its child locked and a fresh process reconciles without replay'
mkfifo "$fixture/ready" "$fixture/release"
exec 7<>"$fixture/ready" 8<>"$fixture/release"
bash "$script" run deploy 'lab, fixture release B' bash -euc '
  printf "B\n" >> "$1/activations"
  echo ready >&7
  read -r -t 15 <&8
' _ "$fixture" &
supervisor=$!
read -r -t 10 -u 7 ready
[[ $ready == ready ]]
run_id=$(journal status | jq -er .id)
kill -KILL "$supervisor"
wait "$supervisor" 2>/dev/null || true
journal status | jq -e '.status == "started" and .local_lock == "held"' >/dev/null
expect_rejection 'journal is busy' journal reconcile "$run_id" verified 'Would be premature.'
expect_rejection 'journal is busy' journal run deploy 'lab, release B again' touch "$fixture/replayed"
echo release >&8
flock --shared --timeout 10 "$records" true
journal status | jq -e '.status == "started" and .local_lock == "free"' >/dev/null
expect_rejection "Reconcile $run_id" journal run deploy 'lab, release B again' touch "$fixture/replayed"
diff -u <(printf 'B\n') "$fixture/activations"
journal reconcile "$run_id" verified 'Observed exactly one activation of fixture release B.'
journal status | jq -e '.status == "verified" and .observation == "Observed exactly one activation of fixture release B."' >/dev/null
[[ ! -e "$fixture/replayed" ]]

printf 'Homelab operation checks passed.\n'
