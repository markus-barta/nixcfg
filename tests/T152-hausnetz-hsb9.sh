#!/usr/bin/env bash
# HNET-842: check the proxy against T143's tested config, then evaluate hsb9.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

bash -n hosts/hsb8/hausnetz-tailnet-guard.sh
python3 -B - <<'PY'
from pathlib import Path


def directives(host):
    lines = Path(f"hosts/{host}/docker/{host}-home-hausnetz.conf").read_text().splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


assert directives("hsb9") == directives("hsb8"), "hsb9 proxy differs from the proxy tested by T143"
print("HNET-842 nginx directives match hsb8")
PY

for source in hosts/hsb9/hausnetz.nix modules/hausnetz-version/default.nix tests/hausnetz-hsb9-eval.nix; do
  nix-instantiate --parse "$source" >/dev/null
done
checks=$(nix eval --impure --json --no-update-lock-file .#nixosConfigurations \
  --apply 'hosts: import ./tests/hausnetz-hsb9-eval.nix hosts.hsb9 hosts.hsb8')
python3 -B -c 'import json, sys; failed = [k for k, v in json.load(sys.stdin).items() if v is not True]; assert not failed, failed; print("HNET-842 hsb9 evaluation: OK")' <<<"$checks"
