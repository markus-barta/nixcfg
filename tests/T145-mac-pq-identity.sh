#!/usr/bin/env bash
# OPS-905: hybrid age identity on the Macs, next to the SSH key (offline, real age keys).
# T145_AGE_BIN_DIR: an age >= 1.3 bin directory; without it (CI) hsb1's own age is built.
# T145_INSPR_MODULES: try an unpinned inspr-modules checkout.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -z "${T145_AGE_BIN_DIR:-}" ]; then
  T145_AGE_BIN_DIR="$(nix build --no-link --print-out-paths "${repo}#nixosConfigurations.hsb1.pkgs.age")/bin"
fi
# Home Manager runs activations with a current bash, macOS' /bin/bash is 3.2.
if ((BASH_VERSINFO[0] < 5)); then
  echo "T145: run with bash >= 5 (nix-shell -p bash python3)" >&2
  exit 1
fi
runner="$(mktemp -d)"
trap 'unlink "${runner}/bash"; unlink "${runner}/age"; unlink "${runner}/age-keygen"; rmdir "${runner}"' EXIT
ln -s "$BASH" "${runner}/bash"
ln -s "${T145_AGE_BIN_DIR}/age" "${runner}/age"
ln -s "${T145_AGE_BIN_DIR}/age-keygen" "${runner}/age-keygen"
export PATH="${runner}:${PATH}" PYTHONDONTWRITEBYTECODE=1
python3 "${repo}/tests/test_mac_pq_identity.py"
echo "T145 ok"
