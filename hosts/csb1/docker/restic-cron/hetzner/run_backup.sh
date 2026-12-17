#!/bin/sh
set -u

RESTIC_BIN="${RESTIC_BIN:-/usr/local/bin/restic}"
SSMTP_BIN="${SSMTP_BIN:-ssmtp}"
partial_summary="snapshot saved; some files changed or were unreadable during backup"

write_pharos_backup_status() {
  restic_status="$1"
  message_file="$2"
  status_file="${PHAROS_BACKUP_STATUS_FILE:-}"
  [ -n "$status_file" ] || return 0

  status_dir="$(dirname "$status_file")"
  mkdir -p "$status_dir" || return 1
  now="$(date -u +%s)"
  run_state="failed"

  # Restic 0.15.2 saved a snapshot on exit 3. Report partial coverage.
  if [ "$restic_status" -eq 0 ]; then
    state="healthy"
    summary="last backup succeeded"
    run_state="succeeded"
  elif [ "$restic_status" -eq 3 ]; then
    state="warning"
    summary="$partial_summary"
    run_state="succeeded"
  # Match repository diagnostics only, never filenames or source read errors.
  elif grep -Eiq '^(Fatal: )?(unable to create lock in backend: )?repository is already locked(:| |$)' "$message_file"; then
    state="warning"
    summary="restic repository locked"
  elif grep -Eiq '^(Fatal: )?(unable to open config file:|please specify repository location |repository does not exist$)' "$message_file"; then
    state="missing"
    summary="restic repository missing"
  elif grep -Eiq '^(Fatal: )?(wrong password or no key found|an empty password is not a password|authentication failed)$' "$message_file"; then
    state="failed"
    summary="restic authentication failed"
  else
    state="failed"
    summary="restic backup failed"
  fi

  # run_check.sh leaves this mark; only a passed check removes it.
  if [ "$state" = healthy ] && [ -e "$status_dir/repository-check-failed" ]; then
    state="failed"
    summary="repository check failed"
  fi

  tmp_file="${status_file}.tmp"
  {
    printf '{\n'
    printf '  "id": "restic-cron-hetzner",\n'
    printf '  "label": "Restic Hetzner",\n'
    printf '  "engine": "restic",\n'
    printf '  "state": "%s",\n' "$state"
    printf '  "configured": "enabled",\n'
    printf '  "summary": "%s",\n' "$summary"
    printf '  "target_label": "off-box repository",\n'
    printf '  "repository_id": "restic-cron-hetzner",\n'
    printf '  "schedule": "daily",\n'
    printf '  "last_attempt_at": %s,\n' "$now"
    printf '  "last_attempt_state": "%s"' "$run_state"
    if [ "$run_state" = succeeded ]; then
      printf ',\n  "last_success_at": %s\n' "$now"
    else
      printf '\n'
    fi
    printf '}\n'
  } >"$tmp_file" && mv "$tmp_file" "$status_file"
}

echo 'Do backup...'
# HAUSV-918: the retired application's data is static after the operator stop.
# Retain both hausv-org and hausv-org-backup-snapshot via the parent include.
# Complete the handoff before the next 01:30 run; restore the live-directory
# exclusion before any rollback that leaves the application writing again.
message_file="$(mktemp)" || exit 70
trap 'rm -f "$message_file"' EXIT

# Keep the raw volumes and published recovery points. Never save a partial
# dump left by a failed service or a persistent timer catching up at boot.
set -- --exclude '*/cache/*' --exclude '*.log*'
for db in aeon hausv docmost paperless zitadel; do
  set -- "$@" --exclude "/backup/var/lib/csb1-docker/.$db-postgres-backup-snapshot.staging"
done

# shellcheck disable=SC2086 # RESTIC_BACKUP_OPTIONS is a list of flags.
"$RESTIC_BIN" ${RESTIC_BACKUP_OPTIONS:-} --host csb1 backup "$@" \
  /backup/var/lib/docker/volumes /backup/var/lib/csb1-docker /backup/home /backup/root /backup/etc \
  >"$message_file" 2>&1
restic_status="$?"

status_write=0
write_pharos_backup_status "$restic_status" "$message_file" || status_write="$?"
case "$restic_status" in
0) result="Backup completed successfully." ;;
3)
  grep -Ei '^(error|warning):' "$message_file"
  result="Warning: $partial_summary."
  ;;
*)
  grep -Ei '^(Fatal|error):' "$message_file"
  result="Backup failed with exit status $restic_status. Review the csb1 backup service."
  ;;
esac
printf '%s\n' "$result"
if [ -n "${MAIL_TO:-}" ]; then
  {
    printf 'To: %s\n' "$MAIL_TO"
    printf 'From: %s\n' "${MAIL_FROM:-$MAIL_TO}"
    printf 'Subject: %s\n\n' "${MAIL_SUBJECT:-Restic backup report}"
    printf '%s\n' "$result"
  } | "$SSMTP_BIN" "$MAIL_TO" || printf 'Backup notification delivery failed.\n' >&2
fi

[ "$restic_status" -eq 0 ] || exit "$restic_status"
[ "$status_write" -eq 0 ] || exit 70
exit 0
