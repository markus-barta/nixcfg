#!/usr/bin/env bash
# OPS-841 / OPS-898: post-quantum hybrid age identity for agenix (phase C0).
#
# 1. Evaluation: all six enrolled hosts add /run/age-pq/identity.txt next
#    to the SSH host keys, agenixInstall runs after the identity script, agenix
#    decrypts with age >= 1.3. All active NixOS hosts now use the module.
# 2. Behaviour: the generated activation snippet runs in a scratch root and
#    must create a 0400 hybrid identity plus an age1pq1 recipient, keep the same
#    identity on a second run, round-trip a throwaway value, set aside empty or
#    malformed files (age refuses every -i list with a malformed identity), and
#    never fail the activation under NixOS' ERR trap. No real secret is touched.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
flake="${T135_FLAKE:-$repo}"
ev() { nix eval --json "${flake}#nixosConfigurations.$1.config.$2"; }

for host in hsb1 csb1 hsb0 hsb8 hsb9 csb0; do
  paths="$(ev "$host" age.identityPaths)"
  deps="$(ev "$host" system.activationScripts.agenixInstall.deps)"
  agebin="$(nix eval --raw "${flake}#nixosConfigurations.$host.config.age.ageBin")"

  PYTHONDONTWRITEBYTECODE=1 python3 - "$host" "$paths" "$deps" "$agebin" <<'PY'
import json, re, sys
host, paths, deps, agebin = sys.argv[1], json.loads(sys.argv[2]), json.loads(sys.argv[3]), sys.argv[4]
fail = []
if paths[-1:] != ["/run/age-pq/identity.txt"]:
    fail.append(f"{host} identityPaths must end with the validated runtime copy: {paths}")
if any(p.startswith("/etc/age/") for p in paths):
    fail.append(f"agenix must never read the stored identity directly: {paths}")
if not any(p.startswith("/etc/ssh/ssh_host_") for p in paths):
    fail.append(f"{host} identityPaths lost the SSH host keys: {paths}")
if "pqAgeIdentity" not in deps:
    fail.append(f"agenixInstall must depend on pqAgeIdentity: {deps}")
m = re.search(r"-age-(\d+)\.(\d+)\.(\d+)/bin/age$", agebin)
if not m or tuple(map(int, m.groups())) < (1, 3, 0):
    fail.append(f"agenix must decrypt with age >= 1.3: {agebin}")
for f in fail:
    print("FAIL", host, f)
if fail:
    sys.exit(1)
print("ok eval:", host, "identityPaths", paths, "| agenixInstall deps", deps, "|", agebin.rsplit("/", 3)[-3])
PY
done

# The shared module's activation behaviour is exercised once, using the pilot.
agebin="$(nix eval --raw "${flake}#nixosConfigurations.hsb1.config.age.ageBin")"
script="$(nix eval --raw "${flake}#nixosConfigurations.hsb1.config.system.activationScripts.pqAgeIdentity.text")"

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
  sed -e "s|/etc/age/|$work/etc/age/|g" -e "s|/run/age-pq/|$work/run/age-pq/|g" -e 's/-o root -g root //' -e 's/chown root:root /true /' \
    -e "s|$(dirname "$agebin")/|$agedir/|g")"
# Same frame as NixOS' activation script: no -e, an ERR trap, exit with _status.
run() {
  bash -c "_status=0; trap '_status=1 _localstatus=\$?' ERR; _localstatus=0
$snippet
exit \$_status"
}

run >/dev/null
id="$work/etc/age/pq-identity.txt"
rc="$work/etc/age/pq-recipient.txt"
active="$work/run/age-pq/identity.txt"
if [ "$(stat -c %a "$active" 2>/dev/null || stat -f %Lp "$active")" != 400 ] || ! cmp -s "$id" "$active"; then
  echo "FAIL runtime copy missing, wrong mode or different from the identity"
  exit 1
fi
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

# age-keygen itself fails (no memory, damaged store path), once or on every call: the
# identity is fine and must stay where it is, or every hybrid file of the host is lost (OPS-905).
mkdir -p "$work/fakegen"
for failing in 'once' 'always'; do
  rm -f "$work/calls"
  # shellcheck disable=SC2016 # the stand-in's own variables must stay literal
  printf '#!%s\nif [ "$1" = -y ]; then echo x >>"%s"; { [ %s = always ] || [ "$(wc -l <"%s")" -eq 1 ]; } && exit 1; fi\nexec %s "$@"\n' \
    "$(command -v bash)" "$work/calls" "$failing" "$work/calls" "$agedir/age-keygen" >"$work/fakegen/age-keygen"
  chmod +x "$work/fakegen/age-keygen"
  good="$snippet"
  snippet="${snippet//"$agedir/age-keygen"/"$work/fakegen/age-keygen"}"
  run >/dev/null 2>&1 || {
    echo "FAIL activation failed when age-keygen failed ($failing)"
    exit 1
  }
  snippet="$good"
  now="$(sha256sum "$id" 2>/dev/null || shasum -a 256 "$id")"
  moved=("$work"/etc/age/pq-identity.txt.invalid-*)
  if [ "$now" != "$before" ] || [ -e "${moved[0]}" ]; then
    echo "FAIL a valid identity was moved or replaced because age-keygen failed ($failing)"
    exit 1
  fi
  [ -s "$work/calls" ] || {
    echo "FAIL the stand-in for age-keygen was not used"
    exit 1
  }
done
run >/dev/null

for bad in empty malformed; do
  chmod u+w "$id"
  if [ "$bad" = empty ]; then : >"$id"; else printf 'not an age identity\n' >"$id"; fi
  run >/dev/null 2>&1 || {
    echo "FAIL activation failed with a $bad identity file"
    exit 1
  }
  if [ ! -s "$id" ] || ! "$agedir/age-keygen" -y "$id" 2>/dev/null | grep -q '^age1pq1'; then
    echo "FAIL no valid identity after a $bad file"
    exit 1
  fi
done
leftovers=("$work"/etc/age/pq-identity.txt.invalid-*)
if [ "${#leftovers[@]}" -lt 2 ] || [ ! -e "${leftovers[0]}" ]; then
  echo "FAIL both unusable identity files must be kept (unique names): ${#leftovers[@]}"
  exit 1
fi
cmp -s "$id" "$active" || {
  echo "FAIL runtime copy not refreshed after a replacement"
  exit 1
}

# Quarantine that cannot happen (read-only file system, immutable file): a
# stand-in mv refuses every set-aside rename. agenix must not see the malformed
# file, and a classic file must still decrypt through agenix's own loop.
chmod u+w "$id"
printf 'not an age identity\n' >"$id"
mkdir -p "$work/fakebin"
realmv="$(command -v mv)"
# shellcheck disable=SC2016 # the stand-in's $* and $@ must stay literal
printf '#!%s\ncase "${*: -1}" in *.invalid-*) echo "mv: simulated failure" >&2; exit 1 ;; esac\nexec %s "$@"\n' \
  "$(command -v bash)" "$realmv" >"$work/fakebin/mv"
chmod +x "$work/fakebin/mv"
out="$(PATH="$work/fakebin:$PATH" run 2>&1)" || {
  echo "FAIL activation failed when quarantine was impossible: $out"
  exit 1
}
if [ -e "$active" ] || ! grep -q 'WARNING: hybrid identity step failed' <<<"$out"; then
  echo "FAIL a malformed identity reached agenix or no warning: $out"
  exit 1
fi
printf '%s' "$probe" | "$agedir/age" -r "$("$agedir/age-keygen" -y "$work/classic.txt")" -o "$work/classic.age"
ids=()
for identity in "$work/classic.txt" "$active"; do # agenix's own identity loop
  test -r "$identity" || continue
  ids+=(-i "$identity")
done
got="$("$agedir/age" --decrypt "${ids[@]}" "$work/classic.age")" || got=""
[ "$got" = "$probe" ] || {
  echo "FAIL classic decryption broke while the stored identity was malformed"
  exit 1
}
rm -f "$id"
run >/dev/null 2>&1
cmp -s "$id" "$active" || {
  echo "FAIL no recovery after the directory became writable again"
  exit 1
}
temps=("$work"/etc/age/.pq-identity.new.*)
if [ -e "${temps[0]}" ]; then
  echo "FAIL a staging file was left behind"
  exit 1
fi

# A failing step must only warn: the activation still exits 0 and no identity appears.
fresh="$(mktemp -d)"
mkdir -p "$fresh/etc"
chmod 0555 "$fresh/etc"
snippet2="${snippet//$work/$fresh}"
out="$(bash -c "_status=0; trap '_status=1 _localstatus=\$?' ERR; _localstatus=0
$snippet2
exit \$_status" 2>&1)" || {
  chmod 0755 "$fresh/etc"
  rm -r "$fresh"
  echo "FAIL a failed identity step failed the activation: $out"
  exit 1
}
chmod 0755 "$fresh/etc"
if [ -e "$fresh/etc/age/pq-identity.txt" ] || ! grep -q 'WARNING: hybrid identity step failed' <<<"$out"; then
  rm -r "$fresh"
  echo "FAIL expected only a warning and no identity: $out"
  exit 1
fi
rm -r "$fresh"
echo "ok behaviour: 0400 hybrid identity + validated runtime copy, 0444 age1pq1 recipient, idempotent, round trip, classic key refused, empty and malformed files kept under unique names, impossible quarantine keeps agenix working, failures only warn"
