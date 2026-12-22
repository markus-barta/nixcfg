#!/usr/bin/env bash
# Which containers still trust a root certificate that was withdrawn? (OPS-430)
#
# Looks for the certificate itself. Most images carry bundles without names, so
# a search for the name finds nothing there and says "clean" about all of them.
#
# Read-only, runs on a host:
#   ssh HOST 'bash -s' < scripts/container-root-check.sh          every running container
#   ssh HOST 'bash -s -- NAME...' < scripts/container-root-check.sh   these containers
# One line per container: ok, TRUSTS with the places, or UNKNOWN. The copy inside
# pip counts as ok and is named: only pip itself uses it, while it installs.
# Exit 1 if one trusts it, 2 if one could not be checked.
set -uo pipefail

# emSign ECC Root CA - G3, withdrawn 2026-10. SHA-256 of the certificate:
# 86a1ecba089c4a8d3bbe2734c612ba341d813e043cf9e8a862cd5c57a36bbe6b
withdrawn="
MIICTjCCAdOgAwIBAgIKPPYHqWhwDtqLhDAKBggqhkjOPQQDAzBrMQswCQYDVQQG
EwJJTjETMBEGA1UECxMKZW1TaWduIFBLSTElMCMGA1UEChMcZU11ZGhyYSBUZWNo
bm9sb2dpZXMgTGltaXRlZDEgMB4GA1UEAxMXZW1TaWduIEVDQyBSb290IENBIC0g
RzMwHhcNMTgwMjE4MTgzMDAwWhcNNDMwMjE4MTgzMDAwWjBrMQswCQYDVQQGEwJJ
TjETMBEGA1UECxMKZW1TaWduIFBLSTElMCMGA1UEChMcZU11ZGhyYSBUZWNobm9s
b2dpZXMgTGltaXRlZDEgMB4GA1UEAxMXZW1TaWduIEVDQyBSb290IENBIC0gRzMw
djAQBgcqhkjOPQIBBgUrgQQAIgNiAAQjpQy4LRL1KPOxst3iAhKAnjlfSU2fySU0
WXTsuwYc58Byr+iuL+FBVIcUqEqy6HyC5ltqtdyzdc6LBtCGI79G1Y4PPwT01xyS
fvalY8L1X44uT6EYGQIrMgqCZH0Wk9GjQjBAMB0GA1UdDgQWBBR8XQKEE9TMipuB
zhccLikenEhjQjAOBgNVHQ8BAf8EBAMCAQYwDwYDVR0TAQH/BAUwAwEB/zAKBggq
hkjOPQQDAwNpADBmAjEAvvNhzwIQHWSVB7gYboiFBS+DCBeQyh+KTOgNG3qxrdWB
CUfvO6wIBHxcmbHtRwfSAjEAnbpV/KlK6O3t5nYBQnvI+GDZjVGLVTv7jHvrZQnD
+JbNR6iC8hZVdyR+EhCVBCyj
"
withdrawn="${withdrawn//$'\n'/}"

# Reads PEM files from standard input, one after the other.
holds() { [ "$(tr -d '\r\n' | grep -cF -- "$withdrawn")" != 0 ]; }

# What `docker cp` packs as an archive, unpacked to standard output.
content() { docker cp -L "$1:$2" - 2>/dev/null | tar -xOf - 2>/dev/null; }

check() {
  local container="$1" places=() seen=no pip='' path text state
  if ! grep -qxF -- "$container" <<<"$running"; then
    echo "$container UNKNOWN: not running"
    return 2
  fi
  for path in /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-bundle.crt /etc/ssl/cert.pem \
    /etc/pki/tls/certs/ca-bundle.crt /etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem; do
    text="$(content "$container" "$path")"
    [ -n "$text" ] || continue
    seen=yes
    if holds <<<"$text"; then places+=("$path"); fi
  done
  # Single files. Their links lead out of the folder, so a shell in the
  # container has to follow them; an image without one has no such links.
  if content "$container" /etc/ssl/certs | holds ||
    docker exec "$container" sh -c 'cat /etc/ssl/certs/* 2>/dev/null' 2>/dev/null | holds; then
    places+=("/etc/ssl/certs/*")
  fi
  while read -r path; do
    case "$path" in /*) ;; *) continue ;; esac
    seen=yes
    if content "$container" "$path" | holds; then
      case "$path" in
      */pip/_vendor/*) pip=" (the copy inside pip has it)" ;;
      *) places+=("$path") ;;
      esac
    fi
  done < <(docker exec "$container" sh -c 'find / -xdev -path "*/certifi/cacert.pem" 2>/dev/null' 2>/dev/null)
  # Node.js has a list of its own and uses the folder only with --use-openssl-ca.
  state="$(docker exec "$container" node -e '
    const own = require("tls").rootCertificates.join("").replace(/[\r\n]/g, "").includes(process.argv[1]);
    const folder = (process.env.NODE_OPTIONS || "").split(" ").includes("--use-openssl-ca");
    console.log(folder ? "node:folder" : own ? "node:TRUSTS" : "node:ok")' "$withdrawn" 2>/dev/null | grep '^node:')"
  if [ "$state" = node:TRUSTS ]; then places+=("Node.js"); fi

  if [ "${#places[@]}" -gt 0 ]; then
    echo "$container TRUSTS: ${places[*]}$pip"
    return 1
  elif [ "$seen" = no ] && [ -z "$state" ]; then
    echo "$container ok: no root certificates found"
  else
    echo "$container ok$pip"
  fi
}

main() {
  local result=0 container status names=("$@")
  running="$(docker container ls --format '{{.Names}}' | sort)"
  [ -n "$running" ] || {
    echo "no running containers, or no access to docker" >&2
    return 2
  }
  [ "$#" -gt 0 ] || mapfile -t names <<<"$running"
  for container in "${names[@]}"; do
    check "$container"
    status=$?
    if [ "$status" = 1 ] || { [ "$status" = 2 ] && [ "$result" = 0 ]; }; then result=$status; fi
  done
  return "$result"
}

# Sourced by its test; run in every other case, also from standard input.
if [ -z "${CONTAINER_ROOT_CHECK_TEST:-}" ]; then main "$@"; fi
