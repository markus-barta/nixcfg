#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
audit=${SECRETS_AUDIT_UNDER_TEST:-"$repo_root/scripts/secrets-audit.sh"}
fixture_root=$(mktemp -d)
fixture_repo="$fixture_root/nixcfg-secrets" # OPS-846: flat layout, secrets.nix at the top

cleanup() {
  chmod -R u+w "$fixture_root"
  rm -rf -- "$fixture_root"
}
trap cleanup EXIT

mkdir -p "$fixture_repo"
git -C "$fixture_repo" init --quiet
: >"$fixture_repo/fixture.age"

write_declarations() {
  printf '%s\n' \
    '{' \
    '  "fixture.age".publicKeys = [ ];' \
    "$1" \
    '}' >"$fixture_repo/secrets.nix"
}

write_declarations '  # documented wildcard: services/*/credential.age'
wildcard_output=$(cd "$fixture_repo" && env -u SECRETS_DIR bash "$audit" --quiet)
if [[ -n "$wildcard_output" ]]; then
  printf 'secrets_audit_comments=failed reason=line_comment_produced_output\n' >&2
  exit 1
fi

write_declarations '  /* real block comment */'
block_output=""
block_status=0
block_output=$(cd "$fixture_repo" && env -u SECRETS_DIR bash "$audit" --quiet 2>&1) || block_status=$?
if [[ $block_status -ne 2 ]]; then
  printf 'secrets_audit_comments=failed reason=block_comment_status status=%s\n' \
    "$block_status" >&2
  exit 1
fi
if [[ "$block_output" != *'secrets.nix uses block comments'* ]]; then
  printf 'secrets_audit_comments=failed reason=block_comment_verdict\n' >&2
  exit 1
fi

# OPS-846: the host runbooks (runbook-secrets/<host>.age, not agenix) are never undeclared drift.
mkdir -p "$fixture_repo/runbook-secrets"
: >"$fixture_repo/runbook-secrets/hsb0.age"
write_declarations ''
runbook_status=0
runbook_output=$(cd "$fixture_repo" && env -u SECRETS_DIR bash "$audit" --quiet 2>&1) || runbook_status=$?
if [[ $runbook_status -ne 0 || -n "$runbook_output" ]]; then
  printf 'secrets_audit_comments=failed reason=runbook_reported status=%s\n' "$runbook_status" >&2
  exit 1
fi
# ...while any other undeclared .age file still is.
: >"$fixture_repo/stray.age"
stray_status=0
(cd "$fixture_repo" && env -u SECRETS_DIR bash "$audit" --quiet >/dev/null 2>&1) || stray_status=$?
if [[ $stray_status -eq 0 ]]; then
  printf 'secrets_audit_comments=failed reason=stray_not_reported\n' >&2
  exit 1
fi

printf 'secrets_audit_comments=passed fixtures=4 payloads_read=0\n'
