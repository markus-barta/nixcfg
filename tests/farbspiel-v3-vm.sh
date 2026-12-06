#!/usr/bin/env bash
# OPS-890: existing ci-vm guest daemon and KVM; public inputs only.
set -euo pipefail
if [[ $(uname -s) != Linux ]]; then
  printf 'Farbspiel VM: Linux/KVM only; no NixOS evaluation on macOS\n' >&2
  exit 2
fi
if [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then
  printf 'Farbspiel VM: the existing CI runner must have read/write KVM access\n' >&2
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
