#!/usr/bin/env bash
# PIXD-117: v1 retired; digest-pinned v2 owns :8080 and retains the scene mounts.
set -euo pipefail

# macOS bash 3.2 can falsely pass failed bare [[ ]] assertions (see T08).
if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf '%s: run under bash 5: nix run nixpkgs#bash -- %s\n' "${0##*/}" "$0" >&2
  exit 2
fi

# An alternate repo root lets must-fail checks use isolated source copies.
repo_root=${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
python3 -B - "$repo_root" <<'PY'
import json
import re
import subprocess
import sys
from pathlib import Path

repo = Path(sys.argv[1]).resolve()
host = repo / "hosts/hsb1"
compose_path = host / "docker/compose-spec.nix"
compose = compose_path.read_text()


def require(condition, message):
    if not condition:
        raise SystemExit(f"T120 failed: {message}")


# Evaluate the authored service and host wiring, never a NixOS build or an
# encrypted env file. Check labels as source without hashing secret artifacts.
expression = r'''
let
  services = (import @COMPOSE@).services;
  service = services.pixdcon2-edge;
  host = import @HOST@ {
    pkgs = {};
    inputs = {};
    lib.escapeShellArg = value: "'" + value + "'";
    config = {
      virtualisation.docker.package = "/test/docker";
      nixcfg.composeStack.spec.services.pixdcon2-edge.image = service.image;
    };
  };
in {
  service = builtins.removeAttrs service [ "labels" ];
  hasV1 = services ? pixdcon;
  serviceNames = builtins.attrNames services;
  hasSeed = host.systemd.services ? pixdcon2-edge-seed;
  extraAfter = host.nixcfg.composeStack.extraAfter or [];
  removeOrphans = host.nixcfg.composeStack.removeOrphans;
  tmpfiles = host.systemd.tmpfiles.rules;
}
'''.replace("@COMPOSE@", str(compose_path)).replace("@HOST@", str(host / "configuration.nix"))
contract = json.loads(subprocess.check_output(
    ["nix-instantiate", "--eval", "--strict", "--json", "--expr", expression], text=True
))
service = contract["service"]
env = dict(item.split("=", 1) for item in service["environment"])
for key, value in {
    "TZ": "Europe/Vienna",
    "MQTT_PORT": "1883",
    "LOG_LEVEL": "info",
    "PIXDCON_CONFIG_PATH": "/data/config.json",
    "WEB_PORT": "8080",
    "PIXDCON2_INSTANCE": "pixdcon2-edge",
}.items():
    require(env.get(key) == value, f"{key} must be {value}")
# v2 is the sole controller; no global shadow override.
require("PIXDCON2_FORCE_SHADOW" not in env, "PIXDCON2_FORCE_SHADOW must be gone after the PIXD-115 cutover")
require(len(env) == len(service["environment"]), "duplicate environment keys")
require(service["container_name"] == "pixdcon2-edge", "edge container name")
require(service["network_mode"] == "host", "host networking")
require(service["restart"] == "unless-stopped", "restart policy")
require(service["env_file"] == ["/run/agenix/hsb1-pixdcon-env"], "retained env file")

data = "/home/mba/docker/mounts/pixdcon2-edge:/data"
scenes = "/home/mba/docker/mounts/pixdcon/scenes:/data/scenes:ro"
generated = "/home/mba/docker/mounts/pixdcon/generated-scenes:/data/generated-scenes:ro"
images = "/home/mba/docker/mounts/funkeykid/images:/app/assets/pixoo/funkeykid:ro"
state = "/home/mba/docker/mounts/pixdcon/scenes/pixoo/.state:/data/scenes/pixoo/.state"
require(set(service["volumes"]) == {data, scenes, state, generated, images},
        "/data must be a directory mount, scenes/generated-scenes/images read-only, only scenes/pixoo/.state read-write")
require(len(service["volumes"]) == 5, "unexpected duplicate mounts")
require(re.fullmatch(r"ghcr\.io/markus-barta/pixdcon2:[^@]+@sha256:[0-9a-f]{64}",
                     service["image"]), "edge image must be pinned by @sha256:")
require(len(re.findall(r"\bpixdcon2EdgeImage\s*=", compose)) == 1, "one image pin binding")


def service_source(name):
    match = re.search(r"^    " + re.escape(name) + r" = \{\n(.*?)^    \};", compose, re.M | re.S)
    require(match is not None, f"missing {name} service source")
    return match.group(1)


edge_source = service_source("pixdcon2-edge")
require("watchtower" not in edge_source.lower(), "edge must have no watchtower labels")
hash_label = '("pixdcon.env-rev=" + builtins.hashFile "sha256" ../../../secrets/hsb1-pixdcon-env.age)'
require(hash_label in edge_source, "v2 must retain the env revision label")
require("image = pixdcon2EdgeImage;" in edge_source, "service must use the single image binding")

require(not contract["hasV1"], "v1 service must be absent")
require(not contract["hasSeed"], "v1 shadow seed must be absent")
require("pixdcon2-edge-seed.service" not in contract["extraAfter"], "no dependency on retired seed")
require(contract["removeOrphans"] is True, "switch must remove the stopped v1 container")
require("d /home/mba/docker/mounts/pixdcon2-edge 0755 mba users -" in contract["tmpfiles"],
        "edge data directory tmpfiles ownership/mode")
# Check the authored inventory offline; the full compose gate separately checks rendering.
sys.path.insert(0, str(repo / "tests"))
import compose_stack_gate as gate
gate.rendered_spec = lambda host: {"services": dict.fromkeys(contract["serviceNames"], {})}
require(gate.check_hsb1_documentation(), "hsb1 documentation inventories")
print("T120 passed: v1/seed retired, v2 pinned on :8080, retained data mounts and env revision")
PY
python3 -B -m unittest discover -s "$repo_root/tests" -p test_pixdcon_retirement.py
