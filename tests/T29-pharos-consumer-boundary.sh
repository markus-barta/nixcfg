#!/usr/bin/env bash
# T29-pharos-consumer-boundary.sh
# Description: Pharos on csb1 authenticates beacons locally and nothing on csb1
# declares Janus any more (OPS-514, OPS-907). Checks the evaluated host and its
# rendered Compose file, so settings from imported modules count too.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
COMPOSE="$REPO_ROOT/hosts/csb1/docker/compose-spec.nix"
CSB1_CONFIG="$REPO_ROOT/hosts/csb1/configuration.nix"

if [[ "$REPO_ROOT" =~ [[:space:]#?] ]]; then
  echo "repository path is not safe for a local Git flake URL" >&2
  exit 1
fi

# OPS-281: no flake input fetches the retired Janus or classic Paimos repository,
# so both can be private without breaking CI or a build on a fresh store.
python3 - "$REPO_ROOT/flake.lock" <<'PY'
import json
import sys

RETIRED = ("inspr-at/janus", "inspr-at/paimos-legacy")
nodes = json.load(open(sys.argv[1], encoding="utf-8"))["nodes"]
assert "hausnetz" in nodes, "flake.lock has no input nodes to check"
fetched = []
for name, node in nodes.items():
    for source in (node.get("locked", {}), node.get("original", {})):
        repos = (f"{source.get('owner')}/{source.get('repo')}", source.get("url", "").removesuffix(".git"))
        fetched += [f"{name}: {gone}" for gone in RETIRED if any(repo.endswith(gone) for repo in repos)]
assert not fetched, f"retired repositories in flake.lock: {sorted(set(fetched))}"
print("no retired repository in flake.lock")
PY

# The host evaluation needs a commit (NIX-348), so this checks HEAD.
flake_ref="git+file://$REPO_ROOT?rev=$(git -C "$REPO_ROOT" rev-parse HEAD)&shallow=1"
evaluated=$(mktemp)
rendered=$(mktemp)
trap 'rm -f "$evaluated" "$rendered"' EXIT

# Names and value-free settings only; no secret is read.
# shellcheck disable=SC2016
nix eval --json "$flake_ref#nixosConfigurations.csb1.config" --apply '
  c: {
    compose = c.nixcfg.composeStack.renderedSpec;
    names = {
      units = builtins.attrNames c.systemd.units;
      timers = builtins.attrNames c.systemd.timers;
      etc = builtins.attrNames c.environment.etc;
      secrets = builtins.attrNames c.age.secrets;
      secretFiles = map (s: baseNameOf (toString s.file)) (builtins.attrValues c.age.secrets);
      users = builtins.attrNames c.users.users;
      groups = builtins.attrNames c.users.groups;
      activation = builtins.attrNames c.system.activationScripts;
      tmpfiles = c.systemd.tmpfiles.rules;
      hosts = builtins.concatLists (builtins.attrValues c.networking.hosts);
    };
  }
' >"$evaluated"

# Compose's own parser must accept the rendered file (no daemon, no env files).
python3 -c 'import json, sys; print(json.dumps(json.load(open(sys.argv[1]))["compose"], ensure_ascii=False))' "$evaluated" >"$rendered"
docker compose -f "$rendered" config --no-interpolate --no-env-resolution --no-path-resolution --quiet
if python3 -c 'import json, sys; c = json.load(open(sys.argv[1])); c["services"]["pharosd"]["restartt"] = "no"; print(json.dumps(c, ensure_ascii=False))' \
  "$rendered" | docker compose -f - config --no-interpolate --no-env-resolution --no-path-resolution --quiet 2>/dev/null; then
  echo "the Compose parser check accepts an invalid service key" >&2
  exit 1
fi

python3 - "$evaluated" <<'PY'
import copy
import json
import sys

host = json.load(open(sys.argv[1], encoding="utf-8"))
RETIRED_UNITS = ("pharos-managed-service-declarations", "pharos-provisioning-executor",
                 "pharos-retirement-executor")
RETIRED_TARGETS = ("/managed-services", "/run/pharos/providers",
                   "/run/pharos/beacon-token-hashes", "/run/pharos/managed-setup-")
RETIRED_SETTINGS = ("PHAROS_BEACON_TOKEN_HASH", "PHAROS_JANUS_", "PHAROS_MANAGED_",
                    "PHAROS_HCLOUD_", "PHAROS_PROVISIONING_", "PHAROS_RETIREMENT_",
                    "PHAROS_HOST_REMOVAL_", "PHAROS_REGISTRATION_TOKEN")
PRODUCT_PAGE = {"traefik.http.routers.inspr-janus." + setting for setting in (
    "rule=Host(`janus.inspr.at`)", "tls=true", "tls.certresolver=default",
    "middlewares=cloudflarewarp@file", "service=inspr-sites")}


def targets(service):
    for mount in service.get("volumes", []):
        yield mount["target"] if isinstance(mount, dict) else mount.split(":")[1]


def problems(h):
    found = []
    services = h["compose"]["services"]
    p = services["pharosd"]
    environment = dict(value.split("=", 1) for value in p["environment"])
    for key, value in (("PHAROS_BEACON_TOKEN_MODE", "local"), ("PHAROS_ALLOW_LOCAL_REGISTER", "false"),
                       ("PHAROS_REQUIRE_BEACON_TOKEN", "1")):
        if environment.get(key) != value:
            found.append(f"pharosd {key}")
    if "PHAROS_NIXCFG_DISPATCH_ENABLED" in environment:
        found.append("pharosd dispatch")
    if p.get("user") != "10001:992" or "group_add" in p:
        found.append("pharosd identity")
    if "pharos_data:/data" not in p["volumes"]:
        found.append("pharosd data volume")
    for target in targets(p):
        if target.startswith(RETIRED_TARGETS):
            found.append(f"pharosd mount {target}")

    for name, service in services.items():
        for prefix in RETIRED_SETTINGS:
            if any(entry.startswith(prefix) for entry in service.get("environment", [])):
                found.append(f"{name} setting {prefix}")
        if "sha256:" + "0" * 64 in service.get("image", ""):
            found.append(f"{name} placeholder digest")
        text = (name + json.dumps(service)).lower()
        if name == "inspr-www":
            # The product page janus.inspr.at stays: exactly these router labels,
            # plus its host in the shared HTTP redirect rule.
            if {label for label in service["labels"] if "inspr-janus" in label} != PRODUCT_PAGE:
                found.append("inspr-www product page router")
            text = text.replace("host(`janus.inspr.at`)", "").replace("traefik.http.routers.inspr-janus.", "")
        for gone in ("janus", "managed-service", "vault.barta.cm", "csb1-hetzner-cloud-provider-env"):
            if gone in text:
                found.append(f"{name} refers to {gone}")
    found += [f"volume {name}" for name in h["compose"]["volumes"] if "janus" in name.lower()]

    for kind, names in h["names"].items():
        for name in names:
            if any(gone in name.lower() for gone in ("janus", "vault.barta.cm", "hetzner-cloud-provider", *RETIRED_UNITS)):
                found.append(f"{kind} {name}")
    return found


assert problems(host) == [], problems(host)


# Each lost boundary must be noticed.
def mutate(change):
    h = copy.deepcopy(host)
    change(h)
    return problems(h)


def pharosd(h):
    return h["compose"]["services"]["pharosd"]


mutants = {
    "registration": lambda h: pharosd(h)["environment"].append("PHAROS_REGISTRATION_TOKEN=x"),
    "janus mode": lambda h: pharosd(h).update(environment=[
        e.replace("MODE=local", "MODE=janus") for e in pharosd(h)["environment"]]),
    "group": lambda h: pharosd(h).update(group_add=["991"]),
    "provisioning elsewhere": lambda h: h["compose"]["services"]["traefik"].setdefault(
        "environment", []).append("PHAROS_PROVISIONING_EXECUTOR_READY=1"),
    "vault router": lambda h: h["compose"]["services"]["inspr-www"]["labels"].append(
        "traefik.http.routers.x.rule=Host(`vault.barta.cm`)"),
    "product page router": lambda h: h["compose"]["services"]["inspr-www"].update(labels=[
        x for x in h["compose"]["services"]["inspr-www"]["labels"] if "inspr-janus" not in x]),
    "short managed source": lambda h: pharosd(h)["volumes"].append("/run/pharos/managed-service-declarations:/x:ro"),
    "long managed source": lambda h: pharosd(h)["volumes"].append(
        {"type": "bind", "source": "/run/pharos/managed-service-declarations", "target": "/x"}),
    "janus label": lambda h: h["compose"]["services"]["inspr-www"]["labels"].append("at.inspr.janus=1"),
    "service": lambda h: h["compose"]["services"].update(janus={"image": "x"}),
    "volume": lambda h: h["compose"]["volumes"].update(janus_data={}),
    "unit": lambda h: h["names"]["units"].append("janus-managed-canary.service"),
    "executor timer": lambda h: h["names"]["timers"].append("pharos-retirement-executor"),
    "publisher": lambda h: h["names"]["units"].append("pharos-managed-service-declarations.service"),
    "secret": lambda h: h["names"]["secrets"].append("csb1-janus-env"),
    "revoked Hetzner token": lambda h: h["names"]["secrets"].append("csb1-hetzner-cloud-provider-env"),
    "hosts entry": lambda h: h["names"]["hosts"].append("vault.barta.cm"),
}
for target in RETIRED_TARGETS:
    mutants[f"short mount {target}"] = lambda h, t=target: pharosd(h)["volumes"].append(f"/x:{t}:ro")
    mutants[f"long mount {target}"] = lambda h, t=target: pharosd(h)["volumes"].append(
        {"type": "bind", "source": "/x", "target": t, "read_only": True})
missed = [name for name, change in mutants.items() if not mutate(change)]
assert not missed, f"mutants not noticed: {missed}"
print(f"csb1 evaluated boundary ok, {len(mutants)} mutants noticed")
PY

value_shaped='AGE-SECRET-KEY|PHAROS_TOKEN=|private_key_base64url|(secret_value|private_key|ciphertext)[[:space:]]*='
if grep -qE "$value_shaped" "$CSB1_CONFIG" "$COMPOSE"; then
  echo "csb1 declarations contain a value-shaped literal" >&2
  exit 1
fi

echo "ok: Pharos uses local beacon auth; csb1 declares no Janus service, volume, route or secret"
