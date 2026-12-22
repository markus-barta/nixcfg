#!/usr/bin/env bash
set -euo pipefail

# Guard: macOS ships bash 3.2, where `set -e` does NOT abort on a failing
# bare `[[ ]]` — this script would report a FALSE PASS. CI runs bash 5.
if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf '%s: bash %s is too old -- set -e does not abort on a failing [[ ]], so this test would FALSELY PASS. Run under bash 5: nix run nixpkgs#bash -- %s\n' \
    "${0##*/}" "$BASH_VERSION" "$0" >&2
  exit 2
fi

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
registry="$repo_root/modules/pharos-host-preferences.json"

jq -e '
  (.hosts | keys) == ["csb0", "csb1", "hsb0", "hsb1", "hsb8", "hsb9"]
' "$registry" >/dev/null

compose="$repo_root/hosts/csb1/docker/compose-spec.nix"
host_config="$repo_root/hosts/csb1/configuration.nix"
[[ "$(grep -Fc 'PHAROS_CURRENT_KERNEL_MODULES_DIR=/host/run/current-system/kernel-modules/lib/modules' "$compose")" == 1 ]]
[[ "$(grep -Fc '/run/current-system/kernel-modules/lib/modules:/host/run/current-system/kernel-modules/lib/modules:ro' "$compose")" == 1 ]]
# OPS-911: a Pharos rollback cannot restore the revoked credential.
if grep -Eq 'pharos-nixcfg-dispatch|nixcfg-dispatch-token' "$host_config" "$compose"; then
  echo 'csb1 still provisions a Pharos dispatch credential' >&2
  exit 1
fi
# PHAROS-345: Pharos 2 reads none of these settings.
for gone in PHAROS_HOST_PREFERENCES_PATH PHAROS_NIXCFG_DISPATCH PHAROS_ALERT_WEBHOOK \
  PHAROS_MANIFEST_PATHS PHAROS_HTTP_PROBES_PATH PHAROS_DEPLOYED_ARTIFACT; do
  if grep -Fq "$gone" "$compose"; then
    echo "$gone is still set for csb1" >&2
    exit 1
  fi
done
[[ "$(grep -Fc 'PHAROS_FLEET_DATA_FILE=/fleet-data/fleet.json' "$compose")" == 1 ]]
[[ "$(grep -Fc '/var/lib/pharos-fleet:/fleet-data:ro' "$compose")" == 1 ]]
grep -Fq '"d /var/lib/pharos-fleet 0755 mba users -"' "$host_config"
# PHAROS-358 / OPS-921: staged beacon token hashes, root-written, read-only in pharosd.
[[ "$(grep -Fc 'PHAROS_BEACON_TOKEN_ROTATION_FILE=/run/pharos-beacon-rotation/pending.json' "$compose")" == 1 ]]
[[ "$(grep -Fc '/var/lib/pharos-beacon-rotation:/run/pharos-beacon-rotation:ro' "$compose")" == 1 ]]
grep -Fq '"d /var/lib/pharos-beacon-rotation 0755 root root -"' "$host_config"
[[ "$(grep -Fc 'PHAROS_HOST_PROBES_PATH=/config/host-probes.json' "$compose")" == 1 ]]
[[ "$(grep -Fc 'PHAROS_OPERATOR_TOKEN_HASH_FILE=/run/secrets/pharos-operator-token-hash' "$compose")" == 1 ]]
[[ "$(grep -Fc '/run/agenix/csb1-pharos-operator-token-hash:/run/secrets/pharos-operator-token-hash:ro' "$compose")" == 1 ]]
[[ "$(grep -Fc '/etc/pharos/host-probes.json:/config/host-probes.json:ro' "$compose")" == 1 ]]
grep -A2 -F '"pharos/host-probes.json" = {' "$host_config" | grep -Fq 'mode = "0444";'
probes="$repo_root/hosts/csb1/docker/pharos/host-probes.json"
jq -e '
  .schema == "inspr.pharos.host-probes.v1" and .version == 1
  and (.probe_interval_secs | . >= 10 and . <= 3600)
  and (.hosts | length > 0 and length <= 64)
  and ([.hosts[].host] | length == (unique | length))
  and all(.hosts[]; (.target | type == "string")
    and (if .host == "csb0" or .host == "csb1" then .tcp_port == 2222 else has("tcp_port") | not end))
' "$probes" >/dev/null
for host in csb0 csb1 hsb0 hsb1 hsb8 hsb9; do
  beacon_compose="$repo_root/hosts/$host/docker/compose-spec.nix"
  [[ "$(grep -Fc 'PHAROS_PREFERENCES_FILE=/etc/pharos/host-preferences.json' "$beacon_compose")" == 1 ]]
  [[ "$(grep -Fc '/run/pharos-preferences:/etc/pharos:ro' "$beacon_compose")" == 1 ]]
  # PHAROS-341: the next boot's kernel needs both, at their own paths.
  [[ "$(grep -Fc '/nix/var/nix/profiles:/nix/var/nix/profiles:ro' "$beacon_compose")" == 1 ]]
  [[ "$(grep -Fc '/nix/store:/nix/store:ro' "$beacon_compose")" == 1 ]]
  if grep -Fq 'PHAROS_DEPLOYED_ARTIFACT' "$beacon_compose"; then
    echo "deployed-artifact evidence set for $host before the server has moved" >&2
    exit 1
  fi
  if grep -Fq '/etc/pharos/host-preferences.json:/etc/pharos/host-preferences.json' \
    "$beacon_compose"; then
    echo "generation-pinning preferences file mount found for $host" >&2
    exit 1
  fi
done
grep -Fq 'environment.etc."pharos/host-preferences.json".source = ./pharos-host-preferences.json;' \
  "$repo_root/modules/common.nix"
grep -Fq 'system.activationScripts.pharosHostPreferences' "$repo_root/modules/common.nix"
grep -Fq \
  'install -m 0644 /etc/pharos/host-preferences.json /run/pharos-preferences/.host-preferences.json.tmp' \
  "$repo_root/modules/common.nix"
grep -Fq \
  'mv -f /run/pharos-preferences/.host-preferences.json.tmp /run/pharos-preferences/host-preferences.json' \
  "$repo_root/modules/common.nix"

# The registry is edited by hand in a pull request, and every beacon rejects the
# whole file on an unknown field or an out-of-range value (pharos-core
# HostPreferencesRegistry). Refuse such a file here, before a host gets it.
valid_registry() {
  jq -e '
    ((keys | sort) == ["hosts", "schema", "version"]) and
    .schema == "inspr.pharos.host-preferences.v1" and
    .version == 1 and
    (.hosts | type == "object" and length > 0) and
    all(.hosts[];
      ((keys | sort) == ["accent", "alerts", "kind"]) and
      (.accent | type == "string" and test("^#[0-9a-f]{6}$")) and
      (.kind == "server" or .kind == "workstation") and
      (.alerts | type == "object") and
      ((.alerts | keys) - ["heartbeat_grace_secs", "nixpkgs_warn_after_days"] ==
        ["suppress_backup", "suppress_down", "suppress_nix_freshness"]) and
      ([.alerts.suppress_backup, .alerts.suppress_down, .alerts.suppress_nix_freshness] | all(type == "boolean")) and
      ((.alerts | has("nixpkgs_warn_after_days") | not) or
        (.alerts.nixpkgs_warn_after_days | type == "number" and . == floor and . >= 1 and . <= 3650)) and
      ((.alerts | has("heartbeat_grace_secs") | not) or
        (.alerts.heartbeat_grace_secs | type == "number" and . == floor and . >= 0 and . <= 3600)))
  ' >/dev/null 2>&1
}
valid_registry <"$registry" || {
  echo 'modules/pharos-host-preferences.json is not a registry the beacons accept' >&2
  exit 1
}
for change in \
  '.hosts.hsb8.alerts.nixpkgs_warn_after_days = 1' \
  '.hosts.hsb8.alerts.nixpkgs_warn_after_days = 3650' \
  '.hosts.hsb8.alerts.heartbeat_grace_secs = 0' \
  '.hosts.hsb8.alerts += {heartbeat_grace_secs: 3600, nixpkgs_warn_after_days: 14}' \
  '.hosts.hsb8.kind = "workstation"'; do
  changed=$(jq "$change" "$registry")
  valid_registry <<<"$changed" || {
    echo "valid registry change refused: $change" >&2
    exit 1
  }
done
for change in \
  '.schema = "inspr.pharos.host-preferences.v2"' \
  '.version = 2' \
  '.unexpected = true' \
  '.hosts = {}' \
  '.hosts.hsb8.unexpected = true' \
  'del(.hosts.hsb8.kind)' \
  '.hosts.hsb8.kind = "laptop"' \
  '.hosts.hsb8.accent = "e7a05f"' \
  '.hosts.hsb8.accent = "#e7a05"' \
  '.hosts.hsb8.alerts = null' \
  '.hosts.hsb8.alerts.command = "rebuild"' \
  '.hosts.hsb8.alerts.suppress_down = "true"' \
  'del(.hosts.hsb8.alerts.suppress_backup)' \
  '.hosts.hsb8.alerts.nixpkgs_warn_after_days = 0' \
  '.hosts.hsb8.alerts.nixpkgs_warn_after_days = 3651' \
  '.hosts.hsb8.alerts.nixpkgs_warn_after_days = "14"' \
  '.hosts.hsb8.alerts.heartbeat_grace_secs = -3' \
  '.hosts.hsb8.alerts.heartbeat_grace_secs = 1.5' \
  '.hosts.hsb8.alerts.heartbeat_grace_secs = 3601' \
  '.hosts.hsb8.alerts.heartbeat_grace_secs = "15"'; do
  changed=$(jq "$change" "$registry")
  if valid_registry <<<"$changed"; then
    echo "invalid registry change accepted: $change" >&2
    exit 1
  fi
done

echo "pharos_host_preferences=passed"
