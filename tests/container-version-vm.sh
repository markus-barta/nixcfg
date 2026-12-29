#!/usr/bin/env bash
# OPS-1184: boots a VM with the shared compose module and its own registry. Linux with KVM, public inputs only.
# Never evaluates a fleet host and needs no secret.
set -euo pipefail
if [[ $(uname -s) != Linux || ! -r /dev/kvm || ! -w /dev/kvm ]]; then
  printf 'container version VM: needs Linux with read/write access to /dev/kvm\n' >&2
  exit 2
fi
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo"
public_setup=$(python3 scripts/pharos-ci-nix.py)
NIX_PATH=$(printf '%s\n' "$public_setup" | sed -n 's/^NIX_PATH=//p')
case "$NIX_PATH" in
nixpkgs=/nix/store/*-source) ;;
*)
  printf 'container version VM: no pinned nixpkgs: %s\n' "$NIX_PATH" >&2
  exit 1
  ;;
esac
export NIX_PATH
exec nix-build tests/container-version-vm.nix --no-out-link
