#!/usr/bin/env bash
# OPS-506: close hausnetz's own ports on the tailnet, IPv4 and IPv6.
#
# Tailscale's ts-input accepts everything from tailscale0 before nixos-fw is
# asked, so the NixOS firewall alone leaves TCP 8377 and the discovery ports
# (UDP 5353, 1901) open there. raw PREROUTING runs before that accept. Nothing
# flushes this table: NixOS manages only its own chains, Tailscale its ts-*
# chains, Docker its per-container rules. Tailnet clients use port 8378 (nginx).
#
# usage: hausnetz-tailnet-guard start|stop
set -euo pipefail

each_rule() {
  local tool
  for tool in iptables ip6tables; do
    "$1" "$tool" PREROUTING -i tailscale0 -p tcp --dport 8377 \
      -m comment --comment OPS-506-hausnetz-http -j DROP
    "$1" "$tool" PREROUTING -i tailscale0 -p udp -m multiport --dports 5353,1901 \
      -m comment --comment OPS-506-hausnetz-discovery -j DROP
  done
}

fail() { # <exit code> <what failed>
  echo "hausnetz-tailnet-guard: $2 failed (exit $1)" >&2
  exit "$1"
}

# 0: present, 1: absent. Any other answer is an error, never "absent".
present() {
  local tool="$1" out rc=0
  shift
  out=$("$tool" -w 30 -t raw -C "$@" 2>&1) || rc=$?
  [ "$rc" -le 1 ] || fail "$rc" "$tool -C $* [$out]"
  return "$rc"
}

add_rule() {
  local tool="$1" rc=0
  if present "$@"; then return 0; fi
  shift
  "$tool" -w 30 -t raw -I "$@" || rc=$?
  [ "$rc" -eq 0 ] || fail "$rc" "$tool -I $*"
}

remove_rule() {
  local tool="$1" rc=0 deleted=0
  while present "$@"; do
    [ "$deleted" -lt 10 ] || fail 1 "cleanup of more than 10 copies: $*"
    "$tool" -w 30 -t raw -D "${@:2}" || rc=$?
    [ "$rc" -eq 0 ] || fail "$rc" "$tool -D ${*:2}"
    deleted=$((deleted + 1))
  done
}

case "${1:-}" in
start) each_rule add_rule ;;
stop) each_rule remove_rule ;;
*)
  echo "usage: hausnetz-tailnet-guard start|stop" >&2
  exit 2
  ;;
esac
