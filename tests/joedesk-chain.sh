#!/usr/bin/env bash
# Run by joedesk-chain.test.mjs in a disposable directory. No real GitHub calls.
set -euo pipefail
tmp=${1:?}
bin=$PWD/modules/joedesk-chain/bin
export JD_JOEDESK_DIR=$tmp/app JD_NIXCFG_DIR=$tmp/cfg JD_TMP_ROOT=$tmp JD_GH=$tmp/gh
export JD_GIT_CREDENTIAL_HELPER=/helper GIT_ALLOW_PROTOCOL=file
export GIT_AUTHOR_NAME GIT_AUTHOR_EMAIL GIT_COMMITTER_NAME GIT_COMMITTER_EMAIL
GIT_AUTHOR_NAME=$(git log -1 --format=%an)
GIT_AUTHOR_EMAIL=$(git log -1 --format=%ae)
GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME
GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
git init -q --template= "$JD_JOEDESK_DIR"
git init -q --template= "$JD_NIXCFG_DIR"
cd "$JD_JOEDESK_DIR"

# Give two commits the same filenames but different contents, and a third
# the correct tree with an extra parent. Only the exact linear rebuild passes.
tree_for() {
  local blob
  blob=$(git hash-object -w --stdin <<<"$1")
  printf '100644 blob %s\trelease.json\n' "$blob" | git mktree
}
base_tree=$(tree_for old)
good_tree=$(tree_for '{"version":"261220120000.0.0","release_sequence":70}')
bad_tree=$(tree_for changed)
base=$(git commit-tree "$base_tree" -m base)
other=$(git commit-tree "$base_tree" -m unrelated)
first=$(git commit-tree "$good_tree" -p "$base" -m local)
good=$(git commit-tree "$good_tree" -p "$base" -m rebuilt)
wrong=$(git commit-tree "$bad_tree" -p "$base" -m wrong)
export base good other wrong
export CREDENTIALS_DIRECTORY=$tmp/credentials
git update-ref HEAD "$first"
git read-tree -m -u HEAD
git remote add origin https://github.com/markus-barta/joedesk.git
# shellcheck source=modules/joedesk-chain/bin/lib/common.sh
source "$bin/lib/common.sh"
TZ=UTC TZDIR=/tz JD_YAML_TARBALL=/nix/store/yaml.tgz
unset NIX_PATH
(
  clone=$JOE repo=$APP branch=work/joed-r70-release existing=42
  main_sha() { echo "$base"; }
  pr() {
    jq -n --arg url "https://github.com/$repo/pull/42" --arg b "$branch" \
      --arg sha "${now:-$remote}" --arg base "$base" \
      '{state:"OPEN",isDraft:false,url:$url,headRefName:$b,headRefOid:$sha,baseRefOid:$base}'
  }
  remote=$good
  [[ $(publish) == "https://github.com/$repo/pull/42"$'\t'"$good"$'\t'"$base" ]]
  for remote in "$wrong" "$(git commit-tree "$good_tree" -p "$other" -m stale)" \
    "$(git commit-tree "$good_tree" -p "$base" -p "$other" -m merge)"; do
    if (publish) 2>/dev/null; then exit 1; fi
  done
  if (remote=$good now=$wrong publish) 2>/dev/null; then exit 1; fi
  # The final tree matches but the intermediate coordinate differs.
  second=$(git commit-tree "$good_tree" -p "$first" -m reseal)
  git update-ref HEAD "$second"
  if (verify_rebuild "$(git commit-tree "$good_tree" -p "$wrong" -m reseal)") 2>/dev/null; then exit 1; fi
  verify_rebuild "$(git commit-tree "$good_tree" -p "$good" -m reseal)"

  # Capture the actual deadlines and arguments, without a network or bwrap.
  timeout() {
    [[ $1 == -k && $2 == 10 ]] || exit 1
    case $3-$4 in
    30-git) [[ $5 == -C && $6 == "$clone" && $7 == ls-remote ]] || exit 1 ;;
    120-git) [[ $5 == push && $6 == origin ]] || exit 1 ;;
    900-bwrap)
      shift 4
      [[ -z ${CREDENTIALS_DIRECTORY:-}${JD_GH:-}${JD_GIT_CREDENTIAL_HELPER:-}${GH_TOKEN:-}${GITHUB_TOKEN:-} ]] || exit 1
      printf '%s\n' "$@" >>"$tmp/args"
      return
      ;;
    *) exit 1 ;;
    esac
    echo "$3 $5" >>"$tmp/deadlines"
  }
  find_pr() { :; }
  publish_pr() { [[ $1 == "$second" ]]; }
  prepare_branch
  publish
  push_pin "$second"
  [[ $(<"$tmp/deadlines") == $'30 -C\n120 push\n120 push' ]]

  # Inspect exactly the arguments forwarded to bubblewrap, including the
  # offline dependency step. No secret-bearing environment is forwarded.
  tempdir
  git() { [[ $* == "show $base:test/package-lock.json" ]]; }
  sha256sum() { echo 1f96d8766ccce7e7e6f6a6722e7c15e76c6ea15750697066e08b91782a695d6f; }
  quick_checks
  for arg in --clearenv --unshare-user --unshare-pid --unshare-net --offline --ignore-scripts npm_config_offline; do
    grep -Fxq -- "$arg" "$tmp/args"
  done
  grep -Fq -- '--proc /proc --tmpfs /run' <<<"$(paste -sd ' ' "$tmp/args")"
  if grep -Eq 'NIX_PATH|CREDENTIALS_DIRECTORY|GH_TOKEN|GITHUB_TOKEN|JD_GH|JD_GIT_CREDENTIAL_HELPER|/run/credentials|--share-net|--prefer-offline' "$tmp/args"; then exit 1; fi
)

# The release merge objects exist only at the fixture origin until fetched.
git update-ref refs/heads/rebuilt "$good"
git update-ref refs/heads/wrong "$wrong"
git update-ref refs/heads/unrelated "$other"
git clone -q --bare . "$tmp/app.git"
cd "$tmp/app.git"
release_merge=$(git commit-tree "$good_tree" -p "$base" -p "$good" -m 'New release coordinate (sequence 70: 261220120000.0.0) (#42)')
advanced=$(git commit-tree "$good_tree" -p "$wrong" -p "$good" -m advanced)
extra=$(git commit-tree "$good_tree" -p "$base" -p "$good" -p "$other" -m extra)
export release_merge advanced extra

cd "$JD_NIXCFG_DIR"
echo old >flake.lock
git add flake.lock
git commit -qm base
pin_base=$(git rev-parse HEAD)
(
  tempdir
  # Run the test payload with real write access, as in the sandbox.
  timeout() {
    [[ $1 == -k && $2 == 10 && $3 == 900 && $4 == bwrap ]] || exit 1
    while [[ $1 != -- ]]; do shift; done
    shift
    "$@"
  }
  echo generated >flake.lock
  expect_files "$pin_base" flake.lock
  generated=$(stage_generated)
  check bash -c 'echo corrupted >flake.lock'
  expect_files "$pin_base" flake.lock
  if (commit pin "$generated") 2>"$scratch/rejected"; then exit 1; fi
  grep -q 'tracked files changed during checks' "$scratch/rejected"
  [[ $(git rev-parse HEAD) == "$pin_base" ]]
  echo generated >flake.lock
  commit pin "$generated"
  [[ $(git rev-parse 'HEAD^{tree}') == "$generated" ]]
)
pin_head=$(git rev-parse HEAD)
git clone -q --bare . "$tmp/cfg.git"
git remote add origin https://github.com/markus-barta/nixcfg.git
cd "$tmp/cfg.git"
pin_tree=$(git rev-parse 'HEAD^{tree}')
pin_merge=$(git commit-tree "$pin_tree" -p "$pin_base" -p "$pin_head" -m pin)
bad_pin=$(git commit-tree "$pin_base^{tree}" -p "$pin_base" -p "$pin_head" -m mutated)
other_head=$(git commit-tree "$pin_tree" -p "$pin_base" -m other)
replaced_pin=$(git commit-tree "$pin_tree" -p "$pin_base" -p "$other_head" -m replaced)
export pin_base pin_head pin_merge bad_pin replaced_pin

(
  tempdir
  echo "$scratch" >"$tmp/prefetch-root"
  touch "$scratch/source.tar.gz"
  # A second instance's stop hook must fail to take the live builder's lock.
  (
    exec 9>"$tmp/chain.lock"
    flock --nonblock 9
    if flock --nonblock --no-fork "$tmp/chain.lock" touch "$tmp/unlocked"; then exit 1; fi
    [[ ! -e $tmp/unlocked && -f $scratch/source.tar.gz ]]
  )
  timeout() {
    [[ $1 == -k && $2 == 10 && $3 == 180 && $4 == nix ]] || exit 1
    [[ $* == *"flake prefetch --offline --json tarball+file://$scratch/source.tar.gz" ]] || exit 1
    [[ $NIX_REMOTE == "local?root=$scratch/prefetch" && $XDG_CACHE_HOME == "$scratch/prefetch/cache" ]] || exit 1
    mkdir -p "$scratch/prefetch/nix/store/fixture"
    touch "$scratch/prefetch/nix/store/fixture/source"
    chmod 0555 "$scratch/prefetch/nix/store/fixture"
    echo '{"hash":"sha256-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=","storePath":"/nix/store/fixture"}'
  }
  nar=$(prefetch_nar "$scratch/source.tar.gz")
  [[ $nar == sha256-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA= ]]
)
[[ ! -e $(<"$tmp/prefetch-root") ]]

# The ordinary builder exit trap must not chmod the target of an alias.
mkdir "$tmp/retained"
touch "$tmp/retained/status"
chmod 0400 "$tmp/retained/status"
(
  tempdir
  ln -s "$tmp/retained" "$scratch/prefetch"
)
[[ $(stat -c %a "$tmp/retained/status") == 400 ]]

cd "$tmp"
mkdir jobs credentials
printf 'fixture\n' >credentials/github-token
cp -R "$bin" runner
chmod -R u+w runner
export JD_OPS_HOLD_TIMEOUT=1 JD_OPS_MAILBOX_URL=''
real_timeout=$(command -v timeout)
export PATH=$tmp:$PATH real_timeout
cat >timeout <<'TIMEOUT'
#!/usr/bin/env bash
set -euo pipefail
if [[ $4 == git ]]; then
  [[ $1 == -k && $2 == 10 && $3 == 180 && $5 == -C && $7 == fetch ]]
  [[ $GIT_TERMINAL_PROMPT == 0 && $GIT_CONFIG_VALUE_1 == /helper ]]
  case $6 in
    "$JD_JOEDESK_DIR") repo=joedesk ;;
    "$JD_NIXCFG_DIR") repo=nixcfg ;;
    *) exit 1 ;;
  esac
  echo "fetch $repo ${!#}" >>trace
  if [[ $scenario == fetch_failed ]]; then exit 124; fi
  exec "$real_timeout" "${@:1:4}" -c "url.$6.git.insteadOf=https://github.com/markus-barta/$repo.git" "${@:5}"
fi
exec "$real_timeout" "$@"
TIMEOUT
cat >runner/jd-release <<'RELEASE'
#!/usr/bin/env bash
echo build >>trace
touch built
printf 'https://github.com/markus-barta/joedesk/pull/42\t%s\t%s\n' "$good" "$base"
RELEASE
cat >runner/jd-pin <<'PIN'
#!/usr/bin/env bash
[[ $1 == 261220120000.0.0 && $JD_EXPECT_SOURCE == "$release_merge" && $JD_EXPECT_RELEASE_PR == 42 ]] || exit 1
echo pin >>trace
printf 'https://github.com/markus-barta/nixcfg/pull/43\t%s\t%s\n' "$pin_head" "$pin_base"
PIN
cat >python3 <<'PYTHON'
#!/usr/bin/env bash
if [[ $3 == --approval ]]; then
  [[ $4 == 70 ]] || exit 1
  echo approval >>trace
  if [[ $scenario == hold ]]; then exit 75; fi
  if [[ $scenario == revoke && -f main_checked ]]; then exit 75; fi
else
  printf '69\n%s\nPaper trades\n' "$base"
fi
PYTHON
cat >curl <<'CURL'
#!/usr/bin/env bash
set -euo pipefail
[[ $scenario == mailbox ]]
if [[ $* == *" -X POST --url http://100.64.0.6:8471/v1/messages -H "* ]]; then
  echo mailbox >>trace
  printf '{"id":1}\n202'
elif [[ ${!#} == https://cs0.barta.cm/joe/healthz ]]; then
  echo health >>trace
  echo '{"version":"261220120000.0.0"}'
else exit 1; fi
CURL
cat >gh <<'GITHUB'
#!/usr/bin/env bash
set -euo pipefail
echo "${*//$'\n'/ }" >>trace
app=markus-barta/joedesk cfg=markus-barta/nixcfg
merged_sha() {
  case $1-$scenario in
    42-advanced) echo "$advanced" ;;
    42-extra) echo "$extra" ;;
    42-already) echo "$other" ;;
    42-*) echo "$release_merge" ;;
    43-bad_tree) echo "$bad_pin" ;;
    43-other_head) echo "$replaced_pin" ;;
    43-*) echo "$pin_merge" ;;
    *) exit 1 ;;
  esac
}
case "$1 $2" in
"api user")
  [[ $scenario != auth ]] || exit 1
  echo '{"login":"markus-barta"}' ;;
"api repos/$app/branches/main"|"api repos/$cfg/branches/main")
  jq -n --arg mode "$scenario" '{name:"main",protected:($mode!="unprotected"),
    protection:{enabled:true,required_status_checks:{enforcement_level:(if $mode=="non_admins" then "non_admins" else "everyone" end)}}}' ;;
"api repos/"*"/rules/branches/main")
  [[ $3 == --paginate && $4 == --slurp ]]
  if [[ $scenario == rules_error ]]; then echo '[[]]'; exit 1; fi
  if [[ $scenario == malformed_rules ]]; then echo '[[{}]]'; exit 0; fi
  if [[ $scenario == queue || ($scenario == late_queue && -f polled) ]]; then
    echo '[[],[{"type":"merge_queue"}]]'
  elif [[ $2 == "repos/$cfg/"* ]]; then
    echo '[[{"type":"required_status_checks","ruleset_id":19,"parameters":{"strict_required_status_checks_policy":true,"required_status_checks":[{"context":"build"}]}}]]'
  else echo '[[]]'; fi ;;
"api repos/$app/branches/main/protection")
  if [[ $scenario == unreadable ]]; then exit 1; fi
  mode=$scenario
  if [[ $scenario == late_loose && -f built ]]; then mode=loose; fi
  jq -n --arg mode "$mode" '
    {enforce_admins:{enabled:($mode!="admin_exempt")},
     required_pull_request_reviews:{bypass_pull_request_allowances:{teams:[],apps:[],users:(if $mode=="bypass" then [{}] else [] end)}},
     required_status_checks:{strict:($mode!="loose"),contexts:(if $mode=="empty_checks" then [] else ["build"] end)}}' ;;
"api repos/$cfg/branches/main/protection") exit 1 ;;
"api repos/$cfg/rulesets/19")
  jq -n --arg mode "$scenario" '
    {id:19,target:"branch",enforcement:"active",bypass_actors:[],
     rules:[{type:"required_status_checks",parameters:{strict_required_status_checks_policy:true,required_status_checks:[{context:"build"}]}}]} |
    if $mode=="redacted" then del(.bypass_actors)
    elif $mode=="ruleset_bypass" then .bypass_actors=[{actor_type:"User"}]
    elif $mode=="ruleset_loose" then .rules[0].parameters.strict_required_status_checks_policy=false
    elif $mode=="ruleset_empty" then .rules[0].parameters.required_status_checks=[]
    elif $mode=="inactive" then .enforcement="evaluate"
    else . end' ;;
"api graphql")
  if [[ $8 == query=* ]]; then
    [[ $8 == *'mergeQueue(branch:"main")'* ]]
    jq -n --arg repo "markus-barta/${6#name=}" --arg mode "$scenario" '
      {data:{repository:{nameWithOwner:$repo,mergeCommitAllowed:true,mergeQueue:
        (if $mode=="classic_queue" and $repo=="markus-barta/nixcfg" then {id:"queue"} else null end)}}}'
    exit 0
  fi
  [[ $4 == owner=markus-barta && $6 == name=* && $8 == number=* ]]
  for field in autoMergeRequest isInMergeQueue isMergeQueueEnabled mergeQueueEntry mergeStateStatus mergeable; do
    [[ ${10} == *"$field"* ]]
  done
  number=${8#number=} sha=$good mode=$scenario
  if [[ $number == 43 ]]; then sha=$pin_head base=$pin_base
  elif [[ $mode == pin_auto ]]; then mode=success; fi
  jq -n --argjson n "$number" --arg head "$sha" --arg base "$base" --arg mode "$mode" '
    {number:$n,state:"OPEN",isDraft:false,isCrossRepository:false,baseRefName:"main",
     headRefOid:$head,baseRefOid:$base,mergeStateStatus:"CLEAN",mergeable:"MERGEABLE",
     isMergeQueueEnabled:($mode=="queue_enabled"),isInMergeQueue:($mode=="queued"),
     mergeQueueEntry:null,autoMergeRequest:null} |
    if $mode=="pin_auto" then .autoMergeRequest={enabledAt:"now"}
    elif $mode=="entry" then .mergeQueueEntry={id:"queued"}
    elif $mode=="missing_queue" then del(.isInMergeQueue)
    elif $mode=="missing_auto" then del(.autoMergeRequest)
    else . end | {data:{repository:{pullRequest:.}}} |
    if $mode=="partial" then .errors=[{message:"partial response"}] else . end' ;;
"api repos/"*"/git/ref/heads/main")
  if [[ $2 == "repos/$cfg/"* ]]; then
    touch main_checked
    base=$pin_base
    if [[ $scenario == pin_advance ]]; then base=$wrong; fi
  elif [[ $scenario == rel_advance ]]; then base=$wrong; fi
  jq -n --arg sha "$base" '{ref:"refs/heads/main",object:{type:"commit",sha:$sha}}' ;;
"api repos/"*"/actions/runs?per_page=1")
  [[ $2 != "repos/markus-barta/$scenario/actions/runs?per_page=1" ]] || exit 1
  echo '{"total_count":0,"workflow_runs":[]}' ;;
"api repos/$app/actions/workflows/ci.yml/runs?"*)
  sha=${2#*head_sha=}
  jq -n --arg sha "${sha%%&*}" '{total_count:1,workflow_runs:[{
    path:".github/workflows/ci.yml",event:"push",head_branch:"main",head_sha:$sha,
    run_number:1,run_attempt:1,id:1,status:"completed",conclusion:"success"}]}' ;;
"pr view")
  if [[ $7 == number,state,mergeCommit ]]; then
    state=MERGED sha=$(merged_sha "$3")
    case $3-$scenario in
      42-open) state=OPEN ;;
      42-short) sha=${sha:0:39} ;;
    esac
    jq -n --argjson number "$3" --arg state "$state" --arg sha "$sha" \
      '{number:$number,state:$state,mergeCommit:{oid:$sha}}'
    exit 0
  fi
  branch=release sha=$good state=CLEAN
  if [[ $3 == 43 ]]; then
    branch=pin sha=$pin_head base=$pin_base
    if [[ $scenario == behind ]]; then state=BEHIND; base=$wrong; fi
    if [[ $scenario == drift && -f polled ]]; then sha=$wrong; fi
    if [[ $scenario == stale ]]; then base=$wrong; fi
  elif [[ $scenario == replaced ]]; then sha=$wrong; fi
  jq -n --argjson number "$3" --arg branch "work/joed-r70-$branch" --arg state "$state" \
    --arg sha "$sha" --arg base "$base" '{number:$number,state:"OPEN",isDraft:false,
    isCrossRepository:false,baseRefName:"main",baseRefOid:$base,headRefName:$branch,
    headRefOid:$sha,mergeStateStatus:$state}' ;;
"api repos/"*"/actions/runs?event=pull_request&head_sha="*)
  if [[ $2 == "repos/$app/actions/runs?event=pull_request&head_sha=$good&per_page=100" ]]; then
    repo=$app number=42 sha=$good branch=release
  elif [[ $2 == "repos/$cfg/actions/runs?event=pull_request&head_sha=$pin_head&per_page=100" ]]; then
    repo=$cfg number=43 sha=$pin_head branch=pin
    if [[ $scenario == rerun && -f polled ]]; then
      echo '{"total_count":0,"workflow_runs":[]}'
      exit 0
    fi
    touch polled
  else exit 1; fi
  jq -n --arg repo "$repo" --argjson n "$number" --arg sha "$sha" --arg branch "work/joed-r70-$branch" '
    def run($id;$file): {id:$id,path:(".github/workflows/"+$file),event:"pull_request",
      head_repository:{full_name:$repo},head_sha:$sha,head_branch:$branch,run_number:1,
      run_attempt:2,pull_requests:[{number:$n,base:{ref:"main"}}],status:"completed",conclusion:"success"};
    (if $n==42 then [run(1;"ci.yml")] else [run(2;"format-check.yml"),run(3;"check.yml")] end) |
    {total_count:length,workflow_runs:.}' ;;
"api repos/"*"/actions/runs/"*"/attempts/2/jobs?per_page=100")
  id=${2#*/runs/}
  jq -n --argjson id "${id%%/*}" --arg app "$good" --arg cfg "$pin_head" --arg mode "$scenario" '
    (if $id==1 then ["package","docker","browser","release-set"]
    elif $id==2 then ["📄 Check code formatting with \"just format\""]
    else ["Classify JoeDesk board pin","JoeDesk board and Results contracts","Farbspiel v3 VM gate",
      "Pharos fleet release compatibility","🔎️ Eval flake (csb0)","🔎️ Eval flake — all hosts"] end) |
    {total_count:length,jobs:map({name:.,run_id:$id,head_sha:(if $id==1 then $app else $cfg end),
      status:"completed",conclusion:(if $mode=="skipped" and $id==3 then "skipped" else "success" end)})}' ;;
"api --method")
  [[ $3 == PUT && $5 == -f && $7 == -f && $8 == merge_method=merge ]]
  case $4 in
    "repos/$app/pulls/42/merge") [[ $6 == "sha=$good" ]]; number=42 ;;
    "repos/$cfg/pulls/43/merge") [[ $6 == "sha=$pin_head" ]]; number=43 ;;
    *) exit 1 ;;
  esac
  jq -n --arg sha "$(merged_sha "$number")" --arg mode "$scenario" '{merged:($mode!="not_merged"),sha:$sha}' ;;
*) exit 1 ;;
esac
GITHUB
chmod +x gh curl python3 timeout runner/jd-{chain-run,release,pin}
export scenario
(
  mkdir jobs/invalid-mailbox
  cd jobs/invalid-mailbox
  for path in v1/messages/example-token v1/example-token/messages example-token/v1/messages; do
    if JD_OPS_MAILBOX_URL="http://100.64.0.6:8471/$path" "$tmp/runner/jd-chain-run" 70 2>error; then exit 1; fi
    [[ $(<error) == "Unapproved OPS mailbox endpoint" && ! -e trace && ! -e r70-chain.status ]]
  done
)
for scenario in auth joedesk nixcfg unprotected non_admins loose admin_exempt bypass unreadable \
  empty_checks rules_error malformed_rules queue classic_queue redacted ruleset_bypass ruleset_loose ruleset_empty inactive \
  late_loose rel_advance queue_enabled queued entry missing_queue missing_auto partial \
  replaced open short advanced extra already not_merged fetch_failed \
  behind stale drift skipped rerun hold revoke late_queue pin_auto pin_advance bad_tree other_head mailbox success; do
  mkdir "jobs/$scenario"
  (
    cd "jobs/$scenario"
    if [[ $scenario == mailbox ]]; then JD_OPS_MAILBOX_URL=http://100.64.0.6:8471/v1/messages; fi
    printf 'STATE LIVE 261219120000.0.0 2026-12-19 13:15:00 CET\n' >r69-chain.status
    rc=0
    "$tmp/runner/jd-chain-run" 70 || rc=$?
    if grep -Eq '^pr (merge|update-branch)|merge-async' trace; then exit 1; fi
    case $scenario in
    auth | joedesk | nixcfg | unprotected | non_admins | loose | admin_exempt | bypass | unreadable | \
      empty_checks | rules_error | malformed_rules | queue | classic_queue | redacted | ruleset_bypass | ruleset_loose | ruleset_empty | inactive)
      [[ $rc == 1 && ! -e r70-chain.status ]]
      if grep -Eq '^build|^api --method' trace; then exit 1; fi
      ;;
    replaced | late_loose | rel_advance | queue_enabled | queued | entry | missing_queue | missing_auto | partial)
      if [[ $scenario == replaced ]]; then [[ $rc == 4 ]]; else [[ $rc == 5 ]]; fi
      if grep -q '^api --method' trace; then exit 1; fi
      ;;
    open | short | advanced | extra | already | not_merged | fetch_failed)
      [[ $rc == 5 ]]
      grep -q '^api --method PUT .*pulls/42/merge ' trace
      grep -q '^STATE relpr_merge_failed$' r70-chain.status
      if grep -Eq '^pin$|RELPR_MERGED|relmain' trace r70-chain.status; then exit 1; fi
      ;;
    bad_tree | other_head)
      [[ $rc == 11 ]]
      grep -q '^STATE pin_merge_failed$' r70-chain.status
      if grep -Eq 'PIN_MERGED|OPS_SWITCH' r70-chain.status; then exit 1; fi
      ;;
    mailbox)
      [[ $rc == 0 && $(tail -n2 trace) == $'mailbox\nhealth' ]]
      grep -q '^STATE LIVE 261220120000.0.0 ' r70-chain.status
      ;;
    success)
      [[ $rc == 0 && $(grep -c '^approval$' trace) == 2 ]]
      grep -q "^api --method PUT .*pulls/43/merge -f sha=$pin_head -f merge_method=merge$" trace
      grep -q "^fetch joedesk $release_merge$" trace
      grep -q "^fetch nixcfg $pin_merge$" trace
      grep -q "^STATE OPS_SWITCH_MANUAL r70 nixcfg=$pin_merge " r70-chain.status
      ;;
    *)
      [[ $rc != 0 ]]
      if grep -q '^api --method .*pulls/43/merge' trace; then exit 1; fi
      case $scenario in
      late_queue | pin_auto | pin_advance) [[ $rc == 11 ]] ;;
      hold) grep -q '^STATE pin_hold_timeout' r70-chain.status && [[ ! -e polled ]] || exit 1 ;;
      revoke) grep -q '^STATE pin_approval_revoked' r70-chain.status ;;
      skipped | rerun) grep -q '^STATE pin_ci_failed' r70-chain.status ;;
      behind) grep -q '^STATE pin_behind_rebuild_required' r70-chain.status ;;
      stale | drift) grep -q '^STATE invalid_pin_pr' r70-chain.status ;;
      esac
      ;;
    esac
  )
done

# Exercise the real jd-pin through release selection. The fixture's merge
# subject is its PR title. Deliberately fail CI after association succeeds.
cat >pin-gh <<'GITHUB'
#!/usr/bin/env bash
set -euo pipefail
echo "$*" >>"$JD_TMP_ROOT/$scenario.trace"
app=markus-barta/joedesk
case "$1 $2" in
"api repos/$app/git/ref/heads/main")
  jq -n --arg sha "$release_merge" '{object:{sha:$sha}}' ;;
"pr list"|"pr view")
  if [[ $2 == list ]]; then
    [[ $4 == "$app" && $6 == work/joed-r70-release ]]
  else
    [[ $3 == 42 && $5 == "$app" && $7 == *mergeCommit* ]]
  fi
  jq -n --arg mode "$scenario" --arg cmd "$2" --arg sha "$release_merge" --arg head "$good" '
    {number:42,state:"MERGED",url:"https://github.com/markus-barta/joedesk/pull/42",
     isCrossRepository:false,baseRefName:"main",headRefName:"work/joed-r70-release",
     headRefOid:$head,mergeCommit:{oid:$sha}} |
    if $cmd=="list" then [.]
    elif $mode=="wrong_number" then .number=43
    elif $mode=="wrong_merge" then .mergeCommit.oid=$head
    elif $mode=="wrong_head" then .headRefOid=$sha
    elif $mode=="wrong_branch" then .headRefName="work/joed-r71-release"
    elif $mode=="wrong_base" then .baseRefName="other"
    elif $mode=="fork" then .isCrossRepository=true
    elif $mode=="closed" then .state="CLOSED"
    else . end' ;;
"api repos/$app/actions/workflows/ci.yml/runs?"*)
  jq -n --arg sha "$release_merge" '{total_count:1,workflow_runs:[{
    path:".github/workflows/ci.yml",event:"push",head_branch:"main",head_sha:$sha,
    run_number:1,run_attempt:1,id:1,status:"completed",conclusion:"failure"}]}' ;;
*) exit 1 ;;
esac
GITHUB
chmod +x pin-gh
export JD_GH=$tmp/pin-gh
for scenario in title standalone wrong_number wrong_merge wrong_head wrong_branch wrong_base fork closed wrong_version; do
  version=261220120000.0.0
  if [[ $scenario == wrong_version ]]; then version=261220120001.0.0; fi
  if [[ $scenario == standalone ]]; then
    unset JD_EXPECT_RELEASE_PR JD_EXPECT_SOURCE
  else
    export JD_EXPECT_RELEASE_PR=42 JD_EXPECT_SOURCE=$release_merge
  fi
  rc=0
  "$bin/jd-pin" --dry-run --base "$pin_base" "$version" 2>"$scenario.log" || rc=$?
  [[ $rc == 1 ]]
  case $scenario in
  title | standalone)
    grep -q "main CI failed at $release_merge" "$scenario.log"
    if [[ $scenario == standalone ]]; then grep -q '^pr list' "$scenario.trace"; fi
    ;;
  wrong_version) grep -q 'no matching main release' "$scenario.log" ;;
  *)
    grep -q 'release PR does not match' "$scenario.log"
    if grep -q 'actions/workflows' "$scenario.trace"; then exit 1; fi
    ;;
  esac
done
