#!/bin/bash
# Root-only guest controls. No API/token access, including the idle signal.
set -euo pipefail
repositories=/etc/ci-vm-repositories.json
runners=/var/lib/ci-runners
draining=/run/ci-vm-draining
status() { printf 'CI_VM_STATUS=%s\n' "$1"; }

worker_active() {
  local users
  users=$(jq -er '.[].id | "ci-" + .' "$repositories") || return 2
  local user uid rc
  for user in $users; do
    uid=$(id -u "$user") || return 2
    if pgrep -u "$uid" -f '(^|/)Runner[.]Worker([[:space:]]|$)' >/dev/null; then
      return 0
    else
      rc=$?
      [ "$rc" -eq 1 ] || return 2
    fi
  done
  return 1
}

case "${1:-}" in
worker-active)
  if worker_active; then status worker-busy; else
    rc=$?
    if [ "$rc" -eq 1 ]; then status no-worker; else status unknown; fi
  fi
  ;;
enrolled)
  ids=$(jq -er '.[].id' "$repositories") || {
    status unknown
    exit 0
  }
  enrolled=()
  while IFS= read -r id; do
    if [ -f "$runners/$id/.runner" ]; then enrolled+=("$id"); fi
  done <<<"$ids"
  status "enrolled:$(
    IFS=,
    printf '%s' "${enrolled[*]}"
  )"
  ;;
ready)
  # Colima setupDNS can overwrite the provisioned file after limactl start.
  # Repair the file only; a crashed resolver must still fail readiness.
  resolver_tmp=$(mktemp /etc/ci-vm-resolv.XXXXXXXX)
  printf '%s\n' 'nameserver 127.0.0.54' >"$resolver_tmp"
  chmod 0644 "$resolver_tmp"
  mv -fT "$resolver_tmp" /etc/resolv.conf
  # Colima can report READY even if provision failed. Require this boot's marker.
  test "$(cat /var/lib/ci-vm/ready)" = "$(cat /proc/sys/kernel/random/boot_id)"
  test "$(sysctl -n kernel.apparmor_restrict_unprivileged_userns)" = 0
  systemctl is-active --quiet ci-vm-firewall.service
  systemctl is-active --quiet ci-vm-dns.service
  test ! -L /etc/resolv.conf
  test "$(cat /etc/resolv.conf)" = 'nameserver 127.0.0.54'
  # Query our listener directly: /etc/hosts and external DNS cannot mask a
  # failed service. A connected socket also verifies the response's source.
  /usr/bin/python3 - <<'DNS_READY'
import socket
import struct

question = b'\x04host\x04lima\x08internal\x00\x00\x01\x00\x01'
query = struct.pack('!6H', 0x792, 0x100, 1, 0, 0, 0) + question
for attempt in range(3):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(2)
            client.connect(('127.0.0.54', 53))
            client.send(query)
            reply = client.recv(4096)
        ident, flags, questions, answers, _, _ = struct.unpack('!6H', reply[:12])
        if not (ident == 0x792 and flags & 0x820f == 0x8000 and questions == 1
                and answers > 0 and reply[12:12 + len(question)] == question):
            raise ValueError('invalid DNS reply')
        break
    except (OSError, ValueError, struct.error):
        if attempt == 2:
            raise SystemExit('ci-vm: local DNS probe failed after 3 attempts')
DNS_READY
  if [ "${2:-}" = --provision-only ]; then exit 0; fi
  # The host has verified standard policy; provision-only never opens this gate.
  if [ -e "$draining" ]; then unlink "$draining"; fi
  touch /run/ci-vm-host-qos-ready
  while IFS= read -r id; do
    unit="ci-runner-$id.service"
    systemctl start "$unit"
    if ! systemctl is-active --quiet "$unit"; then
      printf 'ci-vm: %s is not active; check enrollment, runner pin and unit health\n' "$unit" >&2
      exit 1
    fi
    # Inventory on the host detects deleted registrations. An immediate journal
    # scan cannot reliably observe the listener's first failure/restart.
  done < <(jq -r '.[].id' "$repositories")
  ;;
drain)
  # Listener sessions run once, preserving their lease-renewal loop until the
  # job completes. Prevent systemd from starting the next session after exit.
  touch "$draining"
  ids=$(jq -er '.[].id' "$repositories") || {
    status unknown
    exit 0
  }
  units=()
  while IFS= read -r id; do
    unit="ci-runner-$id.service"
    if systemctl is-active --quiet "$unit"; then units+=("$unit"); fi
  done <<<"$ids"
  # Freeze the listeners AND descendants before the final worker check. They
  # cannot pick up a job between that check and systemd stopping the units.
  if [ "${#units[@]}" -gt 0 ]; then
    trap 'systemctl thaw "${units[@]}" >/dev/null 2>&1 || true' EXIT
    systemctl freeze "${units[@]}" || {
      status unknown
      exit 0
    }
  fi
  # Stop each idle listener while frozen, even if a different repo is busy.
  # Busy one-job sessions can safely thaw: they renew/complete only that job.
  for unit in "${units[@]}"; do
    id=${unit#ci-runner-}
    id=${id%.service}
    uid=$(id -u "ci-$id") || {
      status unknown
      exit 0
    }
    if pgrep -u "$uid" -f '(^|/)Runner[.]Worker([[:space:]]|$)' >/dev/null; then
      continue
    else rc=$?; fi
    [ "$rc" -eq 1 ] || {
      status unknown
      exit 0
    }
    systemctl stop "$unit" || {
      status unknown
      exit 0
    }
  done
  if worker_active; then
    status worker-busy
    exit 0
  else rc=$?; fi
  [ "$rc" -eq 1 ] || {
    status unknown
    exit 0
  }
  if [ "${#units[@]}" -gt 0 ]; then
    systemctl stop "${units[@]}" || {
      status unknown
      exit 0
    }
  fi
  # Also catch any worker outside the stopped service cgroups.
  if worker_active; then
    status worker-busy
    exit 0
  else rc=$?; fi
  [ "$rc" -eq 1 ] || {
    status unknown
    exit 0
  }
  status drained
  ;;
reset-enrollment)
  id=${2:?repository id required}
  jq -e --arg id "$id" 'any(.[]; .id == $id)' "$repositories" >/dev/null
  unit="ci-runner-$id.service"
  if systemctl is-active --quiet "$unit"; then
    systemctl freeze "$unit"
    trap 'systemctl thaw "$unit" >/dev/null 2>&1 || true' EXIT
  fi
  if worker_active; then
    printf 'ci-vm: refusing to reset enrollment while a worker is active\n' >&2
    exit 3
  else rc=$?; fi
  [ "$rc" -eq 1 ] || exit 2
  systemctl stop "$unit"
  # Move only the known enrollment files out of the runner directory before
  # a new token is minted. Keep a root-only rollback copy; never print them.
  shopt -s nullglob
  files=("$runners/$id/.runner" "$runners/$id"/.credentials*)
  for file in "${files[@]}"; do
    if [ -e "$file" ] || [ -L "$file" ]; then
      if [ ! -f "$file" ] || [ -L "$file" ]; then
        printf 'ci-vm: refusing an unsafe enrollment file path for %s\n' "$id" >&2
        exit 1
      fi
    fi
  done
  backup=$(mktemp -d /var/lib/ci-vm/retired-enrollment.XXXXXXXX)
  chmod 0700 "$backup"
  for file in "${files[@]}"; do
    if [ -f "$file" ]; then mv "$file" "$backup/"; fi
  done
  systemctl reset-failed "$unit"
  printf 'ci-vm: %s enrollment reset; retired files retained in %s\n' "$id" "$backup"
  ;;
*) exit 2 ;;
esac
