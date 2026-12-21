#!/usr/bin/env bash
# NIX-343: HostDash receives the HTTP status that an opaque browser probe
# cannot observe. The host probe must stay loopback-only, bounded, and honest
# about a service that returned no response.
# Literal shell/Nix source below is deliberately expanded only by its consumer.
# shellcheck disable=SC2016
set -euo pipefail

if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf '%s: bash %s is too old; run under bash 5\n' "${0##*/}" "$BASH_VERSION" >&2
  exit 2
fi

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
module="$repo_root/modules/hostdash-status.nix"
probe="$repo_root/modules/files/hostdash-http-probe.sh"
round="$repo_root/modules/files/hostdash-http-round.sh"
workflow="$repo_root/.github/workflows/check.yml"
escape_fixture="$repo_root/tests/hostdash-http-escape-eval.nix"

fail() {
  printf 'hostdash_http_status=failed reason=%s\n' "$1" >&2
  exit 1
}

[[ -f "$probe" ]] || fail missing_probe_helper
[[ -f "$round" ]] || fail missing_round_helper

# Source the real round, then override only its clock, sleep and probe. Pipes
# carry deterministic queues across command-substitution subshells; fd 3 logs
# every call separately from the JSON returned by the probe. No real waits.
# shellcheck disable=SC2329 # Stubs are called by the sourced helper.
run_round() (
  local source=$1 clocks=$2 replies=$3
  shift 3
  # shellcheck source=/dev/null
  source /dev/stdin <<<"$source"
  hostdash_round_clock() {
    local now
    read -r now <&4 || return 1
    printf '%s\n' "$now"
  }
  hostdash_round_sleep() { printf 'sleep:%s\n' "$1" >&3; }
  hostdash-http-probe() {
    local status reply
    printf 'probe:%s\n' "$1" >&3
    IFS='|' read -r status reply <&5 || return 1
    printf '%s\n' "$reply"
    return "$status"
  }
  hostdash_http_round "$@" 3>&1 4< <(printf '%s\n' "$clocks") 5< <(printf '%s\n' "$replies")
)

round_case() {
  local name=$1 source=$2 clocks=$3 replies=$4 expected=$5 actual
  shift 5
  actual=$(run_round "$source" "$clocks" "$replies" "$@") || return 1
  if [[ "$actual" != "$expected" ]]; then
    printf 'round_case=%s failed\n' "$name" >&2
    return 1
  fi
}

round_oracle() {
  local source=$1 bad
  local ok='0|{"code":200,"ms":11}' down='0|{"code":0,"ms":0}'
  local unavailable='0|{"code":503,"ms":7}'
  local a='http://127.0.0.1:8001/' b='http://127.0.0.1:8002/' c='http://127.0.0.1:8003/'
  local calls="probe:$a"$'\n'"probe:$b"
  round_case all_answer "$source" $'100\n101' "$ok"$'\n'"$ok" \
    "$calls"$'\n{"z":{"code":200,"ms":11},"a":{"code":200,"ms":11}}' z "$a" a "$b" || return 1
  round_case recovery "$source" $'100\n109\n114' "$down"$'\n'"$ok"$'\n'"$ok" \
    "$calls"$'\nsleep:5\n'"probe:$a"$'\n{"z":{"code":200,"ms":11},"a":{"code":200,"ms":11}}' z "$a" a "$b" || return 1
  round_case still_down "$source" $'100\n101\n106' "$down"$'\n'"$down" \
    "probe:$a"$'\nsleep:5\n'"probe:$a"$'\n{"a":{"code":0,"ms":0}}' a "$a" || return 1
  round_case http_503 "$source" $'100\n101' "$unavailable" \
    "probe:$a"$'\n{"a":{"code":503,"ms":7}}' a "$a" || return 1
  round_case slow_first_round "$source" $'100\n110\n115' "$down"$'\n'"$ok" \
    "probe:$a"$'\n{"a":{"code":0,"ms":0}}' a "$a" || return 1
  round_case deadline "$source" $'100\n109\n114\n129\n130' \
    "$down"$'\n'"$down"$'\n'"$down"$'\n'"$ok"$'\n'"$unavailable" \
    "$calls"$'\n'"probe:$c"$'\nsleep:5\n'"$calls"$'\n{"a":{"code":200,"ms":11},"b":{"code":503,"ms":7},"c":{"code":0,"ms":0}}' \
    a "$a" b "$b" c "$c" || return 1
  # Bad output and unsuccessful exits fail closed, including valid JSON from
  # a failed process. The neighbouring key keeps its original answer.
  for bad in '0|garbage' '1|{"code":200,"ms":11}' '0|' '0|null' \
    '0|{}' '0|{"code":"200","ms":11}' '0|{"code":200,"ms":11} {}'; do
    round_case bad_probe "$source" $'100\n101\n106' "$bad"$'\n'"$ok"$'\n'"$bad" \
      "$calls"$'\nsleep:5\n'"probe:$a"$'\n{"a":{"code":0,"ms":0},"b":{"code":200,"ms":11}}' a "$a" b "$b" || return 1
  done
  round_case empty "$source" $'100\n100' '' '{}' || return 1
  # Keys with metacharacters are rejected by the module, but must still pass
  # literally through this helper and the generator's escaping primitive.
  local key="key'\$(printf injected); *" url="http://127.0.0.1/it's?x=\$(printf injected); *"
  local literal_json
  literal_json=$(jq -cn --arg key "$key" '{($key): {code:200,ms:11}}')
  round_case literal_arguments "$source" $'100\n101' "$ok" \
    "probe:$url"$'\n'"$literal_json" "$key" "$url" || return 1
}

round_source=$(<"$round")
round_oracle "$round_source" || fail round_behaviour

# Exercise the executable entrypoint as well as the sourced function. Both
# probes answer immediately; an accidental sleep is logged and fails the check.
process_dir=$(mktemp -d)
# Trash owned fixtures where supported without masking the test's exit status.
cleanup_process_dir() {
  if ! command -v trash >/dev/null 2>&1 || ! trash "$process_dir" 2>/dev/null; then
    printf 'hostdash_http_fixtures_retained=%s\n' "$process_dir" >&2
  fi
}
trap cleanup_process_dir EXIT
cat >"$process_dir/hostdash-http-probe" <<'SH'
#!/usr/bin/env bash
printf 'probe:%s\n' "$1" >&3
case "$1" in
http://127.0.0.1:8001/) printf '{"code":200,"ms":11}\n' ;;
http://127.0.0.1:8002/) printf '{"code":503,"ms":7}\n' ;;
*) exit 1 ;;
esac
SH
cat >"$process_dir/sleep" <<'SH'
#!/usr/bin/env bash
printf 'unexpected_sleep:%s\n' "$*" >&3
exit 1
SH
chmod +x "$process_dir/hostdash-http-probe" "$process_dir/sleep"
round_process_oracle() {
  local script=$1 actual
  actual=$(PATH="$process_dir:$PATH" "$BASH" "$script" \
    z http://127.0.0.1:8001/ a http://127.0.0.1:8002/ 3>&1) || return 1
  [[ "$actual" == $'probe:http://127.0.0.1:8001/\nprobe:http://127.0.0.1:8002/\n{"z":{"code":200,"ms":11},"a":{"code":503,"ms":7}}' ]]
}
round_process_oracle "$round" || fail round_entrypoint
retry_condition='${#retry_keys[@]} > 0 && now - started < 10'
without_retry=${round_source/"$retry_condition"/0}
without_guard=${round_source/' && now - started < 10'/}
[[ "$without_retry" != "$round_source" && "$without_guard" != "$round_source" ]] || fail mutation_not_applied
if round_oracle "$without_retry" >/dev/null 2>&1; then
  fail removed_recheck_accepted
fi
if round_oracle "$without_guard" >/dev/null 2>&1; then
  fail removed_fast_round_guard_accepted
fi
entrypoint=$'if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then\n  hostdash_http_round "$@"\nfi'
without_entrypoint=${round_source/"$entrypoint"/}
[[ "$without_entrypoint" != "$round_source" ]] || fail entrypoint_mutation_not_applied
printf '%s\n' "$without_entrypoint" >"$process_dir/without-entrypoint.sh"
if round_process_oracle "$process_dir/without-entrypoint.sh" >/dev/null 2>&1; then
  fail removed_entrypoint_accepted
fi
printf 'hostdash_http_round=ok controls=3\n'

# Drive the real helper with a shell-function curl stub. This keeps the oracle
# offline while proving the exact success, 5xx, no-response and malformed-output
# behaviour. jq is real because it is also a declared runtime dependency.
run_probe() {
  local output=$1 status=$2 url=$3
  PROBE_OUTPUT="$output" PROBE_STATUS="$status" "$BASH" -c '
    curl() {
      printf "%s" "$PROBE_OUTPUT"
      return "$PROBE_STATUS"
    }
    export -f curl
    source "$1" "$2"
  ' bash "$probe" "$url"
}

[[ "$(run_probe '200 0.011000' 0 'https://127.0.0.1:10443/')" == '{"code":200,"ms":11}' ]] ||
  fail success_shape
[[ "$(run_probe '503 0.547150' 0 'http://127.0.0.1:8123/')" == '{"code":503,"ms":547}' ]] ||
  fail failure_status_preserved
[[ "$(run_probe '000 3.000000' 28 'http://127.0.0.1:1880/')" == '{"code":0,"ms":0}' ]] ||
  fail no_response_not_zero_http_success
[[ "$(run_probe 'not-a-curl-result' 0 'http://127.0.0.1:1880/')" == '{"code":0,"ms":0}' ]] ||
  fail malformed_output_fail_closed
if run_probe '200 0.001000' 0 'https://hsb1.lan:10443/' >/dev/null 2>&1; then
  fail lan_url_accepted
fi
quoted_url="http://127.0.0.1:8123/it's?arg=\$(printf injected)"
[[ "$(run_probe '200 0.001000' 0 "$quoted_url")" == '{"code":200,"ms":1}' ]] ||
  fail safe_loopback_url_rejected

# The helper itself must pin the safety arguments. Merely documenting them in
# the option would not stop a later generator edit from probing the LAN or
# stalling the 60-second oneshot.
grep -Fq -- '--insecure' "$probe" || fail missing_self_signed_loopback_support
probe_budget_is_pinned() {
  local source=$1
  [[ "$(grep -Ec -- '--max-time[[:space:]]+[0-9]+' <<<"$source")" == 1 ]] &&
    grep -Eq -- '--max-time[[:space:]]+3([^0-9]|$)' <<<"$source"
}
probe_source=$(<"$probe")
probe_budget_is_pinned "$probe_source" || fail probe_budget_not_pinned
for unbounded_budget in 30 300; do
  mutated_source="${probe_source/--max-time 3/--max-time $unbounded_budget}"
  if probe_budget_is_pinned "$mutated_source"; then
    fail "probe_budget_${unbounded_budget}_accepted"
  fi
done
grep -Fq -- "'%{http_code} %{time_total}'" "$probe" || fail curl_result_contract_missing
grep -Eq '\^https\?://127\\\.0\\\.0\\\.1' "$probe" || fail helper_not_loopback_closed

# Nix owns the closed option and rejects non-loopback configuration at eval
# time. The generator consumes the tested helper and omits the new key for an
# empty map, preserving the pre-NIX-343 artifact shape.
grep -Fq 'httpProbes = lib.mkOption {' "$module" || fail option_missing
grep -Fq 'type = lib.types.attrsOf lib.types.str;' "$module" || fail option_not_closed_map
grep -Fq 'hostdash-http-probe.sh' "$module" || fail tested_helper_not_consumed
grep -Fq 'hostdash-http-round.sh' "$module" || fail tested_round_not_packaged
grep -Fq 'http_json="$(hostdash-http-round ' "$module" || fail tested_round_not_consumed
http_precedes_containers() {
  local source=$1 http_line docker_line
  http_line=$(grep -nF 'http_json="$(hostdash-http-round ' <<<"$source") || return 1
  docker_line=$(grep -nF 'containers="$(docker ps ' <<<"$source") || return 1
  [[ "$http_line" != *$'\n'* && "$docker_line" != *$'\n'* ]] || return 1
  ((${http_line%%:*} < ${docker_line%%:*}))
}
module_source=$(<"$module")
http_precedes_containers "$module_source" || fail http_round_after_containers
# Swap the complete HTTP block with the container/unit/extras blocks in memory.
http_marker='      # --- host-side HTTP checks'
container_marker='      # --- containers'
assembly_marker='      # --- assemble'
before_http=${module_source%%"$http_marker"*}
http_and_after=${module_source#*"$http_marker"}
http_block="$http_marker${http_and_after%%"$container_marker"*}"
containers_and_after=${module_source#*"$container_marker"}
status_blocks="$container_marker${containers_and_after%%"$assembly_marker"*}"
assembly="$assembly_marker${module_source#*"$assembly_marker"}"
swapped_source="$before_http$status_blocks$http_block$assembly"
[[ "$swapped_source" != "$module_source" ]] || fail order_mutation_not_applied
if http_precedes_containers "$swapped_source"; then
  fail swapped_http_container_order_accepted
fi
printf 'hostdash_http_order=ok controls=1\n'
grep -Fq 'lib.optionalString (cfg.httpProbes != { })' "$module" || fail empty_map_runs_round
grep -Fq '${lib.escapeShellArg url}' "$module" ||
  fail generator_url_not_shell_escaped
grep -Fq '${lib.escapeShellArg key}' "$module" ||
  fail generator_key_not_shell_escaped
grep -Fq "if (\$http | length) > 0 then { http: \$http } else { } end" "$module" ||
  fail empty_map_changes_artifact
grep -Fq 'must use an http://127.0.0.1 or https://127.0.0.1 URL' "$module" ||
  fail evaluation_guard_missing
grep -Fq 'keys must be container or unit names' "$module" || fail key_guard_missing

# The declared host maps must use literal loopback URLs, including optional
# probes. Cover the NIX-343 maps and the csb1/hsb8 additions from OPS-775.
probe_map() {
  # Strip full-line comments before selecting the map, counting or matching
  # declarations, so disabled probes cannot satisfy any presence check.
  sed '/^[[:space:]]*#/d' | sed -n '/httpProbes = {/,/^[[:space:]]*};/p'
}
probe_map_is_loopback() {
  ! grep -Ev '^[[:space:]]*(httpProbes = \{|}|};|// lib\.optionalAttrs enableAdGuard \{|#|$|("?[a-zA-Z0-9_.-]+"? = "https?://127\.0\.0\.1:[0-9]+/[^\"]*";))$' <<<"$1" | grep -q .
}
probe_count_is_verified() {
  local host=$1 block=$2 count
  case "$host" in
  hsb0) count=4 ;;
  hsb1) count=12 ;;
  csb1) count=1 ;;
  hsb8) count=2 ;;
  *) return 1 ;;
  esac
  [[ "$(grep -c '127\.0\.0\.1' <<<"$block")" == "$count" ]]
}
probe_declarations_are_verified() {
  local host=$1 block=$2 expected declaration
  for expected in "${expected_probes[@]}"; do
    [[ "${expected%%|*}" == "$host" ]] || continue
    declaration=${expected#*|}
    sed -n 's/^[[:space:]]*//p' <<<"$block" | grep -Fqx "$declaration" || return 1
  done
}

expected_probes=(
  'hsb0|"adguardhome.service" = "http://127.0.0.1:3000/";'
  'hsb0|hsb0-home = "http://127.0.0.1:80/inflight/";'
  'hsb0|ncps = "http://127.0.0.1:8501/";'
  'hsb0|speedtest-tracker = "http://127.0.0.1:8765/";'
  'hsb1|scrypted = "https://127.0.0.1:10443/";'
  'hsb1|homeassistant = "http://127.0.0.1:8123/";'
  'hsb1|nodered = "http://127.0.0.1:1880/";'
  'hsb1|zigbee2mqtt = "http://127.0.0.1:8888/";'
  'hsb1|opusweb = "http://127.0.0.1:3102/";'
  'hsb1|plex = "http://127.0.0.1:32400/web";'
  'hsb1|pixdcon = "http://127.0.0.1:8080/";'
  'hsb1|funkeykid = "http://127.0.0.1:8081/";'
  'hsb1|apprise = "http://127.0.0.1:8001/";'
  'hsb1|fritz-tripwire = "http://127.0.0.1:9000/";'
  'hsb1|nachtlicht = "http://127.0.0.1:8765/";'
  'hsb1|farbspiel = "http://127.0.0.1:8766/";'
  'csb1|pharosd = "http://127.0.0.1:8088/healthz";'
  'hsb8|homeassistant = "http://127.0.0.1:8123/";'
  'hsb8|"adguardhome.service" = "http://127.0.0.1:3000/";'
)
for host in hsb0 hsb1 csb1 hsb8; do
  config="$repo_root/hosts/$host/configuration.nix"
  block=$(probe_map <"$config")
  [[ -n "$block" ]] || fail "$host-probe-map-missing"
  probe_map_is_loopback "$block" || fail "$host-non-loopback-probe"
  probe_count_is_verified "$host" "$block" || fail "${host}_probe_count"
  probe_declarations_are_verified "$host" "$block" || fail "$host-declared-probe-missing"

  # Must-fail controls use the same stripped map and oracles as real configs.
  for expected in "${expected_probes[@]}"; do
    [[ "${expected%%|*}" == "$host" ]] || continue
    declaration=${expected#*|}
    commented_block=$(probe_map <<<"${block/"$declaration"/# "$declaration"}")
    if probe_count_is_verified "$host" "$commented_block"; then
      fail "$host-commented-probe-count-accepted"
    fi
    if probe_declarations_are_verified "$host" "$commented_block"; then
      fail "$host-commented-probe-declaration-accepted"
    fi
    lan_block=${block/127.0.0.1/192.168.1.2}
    if probe_map_is_loopback "$lan_block"; then
      fail "$host-lan-probe-accepted"
    fi
    break
  done
done

# OPS-766: exact allowlist preserves existing units, requires every live-verified
# addition, and rejects unknown names (including the retired per-pool scrub timers).
expected_hsb1_units=(
  babycam-watchdog.timer
  mailbridge-watch.timer
  tailnet-watch.timer
  mqtt-volume-control.service
  apc-to-mqtt.timer
  docker.service
  sshd.service
  zfs-scrub.timer
  ir-bridge.service
  ir-bridge-watch.timer
  compose-hsb1-update.timer
  samba-smbd.service
  tm-watch.timer
  aqara-nightlight.service
  farbspiel.service
)
hsb1_units=$(sed -n '/services.hostdash.status = {/,/^  };/p' "$repo_root/hosts/hsb1/configuration.nix" |
  sed -n '/units = \[/,/^[[:space:]]*];/p')
hsb1_units_are_verified() {
  local source=$1
  [[ "$(sed -e '/^[[:space:]]*#/d' -e 's/#.*//' <<<"$source" | grep -oE '"[^"]+"' | tr -d '"' | LC_ALL=C sort)" == "$(printf '%s\n' "${expected_hsb1_units[@]}" | LC_ALL=C sort)" ]]
}
hsb1_units_are_verified "$hsb1_units" || fail hsb1_units_not_verified

# Must-fail checks: exercise the same oracle with each required unit removed,
# an unknown unit inserted, and each former scrub timer restored.
for unit in "${expected_hsb1_units[@]}"; do
  if hsb1_units_are_verified "${hsb1_units/\"$unit\"/}"; then
    fail "hsb1_missing_${unit}_accepted"
  fi
done
for unit in unknown.service zfs-scrub-media.timer zfs-scrub-tm.timer; do
  if hsb1_units_are_verified "$hsb1_units"$'\n'"  \"$unit\""; then
    fail "hsb1_unknown_${unit}_accepted"
  fi
done

# LOW-1: a second quoted unit on an existing line must not be hidden.
if hsb1_units_are_verified "${hsb1_units/\"ir-bridge.service\"/\"ir-bridge.service\" \"unknown.service\"}"; then
  fail hsb1_second_unit_on_line_accepted
fi

# PIXD-117: HostDash keeps the pixdcon HTTP key; v2 now serves on :8080.
hsb1_probes=$(probe_map <"$repo_root/hosts/hsb1/configuration.nix")
if grep -Eq '= "https?://127\.0\.0\.1:8082/' <<<"$hsb1_probes"; then
  fail retired_pixdcon_port
fi

[[ "$(grep -Fc 'run: tests/T52-hostdash-http-status.sh' "$workflow")" == 1 ]] ||
  fail ci_wiring_count

# Exercise the same key/URL escaping expression as the generator.
escaped_pairs=$(nix eval --raw --file "$escape_fixture")
observed_pairs=$(ESCAPED_PAIRS="$escaped_pairs" "$BASH" -c '
  hostdash-http-round() { printf "%s\n" "$@"; }
  eval "hostdash-http-round $ESCAPED_PAIRS"
')
[[ "$observed_pairs" == "key'\$(printf injected); *"$'\n'"$quoted_url"$'\nsecond-key\nhttp://127.0.0.1:8002/?a=1&b=2' ]] ||
  fail generated_shell_argument_injection

# NIX-613: the exporter's directory, as Compose and as the unit's first start need it. The real
# first activation runs in tests/hostdash-export-vm.nix.
[[ "$(nix-instantiate --eval --strict "$repo_root/tests/hostdash-export-eval.nix")" == true ]] ||
  fail export_directory

# OPS-562, OPS-772: the generated status script with stubs for the host commands.
python3 -B "$repo_root/tests/test_hostdash_status.py" || fail generated_status

printf 'hostdash_http_status=ok probes=%s\n' "${#expected_probes[@]}"
