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
import copy
import json
import posixpath
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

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
  funkeykidVolumes = services.funkeykid.volumes;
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
old_images = "/home/mba/docker/mounts/funkeykid/images:/app/assets/pixoo/funkeykid:ro"
scene = "/home/mba/docker/mounts/funkeykid-scene:/data/scenes/funkeykid:ro"
scene_images = "/home/mba/docker/mounts/funkeykid/images:/data/scenes/funkeykid/images:ro"
state = "/home/mba/docker/mounts/pixdcon/scenes/pixoo/.state:/data/scenes/pixoo/.state"
final_volumes = [data, scenes, scene, scene_images, state, generated]


def check_scene_mounts(contract):
    volumes = contract["service"]["volumes"]
    # OPS-782: the final scene path replaces the old asset bind.
    require(old_images not in volumes, "retired /app/assets/pixoo/funkeykid bind must be absent")
    require(volumes == final_volumes,
            "expected exactly six ordered binds: data, scenes, scene, images, state, generated-scenes")
    require(volumes.index(scenes) < volumes.index(scene) < volumes.index(scene_images),
            "parent scenes bind must precede scene bind, then nested images bind")

    scene_path = PurePosixPath("/home/mba/docker/mounts/funkeykid-scene")
    for volume in contract["funkeykidVolumes"]:
        if isinstance(volume, str):
            source = volume.split(":", 1)[0] if ":" in volume else ""
        else:
            require(isinstance(volume, dict), "unrecognized funkeykid volume syntax")
            source = volume.get("source", "")
        require(isinstance(source, str), "funkeykid volume source must be a string")
        if not source.startswith("/"):
            continue
        source_path = PurePosixPath(posixpath.normpath("/" + source.lstrip("/")))
        require(source_path != scene_path and scene_path not in source_path.parents
                and source_path not in scene_path.parents,
                f"funkeykid must never mount the scene directory or expose it through a parent: {source}")


check_scene_mounts(contract)
# Must-fail controls exercise this same checker on bad evaluated inputs.
mutants = {}
for bind in final_volumes:
    mutant = copy.deepcopy(contract)
    mutant["service"]["volumes"].remove(bind)
    mutants[f"missing {bind}"] = mutant
mutant = copy.deepcopy(contract)
mutant["service"]["volumes"].append(old_images)
mutants["retired asset bind restored"] = mutant
mutant = copy.deepcopy(contract)
mutant["service"]["volumes"].append(scene_images)
mutants["duplicate scene images bind"] = mutant
for bind in (scene, scene_images):
    for mode in (":rw", ""):
        mutant = copy.deepcopy(contract)
        volumes = mutant["service"]["volumes"]
        volumes[volumes.index(bind)] = bind.removesuffix(":ro") + mode
        mutants[f"writable {bind} ({mode or 'implicit rw'})"] = mutant
for parent, child in ((scenes, scene), (scene, scene_images)):
    mutant = copy.deepcopy(contract)
    volumes = mutant["service"]["volumes"]
    first, second = volumes.index(parent), volumes.index(child)
    volumes[first], volumes[second] = volumes[second], volumes[first]
    mutants[f"wrong mount order {child}"] = mutant
for source in ("/home/mba/docker/mounts/funkeykid-scene",
               "/home/mba/docker/mounts/funkeykid-scene/images",
               "/home/mba/docker/mounts/funkeykid/../funkeykid-scene",
               "/home/mba/docker/mounts"):
    for syntax in ("short", "long"):
        mutant = copy.deepcopy(contract)
        volume = f"{source}:/scene:ro" if syntax == "short" else {
            "type": "bind", "source": source, "target": "/scene", "read_only": True,
        }
        mutant["funkeykidVolumes"].append(volume)
        mutants[f"funkeykid {syntax} {source}"] = mutant
for name, mutant in mutants.items():
    try:
        check_scene_mounts(mutant)
    except SystemExit:
        continue
    raise SystemExit(f"T120 self-check failed: mutant {name!r} was accepted")


def digest_pinned(image):
    # An all-zero digest is a placeholder, not a pin (NIX-611).
    return re.fullmatch(r"ghcr\.io/markus-barta/pixdcon2:[^@]+@sha256:(?!0{64}$)[0-9a-f]{64}", image)


require(digest_pinned(service["image"]), "edge image must be pinned by a real @sha256: digest")
require(not digest_pinned(re.sub(r"[0-9a-f]{64}$", "0" * 64, service["image"])),
        "self-check: an all-zero digest was accepted")
require(len(re.findall(r"\bpixdcon2EdgeImage\s*=", compose)) == 1, "one image pin binding")


def service_source(name):
    match = re.search(r"^    " + re.escape(name) + r" = \{\n(.*?)^    \};", compose, re.M | re.S)
    require(match is not None, f"missing {name} service source")
    return match.group(1)


edge_source = service_source("pixdcon2-edge")
require("watchtower" not in edge_source.lower(), "edge must have no watchtower labels")
# OPS-846: the spec keeps a placeholder; configuration.nix resolves it from the ciphertext
# (private secrets input), so rotating the retained env file still recreates v2.
require('"pixdcon.env-rev=@OPS846_PIXDCON_ENV_REV@"' in edge_source, "v2 must retain the env revision label")
host_source = (host / "configuration.nix").read_text()
require('"pixdcon.env-rev=@OPS846_PIXDCON_ENV_REV@" =\n'
        '            "pixdcon.env-rev=" + builtins.hashFile "sha256" config.age.secrets.hsb1-pixdcon-env.file;'
        in host_source, "configuration.nix must resolve the env revision label from the ciphertext")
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
print(f"T120 passed: v1/seed retired, v2 pinned on :8080, six final mounts, old asset bind absent, funkeykid isolated ({len(mutants)} mutants rejected), retained env revision")
PY
python3 -B -m unittest discover -s "$repo_root/tests" -p test_pixdcon_retirement.py
