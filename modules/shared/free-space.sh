#!/usr/bin/env bash
# OPS-284, see free-space.nix. One line "name<TAB>free bytes<TAB>total bytes" per ZFS pool and per
# mount point given as an argument, then "ok". The poller trusts only an answer that ends in "ok".
set -euo pipefail

if [ -e "${FREE_SPACE_ZFS_DEVICE:-/dev/zfs}" ]; then
  # The root dataset, not `zpool list`: that one counts parity and the space ZFS keeps for itself.
  pools="$(zfs list -Hp -d0 -o name,used,avail)"
  while IFS=$'\t' read -r name used avail; do
    [ -z "$name" ] || printf '%s\t%s\t%s\n' "$name" "$avail" "$((used + avail))"
  done <<<"$pools"
fi

for mount in "$@"; do
  # Free for everybody, as `df` counts it. Total without the blocks reserved for root.
  line="$(df --output=target,used,avail -B1 -- "$mount" | tail -n 1)"
  read -r target used avail <<<"$line"
  # A disk that is not mounted would answer with the numbers of the disk below it.
  [ "$target" = "$mount" ] || continue
  printf '%s\t%s\t%s\n' "$mount" "$avail" "$((used + avail))"
done
echo ok
