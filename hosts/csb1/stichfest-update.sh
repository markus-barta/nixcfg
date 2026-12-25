#!/usr/bin/env bash
# STICH-2: bring a new Stichfest image live and put the one before it back when the new one does not
# answer. Run by stichfest-update.service; touches no container but `stichfest`.
#
# While nobody holds the compose lock, the local tag `live` names the image that last worked, so a
# switch or the weekly update can never start an image that was not checked or was rejected here.
# The tag `rollback` names the image before the current one; docker-image-gc.py keeps that tag.
#
# State: `checking` is the image a run is trying out (left behind if the run is killed),
#        `rejected` the one that did not answer. Both hold one image id.
set -euo pipefail

if (($# != 6)); then
  echo "usage: $0 ACTIVE_COMPOSE LOCK PROJECT PROJECT_DIR IMAGE PASSWORD_FILE" >&2
  exit 64
fi
active_compose="$1"
lock_file="$2"
project="$3"
project_directory="$4"
image="$5"
password_file="$6"

service=stichfest
rollback="${image%:*}:rollback"
health_url="http://127.0.0.1:8786/health"
health_seconds="${STICHFEST_HEALTH_SECONDS:-90}"
switch_lock="${STICHFEST_SWITCH_LOCK:-/run/nixos/switch-to-configuration.lock}"
lock_table="${STICHFEST_LOCK_TABLE:-/proc/locks}"
state="${STATE_DIRECTORY:?}"

expected_compose="$(readlink -e -- "$active_compose")" || {
  echo "the active compose file is missing" >&2
  exit 1
}
compose=(docker-compose -p "$project" -f "$expected_compose" --project-directory "$project_directory")

# As in modules/shared/compose-stack/update-transaction.sh. Only look at the switch's lock, never
# take it: a switch gives up when anyone else holds it.
skip_during_switch() {
  local id major minor inode table
  [[ -e "$switch_lock" ]] || return 0
  id="$(stat -L -c '%Hd %Ld %i' -- "$switch_lock")"
  read -r major minor inode <<<"$id"
  printf -v id '%02x:%02x:%d' "$major" "$minor" "$inode"
  table="$(<"$lock_table")"
  if [[ "$table" == *" $id "* ]]; then
    echo "a switch is running, next time"
    exit 0
  fi
}

skip_if_superseded() {
  skip_during_switch
  if [[ "$(readlink -e -- "$active_compose")" != "$expected_compose" ]]; then
    echo "a newer compose generation is active, next time"
    exit 0
  fi
}

# Both print nothing when there is none, and fail when Docker does not answer.
image_id() { docker image ls --quiet --no-trunc "$1"; }
running_image() {
  local id
  id="$(docker ps --all --quiet --no-trunc --filter "name=^${service}\$")"
  [[ -z "$id" ]] || docker container inspect --format '{{.Image}}' "$id"
}

recall() { [[ ! -e "$state/$1" ]] || cat -- "$state/$1"; }
remember() {
  printf '%s\n' "$2" >"$state/$1.new"
  mv -f -- "$state/$1.new" "$state/$1"
}
forget() { rm -f -- "${@/#/$state/}"; }

# Compose recreates the container only when its image or its definition changed.
converge() { "${compose[@]}" up -d --no-deps --pull never "$service"; }

# Three answers in a row, so that a container that starts, answers and dies does not pass.
healthy() {
  local answers=0 end=$((SECONDS + health_seconds))
  while ((SECONDS < end)); do
    if [[ "$(curl --silent --fail --noproxy '*' --max-time 3 "$health_url")" == ok ]]; then
      answers=$((answers + 1))
      ((answers < 3)) || return 0
    else
      answers=0
    fi
    sleep 2
  done
  return 1
}

skip_during_switch
docker login ghcr.io --username markus-barta --password-stdin <"$password_file" >/dev/null 2>&1 || {
  echo "the registry login failed" >&2
  exit 1
}

exec 9>"$lock_file"
flock -w 300 9
skip_if_superseded

checking="$(recall checking)"
rejected="$(recall rejected)"
running="$(running_image)"
live="$(image_id "$image")"
previous="$(image_id "$rollback")"

# The image to go back to: the first one that is not under suspicion. Empty on the very first run.
good=""
for id in "$running" "$live" "$previous"; do
  if [[ -n "$id" && "$id" != "$checking" && "$id" != "$rejected" ]]; then
    good="$id"
    break
  fi
done

# Whatever ends this run early: the tag must not stay on an image that was not accepted.
undo="$good"
# shellcheck disable=SC2329 # called by the trap
restore_tag() {
  local status=$?
  [[ -z "$undo" ]] || docker tag "$undo" "$image" || echo "could not put the tag $image back" >&2
  exit "$status"
}
trap restore_tag EXIT
# Stopped from outside: no failure. `checking` makes the next run finish the check.
trap 'echo "stopped, next time"; exit 0' TERM

# With the lock held, or a converge could start the image before it is checked. The limit is well
# below the 570 s for which the reconcile of a switch waits for this lock.
timeout 300 "${compose[@]}" pull --quiet "$service"
candidate="$(image_id "$image")"
[[ -n "$candidate" ]] || {
  echo "the image $image is missing after the pull" >&2
  exit 1
}

# A switch may have begun during the pull or the wait for the lock.
skip_if_superseded

if [[ "$candidate" == "$good" ]]; then
  undo=""
  forget checking rejected
  converge
  exit 0
fi

if [[ "$candidate" == "$rejected" ]]; then
  if [[ -n "$good" ]]; then
    docker tag "$good" "$image"
  fi
  undo=""
  converge
  echo "$candidate was rejected before; waiting for a different image"
  exit 0
fi

remember checking "$candidate"
if [[ -n "$good" ]]; then
  docker tag "$good" "$rollback"
fi
if converge && healthy; then
  undo=""
  forget checking rejected
  echo "$candidate is live"
  exit 0
fi

# First remember, then go back: if going back fails, the next run repeats it in the branch above.
remember rejected "$candidate"
forget checking
echo "$candidate does not answer on /health and is rejected" >&2
if [[ -z "$good" ]]; then
  echo "there is no earlier image to put back" >&2
  exit 1
fi
docker tag "$good" "$image"
undo=""
converge
if healthy; then
  echo "$good is back and answers" >&2
else
  echo "$good is back but does not answer either" >&2
fi
exit 1
