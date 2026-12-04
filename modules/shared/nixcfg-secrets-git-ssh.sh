#!/usr/bin/env bash
# OPS-846: git core.sshCommand on fleet servers (see nixcfg-secrets-access.nix).
# git runs: <this> [options] <host> "git-upload-pack '<path>'"; the remote command is
# the last argument. Only a fetch of markus-barta/nixcfg-secrets gets this host's
# read-only deploy key; everything else runs plain ssh with the caller's own config.
set -u
remote=""
for arg in "$@"; do remote=$arg; done
case "$remote" in
"git-upload-pack '/markus-barta/nixcfg-secrets'" | \
  "git-upload-pack 'markus-barta/nixcfg-secrets'" | \
  "git-upload-pack '/markus-barta/nixcfg-secrets.git'" | \
  "git-upload-pack 'markus-barta/nixcfg-secrets.git'")
  # No fallback to the caller's keys: another deploy key (hausnetz on hsb0) would
  # authenticate and then be refused, which is harder to diagnose than this.
  exec @ssh@ -F /dev/null -i @key@ -o IdentitiesOnly=yes -o BatchMode=yes \
    -o UserKnownHostsFile=@knownHosts@ -o StrictHostKeyChecking=yes "$@"
  ;;
esac
exec @ssh@ "$@"
