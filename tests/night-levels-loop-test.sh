#!/usr/bin/env bash
# OPS-595: one cycle of the night-levels loop against stubs (no network, no real LEAD files).
# Usage: bash tests/night-levels-loop-test.sh
# Cases:
#   retired  NL_RETIRED=mbp2606 -> zero ssh calls, no WARN, heartbeat mbp2606=RED.
#   control  NL_RETIRED unset   -> the loop does ssh to mbp2606 and prints the policy-write WARN
#            (proves the stub sees ssh, so "zero calls" in the retired case means something).
#   mutant   the retired switch disabled in a copy of the script -> the retired expectations must FAIL.
#   swap     OPS-573: swap >8 GB with <40 % free is RED only on the second reading in a row; missing or
#            broken state counts from zero; all other RED rules fire on the first reading.
#   hosts    OPS-573: mbp2607 and mbp2606 count separately, and a failed probe breaks the row.
#   battery  a falling battery between 15 and 39 % is YELLOW, but never hides a RED rule.
#   partial  a reading with one missing value is RED and breaks the row; mac-health.sh leaves such a value empty.
set -euo pipefail
if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf '%s: bash %s is too old -- set -e does not abort on a failing [[ ]], so this test would FALSELY PASS. Run under bash 5: nix run nixpkgs#bash -- %s\n' \
    "${0##*/}" "$BASH_VERSION" "$0" >&2
  exit 2
fi

root=$(cd "$(dirname "$0")/.." && pwd)
loop="$root/hosts/mbp2607/files/night-levels/night-levels.sh"
mkdir -p "$root/.tmp"
work=$(mktemp -d "$root/.tmp/night-levels-loop-test.XXXXXXXX")
# Cleanup via trash (macOS); on CI without trash the runner is discarded anyway. Never rm -rf.
trap 'trash "$work" >/dev/null 2>&1 || true' EXIT

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

# Stubs. ssh records every call and behaves like an unreachable host; with NL_TEST_READING6 set, only the
# health probe (stdin is mac-health.sh) answers, with that reading.
mkdir -p "$work/bin"
cat >"$work/bin/ssh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$NL_TEST_SSH_LOG"
input=$(cat 2>/dev/null || true)
if [ -n "${NL_TEST_READING6:-}" ] && [ "$input" = "$(cat "$NL_MAC_HEALTH")" ]; then
  echo "$NL_TEST_READING6"
  exit 0
fi
exit 255
STUB
cat >"$work/mac-health.sh" <<'STUB'
#!/usr/bin/env bash
echo "${NL_TEST_READING:-mbp2607 cores=18 data_free_gb=500 mem_free_pct=80 swap_used_mb=0 load=\"2.0 2.0 2.0\" cpu_speed_limit=100 swapouts=0}"
STUB
: >"$work/unguarded.sh"
chmod +x "$work/bin/ssh" "$work/mac-health.sh"

# Runs one cycle of $1 (script path) with NL_RETIRED=$2; leaves results in $case_dir.
# $3 keeps an existing case directory (state of the previous cycle), $4 replaces the healthy mbp2607 reading,
# $5 is the mbp2606 reading (empty: unreachable).
run_cycle() {
  local script=$1 retired=$2
  case_dir=${3:-$(mktemp -d "$work/case.XXXXXX")}
  mkdir -p "$case_dir/home" "$case_dir/lead"
  printf 'mbp2607 GREEN\nmbp2606 RED\n' >"$case_dir/lead/HOST-LEVEL"
  printf '#!/usr/bin/env bash\nprintf "%%s\\n" "$*" >>"%s/hl.log"\n' "$case_dir" >"$case_dir/lead/host-level.sh"
  chmod +x "$case_dir/lead/host-level.sh"
  : >"$case_dir/ssh.log"
  env -i PATH="$work/bin:/usr/bin:/bin:/usr/sbin:/sbin:${NL_TEST_EXTRA_PATH:-}" \
    HOME="$case_dir/home" NL_LEAD_DIR="$case_dir/lead" NL_ONCE=1 \
    NL_MAC_HEALTH="$work/mac-health.sh" NL_UNGUARDED="$work/unguarded.sh" \
    NL_RETIRED="$retired" NL_TEST_SSH_LOG="$case_dir/ssh.log" RED_LOAD=28 \
    NL_TEST_READING="${4:-}" NL_TEST_READING6="${5:-}" \
    bash "$script" >"$case_dir/out.log" 2>&1 || fail "loop exited non-zero: $(cat "$case_dir/out.log")"
}

ssh_calls() { wc -l <"$case_dir/ssh.log" | tr -d ' '; }
heartbeat() { cat "$case_dir/lead/HOST-LEVEL.heartbeat" 2>/dev/null || true; }

# Returns 0 when the cycle behaved as "mbp2606 retired".
retired_ok() {
  [ "$(ssh_calls)" -eq 0 ] || return 1
  ! grep -q WARN "$case_dir/out.log" || return 1
  [[ "$(heartbeat)" == *"mbp2607=GREEN mbp2606=RED"* ]] || return 1
  [ ! -e "$case_dir/hl.log" ] || return 1 # no level change -> host-level.sh not called
}

# 1. retired
run_cycle "$loop" mbp2606
retired_ok || fail "retired: ssh=$(ssh_calls) heartbeat='$(heartbeat)' out='$(cat "$case_dir/out.log")'"
echo "ok retired: 0 ssh calls, no WARN, heartbeat '$(heartbeat)'"

# 2. control: not retired -> real probes (stubbed ssh) and the policy-write WARN
run_cycle "$loop" ""
[ "$(ssh_calls)" -gt 0 ] || fail "control: expected ssh calls to mbp2606, got 0"
grep -q 'WARN policy write to mbp2606 failed' "$case_dir/out.log" || fail "control: expected the policy-write WARN"
[[ "$(heartbeat)" == *"mbp2606=RED"* ]] || fail "control: unreachable mbp2606 must read RED, got '$(heartbeat)'"
echo "ok control: $(ssh_calls) ssh calls, WARN present"

# 3. mutant: the switch disabled must fail the retired expectations
mutant="$work/night-levels-mutant.sh"
sed 's/\*" mbp2606 "\*) retired6=1 ;;/*" mbp2606 "*) retired6=0 ;;/' "$loop" >"$mutant"
! cmp -s "$loop" "$mutant" || fail "mutant: sed did not change the retired switch"
run_cycle "$mutant" mbp2606
if retired_ok; then fail "mutant: retired expectations passed with the switch disabled"; fi
echo "ok mutant: switch disabled -> $(ssh_calls) ssh calls, retired expectations fail as they must"

# 4. swap rule (OPS-573). Every reading is its own process, as after a restart of the loop.
# reading FREE_PCT SWAP_MB [DISK_GB] [LOAD] [CPU_LIMIT] [BATTERY]
reading() {
  printf 'mbp2607 cores=18 data_free_gb=%s mem_free_pct=%s swap_used_mb=%s load="%s 2.0 2.0" cpu_speed_limit=%s %s swapouts=0' \
    "${3:-500}" "$1" "$2" "${4:-2.0}" "${5:-100}" "${6:-batt_pct=100 batt_state=charged}"
}
# expect LEVEL LABEL READING: next reading in $swap_dir (set by fresh)
fresh() {
  swap_dir=$(mktemp -d "$work/swap.XXXXXX")
  swap_state="$swap_dir/home/.local/share/ops-qa/state/swapred-mbp2607"
}
expect() {
  run_cycle "$loop" mbp2606 "$swap_dir" "$3"
  [[ "$(heartbeat)" == *" mbp2607=$1 "* ]] || fail "swap: $2: expected $1, got '$(heartbeat)' $(cat "$case_dir/out.log")"
}
tight=$(reading 36 9000)

fresh
expect YELLOW "first reading" "$tight"
expect RED "second reading in a row" "$tight"
expect RED "third reading in a row" "$tight"
expect GREEN "normal reading" "$(reading 80 9000)"
expect YELLOW "count restarts after a normal reading" "$tight"
trash "$swap_state" 2>/dev/null || mv "$swap_state" "$swap_dir/moved-state"
expect YELLOW "missing state counts from zero" "$tight"
for broken in '' 'x y' $'1\n1' '-1' '99999999999999999999'; do
  printf '%s' "$broken" >"$swap_state"
  expect YELLOW "broken state '$broken' counts from zero" "$tight"
  expect RED "second reading after broken state '$broken'" "$tight"
done
fresh
mkdir -p "$swap_state" # a directory: the count can never be written
expect RED "unwritable state keeps the immediate rule" "$tight"
expect GREEN "unwritable state, normal reading" "$(reading 80 0)"
fresh
low='batt_pct=30 batt_state=discharging'
expect YELLOW "first reading on a low battery" "$(reading 36 9000 500 2.0 100 "$low")"
expect RED "second reading on a low battery" "$(reading 36 9000 500 2.0 100 "$low")"
fresh
expect YELLOW "first reading above the swap limit" "$tight"
expect YELLOW "exactly at the swap limit breaks the row" "$(reading 36 8192)"
expect YELLOW "first reading above the limit again" "$tight"
empty='batt_pct=14 batt_state=discharging'
fresh
expect YELLOW "first reading before the empty battery" "$tight"
expect RED "empty battery with enough memory" "$(reading 80 0 500 2.0 100 "$empty")"
expect YELLOW "that reading broke the row" "$tight"
fresh
expect RED "empty battery with tight swap" "$(reading 36 9000 500 2.0 100 "$empty")"
expect RED "that reading counted as the first in the row" "$tight"
echo "ok swap: RED on the second reading in a row, state problems count from zero"

# One missing value: RED like a failed probe, and the row starts again.
for name in data_free_gb mem_free_pct swap_used_mb load cpu_speed_limit; do
  partial=$(sed -E "s/ $name=(\"[^\"]*\"|[^ ]*)/ $name=/" <<<"$tight")
  [ "$partial" != "$tight" ] || fail "partial: $name not removed from the reading"
  fresh
  expect YELLOW "first reading before $name is missing" "$tight"
  expect RED "$name is missing" "$partial"
  expect YELLOW "missing $name broke the row" "$tight"
  expect RED "second reading after missing $name" "$tight"
done
echo "ok partial: a reading with a missing value is RED and breaks the row"

# mac-health.sh against stubs: all values there, then one source failing at a time leaves exactly its value empty.
health="$root/hosts/mbp2607/files/night-levels/mac-health.sh"
hbin="$work/health-bin"
mkdir -p "$hbin"
cat >"$hbin/stub" <<'STUB'
#!/usr/bin/env bash
name=${0##*/}
last=none
[ $# -gt 0 ] && last=${*: -1}
[ "$name $last" = "${NL_TEST_BROKEN:-}" ] && exit 1
case "$name $last" in
"hostname -s") echo mbp2607 ;;
"sysctl hw.ncpu") echo 18 ;;
"sysctl vm.swapusage") echo 'total = 10240.00M  used = 9000.50M  free = 1239.50M  (encrypted)' ;;
"sysctl vm.loadavg") echo '{ 2.50 3.00 4.00 }' ;;
"df "*) printf 'Filesystem 1024-blocks Used Available Capacity\n/dev/x 2000000000 1000000000 524288000 66%%\n' ;;
"pmset therm") [ -z "${NL_TEST_LIMIT:-}" ] || printf '\tCPU_Speed_Limit \t= %s\n' "$NL_TEST_LIMIT" ;;
"memory_pressure "*) printf 'Swapouts: 42 \nSystem-wide memory free percentage: 36%%\n' ;;
esac
STUB
chmod +x "$hbin/stub"
for tool in hostname sysctl df memory_pressure pmset; do cp "$hbin/stub" "$hbin/$tool"; done
measure() { env -i PATH="$hbin:/usr/bin:/bin${NL_TEST_EXTRA_PATH:+:$NL_TEST_EXTRA_PATH}" NL_TEST_BROKEN="$1" NL_TEST_LIMIT="${NL_TEST_LIMIT:-}" bash "$health" 2>/dev/null; }
good=$(measure "")
for value in data_free_gb=500 mem_free_pct=36 swap_used_mb=9000 'load="2.50 3.00 4.00"' cpu_speed_limit=100 batt_pct=-1 swapouts=42; do
  [[ " $good " == *" $value "* ]] || fail "health: '$value' missing in '$good'"
done
fresh
expect YELLOW "measured reading" "$good"
[[ "$(NL_TEST_LIMIT=80 measure "")" == *" cpu_speed_limit=80 "* ]] || fail "health: a reported CPU limit is lost"
for broken in 'df /System/Volumes/Data|data_free_gb= ' 'memory_pressure none|mem_free_pct= ' \
  'sysctl vm.swapusage|swap_used_mb= ' 'sysctl vm.loadavg|load="" ' 'pmset therm|cpu_speed_limit= '; do
  out=$(measure "${broken%%|*}")
  [[ "$out" == *" ${broken#*|}"* ]] || fail "health: ${broken%%|*} failed, expected '${broken#*|}' in '$out'"
  fresh
  expect RED "${broken%%|*} cannot be read" "$out"
done
echo "ok health: a value that cannot be read stays empty and reads RED"

# expect_both MBP2607_LEVEL MBP2606_LEVEL LABEL MBP2607_READING MBP2606_READING
expect_both() {
  run_cycle "$loop" "" "$swap_dir" "$4" "$5"
  [[ "$(heartbeat)" == *" mbp2607=$1 mbp2606=$2" ]] || fail "hosts: $3: expected $1/$2, got '$(heartbeat)' $(cat "$case_dir/out.log")"
}
normal=$(reading 80 0)
tight6=${tight/mbp2607/mbp2606}
normal6=${normal/mbp2607/mbp2606}
fresh
expect_both YELLOW YELLOW "first reading on both" "$tight" "$tight6"
expect_both RED GREEN "mbp2606 back to normal, mbp2607 second in a row" "$tight" "$normal6"
expect_both GREEN YELLOW "mbp2607 back to normal, mbp2606 first again" "$normal" "$tight6"
expect_both GREEN RED "mbp2606 second in a row" "$normal" "$tight6"
fresh
expect_both YELLOW YELLOW "first reading before the failed probes" "$tight" "$tight6"
expect_both RED RED "both probes fail" "no reading" ""
expect_both YELLOW YELLOW "a failed probe breaks the row" "$tight" "$tight6"
expect_both RED RED "second reading after the failed probes" "$tight" "$tight6"
echo "ok hosts: separate counts, a failed probe breaks the row"

for immediate in "$(reading 24 0)" "$(reading 80 0 49)" "$(reading 80 0 500 136.0)" "$(reading 80 0 500 2.0 99)" \
  "$(reading 24 0 500 2.0 100 "$low")" "$(reading 80 0 49 2.0 100 "$low")" \
  "$(reading 80 0 500 136.0 100 "$low")" "$(reading 80 0 500 2.0 99 "$low")" \
  "$(reading 80 0 500 2.0 100 'batt_pct=14 batt_state=discharging')" 'no reading'; do
  fresh
  expect RED "immediate rule: $immediate" "$immediate"
done
fresh
expect YELLOW "low battery alone" "$(reading 80 0 500 2.0 100 "$low")"
echo "ok swap: free memory, disk, load, throttling, battery and a failed reading are RED at once, also on a low battery"

echo "night-levels loop test: PASS"
