#!/usr/bin/env bash
# T141-secret-file-modes.sh HOST...
# Description: no agenix secret may be readable by every account on its host
# (OPS-1106). Checks the evaluated hosts, so agenix's defaults and imported
# modules count too. Names, owners and modes only; no secret is read.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ $# -eq 0 ]; then
  set -- csb0 csb1 hsb0 hsb1 hsb8 hsb9
fi

cd "$REPO_ROOT"
for host in "$@"; do
  # The host evaluation needs a commit (NIX-348): commit local changes first.
  secrets=$(nix eval --no-update-lock-file --json ".#nixosConfigurations.$host.config.age.secrets" \
    --apply 'builtins.mapAttrs (_: s: { inherit (s) mode owner; file = baseNameOf (toString s.file); })')
  python3 "$REPO_ROOT/tests/secret_file_modes.py" "$host" <<<"$secrets"
done
