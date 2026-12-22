#!/usr/bin/env bash
# T144-compose-published-ports.sh HOST...
# Description: no Compose service may publish a port on all interfaces unless it
# is on the list in compose_published_ports.py (OPS-246).
# Checks what the evaluated hosts deploy, host overrides included. The Compose YAML
# files in the repository have their own CI step: compose_published_ports.py files.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ $# -eq 0 ]; then
  set -- csb0 csb1 hsb0 hsb1 hsb8 hsb9
fi

cd "$REPO_ROOT"
for host in "$@"; do
  # The host evaluation needs a commit (NIX-348): commit local changes first.
  # Separate projects such as csb0's push relay put their spec in /etc as text. The name says
  # nothing reliable, so every YAML or JSON file goes to the rule, which looks at the content.
  # shellcheck disable=SC2016 # Nix interpolation
  specs=$(nix eval --no-update-lock-file --json ".#nixosConfigurations.$host.config" --apply '
    config:
    let
      stack = "compose/${config.nixcfg.composeStack.stackName}/docker-compose.yml";
      isOther = name: name != stack && builtins.match "compose/.*|.*[.](ya?ml|json)" name != null;
      others = builtins.filter isOther (builtins.attrNames config.environment.etc);
      read =
        name:
        let
          file = config.environment.etc.${name};
        in
        {
          inherit name;
          value = if file.text != null then file.text else { fromSource = toString file.source; };
        };
    in
    builtins.listToAttrs (map read others) // { ${stack} = config.nixcfg.composeStack.renderedSpec; }
  ')
  python3 -B tests/compose_published_ports.py "$host" <<<"$specs"
done
