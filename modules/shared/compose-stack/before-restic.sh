#!/bin/sh
set -eu

lock_dir=/run/compose-before
lock=$lock_dir/lock
# The tmpfs is reset with the container. A killed docker exec client can leave
# its timed operation alive in Docker, so recovery cancels it by its token.
if [ "$1" = cancel ]; then
  touch "$lock_dir/cancel-$2"
  while [ -e "$lock/$2" ]; do
    if IFS= read -r pid <"$lock/$2"; then
      kill "$pid" 2>/dev/null || :
      break
    fi
    sleep 0.1
  done
  while [ -e "$lock/$2" ]; do sleep 0.1; done
  exit 0
fi
wait=${COMPOSE_BEFORE_WAIT:-900}
until mkdir "$lock" 2>/dev/null; do
  [ "$wait" -gt 0 ] || exit 75
  sleep 1
  wait=$((wait - 1))
done
trap 'rmdir "$lock"' EXIT

case "$1" in
idle) exit 0 ;;
backup)
  shift
  set -- backup --exclude '*.container-before-*' --exclude '/backup/var/lib/compose-*-update/restore' "$@"
  ;;
esac
if [ -n "${COMPOSE_BEFORE_TIMEOUT:-}" ]; then
  token=${COMPOSE_BEFORE_TOKEN:-}
  if [ -z "$token" ]; then
    timeout -k 5 "$COMPOSE_BEFORE_TIMEOUT" /usr/local/bin/restic "$@"
  else
    trap 'rm -f -- "$lock/$token" "$lock_dir/cancel-$token"; rmdir "$lock"' EXIT
    : >"$lock/$token"
    [ ! -e "$lock_dir/cancel-$token" ] || exit 75
    exec 3<&0
    timeout -k 5 "$COMPOSE_BEFORE_TIMEOUT" /usr/local/bin/restic "$@" <&3 &
    printf '%s\n' "$!" >"$lock/$token"
    wait "$!"
  fi
else
  /usr/local/bin/restic "$@"
fi
