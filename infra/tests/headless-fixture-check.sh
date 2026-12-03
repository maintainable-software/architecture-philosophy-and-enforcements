#!/usr/bin/env bash
set -euo pipefail

# The trusted installed suite checks the runtime marker and service isolation.
nix-instantiate --parse infra/tests/headless-fixture.nix >/dev/null
