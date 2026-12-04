#!/usr/bin/env bash
# OPS-846: print the store path of the private nixcfg-secrets input (locked in
# flake.lock): agenix ciphertexts plus secrets.nix / secrets-pq.nix at its root.
# CI prefetches it (.github/actions/nixcfg-secrets-input); locally Nix fetches it
# with your own GitHub access. Usage: SECRETS_DIR=$(bash tests/lib/secrets-dir.sh [repo])
set -euo pipefail
repo=${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}
nix eval --raw --no-update-lock-file "$repo#commonArgs.secretsDir"
