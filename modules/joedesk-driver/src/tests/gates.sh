#!/usr/bin/env bash
# Full ticks with a local recorder in place of gh. No network or Git mutations.
set -euo pipefail
dir=$(mktemp -d)
trap 'rm -rf -- "$dir"' EXIT
driver=$(cd "$(dirname "$0")/.." && pwd)/jd-driver
export JD_GH=$dir/gh JD_STATE_DIR=$dir/state JD_DONE_DIR=$dir JD_CYCLE=test JD_LANES='waiting demo'
export FIXTURE=$dir
unset JD_REVIEW_GATE JD_WORKER_HOOK JD_NEXT_CYCLE_HOOK JD_NOTIFY_HOOK JD_SWITCH_HOOK
unset JD_JOEDESK_REQUIRED_CHECKS JD_JOEDESK_ALLOWED_SKIPS JD_NIXCFG_REQUIRED_CHECKS JD_NIXCFG_ALLOWED_SKIPS
unset JD_REPLAY_NOTES JD_REPLAY_TIME
mkdir "$JD_STATE_DIR"
file=$JD_STATE_DIR/state.json
joe=${JD_JOEDESK_DIR:-/workspace/joedesk}
nix=${JD_NIXCFG_DIR:-/workspace/nixcfg}
base=$(git -C "$joe" rev-parse 802a493d)
head=$(git -C "$joe" rev-parse c64a6eb4)
pin_base=$(git -C "$nix" rev-parse e2df6c33)
previous=$(git -C "$nix" rev-parse "$pin_base^2")
export REAL_GIT
REAL_GIT=$(command -v git)
export PATH="$dir:$PATH"
cat >"$dir/git" <<'STUB'
#!/usr/bin/env bash
case "$1 ${3:-}" in
    '-C cat-file'|'-C merge-base'|'-C log'|'-C rev-parse'|'-C show'|'-C diff') exec "$REAL_GIT" "$@" ;;
    *) touch "$FIXTURE/unexpected"; exit 91 ;;
esac
STUB
cat >"$JD_GH" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
cd "$FIXTURE"
case "$1 $2" in
    "api repos/"*/git/ref/heads/main) jq '{object:{sha:.baseRefOid}}' view ;;
    "api repos/"*/commits/*/check-runs\?*)
        if [[ -f timeout ]]; then exit 124; fi
        if [[ -f blank ]]; then exit 0; fi
        jq --arg slug "${SLUG:-github-actions}" --arg sha "${OTHER_SHA:-}" '
            .headRefOid as $head | {total_count:(.statusCheckRollup|length),
            check_runs:[.statusCheckRollup[]|{head_sha:(if $sha=="" then $head else $sha end),
              app:{slug:$slug},status:"completed",name,details_url:.detailsUrl,
              conclusion:(.conclusion|ascii_downcase)}]}' view ;;
    "pr list") jq '[.]' view ;;
    "pr view")
        if [[ $3 == 1603 ]]; then cat previous
        elif [[ -e changed && -e read ]]; then cat changed
        else touch read; cat view; fi ;;
    "pr diff") echo 'diff --git a/file b/file' ;;
    "pr merge") echo "$GH_REPO $*" >>requests ;;
    *) touch unexpected; exit 92 ;;
esac
STUB
cat >"$dir/codex" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
cd "$FIXTURE"
[[ $* == 'exec -m gpt-6.3-astra -c model_reasoning_effort="xhigh" -c service_tier="fast" '* ]]
grep -q 'diff --git' || exit 98
echo called >>codex-calls
for ((i=0;i<200;i++)); do
    if [[ -e verdict ]]; then cat verdict; exit "${MODEL_RC:-0}"; fi
    sleep 0.05
done
exit 124
STUB
cat >"$dir/claude" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
[[ $* == '-p --model claude-opus-5 --effort xhigh '* ]]
echo called >>"$FIXTURE/claude-calls"
cat "$FIXTURE/claude-result"
STUB
chmod +x "$JD_GH" "$dir/git" "$dir/codex" "$dir/claude"

tick() {
  local expected=$1 message=$2 rc=0
  rm -f "$dir/read" "$dir/requests"
  "$driver" --once >"$dir/output" 2>&1 || rc=$?
  if [[ $expected != "$rc" || -e $dir/unexpected ]] || ! grep -Fq "$message" "$dir/output"; then
    cat "$dir/output" >&2
    echo "Expected $expected / $message, got $rc" >&2
    exit 1
  fi
  if [[ $message != 'merge requested' && -e $dir/requests ]]; then
    echo "Unexpected merge" >&2
    exit 1
  fi
}
await_file() {
  local i
  for ((i = 0; i < 200; i++)); do
    if [[ -s $1 ]]; then return 0; fi
    sleep 0.05
  done
  echo "Missing file $1" >&2
  exit 1
}
jq -n --arg head "$head" --arg base "$base" '
   {number:17,url:"https://example.invalid/17",state:"OPEN",headRefName:"work/joed-test-demo",
    isCrossRepository:false,isDraft:false,baseRefName:"main",baseRefOid:$base,headRefOid:$head,
    mergeable:"MERGEABLE",mergeStateStatus:"CLEAN",
    statusCheckRollup:[("package","docker","browser","release-set")|
      {name:.,status:"COMPLETED",conclusion:"SUCCESS",detailsUrl:("https://example.invalid/job/"+.)}]}' >"$dir/green"
cp "$dir/green" "$dir/view"

# A ready worker can land while another is still pending. Only the exact
# head-matched command may be requested, with no review by default.
tick 0 'merge requested'
expected="markus-barta/joedesk pr merge 17 --merge --match-head-commit $head"
[[ $(<"$dir/requests") == "$expected" && ! -e $dir/codex-calls && ! -e $dir/claude-calls && ! -f $file ]]
SLUG=untrusted tick 75 'unconfirmed'
OTHER_SHA=$base tick 75 'unconfirmed'
touch "$dir/timeout"
tick 75 'retry later'
rm "$dir/timeout"
touch "$dir/blank"
tick 75 'retry later'
rm "$dir/blank"
for change in '.headRefOid=.baseRefOid' '.baseRefOid=.headRefOid' '.state="CLOSED"' '.isDraft=true' \
  '.mergeable="UNKNOWN"' '.mergeStateStatus="BEHIND"' '.reviewDecision="REVIEW_REQUIRED"' \
  'del(.statusCheckRollup[2])' '.statusCheckRollup[1].conclusion="SKIPPED"'; do
  jq "$change" "$dir/green" >"$dir/changed"
  tick 75 'retry later'
done
jq '.mergeable="CONFLICTING"' "$dir/green" >"$dir/changed"
tick 1 'JD-STOP: merge conflict'
rm "$dir/changed"
# Claude stays opt-in and accepts a single exact model and explicit approval.
export JD_REVIEW_GATE=claude
echo '{"is_error":false,"result":"ok","modelUsage":{"other":{}}}' >"$dir/claude-result"
tick 1 'JD-STOP: no explicit Claude'
echo '{"is_error":false,"result":"ok","modelUsage":{"claude-opus-5":{}}}' >"$dir/claude-result"
tick 0 'merge requested'

# Start the reviewer before CI completes, let another tick pass while it is
# blocked, and reuse the result only for the same immutable identities.
export JD_REVIEW_GATE=codex
jq '.statusCheckRollup=[]' "$dir/green" >"$dir/view"
key=$JD_STATE_DIR/reviews/joedesk-17-$head-$base
tick 0 pending
await_file "$dir/codex-calls"
cp "$dir/green" "$dir/view"
tick 0 'Codex review pending'
echo 'VERDICT: PASS' >"$dir/verdict"
await_file "$key"
tick 0 'merge requested'
[[ $(<"$dir/requests") == "$expected" && $(<"$dir/codex-calls") == called ]]
# Ambiguous, missing, negative and timed-out verdicts cannot authorize.
for pair in '1:ok' '1:VERDICT: BLOCK' '1:VERDICT: PASS and more' '124:VERDICT: PASS'; do
  rm -f "$key"
  echo "${pair#*:}" >"$dir/verdict"
  jq '.statusCheckRollup=[]' "$dir/green" >"$dir/view"
  MODEL_RC=${pair%%:*} tick 0 pending
  await_file "$key"
  cp "$dir/green" "$dir/view"
  tick "${pair%%:*}" 'JD-STOP: no explicit Codex PASS'
done
# A different head starts a different review, regardless of earlier verdicts.
echo 'VERDICT: PASS' >"$dir/verdict"
jq '.headRefOid=.baseRefOid | .statusCheckRollup=[]' "$dir/green" >"$dir/view"
tick 0 pending
await_file "$JD_STATE_DIR/reviews/joedesk-17-$base-$base"
[[ $(wc -l <"$dir/codex-calls") == 6 ]]
unset JD_REVIEW_GATE

# The previous pin's exact names are required, even if a different check
# keeps the count at 29. Everything extra on this head must pass as well.
jq --arg base "$pin_base" '.baseRefOid=$base | .headRefName="work/joed-r99-pin" |
    .statusCheckRollup=[range(29)|tostring|{name:("job — "+.),status:"COMPLETED",
        conclusion:"SUCCESS",detailsUrl:("https://example.invalid/job/"+.)}]' "$dir/green" >"$dir/pin"
jq --arg head "$previous" '.number=1603|.state="MERGED"|.mergeCommit.oid=.baseRefOid|
    .headRefName="work/joed-r58-pin"|.headRefOid=$head' "$dir/pin" >"$dir/previous"
jq '{phase:"pin",cycle:"test",number:"17",head:.headRefOid,branch:.headRefName,base:.baseRefOid}' "$dir/pin" >"$file"
jq 'del(.statusCheckRollup[4])' "$dir/pin" >"$dir/view"
tick 0 pending
JD_NIXCFG_REQUIRED_CHECKS='["job — 1"]' tick 0 pending
jq '.statusCheckRollup[4].name="replacement"' "$dir/pin" >"$dir/view"
tick 0 pending
JD_NIXCFG_REQUIRED_CHECKS='["replacement"]' tick 0 'merge requested'
jq '.statusCheckRollup+=[{name:"extra",status:"COMPLETED",conclusion:"SKIPPED",detailsUrl:"job"}]' "$dir/pin" >"$dir/view"
tick 1 'JD-STOP: pin PR #17 CI failed'
JD_NIXCFG_ALLOWED_SKIPS='["extra"]' tick 0 'merge requested'
[[ $(<"$dir/requests") == "markus-barta/nixcfg pr merge 17 --merge --match-head-commit $head" ]]
sed -i 's/"SKIPPED"/"FAILURE"/' "$dir/view"
JD_NIXCFG_ALLOWED_SKIPS='["extra"]' tick 1 'JD-STOP: pin PR #17 CI failed'
echo 'Review, exact-head and merge regressions passed.'
