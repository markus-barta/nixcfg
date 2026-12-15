#!/usr/bin/env bash
# Description: Keep csb0 Restic execution fail-fast and its Pharos status truthful.
# Related PPM issue: NIX-294

set -euo pipefail

# Guard: macOS ships bash 3.2, where `set -e` does NOT abort on a failing
# bare `[[ ]]` — this script would report a FALSE PASS. CI runs bash 5.
if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf '%s: bash %s is too old -- set -e does not abort on a failing [[ ]], so this test would FALSELY PASS. Run under bash 5: nix run nixpkgs#bash -- %s\n' \
    "${0##*/}" "$BASH_VERSION" "$0" >&2
  exit 2
fi

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
compose="$repo_root/hosts/csb0/docker/compose-spec.nix"
backup_script="$repo_root/hosts/csb0/docker/restic-cron/hetzner/run_backup.sh"
check_script="$repo_root/hosts/csb0/docker/restic-cron/hetzner/run_check.sh"
cleanup_script="$repo_root/hosts/csb0/docker/restic-cron/hetzner/run_cleanup.sh"
supervisor="$repo_root/hosts/csb0/docker/restic-cron/hetzner/supervisor_restic.ini"

grep -Eq '^[[:space:]]+RESTIC_REPOSITORY =' "$compose"
if grep -q 'RESTIC_BACKUP_OPTIONS' "$compose" "$backup_script" "$check_script" "$cleanup_script"; then
  echo "packed Restic option strings are not allowed" >&2
  exit 1
fi
grep -Fq 'PHAROS_BACKUP_MODE=status-file' "$compose"
grep -Fq '/var/lib/csb0-docker/pharos-backup-status:/pharos-backup-status:ro' "$compose"
grep -Fq 'command=sh /usr/local/bin/run_backup.sh' "$supervisor"
if grep -Eq '(^|[[:space:]])eval([[:space:]]|$)' "$backup_script"; then
  echo "run_backup.sh must not use eval" >&2
  exit 1
fi

tmp_dir=$(mktemp -d)
cleanup() {
  find "$tmp_dir" -type f -delete
  find "$tmp_dir" -depth -type d -exec rmdir {} \; 2>/dev/null || true
}
trap cleanup EXIT

fake_restic="$tmp_dir/restic"
fake_ssmtp="$tmp_dir/ssmtp"
args_file="$tmp_dir/args"
status_file="$tmp_dir/status.json"

cat >"$fake_restic" <<'FAKE_RESTIC'
#!/bin/sh
printf '%s\n' "$@" >"$ARGS_FILE"
printf 'progress: error: unrelated output\n'
printf 'ERROR: backend unavailable\nFatal: upload failed\nWarning: file changed\n' >&2
exit "${RESTIC_TEST_EXIT:-0}"
FAKE_RESTIC
cat >"$fake_ssmtp" <<'FAKE_SSMTP'
#!/bin/sh
cat >"$MAIL_FILE"
exit "${MAIL_TEST_EXIT:-0}"
FAKE_SSMTP
chmod +x "$fake_restic" "$fake_ssmtp"

run_wrapper() {
  RESTIC_BIN="$fake_restic" \
    SSMTP_BIN="$fake_ssmtp" \
    JQ_BIN="$(command -v jq)" \
    ARGS_FILE="$args_file" \
    MAIL_FILE="$tmp_dir/mail" \
    RESTIC_TEST_EXIT="$1" \
    MAIL_TEST_EXIT="$2" \
    RESTIC_REPOSITORY="test-repository" \
    PHAROS_BACKUP_STATUS_FILE="$status_file" \
    MAIL_TO="operator@example.invalid" \
    MAIL_FROM="operator@example.invalid" \
    MAIL_SUBJECT="Restic test" \
    sh "$backup_script"
}

set +e
run_wrapper 23 0 >/dev/null 2>&1
failed_status=$?
set -e
[[ "$failed_status" == 23 ]]
jq -e '.state == "failed" and .last_attempt_state == "failed"' "$status_file" >/dev/null

# OPS-1063: only the selected Restic lines reach stdout. Both exits still
# report failure on csb0, with only the original summary in the email body.
for code in 3 12; do
  failed_status=0
  output=$(run_wrapper "$code" 0) || failed_status=$?
  [[ "$failed_status" == "$code" ]]
  summary="Backup failed with exit status $code. Review the csb0 backup service."
  diagnostics=$'ERROR: backend unavailable\nFatal: upload failed'
  if [[ "$code" == 3 ]]; then
    diagnostics=$'ERROR: backend unavailable\nWarning: file changed'
  fi
  [[ "$output" == "Starting csb0 backup."$'\n'"$diagnostics"$'\n'"$summary" ]]
  [[ "$(sed '1,/^$/d' "$tmp_dir/mail")" == "$summary" ]]
  jq -e '.state == "failed" and .last_attempt_state == "failed" and .summary == "restic backup failed"' "$status_file" >/dev/null
done

run_wrapper 0 71 >/dev/null 2>&1
jq -e '
  .state == "healthy"
  and .last_attempt_state == "succeeded"
  and (.last_success_at | type == "number")
' "$status_file" >/dev/null

[[ "$(sed -n '1p' "$args_file")" == "backup" ]]
# OPS-529: every path the script backs up must also be mounted, or restic fails on it at 01:30.
for path in /backup/var/lib/docker/volumes /backup/var/lib/joe-board /backup/var/lib/csb0-docker /backup/home /backup/root /backup/etc; do
  grep -Fxq -- "$path" "$args_file"
  grep -Fq "\"${path#/backup}:$path:ro\"" "$compose"
done
# The store's atomic-write temp files vanish mid-scan (restic exit 3). Anchored, so no other .next is skipped.
grep -Fxq -- '/backup/var/lib/joe-board/*.next' "$args_file"
if grep -Fxq -- '-r' "$args_file" || grep -Fxq -- 'test-repository' "$args_file"; then
  echo "repository configuration leaked into Restic positional arguments" >&2
  exit 1
fi

run_check_wrapper() {
  RESTIC_BIN="$fake_restic" \
    SSMTP_BIN="$fake_ssmtp" \
    JQ_BIN="$(command -v jq)" \
    ARGS_FILE="$args_file" \
    MAIL_FILE="$tmp_dir/mail" \
    RESTIC_TEST_EXIT="$1" \
    MAIL_TEST_EXIT="$2" \
    RESTIC_REPOSITORY="test-repository" \
    PHAROS_BACKUP_STATUS_FILE="$status_file" \
    MAIL_TO="operator@example.invalid" \
    MAIL_FROM="operator@example.invalid" \
    sh "$check_script"
}

set +e
run_check_wrapper 31 0 >/dev/null 2>&1
failed_check_status=$?
set -e
[[ "$failed_check_status" == 31 ]]
jq -e '.state == "failed" and .last_check_state == "failed"' "$status_file" >/dev/null

run_check_wrapper 0 71 >/dev/null 2>&1
jq -e '.state == "healthy" and .last_check_state == "passed"' "$status_file" >/dev/null
[[ "$(sed -n '1p' "$args_file")" == "check" ]]

echo "csb0_restic_wrapper=passed"
