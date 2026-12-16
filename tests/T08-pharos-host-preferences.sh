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
fixture_dir=$(mktemp -d)
fixture="$fixture_dir/pharos-host-preferences.json"
cp "$repo_root/modules/pharos-host-preferences.json" "$fixture"

jq -e '
  (.hosts | keys) == ["csb0", "csb1", "hsb0", "hsb1", "hsb8", "hsb9"]
' "$fixture" >/dev/null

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

workflow="$repo_root/.github/workflows/pharos-host-settings.yml"
outcome_writer="$repo_root/scripts/write-pharos-host-settings-outcome.sh"
grep -Fq 'scripts/write-pharos-host-settings-outcome.sh' "$workflow"
grep -Fq \
  'actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2' \
  "$workflow"
# shellcheck disable=SC2016 # Literal GitHub Actions expressions.
grep -Fq 'name: pharos-host-settings-outcome-${{ github.run_id }}-${{ github.run_attempt }}' \
  "$workflow"

# NIX-402: changing the registry dirties the flake, and NIX-348 correctly
# rejects a dirty self.rev. The workflow must commit both proposed states before
# evaluating them, and pipefail must prevent jq from masking a failed nix eval.
# shellcheck disable=SC2016 # Literal workflow shell expression.
settings_commit_line=$(grep -nF 'git commit -m "pharos: stage $PHAROS_HOST host settings for validation"' \
  "$workflow" | cut -d: -f1)
manifest_eval_line=$(grep -nF '.#nixosConfigurations.hsb8.config.services.hostdash.manifest.generated' \
  "$workflow" | cut -d: -f1)
manifest_commit_line=$(grep -nF "git commit -m 'pharos: regenerate declared hsb8 manifest'" \
  "$workflow" | cut -d: -f1)
# shellcheck disable=SC2016 # Literal GitHub Actions expression.
target_eval_line=$(grep -nF '".#nixosConfigurations.${PHAROS_HOST}.config.system.build.toplevel.drvPath"' \
  "$workflow" | cut -d: -f1)
[[ -n "$settings_commit_line" && -n "$manifest_eval_line" &&
  -n "$manifest_commit_line" && -n "$target_eval_line" ]]
((settings_commit_line < manifest_eval_line))
((manifest_eval_line < manifest_commit_line))
((manifest_commit_line < target_eval_line))
[[ "$(grep -Fc 'set -euo pipefail' "$workflow")" -ge 3 ]]
grep -Fq 'git diff --cached --quiet --exit-code' "$workflow"
# shellcheck disable=SC2016 # Literal workflow shell expression.
grep -Fq 'chmod 0644 "$manifest"' "$workflow"
grep -Fq "git diff --exit-code -- \\" "$workflow"

already_declared_outcome="$fixture_dir/already-declared.json"
GITHUB_REPOSITORY=markus-barta/nixcfg \
  GITHUB_RUN_ID=12345 \
  GITHUB_RUN_ATTEMPT=1 \
  "$outcome_writer" csb0 test-request-1 already_declared '' \
  "$already_declared_outcome" >/dev/null
jq -e '
  . == {
    schema: "inspr.pharos.host-settings-outcome.v1",
    request_id: "test-request-1",
    host: "csb0",
    outcome: "already_declared",
    repository: "markus-barta/nixcfg",
    workflow_run_id: 12345,
    workflow_run_attempt: 1,
    pull_request_number: null
  }
' "$already_declared_outcome" >/dev/null

merged_outcome="$fixture_dir/merged.json"
GITHUB_REPOSITORY=markus-barta/nixcfg \
  GITHUB_RUN_ID=12346 \
  GITHUB_RUN_ATTEMPT=2 \
  "$outcome_writer" hsb8 test-request-2 merged 480 "$merged_outcome" >/dev/null
jq -e '
  .outcome == "merged"
  and .request_id == "test-request-2"
  and .pull_request_number == 480
  and .workflow_run_id == 12346
  and .workflow_run_attempt == 2
' "$merged_outcome" >/dev/null

if GITHUB_REPOSITORY=markus-barta/nixcfg \
  GITHUB_RUN_ID=12347 \
  GITHUB_RUN_ATTEMPT=1 \
  "$outcome_writer" csb0 test-request-3 already_declared 481 \
  "$fixture_dir/invalid-outcome.json" >/dev/null 2>&1; then
  echo "already-declared outcome accepted a pull request number" >&2
  exit 1
fi

run_update() {
  PHAROS_SETTINGS_FILE="$fixture" \
    "$repo_root/scripts/update-pharos-host-settings.sh" "$@" >/dev/null
}

run_update hsb8 '#12AB34' workstation true false true test-request-1
jq -e '
  .hosts.hsb8 == {
    accent: "#12ab34",
    alerts: {
      suppress_backup: false,
      suppress_down: true,
      suppress_nix_freshness: true
    },
    kind: "workstation"
  }
' "$fixture" >/dev/null

before=$(jq -S . "$fixture")
if run_update hsb8 invalid server false false false test-request-2 2>/dev/null; then
  echo "invalid accent was accepted" >&2
  exit 1
fi
if run_update unknown '#123456' server false false false test-request-3 2>/dev/null; then
  echo "unknown host was accepted" >&2
  exit 1
fi
after=$(jq -S . "$fixture")
[[ "$before" == "$after" ]] || {
  echo "failed updates changed the registry" >&2
  exit 1
}

jq '.hosts.hsb8.unexpected = true' "$fixture" >"$fixture_dir/invalid.json"
if PHAROS_SETTINGS_FILE="$fixture_dir/invalid.json" \
  "$repo_root/scripts/update-pharos-host-settings.sh" \
  hsb8 '#123456' server false false false test-request-4 >/dev/null 2>&1; then
  echo "unknown registry field was accepted" >&2
  exit 1
fi

# PHAROS-289: optional per-host nixpkgs warning threshold (days).
run_update hsb8 '#12AB34' workstation true false true test-request-5 14
jq -e '.hosts.hsb8.alerts.nixpkgs_warn_after_days == 14' "$fixture" >/dev/null
run_update hsb8 '#12AB34' workstation true false true test-request-6 ''
jq -e '.hosts.hsb8.alerts | has("nixpkgs_warn_after_days") | not' "$fixture" >/dev/null
run_update hsb8 '#12AB34' workstation true false true test-request-7 3650
run_update hsb8 '#12AB34' workstation true false true test-request-8
jq -e '.hosts.hsb8.alerts | has("nixpkgs_warn_after_days") | not' "$fixture" >/dev/null
before=$(jq -S . "$fixture")
for bad in 0 3651 abc 1.5 -3 ' 7'; do
  if run_update hsb8 '#12AB34' workstation true false true test-request-9 "$bad" 2>/dev/null; then
    echo "invalid nixpkgs warning threshold '$bad' was accepted" >&2
    exit 1
  fi
done
[[ "$before" == "$(jq -S . "$fixture")" ]] || {
  echo "rejected threshold updates changed the registry" >&2
  exit 1
}
jq '.hosts.hsb8.alerts.nixpkgs_warn_after_days = "14"' "$fixture" >"$fixture_dir/invalid-threshold.json"
if PHAROS_SETTINGS_FILE="$fixture_dir/invalid-threshold.json" \
  "$repo_root/scripts/update-pharos-host-settings.sh" \
  hsb8 '#123456' server false false false test-request-10 >/dev/null 2>&1; then
  echo "a string-typed nixpkgs threshold in the registry was accepted" >&2
  exit 1
fi
grep -Fq 'nixpkgs_warn_after_days:' "$workflow"
# shellcheck disable=SC2016 # literal: the workflow must pass the env var through
grep -Fq '"$PHAROS_NIXPKGS_WARN_AFTER_DAYS"' "$workflow"

# NIX-561 / PHAROS-292: optional per-host heartbeat grace (seconds).
# Zero is an override. Empty or omitted removes the key.
# Seven- and eight-argument calls remain valid and clear an omitted grace.
other_before=$(jq -S '.hosts.csb0' "$fixture")
run_update hsb8 '#12AB34' workstation true false true test-request-11 '' 0
jq -e '
  .hosts.hsb8.alerts.heartbeat_grace_secs == 0
  and (.hosts.hsb8.alerts | has("nixpkgs_warn_after_days") | not)
  and .hosts.hsb8.alerts.suppress_down == true
  and .hosts.hsb8.alerts.suppress_backup == false
  and .hosts.hsb8.alerts.suppress_nix_freshness == true
' "$fixture" >/dev/null
run_update hsb8 '#12AB34' workstation true false true test-request-12 '' 3600
jq -e '.hosts.hsb8.alerts.heartbeat_grace_secs == 3600' "$fixture" >/dev/null
run_update hsb8 '#12AB34' workstation true false true test-request-13 '' 15
jq -e '.hosts.hsb8.alerts == {
  heartbeat_grace_secs: 15,
  suppress_backup: false,
  suppress_down: true,
  suppress_nix_freshness: true
}' "$fixture" >/dev/null

# Inherit/reset: an empty ninth argument removes the key.
run_update hsb8 '#12AB34' workstation true false true test-request-14 '' ''
jq -e '.hosts.hsb8.alerts | has("heartbeat_grace_secs") | not' "$fixture" >/dev/null

# Both overrides, including the lower bounds, then the upper bounds.
run_update hsb8 '#12AB34' workstation true false true test-request-15 1 0
jq -e '
  .hosts.hsb8.alerts.nixpkgs_warn_after_days == 1
  and .hosts.hsb8.alerts.heartbeat_grace_secs == 0
' "$fixture" >/dev/null
run_update hsb8 '#12AB34' workstation true false true test-request-16 3650 3600
jq -e '
  .hosts.hsb8.alerts.nixpkgs_warn_after_days == 3650
  and .hosts.hsb8.alerts.heartbeat_grace_secs == 3600
  and .hosts.hsb8.kind == "workstation"
  and .hosts.hsb8.accent == "#12ab34"
' "$fixture" >/dev/null

# Clear only grace; keep the nixpkgs override.
run_update hsb8 '#12AB34' workstation true false true test-request-17 14 ''
jq -e '
  .hosts.hsb8.alerts.nixpkgs_warn_after_days == 14
  and (.hosts.hsb8.alerts | has("heartbeat_grace_secs") | not)
' "$fixture" >/dev/null

# Clear only nixpkgs; keep grace.
run_update hsb8 '#12AB34' workstation true false true test-request-18 '' 15
jq -e '
  (.hosts.hsb8.alerts | has("nixpkgs_warn_after_days") | not)
  and .hosts.hsb8.alerts.heartbeat_grace_secs == 15
' "$fixture" >/dev/null

# Eight arguments stay valid and omit grace, which removes the key.
run_update hsb8 '#12AB34' workstation true false true test-request-19 21
jq -e '
  .hosts.hsb8.alerts.nixpkgs_warn_after_days == 21
  and (.hosts.hsb8.alerts | has("heartbeat_grace_secs") | not)
' "$fixture" >/dev/null

# Round-trip of both overrides, including a zero grace.
run_update hsb8 '#12AB34' workstation true false true test-request-20 7 0
round=$(jq -S . "$fixture")
run_update hsb8 '#12AB34' workstation true false true test-request-21 7 0
[[ "$round" == "$(jq -S . "$fixture")" ]] || {
  echo "grace round-trip changed the registry" >&2
  exit 1
}
jq -e '
  .hosts.hsb8.alerts.nixpkgs_warn_after_days == 7
  and .hosts.hsb8.alerts.heartbeat_grace_secs == 0
' "$fixture" >/dev/null

# Seven arguments stay valid and remove both optional overrides.
run_update hsb8 '#12AB34' workstation true false true test-request-22
jq -e '.hosts.hsb8.alerts | (has("nixpkgs_warn_after_days") or has("heartbeat_grace_secs")) | not' \
  "$fixture" >/dev/null
[[ "$other_before" == "$(jq -S '.hosts.csb0' "$fixture")" ]] || {
  echo "grace updates changed an unrelated host" >&2
  exit 1
}

run_update hsb8 '#12AB34' workstation true false true test-request-23 '' 15
before=$(jq -S . "$fixture")
for bad in 3601 abc 1.5 -3 ' 15' 99999; do
  if run_update hsb8 '#12AB34' workstation true false true test-request-24 '' "$bad" 2>/dev/null; then
    echo "invalid heartbeat grace '$bad' was accepted" >&2
    exit 1
  fi
done
if run_update hsb8 '#12AB34' workstation true false true 2>/dev/null; then
  echo "a 6-argument settings update was accepted" >&2
  exit 1
fi
if run_update hsb8 '#12AB34' workstation true false true test-request-25 '' 15 extra 2>/dev/null; then
  echo "a 10-argument settings update was accepted" >&2
  exit 1
fi
[[ "$before" == "$(jq -S . "$fixture")" ]] || {
  echo "rejected grace updates changed the registry" >&2
  exit 1
}
jq -e '.hosts.hsb8.alerts.heartbeat_grace_secs == 15' "$fixture" >/dev/null

jq '.hosts.hsb8.alerts.heartbeat_grace_secs = "15"' "$fixture" >"$fixture_dir/invalid-grace.json"
grace_before=$(jq -S . "$fixture_dir/invalid-grace.json")
if PHAROS_SETTINGS_FILE="$fixture_dir/invalid-grace.json" \
  "$repo_root/scripts/update-pharos-host-settings.sh" \
  hsb8 '#123456' server false false false test-request-26 >/dev/null 2>&1; then
  echo "a string-typed heartbeat grace in the registry was accepted" >&2
  exit 1
fi
[[ "$grace_before" == "$(jq -S . "$fixture_dir/invalid-grace.json")" ]] || {
  echo "rejected string grace changed the registry" >&2
  exit 1
}
jq '.hosts.hsb8.alerts.heartbeat_grace_secs = 3601' "$fixture" >"$fixture_dir/invalid-grace-range.json"
if PHAROS_SETTINGS_FILE="$fixture_dir/invalid-grace-range.json" \
  "$repo_root/scripts/update-pharos-host-settings.sh" \
  hsb8 '#123456' server false false false test-request-27 >/dev/null 2>&1; then
  echo "an out-of-range heartbeat grace in the registry was accepted" >&2
  exit 1
fi
jq '.hosts.hsb8.alerts.command = "rebuild"' "$fixture" >"$fixture_dir/unknown-alert.json"
if PHAROS_SETTINGS_FILE="$fixture_dir/unknown-alert.json" \
  "$repo_root/scripts/update-pharos-host-settings.sh" \
  hsb8 '#123456' server false false false test-request-28 >/dev/null 2>&1; then
  echo "an unknown alert key was accepted" >&2
  exit 1
fi
grep -Fq 'heartbeat_grace_secs:' "$workflow"
# shellcheck disable=SC2016 # literal: the workflow must pass the env var through
grep -Fq '"$PHAROS_HEARTBEAT_GRACE_SECS"' "$workflow"
# shellcheck disable=SC2016 # literal: argument 8 must stay the unexpanded nixpkgs env var
nixpkgs_arg_line=$(grep -nF '"$PHAROS_NIXPKGS_WARN_AFTER_DAYS"' "$workflow" | cut -d: -f1)
# shellcheck disable=SC2016 # literal: argument 9 must stay the unexpanded grace env var
grace_arg_line=$(grep -nF '"$PHAROS_HEARTBEAT_GRACE_SECS"' "$workflow" | cut -d: -f1)
[[ -n "$nixpkgs_arg_line" && -n "$grace_arg_line" ]]
((nixpkgs_arg_line < grace_arg_line))

echo "pharos_host_preferences=passed"
