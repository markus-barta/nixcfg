#!/usr/bin/env bash
set -euo pipefail

if (($# < 8)); then
  echo "usage: $0 ACTIVE_COMPOSE EXPECTED_COMPOSE LOCK TIMEOUT COMPOSE PROJECT PROJECT_DIR PULL_MODE [PULL_TARGET ...]" >&2
  exit 64
fi

active_compose="$1"
expected_compose="$2"
lock_file="$3"
lock_timeout="$4"
compose_bin="$5"
project="$6"
project_directory="$7"
pull_mode="$8"
shift 8

# OPS-789: colon-separated lock files that a system switch or deploy holds.
IFS=: read -r -a deploy_locks <<<"${COMPOSE_UPDATE_DEPLOY_LOCKS:-}"
lock_table="${COMPOSE_UPDATE_LOCK_TABLE:-/proc/locks}"
unreachable_stamp="${STATE_DIRECTORY:?}/registry-unreachable"

expected_resolved="$(readlink -e -- "$expected_compose")" || {
  echo "compose update refused: expected compose file is unavailable" >&2
  exit 1
}

generation_is_current() {
  local active_resolved
  active_resolved="$(readlink -e -- "$active_compose")" || {
    echo "compose update refused: active compose file is unavailable" >&2
    exit 1
  }
  [[ "$active_resolved" == "$expected_resolved" ]]
}

# Read the kernel's lock table; never try the lock. switch-to-configuration and hausnetz-cd
# take theirs non-blocking and give up when anyone else holds it, even for a moment.
skip_during_deploy() {
  local lock id major minor inode table
  for lock in "${deploy_locks[@]}"; do
    [[ -e "$lock" ]] || continue
    id="$(stat -L -c '%Hd %Ld %i' -- "$lock")"
    read -r major minor inode <<<"$id"
    printf -v id '%02x:%02x:%d' "$major" "$minor" "$inode"
    table="$(<"$lock_table")"
    if [[ "$table" == *" $id "* ]]; then
      echo "compose update skipped: a switch or deploy is running ($lock is held)"
      exit 0
    fi
  done
}

# Nothing has been converged at login or while images are pulled, so an unreachable registry
# (exact errors: registry-attempt.sh) may skip one run. The next one in a row fails, or a dead
# registry would disable the update without a signal. Only a run that gets past the pull
# removes the stamp.
registry_unreachable() {
  if [[ -e "$unreachable_stamp" ]]; then
    echo "compose update failed: registry not reachable in two or more runs in a row, no container was changed" >&2
    exit 1
  fi
  touch -- "$unreachable_stamp"
  echo "compose update skipped: registry not reachable, no container was changed; the next run fails if it still is"
  exit 0
}

pull_images() {
  local status=0
  registry-attempt "$compose_bin" "${compose_args[@]}" pull --quiet "$@" || status=$?
  ((status != 75)) || registry_unreachable
  return "$status"
}

exec 9>"$lock_file"
flock -w "$lock_timeout" 9

skip_during_deploy

if ! generation_is_current; then
  echo "compose update skipped: a newer compose generation is active"
  exit 0
fi

# Left by the unit's registry login.
if [[ -n "${DOCKER_CONFIG:-}" && -e "$DOCKER_CONFIG/registry-unreachable" ]]; then
  registry_unreachable
fi

compose_args=(-p "$project" -f "$expected_resolved")
# OPS-1184: versions that stand in a record on the host. The lock is held until the end, so the file stays right.
if [[ -n "${COMPOSE_UPDATE_VERSIONS:-}" ]]; then
  read -r -a versions_prefix <<<"$COMPOSE_UPDATE_VERSIONS_PREFIX"
  "${versions_prefix[@]}" true
  compose_args+=(-f "$COMPOSE_UPDATE_VERSIONS")
fi
if [[ -n "$project_directory" ]]; then
  compose_args+=(--project-directory "$project_directory")
fi

case "$pull_mode" in
all)
  if (($# != 0)); then
    echo "compose update refused: pull targets supplied in all mode" >&2
    exit 64
  fi
  pull_images
  ;;
none)
  if (($# != 0)); then
    echo "compose update refused: pull targets supplied in none mode" >&2
    exit 64
  fi
  ;;
targets)
  if (($# == 0)); then
    echo "compose update refused: targets mode requires at least one service" >&2
    exit 64
  fi
  pull_images "$@"
  ;;
*)
  echo "compose update refused: invalid pull mode" >&2
  exit 64
  ;;
esac
rm -f -- "$unreachable_stamp"

# Activation can replace /etc while a registry pull is in flight. Check again
# while retaining the lock; if this closure became stale, the new reconcile
# unit will acquire the lock next and converge its own compose generation.
if ! generation_is_current; then
  echo "compose update skipped: compose generation changed during pull"
  exit 0
fi
skip_during_deploy

# With exclusions, convergence must not undo the explicit pull selection.
# A missing excluded image fails loudly; hosts without exclusions keep their
# existing whole-stack pull and up behaviour.
up_args=(up -d)
if [[ "$pull_mode" != all ]]; then
  up_args+=(--pull never)
fi
"$compose_bin" "${compose_args[@]}" "${up_args[@]}"
