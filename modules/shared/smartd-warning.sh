#!/usr/bin/env bash
# OPS-485, see smartd.nix. smartd calls this for each new warning, with SMARTD_* in the environment.
# `smartd-warning report` prints what is on record, for csb0's alert poller.
set -euo pipefail
dir="${SMARTD_WARNING_DIR:-/run/smartd-warnings}"

if [ "${1:-}" = report ]; then
  # The poller trusts only an answer that ends in "ok"; with a dead smartd there is none.
  systemctl is-active --quiet smartd.service || exit 0
  cd "$dir"
  for entry in *; do
    [ ! -f "$entry" ] || printf '%s\t%s\n' "$entry" "$(<"$entry")"
  done
  echo ok
  exit 0
fi

# One record per disk and kind of problem, so that a repeated warning is no new one.
entry="$SMARTD_DEVICE.$SMARTD_FAILTYPE"
entry="${entry//[^A-Za-z0-9.]/_}"
text="${SMARTD_MESSAGE//[[:cntrl:]]/ }"
printf '%s' "${text:0:400}" >"$dir/.$entry"
mv "$dir/.$entry" "$dir/$entry"
