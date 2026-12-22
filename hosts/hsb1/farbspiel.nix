# OPS-805: explicitly started colour play for the two dining-room Zigbee lamps.
# OPS-890/OPS-958: pin producer + page + checked scene together; contract v3 on.
# OPS-969: final OPS-966 bridge-only/readout source; merge with the private
# Hue direct_endpoint change. Host activation remains separately authorized.
# Rollout gate: two consecutive reader releases must support v1.1 + v2, and
# protect a pre-rollout state backup before the operator switches generations.
# The first format-changing save keeps settings-v1.json in the same state
# directory (create-only); it supplements, never replaces, the protected backup.
# Run from workstation bash or zsh; on hsb1 itself start bash first (login: fish).
# The bodies are grouped so bash parses them fully before running any command.
# Mirror of hosts/hsb1/docs/RUNBOOK.md: backup, post-switch check, rollback.
# Backups stay root:root 0600 in /root/farbspiel-backups (root:root 0700):
# systemd re-chowns a DynamicUser StateDirectory, and its service can unlink files.
# Backup leaves the service stopped until the switch; start it if abandoning rollout.
# Record the printed protected backup path and pre-rollout system path.
# Backup before the separately authorized rollout switch:
# ssh mba@hsb1.lan 'sudo bash -euo pipefail -s' <<'SH'
# {
#   umask 077
#   state=/var/lib/private/farbspiel
#   test -s "$state/settings.json"
#   install -d -m 0700 -o root -g root /root/farbspiel-backups
#   systemctl stop farbspiel.service </dev/null
#   backup=$(mktemp "/root/farbspiel-backups/settings-pre-v2-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX.json")
#   install -m 0600 -o root -g root -- "$state/settings.json" "$backup"
#   stat -c '%a %U:%G %n' "$backup"
#   readlink -f /run/current-system
# }
# SH
# After the authorized forward switch:
# ssh mba@hsb1.lan 'sudo bash -euo pipefail -s' <<'SH'
# {
#   systemctl start farbspiel.service </dev/null
#   systemctl is-active --quiet farbspiel.service </dev/null
#   curl --fail --silent --show-error --max-time 10 --retry 10 --retry-connrefused --retry-delay 1 http://127.0.0.1:8766/api/status </dev/null
#   readlink -f /run/current-system
# }
# SH
# Set pre to that recorded system path; use restore_override for a protected
# backup if settings-v1.json is missing or unusable. Otherwise leave it empty.
# The block selects the restore itself and keeps the current settings owner/group.
# Retain both backups and the preserved v2 copy.
# Missing/empty `settings.json` refuses before stopping or switching, even with
# `restore_override` set. Stop here for operator-led recovery; do not bypass it.
# ssh mba@hsb1.lan 'sudo bash -euo pipefail -s' <<'SH'
# {
#   pre=RECORDED_SYSTEM_PATH
#   restore_override=""
#   test -x "$pre/bin/switch-to-configuration"
#   umask 077
#   state=/var/lib/private/farbspiel
#   test -s "$state/settings.json"
#   owner=$(stat -c %u "$state/settings.json")
#   group=$(stat -c %g "$state/settings.json")
#   restore=""
#   if test -n "$restore_override"; then
#     test -s "$restore_override"
#     restore=$restore_override
#   elif test -e "$state/settings-v1.json"; then
#     restore="$state/settings-v1.json"
#     test -s "$restore"
#   else
#     printf 'No v2 save happened; settings.json is still v1.1; no restore needed.\n'
#   fi
#   install -d -m 0700 -o root -g root /root/farbspiel-backups
#   systemctl stop farbspiel.service </dev/null
#   saved=$(mktemp "/root/farbspiel-backups/settings-v2-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX.json")
#   install -m 0600 -o root -g root -- "$state/settings.json" "$saved"
#   printf 'Preserved current state: %s\n' "$saved"
#   if test -n "$restore"; then
#     install -m 0600 -o "$owner" -g "$group" -- "$restore" "$state/settings.json"
#   fi
#   nix-env --profile /nix/var/nix/profiles/system --set "$pre" </dev/null
#   "$pre/bin/switch-to-configuration" switch </dev/null
#   systemctl start farbspiel.service </dev/null
#   systemctl is-active --quiet farbspiel.service </dev/null
#   curl --fail --silent --show-error --max-time 10 --retry 10 --retry-connrefused --retry-delay 1 http://127.0.0.1:8766/api/status </dev/null
# }
# SH
# After any v2 save, v1.1 rejects the v2 settings and falls back to defaults;
# its next save overwrites the v2 file, losing the library and favourites.
# Without a v2 save, settings.json is still v1.1; the block skips the restore.
# Do not re-run the rollback block after it succeeded. If the check fails, inspect
# on hsb1 with sudo systemctl status farbspiel.service --no-pager </dev/null and
# sudo journalctl -u farbspiel.service --no-pager </dev/null before further action.
# Value-free root check from workstation bash/zsh (does not execute the credential file):
# ssh mba@hsb1.lan 'sudo python3 -' <<'PY'
# import ipaddress
# from pathlib import Path
# import shlex
# try:
#     host = "127.0.0.1"
#     for line in Path("/run/agenix/hsb1-mqtt-client-env").read_text().splitlines():
#         line = line.strip()
#         if line.startswith("export "):
#             line = line[7:].lstrip()
#         key, sep, value = line.partition("=")
#         if sep and key.strip() == "MQTT_HOST":
#             parts = shlex.split(value, comments=False, posix=True)
#             if len(parts) != 1:
#                 raise ValueError()
#             host = parts[0]
#     if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
#         raise ValueError()
# except Exception:
#     raise SystemExit("Farbspiel MQTT host check: refused") from None
# print("Farbspiel MQTT host check: loopback confirmed")
# PY
{
  config,
  lib,
  pkgs,
  # OPS-846: always passed by the module system (flake commonArgs, private nixcfg-secrets
  # input). A direct import (tests) must pass stubs; these defaults only explain that.
  secretPath ? (
    rel:
    throw "OPS-846: secretPath comes from flake commonArgs; pass a stub when importing this file directly (${rel})"
  ),
  ...
}:
let
  # One switch for the runtime flag and its v3-only startup credential.
  v3Enabled = true;
  # One source for the service boundary and its offline construction proof.
  boundaryEnvironment = {
    FARBSPIEL_LISTEN_ADDRESSES = "127.0.0.1,192.168.1.101,100.64.0.7";
    FARBSPIEL_PORT = "8766";
    FARBSPIEL_ALLOWED_HOSTS = "127.0.0.1,192.168.1.101,100.64.0.7,localhost,hsb1,hsb1.lan";
    FARBSPIEL_ALLOWED_NETWORKS = "127.0.0.0/8,::1/128,192.168.1.0/24,100.64.0.0/10";
  };
  lightycon = pkgs.fetchFromGitHub {
    owner = "markus-barta";
    repo = "lightycon";
    rev = "a2c01c8dddda4ed5ffa45a8c3d1133d67d80b0d2";
    hash = "sha256-8H47AXcHqb1I1+FoHvvv3NNYy3YnnA6Wytfm0iQmTfA=";
  };
  pythonEnv = pkgs.python3.withPackages (ps: [ ps.paho-mqtt ]);
  # V3 uses only the standard library and the existing Paho dependency.
  # Explicit closure: no test/fake memory adapter, page or build helpers.
  v3RuntimeFiles = [
    "service/house.py"
    "service/lights.py"
    "service/layout_overlay.py"
    "service/v3_runtime.py"
    "service/library_v3.py"
    "service/api_v3.py"
    "service/adapters/__init__.py"
    "service/adapters/base.py"
    "service/adapters/ha_profiles.py"
    "service/adapters/ha_recovery.py"
    "service/adapters/home_assistant.py"
    "service/adapters/hue.py"
    "service/adapters/hue_dtls.py"
    "service/adapters/hue_stream.py"
    "service/adapters/lametric_sky.py"
    "service/adapters/lametric_sky_ha.py"
    "service/adapters/nanoleaf.py"
    "service/adapters/pendant.py"
    "service/adapters/wled.py"
    "service/adapters/wled_io.py"
    "docs/ha-integration-profiles.json"
  ];
  runtimeFiles = [
    "service/farbspiel.py"
    "service/library.py"
  ]
  ++ v3RuntimeFiles;
  # Standalone operations entry point; the service never imports this tool.
  operatorFiles = [
    "service/ha_route_check.py"
    "scripts/ha-route-check.py"
    "service/hue_binding_readout.py"
    "scripts/hue-binding-readout.py"
    "service/hue_stream_check.py"
    "scripts/hue-stream-commissioning-check.py"
    "service/nanoleaf_orientation_check.py"
    "scripts/nanoleaf-orientation-check.py"
    "service/nanoleaf_panel_readout.py"
    "scripts/nanoleaf-panel-readout.py"
  ];
  # Non-secret identities/bindings belong only in the private flake input.
  # Build-time reads avoid IFD; the coordinator provisions this file before CI.
  # OPS-991: secretPath gives the file its own content-addressed store path, so a
  # secrets pin that leaves it unchanged does not restart farbspiel.
  v3DevicesFile = secretPath "lightycon-v3-devices.json";
  v3Config =
    pkgs.runCommand "farbspiel-v3-config.json"
      {
        nativeBuildInputs = [ pkgs.python3 ];
        passthru.src = lightycon;
      }
      ''
        PYTHONDONTWRITEBYTECODE=1 python3 - ${lightycon} ${lib.escapeShellArg v3DevicesFile} "$out" <<'PY'
        from copy import deepcopy
        from dataclasses import replace
        from email.message import Message
        import ipaddress
        import json
        from pathlib import Path
        import re
        import shutil
        import sys
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        source, devices_file, destination = map(Path, sys.argv[1:])
        sys.path.insert(0, str(source))
        from service import api_v3, farbspiel, v3_runtime
        from service.adapters.ha_profiles import reviewed_profile
        from service.adapters.hue import HueBinding, HueElement

        # T134 changes only its in-memory copy for the old-source seed control.
        # The production derivation always checks every boundary assertion.
        TEST_SKIP_BOUNDARY = False

        def generate():
            boundary_environment = ${builtins.toJSON boundaryEnvironment}
            boundary_options = farbspiel.runtime_options(boundary_environment)
            devices = json.loads(devices_file.read_text())
            assert set(devices) == {"pendant", "wz-hue-area", "wz-canvas", "vr-sky", "ez-wz-wled-column"}
            # Missing real bindings fail closed; never invent device identities.
            for identity in set(devices) - {"pendant"}:
                binding = devices[identity]
                assert isinstance(binding["mac"], str) and binding["mac"]
            canvas, sky = devices["wz-canvas"], devices["vr-sky"]
            hue = devices["wz-hue-area"]
            assert {"mac", "direct_endpoint"} <= set(hue) <= {"mac", "direct_endpoint", "binding"}
            bridge_mac = hue["mac"]
            assert re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", bridge_mac)
            compact_mac = bridge_mac.replace(":", "")
            bridge_id = compact_mac[:6] + "fffe" + compact_mac[6:]
            assert re.fullmatch(r"[0-9a-f]{16}", bridge_id)
            hue_endpoint = hue["direct_endpoint"]
            assert set(hue_endpoint) == {"address", "port"}
            assert isinstance(hue_endpoint["address"], str)
            ipaddress.IPv4Address(hue_endpoint["address"])
            assert type(hue_endpoint["port"]) is int and hue_endpoint["port"] == 443
            assert canvas["ha_entities"] and all(isinstance(e, str) for e in canvas["ha_entities"])
            for binding in (canvas, sky):
                assert isinstance(binding["direct_endpoint"]["address"], str)
            topics = ["z2m/ez/light/ensis-up", "z2m/ez/light/ensis-down"]
            leaves = [topic.rsplit("/", 1)[1] for topic in topics]
            assert set(devices["pendant"]) == {"ieee"}
            ieee = devices["pendant"]["ieee"]
            assert isinstance(ieee, dict) and set(ieee) == set(leaves)
            assert all(isinstance(value, str) and re.fullmatch(r"0x[0-9a-f]{16}", value)
                       for value in ieee.values())
            assert len(ieee) == len(set(ieee.values())) == 2
            expected_pendant_devices = [{"ieee": ieee[leaf]} for leaf in leaves]
            def row(identity, kind, *, listed_only, route="direct", **extra):
                return dict(id=identity, name=identity, kind=kind, route=route,
                            devices=[{"mac": devices[identity]["mac"]}],
                            physical_outputs=[identity], listed_only=listed_only,
                            house_enabled=False, **extra)
            # The pinned registry reserves the runtime ID "pendant"; ensis-pendant
            # is its house/display name. Approved IEEE refs follow topic order.
            pendant = dict(id="pendant", name="ensis-pendant", kind="pendant", route="direct",
                           devices=[{"ieee": ieee[topic.rsplit("/", 1)[1]]} for topic in topics],
                           physical_outputs=topics, listed_only=False, house_enabled=True,
                           credential_file="/run/farbspiel-v3/mqtt",
                           options={"pendant_topics": topics,
                                    "pendant_recovery_file": "/var/lib/private/farbspiel/v3/pendant-recovery/recovery.json"})
            config = {"lights": [
                pendant,
                row("wz-hue-area", "hue", listed_only=False, endpoint=hue_endpoint,
                    options={"bridge_mac": bridge_mac, "bridge_id": bridge_id,
                             "recovery_directory": "/var/lib/private/farbspiel/v3/hue-recovery"}),
                row("wz-canvas", "nanoleaf", listed_only=False, route="direct", routes=[
                    {"route": "direct", "endpoint": canvas["direct_endpoint"]},
                    {"route": "ha", "endpoint": {"address": "127.0.0.1", "port": 8123, "tls": False},
                     "credential_file": "/run/farbspiel-v3/ha-authority",
                     "ha": {"entities": canvas["ha_entities"], "reviewed": reviewed_profile("nanoleaf") is not None,
                            "profile": "nanoleaf", "user": "lightycon"}},
                ]),
                row("vr-sky", "lametric-sky", listed_only=False, endpoint=sky["direct_endpoint"],
                    credential_file="/run/farbspiel-v3/sky-key"),
                row("ez-wz-wled-column", "wled", listed_only=True),
            ]}
            canvas_config = config["lights"][2]
            if "panels" in canvas:
                panels = canvas["panels"]
                assert isinstance(panels, list) and 1 <= len(panels) <= 256, "Canvas panel count invalid"
                assert all(type(panel) is int and 1 <= panel <= 65535 for panel in panels), "Canvas panel ID invalid"
                assert panels == sorted(set(panels)), "Canvas panels must be sorted and distinct"
                # OPS-968 step 6: the attended orientation check passed and restored on
                # 2026-12-07 and Markus confirmed red top / green left. Rotation was 0,
                # so orientation_confirmed stays omitted (RUNBOOK step 6).
                canvas_config["options"] = {"panels": panels, "verified_canvas": True}
                assert set(canvas_config["options"]) == {"panels", "verified_canvas"}, "Canvas options must contain only panels and verified_canvas"
                assert canvas_config["options"]["verified_canvas"] is True, "Canvas verification must be the public bool constant"
                assert canvas_config["options"]["panels"] == canvas["panels"]
            else:
                assert "options" not in canvas_config, "Canvas without panels must omit options"
            assert canvas_config["route"] == "direct", "Canvas must select direct"
            assert [route["route"] for route in canvas_config["routes"]] == ["direct", "ha"], "Canvas route order changed"
            assert "credential_file" not in canvas_config and "credential_file" not in canvas_config["routes"][0], "Canvas direct must own its token"
            assert pendant["devices"] == expected_pendant_devices, "pendant IEEE topic order changed"
            assert len(pendant["devices"]) == len({ref["ieee"] for ref in pendant["devices"]}) == 2
            assert all(set(ref) == {"ieee"} and re.fullmatch(r"0x[0-9a-f]{16}", ref["ieee"])
                       for ref in pendant["devices"])
            hue_row = config["lights"][1]
            # OPS-1007: the private binding is the only permitted row change.
            bridge_only_config = deepcopy(config)
            if "binding" in hue:
                binding = hue["binding"]
                assert isinstance(binding, dict) and set(binding) == {"area", "elements", "channels", "strip_order"}
                assert all(isinstance(binding[key], list) for key in ("elements", "channels", "strip_order"))
                assert all(isinstance(element, dict) and set(element) == {
                    "id", "name", "kind", "path_role", "service", "light", "device"
                } for element in binding["elements"])
                # The pin owns identity, uniqueness, kind/role and channel rules.
                HueBinding(binding["area"], tuple(HueElement(**element) for element in binding["elements"]),
                           tuple(tuple(pair) for pair in binding["channels"]), tuple(binding["strip_order"]))
                hue_row["options"]["binding"] = binding
            without_hue_binding = deepcopy(config)
            without_hue_binding["lights"][1]["options"].pop("binding", None)
            assert json.dumps(without_hue_binding, ensure_ascii=False) == json.dumps(bridge_only_config, ensure_ascii=False), "Hue binding changed another row field"
            assert ("binding" in hue_row["options"]) == ("binding" in hue)
            if "binding" in hue:
                assert hue_row["options"]["binding"] == hue["binding"]
            assert hue_row["listed_only"] is False and hue_row["route"] == "direct"
            assert hue_row["endpoint"] == hue_endpoint and "tls" not in hue_row["endpoint"]
            assert hue_row["devices"] == [{"mac": bridge_mac}]
            assert hue_row["physical_outputs"] == ["wz-hue-area"]
            assert set(hue_row["options"]) == {"bridge_mac", "bridge_id", "recovery_directory"} | ({"binding"} if "binding" in hue else set())
            assert "binding" not in hue_row and "credential_file" not in hue_row
            # Prove parser AND every real adapter constructor at the pinned source.
            # Model systemd's DynamicUser state alias and real RuntimeDirectory.
            # Change ONLY the root prefix; never normalize away a bad symlink path.
            # Synthetic copies mirror preStart; HA/Sky authority stays absent.
            with tempfile.TemporaryDirectory(prefix="farbspiel-config-") as temporary:
                root = Path(temporary).resolve()
                root.chmod(0o700)
                private_state = root / "var/lib/private/farbspiel"
                runtime = root / "run/farbspiel-v3"
                credentials = root / "run/credentials/farbspiel.service"
                for directory in (private_state, runtime, credentials):
                    directory.mkdir(mode=0o700, parents=True)
                state_alias = root / "var/lib/farbspiel"
                state_alias.symlink_to(private_state, target_is_directory=True)
                state = state_alias.resolve() / "v3"
                state.mkdir(mode=0o700)
                # V1.1 seed with a fractional Unix timestamp (OPS-948).
                # Construction must import it without saving or starting devices.
                seed = {"settings": {"program": "forest", "round": 72, "brightness": 47,
                                     "offset": 90, "duration": 30, "end": "warm"},
                        "last_end": {"at": 1700000000.123456, "reason": "timer", "look": "warm"}}
                snapshot = state / "settings.json"
                snapshot.write_text(json.dumps(seed))
                snapshot.chmod(0o600)
                seed_bytes = snapshot.read_bytes()
                assert state_alias.is_symlink() and runtime.resolve() == runtime
                def proof_paths(value):
                    if isinstance(value, dict):
                        return {key: proof_paths(item) for key, item in value.items()}
                    if isinstance(value, list):
                        return [proof_paths(item) for item in value]
                    if isinstance(value, str) and value.startswith("/"):
                        return str(root) + value
                    return value
                checked = proof_paths(deepcopy(config))
                mqtt_source = credentials / "mqtt"
                mqtt_source.write_bytes(b"MQTT_HOST=127.0.0.1\nMQTT_USER=synthetic\nMQTT_PASS=synthetic\n")
                mqtt_source.chmod(0o400)
                shutil.copyfile(mqtt_source, runtime / "mqtt")
                (runtime / "mqtt").chmod(0o600)
                recovery = state / "pendant-recovery/recovery.json"
                recovery.parent.mkdir(mode=0o700)
                recovery.write_bytes(b"{}")
                recovery.chmod(0o600)
                (state / "hue-recovery").mkdir(mode=0o700)
                private_config = runtime / "runtime.json"
                private_config.write_text(json.dumps(checked))
                private_config.chmod(0o600)
                environment = {v3_runtime.SWITCH: "1", v3_runtime.CONFIG: str(private_config),
                               v3_runtime.STATE: str(state)}
                loaded = v3_runtime.load_config(environment)
                assert [light.public.adapter.light for light in loaded.lights] == [
                    "pendant", "wz-hue-area", "wz-canvas", "vr-sky", "ez-wz-wled-column"]
                hue, sky_row = loaded.lights[1], loaded.lights[3]
                assert hue.options == proof_paths(hue_row["options"])
                assert not hue.public.adapter.listed_only and hue.credential is None
                assert hue.endpoint.address == hue_endpoint["address"] and hue.endpoint.port == 443
                assert sky_row.credential.path == runtime / "sky-key" and not sky_row.public.adapter.house_enabled
                assert [route.route for route in sky_row.routes] == ["direct"]
                canvas_row = loaded.lights[2]
                assert canvas_row.options == canvas_config.get("options", {})
                assert canvas_row.public.adapter.mode == "direct", "Canvas must select direct"
                assert [route.route for route in canvas_row.routes] == ["direct", "ha"], "Canvas route order changed"
                assert canvas_row.endpoint == canvas_row.routes[0].endpoint
                assert canvas_row.routes[1].endpoint.origin() == "http://127.0.0.1:8123"
                assert canvas_row.credential is None and canvas_row.routes[0].credential is None, "Canvas direct must own its token"
                # cfa75cb fingerprints physical bindings and ordered routes,
                # excluding the selected default mode and credential paths.
                prior_canvas = replace(canvas_row, public=replace(canvas_row.public,
                    adapter=replace(canvas_row.public.adapter, mode="home-assistant")),
                    endpoint=canvas_row.routes[1].endpoint, credential=canvas_row.routes[1].credential,
                    ha_binding=canvas_row.routes[1].ha_binding, ha_user=canvas_row.routes[1].ha_user)
                factory = v3_runtime.AdapterFactory(SimpleNamespace())
                assert v3_runtime.revision(factory._binding(canvas_row)) == v3_runtime.revision(factory._binding(prior_canvas)), "Canvas binding fingerprint changed"
                # First panel membership changes only that physical field;
                # endpoints, identities and both ordered routes stay identical.
                no_panels = replace(canvas_row, options={})
                no_panels_binding = factory._binding(no_panels)
                canvas_binding = factory._binding(canvas_row)
                assert no_panels_binding["panels"] == []
                assert canvas_binding == dict(no_panels_binding, panels=canvas.get("panels", [])), "Canvas panels changed another binding field"
                assert [route["route"] for route in canvas_binding["routes"]] == ["direct", "ha"]
                assert (v3_runtime.revision(canvas_binding) != v3_runtime.revision(no_panels_binding)) == ("panels" in canvas), "Canvas panel fingerprint change missing"
                # Commissioning flags are not fingerprinted: removing verified_canvas
                # leaves the binding and its revision unchanged.
                unverified = replace(canvas_row, options={key: value for key, value in canvas_row.options.items() if key != "verified_canvas"})
                assert factory._binding(unverified) == canvas_binding, "Canvas verification changed the binding"
                assert not (runtime / "ha-authority").exists() and not (runtime / "sky-key").exists()
                # Match _serve's producer setup; the Runtime itself wires the
                # allowed_peer/allowed_request callback, without a test adapter.
                with patch.multiple(farbspiel, ALLOWED_HOSTS=boundary_options["hosts"],
                                    NETWORKS=boundary_options["networks"]), \
                     patch.object(v3_runtime.LOGGER, "warning") as warning, \
                     patch("socket.socket.connect", side_effect=AssertionError("offline proof connected")) as connect, \
                     patch("socket.socket.connect_ex", side_effect=AssertionError("offline proof connected")) as connect_ex, \
                     patch("socket.create_connection", side_effect=AssertionError("offline proof connected")) as create_connection, \
                     patch("socket.getaddrinfo", side_effect=AssertionError("offline proof resolved a host")) as getaddrinfo, \
                     patch.object(v3_runtime.Runtime, "start", side_effect=AssertionError("offline proof started runtime")) as start:
                    rt = v3_runtime.Runtime(loaded, producer=farbspiel, allowed_hosts=boundary_options["hosts"])
                    try:
                        if not TEST_SKIP_BOUNDARY:
                            def boundary(peer, host, method="GET", headers=()):
                                return rt.api._boundary({"peer": peer, "headers": [("Host", host), *headers], "method": method})
                            assert boundary("192.168.1.50", "hsb1.lan:8766"), "LAN boundary refused"
                            assert boundary("192.168.1.50", "hsb1.lan:8766",
                                            headers=[("Sec-Fetch-Site", "same-origin")]), "same-origin GET boundary refused"
                            assert boundary("192.168.1.50", "hsb1.lan:8766",
                                            headers=[("Sec-Fetch-Site", "cross-site")]) is False, "cross-site GET accepted"
                            assert boundary("192.168.1.50", "evil.example") is False, "foreign Host accepted"
                            assert boundary("198.51.100.50", "hsb1.lan:8766") is False, "foreign peer accepted"
                            assert boundary("127.0.0.1", "127.0.0.1:8766"), "loopback boundary refused"
                            assert boundary("100.64.0.20", "100.64.0.7:8766"), "tailnet boundary refused"
                            assert boundary("100.64.0.20", "evil.example") is False, "tailnet foreign Host accepted"
                            post_headers = [("Host", "hsb1.lan:8766"), ("Origin", "http://hsb1.lan:8766"),
                                            ("Sec-Fetch-Site", "same-origin")]
                            assert boundary("192.168.1.50", "hsb1.lan:8766", "POST",
                                            post_headers[1:] + [("X-Farbspiel", "1")]), "same-origin POST boundary refused"
                            assert boundary("192.168.1.50", "hsb1.lan:8766", "POST",
                                            [("Origin", "http://evil.example"), ("Sec-Fetch-Site", "same-origin"),
                                             ("X-Farbspiel", "1")]) is False, "foreign Origin POST accepted"
                            assert boundary("192.168.1.50", "hsb1.lan:8766", "POST",
                                            [("Origin", "http://hsb1.lan:8766"), ("Sec-Fetch-Site", "cross-site"),
                                             ("X-Farbspiel", "1")]) is False, "cross-site POST accepted"
                            # HTTPMessage.raw_items() preserves browser header
                            # casing; the real boundary normalizes the keys.
                            # Valid requests must reach the mocked dispatch once.
                            for method, path, headers, body in (
                                ("GET", "/api/status", [("Host", "hsb1.lan:8766"),
                                 ("Sec-Fetch-Site", "same-origin")], b""),
                                ("POST", "/api/start", post_headers + [("X-Farbspiel", "1"),
                                 ("Content-Type", "application/json"), ("Content-Length", "2")], b"{}"),
                            ):
                                replies = []
                                response = {"ok": True}
                                handler = SimpleNamespace(command=method, path=path, client_address=("192.168.1.50", 12345),
                                    headers=Message(), reply_v3=lambda value, code, **kwargs: replies.append((value, code, kwargs)),
                                    connection=SimpleNamespace(settimeout=Mock()),
                                    rfile=SimpleNamespace(read=Mock(return_value=body)))
                                for name, value in headers:
                                    handler.headers[name] = value
                                with patch.object(rt, "handle", return_value=(200, response)) as dispatch:
                                    v3_runtime.handle_http(handler, rt)
                                    assert dispatch.call_count == 1, f"HTTP same-origin {method} did not dispatch"
                                    request = dispatch.call_args.args[0]
                                    assert (request["method"], request["path"]) == (method, path), "HTTP dispatch method/path changed"
                                    assert request["peer"] == "192.168.1.50" and request["headers"] == headers, "HTTP dispatch boundary changed"
                                    assert request["body"] == body, "HTTP dispatch body changed"
                                    assert len(replies) == 1 and replies[0][:2] == (response, 200), "HTTP dispatch reply changed"
                                if method == "POST":
                                    handler.connection.settimeout.assert_called_once_with(3)
                                    handler.rfile.read.assert_called_once_with(len(body))
                                else:
                                    handler.connection.settimeout.assert_not_called()
                                    handler.rfile.read.assert_not_called()
                            # handle_http enforces X-Farbspiel first, before a
                            # body read or Runtime.handle. Exercise it with no IO.
                            replies = []
                            handler = SimpleNamespace(command="POST", path="/api/start", client_address=("192.168.1.50", 12345),
                                headers=Message(), reply_v3=lambda value, code, **kwargs: replies.append((value, code, kwargs)),
                                connection=SimpleNamespace(settimeout=Mock(side_effect=AssertionError("offline proof set timeout"))),
                                rfile=SimpleNamespace(read=Mock(side_effect=AssertionError("offline proof read body"))))
                            for name, value in post_headers + [("Content-Type", "application/json"), ("Content-Length", "2")]:
                                handler.headers[name] = value
                            with patch.object(rt, "handle", side_effect=AssertionError("offline proof dispatched")) as dispatch:
                                v3_runtime.handle_http(handler, rt)
                                assert replies == [({"error": "bad-request"}, 403, {})], "HTTP POST without X-Farbspiel accepted"
                                dispatch.assert_not_called()
                            handler.connection.settimeout.assert_not_called()
                            handler.rfile.read.assert_not_called()
                            # api_v3._handle independently enforces the second
                            # gate before body parsing or state-changing dispatch.
                            assert rt.api._handle({"peer": "192.168.1.50", "method": "POST", "path": "/api/start",
                                                   "headers": post_headers}) == (
                                                       403, {"error": "bad-request"}), "POST without X-Farbspiel accepted"
                            # A JSON array passes the header/length gates, then
                            # the real parser refuses it before counters/locks.
                            # A version-2 object would reach those before refusal.
                            state_files = {path.relative_to(state): path.read_bytes()
                                           for path in state.rglob("*") if path.is_file()}
                            counters = deepcopy(rt.api.operations.clients)
                            with patch.object(api_v3, "parse_body", wraps=api_v3.parse_body) as parse_body, \
                                 patch.object(rt.api.operations, "consume", side_effect=AssertionError("offline proof consumed counter")) as consume, \
                                 patch.object(rt.api, "_permit", side_effect=AssertionError("offline proof took state lock")) as permit, \
                                 patch.object(rt.api, "operation_lock") as operation_lock, \
                                 patch.object(rt.api, "lock") as state_lock, \
                                 patch.object(rt.api, "library") as library, \
                                 patch.object(rt.api, "registry") as registry:
                                try:
                                    rt.api._handle({"peer": "192.168.1.50", "method": "POST", "path": "/api/start",
                                                    "headers": post_headers + [("X-Farbspiel", "1"),
                                                        ("Content-Type", "application/json"), ("Content-Length", "2")],
                                                    "body": b"[]"})
                                except api_v3.AdapterError as error:
                                    assert (error.word, error.status) == ("bad-request", 400), "API POST parser refusal changed"
                                else:
                                    raise AssertionError("API same-origin POST did not reach body parser")
                                parse_body.assert_called_once_with(b"[]", limit=api_v3.body_limit("/api/start"), empty=True)
                                consume.assert_not_called()
                                permit.assert_not_called()
                                for guard in (operation_lock, state_lock, library, registry):
                                    assert not guard.mock_calls, "API POST touched locks, library or adapters"
                            assert rt.api.operations.clients == counters, "API POST changed counters"
                            assert {path.relative_to(state): path.read_bytes()
                                    for path in state.rglob("*") if path.is_file()} == state_files, "API POST wrote state"
                        assert not rt.library.invalid, "v1.1 seed import refused"
                        restored = rt.library.runtime()["pendant"]
                        assert restored["settings"] == dict(seed["settings"], light="pendant", end="default",
                                                           transition=100, plays="pingpong", direction="forward")
                        assert restored["last_end"] == dict(seed["last_end"], look="default")
                        assert rt.library.store.legacy == {1: seed_bytes}
                        assert type(rt.registry.get("pendant").adapter).__name__ == "PendantAdapter"
                        assert [ref.public() for ref in rt.registry.get("pendant").config.devices] == expected_pendant_devices
                        pendant_status = next(light for light in rt.api.status()["lights"] if light["id"] == "pendant")
                        assert pendant_status["devices"] == expected_pendant_devices, "pendant status IEEE refs changed"
                        hue_adapter = rt.registry.get("wz-hue-area").adapter
                        if "binding" in hue_row["options"]:
                            assert type(hue_adapter).__name__ == "HueAdapter"
                            assert hue_adapter.bridge._adapters == [hue_adapter]
                            assert hue_adapter.read_layout().status == "unavailable"
                            assert hue_adapter.read_layout().reason == "not-paired"
                        else:
                            assert type(hue_adapter).__name__ == "HueBridgeOnlyAdapter"
                            assert hue_adapter.bridge._adapters == [], "bridge-only row enrolled outputs"
                            assert hue_adapter.read_layout().status == "unsupported"
                        hue_status = next(light for light in rt.api.status()["lights"] if light["id"] == "wz-hue-area")
                        if "binding" in hue_row["options"]:
                            assert hue_status["state"] == "offline"
                            assert hue_status["connection"]["blocked"] == "sync-unknown"
                        else:
                            assert hue_status["state"] == "unpaired"
                            assert hue_status["connection"]["blocked"] == "not-paired"
                        assert hue_status["paired"] is False
                        assert hue_status["capabilities"]["pairing"] == "link-button"
                        assert not any(hue_status["capabilities"][key] for key in ("on_off", "colour", "effects", "spatial"))
                        assert rt.registry.get("ez-wz-wled-column").adapter.truth().state == "listed-only"
                        assert type(rt.registry.get("vr-sky").adapter).__name__ == "LaMetricSkyAdapter"
                        assert type(rt.registry.get("wz-canvas").adapter).__name__ == "NanoleafAdapter"
                        canvas_status = next(light for light in rt.api.status()["lights"] if light["id"] == "wz-canvas")
                        assert canvas_status["mode"] == "direct" and canvas_status["state"] == "unpaired"
                        assert canvas_status["connection"]["blocked"] == "not-paired"
                        assert canvas_status["connection"]["fallback"] is False and canvas_status["connection"]["active"] is None
                        assert canvas_status["paired"] is False and canvas_status["capabilities"]["pairing"] == "power-button"
                        assert not (state / "lights/wz-canvas/credentials/authority").exists()
                        assert rt.registry.get("vr-sky").adapter.truth().state == "needs-secret"
                    finally:
                        rt.close()
                    assert rt.closed and rt.shutdown_errors == 0
                    assert not any("saved state invalid" in call.args[0] for call in warning.call_args_list)
                    assert snapshot.read_bytes() == seed_bytes and not (state / "settings-v1.json").exists()
                    # The old value still reaches the SAME valid file through
                    # systemd's alias; its spelling alone must be refused.
                    old_path = "/var/lib/farbspiel/v3/pendant-recovery/recovery.json"
                    old_recovery = Path(proof_paths(old_path))
                    assert old_recovery.is_file() and old_recovery.resolve() == recovery
                    assert old_recovery != recovery
                    noncanonical = deepcopy(config)
                    noncanonical["lights"][0]["options"]["pendant_recovery_file"] = old_path
                    private_config.write_text(json.dumps(proof_paths(noncanonical)))
                    try:
                        v3_runtime.load_config(environment)
                    except v3_runtime.ConfigurationError:
                        pass
                    else:
                        raise AssertionError("noncanonical recovery path accepted")
                    private_config.write_text(json.dumps(checked))
                    for operation in (connect, connect_ex, create_connection, getaddrinfo, start):
                        operation.assert_not_called()
                # Guard the proof: unsafe config permissions must be refused.
                private_config.chmod(0o444)
                try:
                    v3_runtime.load_config(environment)
                except v3_runtime.ConfigurationError:
                    pass
                else:
                    raise AssertionError("unsafe config accepted")
            destination.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n")
        try:
            generate()
        except Exception:
            raise SystemExit("farbspiel: private v3 bindings or generated configuration invalid") from None
        PY
        chmod 0444 "$out"
      '';
  # OPS-971: derive the immutable one-shot config from the exact producer rows.
  # Those rows are generated at build time (private bindings, no IFD), so the
  # structural equivalence proof runs here too, before publishing the variant.
  oneShotRuntimeDirectories = {
    farbspiel-ha-route-check = "farbspiel-ha-route-check";
    farbspiel-nanoleaf-orientation-check = "farbspiel-orientation-check";
    farbspiel-hue-binding-readout = "farbspiel-hue-readout";
    farbspiel-hue-stream-check = "farbspiel-hue-stream-check";
    farbspiel-nanoleaf-panel-readout = "farbspiel-panel-readout";
  };
  mkV3OneShotConfig =
    runtimeDirectory:
    pkgs.runCommand "${runtimeDirectory}-config.json" { nativeBuildInputs = [ pkgs.python3 ]; } ''
      python3 - ${v3Config} "$out" ${lib.escapeShellArg runtimeDirectory} <<'PY'
      import json
      from pathlib import Path
      import sys

      source, destination = map(Path, sys.argv[1:3])
      original = json.loads(source.read_text())
      old, new = "/run/farbspiel-v3/", "/run/" + sys.argv[3] + "/"

      def rewrite(value):
          if isinstance(value, dict):
              return {key: rewrite(item) for key, item in value.items()}
          if isinstance(value, list):
              return [rewrite(item) for item in value]
          if isinstance(value, str) and value.startswith(old):
              return new + value[len(old):]
          return value

      def equivalent(before, after):
          if type(before) is not type(after):
              raise SystemExit("one-shot config type changed")
          if isinstance(before, dict):
              if before.keys() != after.keys():
                  raise SystemExit("one-shot config fields changed")
              for key in before:
                  equivalent(before[key], after[key])
          elif isinstance(before, list):
              if len(before) != len(after):
                  raise SystemExit("one-shot config rows changed")
              for left, right in zip(before, after):
                  equivalent(left, right)
          elif isinstance(before, str) and before.startswith(old):
              if after != new + before[len(old):]:
                  raise SystemExit("one-shot runtime prefix changed")
          elif before != after:
              raise SystemExit("one-shot non-runtime value changed")

      variant = rewrite(original)
      equivalent(original, variant)
      dumped = json.dumps(variant, ensure_ascii=False, indent=2) + "\n"
      if "/run/farbspiel-v3" in dumped:
          raise SystemExit("one-shot config retains a producer runtime reference")
      destination.write_text(dumped)
      PY
      chmod 0444 "$out"
    '';
  v3OneShotConfigs = lib.mapAttrs (_: mkV3OneShotConfig) oneShotRuntimeDirectories;
  # The v2 sibling import remains unchanged; the v3 package import adds its
  # parent to sys.path only after the explicit runtime switch is enabled.
  producer =
    pkgs.runCommand "farbspiel-producer"
      {
        nativeBuildInputs = [
          pythonEnv
          pkgs.makeWrapper
        ];
        v3ConfigFile = v3Config;
        passthru = {
          src = lightycon;
          inherit runtimeFiles operatorFiles pythonEnv;
        };
      }
      ''
        install -Dm444 ${lightycon}/service/farbspiel.py "$out/service/farbspiel.py"
        install -m444 ${lightycon}/service/library.py "$out/service/library.py"
        for file in ${lib.escapeShellArgs (v3RuntimeFiles ++ operatorFiles)}; do
          install -Dm444 "${lightycon}/$file" "$out/$file"
        done
        makeWrapper ${pythonEnv}/bin/python3 "$out/bin/lightycon-ha-route-check" \
          --add-flags "$out/scripts/ha-route-check.py" \
          --set PYTHONDONTWRITEBYTECODE 1 \
          --set LIGHTYCON_LIBSSL "${lib.getLib pkgs.openssl}/lib/libssl.so.3" \
          --set LIGHTYCON_LIBCRYPTO "${lib.getLib pkgs.openssl}/lib/libcrypto.so.3"
        makeWrapper ${pythonEnv}/bin/python3 "$out/bin/lightycon-hue-binding-readout" \
          --add-flags "$out/scripts/hue-binding-readout.py" \
          --set PYTHONDONTWRITEBYTECODE 1 \
          --set LIGHTYCON_LIBSSL "${lib.getLib pkgs.openssl}/lib/libssl.so.3" \
          --set LIGHTYCON_LIBCRYPTO "${lib.getLib pkgs.openssl}/lib/libcrypto.so.3"
        makeWrapper ${pythonEnv}/bin/python3 "$out/bin/lightycon-hue-stream-check" \
          --add-flags "$out/scripts/hue-stream-commissioning-check.py" \
          --set PYTHONDONTWRITEBYTECODE 1 \
          --set LIGHTYCON_LIBSSL "${lib.getLib pkgs.openssl}/lib/libssl.so.3" \
          --set LIGHTYCON_LIBCRYPTO "${lib.getLib pkgs.openssl}/lib/libcrypto.so.3"
        makeWrapper ${pythonEnv}/bin/python3 "$out/bin/lightycon-nanoleaf-orientation-check" \
          --add-flags "$out/scripts/nanoleaf-orientation-check.py" \
          --set PYTHONDONTWRITEBYTECODE 1 \
          --set LIGHTYCON_LIBSSL "${lib.getLib pkgs.openssl}/lib/libssl.so.3" \
          --set LIGHTYCON_LIBCRYPTO "${lib.getLib pkgs.openssl}/lib/libcrypto.so.3"
        makeWrapper ${pythonEnv}/bin/python3 "$out/bin/lightycon-nanoleaf-panel-readout" \
          --add-flags "$out/scripts/nanoleaf-panel-readout.py" \
          --set PYTHONDONTWRITEBYTECODE 1 \
          --set LIGHTYCON_LIBSSL "${lib.getLib pkgs.openssl}/lib/libssl.so.3" \
          --set LIGHTYCON_LIBCRYPTO "${lib.getLib pkgs.openssl}/lib/libcrypto.so.3"
        PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$out" python3 - <<'PY'
        import importlib
        import json
        import os
        from pathlib import Path
        import subprocess
        import sys
        root = Path(os.environ["out"])
        expected = set(${builtins.toJSON runtimeFiles})
        operator_files = set(${builtins.toJSON operatorFiles})
        assert {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()} == expected | operator_files | {"bin/lightycon-ha-route-check", "bin/lightycon-hue-binding-readout", "bin/lightycon-hue-stream-check", "bin/lightycon-nanoleaf-orientation-check", "bin/lightycon-nanoleaf-panel-readout"}
        importlib.import_module("service.farbspiel")
        assert "service.v3_runtime" not in sys.modules
        for path in sorted(expected):
            if path.endswith(".py"):
                importlib.import_module(path.removesuffix(".py").removesuffix("/__init__").replace("/", "."))
        assert "service.ha_route_check" not in sys.modules
        assert "service.hue_binding_readout" not in sys.modules
        assert "service.hue_stream_check" not in sys.modules
        assert "service.nanoleaf_orientation_check" not in sys.modules
        assert "service.nanoleaf_panel_readout" not in sys.modules
        command = [str(root / "bin/lightycon-ha-route-check")]
        subprocess.run(command + ["--help"], cwd="/", check=True, capture_output=True)
        refused = subprocess.run(command, cwd="/", capture_output=True, text=True)
        assert refused.returncode == 2 and not refused.stderr
        assert json.loads(refused.stdout)["verdict"] == "refused"
        command = [str(root / "bin/lightycon-hue-binding-readout")]
        subprocess.run(command + ["--help"], cwd="/", check=True, capture_output=True)
        refused = subprocess.run(command, cwd="/", capture_output=True, text=True)
        assert refused.returncode == 2 and not refused.stderr
        assert json.loads(refused.stdout) == {"error": "invalid-arguments"}
        command = [str(root / "bin/lightycon-hue-stream-check")]
        subprocess.run(command + ["--help"], cwd="/", check=True, capture_output=True)
        refused = subprocess.run(command, cwd="/", capture_output=True, text=True)
        assert refused.returncode == 2 and not refused.stderr
        assert json.loads(refused.stdout)["verdict"] == "refused"
        command = [str(root / "bin/lightycon-nanoleaf-orientation-check")]
        subprocess.run(command + ["--help"], cwd="/", check=True, capture_output=True)
        refused = subprocess.run(command, cwd="/", capture_output=True, text=True)
        assert refused.returncode == 2 and not refused.stderr
        assert json.loads(refused.stdout)["verdict"] == "refused"
        command = [str(root / "bin/lightycon-nanoleaf-panel-readout")]
        subprocess.run(command + ["--help"], cwd="/", check=True, capture_output=True)
        refused = subprocess.run(command, cwd="/", capture_output=True, text=True)
        assert refused.returncode == 2 and not refused.stderr
        assert json.loads(refused.stdout) == {"error": "invalid-arguments"}
        from service import v3_runtime
        from service.adapters.ha_profiles import reviewed_profile
        assert not v3_runtime.enabled({})
        assert reviewed_profile("nanoleaf") is not None
        config = json.loads(Path(os.environ["v3ConfigFile"]).read_text())
        assert config["lights"][0]["id"] == "pendant"
        assert config["lights"][0]["name"] == "ensis-pendant"
        assert config["lights"][0]["listed_only"] is False
        assert config["lights"][0]["house_enabled"] is True
        assert config["lights"][0]["options"]["pendant_topics"] == ["z2m/ez/light/ensis-up", "z2m/ez/light/ensis-down"]
        assert [row["id"] for row in config["lights"]] == ["pendant", "wz-hue-area", "wz-canvas", "vr-sky", "ez-wz-wled-column"]
        assert config["lights"][2]["routes"][1]["credential_file"] == "/run/farbspiel-v3/ha-authority"
        assert config["lights"][0]["credential_file"] == "/run/farbspiel-v3/mqtt"
        assert "endpoint" not in config["lights"][0]
        assert config["lights"][0]["options"]["pendant_recovery_file"] == "/var/lib/private/farbspiel/v3/pendant-recovery/recovery.json"
        assert "pendant_recovery_profile" not in config["lights"][0]["options"]
        assert config["lights"][3]["credential_file"] == "/run/farbspiel-v3/sky-key"
        hue = config["lights"][1]
        assert hue["listed_only"] is False and hue["route"] == "direct"
        assert set(hue["endpoint"]) == {"address", "port"} and hue["endpoint"]["port"] == 443
        assert {"bridge_mac", "bridge_id", "recovery_directory"} <= set(hue["options"]) <= {"bridge_mac", "bridge_id", "recovery_directory", "binding"}
        if "binding" in hue["options"]:
            v3_runtime._hue_binding(hue["options"]["binding"])
        assert hue["devices"] == [{"mac": hue["options"]["bridge_mac"]}]
        assert hue["physical_outputs"] == ["wz-hue-area"]
        assert hue["options"]["recovery_directory"] == "/var/lib/private/farbspiel/v3/hue-recovery"
        assert "binding" not in hue and "credential_file" not in hue
        PY
      '';
  launcher = pkgs.writeShellScript "farbspiel-start" ''
    set -eu
    if [ "''${FARBSPIEL_V3_ENABLED:-}" = "1" ]; then
      # Use a canonical, separate persistent subdirectory: DynamicUser's
      # StateDirectory path can be a symlink, which v3 correctly refuses.
      STATE_DIRECTORY="$(${pkgs.coreutils}/bin/readlink -f "$FARBSPIEL_STATE_DIRECTORY")/v3"
      ${pkgs.coreutils}/bin/mkdir -p -m 0700 "$STATE_DIRECTORY"
      export STATE_DIRECTORY
    fi
    exec ${pythonEnv}/bin/python3 ${producer}/service/farbspiel.py
  '';
  # Copy at build time: evaluation must not read/fetch the upstream page (IFD).
  page = pkgs.runCommand "farbspiel-page.html" { } ''
    cp ${lightycon}/service/farbspiel-page.html "$out"
  '';
  three = pkgs.fetchurl {
    url = "https://registry.npmjs.org/three/-/three-0.180.0.tgz";
    hash = "sha512-o+qycAMZrh+TsE01GqWUxUIKR1AL0S8pq7zDkYOQw8GqfX8b8VoCKYUoHbhiX5j+7hr8XsuHDVU6+gkQJQKg9w==";
  };
  scene =
    pkgs.runCommand "farbspiel-scene.js"
      {
        nativeBuildInputs = [
          pkgs.esbuild
          pkgs.python3
        ];
      }
      ''
        mkdir -p node_modules/three
        tar -xzf ${three} --strip-components=1 -C node_modules/three
        cp ${lightycon}/service/farbspiel-scene.js scene.js
        esbuild scene.js --bundle --minify --format=esm --platform=browser \
          --target=es2020 --legal-comments=eof --outfile=bundle.js --metafile=meta.json
        python3 ${lightycon}/service/farbspiel-bundle-check.py
        cp bundle.js "$out"
      '';
in
{
  # OPS-890 incident 2026-12-06 (gen 480): the generated v3 config uses canonical paths
  # under /var/lib/private/farbspiel (DynamicUser's real state root) and a real
  # /run/farbspiel-v3. A module assertion (not an `assert` inside v3Config, which
  # serviceConfig/preStart depend on: infinite recursion) keeps the unit consistent.
  assertions = [
    {
      assertion =
        config.systemd.services.farbspiel.serviceConfig.DynamicUser
        && config.systemd.services.farbspiel.serviceConfig.StateDirectory == "farbspiel"
        && config.systemd.services.farbspiel.serviceConfig.RuntimeDirectory == "farbspiel-v3"
        && (config.systemd.services.farbspiel.serviceConfig.RuntimeDirectoryPreserve or "no") == "no";
      message = "farbspiel v3 canonical paths require DynamicUser, StateDirectory=farbspiel, RuntimeDirectory=farbspiel-v3 and RuntimeDirectoryPreserve=no";
    }
  ]
  ++
    map
      (name: {
        assertion =
          config.systemd.services.${name}.serviceConfig.DynamicUser
          && config.systemd.services.${name}.serviceConfig.StateDirectory == "farbspiel"
          &&
            config.systemd.services.${name}.serviceConfig.RuntimeDirectory == oneShotRuntimeDirectories.${name}
          && oneShotRuntimeDirectories.${name} != "farbspiel-v3"
          && config.systemd.services.${name}.serviceConfig.RuntimeDirectoryMode == "0700"
          && (config.systemd.services.${name}.serviceConfig.RuntimeDirectoryPreserve or "no") == "no";
        message = "${name} requires its own real 0700 runtime directory with preservation off";
      })
      [
        "farbspiel-hue-binding-readout"
        "farbspiel-hue-stream-check"
        "farbspiel-ha-route-check"
        "farbspiel-nanoleaf-orientation-check"
        "farbspiel-nanoleaf-panel-readout"
      ];
  # CI builds this asset alone, without building any host system.
  system.build.farbspielScene = scene;
  system.build.farbspielProducer = producer;
  system.build.farbspielPage = page;
  system.build.farbspielV3Config = v3Config;
  system.build.farbspielOneShotConfigs = v3OneShotConfigs;
  systemd.services.farbspiel = {
    description = "LAN Zigbee colour play (OPS-805)";
    wantedBy = [ "multi-user.target" ];
    after = [
      "network-online.target"
      "tailscaled.service"
    ];
    wants = [
      "network-online.target"
      "tailscaled.service"
    ];
    # IP_FREEBIND keeps LAN/loopback available even before tailnet is assigned.
    startLimitIntervalSec = 0;
    environment = {
      PYTHONUNBUFFERED = "1";
      FARBSPIEL_TOPIC_UP = "z2m/ez/light/ensis-up";
      FARBSPIEL_TOPIC_DOWN = "z2m/ez/light/ensis-down";
      # No explicit broker host: v2 uses the credential file's loopback host,
      # while v1.1 also accepted the host's LAN address. V2 refuses that address;
      # Docker DNATs it to the bridge, blocked by the unit's egress allow-list.
      FARBSPIEL_STATE_DIRECTORY = "/var/lib/farbspiel";
      FARBSPIEL_PAGE_FILE = "${page}";
      FARBSPIEL_SCENE_FILE = "${scene}";
      FARBSPIEL_V3_CONFIG_FILE = "/run/farbspiel-v3/runtime.json";
      LIGHTYCON_LIBSSL = "${lib.getLib pkgs.openssl}/lib/libssl.so.3";
      LIGHTYCON_LIBCRYPTO = "${lib.getLib pkgs.openssl}/lib/libcrypto.so.3";
    }
    // boundaryEnvironment
    // lib.optionalAttrs v3Enabled { FARBSPIEL_V3_ENABLED = "1"; };
    # preStart becomes an unprivileged ExecStartPre (no '+' prefix). Upstream
    # refuses root-owned credential ACLs: stage 0600 copies under the service UID
    # in the same private RuntimeDirectory, only when v3 is enabled.
    preStart = ''
      set -eu
      if [ "''${FARBSPIEL_V3_ENABLED:-}" = "1" ]; then
        ${pkgs.coreutils}/bin/install -m 0600 "$CREDENTIALS_DIRECTORY/mqtt" "$RUNTIME_DIRECTORY/mqtt"
        if [ -f "$CREDENTIALS_DIRECTORY/hsb1-lightycon-ha-token" ]; then
          ${pkgs.coreutils}/bin/install -m 0600 "$CREDENTIALS_DIRECTORY/hsb1-lightycon-ha-token" "$RUNTIME_DIRECTORY/ha-authority"
        fi
        # No Sky credential is declared until OPS-883; stage only if supplied.
        if [ -f "$CREDENTIALS_DIRECTORY/sky-key" ]; then
          ${pkgs.coreutils}/bin/install -m 0600 "$CREDENTIALS_DIRECTORY/sky-key" "$RUNTIME_DIRECTORY/sky-key"
        fi
        ${pkgs.coreutils}/bin/install -m 0600 ${v3Config} "$RUNTIME_DIRECTORY/runtime.json"
        v3StateDirectory="$(${pkgs.coreutils}/bin/readlink -f "$FARBSPIEL_STATE_DIRECTORY")/v3"
        ${pkgs.coreutils}/bin/mkdir -p -m 0700 "$v3StateDirectory"
        # Keep recovery separate from the runtime-owned lights/pendant binding.
        if [ ! -e "$v3StateDirectory/pendant-recovery" ]; then
          ${pkgs.coreutils}/bin/mkdir -m 0700 "$v3StateDirectory/pendant-recovery"
        fi
        if [ ! -e "$v3StateDirectory/hue-recovery" ]; then
          ${pkgs.coreutils}/bin/mkdir -m 0700 "$v3StateDirectory/hue-recovery"
        fi
        # Persistent uncertain-command journal: commission once, never replace.
        if [ ! -e "$v3StateDirectory/pendant-recovery/recovery.json" ]; then
          ( umask 077; set -C; printf '{}' > "$v3StateDirectory/pendant-recovery/recovery.json" )
        fi
        # Seed the v3 library once; preserve v2's file for rollback.
        if [ ! -e "$v3StateDirectory/settings.json" ] && [ -f "$FARBSPIEL_STATE_DIRECTORY/settings.json" ]; then
          ${pkgs.coreutils}/bin/install -m 0600 "$FARBSPIEL_STATE_DIRECTORY/settings.json" "$v3StateDirectory/settings.json"
        fi
      fi
    '';
    serviceConfig = {
      Type = "simple";
      LoadCredential = [
        "mqtt:${config.age.secrets.hsb1-mqtt-client-env.path}"
      ]
      # Identifier lookup inherits from systemd/credstore; absence is non-fatal.
      ++ lib.optionals v3Enabled [ "hsb1-lightycon-ha-token" ]
      # Relative source name retains missing-tolerant credstore lookup (262).
      # Until sealed, omit this too: the rendered production unit is unchanged.
      ++ lib.optionals (v3Enabled && config.age.secrets ? hsb1-lightycon-lametric-sky-key) [
        "sky-key:hsb1-lightycon-lametric-sky-key"
      ];
      ExecStart = "${launcher}";
      Restart = "on-failure";
      RestartSec = 5;
      TimeoutStopSec = 10;
      DynamicUser = true;
      StateDirectory = "farbspiel";
      StateDirectoryMode = "0700";
      RuntimeDirectory = "farbspiel-v3";
      RuntimeDirectoryMode = "0700";
      UMask = "0077";
      PrivateTmp = true;
      PrivateDevices = true;
      ProtectHome = true;
      ProtectSystem = "strict";
      ProtectKernelTunables = true;
      ProtectKernelModules = true;
      ProtectKernelLogs = true;
      ProtectControlGroups = true;
      NoNewPrivileges = true;
      LockPersonality = true;
      RestrictRealtime = true;
      RestrictSUIDSGID = true;
      RestrictAddressFamilies = [
        "AF_INET"
        "AF_INET6"
      ];
      SystemCallArchitectures = "native";
      # hsb1's firewall is disabled for HomeKit. This applies to ingress AND
      # egress; MQTT credentials accept only a local broker. The HTTP handler
      # also checks peer addresses, including when cgroup BPF is unavailable.
      IPAddressDeny = "any";
      IPAddressAllow = [
        "127.0.0.0/8"
        "::1/128"
        "192.168.1.0/24"
        "100.64.0.0/10"
      ];
    };
  };
  # Manual only. Mirror the documented HA checker DynamicUser pattern: the
  # same identity/managed state and separate private runtime staging. The upstream
  # runtime lock refuses concurrent access; this unit never stops or starts the
  # producer and never touches its runtime directory, even when the tool refuses.
  systemd.services.farbspiel-hue-binding-readout = {
    description = "Private Hue binding candidates for review (OPS-969)";
    after = [ "farbspiel.service" ];
    script = ''
      set -eu
      ${pkgs.coreutils}/bin/install -m 0600 ${v3OneShotConfigs.farbspiel-hue-binding-readout} "$RUNTIME_DIRECTORY/hue-readout.json"
      v3StateDirectory="$(${pkgs.coreutils}/bin/readlink -f "$STATE_DIRECTORY")/v3"
      exec ${producer}/bin/lightycon-hue-binding-readout \
        --config "$RUNTIME_DIRECTORY/hue-readout.json" --light wz-hue-area \
        --state-directory "$v3StateDirectory" \
        --output "$v3StateDirectory/hue-recovery/binding-candidates.json"
    '';
    serviceConfig = {
      Type = "oneshot";
      User = "farbspiel";
      TimeoutStartSec = 30;
      TimeoutStopSec = 480;
      # Preserve=no keeps this a real directory, removed after the one-shot.
      RuntimeDirectory = oneShotRuntimeDirectories.farbspiel-hue-binding-readout;
      RuntimeDirectoryMode = "0700";
      inherit (config.systemd.services.farbspiel.serviceConfig)
        DynamicUser
        StateDirectory
        StateDirectoryMode
        UMask
        PrivateTmp
        PrivateDevices
        ProtectHome
        ProtectSystem
        ProtectKernelTunables
        ProtectKernelModules
        ProtectKernelLogs
        ProtectControlGroups
        NoNewPrivileges
        LockPersonality
        RestrictRealtime
        RestrictSUIDSGID
        RestrictAddressFamilies
        SystemCallArchitectures
        IPAddressDeny
        IPAddressAllow
        ;
    };
  };
  # OPS-1001: attended phases only, selected by a root-owned runtime drop-in.
  # Stored controller authority only; never stop/start the producer or pair.
  systemd.services.farbspiel-hue-stream-check = {
    description = "Attended Hue stream commissioning (OPS-1001)";
    after = [ "farbspiel.service" ];
    script = ''
      set -eu
      exec ${pythonEnv}/bin/python3 - <<'PY'
      import os
      from pathlib import Path
      import shutil
      import stat
      import tempfile

      pending = None
      try:
          phase = os.environ.get("FARBSPIEL_HUE_STREAM_PHASE")
          sync = os.environ.get("FARBSPIEL_HUE_STREAM_SYNC_ON")
          value = os.environ.get("FARBSPIEL_HUE_STREAM_CANDIDATE")
          seconds = os.environ.get("FARBSPIEL_HUE_STREAM_SECONDS")
          if phase not in ("foreign-active", "own-release", "identify"):
              raise ValueError("phase")
          if phase == "foreign-active":
              if sync != "1" or value is not None or seconds is not None:
                  raise ValueError("confirmation")
          elif sync is not None:
              raise ValueError("unexpected confirmation")
          if phase == "identify":
              if seconds not in tuple(str(n) for n in range(1, 11)) or value is None:
                  raise ValueError("identify arguments")
          elif value is not None or seconds is not None:
              raise ValueError("unexpected candidate")

          runtime = Path(os.environ["RUNTIME_DIRECTORY"])
          arguments = ["--config", str(runtime / "hue-stream-check.json"), "--light", "wz-hue-area",
                       "--state-directory", str(Path(os.environ["STATE_DIRECTORY"]).resolve(strict=True) / "v3"),
                       "--phase", phase]
          if phase == "foreign-active":
              arguments.append("--operator-confirmed-sync-on")
          if phase == "identify":
              root = Path("/run/farbspiel-hue-stream-check/candidates")
              candidate = Path(value)
              if (not candidate.is_absolute() or candidate.parent != root or str(candidate) != value
                      or root.resolve(strict=True) != root):
                  raise ValueError("candidate path")
              directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
              try:
                  info = os.fstat(directory)
                  if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                      raise ValueError("candidate directory custody")
                  descriptor = os.open(candidate.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                  with os.fdopen(descriptor, "rb") as source:
                      info = os.fstat(source.fileno())
                      if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                              or info.st_uid != os.getuid() or info.st_nlink != 1):
                          raise ValueError("candidate file custody")
                      with tempfile.NamedTemporaryFile(dir=runtime, delete=False) as staged:
                          pending = Path(staged.name)
                          os.fchmod(staged.fileno(), 0o600)
                          shutil.copyfileobj(source, staged)
                      os.replace(pending, runtime / "candidate.json")
                      pending = None
              finally:
                  os.close(directory)
              arguments.extend(["--candidate", str(runtime / "candidate.json"), "--seconds", seconds])
          with open("${v3OneShotConfigs.farbspiel-hue-stream-check}", "rb") as source:
              with tempfile.NamedTemporaryFile(dir=runtime, delete=False) as staged:
                  pending = Path(staged.name)
                  os.fchmod(staged.fileno(), 0o600)
                  shutil.copyfileobj(source, staged)
              os.replace(pending, runtime / "hue-stream-check.json")
              pending = None
          command = "${producer}/bin/lightycon-hue-stream-check"
          os.execv(command, [command, *arguments])
      except (OSError, ValueError, TypeError, KeyError, RecursionError):
          if pending is not None:
              try:
                  pending.unlink(missing_ok=True)
              except OSError:
                  pass
          raise SystemExit("hue-stream-check-refused") from None
      PY
    '';
    serviceConfig = {
      Type = "oneshot";
      User = "farbspiel";
      # OPS-1005: identify on the paired 10-element/16-channel Hue area is budgeted
      # by the RUNBOOK rule at ~1430 s (S=5); start 1800 s, stop budget unchanged.
      TimeoutStartSec = 1800;
      TimeoutStopSec = 480;
      RuntimeDirectory = oneShotRuntimeDirectories.farbspiel-hue-stream-check;
      RuntimeDirectoryMode = "0700";
      inherit (config.systemd.services.farbspiel.serviceConfig)
        DynamicUser
        StateDirectory
        StateDirectoryMode
        UMask
        PrivateTmp
        PrivateDevices
        ProtectHome
        ProtectSystem
        ProtectKernelTunables
        ProtectKernelModules
        ProtectKernelLogs
        ProtectControlGroups
        NoNewPrivileges
        LockPersonality
        RestrictRealtime
        RestrictSUIDSGID
        RestrictAddressFamilies
        SystemCallArchitectures
        IPAddressDeny
        IPAddressAllow
        ;
    };
  };
  # OPS-971: manual Canvas fallback check, in an announced quiet slot with the
  # producer stopped. Stage fresh private copies in this one-shot's own directory.
  # As with the readout, the runtime lock refuses concurrent light control and
  # each unit owns its runtime cleanup. No automatic producer stop/start here.
  systemd.services.farbspiel-ha-route-check = {
    description = "Canvas HA route check and restore-as-found (OPS-971)";
    after = [ "farbspiel.service" ];
    script = ''
      set -eu
      ${pkgs.coreutils}/bin/install -m 0600 ${v3OneShotConfigs.farbspiel-ha-route-check} "$RUNTIME_DIRECTORY/ha-route-check.json"
      # Identifier lookup may omit a missing credential: never reuse a stale copy.
      ${pkgs.coreutils}/bin/install -m 0600 "$CREDENTIALS_DIRECTORY/hsb1-lightycon-ha-token" "$RUNTIME_DIRECTORY/ha-authority"
      v3StateDirectory="$(${pkgs.coreutils}/bin/readlink -f "$STATE_DIRECTORY")/v3"
      exec ${producer}/bin/lightycon-ha-route-check \
        --config "$RUNTIME_DIRECTORY/ha-route-check.json" --light wz-canvas \
        --state-directory "$v3StateDirectory" --hold 3
    '';
    serviceConfig = {
      Type = "oneshot";
      User = "farbspiel";
      LoadCredential = [ "hsb1-lightycon-ha-token" ];
      # HA health/readback budgets and bounded retries can exceed the readout's
      # 30 seconds; retain the upstream eight-minute cleanup allowance on stop.
      TimeoutStartSec = 480;
      TimeoutStopSec = 480;
      RuntimeDirectory = oneShotRuntimeDirectories.farbspiel-ha-route-check;
      RuntimeDirectoryMode = "0700";
      inherit (config.systemd.services.farbspiel.serviceConfig)
        DynamicUser
        StateDirectory
        StateDirectoryMode
        UMask
        PrivateTmp
        PrivateDevices
        ProtectHome
        ProtectSystem
        ProtectKernelTunables
        ProtectKernelModules
        ProtectKernelLogs
        ProtectControlGroups
        NoNewPrivileges
        LockPersonality
        RestrictRealtime
        RestrictSUIDSGID
        RestrictAddressFamilies
        SystemCallArchitectures
        IPAddressDeny
        IPAddressAllow
        ;
    };
  };
  # OPS-979: manual, paired DIRECT Canvas check. Stage our own fresh config in
  # the one-shot directory. Nanoleaf authority stays in
  # v3/lights/wz-canvas/credentials/authority; no HA credential is needed.
  # A root-only runtime drop-in may select a candidate via the environment;
  # validate/stage it as the service user, never accept a service argv override.
  systemd.services.farbspiel-nanoleaf-orientation-check = {
    description = "Canvas direct orientation check and restore-as-found (OPS-979)";
    after = [ "farbspiel.service" ];
    script = ''
      set -eu
      if [ "''${FARBSPIEL_NANOLEAF_ORIENTATION_CONFIG+x}" = x ]; then
        ${pythonEnv}/bin/python3 - <<'PY'
      import json
      import os
      from pathlib import Path
      import shutil
      import stat
      import tempfile

      def object_fields(pairs):
          fields = dict(pairs)
          if len(fields) != len(pairs):
              raise ValueError("duplicate config field")
          return fields

      def identical(left, right):
          # JSON booleans must not compare equal to numbers (False == 0).
          if type(left) is not type(right):
              return False
          if isinstance(left, dict):
              return left.keys() == right.keys() and all(identical(left[key], right[key]) for key in left)
          if isinstance(left, list):
              return len(left) == len(right) and all(identical(a, b) for a, b in zip(left, right))
          return left == right

      pending = None
      try:
          root = Path("/run/farbspiel-orientation-check/orientation-candidates")
          candidate = Path(os.environ["FARBSPIEL_NANOLEAF_ORIENTATION_CONFIG"])
          if not candidate.is_absolute() or candidate.parent != root or root.resolve(strict=True) != root:
              raise ValueError("candidate path")
          directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
          try:
              info = os.fstat(directory)
              if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                  raise ValueError("candidate directory custody")
              descriptor = os.open(candidate.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
              with os.fdopen(descriptor, "rb") as source:
                  info = os.fstat(source.fileno())
                  if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                          or info.st_uid != os.getuid() or info.st_nlink != 1):
                      raise ValueError("candidate file custody")
                  with tempfile.NamedTemporaryFile(dir=os.environ["RUNTIME_DIRECTORY"], delete=False) as staged:
                      pending = Path(staged.name)
                      os.fchmod(staged.fileno(), 0o600)
                      shutil.copyfileobj(source, staged)
                      # Compare the exact staged bytes, never reopen the candidate.
                      staged.seek(0)
                      proposed = json.load(staged, object_pairs_hook=object_fields)
                      with open("${v3OneShotConfigs.farbspiel-nanoleaf-orientation-check}", "rb") as deployed:
                          expected = json.load(deployed, object_pairs_hook=object_fields)
                      canvas, = (row for row in expected["lights"] if row["id"] == "wz-canvas")
                      options = canvas.setdefault("options", {})
                      if options.get("verified_canvas", False) is not False:
                          raise ValueError("candidate has no verification change")
                      options["verified_canvas"] = True
                      if not identical(proposed, expected):
                          raise ValueError("candidate content")
                  os.replace(pending, Path(os.environ["RUNTIME_DIRECTORY"]) / "nanoleaf-orientation-check.json")
                  pending = None
          finally:
              os.close(directory)
      except (OSError, ValueError, TypeError, KeyError, RecursionError):
          if pending is not None:
              pending.unlink(missing_ok=True)
          raise SystemExit("orientation-candidate-refused") from None
      PY
      else
        ${pkgs.coreutils}/bin/install -m 0600 ${v3OneShotConfigs.farbspiel-nanoleaf-orientation-check} "$RUNTIME_DIRECTORY/nanoleaf-orientation-check.json"
      fi
      v3StateDirectory="$(${pkgs.coreutils}/bin/readlink -f "$STATE_DIRECTORY")/v3"
      exec ${producer}/bin/lightycon-nanoleaf-orientation-check \
        --config "$RUNTIME_DIRECTORY/nanoleaf-orientation-check.json" --light wz-canvas \
        --state-directory "$v3StateDirectory" --hold 20
    '';
    serviceConfig = {
      Type = "oneshot";
      User = "farbspiel";
      # Cover the 20-second display, bounded reads/retries and restoration.
      TimeoutStartSec = 480;
      TimeoutStopSec = 480;
      RuntimeDirectory = oneShotRuntimeDirectories.farbspiel-nanoleaf-orientation-check;
      RuntimeDirectoryMode = "0700";
      inherit (config.systemd.services.farbspiel.serviceConfig)
        DynamicUser
        StateDirectory
        StateDirectoryMode
        UMask
        PrivateTmp
        PrivateDevices
        ProtectHome
        ProtectSystem
        ProtectKernelTunables
        ProtectKernelModules
        ProtectKernelLogs
        ProtectControlGroups
        NoNewPrivileges
        LockPersonality
        RestrictRealtime
        RestrictSUIDSGID
        RestrictAddressFamilies
        SystemCallArchitectures
        IPAddressDeny
        IPAddressAllow
        ;
    };
  };

  # OPS-979: manual GET-only membership readout using stored direct authority.
  # Stage the deployed config independently after the producer has stopped.
  # Exclusive output creation requires archiving a previous result before rerun.
  systemd.services.farbspiel-nanoleaf-panel-readout = {
    description = "Canvas private direct panel readout (OPS-979)";
    after = [ "farbspiel.service" ];
    script = ''
      set -eu
      ${pkgs.coreutils}/bin/install -m 0600 ${v3OneShotConfigs.farbspiel-nanoleaf-panel-readout} "$RUNTIME_DIRECTORY/nanoleaf-panel-readout.json"
      v3StateDirectory="$(${pkgs.coreutils}/bin/readlink -f "$STATE_DIRECTORY")/v3"
      if [ ! -e "$v3StateDirectory/canvas-review" ]; then
        ${pkgs.coreutils}/bin/mkdir -m 0700 "$v3StateDirectory/canvas-review"
      fi
      exec ${producer}/bin/lightycon-nanoleaf-panel-readout \
        --config "$RUNTIME_DIRECTORY/nanoleaf-panel-readout.json" --light wz-canvas \
        --state-directory "$v3StateDirectory" \
        --output "$v3StateDirectory/canvas-review/wz-canvas-panels.json"
    '';
    serviceConfig = {
      Type = "oneshot";
      User = "farbspiel";
      TimeoutStartSec = 480;
      TimeoutStopSec = 480;
      RuntimeDirectory = oneShotRuntimeDirectories.farbspiel-nanoleaf-panel-readout;
      RuntimeDirectoryMode = "0700";
      inherit (config.systemd.services.farbspiel.serviceConfig)
        DynamicUser
        StateDirectory
        StateDirectoryMode
        UMask
        PrivateTmp
        PrivateDevices
        ProtectHome
        ProtectSystem
        ProtectKernelTunables
        ProtectKernelModules
        ProtectKernelLogs
        ProtectControlGroups
        NoNewPrivileges
        LockPersonality
        RestrictRealtime
        RestrictSUIDSGID
        RestrictAddressFamilies
        SystemCallArchitectures
        IPAddressDeny
        IPAddressAllow
        ;
    };
  };
}
