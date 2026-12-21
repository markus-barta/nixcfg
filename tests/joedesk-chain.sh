#!/usr/bin/env bash
# Run by joedesk-chain.test.mjs in a disposable directory. No real GitHub calls.
set -euo pipefail
tmp=${1:?}
bin=$PWD/modules/joedesk-chain/bin
export JD_JOEDESK_DIR=$tmp/app JD_NIXCFG_DIR=$tmp/cfg JD_TMP_ROOT=$tmp JD_GH=$tmp/gh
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
good_tree=$(tree_for '{"version":"261220120000.0.0"}')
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
(
  # shellcheck source=modules/joedesk-chain/bin/lib/common.sh
  source "$bin/lib/common.sh"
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

  # Inspect exactly the arguments forwarded to bubblewrap, including the
  # offline dependency step. No secret-bearing environment is forwarded.
  scratch=$tmp TZ=UTC TZDIR=/tz NIX_PATH=nixpkgs=/pkg JD_YAML_TARBALL=/nix/store/yaml.tgz
  JD_GIT_CREDENTIAL_HELPER=/helper
  bwrap() {
    [[ -z ${CREDENTIALS_DIRECTORY:-}${JD_GH:-}${JD_GIT_CREDENTIAL_HELPER:-}${GH_TOKEN:-}${GITHUB_TOKEN:-} ]] || exit 1
    printf '%s\n' "$@" >>"$tmp/args"
  }
  git() { [[ $* == "show $base:test/package-lock.json" ]]; }
  sha256sum() { echo 1f96d8766ccce7e7e6f6a6722e7c15e76c6ea15750697066e08b91782a695d6f; }
  quick_checks
  for arg in --clearenv --unshare-user --unshare-pid --unshare-net --offline --ignore-scripts npm_config_offline; do
    grep -Fxq -- "$arg" "$tmp/args"
  done
  grep -Fq -- '--proc /proc --tmpfs /run' <<<"$(paste -sd ' ' "$tmp/args")"
  if grep -Eq 'CREDENTIALS_DIRECTORY|GH_TOKEN|GITHUB_TOKEN|JD_GH|JD_GIT_CREDENTIAL_HELPER|/run/credentials|--share-net|--prefer-offline' "$tmp/args"; then exit 1; fi
)

cd "$tmp"
mkdir jobs credentials
printf 'fixture\n' >credentials/github-token
cp -R "$bin" runner
chmod -R u+w runner
export JD_OPS_HOLD_TIMEOUT=1 JD_OPS_MAILBOX_URL=''
export PATH=$tmp:$PATH
cat >runner/jd-release <<'RELEASE'
#!/usr/bin/env bash
echo build >>trace
printf 'https://github.com/markus-barta/joedesk/pull/42\t%s\t%s\n' "$good" "$base"
RELEASE
cat >runner/jd-pin <<'PIN'
#!/usr/bin/env bash
[[ $1 == 261220120000.0.0 ]] || exit 1
printf 'https://github.com/markus-barta/nixcfg/pull/43\t%s\t%s\n' "$other" "$base"
PIN
cat >python3 <<'PYTHON'
#!/usr/bin/env bash
if [[ $3 == --approval ]]; then
  [[ $4 == 70 ]] || exit 1
  echo approval >>trace
  if [[ $scenario == hold ]]; then exit 75; fi
  if [[ $scenario == revoke && -f polled ]]; then exit 75; fi
else
  printf '69\n%s\nPaper trades\n' "$base"
fi
PYTHON
cat >gh <<'GITHUB'
#!/usr/bin/env bash
set -euo pipefail
echo "$*" >>trace
app=markus-barta/joedesk cfg=markus-barta/nixcfg
case "$1 $2" in
"api user")
  [[ $scenario != auth ]] || exit 1
  echo '{"login":"markus-barta"}' ;;
"api repos/"*"/actions/runs?per_page=1")
  [[ $2 != "repos/markus-barta/$scenario/actions/runs?per_page=1" ]] || exit 1
  echo '{"total_count":0,"workflow_runs":[]}' ;;
"api repos/$app/actions/workflows/ci.yml/runs?"*)
  sha=${2#*head_sha=}
  jq -n --arg sha "${sha%%&*}" '{total_count:1,workflow_runs:[{
    path:".github/workflows/ci.yml",event:"push",head_branch:"main",head_sha:$sha,
    run_number:1,run_attempt:1,id:1,status:"completed",conclusion:"success"}]}' ;;
"pr view")
  if [[ $7 == mergeCommit ]]; then echo "$wrong"; exit 0; fi
  branch=release sha=$good state=CLEAN
  if [[ $3 == 43 ]]; then
    branch=pin sha=$other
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
  elif [[ $2 == "repos/$cfg/actions/runs?event=pull_request&head_sha=$other&per_page=100" ]]; then
    repo=$cfg number=43 sha=$other branch=pin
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
  jq -n --argjson id "${id%%/*}" --arg app "$good" --arg cfg "$other" --arg mode "$scenario" '
    (if $id==1 then ["package","docker","browser","release-set"]
    elif $id==2 then ["📄 Check code formatting with \"just format\""]
    else ["Classify JoeDesk board pin","JoeDesk board and Results contracts","Farbspiel v3 VM gate",
      "Pharos fleet release compatibility","🔎️ Eval flake (csb0)","🔎️ Eval flake — all hosts"] end) |
    {total_count:length,jobs:map({name:.,run_id:$id,head_sha:(if $id==1 then $app else $cfg end),
      status:"completed",conclusion:(if $mode=="skipped" and $id==3 then "skipped" else "success" end)})}' ;;
"pr merge")
  [[ $6 == --merge && $7 == --match-head-commit ]]
  [[ ($3 == 42 && $8 == "$good") || ($3 == 43 && $8 == "$other") ]] ;;
*) exit 1 ;;
esac
GITHUB
chmod +x gh python3 runner/jd-{chain-run,release,pin}
export scenario
for scenario in auth joedesk nixcfg replaced behind stale drift skipped rerun hold revoke success; do
  mkdir "jobs/$scenario"
  (
    cd "jobs/$scenario"
    printf 'STATE LIVE 261219120000.0.0 2026-12-19 13:15:00 CET\n' >r69-chain.status
    rc=0
    "$tmp/runner/jd-chain-run" 70 || rc=$?
    case $scenario in
    auth | joedesk | nixcfg)
      [[ $rc == 1 && ! -e r70-chain.status ]]
      if grep -q '^build' trace; then exit 1; fi
      ;;
    replaced)
      [[ $rc == 4 ]]
      if grep -q '^pr merge' trace; then exit 1; fi
      ;;
    success)
      [[ $rc == 0 && $(grep -c '^approval$' trace) == 2 ]]
      grep -q "^pr merge 43 .*--match-head-commit $other$" trace
      grep -q '^STATE OPS_SWITCH_MANUAL' r70-chain.status
      ;;
    *)
      [[ $rc != 0 ]]
      if grep -Eq '^pr (merge 43|update-branch)' trace; then exit 1; fi
      case $scenario in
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
