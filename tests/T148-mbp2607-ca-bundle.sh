#!/usr/bin/env bash
# OPS-424: Nix programs on mbp2607 use the root certificates of the pinned nixpkgs, not the old
# bundle of the default profile. Eval-only: nothing is built.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# shellcheck disable=SC2016 # Nix string interpolation, not shell expansion.
actual=$(nix eval --raw '.#homeConfigurations."markus@mbp2607"' --apply '
  { config, pkgs, ... }:
  "${config.home.sessionVariables.NIX_SSL_CERT_FILE or "unset"} "
  + (if builtins.elem pkgs.cacert.outPath (map toString config.home.packages) then "installed" else "not installed")
')
expected='/Users/markus/.nix-profile/etc/ssl/certs/ca-bundle.crt installed'
if [ "$actual" != "$expected" ]; then
  printf 'T148 failed: NIX_SSL_CERT_FILE and pkgs.cacert on mbp2607\n  expected: %s\n  actual:   %s\n' "$expected" "$actual" >&2
  exit 1
fi
printf 'T148 ok: %s\n' "$actual"
