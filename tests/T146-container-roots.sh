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
# Two roots with one subject, as when a root is renewed: each keeps a hash link of its own.
twins="$(nix-build --no-out-link -E "
  with import <nixpkgs> { };
  callPackage ${repo}/modules/shared/compose-stack/ca-certificates.nix {
    bundle = runCommand \"two-roots\" { nativeBuildInputs = [ openssl ]; } ''
      for n in 1 2; do
        openssl req -x509 -newkey rsa:2048 -nodes -subj '/CN=T146 same name' -days 2 -keyout key -out \$n.pem
      done
      cat 1.pem 2.pem > \$out
    '';
  }")"
hash="$(openssl x509 -in "${twins}/root-001.pem" -noout -hash)"
if [ ! -e "${twins}/${hash}.0" ] || [ ! -e "${twins}/${hash}.1" ] || cmp -s "${twins}/${hash}.0" "${twins}/${hash}.1"; then
  fail "two roots with one subject do not both have a hash link"
fi
# A container sees only this folder, so no link may lead out of it.
while read -r link; do
  target="$(readlink "$link")"
  case "$target" in */*) fail "link leads out: $link -> $target" ;; esac
  [ -s "${folder}/${target}" ] || fail "broken link: $link"
done < <(find "$folder" -type l)

# The check, and that today's public bundle passes it.
python3 -B "${repo}/tests/test_container_root_check.py" || fail "the check"
python3 -B - "${repo}/scripts/container-root-check.py" "${folder}/ca-certificates.crt" <<'PYTHON' || fail "nixpkgs trusts the withdrawn certificate again"
import runpy, sys
sys.exit(runpy.run_path(sys.argv[1])["holds"](open(sys.argv[2], "rb").read()))
PYTHON

echo "T146 ok: ${roots} root certificates"
