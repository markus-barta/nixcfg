#!/usr/bin/env bash
# STICH-2: hosts/csb1/stichfest-update.sh with stubs for docker, docker-compose, curl and sleep.
# The stubs keep the local tags, the container's image and the registry's image as files.
set -euo pipefail

# Guard: macOS ships bash 3.2, where `set -e` does NOT abort on a failing bare `[[ ]]`.
if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf '%s: bash %s is too old, this test would FALSELY PASS. Run under bash 5.\n' "${0##*/}" "$BASH_VERSION" >&2
  exit 2
fi

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
update="${repo}/hosts/csb1/stichfest-update.sh"
work="$(mktemp -d)"
# Never rm -rf (kernel rule): trash it; a runner without trash drops its temp folder with the job.
trap '{ trash-put "$work" || trash "$work"; } >/dev/null 2>&1 || true' EXIT

fail() {
  printf 'FAIL [%s]: %s\n--- output\n%s\n--- calls\n%s\n' "$scenario" "$1" "$output" "$(cat "$FAKE/log")" >&2
  exit 1
}
sha() { printf 'sha256:%064d' "$1"; }
A="$(sha 1)" B="$(sha 2)" C="$(sha 3)"
image=ghcr.io/example/stichfest:live

export LOCK="${work}/compose.lock" ACTIVE="${work}/active.yml"
export WORK="$work"
mkdir "${work}/bin" "${work}/project dir"
touch "${work}/generation-a.yml" "${work}/generation-b.yml" "${work}/switch.lock"
echo not-a-secret >"${work}/password"

cat >"${work}/bin/docker" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
[[ "$1" == login ]] || echo "docker $*" >>"$FAKE/log"
file() { echo "$FAKE/tag-${1##*:}"; }
case "$*" in
"login ghcr.io --username "*" --password-stdin") cat >/dev/null ;;
"image ls --quiet --no-trunc "*) [[ ! -e "$(file "$5")" ]] || cat "$(file "$5")" ;;
'ps --all --quiet --no-trunc --filter name=^stichfest$') [[ ! -e "$FAKE/container" ]] || echo cafe ;;
"container inspect --format {{.Image}} cafe") cat "$FAKE/container" ;;
"tag sha256:"*)
  ! flock -n "$LOCK" true || { echo "tag without the compose lock" >>"$FAKE/violation"; }
  echo "$2" >"$(file "$3")"
  ;;
*) echo "unexpected: docker $*" >>"$FAKE/violation"; exit 97 ;;
esac
STUB
cat >"${work}/bin/docker-compose" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
echo "compose $*" >>"$FAKE/log"
! flock -n "$LOCK" true || echo "compose without the compose lock" >>"$FAKE/violation"
[[ "$1 $2 $3 $5 $6" == "-p csb1 -f --project-directory $WORK/project dir" ]] || echo "arguments: $*" >>"$FAKE/violation"
[[ "$4" == "$(readlink -e "$ACTIVE")" ]] || echo "not the active compose file: $4" >>"$FAKE/violation"
shift 6
case "$*" in
"pull --quiet stichfest")
  [[ ! -e "$FAKE/pull-fails" ]] || exit 18
  cat "$FAKE/registry" >"$FAKE/tag-live"
  [[ ! -e "$FAKE/switch-in-pull" ]] || cp "$FAKE/held" "$FAKE/locks"
  [[ ! -e "$FAKE/generation-in-pull" ]] || ln -sfn "$WORK/generation-b.yml" "$ACTIVE"
  ;;
"up -d --no-deps --pull never stichfest")
  [[ ! -e "$FAKE/up-fails-for" ]] || ! grep -qxFf "$FAKE/up-fails-for" "$FAKE/tag-live" || exit 1
  [[ -e "$FAKE/container" ]] && cmp -s "$FAKE/tag-live" "$FAKE/container" || echo "recreated $(cat "$FAKE/tag-live")" >>"$FAKE/log"
  cp "$FAKE/tag-live" "$FAKE/container"
  ;;
*) echo "unexpected: compose $*" >>"$FAKE/violation"; exit 97 ;;
esac
STUB
cat >"${work}/bin/curl" <<'STUB'
#!/usr/bin/env bash
echo curl >>"$FAKE/health"
[[ "${!#}" == http://127.0.0.1:8786/health ]] || echo "wrong address: $*" >>"$FAKE/violation"
# `flaky`: every third answer is missing, as from a container that starts, answers and dies.
if [[ -e "$FAKE/flaky" ]] && (($(wc -l <"$FAKE/health") % 3 == 0)); then exit 7; fi
if [[ -e "$FAKE/dead" ]] && grep -qxFf "$FAKE/dead" "$FAKE/container"; then exit 7; fi
echo ok
STUB
cat >"${work}/bin/sleep" <<'STUB'
#!/usr/bin/env bash
[[ ! -e "$FAKE/stop-in-health" ]] || { rm "$FAKE/stop-in-health"; kill -TERM "$PPID"; }
exec "$REAL_SLEEP" 0.05
STUB
REAL_SLEEP="$(command -v sleep)"
export REAL_SLEEP
chmod +x "${work}"/bin/*
export PATH="${work}/bin:${PATH}"
export STICHFEST_SWITCH_LOCK="${work}/switch.lock" STICHFEST_HEALTH_SECONDS=3

begun=0
# begin NAME [CONTAINER] [REGISTRY]: a host on which CONTAINER runs and the registry offers REGISTRY
begin() {
  scenario="$1" output=""
  begun=$((begun + 1))
  export FAKE="${work}/${begun}" STATE_DIRECTORY="${work}/${begun}/state" STICHFEST_LOCK_TABLE="${work}/${begun}/locks"
  mkdir -p "$STATE_DIRECTORY"
  ln -sfn "${work}/generation-a.yml" "$ACTIVE"
  : >"$FAKE/log"
  : >"$FAKE/locks"
  python3 - "$STICHFEST_SWITCH_LOCK" >"$FAKE/held" <<'PY'
import os, sys
st = os.stat(sys.argv[1])
print(f"1: FLOCK  ADVISORY  WRITE 4242 {os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino} 0 EOF")
PY
  if [[ -n "${2:-}" ]]; then
    echo "$2" | tee "$FAKE/container" >"$FAKE/tag-live"
  fi
  echo "${3:-$A}" >"$FAKE/registry"
}
# run EXPECTED_STATUS
run() {
  local status=0
  : >"$FAKE/log"
  : >"$FAKE/health"
  output="$(bash "$update" "$ACTIVE" "$LOCK" csb1 "${work}/project dir" "$image" "${work}/password" 2>&1)" || status=$?
  [[ ! -e "$FAKE/violation" ]] || fail "$(cat "$FAKE/violation")"
  [[ "$status" == "$1" ]] || fail "status $status instead of $1"
}
is() { # is FILE VALUE: a tag, the container or a state file; an empty value means "does not exist"
  local file="$FAKE/$1" now=""
  case "$1" in checking | rejected) file="${STATE_DIRECTORY}/$1" ;; esac
  [[ ! -e "$file" ]] || now="$(cat "$file")"
  [[ "$now" == "$2" ]] || fail "$1 is '$now' instead of '$2'"
}
says() { [[ "$output" == *"$1"* ]] || fail "does not say: $1"; }
recreated() { [[ "$(grep -c '^recreated' "$FAKE/log" || true)" == "$1" ]] || fail "not recreated $1 times"; }
pulled() { grep -q ' pull ' "$FAKE/log"; }

begin "nothing new" "$A" "$A"
run 0
is container "$A"
is tag-rollback ""
recreated 0
[[ ! -s "$FAKE/health" ]] || fail "a health check without a new image"

begin "new image works" "$A" "$B"
run 0
is container "$B"
is tag-live "$B"
is tag-rollback "$A"
is checking ""
is rejected ""
recreated 1
says "$B is live"

begin "new image does not answer" "$A" "$B"
echo "$B" >"$FAKE/dead"
run 1
is container "$A"
is tag-live "$A"
is tag-rollback "$A"
is rejected "$B"
is checking ""
recreated 2
says "$A is back and answers"
scenario="rejected image seen again"
for _ in 1 2; do
  run 0
  is container "$A"
  is tag-live "$A" # a converge of the whole stack must not find the rejected image here
  is rejected "$B"
  recreated 0
  says "was rejected before"
done
scenario="a different image after a rejected one"
echo "$C" >"$FAKE/registry"
run 0
is container "$C"
is tag-rollback "$A"
is rejected ""

begin "the author goes back after a rejected image" "$A" "$B"
echo "$B" >"$FAKE/dead"
run 1
echo "$A" >"$FAKE/registry"
run 0
is container "$A"
is rejected ""
recreated 0

begin "new image answers only now and then" "$A" "$B"
touch "$FAKE/flaky"
run 1
is container "$A"
is rejected "$B"
says "does not answer either"

begin "new image does not even start" "$A" "$B"
echo "$B" >"$FAKE/up-fails-for"
run 1
is container "$A"
is tag-live "$A"
is rejected "$B"

begin "going back fails, the next run repeats it" "$A" "$B"
echo "$B" >"$FAKE/dead"
echo "$A" >"$FAKE/up-fails-for"
run 1
is container "$B"
is rejected "$B"
is tag-live "$A"
rm "$FAKE/up-fails-for"
run 0
is container "$A"

begin "first run" "" "$A"
run 0
is container "$A"
is tag-live "$A"
is tag-rollback ""

begin "first run, image does not answer" "" "$A"
echo "$A" >"$FAKE/dead"
run 1
says "no earlier image"
is rejected "$A"
run 0
recreated 0
echo "$B" >"$FAKE/registry"
run 0
is container "$B"
is tag-rollback "" # never the rejected one

begin "a switch is running" "$A" "$B"
cp "$FAKE/held" "$FAKE/locks"
run 0
says "a switch is running"
[[ ! -s "$FAKE/log" ]] || fail "touched docker during a switch"

begin "a switch starts during the pull" "$A" "$B"
touch "$FAKE/switch-in-pull"
run 0
says "a switch is running"
pulled || fail "never pulled"
is container "$A"
is tag-live "$A" # what the reconcile of that switch finds
recreated 0
rm "$FAKE/switch-in-pull"
: >"$FAKE/locks"
run 0
is container "$B"

begin "a newer generation becomes active during the pull" "$A" "$B"
touch "$FAKE/generation-in-pull"
run 0
says "a newer compose generation"
is container "$A"
is tag-live "$A"
recreated 0

begin "the pull fails" "$A" "$B"
touch "$FAKE/pull-fails"
run 18
is container "$A"
is tag-live "$A"
is rejected ""

begin "stopped during the health check" "$A" "$B"
touch "$FAKE/stop-in-health"
run 0
says "stopped, next time"
is container "$B"
is checking "$B"
is tag-live "$A"
echo "$B" >"$FAKE/dead"
run 1
is container "$A"
is rejected "$B"
is checking ""

# The kernel's own table; the updater must see the lock and must not take it.
if [[ -r /proc/locks ]]; then
  begin "the switch's lock is really held" "$A" "$B"
  unset STICHFEST_LOCK_TABLE
  exec 8<"$STICHFEST_SWITCH_LOCK"
  flock -n 8
  run 0
  says "a switch is running"
  exec 8<&-
  run 0
  is container "$B"
fi

echo "T150 Stichfest updater OK"
