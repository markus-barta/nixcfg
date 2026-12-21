#!/usr/bin/env bash
# T144-compose-published-ports.sh [files | HOST...]
# Description: no Compose service may publish a port beyond loopback and the
# tailnet unless it is on the list in compose_published_ports.py (OPS-246).
# `files` runs the rule's own tests and checks the Compose YAML files (needs yq);
# HOST checks what the evaluated host really deploys, host overrides included.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ $# -eq 0 ]; then
  set -- files csb0 csb1 hsb0 hsb1 hsb8 hsb9
fi

cd "$REPO_ROOT"
for scope in "$@"; do
  if [ "$scope" = files ]; then
    python3 -B -m unittest discover -s tests -p test_compose_published_ports.py
    python3 -B tests/compose_published_ports.py files
    continue
  fi
  # The host evaluation needs a commit (NIX-348): commit local changes first.
  # Separate projects such as csb0's push relay put their spec in /etc/compose as text;
  # one that does not fails here instead of going unchecked.
  # shellcheck disable=SC2016 # Nix interpolation
  specs=$(nix eval --no-update-lock-file --json ".#nixosConfigurations.$scope.config" --apply '
    config:
    let
      stack = "compose/${config.nixcfg.composeStack.stackName}/docker-compose.yml";
      isOther = name: name != stack && builtins.match "compose/.*" name != null;
      others = builtins.filter isOther (builtins.attrNames config.environment.etc);
      read = name: { inherit name; value = builtins.fromJSON config.environment.etc.${name}.text; };
    in
    builtins.listToAttrs (map read others) // { ${stack} = config.nixcfg.composeStack.renderedSpec; }
  ')
  python3 -B tests/compose_published_ports.py "$scope" <<<"$specs"
done
