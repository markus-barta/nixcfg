#!/usr/bin/env bash
# OPS-846: git core.sshCommand on fleet servers (see nixcfg-secrets-access.nix).
# git runs: <this> [options] <user@host> "git-upload-pack '<path>'": the remote
# command is the last argument and the destination the one before it. Only a fetch
# of markus-barta/nixcfg-secrets from git@github.com gets this host's read-only
# deploy key; everything else runs plain ssh with the caller's own configuration.
set -u
remote=""
dest=""
for arg in "$@"; do
  dest=$remote
  remote=$arg
done
if [ "$dest" = "git@github.com" ]; then
  case "$remote" in
  "git-upload-pack '/markus-barta/nixcfg-secrets'" | \
    "git-upload-pack 'markus-barta/nixcfg-secrets'" | \
    "git-upload-pack '/markus-barta/nixcfg-secrets.git'" | \
    "git-upload-pack 'markus-barta/nixcfg-secrets.git'")
    # No fallback to the caller's keys: another deploy key (hausnetz on hsb0) would
    # authenticate and then be refused, which is harder to diagnose than this. Only
    # the pinned GitHub host key is trusted for this connection.
    # A missing -i file makes OpenSSH fall back to default identities; refuse instead,
    # and pass the key as IdentityFile so it is never silently dropped.
    if [ ! -r "@key@" ]; then
      echo "nixcfg-secrets-git-ssh: deploy key @key@ missing or unreadable (OPS-846)" >&2
      exit 1
    fi
    exec @ssh@ -F /dev/null -o IdentityFile=@key@ -o IdentitiesOnly=yes -o BatchMode=yes \
      -o UserKnownHostsFile=@knownHosts@ -o GlobalKnownHostsFile=/dev/null \
      -o StrictHostKeyChecking=yes "$@"
    ;;
  esac
fi
exec @ssh@ "$@"
