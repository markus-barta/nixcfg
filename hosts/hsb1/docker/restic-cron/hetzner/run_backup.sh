#!/bin/sh
set -u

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

message_file="$(mktemp)" || exit 70
trap 'rm -f "$message_file"' EXIT

echo 'Starting hsb1 backup.'
# Restic prunes excluded directories. Skip Docker's other children so the
# volumes dataset stays reachable, even when Docker adds new storage drivers.
set -- --exclude '/backup/var/lib/docker/.*'
for entry in /backup/var/lib/docker/*; do
  [ "$entry" != /backup/var/lib/docker/volumes ] || continue
  [ -e "$entry" ] || [ -L "$entry" ] || continue
  set -- "$@" --exclude "$entry"
done

# Scope development caches to home directories, including nested projects.
for base in /backup/home /backup/root; do
  for cache in .cache .npm .cargo/registry node_modules .local/share/Trash go/pkg/mod; do
    set -- "$@" --exclude "$base/**/$cache"
  done
done

# Host identities and password stores are provisioned locally. AdGuard's
# leases live beside its configuration, so exclude only the credential file.
set -- "$@" \
  --exclude '/backup/var/lib/nixcfg-secrets-access' \
  --exclude '/backup/var/lib/tailscale' \
  --exclude '/backup/var/lib/systemd/credential.secret' \
  --exclude '/backup/var/lib/systemd/random-seed' \
  --exclude '/backup/var/lib/samba/private' \
  --exclude '/backup/var/lib/NetworkManager/secret_key' \
  --exclude '/backup/var/lib/bluetooth/*/*/info' \
  --exclude '/backup/var/lib/lightdm/.Xauthority' \
  --exclude '/backup/var/lib/archive/merlin-home-*' \
  --exclude '/backup/var/lib/ops517-backup/ha-*.tgz'
for state in /backup/var/lib /backup/var/lib/private; do
  set -- "$@" --exclude "$state/AdGuardHome/AdGuardHome.yaml" --exclude "$state/github-runner"
done

# SSH identities can have arbitrary filenames. Restic 0.15.2 supports !
# exceptions, so keep only public keys and client/access configuration.
for account in '/backup/home/*' /backup/root; do
  set -- "$@" --exclude "$account/.ssh/*" \
    --exclude "!$account/.ssh/*.pub" --exclude "!$account/.ssh/config" \
    --exclude "!$account/.ssh/known_hosts" --exclude "!$account/.ssh/authorized_keys" \
    --exclude "$account/.docker/config.json" --exclude "$account/.docker/.token_seed*" \
    --exclude "$account/.Xauthority" --exclude "$account/.config/pulse/cookie" \
    --exclude "$account/.config/vdirsyncer/config" --exclude "$account/.local/share/atuin/key" \
    --exclude "$account/.secrets" --exclude "$account/secrets" \
    --exclude "$account/local_backup/*.env" --exclude "$account/ha-config-backup-*.tgz" \
    --exclude "$account/backups/**/core.config_entries*"
done

# Live app logins, pairing secrets and their local backup copies. Preserve
# unrelated state such as automations, registries, flows and device databases.
mounts='/backup/home/mba/docker/mounts'
ha="$mounts/homeassistant"
set -- "$@" --exclude "$ha/secrets.yaml*" --exclude "$ha/tesla_fleet.key" \
  --exclude "$ha/.cloud" --exclude "$ha/backups" --exclude "$ha/!archiv/core*.config_entries*" \
  --exclude "$mounts/apprise/config" --exclude "$mounts/mosquitto/config/mosquitto_passwd" \
  --exclude "$mounts/pihole/etc/pihole/tls.pem" --exclude "$mounts/pihole/etc/pihole/pihole.toml" \
  --exclude "$mounts/scrypted/volume/scrypted.db*" --exclude "$mounts/matter-server/chip.json" \
  --exclude "$mounts/matter-server/chip_config.ini" --exclude "$mounts/matter-server/chip_factory.ini" \
  --exclude "$mounts/zigbee2mqtt/**/configuration*.yaml*" \
  --exclude "$mounts/zigbee2mqtt/**/coordinator_backup*.json*"
for name in 'auth*' http.auth application_credentials 'core.config_entries*' androidtv_remote_key.pem \
  'homekit.*.state' icloud mobile_app roborock smartthings sonoff; do
  set -- "$@" --exclude "$ha/.storage/$name"
done
for name in 'flows_cred.json*' '.flows_cred.json*' '.config.users.json*' '.config.runtime.json*' \
  settings.js 'settings.js.*' 'homekit-persist/AccessoryInfo.*.json'; do
  set -- "$@" --exclude "$mounts/nodered/**/$name"
done
portainer='/backup/var/lib/docker/volumes/docker_portainer_data/_data'
set -- "$@" --exclude "$portainer/portainer.key" --exclude "$portainer/portainer.db" \
  --exclude "$portainer/certs/key.pem" --exclude "$portainer/chisel/private-key.pem" \
  --exclude "$portainer/docker_config/config.json"

# Keep Plex databases, Media and Metadata. Re-claim the server after restore.
plex='/backup/var/lib/docker/volumes/plex-config/Library/Application Support/Plex Media Server'
"$RESTIC_BIN" backup --host hsb1 "$@" \
  --exclude "$plex/Cache" --exclude "$plex/Logs" \
  --exclude "$plex/Preferences.xml" --exclude "$plex/Preferences.json" --exclude "$plex/.LocalAdminToken" \
  --exclude '/backup/**/cache/*' \
  --exclude '/backup/**/*.log' --exclude '/backup/**/*.log.[0-9]*' --exclude '/backup/**/*.log.gz' \
  --exclude '/backup/var/lib/ncps' \
  --exclude '/backup/var/lib/ncps-db' \
  --exclude '/backup/var/lib/systemd/coredump' \
  --exclude '/backup/var/lib/containerd' \
  --exclude "${RESTIC_EXCLUDE_NIGHTLIGHT_KEYS:-*/aqara-nightlight/desk-keys}" \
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
  result="Backup failed with exit status ${restic_status}. Review the hsb1 backup service."
fi

status_write=0
write_pharos_backup_status "$restic_status" "$message_file" || status_write="$?"
send_report "$result" || printf 'Backup notification delivery failed.\n' >&2
printf '%s\n' "$result"

[ "$restic_status" -eq 0 ] || exit "$restic_status"
[ "$status_write" -eq 0 ] || exit 70
exit 0
