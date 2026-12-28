#!/usr/bin/env bash
# mbp2607's Home Manager configuration. Eval-only: nothing is built.
# OPS-424: Nix programs use the root certificates of the pinned nixpkgs, not the old bundle of the
#   default profile.
# OPS-305, OPS-539: package caches, agent worktrees and Codex's state are left out of Time Machine. The
#   activation step runs here on a stand-in home with a stand-in for tmutil.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# shellcheck disable=SC2016 # Nix string interpolation, not shell expansion.
evaluated=$(nix eval --raw '.#homeConfigurations."markus@mbp2607"' --apply '
  { config, pkgs, ... }:
  "${config.home.sessionVariables.NIX_SSL_CERT_FILE or "unset"} "
  + (if builtins.elem pkgs.cacert.outPath (map toString config.home.packages) then "installed" else "not installed")
  + "\n"
  + (config.home.activation.timeMachineExclusions or { data = "echo no exclusions declared"; }).data
')
actual=${evaluated%%$'\n'*}
exclusions=${evaluated#*$'\n'}
expected='/Users/markus/.nix-profile/etc/ssl/certs/ca-bundle.crt installed'
if [ "$actual" != "$expected" ]; then
  printf 'T148 failed: NIX_SSL_CERT_FILE and pkgs.cacert on mbp2607\n  expected: %s\n  actual:   %s\n' "$expected" "$actual" >&2
  exit 1
fi

home=$(mktemp -d)
trap 'python3 -c "import shutil, sys; shutil.rmtree(sys.argv[1])" "$home"' EXIT
codex=.local/share/inspr/codex
# In the order of the configuration. Every one of them must be handed to tmutil.
left_out=(
  .codex .config/colima .config/cursor/chats .grok/sessions .lmstudio/extensions
  "$codex"/admin/{cache,thread_history_1.sqlite}
  "$codex"/agentone/{cache,thread_history_1.sqlite}
  "$codex"/markus/{cache,thread_history_1.sqlite}
  .mtplx/{models,session-bank} .npm
  Code/{.worktrees,aeon-worktrees,yue2-comfyui/ComfyUI/models} go
)
# These stay in the backup: the exact list of calls below fails when one of them is handed to tmutil.
stays=(.aeon .claude/projects "$codex"/{admin,agentone,markus}/sessions Code/nixcfg Code/yue2-comfyui/workflows)
for path in "${left_out[@]}" "${stays[@]}"; do # Code/nixcfg-worktrees is missing
  case $path in
  *.sqlite) mkdir -p "$home/${path%/*}" && : >"$home/$path" ;; # a file, not a folder
  *) mkdir -p "$home/$path" ;;
  esac
done
exclusions=${exclusions//\/Users\/markus\//$home/}
exclusions=${exclusions//\/usr\/bin\/tmutil/tmutil}
# $1: exit code of the stand-in tmutil. Prints its calls and what a switch would show.
exclude() {
  # shellcheck disable=SC2329 # Called by the activation step.
  (
    set -eu -o pipefail
    code=$1
    run() { "$@"; }
    tmutil() {
      printf 'tmutil %s\n' "$*"
      return "$code"
    }
    eval "$exclusions"
    echo 'switch goes on'
  )
}
calls=$(printf 'tmutil addexclusion %s\n' "${left_out[@]/#/$home/}")
if [ "$(exclude 0)" != "$calls"$'\nswitch goes on' ]; then
  printf 'T148 failed: Time Machine exclusions on mbp2607\n  expected: %s\n  actual:   %s\n' "$calls" "$(exclude 0)" >&2
  exit 1
fi
if [ -e "$home/Code/nixcfg-worktrees" ]; then
  echo 'T148 failed: the exclusion step created a missing folder' >&2
  exit 1
fi
refused=$(exclude 80) || true
if [ "$(grep -c '^time-machine: could not leave out' <<<"$refused")" != "${#left_out[@]}" ] || [ "${refused##*$'\n'}" != 'switch goes on' ]; then
  printf 'T148 failed: a refusal by tmutil must be named and must not stop the switch\n%s\n' "$refused" >&2
  exit 1
fi
printf 'T148 ok: %s; %s paths left out of Time Machine\n' "$actual" "${#left_out[@]}"
