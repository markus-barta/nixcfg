#!/usr/bin/env bash
# T56 — NIX-584 / NIX-585: classic Paimos (CLI, flake input, agentd) is gone and
# stays gone; `paimos` is the Aeon client on every Mac profile of a person.
set -euo pipefail

if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf '%s: bash %s is too old -- set -e does not abort on a failing [[ ]], so this test would FALSELY PASS. Run under bash 5: nix run nixpkgs#bash -- %s\n' \
    "${0##*/}" "$BASH_VERSION" "$0" >&2
  exit 2
fi

repo_root=$(cd -- "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

fail() {
  printf 'T56 failed: %s\n' "$*" >&2
  exit 1
}

[[ ! -e "$repo_root/pkgs/paimos-cli" ]] || fail 'pkgs/paimos-cli must not return'
[[ ! -e "$repo_root/modules/uzumaki/paimos-agentd.nix" ]] || fail 'paimos-agentd.nix must not return'

# git grep: 0 = found, 1 = clean, anything else = the search itself failed.
rc=0
hits=$(git -C "$repo_root" grep -n -i -E 'paimos-(legacy|classic|cli)|inputs\.paimos' \
  -- '*.nix' flake.lock devenv.lock devenv.yaml justfile scripts) || rc=$?
[[ "$rc" == 1 ]] || fail "classic Paimos returned to the Nix sources (git grep exit $rc): $hits"
rc=0
hits=$(git -C "$repo_root" grep -n -E '"paimos(_[0-9]+)?": ' -- flake.lock) || rc=$?
[[ "$rc" == 1 ]] || fail "flake.lock must not carry a paimos input (git grep exit $rc): $hits"

if grep -Fq './paimos-agentd.nix' "$repo_root/modules/uzumaki/home-manager.nix"; then
  fail 'home-manager.nix must not import paimos-agentd'
fi
if grep -Fq 'inspr.paimos-cli' "$repo_root/modules/shared/markus-defaults.nix" \
  "$repo_root/hosts/mbp2607/home.nix" "$repo_root/hosts/mbp2606/home.nix"; then
  fail 'inspr.paimos-cli must not remain in workstation defaults or homes'
fi
if grep -Fq 'paimosAgentd' "$repo_root/hosts/mbp2607/home.nix"; then
  fail 'mbp2607 must not enable classic paimosAgentd'
fi

# Live mbp2607: agentd runs from the Homebrew tap (NIX-589/AEON-339), so the
# Nix-managed Aeon agentd is off; classic launchd agent is gone; paimos is Aeon.
aeon_enabled=$(cd "$repo_root" && nix eval --json '.#homeConfigurations."markus@mbp2607".config.uzumaki.aeon.agentd.enable')
[[ "$aeon_enabled" == "false" ]] || fail "mbp2607 must not run the Nix aeon-agentd (brew path), got $aeon_enabled"
has_aeon_agent=$(cd "$repo_root" && nix eval --json '.#homeConfigurations."markus@mbp2607".config.launchd.agents' --apply 'agents: agents ? aeon-agentd')
[[ "$has_aeon_agent" == "false" ]] || fail "at.inspr.aeon-agentd must not be declared on mbp2607 ($has_aeon_agent)"
aeon_cli=$(cd "$repo_root" && nix eval --json '.#homeConfigurations."markus@mbp2607".config.uzumaki.aeon.cli.enable')
[[ "$aeon_cli" == "true" ]] || fail "the aeon CLI stays in Nix on mbp2607, got $aeon_cli"

has_classic=$(cd "$repo_root" && nix eval --json '.#homeConfigurations."markus@mbp2607".config.launchd.agents' --apply 'agents: agents ? paimos-agentd')
[[ "$has_classic" == "false" ]] || fail "classic paimos-agentd launchd agent is still present ($has_classic)"

alias_default=$(cd "$repo_root" && nix eval --json '.#homeConfigurations."markus@mbp2607".config.uzumaki.aeon.cli.paimosAlias')
[[ "$alias_default" == "true" ]] || fail "paimosAlias must default on, got $alias_default"

# On every Mac profile of a person `paimos` comes from the pinned Aeon package
# (upstream links bin/paimos to bin/aeon). The CI runner profile has no tracker CLI.
profiles=$(cd "$repo_root" && nix eval --raw '.#homeConfigurations' --apply '
  homes:
  let
    check =
      name:
      let
        inherit (builtins.getAttr name homes) config pkgs;
        aeon = pkgs.aeon-paimos;
        packages = config.home.packages;
        classic = builtins.filter (p: builtins.match "paimos-(classic|cli).*" (p.name or "") != null) packages;
        installed = builtins.elem aeon.drvPath (map (p: p.drvPath or "") packages);
        provides = pkgs.lib.hasInfix "bin/paimos" aeon.postInstall;
      in
      if classic != [ ] then
        "classic Paimos is installed on " + name
      else if name != "ci@mbp2606" && !(installed && provides) then
        name + " does not get paimos from the Aeon package"
      else
        "ok " + name;
  in
  builtins.concatStringsSep "\n" (map check (builtins.attrNames homes))')
if grep -v '^ok ' <<<"$profiles"; then
  fail 'see the profiles above'
fi
[[ "$(grep -c '^ok .' <<<"$profiles")" -ge 4 ]] || fail "expected at least four Mac profiles, got: $profiles"

printf 'T56 passed: classic CLI, input and agentd gone; Nix aeon-agentd off (brew path); paimos is the Aeon client on every Mac profile\n'
