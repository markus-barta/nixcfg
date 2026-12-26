#!/usr/bin/env bash
# OPS-284, see free-space.nix. One line "name<TAB>free bytes<TAB>total bytes" per ZFS pool and per
# mount point given as an argument, then "ok". The poller trusts only an answer that ends in "ok".
set -euo pipefail

# One measurement at a time: a pool that hangs also hangs `zfs`, which then cannot be killed. The
# lock stays with it, so that the next questions end here and do not add one more every time.
exec 9<"${BASH_SOURCE[0]}"
flock -w 3 9

line() { # name used avail
  [[ "$2" =~ ^[0-9]+$ && "$3" =~ ^[0-9]+$ ]] || exit 1
  printf '%s\t%s\t%s\n' "$1" "$3" "$(($2 + $3))"
}

if [ -e "${FREE_SPACE_ZFS_DEVICE:-/dev/zfs}" ]; then
  # The root dataset, not `zpool list`: that one counts parity and the space ZFS keeps for itself.
  pools="$(zfs list -Hp -d0 -o name,used,avail)"
  while IFS=$'\t' read -r name used avail; do
    [ -z "$name" ] || line "$name" "$used" "$avail"
  done <<<"$pools"
fi

for mount in "$@"; do
  # Free for everybody, as `df` counts it. Total without the blocks reserved for root.
  row="$(df --output=target,used,avail -B1 -- "$mount" | tail -n 1)"
  read -r target used avail <<<"$row"
  # A disk that is not mounted would answer with the numbers of the disk below it.
  [ "$target" = "$mount" ] || continue
  line "$mount" "$used" "$avail"
done
echo ok
