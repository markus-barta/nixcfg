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
git remote add origin https://github.com/markus-barta/joedesk.git
# shellcheck source=modules/joedesk-chain/bin/lib/common.sh
source "$bin/lib/common.sh"
TZ=UTC TZDIR=/tz NIX_PATH=nixpkgs=/pkg JD_YAML_TARBALL=/nix/store/yaml.tgz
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
  if grep -Eq 'CREDENTIALS_DIRECTORY|GH_TOKEN|GITHUB_TOKEN|JD_GH|JD_GIT_CREDENTIAL_HELPER|/run/credentials|--share-net|--prefer-offline' "$tmp/args"; then exit 1; fi
)

# The release merge objects exist only at the fixture origin until fetched.
git update-ref refs/heads/rebuilt "$good"
git update-ref refs/heads/wrong "$wrong"
git update-ref refs/heads/unrelated "$other"
git clone -q --bare . "$tmp/app.git"
cd "$tmp/app.git"
release_merge=$(git commit-tree "$good_tree" -p "$base" -p "$good" -m release)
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
printf 'https://github.com/markus-barta/joedesk/pull/42\t%s\t%s\n' "$good" "$base"
RELEASE
cat >runner/jd-pin <<'PIN'
#!/usr/bin/env bash
[[ $1 == 261220120000.0.0 && $JD_EXPECT_SOURCE == "$release_merge" ]] || exit 1
echo pin >>trace
printf 'https://github.com/markus-barta/nixcfg/pull/43\t%s\t%s\n' "$pin_head" "$pin_base"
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
  if [[ $7 == number,state,mergeCommit ]]; then
    state=MERGED sha=$release_merge
    if [[ $3 == 43 ]]; then sha=$pin_merge; fi
    case $3-$scenario in
      42-open) state=OPEN ;;
      42-short) sha=${sha:0:39} ;;
      42-advanced) sha=$advanced ;;
      42-extra) sha=$extra ;;
      42-already) sha=$other ;;
      43-bad_tree) sha=$bad_pin ;;
      43-other_head) sha=$replaced_pin ;;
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
"pr merge")
  [[ $6 == --merge && $7 == --match-head-commit ]]
  [[ ($3 == 42 && $8 == "$good") || ($3 == 43 && $8 == "$pin_head") ]] ;;
*) exit 1 ;;
esac
GITHUB
chmod +x gh python3 timeout runner/jd-{chain-run,release,pin}
export scenario
for scenario in auth joedesk nixcfg replaced open short advanced extra already fetch_failed \
  behind stale drift skipped rerun hold revoke bad_tree other_head success; do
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
    open | short | advanced | extra | already | fetch_failed)
      [[ $rc == 5 ]]
      grep -q '^STATE relpr_merge_failed$' r70-chain.status
      if grep -Eq '^pin$|RELPR_MERGED|relmain' trace r70-chain.status; then exit 1; fi
      ;;
    bad_tree | other_head)
      [[ $rc == 11 ]]
      grep -q '^STATE pin_merge_failed$' r70-chain.status
      if grep -Eq 'PIN_MERGED|OPS_SWITCH' r70-chain.status; then exit 1; fi
      ;;
    success)
      [[ $rc == 0 && $(grep -c '^approval$' trace) == 2 ]]
      grep -q "^pr merge 43 .*--match-head-commit $pin_head$" trace
      grep -q "^fetch joedesk $release_merge$" trace
      grep -q "^fetch nixcfg $pin_merge$" trace
      grep -q "^STATE OPS_SWITCH_MANUAL r70 nixcfg=$pin_merge " r70-chain.status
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
