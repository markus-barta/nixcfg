#!/usr/bin/env bash
# Bring a signed Pharos release to the hosts, without a change here and without a switch (OPS-1184).
#   scripts/pharos-put.sh [--dry-run] vVERSION [HOST...]
# The dashboard host comes first, its reporter changes with it. It stops at the first host that does not take the version and
# says what happened there; the hosts before it keep the new one. Started again, it passes over the hosts where it runs well.
# Back on one host: sudo container-version back pharosd (elsewhere pharos-beacon).
# Needs gh, jq, python3, tailscale and cosign: nix shell nixpkgs#cosign -c scripts/pharos-put.sh v...
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
dry=no
if [ "${1:-}" = --dry-run ]; then
  dry=yes
  shift
fi
tag=${1:-}
[[ $tag =~ ^v[0-9]{12}\.[0-9]+\.[0-9]+$ ]] || {
  sed -n '2,7s/^# //p' "${BASH_SOURCE[0]}" >&2
  exit 2
}
shift
image=ghcr.io/inspr-at/pharos/pharosd
specs=("$root"/hosts/*/docker/compose-spec.nix)
all=()
for service in pharosd pharos-beacon; do
  for spec in "${specs[@]}"; do
    host=${spec#"$root"/hosts/} host=${host%%/*}
    rc=0
    grep -q "^    $service = {" "$spec" || rc=$?
    [ $rc -le 1 ] || exit 1
    if [ $rc = 0 ] && [[ " ${all[*]-} " != *" $host:"* ]]; then all+=("$host:$service"); fi
  done
done
[[ ${all[0]-} == *:pharosd && " ${all[*]:1} " != *":pharosd "* ]] || {
  echo "the specs don't name exactly one host with the dashboard" >&2
  exit 1
}
wanted=()
for entry in "${all[@]}"; do
  if [ $# = 0 ] || [[ " $* " == *" ${entry%%:*} "* ]]; then wanted+=("$entry"); fi
done
[ $# = 0 ] || [ $# = ${#wanted[@]} ] || {
  echo "unknown host; there are: ${all[*]}" >&2
  exit 2
}

work=$(mktemp -d)
trap 'rm -r "${work:?}"' EXIT
for asset in release-set.json release-set.sigstore.json; do
  gh release download "$tag" --repo inspr-at/pharos --pattern "$asset" --dir "$work"
done
set_file=$work/release-set.json
cosign verify-blob --bundle "$work/release-set.sigstore.json" \
  --certificate-identity "https://github.com/inspr-at/pharos/.github/workflows/release.yml@refs/tags/$tag" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com "$set_file" >/dev/null
python3 "$root/scripts/pharos-release-metadata.py" validate --kind release-set "$set_file" >/dev/null
# The signature covers the digest, so nothing else has to say what the image is.
reference=$(jq -er --arg tag "$tag" 'select(.tag == $tag) | .reference' "$set_file")
[[ $reference =~ ^"$image":"${tag#v}"@sha256:[0-9a-f]{64}$ ]] || {
  echo "the release names another image: $reference" >&2
  exit 1
}
echo "signed: $reference"
echo "hosts: ${wanted[*]}"
[ $dry = no ] || exit 0

tailscale=$(command -v tailscale || echo /Applications/Tailscale.app/Contents/MacOS/Tailscale)
"$tailscale" status --json >"$work/tailnet.json"
for entry in "${wanted[@]}"; do
  host=${entry%%:*} service=${entry#*:}
  address=$(jq -er --arg host "$host" \
    '[.Peer[] | select((.DNSName | split(".")[0]) == $host) | .TailscaleIPs[0]] | if length == 1 then .[0] else error("not one address") end' \
    "$work/tailnet.json")
  port=22
  if [[ $host == csb* ]]; then port=2222; fi
  echo "== $host"
  rc=0
  ssh -n -o BatchMode=yes -p "$port" "mba@$address" sudo container-version put "$service" "${reference#"$image":}" 2>&1 |
    tee "$work/said" || rc=${PIPESTATUS[0]}
  if [ "$rc" = 2 ] && grep -q "this version runs already and is well" "$work/said"; then continue; fi
  case $rc in
  0) continue ;;
  2) said="nothing changed there" ;;
  3) said="the version before runs there again" ;;
  *) said="LOOK THERE NOW: sudo container-version list" ;;
  esac
  echo "stopped at $host (code $rc): $said. The hosts after it are unchanged." >&2
  exit "$rc"
done
