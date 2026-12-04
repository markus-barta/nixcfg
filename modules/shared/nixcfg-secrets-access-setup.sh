#!/usr/bin/env bash
# OPS-846: create this server's read-only deploy key for markus-barta/nixcfg-secrets.
# Runs from activation as its own process, so errexit holds even though activation
# treats a failure as a warning. Idempotent: an existing private key is kept; the
# public half is always re-derived from it, so the two can never disagree.
set -euo pipefail
state_dir=@stateDir@
owner=@owner@
key="$state_dir/deploy_ed25519"
group=$(id -gn "$owner")
install -d -m 0700 -o "$owner" -g "$group" "$state_dir"
if [ ! -e "$key" ]; then
  tmp=$(mktemp -d "$state_dir/.new.XXXXXX")
  @sshKeygen@ -q -t ed25519 -N "" -C "@comment@" -f "$tmp/key"
  # -n: never replace a key another run installed meanwhile.
  mv -n "$tmp/key" "$key"
  rm -f -- "$tmp/key" "$tmp/key.pub"
  rmdir -- "$tmp"
fi
chown "$owner:$group" "$key"
chmod 0400 "$key"
pub_tmp=$(mktemp "$state_dir/.pub.XXXXXX")
@sshKeygen@ -y -f "$key" >"$pub_tmp"
chmod 0444 "$pub_tmp"
chown "$owner:$group" "$pub_tmp"
mv -f "$pub_tmp" "$key.pub"
