#!/usr/bin/env bash
# T05-hostdash-manifest.sh
# Description: Validate the generated HostDash manifest for hsb8.
# Related PPM issues: NIX-277, NIX-278, NIX-279, NIX-344, HOSTD-13, OPS-762

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

RED='\033[0;31m'
GREEN='\033[0;32m'
NC='\033[0m'

PASSED=0
FAILED=0

pass() {
  echo -e "${GREEN}PASS${NC} $1"
  ((PASSED += 1))
}

fail() {
  echo -e "${RED}FAIL${NC} $1"
  ((FAILED += 1))
}

check_jq() {
  local label="$1"
  local expr="$2"

  if jq -e "$expr" >/dev/null <<<"$MANIFEST_JSON"; then
    pass "$label"
  else
    fail "$label"
  fi
}

check_binding_jq() {
  local label="$1"
  local expr="$2"

  if jq -e "$expr" >/dev/null <<<"$BINDING_MANIFEST_JSON"; then
    pass "$label"
  else
    fail "$label"
  fi
}

cd "$REPO_ROOT"

echo "=== T05: HostDash manifest generation ==="
echo ""

if ! command -v jq >/dev/null 2>&1; then
  echo "jq is required for this test"
  exit 1
fi

MANIFEST_JSON="$(nix eval '.#nixosConfigurations.hsb8.config.services.hostdash.manifest.generated' --json 2>/dev/null)"
BINDING_MANIFEST_JSON="$({
  nix eval --impure --json --expr '
    let
      flake = builtins.getFlake (toString ./.);
    in
    import ./tests/hostdash-manifest-bindings-eval.nix {
      nixpkgs = flake.inputs.nixpkgs;
      system = builtins.currentSystem;
    }
  '
} 2>/dev/null)"
DECLARED_PREFERENCES="$(jq -ce '.hosts.hsb8' modules/pharos-host-preferences.json)"
OUTPUT_PATH="$(nix eval '.#nixosConfigurations.hsb8.config.services.hostdash.manifest.effectiveOutputPath' --raw 2>/dev/null)"
SOURCE_PATH="$(nix eval '.#nixosConfigurations.hsb8.config.services.hostdash.manifest.source' --raw 2>/dev/null)"
ETC_SOURCE="$(nix eval '.#nixosConfigurations.hsb8.config.environment.etc."hostdash-config/hsb8.json".source' --raw 2>/dev/null)"

check_jq "schema is versioned" '.schema == "inspr.hostdash.config.v1" and .version == 1'
check_jq "host metadata is hsb8" '.host.name == "hsb8" and .host.fqdn == "hsb8.lan" and .host.ip == "192.168.1.100"'
check_jq "palette is exported from theme-palettes.nix" '.palette.name == "custom-hsb8" and (.palette.accent | test("^#[0-9a-fA-F]{6}$"))'
preferences_match() {
  jq -e --argjson declared "$1" '.host.preferences == $declared' >/dev/null <<<"$MANIFEST_JSON"
}
if preferences_match "$DECLARED_PREFERENCES" &&
  ! preferences_match "$(jq -c '.alerts.heartbeat_grace_secs = -1' <<<"$DECLARED_PREFERENCES")"; then
  pass "Pharos host preferences come from the registry"
else
  fail "Pharos host preferences come from the registry"
fi
check_jq "root filesystem disk health band is declared" '.health.metrics.disk | (.suffix == "%") and (.priority | type == "number") and (.elevated < .critical)'
check_jq "all hsb8 service cards are declared" '.services | length == 8'
check_jq "restic is bound to its backup container and passive" '.services[] | select(.name == "restic") | .container == "restic-cron-hetzner" and .passive == true'
check_jq "pixdcon opens on port 8080 and is bound to its container" '.services[] | select(.name == "pixdcon") | .container == "pixdcon" and .url == "http://hsb8.lan:8080/" and .port == ":8080" and .sameHost == true'
check_jq "AdGuard URL variants are present" '.services[] | select(.name == "AdGuard Home") | .urls.lanHostname == "http://hsb8.lan:3000/" and .urls.lanIp == "http://192.168.1.100:3000/" and .urls.tailnet == "http://hsb8:3000/"'
check_jq "hsb8 names and purposes are declared in English and German" '
  (.wings[] | select(.id == "network") | .name == {"en":"Network Core","de":"Netzwerk"}) and
  (.services[] | select(.name == "AdGuard Home") | .purpose == {"en":"Local DNS, DHCP, filtering, and leases","de":"Lokales DNS, Adressvergabe (DHCP) und Werbefilter"}) and
  (.services[] | select(.unit == "compose-hsb8-update.timer") | .name == {"en":"Container updates","de":"Container-Updates"})'
check_jq "Pharos owns runtime state" '.policy.declaredOnly == true and .policy.runtimeStateOwner == "pharos"'
check_jq "privileged actions are explicitly Janus-guarded" '.policy.privilegedActions.mode == "janus" and .policy.privilegedActions.janusRequired == true'
check_binding_jq "container binding is emitted exactly" '.services[] | select(.name == "Container binding") | .container == "smoke-container" and (has("unit") | not) and (has("extra") | not)'
check_binding_jq "unit binding is emitted exactly" '.services[] | select(.name == "Unit binding") | .unit == "smoke-unit.service" and (has("container") | not) and (has("extra") | not)'
check_binding_jq "extra binding is emitted exactly" '.services[] | select(.name == "Extra binding") | .extra == "smoke-extra" and (has("container") | not) and (has("unit") | not)'
check_binding_jq "null bindings are omitted" '.services[] | select(.name == "Unbound service") | (has("container") | not) and (has("unit") | not) and (has("extra") | not)'
check_binding_jq "plain strings stay strings" '(.wings[] | select(.id == "ops") | .name == "Operations") and (.services[] | select(.name == "Unbound service") | .purpose == "")'
check_binding_jq "{en, de} is emitted unchanged" '
  (.wings[] | select(.id == "home") | .name == {"en":"Home","de":"Zuhause"}) and
  (.services[] | select(.wing == "home") | .name == {"en":"Updates","de":"Aktualisierungen"} and .purpose == {"en":"Weekly","de":"Wöchentlich"} and .foot == {"en":"Sat","de":"Sa"})'

if [[ "$OUTPUT_PATH" == "hostdash-config/hsb8.json" ]]; then
  pass "effective output path is stable"
else
  fail "effective output path is stable: got $OUTPUT_PATH"
fi

if [[ "$SOURCE_PATH" == /nix/store/*hostdash-hsb8-config.json ]]; then
  pass "manifest source points to generated JSON"
else
  fail "manifest source points to generated JSON: got $SOURCE_PATH"
fi

if [[ "$ETC_SOURCE" == /nix/store/*hostdash-hsb8-config.json ]]; then
  pass "environment.etc points to generated JSON"
else
  fail "environment.etc points to generated JSON: got $ETC_SOURCE"
fi

echo ""
echo "=== Summary ==="
echo -e "Passed: ${GREEN}${PASSED}${NC}"
echo -e "Failed: ${RED}${FAILED}${NC}"

if [[ $FAILED -gt 0 ]]; then
  exit 1
fi
