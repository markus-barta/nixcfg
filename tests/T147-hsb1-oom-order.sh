#!/usr/bin/env bash
# OPS-216: when hsb1 runs out of memory, the kernel must take the house containers last.
# Reads the authored Compose spec only: no build, no container, no host access.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

expected='homeassistant=-500 mosquitto=-500 nodered=-500 pixdcon2-edge=-500 zigbee2mqtt=-500'
# shellcheck disable=SC2016 # Nix string interpolation, not shell expansion.
actual=$(nix-instantiate --eval --strict --json --expr '
  let
    services = (import ./hosts/hsb1/docker/compose-spec.nix).services;
    score = name: services.${name}.oom_score_adj or 0;
  in
  builtins.concatStringsSep " " (
    map (name: "${name}=${toString (score name)}") (
      builtins.filter (name: score name != 0) (builtins.attrNames services)
    )
  )' | tr -d '"')

if [ "$actual" != "$expected" ]; then
  printf 'T147 failed: containers with their own oom_score_adj\n  expected: %s\n  actual:   %s\n' "$expected" "$actual" >&2
  exit 1
fi
printf 'T147 ok: %s\n' "$actual"
