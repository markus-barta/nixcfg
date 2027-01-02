#!/usr/bin/env bash
# Offline regressions. All PR decisions are dry runs. Other ticks have only
# test state, stubbed health responses, and local file-writing hooks.
set -euo pipefail
dir=$(mktemp -d)
trap 'rm -rf -- "$dir"' EXIT
driver=$(cd "$(dirname "$0")/.." && pwd)/jd-driver
export JD_GH=$dir/gh JD_STATE_DIR=$dir/state JD_DONE_DIR=$dir JD_CYCLE=test JD_LANES=demo
export PATH="$dir:$PATH" FIXTURE=$dir
unset JD_WORKER_HOOK JD_REVIEW_GATE JD_JOEDESK_REQUIRED_CHECKS JD_JOEDESK_ALLOWED_SKIPS
unset JD_REPLAY_NOTES JD_REPLAY_TIME JD_NOTIFY_HOOK JD_NEXT_CYCLE_HOOK JD_SWITCH_HOOK
mkdir "$JD_STATE_DIR"
file=$JD_STATE_DIR/state.json
cat >"$JD_GH" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
case "$1 $2" in
    "api repos/markus-barta/joedesk/git/ref/heads/main")
        jq -n --arg sha "${FIXTURE_MAIN:-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb}" '{object:{sha:$sha}}' ;;
    "api repos/markus-barta/nixcfg/git/ref/heads/main") echo '{"object":{"sha":"cccccccccccccccccccccccccccccccccccccccc"}}' ;;
    "api --paginate") cat "$FIXTURE/open" ;;
    "api repos/markus-barta/joedesk/actions/workflows/ci.yml/runs?"*) cat "$FIXTURE/runs" ;;
    "pr list") cat "$FIXTURE/list" ;;
    "pr view")
        if [[ $3 == 220 ]]; then cat "$FIXTURE/release"; else cat "$FIXTURE/view"; fi ;;
    *) touch "$FIXTURE/unexpected"; exit 90 ;;
esac
STUB
cat >"$dir/curl" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
echo called >> "$FIXTURE/requests"
cat "$FIXTURE/response"
STUB
chmod +x "$dir/gh" "$dir/curl"
expect() {
  local rc=$1 needle=$2 status=0
  shift 2
  "$driver" --once "$@" >"$dir/result" 2>&1 || status=$?
  if [[ $status != "$rc" ]] || ! grep -Fq -- "$needle" "$dir/result"; then
    cat "$dir/result" >&2
    echo "Expected $rc / $needle, got $status" >&2
    exit 1
  fi
  [[ ! -e $dir/unexpected ]]
}
echo '[]' >"$dir/list"
expect 0 'waiting for work/joed-test-demo' --dry-run
touch "$dir/test-demo.done"
expect 0 'finished without a PR' --dry-run
: >"$dir/list"
expect 75 'retry later' --dry-run
rm "$dir/list"
expect 75 'retry later' --dry-run
cat >"$dir/green" <<'JSON'
{"state":"OPEN","number":17,"url":"https://example.invalid/17","isCrossRepository":false,
"baseRefName":"main","headRefName":"work/joed-test-demo","headRefOid":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
"baseRefOid":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","isDraft":false,"mergeable":"MERGEABLE","mergeStateStatus":"CLEAN",
"statusCheckRollup":[{"status":"COMPLETED","name":"package","conclusion":"SUCCESS"},
{"status":"COMPLETED","name":"docker","conclusion":"SUCCESS"},
{"status":"COMPLETED","name":"browser","conclusion":"SUCCESS"},
{"status":"COMPLETED","name":"release-set","conclusion":"SUCCESS"}]}
JSON
jq '[.]' "$dir/green" >"$dir/list"
cp "$dir/green" "$dir/view"
expect 0 'review gate none' --dry-run
JD_REVIEW_GATE=invalid expect 1 'JD-STOP: JD_REVIEW_GATE' --dry-run
JD_REVIEW_GATE=codex expect 0 'review gate codex' --dry-run
JD_REVIEW_GATE=claude expect 0 'review gate claude' --dry-run
[[ ! -d $JD_STATE_DIR/reviews ]]
jq '.statusCheckRollup[2].conclusion="SKIPPED"' "$dir/green" >"$dir/view"
expect 1 'non-closure CI failure' --dry-run
JD_JOEDESK_ALLOWED_SKIPS='["browse"]' expect 1 'non-closure CI failure' --dry-run
JD_JOEDESK_ALLOWED_SKIPS='["browser"]' expect 0 'review gate none' --dry-run
jq '.statusCheckRollup[2].conclusion="NEUTRAL"' "$dir/green" >"$dir/view"
JD_JOEDESK_ALLOWED_SKIPS='["browser"]' expect 1 'non-closure CI failure' --dry-run
jq '.statusCheckRollup[2].name="replacement"' "$dir/green" >"$dir/view"
expect 0 pending --dry-run
JD_JOEDESK_REQUIRED_CHECKS='["replacement","package"]' expect 0 'review gate none' --dry-run
JD_JOEDESK_REQUIRED_CHECKS='[]' expect 1 'invalid required' --dry-run
jq '.mergeable="CONFLICTING"' "$dir/green" >"$dir/view"
expect 1 'JD-STOP: merge conflict' --dry-run
jq '.mergeStateStatus="BEHIND" | .statusCheckRollup=[]' "$dir/green" >"$dir/view"
expect 0 'would inspect' --dry-run
jq '.mergeable="UNKNOWN"' "$dir/green" >"$dir/view"
expect 0 'waiting for GitHub' --dry-run
echo rc=42 >"$dir/test-demo.done"
expect 1 'did not report success' --dry-run
rm "$dir/test-demo.done"
jq '.statusCheckRollup=[]' "$dir/green" >"$dir/view"
expect 0 pending --dry-run
jq 'del(.statusCheckRollup[3])' "$dir/green" >"$dir/view"
expect 0 pending --dry-run
jq '.statusCheckRollup[2].status="IN_PROGRESS"' "$dir/green" >"$dir/view"
expect 0 pending --dry-run
jq '.statusCheckRollup[2].conclusion="FAILURE"' "$dir/green" >"$dir/view"
expect 1 'JD-STOP: non-closure CI failure' --dry-run
jq '.statusCheckRollup[0].conclusion="FAILURE"' "$dir/green" >"$dir/view"
expect 0 'would inspect' --dry-run
jq '.statusCheckRollup[0].conclusion="FAILURE" | .statusCheckRollup[3].conclusion="SKIPPED"' "$dir/green" >"$dir/view"
expect 0 'would inspect' --dry-run
# Release requires the latest roster merge, no pending lane (registered
# or extra), a complete inventory and the right green main run.
jq '.state="MERGED"|.mergeCommit.oid=.baseRefOid' "$dir/green" >"$dir/view"
JD_LANES='demo missing' expect 0 'waiting for cycle' --dry-run
: >"$dir/open"
expect 75 'retry later' --dry-run
echo '[[{"number":18,"head":{"ref":"work/joed-test-extra"}}]]' >"$dir/open"
expect 1 'unaccounted open worker' --dry-run
echo '[[]]' >"$dir/open"
jq '{total_count:1,workflow_runs:[{head_sha:.baseRefOid,path:".github/workflows/ci.yml",
  event:"push",head_branch:"main",id:12,run_number:10,run_attempt:1,status:"in_progress"}]}' "$dir/view" >"$dir/runs"
expect 75 'main CI pending' --dry-run
sed -i 's/"in_progress"/"completed", "conclusion":"success"/' "$dir/runs"
expect 0 'would build jd-release' --dry-run
jq '.state="MERGED"|.mergeCommit.oid=.headRefOid' "$dir/green" >"$dir/view"
expect 1 'not the latest worker merge' --dry-run
[[ ! -e $file && ! -e $JD_STATE_DIR/lock ]]
jq '{phase:"release",cycle:"test",number:"17",head:.headRefOid,branch:.headRefName,base:.baseRefOid}' "$dir/green" >"$file"
cp "$file" "$dir/before"
: >"$dir/view"
expect 75 'retry later'
cmp "$dir/before" "$file"
jq '.headRefOid=.baseRefOid' "$dir/green" >"$dir/view"
expect 1 'JD-STOP: release PR #17 changed head' --dry-run
cmp "$dir/before" "$file"
(
  flock -n 8
  expect 1 'another driver owns'
) 8>"$JD_STATE_DIR/lock"
# Observe already merged historical PRs through local fixtures. Neither
# approval nor merge is requested by these transitions.
joe=${JD_JOEDESK_DIR:-/workspace/joedesk}
nix=${JD_NIXCFG_DIR:-/workspace/nixcfg}
for kind in release pin; do
  if [[ $kind == release ]]; then
    repo=$joe number=215 revision=269c18f8
  else
    repo=$nix number=1603 revision=e2df6c33
  fi
  sha=$(git -C "$repo" rev-parse "$revision")
  read -r base head <<<"$(git -C "$repo" show -s --format=%P "$sha")"
  branch="work/joed-r58-$kind"
  jq --arg phase "$kind" --arg number "$number" --arg base "$base" --arg head "$head" --arg branch "$branch" \
    '. + {phase:$phase,number:$number,base:$base,head:$head,branch:$branch}' "$file" >"$dir/new"
  mv "$dir/new" "$file"
  jq --argjson number "$number" --arg head "$head" --arg sha "$sha" --arg branch "$branch" \
    '. + {number:$number,headRefOid:$head,headRefName:$branch,state:"MERGED",mergeCommit:{oid:$sha}}' "$dir/green" >"$dir/view"
  if [[ $kind == release ]]; then expect 0 '-> pin-build'; else expect 0 '-> switch'; fi
done
expect 0 'dry run' --dry-run
[[ ! -e $dir/requests ]]
JD_SWITCH_HOOK='exit 31' expect 31 'JD-STOP: switch hook failed'
jq -e '.phase=="switch"' "$file" >/dev/null
expect 0 'switch needed'
echo '{"version":"previous"}' >"$dir/response"
expect 0 'waiting for healthz'
[[ ! -f $JD_STATE_DIR/live.json ]]
echo '{"version":"261213220421.0.0"}' >"$dir/response"
expect 0 '-> notify'
JD_NOTIFY_HOOK='exit 32' expect 32 'JD-STOP: notification hook failed'
jq -e '.phase=="notify"' "$file" >/dev/null
jq -e '.version=="261213220421.0.0" and (.source | startswith("269c18f8"))' "$JD_STATE_DIR/live.json" >/dev/null
# shellcheck disable=SC2016
export JD_NOTIFY_HOOK='echo "$JD_VERSION" >> "$FIXTURE/notifications"'
expect 0 '-> next'
JD_NEXT_CYCLE_HOOK='echo test2; exit 33' expect 33 'JD-STOP: next-cycle hook failed'
jq -e '.phase=="next"' "$file" >/dev/null
export JD_NEXT_CYCLE_HOOK='echo test2'
expect 0 '-> workers'
[[ $(<"$dir/notifications") == 261213220421.0.0 ]]
jq -e '.phase=="workers" and .cycle=="test2"' "$file" >/dev/null
echo '[]' >"$dir/list"
export JD_WORKER_HOOK='exit 34'
expect 0 'would launch workers for test2' --dry-run
expect 34 'JD-STOP: worker launch failed'
jq -e '.phase=="workers" and .workersStarted==null' "$file" >/dev/null
[[ ! -e $dir/test2-demo.done ]]
# shellcheck disable=SC2016
export JD_WORKER_HOOK='echo "$JD_CYCLE $JD_LANES $JD_DONE_DIR" >> "$FIXTURE/launches"'
expect 0 'waiting for work/joed-test2-demo'
expect 0 'waiting for work/joed-test2-demo'
[[ $(<"$dir/launches") == "test2 demo $dir" ]]
jq -e '.workersStarted==true' "$file" >/dev/null

# Simulate a child builder that prints an apparently valid PR URL before
# failing. Its output must never become a successful transition.
mkdir "$dir/bin"
cp "$driver" "$dir/bin/jd-driver"
ln -s "$(dirname "$driver")/lib" "$dir/bin/lib"
driver=$dir/bin/jd-driver
cat >"$dir/bin/jd-pin" <<'STUB'
#!/usr/bin/env bash
echo 'https://github.com/markus-barta/nixcfg/pull/42'
exit 38
STUB
chmod +x "$dir/bin/jd-pin"
jq '{cycle:"test",phase:"pin-build",source:.baseRefOid,version:"261214071025.0.0"}' "$dir/green" >"$file"
cp "$file" "$dir/before"
expect 38 'JD-STOP:'
cmp "$dir/before" "$file"
[[ ! -e $dir/test-demo.done && ! -e $dir/test2-demo.done ]]

# Reconcile a completed worker from immutable historical Git objects.
# Only a successful push on the exact merge may invoke the local builder.
unset JD_WORKER_HOOK
export FIXTURE_MAIN
FIXTURE_MAIN=$(git -C "$joe" rev-parse 802a493d)
jq --arg sha "$FIXTURE_MAIN" --arg head "$(git -C "$joe" rev-parse '802a493d^2')" \
  '.state="MERGED"|.mergeCommit.oid=$sha|.headRefOid=$head' "$dir/green" >"$dir/view"
jq '[.]' "$dir/view" >"$dir/list"
jq --arg sha "$FIXTURE_MAIN" --arg head "$(git -C "$joe" rev-parse c64a6eb4)" \
  '.number=220|.headRefName="work/joed-r59-release"|.baseRefOid=$sha|.headRefOid=$head' "$dir/green" >"$dir/release"
cat >"$dir/bin/jd-release" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
echo "$JD_EXPECT_BASE" >>"$FIXTURE/built"
echo 'https://github.com/markus-barta/joedesk/pull/220'
STUB
chmod +x "$dir/bin/jd-release"
echo '{"cycle":"test","phase":"workers"}' >"$file"
expect 75 'no confirmed main'
[[ ! -e $dir/built ]]
jq --arg sha "$FIXTURE_MAIN" '.workflow_runs[0].head_sha=$sha' "$dir/runs" >"$dir/current"
mv "$dir/current" "$dir/runs"
expect 0 '-> release'
[[ $(<"$dir/built") == "$FIXTURE_MAIN" ]]
jq -e --arg sha "$FIXTURE_MAIN" '.phase=="release" and .base==$sha and .number=="220"' "$file" >/dev/null
echo 'Driver regressions passed.'
