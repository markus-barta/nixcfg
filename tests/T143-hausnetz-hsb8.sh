#!/usr/bin/env bash
# OPS-506: hausnetz on hsb8, the parents' network. Evaluates the merged host configuration with its
# must-fail variants, then checks the tailnet guard, the nginx server and the pin without any network.
# Needs the source of the hausnetz-hsb8 pin in the Nix store or access to the private repository, and
# origin/main with its full history: hsb8 only gets a release that hsb0 already had there.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

for source in hosts/hsb8/hausnetz.nix tests/hausnetz-hsb8-eval.nix tests/hausnetz-hsb8-mutants.nix; do
  nix-instantiate --parse "$source" >/dev/null
done
nix eval --impure --json --no-update-lock-file --file tests/hausnetz-hsb8-mutants.nix |
  python3 -B tests/hausnetz-hsb8-contract.py "$@"
