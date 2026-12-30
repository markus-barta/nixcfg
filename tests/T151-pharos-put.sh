#!/usr/bin/env bash
# scripts/pharos-put.sh with made-up tools: only a signed release goes out, the dashboard first, and it stops at the first
# host that does not take the version (OPS-1184).
# shellcheck disable=SC2016 # the made-up tools expand their own variables
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
work=$(mktemp -d)
trap 'rm -r "${work:?}"' EXIT
mkdir "$work/bin"
export WORK=$work
digest=sha256:$(printf 'a%.0s' {1..64})
fake() {
  printf '#!/usr/bin/env bash\n%s\n' "$2" >"$work/bin/$1"
  chmod +x "$work/bin/$1"
}
fake gh 'while [ $# -gt 0 ]; do case $1 in --pattern) f=$2 ;; --dir) d=$2 ;; esac; shift; done; cp "$WORK/release.json" "$d/$f"'
fake cosign '[ ! -e "$WORK/unsigned" ]'
fake python3 'exit 0'
fake tailscale 'cat "$WORK/tailnet.json"'
fake ssh 'echo "$*" >>"$WORK/ssh.log"
if grep -q "$(cat "$WORK/refuses")" <<<"$*"; then exit 3; fi
if grep -q "$(cat "$WORK/has")" <<<"$*"; then echo "nothing changed: this version runs already and is well" >&2; exit 2; fi
if grep -q "$(cat "$WORK/busy")" <<<"$*"; then echo "nothing changed: this version runs already, but not well" >&2; exit 2; fi'
jq -n '{Peer: ([["csb0", 1], ["csb1", 2], ["hsb0", 3], ["hsb1", 4], ["hsb8", 5], ["hsb9", 6]]
  | map({key: .[0], value: {DNSName: (.[0] + ".example."), TailscaleIPs: ["192.0.2.\(.[1])"]}}) | from_entries)}' >"$work/tailnet.json"
release() { jq -n --arg r "$1" '{tag: "v261229120000.0.0", reference: $r}' >"$work/release.json"; }
put() {
  : >"$work/ssh.log"
  rc=0
  PATH=$work/bin:$PATH "$root/scripts/pharos-put.sh" "$@" >"$work/out" 2>&1 || rc=$?
}
fail() {
  echo "T151: $1 (rc $rc)" >&2
  cat "$work/out" "$work/ssh.log" >&2
  exit 1
}
good=ghcr.io/inspr-at/pharos/pharosd:261229120000.0.0@$digest
release "$good"
for who in refuses has busy; do echo nobody >"$work/$who"; done

put v261229120000.0.0
[ $rc = 0 ] && [ "$(wc -l <"$work/ssh.log")" -eq 6 ] || fail "all six hosts"
[ "$(head -1 "$work/ssh.log")" = "-n -o BatchMode=yes -p 2222 mba@192.0.2.2 sudo container-version put pharosd 261229120000.0.0@$digest" ] ||
  fail "the dashboard first"
[ "$(grep -c "put pharos-beacon 261229120000.0.0@$digest" "$work/ssh.log")" = 5 ] || fail "five reporters"

put v261229120000.0.0 hsb9
[ $rc = 0 ] && [ "$(cut -d' ' -f5,6 "$work/ssh.log")" = "22 mba@192.0.2.6" ] || fail "one host"
put --dry-run v261229120000.0.0
[ $rc = 0 ] && [ ! -s "$work/ssh.log" ] || fail "a dry run touches nothing"
put v261229120000.0.0 hsb7
[ $rc = 2 ] && [ ! -s "$work/ssh.log" ] || fail "an unknown host"
put latest
[ $rc = 2 ] && [ ! -s "$work/ssh.log" ] || fail "no release tag"

echo 192.0.2.1 >"$work/refuses"
put v261229120000.0.0
[ $rc = 3 ] && [ "$(wc -l <"$work/ssh.log")" -eq 2 ] || fail "stops at the first host that refuses"
grep -q "the version before runs there again" "$work/out" || fail "says what happened"
echo nobody >"$work/refuses"
echo 192.0.2.2 >"$work/has"
put v261229120000.0.0
[ $rc = 0 ] && [ "$(wc -l <"$work/ssh.log")" -eq 6 ] || fail "passes over a host that has it already"
echo nobody >"$work/has"
echo 192.0.2.2 >"$work/busy"
put v261229120000.0.0
[ $rc = 2 ] && [ "$(wc -l <"$work/ssh.log")" -eq 1 ] || fail "nothing changed for another reason"
echo nobody >"$work/busy"

# Without the dashboard's host nothing goes out.
mkdir -p "$work/repo/scripts"
cp "$root/scripts/pharos-put.sh" "$work/repo/scripts/"
for host in csb0 hsb0; do
  mkdir -p "$work/repo/hosts/$host/docker"
  cp "$root/hosts/$host/docker/compose-spec.nix" "$work/repo/hosts/$host/docker/"
done
: >"$work/ssh.log"
rc=0
PATH=$work/bin:$PATH "$work/repo/scripts/pharos-put.sh" v261229120000.0.0 >"$work/out" 2>&1 || rc=$?
[ $rc = 1 ] && [ ! -s "$work/ssh.log" ] || fail "no dashboard"

release "ghcr.io/somebody/pharosd:261229120000.0.0@$digest"
put v261229120000.0.0
[ $rc != 0 ] && [ ! -s "$work/ssh.log" ] || fail "another image"
release "$good"
touch "$work/unsigned"
put v261229120000.0.0
[ $rc != 0 ] && [ ! -s "$work/ssh.log" ] || fail "no signature"
echo "T151: ok"
