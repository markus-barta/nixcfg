#!/usr/bin/env bash
# Run from the temporary checkout after copying its Compose specs. Keep the
# helper and its inputs in the same relative locations as in the repo.
set -euo pipefail
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
mkdir -p lib
cp "$repo/lib/restic-bind-label.nix" lib/
# Host evaluation fixtures also import the optional beacon overlay.
if [[ -f hosts/hsb0/configuration.nix ]]; then
  cp "$repo/lib/hostdash-pharos.nix" lib/
fi
# The hsb0 spec mounts the entry script of ib-gateway from the store (OPS-1127).
if [[ -f hosts/hsb0/docker/compose-spec.nix ]]; then
  mkdir -p modules/ib-gateway-session
  cp "$repo/modules/ib-gateway-session/ib-gateway-once.sh" modules/ib-gateway-session/
fi
for docker in hosts/{csb0,csb1,hsb0,hsb1,hsb8,hsb9}/docker; do
  [ -f "$docker/compose-spec.nix" ] || continue
  restic="$docker/restic-cron"
  mkdir -p "$restic/hetzner"
  cp "$repo/$restic/ssh_known_hosts" "$restic/"
  cp "$repo/$restic/hetzner/"{run_backup,run_check,run_cleanup,start_cron}.sh "$restic/hetzner/"
done
