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
history=.local/share/inspr/codex/admin/thread_history_1.sqlite                                        # a file, not a folder
mkdir -p "$home"/{.aeon,.codex,.mtplx/models,.npm,go} "$home"/Code/{.worktrees,aeon-worktrees,nixcfg} # nixcfg-worktrees is missing
mkdir -p "$home/${history%/*}/sessions"                                                               # sessions stay in the backup
: >"$home/$history"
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
calls=$(printf 'tmutil addexclusion %s\n' "$home"/{.codex,"$history",.mtplx/models,.npm,Code/.worktrees,Code/aeon-worktrees,go})
if [ "$(exclude 0)" != "$calls"$'\nswitch goes on' ]; then
  printf 'T148 failed: Time Machine exclusions on mbp2607\n  expected: %s\n  actual:   %s\n' "$calls" "$(exclude 0)" >&2
  exit 1
fi
if [ -e "$home/Code/nixcfg-worktrees" ]; then
  echo 'T148 failed: the exclusion step created a missing folder' >&2
  exit 1
fi
refused=$(exclude 80) || true
if [ "$(grep -c '^time-machine: could not leave out' <<<"$refused")" != 7 ] || [ "${refused##*$'\n'}" != 'switch goes on' ]; then
  printf 'T148 failed: a refusal by tmutil must be named and must not stop the switch\n%s\n' "$refused" >&2
  exit 1
fi
printf 'T148 ok: %s; 7 of 7 existing paths left out of Time Machine\n' "$actual"
