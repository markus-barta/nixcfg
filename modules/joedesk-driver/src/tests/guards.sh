#!/usr/bin/env bash
# Test fail-closed paths on historical commits. No real GitHub or Nix access.
set -euo pipefail
bin=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
export JD_GH=$tmp/gh FIXTURE=$tmp
export JD_JOEDESK_DIR=${JD_JOEDESK_DIR:-/workspace/joedesk}
unset JD_EXPECT_BASE JD_EXPECT_SOURCE JD_REPLAY_NOTES JD_REPLAY_TIME
cat >"$JD_GH" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
case "$1 $2" in
    "api repos/markus-barta/joedesk/git/ref/heads/main") jq -n --arg sha "$MAIN" '{object:{sha:$sha}}' ;;
    "pr list") jq '[.]' "$FIXTURE/view" ;;
    "pr view") cat "$FIXTURE/view" ;;
    "pr diff") cat "$FIXTURE/files" ;;
    "api repos/markus-barta/joedesk/actions/workflows/ci.yml/runs?branch=main&event=push&head_sha=$MAIN&per_page=100")
        cat "$FIXTURE/runs" ;;
    "run download")
        [[ $3 == 42 && $4 == -R && $5 == markus-barta/joedesk && $6 == -n && $7 == joedesk-release-set ]]
        touch "$FIXTURE/download"
        destination=${!#}
        mkdir -p "$destination"
        if [[ -f $FIXTURE/set.json ]]; then
            cp "$FIXTURE/set.json" "$destination/release-set.json"
            cd "$destination"
            sha256sum release-set.json >release-set.json.sha256
            exit 0
        fi
        echo '{}' >"$destination/release-set.json"
        echo 'wrong  release-set.json' >"$destination/release-set.json.sha256" ;;
    *) touch "$FIXTURE/unexpected"; exit 91 ;;
esac
STUB
chmod +x "$JD_GH"
expect_stop() {
  local reason=$1
  shift
  if "$@" >"$tmp/output" 2>&1 || ! grep -Fq "JD-STOP: $reason" "$tmp/output"; then
    cat "$tmp/output" >&2
    exit 1
  fi
}
MAIN=$(git -C "$JD_JOEDESK_DIR" rev-parse 802a493d)
export MAIN
head=$(git -C "$JD_JOEDESK_DIR" rev-parse c64a6eb4)
jq -n --arg base "$MAIN" --arg head "$head" \
  '{number:220,url:"https://github.com/markus-barta/joedesk/pull/220",state:"OPEN",
      baseRefName:"main",baseRefOid:$base,headRefName:"work/joed-r59-release",headRefOid:$head,
      isCrossRepository:false,isDraft:false,statusCheckRollup:[]}' >"$tmp/view"
git -C "$JD_JOEDESK_DIR" diff --name-only "$MAIN" "$head" >"$tmp/files"
[[ $("$bin/jd-release" --dry-run) == https://github.com/markus-barta/joedesk/pull/220 ]]
echo unexpected-file >>"$tmp/files"
expect_stop 'unexpected files' "$bin/jd-release" --dry-run
expect_stop '#220 must be open, ready and green' "$bin/jd-integrate" --dry-run --base 269c18f8 220
MAIN=$(git -C "$JD_JOEDESK_DIR" rev-parse c239d26f)
jq -n --arg sha "$MAIN" '
    {head_sha:$sha,path:".github/workflows/ci.yml",event:"push",head_branch:"main",
       id:42,run_number:80,run_attempt:1,status:"completed",conclusion:"success"} as $row |
    {total_count:6,workflow_runs:[
       ($row+{id:56,event:"schedule",run_number:99}),($row+{id:55,path:".github/workflows/other.yml"}),
       ($row+{id:54,head_sha:"other"}),($row+{id:53,head_branch:"topic"}),
       $row,($row+{run_attempt:2,status:"in_progress",conclusion:null})]}' >"$tmp/runs"
main_test() {
  local rc=$1 needle=$2 status=0
  bash -c 'source "$1/lib/common.sh"; main_ci "$MAIN"' _ "$bin" >"$tmp/log" 2>&1 || status=$?
  if [[ $status != "$rc" ]] || ! grep -Fq "$needle" "$tmp/log"; then
    cat "$tmp/log" >&2
    exit 1
  fi
}
main_test 75 'pending'
mv "$tmp/runs" "$tmp/original"
: >"$tmp/runs"
main_test 75 'retry later'
jq '.workflow_runs|=.[0:4] | .total_count=4' "$tmp/original" >"$tmp/runs"
main_test 75 'no confirmed'
jq '.workflow_runs[-1] += {status:"completed",conclusion:"failure"}' "$tmp/original" >"$tmp/runs"
main_test 1 'JD-STOP: main CI failed'
[[ ! -e $tmp/download ]]
jq '.workflow_runs[-1] += {status:"completed",conclusion:"success"}' "$tmp/original" >"$tmp/runs"
main_test 0 'run 42 attempt 2'
expect_stop 'release-set SHA256 mismatch' "$bin/jd-pin" --dry-run --base e2df6c33 261214071025.0.0
# A valid checksum and matching source are insufficient if the artifact
# came from the previous attempt of the selected run.
jq '.validation_run.id="42" | .validation_run.url="https://github.com/markus-barta/joedesk/actions/runs/42"' \
  "$bin/../r59-release-set/release-set.json" >"$tmp/set.json"
expect_stop 'unexpected release evidence or CI identity' "$bin/jd-pin" --dry-run --base e2df6c33 261214071025.0.0
[[ -f $tmp/download && ! -e $tmp/unexpected ]]
# Local test workers are all reaped. Their original failure status survives.
rc=0
bash -c 'source "$1/lib/common.sh"
    scratch=$FIXTURE
    check bash -c "exit 37" & first=$!
    sleep 0.1 && touch "$FIXTURE/second" & second=$!
    wait_checks "$first" "$second"
    touch "$FIXTURE/bad.done"' _ "$bin" >"$tmp/log" 2>&1 || rc=$?
[[ $rc == 37 && -f $tmp/second && ! -e $tmp/bad.done ]] || {
  cat "$tmp/log" >&2
  exit 1
}
echo 'Builder guard regressions passed.'
