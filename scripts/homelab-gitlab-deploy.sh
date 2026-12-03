#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 2 || ! $1 =~ ^[1-9][0-9]{0,18}$ || ! $2 =~ ^[0-9a-f]{40}$ ]]; then
  echo 'Supply the GitLab job ID and full commit SHA.' >&2
  exit 2
fi

scripts_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
operator_state=${XDG_STATE_HOME:-$HOME/.local/state}
XDG_STATE_HOME="$operator_state/gitlab-runner-lab/qualification-controller" \
  exec bash "$scripts_dir/homelab-operation.sh" run gitlab-deploy "GitLab HTTP test target, job $1, revision $2" \
    env XDG_STATE_HOME="$operator_state" python3 -B "$scripts_dir/homelab-gitlab-qualify.py" --deploy "$@"
