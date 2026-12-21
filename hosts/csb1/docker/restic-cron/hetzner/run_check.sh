#!/bin/sh
set -u

RESTIC_BIN="${RESTIC_BIN:-/usr/local/bin/restic}"
SSMTP_BIN="${SSMTP_BIN:-ssmtp}"

message_file="$(mktemp)" || exit 70
trap 'rm -f "$message_file"' EXIT

echo 'Starting csb1 repository check.'
"$RESTIC_BIN" check --read-data >"$message_file" 2>&1
check_status="$?"

# Only run_backup.sh writes the report for Pharos. The mark left here makes the next
# backup report "repository check failed", and every one after it until a check passes.
# The mail below goes out at once.
mark=""
[ -z "${PHAROS_BACKUP_STATUS_FILE:-}" ] || mark="$(dirname "$PHAROS_BACKUP_STATUS_FILE")/repository-check-failed"
marked=0
if [ "$check_status" -eq 0 ]; then
  result="Repository check completed successfully."
  [ -z "$mark" ] || rm -f "$mark" || marked=70
else
  result="Repository check failed with exit status ${check_status}. Review the csb1 backup service."
  grep -Ei '^(Fatal|error):' "$message_file"
  [ -z "$mark" ] || (: >"$mark") || marked=70
fi
[ "$marked" -eq 0 ] || printf 'The result could not be marked for Pharos.\n' >&2

if [ -n "${MAIL_TO:-}" ]; then
  {
    printf 'To: %s\n' "$MAIL_TO"
    printf 'From: %s\n' "${MAIL_FROM:-$MAIL_TO}"
    printf 'Subject: Restic repository check csb1\n\n'
    printf '%s\n' "$result"
  } | "$SSMTP_BIN" "$MAIL_TO" || printf 'Repository-check notification delivery failed.\n' >&2
fi
printf '%s\n' "$result"

[ "$check_status" -eq 0 ] || exit "$check_status"
exit "$marked"
