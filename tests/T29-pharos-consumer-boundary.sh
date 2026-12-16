#!/usr/bin/env bash
# T29-pharos-consumer-boundary.sh
# Description: Pharos on csb1 authenticates beacons locally and nothing on csb1
# declares Janus any more (OPS-514, OPS-907).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
COMPOSE="$REPO_ROOT/hosts/csb1/docker/compose-spec.nix"
CSB1_CONFIG="$REPO_ROOT/hosts/csb1/configuration.nix"

# Evaluate the actual consumer without a flake fetch, daemon, env-file
# resolution or production runtime. Python reads literal backticks in labels.
# shellcheck disable=SC2016
nix eval --offline --impure --json --expr "
  let spec = import $COMPOSE; in {
    inherit (spec) volumes;
    services = builtins.mapAttrs (_: s: {
      env_file = s.env_file or [ ];
      environment = s.environment or [ ];
      image = s.image or \"\";
      labels = s.labels or [ ];
      volumes = s.volumes or [ ];
    }) spec.services;
    inherit (spec.services) pharosd;
  }
" | python3 -c '
import json, sys

spec = json.load(sys.stdin)
p = spec["pharosd"]
environment = dict(value.split("=", 1) for value in p["environment"])
assert environment["PHAROS_BEACON_TOKEN_MODE"] == "local"
assert environment["PHAROS_ALLOW_LOCAL_REGISTER"] == "false"
assert environment["PHAROS_REQUIRE_BEACON_TOKEN"] == "1"
assert "PHAROS_NIXCFG_DISPATCH_ENABLED" not in environment
assert p["user"] == "10001:992", "pharosd must retain its exact non-root runtime identity"
assert "group_add" not in p
for prefix in ("PHAROS_BEACON_TOKEN_HASH", "PHAROS_JANUS_", "PHAROS_MANAGED_",
               "PHAROS_HCLOUD_", "PHAROS_PROVISIONING_", "PHAROS_RETIREMENT_",
               "PHAROS_HOST_REMOVAL_", "PHAROS_REGISTRATION_TOKEN"):
    assert not any(key.startswith(prefix) for key in environment), prefix
assert "pharos_data:/data" in p["volumes"]

services = spec["services"]
assert not [name for name in services if "janus" in name.lower()]
assert not [name for name in spec["volumes"] if "janus" in name.lower()]
for name, service in services.items():
    # janus.inspr.at is the product page that inspr-www serves; it stays.
    if name == "inspr-www":
        assert any("Host(`janus.inspr.at`)" in label for label in service.pop("labels"))
    text = json.dumps(service).lower()
    for gone in ("janus", "vault.barta.cm", "csb1-hetzner-cloud-provider-env"):
        assert gone not in text, f"{name} still refers to {gone}"
'

python3 - "$CSB1_CONFIG" <<'PY'
import pathlib
import sys

code = "\n".join(
    line.split(" # ", 1)[0]
    for line in pathlib.Path(sys.argv[1]).read_text(encoding="utf-8").splitlines()
    if not line.lstrip().startswith("#")
).lower()
for gone in ("janus", "vault.barta.cm", "pharosprovisioningexecutor", "pharosretirementexecutor"):
    if gone in code:
        raise SystemExit(f"csb1 configuration still declares {gone}")
PY

echo "ok: Pharos uses local beacon auth; csb1 declares no Janus service, volume, route or secret"
