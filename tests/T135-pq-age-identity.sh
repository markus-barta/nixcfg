#!/usr/bin/env bash
# OPS-841: post-quantum hybrid age identity for agenix (pilot on hsb1).
#
# 1. Evaluation: hsb1 adds /etc/age/pq-identity.txt to age.identityPaths next
#    to the SSH host keys, agenixInstall runs after the identity script, agenix
#    decrypts with age >= 1.3, and a host without the module keeps its paths.
# 2. Behaviour: the generated activation snippet runs in a scratch root and
#    must create a 0400 hybrid identity plus an age1pq1 recipient, keep the same
#    identity on a second run, set aside an empty leftover, and round-trip a
#    throwaway value (no real secret is touched).
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
flake="${T135_FLAKE:-$repo}"
ev() { nix eval --json "${flake}#nixosConfigurations.$1.config.$2"; }

paths="$(ev hsb1 age.identityPaths)"
deps="$(ev hsb1 system.activationScripts.agenixInstall.deps)"
agebin="$(nix eval --raw "${flake}#nixosConfigurations.hsb1.config.age.ageBin")"
script="$(nix eval --raw "${flake}#nixosConfigurations.hsb1.config.system.activationScripts.pqAgeIdentity.text")"
other="$(ev hsb0 age.identityPaths)"

PYTHONDONTWRITEBYTECODE=1 python3 - "$paths" "$deps" "$agebin" "$other" <<'PY'
import json, re, sys
paths, deps, agebin, other = json.loads(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3], json.loads(sys.argv[4])
fail = []
if paths[-1:] != ["/etc/age/pq-identity.txt"]:
    fail.append(f"hsb1 identityPaths must end with the hybrid identity: {paths}")
if not any(p.startswith("/etc/ssh/ssh_host_") for p in paths):
    fail.append(f"hsb1 identityPaths lost the SSH host keys: {paths}")
if "pqAgeIdentity" not in deps:
    fail.append(f"agenixInstall must depend on pqAgeIdentity: {deps}")
m = re.search(r"-age-(\d+)\.(\d+)\.(\d+)/bin/age$", agebin)
if not m or tuple(map(int, m.groups())) < (1, 3, 0):
    fail.append(f"agenix must decrypt with age >= 1.3: {agebin}")
if any("pq-identity" in p for p in other):
    fail.append(f"hsb0 must not get the pilot identity: {other}")
for f in fail:
    print("FAIL", f)
if fail:
    sys.exit(1)
print("ok eval: identityPaths", paths, "| agenixInstall deps", deps, "|", agebin.rsplit("/", 3)[-3])
PY

# Linux (CI): realise hsb1's own age. Elsewhere pass T135_AGE_BIN_DIR (an age >= 1.3 bin dir).
if [ -n "${T135_AGE_BIN_DIR:-}" ]; then
  agedir="$T135_AGE_BIN_DIR"
else
  agedir="$(nix build --no-link --print-out-paths "${flake}#nixosConfigurations.hsb1.pkgs.age")/bin"
fi
work="$(mktemp -d)"
trap 'chmod -R u+w "$work" 2>/dev/null; rm -r "$work"' EXIT
# Run the real snippet against a scratch root; only ownership calls are neutralised (CI is not root).
snippet="$(printf '%s\n' "$script" |
  sed -e "s|/etc/age/|$work/etc/age/|g" -e 's/-o root -g root //' -e 's/chown root:root /true /' \
    -e "s|$(dirname "$agebin")/|$agedir/|g")"
run() { bash -euo pipefail -c "$snippet"; }

run >/dev/null
id="$work/etc/age/pq-identity.txt"
rc="$work/etc/age/pq-recipient.txt"
[ "$(stat -c %a "$id" 2>/dev/null || stat -f %Lp "$id")" = 400 ] || {
  echo "FAIL identity mode"
  exit 1
}
[ "$(stat -c %a "$rc" 2>/dev/null || stat -f %Lp "$rc")" = 444 ] || {
  echo "FAIL recipient mode"
  exit 1
}
grep -q '^age1pq1' "$rc" || {
  echo "FAIL recipient is not hybrid"
  exit 1
}
before="$(sha256sum "$id" 2>/dev/null || shasum -a 256 "$id")"
run >/dev/null
after="$(sha256sum "$id" 2>/dev/null || shasum -a 256 "$id")"
[ "$before" = "$after" ] || {
  echo "FAIL identity changed on the second run"
  exit 1
}

probe="t135-$RANDOM-$RANDOM"
got="$(printf '%s' "$probe" | "$agedir/age" -R "$rc" | "$agedir/age" -d -i "$id")"
[ "$got" = "$probe" ] || {
  echo "FAIL round trip"
  exit 1
}
# A classic X25519 identity must not open a hybrid-only file.
"$agedir/age-keygen" -o "$work/classic.txt" 2>/dev/null
if printf '%s' "$probe" | "$agedir/age" -R "$rc" | "$agedir/age" -d -i "$work/classic.txt" >/dev/null 2>&1; then
  echo "FAIL classic identity opened a hybrid-only file"
  exit 1
fi

chmod u+w "$id"
: >"$id"
run >/dev/null
leftovers=("$work"/etc/age/pq-identity.txt.empty-*)
if [ ! -e "${leftovers[0]}" ]; then
  echo "FAIL empty leftover not set aside"
  exit 1
fi
if [ ! -s "$id" ] || ! grep -q '^age1pq1' "$rc"; then
  echo "FAIL no new identity after an empty leftover"
  exit 1
fi
echo "ok behaviour: 0400 hybrid identity, 0444 age1pq1 recipient, idempotent, round trip, classic key refused, empty leftover replaced"
