#!/usr/bin/env bash
# T137 (OPS-846): nixcfg is public; agenix ciphertexts and their rules live only in the
# private repository markus-barta/nixcfg-secrets. Fail if any other .age file, a secrets/
# directory or a rules file comes back into this repository's tracked tree, or if a
# module reads a repository-local secrets path again.
set -euo pipefail
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fail() {
  echo "T137: $*" >&2
  exit 1
}

# Known exception, not agenix: the per-host encrypted sysop runbooks
# (hosts/<host>/runbook-secrets.age, scripts/runbook-secrets.sh). Whether they move to
# nixcfg-secrets too is a separate decision (OPS-846 follow-up); nothing else may appear.
tracked_age=$(git -C "$repo" ls-files -- '*.age' | grep -vxE 'hosts/[a-z0-9-]+/runbook-secrets\.age' || true)
[ -z "$tracked_age" ] || fail "tracked .age files (move them to nixcfg-secrets): $(tr '\n' ' ' <<<"$tracked_age")"
git -C "$repo" ls-files --error-unmatch secrets >/dev/null 2>&1 && fail "secrets/ is tracked again"
for rules in secrets.nix .agenix.toml; do
  git -C "$repo" ls-files --error-unmatch "$rules" >/dev/null 2>&1 && fail "$rules is tracked again (rules live in nixcfg-secrets)"
done
# Evaluated code must take files from the private input (secretPath / secretsDir), never
# from a repository-local ./secrets or ../secrets path. Comment lines are ignored.
local_pattern='(\.\.?/)+secrets([^A-Za-z0-9_-]|$)'
# Self-check: the pattern catches the canonical regressions and nothing legitimate.
for bad in 'secretsDir ? ../../secrets,' 'secretsDir = ../../secrets;' 'file = ./secrets/foo.age;' \
  'file = ../../secrets + "/x.age";' '[ (../../secrets/x.age) ]' 'x = ../secrets'; do
  grep -qE "$local_pattern" <<<"$bad" || fail "pattern misses: $bad"
done
# shellcheck disable=SC2016 # literal Nix interpolation in a fixture string
for good in 'file = secretPath "x.age";' 'p = "${secretsDir}/x.age";' 'f = /run/secrets/x;' \
  'import ../lib/secrets-dir.nix' 'path = "/run/agenix/x";'; do
  if grep -qE "$local_pattern" <<<"$good"; then fail "pattern wrongly matches: $good"; fi
done
local_refs=$(git -C "$repo" grep -nE "$local_pattern" -- '*.nix' | grep -vE '^[^:]+:[0-9]+:[[:space:]]*#' || true)
[ -z "$local_refs" ] || fail "repository-local secrets paths in Nix code:
$local_refs"
echo "T137 ok: no ciphertext, rules or local secrets paths in nixcfg"
