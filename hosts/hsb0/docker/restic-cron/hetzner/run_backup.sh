#!/bin/sh
set -u

before=${1:-}

RESTIC_BIN="${RESTIC_BIN:-/usr/local/bin/restic}"
JQ_BIN="${JQ_BIN:-jq}"
SSMTP_BIN="${SSMTP_BIN:-ssmtp}"

write_pharos_backup_status() {
  restic_status="$1"
  message_file="$2"
  status_file="${PHAROS_BACKUP_STATUS_FILE:-}"
  [ -n "$status_file" ] || return 0

  status_dir="$(dirname "$status_file")"
  mkdir -p "$status_dir" || return 1
  now="$(date -u +%s)"
  state="failed"
  summary="restic backup failed"
  run_state="failed"

  last_success="null"
  last_check_at="null"
  last_check_state=""
  if [ -s "$status_file" ]; then
    previous_success="$($JQ_BIN -er '.last_success_at | select(type == "number")' "$status_file" 2>/dev/null)" || previous_success=""
    previous_check_at="$($JQ_BIN -er '.last_check_at | select(type == "number")' "$status_file" 2>/dev/null)" || previous_check_at=""
    previous_check_state="$($JQ_BIN -er '.last_check_state | select(type == "string")' "$status_file" 2>/dev/null)" || previous_check_state=""
    [ -z "$previous_success" ] || last_success="$previous_success"
    [ -z "$previous_check_at" ] || last_check_at="$previous_check_at"
    last_check_state="$previous_check_state"
  fi
  # Restic 0.15.2 saves a snapshot on exit 3, even if some files were unreadable.
  if [ "$restic_status" -eq 0 ] || [ "$restic_status" -eq 3 ]; then
    last_success="$now"
    run_state="succeeded"
    if [ "$last_check_state" = "failed" ]; then
      state="failed"
      summary="repository check failed"
    elif [ "$restic_status" -eq 3 ]; then
      state="warning"
      summary="$partial_summary"
      if [ -z "$recent_export" ]; then
        summary="$summary; no recent Hausnetz export"
      fi
    elif [ -z "$recent_export" ]; then
      state="warning"
      summary="no recent Hausnetz export"
    else
      state="healthy"
      summary="last backup succeeded"
    fi
  # Match repository diagnostics at line start. Source paths and read errors
  # can contain words like "lock", "password" and "permission denied".
  elif grep -Eiq '^(Fatal: )?(unable to create lock in backend: )?repository is already locked(:| |$)' "$message_file"; then
    state="warning"
    summary="restic repository locked"
  elif grep -Eiq '^(Fatal: )?(unable to open config file:|please specify repository location |repository does not exist$)' "$message_file"; then
    state="missing"
    summary="restic repository missing"
  elif grep -Eiq '^(Fatal: )?(wrong password or no key found|an empty password is not a password|authentication failed)$' "$message_file"; then
    summary="restic authentication failed"
  fi

  tmp_file="$(mktemp "${status_file}.tmp.XXXXXX")" || return 1
  # shellcheck disable=SC2016 # jq variables are expanded by jq, not the shell.
  if ! "$JQ_BIN" -n \
    --arg state "$state" \
    --arg summary "$summary" \
    --arg run_state "$run_state" \
    --arg last_check_state "$last_check_state" \
    --argjson now "$now" \
    --argjson last_success "$last_success" \
    --argjson last_check_at "$last_check_at" \
    '({
      id: "restic-cron-hetzner",
      label: "Restic Hetzner",
      engine: "restic",
      state: $state,
      configured: "enabled",
      summary: $summary,
      target_label: "off-box repository",
      repository_id: "restic-cron-hetzner",
      schedule: "daily",
      last_attempt_at: $now,
      last_attempt_state: $run_state
    }
    + (if $last_success == null then {} else {last_success_at: $last_success} end)
    + (if $last_check_at == null then {} else {last_check_at: $last_check_at} end)
    + (if $last_check_state == "" then {} else {last_check_state: $last_check_state} end))' \
    >"$tmp_file"; then
    rm -f "$tmp_file"
    return 1
  fi
  chmod 0644 "$tmp_file"
  mv "$tmp_file" "$status_file"
}

send_report() {
  result="$1"
  [ -n "${MAIL_TO:-}" ] || return 0
  {
    printf 'To: %s\n' "$MAIL_TO"
    printf 'From: %s\n' "${MAIL_FROM:-$MAIL_TO}"
    printf 'Subject: %s\n\n' "${MAIL_SUBJECT:-Restic backup report}"
    printf '%s\n' "$result"
  } | "$SSMTP_BIN" "$MAIL_TO"
}

# Restic prunes excluded directories. Skip Docker's other children so the
# volumes dataset stays reachable, even when Docker adds new storage drivers.
set -- --exclude '/backup/var/lib/docker/.*'
for entry in /backup/var/lib/docker/*; do
  [ "$entry" != /backup/var/lib/docker/volumes ] || continue
  [ -e "$entry" ] || [ -L "$entry" ] || continue
  set -- "$@" --exclude "$entry"
done

# Host identities and application credentials, including archived config copies.
set -- "$@" \
  --exclude '/backup/var/lib/nixcfg-secrets-access' \
  --exclude '/backup/var/lib/tailscale' \
  --exclude '/backup/var/lib/systemd/credential.secret' \
  --exclude '/backup/var/lib/samba/private' \
  --exclude '/backup/var/lib/private/AdGuardHome/AdGuardHome.yaml' \
  --exclude '/backup/var/lib/private/AdGuardHome/data/sessions.db' \
  --exclude '/backup/var/lib/AdGuardHome/AdGuardHome.yaml' \
  --exclude '/backup/var/lib/AdGuardHome/data/sessions.db' \
  --exclude '/backup/var/lib/docker/volumes/fleetcom-agent-bridge-keys/_data/private.pem' \
  --exclude '/backup/var/lib/speedtest-tracker/keys/cert.key' \
  --exclude '/backup/var/lib/archive/openclaw-*.tar.zst' \
  --exclude '/backup/home/*/backups/speedtest-tracker/pre-app-key-*/config.tar.gz' \
  --exclude '/backup/home/*/docker/smtp/variables.env'

for base in /backup/var/lib /backup/home /backup/root; do
  set -- "$@" --exclude "$base/**/Plex Media Server/Preferences.xml"
done

for home in '/backup/home/*' /backup/root; do
  # Keep .ssh traversable. Restic applies exceptions after the blanket exclude.
  # Exclude descendants last in case an allowed name is itself a directory.
  set -- "$@" \
    --exclude "$home/.ssh/*" \
    --exclude "!$home/.ssh/config" \
    --exclude "!$home/.ssh/known_hosts*" \
    --exclude "!$home/.ssh/authorized_keys" \
    --exclude "!$home/.ssh/*.pub" \
    --exclude "$home/.ssh/*/*" \
    --exclude "$home/.secrets" \
    --exclude "$home/.codex/auth.json" \
    --exclude "$home/.config/codexbar/config.json" \
    --exclude "$home/.docker/.token_seed" \
    --exclude "$home/.docker/config.json" \
    --exclude "$home/.local/share/atuin/key"
done

# The daily login budget of the paper gateway (OPS-1127). An old copy could allow another login
# with the owner's real-money account; without the file the gateway stays off.
set -- "$@" --exclude '/backup/var/lib/ib-gateway-session'

# Scope development caches to home directories, including nested projects.
for base in /backup/home /backup/root; do
  for cache in .cache .npm .cargo/registry node_modules .local/share/Trash go/pkg/mod; do
    set -- "$@" --exclude "$base/**/$cache"
  done
done

# DynamicUser stores the data in private/. Cover both spellings in case the
# service moves to a real directory. Never relax the login filters on recovery.
for hausnetz in /backup/var/lib/private/hausnetz /backup/var/lib/hausnetz; do
  set -- "$@" \
    --exclude "$hausnetz/**/fritzbox-source.json*" \
    --exclude "$hausnetz/**/.fritzbox-source-*" \
    --exclude "$hausnetz/**/ai-assist.json*" \
    --exclude "$hausnetz/**/.ai-assist-*" \
    --exclude "$hausnetz/**/.mesh-follow-*" \
    --exclude "$hausnetz/**/.leases-*" \
    --exclude "$hausnetz/**/*.tmp" \
    --exclude "$hausnetz/**/*.lock"
  if [ ! -e "$hausnetz/.import-commit" ]; then
    set -- "$@" --exclude "$hausnetz/**/.import-stage" --exclude "$hausnetz/**/.import-prev"
  fi
done

# Atomic publishes can disappear between Restic's scan and read (exit 3).
# Keep final state, committed pair-* directories and unrelated temp files.
pusher=/backup/var/lib/joe-board-pusher
set -- "$@" \
  --exclude "$pusher/*.tmp" \
  --exclude "$pusher/v2/.current.tmp" \
  --exclude "$pusher/v2/.sequence-state.tmp" \
  --exclude "$pusher/v2/.next-[0-9]*" \
  --exclude "$pusher/v2/.retired-[0-9]*" \
  --exclude '/backup/var/lib/joe-household-v2-stage-checkpoint/.receipts-checkpoint.tmp' \
  --exclude '/backup/var/lib/joe-desk-equity-closes/outcomes.jsonl.*.tmp' \
  --exclude '/backup/var/lib/joe-results-producer/equity-close-diagnostics.json.*.tmp' \
  --exclude '/backup/var/lib/hausnetz-smarthome/automations.json.tmp' \
  --exclude '/backup/var/lib/hausnetz-smarthome/automations.json.bak.tmp'

set -- "$@" \
  --exclude '/backup/**/cache/*' \
  --exclude '/backup/**/*.log' --exclude '/backup/**/*.log.[0-9]*' --exclude '/backup/**/*.log.gz' \
  --exclude '/backup/var/lib/ncps' \
  --exclude '/backup/var/lib/ncps-db' \
  --exclude '/backup/var/lib/videos' \
  --exclude '/backup/var/lib/systemd/coredump' \
  --exclude '/backup/var/lib/containerd' \
  --exclude '/backup/var/lib/hausnetz-export/.partial.*' \
  --exclude '/backup/var/lib/hausnetz-sheets-backup/strom-elternhaus-*'

if [ -n "$before" ]; then
  exec "$RESTIC_BIN" backup --host hsb0 "$@" --json --tag before-update --tag "$before" \
    --exclude '*.env' --exclude '*.age' --files-from-raw /dev/stdin
fi

message_file="$(mktemp)" || exit 70
trap 'rm -f "$message_file"' EXIT

echo 'Starting hsb0 backup.'
# The 01:50 export should be fresh at 02:00. Allow late starts and clock
# changes, but never let yesterday's archive mask a missed run.
recent_export=$(find /backup/var/lib/hausnetz-export -type f \
  -name 'hausnetz-export-*.zip' -mmin -720 -print 2>/dev/null) || recent_export=""

"$RESTIC_BIN" backup --host hsb0 "$@" \
  /backup/etc /backup/var/lib /backup/home /backup/root \
  >"$message_file" 2>&1
restic_status="$?"

partial_summary="snapshot saved; some files changed or were unreadable during backup"
if [ "$restic_status" -eq 0 ]; then
  result="Backup completed successfully."
elif [ "$restic_status" -eq 3 ]; then
  # Keep affected paths in the container log, out of Pharos and email.
  grep -Ei '^(error|warning):' "$message_file"
  result="Warning: $partial_summary."
else
  grep -Ei '^(Fatal|error):' "$message_file"
  result="Backup failed with exit status ${restic_status}. Review the hsb0 backup service."
fi
if [ -z "$recent_export" ]; then
  result="$result No recent Hausnetz export. Check hausnetz-export.service."
fi

status_write=0
write_pharos_backup_status "$restic_status" "$message_file" || status_write="$?"
send_report "$result" || printf 'Backup notification delivery failed.\n' >&2
printf '%s\n' "$result"

[ "$restic_status" -eq 0 ] || exit "$restic_status"
[ "$status_write" -eq 0 ] || exit 70
exit 0
