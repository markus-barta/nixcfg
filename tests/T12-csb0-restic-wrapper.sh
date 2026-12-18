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

# OPS-1100: csb0 and csb1 each clean up and check their own repository.
for host in csb0 csb1; do
  for code in 0 9; do
    failed_status=0
    output=$(RESTIC_BIN="$fake_restic" SSMTP_BIN="$fake_ssmtp" ARGS_FILE="$args_file" MAIL_FILE="$tmp_dir/mail" \
      RESTIC_TEST_EXIT="$code" RESTIC_CLEANUP_KEEP_DAILY=7 RESTIC_CLEANUP_KEEP_WEEKLY=5 \
      RESTIC_CLEANUP_KEEP_MONTHLY=12 RESTIC_CLEANUP_KEEP_YEARLY=3 \
      sh "$repo_root/hosts/$host/docker/restic-cron/hetzner/run_cleanup.sh") || failed_status=$?
    [[ "$failed_status" == "$code" ]]
    [[ "$output" == "Starting $host repository cleanup."* ]]
  done
  [[ "$(sed -n '1p' "$args_file")" == "forget" ]]
  grep -Fxq -- '--prune' "$args_file"
  for option in '--keep-last 12' '--keep-daily 7' '--keep-weekly 5' '--keep-monthly 12' '--keep-yearly 3'; do
    grep -Fq -- "$option" <(paste -sd' ' "$args_file")
  done
done
# NIX-584: the classic Paimos freeze stays (csb1 is checked last above).
grep -Fq -- '--keep-tag classic-final' <(paste -sd' ' "$args_file")

# csb1's image has no jq: run its real backup wrapper for the status file, then its check.
csb1_dir="$repo_root/hosts/csb1/docker/restic-cron/hetzner"
run_csb1() {
  RESTIC_BIN="$fake_restic" SSMTP_BIN="$fake_ssmtp" JQ_BIN=false ARGS_FILE="$args_file" MAIL_FILE="$tmp_dir/mail" \
    RESTIC_TEST_EXIT="$2" PHAROS_BACKUP_STATUS_FILE="$status_file" sh "$csb1_dir/$1" >/dev/null 2>&1
}
state() { jq -r '.state + ": " + .summary' "$status_file"; }
good='healthy: last backup succeeded'
bad='failed: repository check failed'
run_csb1 run_backup.sh 0
before=$(jq -S . "$status_file")
run_csb1 run_check.sh 0
[[ "$(jq -S . "$status_file")" == "$before" ]]
grep -Fxq -- '--read-data' "$args_file"
# The report follows with the next backup and stays until a check passes.
for _ in 1 2; do
  for _ in 1 2; do
    failed_status=0
    run_csb1 run_check.sh 31 || failed_status=$?
    [[ "$failed_status" == 31 ]]
    run_csb1 run_backup.sh 0
    [[ "$(state)" == "$bad" ]]
    jq -e '.last_attempt_state == "succeeded" and .last_success_at > 0' "$status_file" >/dev/null
  done
  run_csb1 run_check.sh 0
  run_csb1 run_backup.sh 0
  [[ "$(state)" == "$good" ]]
done
# A failed or partial backup keeps its own report, whatever the checks around it say.
for code in 3 12; do
  for check in 0 31; do
    run_csb1 run_check.sh "$check" || true
    run_csb1 run_backup.sh "$code" || true
    own=$(state)
    [[ "$own" != "$good" && "$own" != "$bad" ]]
    run_csb1 run_check.sh "$check" || true
    [[ "$(state)" == "$own" ]]
  done
done
run_csb1 run_check.sh 0
run_csb1 run_backup.sh 0
# The mark cannot be written: restic's own result still counts and is mailed.
run_csb1 run_backup.sh 0
mkdir "$tmp_dir/repository-check-failed"
: >"$tmp_dir/mail"
failed_status=0
MAIL_TO=a@example.invalid run_csb1 run_check.sh 31 || failed_status=$?
[[ "$failed_status" == 31 ]]
grep -Fq 'exit status 31' "$tmp_dir/mail"
failed_status=0
run_csb1 run_check.sh 0 || failed_status=$?
[[ "$failed_status" == 70 ]]
rmdir "$tmp_dir/repository-check-failed"
# What went wrong is in the container log, without file contents.
for job in run_check.sh run_cleanup.sh; do
  output=$(RESTIC_BIN="$fake_restic" SSMTP_BIN="$fake_ssmtp" ARGS_FILE="$args_file" MAIL_FILE="$tmp_dir/mail" RESTIC_TEST_EXIT=1 \
    RESTIC_CLEANUP_KEEP_DAILY=7 RESTIC_CLEANUP_KEEP_WEEKLY=5 RESTIC_CLEANUP_KEEP_MONTHLY=12 RESTIC_CLEANUP_KEEP_YEARLY=3 \
    sh "$csb1_dir/$job") || true
  grep -Fxq 'Fatal: upload failed' <<<"$output"
done

echo "csb0_restic_wrapper=passed"
