#!/usr/bin/env bash
# OPS-430: containers that use the host's root certificates, and the check that tells who trusts a withdrawn one.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fail() {
  echo "T146: $*" >&2
  exit 1
}

# The module: who gets the folder, and what the others keep.
nix-instantiate --eval --strict "${repo}/tests/container-roots-eval.nix" >/dev/null || fail "module evaluation"

# The folder, built from the public nixpkgs bundle.
folder="$(nix-build --no-out-link -E "
  with import <nixpkgs> { };
  callPackage ${repo}/modules/shared/compose-stack/ca-certificates.nix {
    bundle = \"\${cacert}/etc/ssl/certs/ca-bundle.crt\";
  }")"
roots="$(grep -c 'BEGIN CERTIFICATE' "${folder}/ca-certificates.crt")"
[ "$roots" -gt 100 ] || fail "only $roots root certificates"
[ "$(find "$folder" -name 'root-*.pem' | wc -l)" -eq "$roots" ] || fail "not every root is a file of its own"
cmp "${folder}/ca-certificates.crt" "${folder}/ca-bundle.crt" || fail "the two bundle names differ"
[ "$(find "$folder" -type l -name '*.[0-9]*' | wc -l)" -eq "$roots" ] || fail "not every root can be looked up by its hash"
# A container sees only this folder, so no link may lead out of it.
while read -r link; do
  target="$(readlink "$link")"
  case "$target" in */*) fail "link leads out: $link -> $target" ;; esac
  [ -s "${folder}/${target}" ] || fail "broken link: $link"
done < <(find "$folder" -type l)

# The check: the certificate in it is the one it names, and it finds exactly that one.
CONTAINER_ROOT_CHECK_TEST=1
# shellcheck source=scripts/container-root-check.sh
source "${repo}/scripts/container-root-check.sh"
set -euo pipefail
pem() { printf '%s\n%s\n%s\n' '-----BEGIN CERTIFICATE-----' "$(fold -w "$1" <<<"$withdrawn")" '-----END CERTIFICATE-----'; }
print="$(pem 64 | openssl x509 -noout -fingerprint -sha256 | cut -d= -f2 | tr -d ':' | tr '[:upper:]' '[:lower:]')"
grep -qx "# ${print}" "${repo}/scripts/container-root-check.sh" || fail "the check looks for another certificate"
if holds <"${folder}/ca-certificates.crt"; then fail "nixpkgs trusts the withdrawn certificate again"; fi
{
  cat "${folder}/ca-certificates.crt"
  pem 64
} | holds || fail "not found in a bundle without names"
{
  cat "${folder}/ca-certificates.crt"
  pem 76 | sed 's/$/\r/'
} | holds || fail "not found with other line ends"
if holds </dev/null; then fail "found in nothing"; fi
# A Java key store holds the certificate itself between other bytes.
{
  printf 'key store \000'
  pem 64 | openssl x509 -outform der
  printf 'more'
} | java_holds || fail "not found in a key store"
if openssl x509 -in "${folder}/root-001.pem" -outform der | java_holds; then fail "found in another certificate"; fi

# Containers that cannot be read are never "ok".
docker() { return 1; }
running="broken"
state=0
said="$(check broken)" || state=$?
[ "$state" = 2 ] && [[ "$said" == "broken UNKNOWN"* ]] || fail "an unreadable container counts as checked: $said"

echo "T146 ok: ${roots} root certificates"
