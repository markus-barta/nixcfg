#!/usr/bin/env bash
set -euo pipefail

# Guard: macOS ships bash 3.2, where `set -e` does NOT abort on a failing
# bare `[[ ]]` — this script would report a FALSE PASS. CI runs bash 5.
if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf '%s: bash %s is too old -- set -e does not abort on a failing [[ ]], so this test would FALSELY PASS. Run under bash 5: nix run nixpkgs#bash -- %s\n' \
    "${0##*/}" "$BASH_VERSION" "$0" >&2
  exit 2
fi

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
registry="$repo_root/modules/pharos-host-preferences.json"

jq -e '
  (.hosts | keys) == ["csb0", "csb1", "hsb0", "hsb1", "hsb8", "hsb9"]
' "$registry" >/dev/null

compose="$repo_root/hosts/csb1/docker/compose-spec.nix"
host_config="$repo_root/hosts/csb1/configuration.nix"
[[ "$(grep -Fc 'PHAROS_CURRENT_KERNEL_MODULES_DIR=/host/run/current-system/kernel-modules/lib/modules' "$compose")" == 1 ]]
[[ "$(grep -Fc '/run/current-system/kernel-modules/lib/modules:/host/run/current-system/kernel-modules/lib/modules:ro' "$compose")" == 1 ]]
# OPS-911: a Pharos rollback cannot restore the revoked credential.
if grep -Eq 'pharos-nixcfg-dispatch|nixcfg-dispatch-token' "$host_config" "$compose"; then
  echo 'csb1 still provisions a Pharos dispatch credential' >&2
  exit 1
fi
# PHAROS-345: Pharos 2 reads none of these settings.
for gone in PHAROS_HOST_PREFERENCES_PATH PHAROS_NIXCFG_DISPATCH PHAROS_ALERT_WEBHOOK \
  PHAROS_MANIFEST_PATHS PHAROS_HTTP_PROBES_PATH PHAROS_DEPLOYED_ARTIFACT; do
  if grep -Fq "$gone" "$compose"; then
    echo "$gone is still set for csb1" >&2
    exit 1
  fi
done
[[ "$(grep -Fc 'PHAROS_FLEET_DATA_FILE=/fleet-data/fleet.json' "$compose")" == 1 ]]
[[ "$(grep -Fc '/var/lib/pharos-fleet:/fleet-data:ro' "$compose")" == 1 ]]
grep -Fq '"d /var/lib/pharos-fleet 0755 mba users -"' "$host_config"
# PHAROS-358 / OPS-921: staged beacon token hashes, root-written, read-only in pharosd.
[[ "$(grep -Fc 'PHAROS_BEACON_TOKEN_ROTATION_FILE=/run/pharos-beacon-rotation/pending.json' "$compose")" == 1 ]]
[[ "$(grep -Fc '/var/lib/pharos-beacon-rotation:/run/pharos-beacon-rotation:ro' "$compose")" == 1 ]]
grep -Fq '"d /var/lib/pharos-beacon-rotation 0755 root root -"' "$host_config"
[[ "$(grep -Fc 'PHAROS_HOST_PROBES_PATH=/config/host-probes.json' "$compose")" == 1 ]]
[[ "$(grep -Fc 'PHAROS_OPERATOR_TOKEN_HASH_FILE=/run/secrets/pharos-operator-token-hash' "$compose")" == 1 ]]
[[ "$(grep -Fc '/run/agenix/csb1-pharos-operator-token-hash:/run/secrets/pharos-operator-token-hash:ro' "$compose")" == 1 ]]
[[ "$(grep -Fc '/etc/pharos/host-probes.json:/config/host-probes.json:ro' "$compose")" == 1 ]]
grep -A2 -F '"pharos/host-probes.json" = {' "$host_config" | grep -Fq 'mode = "0444";'
probes="$repo_root/hosts/csb1/docker/pharos/host-probes.json"
jq -e '
  .schema == "inspr.pharos.host-probes.v1" and .version == 1
  and (.probe_interval_secs | . >= 10 and . <= 3600)
  and (.hosts | length > 0 and length <= 64)
  and ([.hosts[].host] | length == (unique | length))
  and all(.hosts[]; (.target | type == "string")
    and (if .host == "csb0" or .host == "csb1" then .tcp_port == 2222 else has("tcp_port") | not end))
' "$probes" >/dev/null
for host in csb0 csb1 hsb0 hsb1 hsb8 hsb9; do
  beacon_compose="$repo_root/hosts/$host/docker/compose-spec.nix"
  [[ "$(grep -Fc 'PHAROS_PREFERENCES_FILE=/etc/pharos/host-preferences.json' "$beacon_compose")" == 1 ]]
  [[ "$(grep -Fc '/run/pharos-preferences:/etc/pharos:ro' "$beacon_compose")" == 1 ]]
  # PHAROS-341: the next boot's kernel needs both, at their own paths.
  [[ "$(grep -Fc '/nix/var/nix/profiles:/nix/var/nix/profiles:ro' "$beacon_compose")" == 1 ]]
  [[ "$(grep -Fc '/nix/store:/nix/store:ro' "$beacon_compose")" == 1 ]]
  if grep -Fq 'PHAROS_DEPLOYED_ARTIFACT' "$beacon_compose"; then
    echo "deployed-artifact evidence set for $host before the server has moved" >&2
    exit 1
  fi
  if grep -Fq '/etc/pharos/host-preferences.json:/etc/pharos/host-preferences.json' \
    "$beacon_compose"; then
    echo "generation-pinning preferences file mount found for $host" >&2
    exit 1
  fi
done
grep -Fq 'environment.etc."pharos/host-preferences.json".source = ./pharos-host-preferences.json;' \
  "$repo_root/modules/common.nix"
grep -Fq 'system.activationScripts.pharosHostPreferences' "$repo_root/modules/common.nix"
grep -Fq \
  'install -m 0644 /etc/pharos/host-preferences.json /run/pharos-preferences/.host-preferences.json.tmp' \
  "$repo_root/modules/common.nix"
grep -Fq \
  'mv -f /run/pharos-preferences/.host-preferences.json.tmp /run/pharos-preferences/host-preferences.json' \
  "$repo_root/modules/common.nix"

# The registry is edited by hand in a pull request, and a beacon drops the whole
# file when one value in it is wrong. Accept and refuse what the pinned beacon does
# (pharos v261221205824.0.0: HostPreferencesRegistry in pharos-core, read with
# serde_json). jq cannot check this: it merges duplicate keys and turns 15.0 into 15.
# Stricter on purpose: a duplicate host name, where the beacon keeps the last one.
python3 -B - "$registry" <<'PY'
import json
import re
import sys


def pairs(items):
    names = [name for name, _ in items]
    if len(names) != len(set(names)):
        raise ValueError("duplicate key")
    return dict(items)


def integer(text):
    if text == "-0":  # serde_json reads it as a float
        raise ValueError("-0 is not an integer")
    return int(text)


def constant(text):
    raise ValueError(f"{text} is not JSON")


def fields(value, name, allowed):
    if type(value) is not dict:
        raise ValueError(f"{name} is not an object")
    unknown = value.keys() - allowed
    if unknown:
        raise ValueError(f"unknown field in {name}: {sorted(unknown)}")


def validate(raw):
    registry = json.loads(raw, object_pairs_hook=pairs, parse_int=integer, parse_constant=constant)
    fields(registry, "registry", {"schema", "version", "hosts"})
    if registry.get("schema") != "inspr.pharos.host-preferences.v1":
        raise ValueError("schema")
    if type(registry.get("version")) is not int or registry["version"] != 1:
        raise ValueError("version")
    hosts = registry.get("hosts")
    if type(hosts) is not dict or not hosts:
        raise ValueError("hosts")
    for host, entry in hosts.items():
        if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", host):
            raise ValueError(f"host name {host!r}")
        fields(entry, host, {"accent", "kind", "alerts"})
        accent = entry.get("accent")
        if type(accent) is not str or not re.fullmatch(r"#[0-9A-Fa-f]{6}", accent):
            raise ValueError(f"{host} accent")
        if entry.get("kind", "server") not in ("server", "workstation"):
            raise ValueError(f"{host} kind")
        alerts = entry.get("alerts", {})
        flags = {"suppress_down", "suppress_backup", "suppress_nix_freshness"}
        limits = {"nixpkgs_warn_after_days": (1, 3650), "heartbeat_grace_secs": (0, 3600)}
        fields(alerts, f"{host} alerts", flags | limits.keys())
        for name, value in alerts.items():
            if name in flags:
                if type(value) is not bool:
                    raise ValueError(f"{host} {name}")
            elif value is not None:  # null means the fleet default
                low, high = limits[name]
                if type(value) is not int or not low <= value <= high:
                    raise ValueError(f"{host} {name}")


def document(entry, name="hsb8", schema='"inspr.pharos.host-preferences.v1"', version="1", more=""):
    return f'{{"schema": {schema}, "version": {version}, "hosts": {{"{name}": {entry}}}{more}}}'


def alerts(body):
    return document(f'{{"accent": "#98b8d8", "kind": "server", "alerts": {{{body}}}}}')


ENTRY = '{"accent": "#98b8d8"}'
ACCEPTED = [
    alerts('"suppress_backup": false, "suppress_down": true, "suppress_nix_freshness": false'),
    alerts('"heartbeat_grace_secs": 15, "nixpkgs_warn_after_days": 14'),
    alerts('"heartbeat_grace_secs": 0, "nixpkgs_warn_after_days": 1'),
    alerts('"heartbeat_grace_secs": 3600, "nixpkgs_warn_after_days": 3650'),
    alerts('"heartbeat_grace_secs": null, "nixpkgs_warn_after_days": null'),
    alerts(""),
    document(ENTRY),
    document(ENTRY, name="a" * 63),
    document('{"accent": "#98B8D8", "kind": "workstation"}'),
]
REFUSED = [
    # Duplicate keys, at every level.
    alerts('"suppress_down": false, "suppress_down": false'),
    document('{"accent": "#98b8d8", "accent": "#98b8d8"}'),
    document(ENTRY, more=', "version": 1'),
    document(ENTRY + ', "hsb8": ' + ENTRY),
    # Numbers: whole, in range, not a string and not a boolean.
    *(alerts(f'"heartbeat_grace_secs": {v}') for v in ("15.0", "1e1", "-0", "-1", "3601", '"15"', "true", "NaN")),
    *(alerts(f'"nixpkgs_warn_after_days": {v}') for v in ("14.0", "0", "3651", '"14"', "true")),
    *(document(ENTRY, version=v) for v in ("1.0", "2", '"1"', "true", "null")),
    # Booleans.
    *(alerts(f'"{flag}": {v}') for flag in ("suppress_down", "suppress_backup", "suppress_nix_freshness")
      for v in ("null", "0", '"true"')),
    # Accent: exactly "#" and six ASCII hex digits.
    *(document(f'{{"accent": {v}}}') for v in ("null", '"98b8d8"', '"#98b8d"', '"#98b8d8f"', '"#98b8d8\\n"',
                                               '"#98b8dg"', '"#98b8d\\u0668"', "988808")),
    document('{"kind": "server"}'),
    # Unknown, missing or null fields.
    alerts('"command": "rebuild"'),
    document('{"accent": "#98b8d8", "unexpected": true}'),
    document(ENTRY, more=', "unexpected": true'),
    *(document(f'{{"accent": "#98b8d8", "kind": {v}}}') for v in ("null", '"laptop"', '"Server"')),
    document('{"accent": "#98b8d8", "alerts": null}'),
    document("null"),
    *(document(ENTRY, schema=v) for v in ('"inspr.pharos.host-preferences.v2"', "null")),
    '{"schema": "inspr.pharos.host-preferences.v1", "version": 1}',
    '{"schema": "inspr.pharos.host-preferences.v1", "version": 1, "hosts": {}}',
    '{"schema": "inspr.pharos.host-preferences.v1", "hosts": {"hsb8": {"accent": "#98b8d8"}}}',
    '{"version": 1, "hosts": {"hsb8": {"accent": "#98b8d8"}}}',
    # Host names.
    *(document(ENTRY, name=v) for v in ("", "Hsb8", "-hsb8", "hsb8-", "hsb8\\n", "a" * 64)),
]
for raw in ACCEPTED:
    try:
        validate(raw)
    except ValueError as error:
        sys.exit(f"valid registry refused ({error}): {raw}")
for raw in REFUSED:
    try:
        validate(raw)
    except json.JSONDecodeError as error:
        sys.exit(f"broken test case ({error}): {raw}")
    except ValueError:
        continue
    sys.exit(f"invalid registry accepted: {raw}")
try:
    with open(sys.argv[1], encoding="utf-8") as file:
        validate(file.read())
except ValueError as error:
    sys.exit(f"modules/pharos-host-preferences.json: the beacons would refuse this registry: {error}")
PY

echo "pharos_host_preferences=passed"
