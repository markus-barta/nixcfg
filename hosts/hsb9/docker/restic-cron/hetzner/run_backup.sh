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

# Keep machine identities and login state local. AdGuard leases are recoverable.
set -- "$@" \
  --exclude '/backup/var/lib/nixcfg-secrets-access' \
  --exclude '/backup/var/lib/tailscale' \
  --exclude '/backup/var/lib/systemd/credential.secret' \
  --exclude '/backup/var/lib/systemd/random-seed' \
  --exclude '/backup/var/lib/samba/private' \
  --exclude '/backup/var/lib/NetworkManager/secret_key' \
  --exclude '/backup/var/lib/janus/secrets' \
  --exclude '/backup/var/lib/private/AdGuardHome/AdGuardHome.yaml*' \
  --exclude '/backup/var/lib/AdGuardHome/AdGuardHome.yaml*' \
  --exclude '/backup/var/lib/private/AdGuardHome/data/sessions.db*' \
  --exclude '/backup/var/lib/AdGuardHome/data/sessions.db*' \
  --exclude '/backup/var/lib/plex/**/Preferences.xml*' \
  --exclude '/backup/var/lib/**/Plex Media Server/Preferences.xml*'

# Let Restic expand the home wildcard. Its ordered ! rules keep public SSH
# files while excluding private keys even when they have nonstandard names.
for home in '/backup/home/*' /backup/root; do
  set -- "$@" \
    --exclude "$home/.ssh/*" \
    --exclude "!$home/.ssh/*.pub" \
    --exclude "!$home/.ssh/known_hosts" \
    --exclude "!$home/.ssh/config" \
    --exclude "!$home/.ssh/authorized_keys" \
    --exclude "$home/**/Plex Media Server/Preferences.xml*"
  for login in .secrets secrets .gnupg/private-keys-v1.d .config/age/keys.txt \
    .codex/auth.json .config/codexbar/config.json .config/gh/hosts.yml .git-credentials .netrc \
    .docker/config.json .docker/.token_seed .local/share/atuin/key .local/share/atuin/session \
    docker/smtp/variables.env 'docker/docker-compose.yml*' 'backups/*-compose-pre-pharos-token-*' \
    'backups/pharos*/**/docker-compose.yml*'; do
    set -- "$@" --exclude "$home/$login"
  done
done

# Keep the hand-maintained live Mosquitto password file. Skip only old copies.
for mounts in '/backup/home/*/**/mounts' '/backup/root/**/mounts'; do
  set -- "$@" --exclude "$mounts/mosquitto/config/mosquitto_passwd*"
done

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

# The legacy app mounts also live under /home. Skip only the same
# directories (device and inode), keeping any independent checkout.
for app in homeassistant mosquitto; do
  for path in /backup/home/*/Code/nixcfg/hosts/hsb9/docker/mounts/"$app"; do
    if [ "$path" -ef "/backup/mounts/$app" ]; then
      set -- "$@" --exclude "$path"
    fi
  done
done

set -- "$@" \
  --exclude '/backup/**/cache/*' \
  --exclude '/backup/**/*.log' --exclude '/backup/**/*.log.[0-9]*' --exclude '/backup/**/*.log.gz' \
  --exclude '/backup/var/lib/systemd/coredump' \
  --exclude '/backup/var/lib/containerd'

if [ -n "$before" ]; then
  exec "$RESTIC_BIN" backup --host hsb9 "$@" --json --tag before-update --tag "$before" \
    --exclude '*.env' --exclude '*.age' --files-from-raw /dev/stdin
fi

message_file="$(mktemp)" || exit 70
trap 'rm -f "$message_file"' EXIT

echo 'Starting hsb9 backup.'
"$RESTIC_BIN" backup --host hsb9 "$@" \
  /backup/mounts/homeassistant /backup/mounts/mosquitto /backup/etc \
  /backup/var/lib /backup/home /backup/root \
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
  result="Backup failed with exit status ${restic_status}. Review the hsb9 backup service."
fi

status_write=0
write_pharos_backup_status "$restic_status" "$message_file" || status_write="$?"
send_report "$result" || printf 'Backup notification delivery failed.\n' >&2
printf '%s\n' "$result"

[ "$restic_status" -eq 0 ] || exit "$restic_status"
[ "$status_write" -eq 0 ] || exit 70
exit 0
