#!/usr/bin/env bash
# T04-markus-ssh-routes.sh
# Verifies the additive markus SSH route matrix without changing live SSH config.
# Related PPM issue: NIX-271

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
HOME_CONFIG="${HOME_CONFIG:-markus@mbp2607}"

NIX_FLAGS=(--extra-experimental-features "nix-command flakes")

PASSED=0
FAILED=0

pass() {
  printf 'PASS %s\n' "$1"
  PASSED=$((PASSED + 1))
}

fail() {
  printf 'FAIL %s\n' "$1"
  FAILED=$((FAILED + 1))
}

need_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    fail "missing required command: $1"
  fi
}

setting_value() {
  local alias="$1"
  local key="$2"
  local attr=".#homeConfigurations.\"${HOME_CONFIG}\".config.programs.ssh.settings.\"${alias}\".data.\"${key}\""

  nix eval "${NIX_FLAGS[@]}" "$attr" --json | jq -r 'tostring'
}

expect_setting() {
  local alias="$1"
  local key="$2"
  local expected="$3"
  local actual

  if ! actual="$(setting_value "$alias" "$key")"; then
    fail "${alias}.${key}: eval failed"
    return
  fi

  if [[ "$actual" == "$expected" ]]; then
    pass "${alias}.${key} == ${expected}"
  else
    fail "${alias}.${key}: expected ${expected}, got ${actual}"
  fi
}

expect_alias() {
  local alias="$1"
  local hostname="$2"
  local user="$3"

  expect_setting "$alias" hostname "$hostname"
  expect_setting "$alias" user "$user"
}

expect_cloud_alias() {
  local alias="$1"
  local hostname="$2"
  local user="$3"

  expect_alias "$alias" "$hostname" "$user"
  expect_setting "$alias" port "2222"
}

expect_lan_markus_routes() {
  local host="$1"
  local ip="$2"
  local lan_name="$3"

  expect_alias "${host}-markus" "$ip" markus
  expect_alias "${host}-markus-lan" "$lan_name" markus
  expect_alias "${host}-markus-ip" "$ip" markus
}

cd "$REPO_ROOT"

need_cmd nix
need_cmd jq

if ((FAILED > 0)); then
  exit 1
fi

printf 'T04 markus SSH routes (HOME_CONFIG=%s)\n\n' "$HOME_CONFIG"

# Bare aliases remain on the established mba login during the additive phase.
expect_alias hsb0 192.168.1.99 mba
expect_alias hsb1 192.168.1.101 mba
expect_alias hsb8 192.168.1.100 mba
expect_alias hsb9 192.168.1.200 mba
expect_cloud_alias csb0 cs0.barta.cm mba
expect_cloud_alias csb1 cs1.barta.cm mba

# Explicit markus routes.
expect_lan_markus_routes hsb0 192.168.1.99 hsb0.lan
expect_lan_markus_routes hsb1 192.168.1.101 hsb1.lan
expect_lan_markus_routes hsb8 192.168.1.100 hsb8.lan
expect_lan_markus_routes hsb9 192.168.1.200 hsb9.lan

expect_cloud_alias csb0-markus cs0.barta.cm markus
expect_cloud_alias csb0-markus-ip 89.58.63.96 markus
expect_cloud_alias csb1-markus cs1.barta.cm markus
expect_cloud_alias csb1-markus-ip 152.53.64.166 markus
expect_cloud_alias agm1 178.104.176.34 mba

# mbp2606 (OPS-445): no fixed LAN address, so the host key name is pinned. Ask the
# ssh client itself what the rendered config means; `ssh -G` opens no connection.
expect_effective() {
  local target="$1"
  local expected="$2"
  local actual

  actual="$(ssh -G -F "$RENDERED" "$target" | awk '$1 ~ /^(user|hostname|port|hostkeyalias)$/ { print $1 "=" $2 }' | sort | paste -sd' ' -)"
  if [[ "$actual" == "$expected" ]]; then
    pass "ssh -G ${target}: ${expected}"
  else
    fail "ssh -G ${target}: expected ${expected}, got ${actual}"
  fi
}

RENDERED="$(mktemp)"
trap 'unlink "$RENDERED"' EXIT
nix eval "${NIX_FLAGS[@]}" --raw ".#homeConfigurations.\"${HOME_CONFIG}\".config.home.file.\".ssh/config\".text" >"$RENDERED"
expect_effective mbp2606 "hostkeyalias=mbp2606.local hostname=mbp2606.lan port=22 user=mba"
expect_effective ci@mbp2606 "hostkeyalias=mbp2606.local hostname=mbp2606.lan port=22 user=ci"

# The alias may rename the host key, never weaken its check: same options as the other entries.
host_key_check() {
  ssh -G -F "$RENDERED" "$1" | grep -E '^(stricthostkeychecking|userknownhostsfile|globalknownhostsfile|knownhostscommand) '
}
if [[ "$(host_key_check mbp2606)" == "$(host_key_check hsb1)" ]]; then
  pass "mbp2606 keeps the host key check and known hosts file of hsb1"
else
  fail "mbp2606 changes the host key check: $(host_key_check mbp2606 | paste -sd' ' -)"
fi

# ── Regression guard (OPS-146) ────────────────────────────────────────────────
# MagicDNS is OFF by permanent decision, so *.ts.barta.cm resolves to nothing.
# Aliases pointing there fail confusingly and hid for a long time because the
# assertions above used to encode the broken values. Fail loudly if any come back.
#
guard_no_magicdns() {
  local attr=".#homeConfigurations.\"${HOME_CONFIG}\".config.programs.ssh.settings"
  local offenders
  local settings_json
  settings_json="$(nix eval "${NIX_FLAGS[@]}" "$attr" --json)"

  if jq -e 'has("dsc0") | not' >/dev/null <<<"$settings_json"; then
    pass "dsccfg-owned dsc0 has no personal-fleet SSH alias"
  else
    fail "dsccfg-owned dsc0 must not be declared in the personal-fleet SSH config"
  fi

  offenders="$(jq -r 'to_entries
           | map(select((.value.data // {}) | tostring | test("ts\\.barta\\.cm")))
           | .[].key' <<<"$settings_json")"

  if [[ -n "$offenders" ]]; then
    fail "aliases still resolve dead MagicDNS names: $(echo "$offenders" | tr '\n' ' ')"
  else
    pass "no alias depends on *.ts.barta.cm (MagicDNS is off)"
  fi
}

guard_no_magicdns

printf '\nSummary: %s passed, %s failed\n' "$PASSED" "$FAILED"

if ((FAILED > 0)); then
  exit 1
fi
