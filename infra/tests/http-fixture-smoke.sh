#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 3 || ! $3 =~ ^[0-9a-f]{40}$ ]]; then
  echo 'Usage: http-fixture-smoke.sh HTTPS_URL CA_CERT FULL_REVISION' >&2
  exit 2
fi

if ! curl -q --noproxy '*' --proto '=https' --cacert "$2" --connect-timeout 5 \
    --max-time 10 --fail --silent --show-error -- "$1" |
    cmp -s - <(printf '%s\n' "$3"); then
  echo 'Fixture HTTPS response did not match the packaged revision.' >&2
  exit 1
fi
printf '%s\n' "$3"
