#!/usr/bin/env bash
# shellcheck disable=SC2034
# T81 — protected Aithema runtime config preflight after OPS-922.
# Runs the production checks against synthetic fixtures.
set -euo pipefail

if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf '%s: bash 4+ is required\n' "${0##*/}" >&2
  exit 2
fi

report_failure() {
  local exit_code=$?
  local line=$1
  printf 'Aithema runtime config test failed at line %s (exit %s)\n' "$line" "$exit_code" >&2
}
trap 'report_failure "$LINENO"' ERR

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
host_config="$repo_root/hosts/csb1/configuration.nix"

nix-instantiate --parse "$host_config" >/dev/null
command -v jq >/dev/null
command -v python3 >/dev/null

work=$(mktemp -d "${TMPDIR:-/tmp}/ops922-t81.XXXXXX")
cleanup() {
  for fixture_file in \
    "$work/functions.sh" \
    "$work/runtime.json" \
    "$work/runtime-link.json" \
    "$work/with-retired-provider.json"; do
    if [ -e "$fixture_file" ] || [ -L "$fixture_file" ]; then
      unlink "$fixture_file"
    fi
  done
  rmdir "$work"
}
trap cleanup EXIT HUP INT TERM

# Execute the exact production helper bodies. Their inputs are value-free
# globals set from the synthetic config and test path.
python3 - "$host_config" >"$work/functions.sh" <<'PY'
import pathlib
import sys

source = pathlib.Path(sys.argv[1]).read_text()
begin = "      # AITHEMA-RUNTIME-CONFIG-PREFLIGHT-BEGIN\n"
end = "      # AITHEMA-RUNTIME-CONFIG-PREFLIGHT-END\n"
try:
    _, preflight = source.split(begin, 1)
    body, _ = preflight.split(end, 1)
except ValueError as error:
    raise SystemExit("production preflight markers are missing") from error
for line in body.splitlines():
    print(line[6:] if line.startswith("      ") else line)
PY
# shellcheck source=/dev/null
source "$work/functions.sh"

stat_bin=$(command -v stat)
jq_bin=$(command -v jq)
expected_listen_host="10.253.253.1"
expected_listen_port=8787
expected_data_dir="/var/lib/aithema-workspace"
expected_public_origin="https://flow.inspr.at"
expected_public_base_path="/aithema"

if ! "$stat_bin" -c '%u:%g:%a' "$work" >/dev/null 2>&1; then
  printf '%s\n' 'T81 requires GNU stat (the production preflight uses coreutils stat)' >&2
  exit 2
fi

expect_reject() {
  local label=$1
  shift
  if "$@" >/dev/null 2>&1; then
    printf 'fixture unexpectedly accepted: %s\n' "$label" >&2
    exit 1
  fi
}

runtime_config="$work/runtime.json"
jq -n '{
  mode:"production",
  listenHost:"10.253.253.1",
  listenPort:8787,
  dataDir:"/var/lib/aithema-workspace",
  publicOrigin:"https://flow.inspr.at",
  publicBasePath:"/aithema",
  identity:{
    kind:"jwt-jwks",
    browser_login:{client_id:"fixture-client"},
    memberships:["fixture-membership"]
  },
  defaultProvider:"direct-api",
  providers:{
    "direct-api":{kind:"openai-compatible"}
  }
}' >"$runtime_config"

chmod 0400 "$runtime_config"
valid_metadata=$("$stat_bin" -c '%u:%g:%a' "$runtime_config")
fixture_uid=${valid_metadata%%:*}
fixture_tail=${valid_metadata#*:}
shared_flow_check_protected_file "$runtime_config" fixture "$valid_metadata"
shared_flow_check_runtime_config

expect_reject absent \
  shared_flow_check_protected_file "$work/absent.json" fixture "$valid_metadata"
ln -s "$runtime_config" "$work/runtime-link.json"
expect_reject symlink \
  shared_flow_check_protected_file "$work/runtime-link.json" fixture "$valid_metadata"
expect_reject wrongowner \
  shared_flow_check_protected_file "$runtime_config" fixture "$((fixture_uid + 1)):$fixture_tail"
chmod 0600 "$runtime_config"
expect_reject wrongmode \
  shared_flow_check_protected_file "$runtime_config" fixture "$valid_metadata"

jq '.providers.retired = {kind:"paimos-harness"}' \
  "$runtime_config" >"$work/with-retired-provider.json"
runtime_config="$work/with-retired-provider.json"
expect_reject retired-provider shared_flow_check_runtime_config

printf '%s\n' 'aithema_runtime_config_preflight=passed'
