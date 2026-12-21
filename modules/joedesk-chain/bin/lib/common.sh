# shellcheck shell=bash
# shellcheck source-path=SCRIPTDIR/..
# Shared configuration and builder outputs pass through the sourcing script.
# shellcheck disable=SC2034,SC2154
# Shared by jd-release and jd-pin. Keep stdout machine-readable.
set -euo pipefail
set -E
shopt -s inherit_errexit
umask 077
export LC_ALL=C GIT_TERMINAL_PROMPT=0 GH_PROMPT_DISABLED=1
BIN=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
JOE=${JD_JOEDESK_DIR:?}
NIX=${JD_NIXCFG_DIR:?}
APP=markus-barta/joedesk
CFG=markus-barta/nixcfg
GH=${JD_GH:?}
ROOT=${JD_TMP_ROOT:?}
dry=false replay=false patch=false base_arg='' scratch=''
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
    if ! $dry; then
      stop "--base and --print-diff require a builder dry run"
    fi
  fi
  if [[ -n ${JD_REPLAY_TIME:-} || -n ${JD_REPLAY_NOTES:-} ]]; then
    $replay || stop "replay inputs require --dry-run --base"
  fi
}

cleanup() {
  local rc=0
  [[ -n $scratch ]] || return 0
  cd / || return 1
  [[ ! -L $scratch && -O $scratch && -d $scratch ]] || return 1
  # Nix normalizes store directories to 0555, even in a user-owned store.
  # Still discard the private store if unregistering either worktree fails.
  if [[ ! -L $scratch/prefetch && -d $scratch/prefetch ]]; then chmod -R u+w "$scratch/prefetch" || rc=1; fi
  if [[ ! -L $scratch/joe && -f $scratch/joe/.git ]]; then git -C "$JOE" worktree remove --force "$scratch/joe" || rc=1; fi
  if [[ ! -L $scratch/nix && -f $scratch/nix/.git ]]; then git -C "$NIX" worktree remove --force "$scratch/nix" || rc=1; fi
  rm -rf -- "$scratch" || rc=1
  return "$rc"
}
tempdir() {
  [[ $ROOT == /* ]] || stop "JD_TMP_ROOT must be an absolute path"
  scratch=$(mktemp -d "$ROOT/jd-bin-scratch-XXXXXXXX")
  trap 'cleanup || { echo "JD-STOP: cleanup failed in $scratch" >&2; exit 1; }' EXIT
  trap 'exit 130' INT TERM HUP
  export TMPDIR=$scratch
}

# The private archive, Nix store and fetcher cache all die with this scratch
# directory. Only the SRI hash crosses back into the pin generator.
prefetch_nar() {
  local root=$scratch/prefetch
  NIX_REMOTE="local?root=$root" XDG_CACHE_HOME="$root/cache" \
    timeout -k 10 180 nix --extra-experimental-features 'nix-command flakes' --flake-registry '' \
    flake prefetch --offline --json "tarball+file://$1" |
    jq -ers 'select(length==1) | .[0].hash |
      select(type=="string" and length==51 and test("^sha256-[A-Za-z0-9+/]{43}=$"))'
}

# shellcheck source=lib/git.sh
source "$BIN/lib/git.sh"
# jd-release and jd-pin opt into read retries. Keep writes out of this loop.
# Buffer each attempt separately so partial reads cannot leak.
read_attempts=1
network_read() {
  local kind=$1 label=$2 result reason i delay=2
  shift 2
  for ((i = 1; i <= read_attempts; i++)); do
    reason=failed
    if result=$("$@" 2>/dev/null); then
      case $kind in
      json)
        if jq -es 'length==1 and (.[0]|type=="array" or type=="object")' <<<"$result" >/dev/null 2>&1; then
          printf '%s\n' "$result"
          return 0
        fi
        reason='returned empty or malformed JSON'
        ;;
      git)
        printf '%s' "$result"
        return 0
        ;;
      esac
    fi
    if ((i < read_attempts)); then
      log "$label $reason, retrying in ${delay}s (read $i/$read_attempts)"
      sleep "$delay"
      delay=$((delay * 2))
    fi
  done
  retry "$label $reason"
}
object() {
  local clone=$1 sha=$2
  [[ $sha =~ ^[a-f0-9]{40}$ ]] || stop "invalid commit SHA"
  if ! git -C "$clone" cat-file -e "$sha^{commit}" 2>/dev/null; then
    network_read git "fetch $sha" fetch_commit "$clone" "$sha" >/dev/null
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
  network_read json "gh $1 $2" timeout -k 10 90 "$GH" "$@"
}
main_sha() {
  local data
  data=$(json api "repos/$1/git/ref/heads/main")
  jq -er '.object.sha | select(test("^[a-f0-9]{40}$"))' <<<"$data" || retry "missing main SHA for $1"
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
  data=$(json pr view "$2" -R "$1" --json number,url,state,headRefOid,headRefName,baseRefName,baseRefOid,isCrossRepository,isDraft) || exit "$?"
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
    --json number,url,state,headRefName,headRefOid,isCrossRepository,baseRefName) || exit "$?"
  jq -e 'type=="array" and all(.[]; .number and .url and .state and .headRefOid and .headRefName and (.isCrossRepository|type=="boolean"))' <<<"$rows" >/dev/null ||
    retry "incomplete PR list"
  # A filtered-out row is not evidence that a write is safe.
  jq -e --arg b "$2" 'all(.[]; .headRefName==$b and .isCrossRepository==false and
            (.number|type=="number" and .>0 and .==floor))' <<<"$rows" >/dev/null ||
    retry "unconfirmed PR history for $2"
  [[ $(jq length <<<"$rows") -le 1 ]] || stop "ambiguous PR history for $2"
  jq -r '.[0].number // empty' <<<"$rows"
}
# Discover the ref, but never execute or check out its contents. A release
# needs just the reservation timestamp to reproduce its original coordinate.
prepare_branch() {
  local data ref
  existing=''
  remote=''
  $replay && return 0
  existing=$(find_pr "$repo" "$branch")
  if [[ -n $existing ]]; then
    data=$(pr "$repo" "$existing")
    jq -e --arg b "$branch" --arg base "$base" '
      .headRefName==$b and .state=="OPEN" and .isDraft==false and .baseRefOid==$base
    ' <<<"$data" >/dev/null || stop "existing $branch PR changed or is not open on this base"
    remote=$(jq -er .headRefOid <<<"$data")
  else
    ref=$(network_read git "branch lookup" git_remote 30 -C "$clone" ls-remote --heads origin "refs/heads/$branch")
    remote=${ref%%[[:space:]]*}
  fi
  [[ -z $remote || $remote =~ ^[0-9a-f]{40}$ ]] || stop "invalid branch head"
}

# Git author/committer timestamps may differ. Compare every tree in the
# rebuilt series, including the coordinate before resealing. %P must be
# exactly one SHA at every step, so an extra merge parent cannot slip in.
verify_rebuild() {
  local actual=$1 expected=HEAD parent
  object "$clone" "$actual"
  while [[ $expected != "$base" ]]; do
    [[ $(git rev-parse "$actual^{tree}") == "$(git rev-parse "$expected^{tree}")" ]] ||
      stop "existing $branch differs from rebuilt tree"
    parent=$(git show -s --format=%P "$actual")
    [[ $parent =~ ^[0-9a-f]{40}$ ]] || stop "unexpected parents on $branch"
    actual=$parent
    expected=$(git show -s --format=%P "$expected")
    [[ $expected =~ ^[0-9a-f]{40}$ ]] || stop "unexpected local parents on $branch"
  done
  [[ $actual == "$base" ]] || stop "existing $branch has a different base"
}

expect_files() {
  local got want
  got=$(git diff --name-only --no-renames "$1" | sort)
  shift
  want=$(printf '%s\n' "$@" | sort)
  [[ $got == "$want" ]] || stop "unexpected file set (wanted $want, got $got)"
  [[ -z $(git ls-files --others --exclude-standard) ]] || stop "unexpected untracked files"
}
# Stage before running repository tests. The sandbox can write the checkout
# but the linked worktree's real index lives in the read-only clone.
stage_generated() {
  git add -u
  git diff --cached --check
  git write-tree
}

# Rehash from a fresh index so even a same-size edit with a restored mtime
# cannot ride the index stat cache. Never stage test output for commit.
verify_tree() {
  local index actual GIT_INDEX_FILE
  index=$(mktemp -d "$scratch/tree-XXXXXXXX") || stop "cannot create verification index"
  export GIT_INDEX_FILE=$index/index
  git read-tree HEAD || stop "cannot seed verification index"
  git add -u || stop "cannot rehash tracked files"
  actual=$(git write-tree) || stop "cannot read verification tree"
  [[ $actual == "$1" ]] || stop "tracked files changed during checks"
}

commit() {
  verify_tree "$2"
  [[ $(git write-tree) == "$2" ]] || stop "staged tree changed during checks"
  git commit -q -m "$1"
  log "$(git log -1 --format='%h %s')"
}
transient_pr_error() {
  local message=${2,,}
  [[ ! $message =~ http[[:space:]]+4[0-9]{2}([^0-9]|$) ]] || return 1
  case $1 in
  124 | 137) return 0 ;; # timeout, including its kill-after deadline
  1) [[ $message =~ (^|[[:space:]:])(eof|timeout|timed\ out|context\ deadline\ exceeded|connection\ reset\ by\ peer)($|[[:space:][:punct:]]) ||
    $message =~ http[[:space:]]+5[0-9]{2}([^0-9]|$) ]] ;;
  *) return 1 ;;
  esac
}

verify_retry_refs() {
  local head=$1 current
  current=$(main_sha "$repo") || exit "$?"
  [[ $current == "$base" ]] || stop "main advanced before retrying $branch"
  current=$(json api "repos/$repo/git/ref/heads/$branch") || exit "$?"
  jq -e --arg ref "refs/heads/$branch" --arg head "$head" \
    '.ref==$ref and .object.type=="commit" and .object.sha==$head' <<<"$current" >/dev/null ||
    stop "pushed branch changed before retrying $branch"
}

# The client can lose the response to a successful write. Reconcile all PR
# states immediately and again after backoff, even on the final attempt.
publish_pr() {
  local head=$1 url number delay attempt rc errors message again
  local -a backoff=(5 15) pauses
  for attempt in 1 2 3; do
    errors=$(mktemp)
    rc=0
    url=$(timeout -k 10 90 "$GH" pr create -R "$repo" --base main --head "$branch" \
      --title "$title" --body "$body" 2>"$errors") || rc=$?
    message=$(<"$errors")
    rm -f -- "$errors"
    if [[ -n $message ]]; then printf '%s\n' "$message" >&2; fi
    if [[ $rc == 0 && ${url##*/} =~ ^[1-9][0-9]*$ && $url == "https://github.com/$repo/pull/${url##*/}" ]]; then
      break
    fi
    log "PR creation unconfirmed for $branch (attempt $attempt/3, exit $rc), reconciling"
    # Partial stdout might be a lost success. Only retry a known transient
    # error with no output, and only after two confirmed empty lookups.
    again=false
    pauses=(0 2 4)
    if ((attempt < 3)) && [[ -z $url ]] && transient_pr_error "$rc" "$message"; then
      again=true
      pauses=(0 "${backoff[attempt - 1]}")
    fi
    for delay in "${pauses[@]}"; do
      if ((delay)); then
        sleep "$delay"
        # Ref reads can be slow. Look for a late PR after those reads.
        if $again; then verify_retry_refs "$head"; fi
      fi
      number=$(find_pr "$repo" "$branch") || exit "$?"
      [[ -z $number ]] || break
    done
    if [[ -n $number ]]; then
      url="https://github.com/$repo/pull/$number"
      break
    fi
    $again || retry "no confirmed PR for $branch"
    log "retrying PR creation for $branch after ${delay}s"
  done
  confirm_pr "$url" "$head"
}

# Both new and reused PRs cross this same boundary after the local build.
confirm_pr() {
  local url=$1 head=$2 current
  current=$(pr "$repo" "${url##*/}")
  jq -e --arg url "$url" --arg branch "$branch" --arg head "$head" --arg base "$base" '
        .state=="OPEN" and .isDraft==false and .url==$url and .headRefName==$branch and
        .headRefOid==$head and .baseRefOid==$base' <<<"$current" >/dev/null ||
    stop "published PR identity or base changed for $branch"
  printf '%s\t%s\t%s\n' "$url" "$head" "$base"
}
# The server may have accepted the pin before send-pack hung. Bound the
# whole process group and retry the same commit only after confirmed absence.
push_pin() {
  local head=$1 ref=refs/heads/$branch attempt rc current
  for attempt in 1 2; do
    rc=0
    git_remote 120 push origin "$head:$ref" || rc=$?
    case $rc in
    0) return 0 ;;
    124 | 137) log "push of $branch timed out (attempt $attempt/2), checking remote" ;;
    *) stop "push of $branch failed (exit $rc)" ;;
    esac

    if ((attempt == 1)); then sleep 5; fi
    verify_origin "$clone" "$repo"
    current=$(main_sha "$repo")
    [[ $current == "$base" ]] || stop "main advanced during push of $branch"
    rc=0
    current=$(git_remote 30 ls-remote --exit-code --heads origin "$ref") || rc=$?
    case $rc in
    0)
      [[ $current == "$head"$'\t'"$ref" ]] || stop "unexpected remote head for $branch"
      log "confirmed $branch at $head after push timeout"
      return 0
      ;;
    2) [[ -z $current ]] || retry "ambiguous branch lookup for $branch" ;;
    *) retry "could not confirm push of $branch" ;;
    esac
  done
  retry "push of $branch timed out twice and branch is still absent"
}

publish() {
  local tree current head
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
  if [[ $repo == "$CFG" ]]; then prepare_branch; fi
  if [[ -n $remote ]]; then
    verify_rebuild "$remote"
    head=$remote
    if [[ -n $existing ]]; then
      confirm_pr "https://github.com/$repo/pull/$existing" "$head"
      return
    fi
  else
    head=$(git rev-parse HEAD)
    verify_origin "$clone" "$repo"
    if [[ $repo == "$CFG" ]]; then
      push_pin "$head"
    else
      git_remote 120 push origin "HEAD:refs/heads/$branch" || stop "push of $branch failed"
    fi
  fi
  publish_pr "$head"
}
check() {
  check_times 1 "$@"
}
check_times() {
  local limit=$1 i rc result logfile=$scratch/check-$BASHPID.log
  shift
  for ((i = 1; i <= limit; i++)); do
    log "running $*"
    build_step "$@" >"$logfile" 2>&1 && break
    rc=$?
    grep -E '^(not ok|✖|release-check:|# fail|npm error code)' "$logfile" | cut -c1-180 | tail -12 >&2 || :
    if ((i == limit)); then child_failure "$rc" "check failed: $*"; fi
    log "$* failed (exit $rc), retrying once"
  done
  result=$(grep -E '^(# |ℹ )pass |^(joedesk_release_set|joe_slash_routing)=' "$logfile" | tail -1 || :)
  log "pass $* ${result#*pass }"
}
quick_checks() {
  # This is JoeDesk's only test dependency. Fail on lock drift until the
  # Nix fetchurl pin is reviewed alongside the new dependency set.
  local lock
  lock=$(git show "$base:test/package-lock.json" | sha256sum)
  [[ ${lock%% *} == 1f96d8766ccce7e7e6f6a6722e7c15e76c6ea15750697066e08b91782a695d6f ]] ||
    stop "review updated JoeDesk test dependencies"
  check npm install --prefix test --offline --ignore-scripts --no-save --no-audit --no-fund "${JD_YAML_TARBALL:?}"
  check npm run check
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

# A clean environment alone would leave the systemd credential readable by
# same-UID repository code. Give builds a private /proc and an allowlist of
# mounts, with no /run, service home, daemon socket, helper or parent processes.
# Linked worktrees need read access to Git metadata. Only this checkout and
# private temporary storage are writable. Failure to create the sandbox is fatal.
build_step() (
  # Strip even the paths from the sandbox supervisor's initial environment.
  unset CREDENTIALS_DIRECTORY GH_TOKEN GITHUB_TOKEN JD_GH JD_GIT_CREDENTIAL_HELPER
  timeout -k 10 900 bwrap --die-with-parent --new-session --unshare-user --unshare-pid --unshare-net --unshare-ipc \
    --ro-bind /nix/store /nix/store \
    --ro-bind /bin/sh /bin/sh --ro-bind /usr/bin/env /usr/bin/env \
    --ro-bind /etc/hosts /etc/hosts \
    --dev /dev --proc /proc --tmpfs /run --tmpfs /tmp \
    --ro-bind "$JOE" "$JOE" --ro-bind "$NIX" "$NIX" \
    --ro-bind "$scratch" "$scratch" --bind "$PWD" "$PWD" --ro-bind "$PWD/.git" "$PWD/.git" \
    --chdir "$PWD" --clearenv \
    --setenv PATH "$PATH" --setenv HOME /tmp --setenv TZ "$TZ" --setenv TZDIR "$TZDIR" \
    --setenv npm_config_offline true --setenv GIT_CONFIG_NOSYSTEM 1 --setenv GIT_OPTIONAL_LOCKS 0 \
    --setenv NIX_REMOTE 'local?root=/tmp/nix-test' \
    --setenv NIX_CONFIG 'experimental-features = nix-command flakes' \
    -- "$@" </dev/null >&2
)
