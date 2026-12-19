# shellcheck shell=bash
# shellcheck source-path=SCRIPTDIR/..
# Shared configuration and builder outputs pass through the sourcing script.
# shellcheck disable=SC2034,SC2154
# Shared by the four Bash entry points. Keep stdout machine-readable.
set -euo pipefail
set -E
shopt -s inherit_errexit
umask 077
export LC_ALL=C GIT_TERMINAL_PROMPT=0 GH_PROMPT_DISABLED=1
BIN=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
JOE=${JD_JOEDESK_DIR:-/workspace/joedesk}
NIX=${JD_NIXCFG_DIR:-/workspace/nixcfg}
APP=markus-barta/joedesk
CFG=markus-barta/nixcfg
GH=${JD_GH:-/home/box/bin/gh}
STATE=${JD_STATE_DIR:-$HOME/.local/state/jd-driver}
ROOT=${JD_TMP_ROOT:-/workspace}
dry=false replay=false patch=false once=false base_arg='' scratch=''
args=()
log() { TZ=Europe/Vienna printf '%(%FT%T%z)T %s\n' -1 "$*" >&2; }
stop() {
  echo "JD-STOP: $*" >&2
  exit 1
}
retry() {
  log "retry later — $*"
  exit 75
}
child_failure() {
  if (($1 != 75)); then echo "JD-STOP: $2 (exit $1)" >&2; fi
  exit "$1"
}
failure() { child_failure "$1" "${2##*/} line $3 failed"; }
trap 'failure "$?" "${BASH_SOURCE[0]}" "$LINENO"' ERR

options() {
  while (($#)); do
    case $1 in
    --help | -h)
      usage
      exit 0
      ;;
    --dry-run) dry=true ;;
    --once)
      [[ ${0##*/} == jd-driver ]] || stop "unexpected --once"
      once=true
      ;;
    --base)
      [[ ${2:-} =~ ^[0-9a-f]{7,40}$ ]] || stop "expected base SHA"
      base_arg=$2
      replay=true
      shift
      ;;
    --print-diff) patch=true ;;
    -*) stop "unknown flag $1" ;;
    *) args+=("$1") ;;
    esac
    shift
  done
  if $replay || $patch; then
    $dry && [[ ${0##*/} != jd-driver ]] || stop "--base and --print-diff require a builder dry run"
  fi
  if [[ -n ${JD_REPLAY_TIME:-} || -n ${JD_REPLAY_NOTES:-} ]]; then
    $replay || stop "replay inputs require --dry-run --base"
  fi
}

cleanup() {
  [[ -n $scratch ]] || return 0
  cd / || return 1
  if [[ -f $scratch/joe/.git ]]; then git -C "$JOE" worktree remove --force "$scratch/joe" || return 1; fi
  if [[ -f $scratch/nix/.git ]]; then git -C "$NIX" worktree remove --force "$scratch/nix" || return 1; fi
  rm -rf -- "$scratch"
}
tempdir() {
  [[ $ROOT == /* ]] || stop "JD_TMP_ROOT must be an absolute path"
  scratch=$(mktemp -d "$ROOT/jd-bin-scratch-XXXXXXXX")
  trap 'cleanup || echo "JD-STOP: cleanup failed in $scratch" >&2' EXIT
  trap 'exit 130' INT TERM HUP
  export TMPDIR=$scratch
}
git_auth() {
  git -c credential.https://github.com.helper= \
    -c "credential.https://github.com.helper=!$GH auth git-credential" "$@"
}
object() {
  local clone=$1 sha=$2
  [[ $sha =~ ^[a-f0-9]{40}$ ]] || stop "invalid commit SHA"
  if ! git -C "$clone" cat-file -e "$sha^{commit}" 2>/dev/null; then
    git_auth -C "$clone" fetch --no-tags --no-recurse-submodules --no-write-fetch-head \
      --refmap= origin "$sha" || retry "fetch $sha failed"
  fi
}
worktree() {
  local clone=$1 sha=$2 dest=$scratch/joe
  if [[ $clone == "$NIX" ]]; then dest=$scratch/nix; fi
  object "$clone" "$sha"
  git -C "$clone" worktree add --quiet --detach "$dest" "$sha"
  cd "$dest"
}

# A failed or truncated read has no decision value. Exit 75 also propagates
# through command substitutions to the driver, without changing its state.
json() {
  local result
  result=$(timeout -k 10 90 "$GH" "$@" 2>/dev/null) || retry "gh $1 $2 failed"
  jq -es 'length==1 and (.[0]|type=="array" or type=="object")' <<<"$result" >/dev/null 2>&1 ||
    retry "gh $1 $2 returned empty or malformed JSON"
  printf '%s\n' "$result"
}
main_sha() {
  local data
  data=$(json api "repos/$1/git/ref/heads/main")
  jq -er '.object.sha | select(test("^[a-f0-9]{40}$"))' <<<"$data" || retry "missing main SHA for $1"
}
verify_origin() {
  local url
  url=$(git -C "$1" remote get-url --push --all origin)
  [[ $url == "https://github.com/$2" || $url == "https://github.com/$2.git" ||
    $url == "git@github.com:$2.git" ]] || stop "unexpected push origin for $2"
}
base_for() {
  local clone=$1 repo=$2
  if ! $dry; then verify_origin "$clone" "$repo"; fi
  if $replay; then
    base=$(git -C "$clone" rev-parse --verify "$base_arg^{commit}")
  else
    base=$(main_sha "$repo")
    [[ ${JD_EXPECT_BASE:-$base} == "$base" ]] || stop "$repo main changed before build"
  fi
  object "$clone" "$base"
  log "$repo base $base"
}
# shellcheck source=lib/ci.sh
source "$BIN/lib/ci.sh"
pr() {
  local data
  data=$(json pr view "$2" -R "$1" --json number,url,state,headRefOid,headRefName,baseRefName,baseRefOid,isCrossRepository,isDraft,mergeCommit,mergeStateStatus,mergeable,reviewDecision,statusCheckRollup,title) || exit "$?"
  jq -e --arg n "$2" '(.number|tostring)==$n and (.headRefOid|test("^[a-f0-9]{40}$")) and
        (.state!="OPEN" or (.baseRefOid|test("^[a-f0-9]{40}$"))) and
        (.headRefName|length>0) and .state and .url and .baseRefName and (.isCrossRepository|type=="boolean")' <<<"$data" >/dev/null ||
    retry "incomplete PR #$2 metadata"
  jq -e '.baseRefName=="main" and .isCrossRepository==false' <<<"$data" >/dev/null ||
    stop "PR #$2 must target main in the same repository"
  printf '%s\n' "$data"
}
find_pr() {
  local rows
  rows=$(json pr list -R "$1" --head "$2" --state all --limit 10 \
    --json number,url,state,headRefName,headRefOid,isCrossRepository,baseRefName)
  jq -e 'type=="array" and all(.[]; .number and .url and .state and .headRefOid and .headRefName and (.isCrossRepository|type=="boolean"))' <<<"$rows" >/dev/null ||
    retry "incomplete PR list"
  rows=$(jq -c --arg b "$2" '[.[]|select(.headRefName==$b and .isCrossRepository==false)]' <<<"$rows")
  [[ $(jq length <<<"$rows") -le 1 ]] || stop "ambiguous PR history for $2"
  jq -r '.[0].number // empty' <<<"$rows"
}
# After a failed creation, reuse a remote branch only if rebuilding its tree
# from the same immutable inputs gives the same result.
prepare_branch() {
  local number data ref
  existing=''
  remote=''
  $replay && return 0
  number=$(find_pr "$repo" "$branch")
  if [[ -n $number ]]; then
    data=$(pr "$repo" "$number")
    [[ $(jq -r .headRefName <<<"$data") == "$branch" ]] || stop "PR branch changed"
    [[ $(jq -r .state <<<"$data") != CLOSED ]] || stop "$branch PR was closed"
    remote=$(jq -r .headRefOid <<<"$data")
    object "$clone" "$remote"
    existing=$data
  else
    ref=$(git_auth -C "$clone" ls-remote --heads origin "refs/heads/$branch") || retry "branch lookup failed"
    remote=${ref%%[[:space:]]*}
    if [[ -n $remote ]]; then object "$clone" "$remote"; fi
  fi
}
reuse() {
  local changes number
  [[ -n ${existing:-} ]] || return 0
  if (($#)); then
    number=$(jq -er .number <<<"$existing")
    changes=$("$GH" pr diff "$number" -R "$repo" --name-only 2>/dev/null | sort) || retry "cannot inspect existing PR"
    [[ -n $changes ]] || retry "empty existing PR diff"
    [[ $changes == "$(printf '%s\n' "$@" | sort)" ]] || stop "unexpected files on existing $branch PR"
  fi
  jq -r .url <<<"$existing"
  exit 0
}
expect_files() {
  local got want
  got=$(git diff --name-only --no-renames "$1" | sort)
  shift
  want=$(printf '%s\n' "$@" | sort)
  [[ $got == "$want" ]] || stop "unexpected file set (wanted $want, got $got)"
  [[ -z $(git ls-files --others --exclude-standard) ]] || stop "unexpected untracked files"
}
commit() {
  git diff --check
  git add -u
  git commit -q -m "$1" "${@:2}"
  log "$(git log -1 --format='%h %s')"
}
publish() {
  local tree current url head
  git diff --check "$base" HEAD
  [[ -z $(git status --porcelain) ]] || stop "dirty worktree after checks"
  tree=$(git rev-parse 'HEAD^{tree}')
  log "tree $tree, $(git rev-list --first-parent --count "$base..HEAD") first-parent commit(s)"
  git diff --name-only "$base" HEAD >&2
  if $dry; then
    log "dry run, would push $branch and open '$title' against $repo main"
    if $patch; then
      # Match GitHub's Python function headers rather than Git's generic heuristic.
      echo '*.py diff=python' >"$scratch/attributes"
      git -c core.attributesFile="$scratch/attributes" diff --abbrev=9 "$base" HEAD
    fi
    return 0
  fi
  current=$(main_sha "$repo")
  [[ $current == "$base" ]] || stop "main advanced while building $branch"
  if [[ -n $remote ]]; then
    [[ $(git rev-parse "$remote^{tree}") == "$tree" ]] || stop "existing $branch differs from rebuilt tree"
    head=$remote
  else
    head=$(git rev-parse HEAD)
    verify_origin "$clone" "$repo"
    git_auth push origin "HEAD:refs/heads/$branch" || stop "push of $branch failed"
  fi
  url=$("$GH" pr create -R "$repo" --base main --head "$branch" --title "$title" --body "$body") ||
    retry "PR creation unconfirmed for $branch, will reconcile"
  [[ $url == "https://github.com/$repo/pull/"* ]] || retry "missing PR URL for $branch"
  current=$(pr "$repo" "${url##*/}")
  [[ $(jq -r .headRefOid <<<"$current") == "$head" ]] || stop "published head changed"
  echo "$url"
}
check() {
  local result logfile=$scratch/check-$BASHPID.log
  log "running $*"
  local rc
  "$@" >"$logfile" 2>&1 || {
    rc=$?
    grep -E '^(not ok|✖|release-check:|# fail|npm error code)' "$logfile" | cut -c1-180 | tail -12 >&2 || :
    child_failure "$rc" "check failed: $*"
  }
  result=$(grep -E '^(# |ℹ )pass |^(joedesk_release_set|joe_slash_routing)=' "$logfile" | tail -1 || :)
  log "pass $* ${result#*pass }"
}
quick_checks() {
  check npm ci --prefix test --ignore-scripts --no-audit --no-fund --prefer-offline
  check npm run check
}
reseal() {
  node "$BIN/lib/reseal.mjs"
  check node scripts/check-release.mjs
}
# Wait for both suites, even when the first one fails.
wait_checks() {
  local pid failed=0
  local rc
  for pid in "$@"; do
    wait "$pid" || {
      rc=$?
      if ((failed == 0)); then failed=$rc; fi
    }
  done
  ((failed == 0)) || child_failure "$failed" "one or more local checks failed"
}
