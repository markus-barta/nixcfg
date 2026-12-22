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

# One transaction: nobody ever meets a half-filled chain, and on an error the old
# one stays. --noflush keeps the other rules of the table and empties this chain.
{
  echo "*raw"
  echo ":$chain - [0:0]"
  for device; do
    echo "-A $chain -s $device/32 -j RETURN"
  done
  echo "-A $chain -j DROP"
  echo "COMMIT"
} | iptables-restore -w 30 --noflush

jump=(PREROUTING -i tailscale0 -p tcp --dport 8080 -j "$chain")
iptables -w 30 -t raw -C "${jump[@]}" 2>/dev/null ||
  iptables -w 30 -t raw -I "${jump[@]}"
