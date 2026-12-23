#!/usr/bin/env bash
# T144-compose-published-ports.sh HOST...
# Description: no Compose service may publish a port on all interfaces unless it
# is on the list in compose_published_ports.py (OPS-246), and no unit with an IP allow-list
# may use such a port through the host's own address (OPS-895).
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
  # A unit counts with the scripts and settings that it names. A generated file has its text in the
  # derivation, so nothing is built; a source file is in the store. Reading both needs --impure.
  # shellcheck disable=SC2016 # Nix interpolation
  evaluated=$(nix eval --impure --no-update-lock-file --json ".#nixosConfigurations.$host.config" --apply '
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
      has = part: text: builtins.length (builtins.split part text) > 1;
      isFiltered = name: has "\nIPAddressAllow=" units.${name}.text && has "\nIPAddressDeny=" units.${name}.text;
      inherit (config.systemd) units;
      withFiles =
        name:
        let
          inherit (units.${name}) text;
          inStore = path: builtins.appendContext path { ${path}.path = true; };
          files = builtins.filter (path: builtins.readFileType (inStore path) == "regular") (
            builtins.attrNames (builtins.getContext text)
          );
          readFile = path: {
            name = path;
            value = builtins.readFile (inStore path);
          };
        in
        {
          inherit name;
          value = builtins.listToAttrs (map readFile files) // {
            unit = text;
          };
        };
      addresses = [
        config.nixcfg.emergencyLogin.tailnetAddress
      ]
      ++ builtins.concatMap (interface: map (ip: ip.address) (interface.ipv4.addresses ++ interface.ipv6.addresses)) (
        builtins.attrValues config.networking.interfaces
      );
    in
    {
      files = builtins.listToAttrs (map read others) // {
        ${stack} = config.nixcfg.composeStack.renderedSpec;
      };
      units = builtins.listToAttrs (map withFiles (builtins.filter isFiltered (builtins.attrNames units)));
      own = builtins.listToAttrs (
        map (address: {
          name = address;
          value = config.networking.hosts.${address} or [ ];
        }) addresses
      );
    }
  ')
  python3 -B tests/compose_published_ports.py "$host" <<<"$evaluated"
done
