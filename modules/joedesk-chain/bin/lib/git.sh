# shellcheck shell=bash
# Shared by the builders and the driver's post-merge verification.
verify_origin() {
  local url push
  url=$(git -C "$1" remote get-url --all origin) || return 1
  push=$(git -C "$1" remote get-url --push --all origin) || return 1
  [[ $url == "$push" && ($url == "https://github.com/$2" || $url == "https://github.com/$2.git") ]] || {
    echo "JD-STOP: unexpected HTTPS origin for $2" >&2
    return 1
  }
}

# Bound the whole transport process group. Clear earlier credential helpers,
# including clone-local configuration. No password in argv or config.
git_remote() {
  local seconds=$1
  shift
  GIT_CONFIG_COUNT=2 GIT_TERMINAL_PROMPT=0 \
    GIT_CONFIG_KEY_0=credential.helper GIT_CONFIG_VALUE_0='' \
    GIT_CONFIG_KEY_1=credential.https://github.com.helper GIT_CONFIG_VALUE_1="${JD_GIT_CREDENTIAL_HELPER:?}" \
    timeout -k 10 "$seconds" git "$@"
}

fetch_commit() {
  git_remote 180 -C "$1" fetch --no-tags --no-recurse-submodules \
    --no-write-fetch-head --refmap= origin "$2"
}

# %P includes all parents in order. %H rules out a tag peeling to another commit.
verify_merge_tree() {
  local clone=$1 sha=$2 base=$3 head=$4 tree actual
  tree=$(git --no-replace-objects -C "$clone" rev-parse --verify "$head^{tree}") || return 1
  actual=$(git --no-replace-objects -C "$clone" show -s --format='%H %P %T' "$sha") || return 1
  [[ $actual == "$sha $base $head $tree" ]]
}
