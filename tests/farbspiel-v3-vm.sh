#!/usr/bin/env bash
# OPS-890: Linux/KVM with public inputs only (hosted x86_64 in CI).
# OPS-971: also runs the declared manual one-shots with synthetic loopback HA
# and unit-sandbox custody diagnostics. A config refusal must keep this job red.
set -euo pipefail
if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf '%s: bash %s is too old -- set -e does not abort on a failing [[ ]], so this test would FALSELY PASS. Run under bash 5: nix run nixpkgs#bash -- %s\n' \
    "${0##*/}" "$BASH_VERSION" "$0" >&2
  exit 2
fi
if [[ $(uname -s) != Linux ]]; then
  printf 'Farbspiel VM: Linux/KVM only; no NixOS evaluation on macOS\n' >&2
  exit 2
fi
if [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then
  printf 'Farbspiel VM: the CI runner must have read/write KVM access\n' >&2
  exit 2
fi
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo"
# Reuse the existing verified public-input selector, never the full flake or
# private-input actions. Its output contains only these public setup values.
public_setup=$(python3 scripts/pharos-ci-nix.py)
NIX_PATH=$(printf '%s\n' "$public_setup" | sed -n 's/^NIX_PATH=//p')
[[ $NIX_PATH == nixpkgs=/nix/store/*-source ]]
export NIX_PATH
exec nix-build tests/farbspiel-v3-vm.nix --no-out-link
