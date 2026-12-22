#!/usr/bin/env bash
# OPS-1126: only the given devices reach the picture page (TCP 8080) over Tailscale.
#
# As in hausnetz-tailnet-guard.sh this has to be raw PREROUTING: Docker's DNAT and
# Tailscale's ts-input both accept the packets before nixos-fw is asked. IPv4 only,
# because Docker publishes the page on IPv4 addresses only.
#
# There is no "stop": the rules stay until the next boot, so nothing that ends this
# service opens the page. Calling it again replaces the list.
#
# usage: pixdcon-tailnet-guard TAILNET-IPV4...
set -euo pipefail

chain=pixdcon-tailnet
raw=(iptables -w 30 -t raw)
page=(PREROUTING -i tailscale0 -p tcp --dport 8080)

ensure() { # <target>: first rule for the page, never twice
  "${raw[@]}" -C "${page[@]}" -j "$1" 2>/dev/null || "${raw[@]}" -I "${page[@]}" -j "$1"
}

# After any error the old list may still name a removed device. So nobody gets in
# over the tailnet until a later run succeeds.
trap '[ $? -eq 0 ] || ensure DROP' EXIT

# One transaction: nobody ever meets a half-filled chain. --noflush keeps the other
# rules of the table and empties this chain.
{
  echo "*raw"
  echo ":$chain - [0:0]"
  for device; do
    echo "-A $chain -s $device/32 -j RETURN"
  done
  echo "-A $chain -j DROP"
  echo "COMMIT"
} | iptables-restore -w 30 --noflush
ensure "$chain"

# The new list is in place: take away the DROP of an earlier error. -C ends with 1 when
# it is not there; anything else, such as a busy table, is an error and stays closed.
rc=0
while "${raw[@]}" -C "${page[@]}" -j DROP 2>/dev/null || {
  rc=$?
  false
}; do
  "${raw[@]}" -D "${page[@]}" -j DROP
done
[ "$rc" -eq 1 ] || exit "$rc"
