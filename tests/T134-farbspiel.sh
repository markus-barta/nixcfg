#!/usr/bin/env bash
# OPS-805/OPS-890: legacy fixtures, explicit v2/v3 variants and production v3 checks.
# Local Python/page/fake tests intentionally retain the v1.1 fixture files;
# they do not prove upstream v2/v3 behaviour. CI evaluates both module variants.
set -euo pipefail

if [ "${BASH_VERSINFO[0]}" -lt 5 ]; then
  printf 'T134 requires bash 5\n' >&2
  exit 2
fi
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mode="${1:-full}"
case "$mode" in
full | --module-only | --local-only) ;;
*)
  printf 'usage: %s [--module-only|--local-only]\n' "$0" >&2
  exit 2
  ;;
esac
if [ "$(uname -s)" = Darwin ] && [ "$mode" != "--local-only" ]; then
  printf 'T134: NixOS evaluation is forbidden on macOS; use --local-only and CI\n' >&2
  exit 2
fi

PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s "${repo}/tests" -p test_farbspiel.py -v
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s "${repo}/tests" -p test_secret_declarations.py -v
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s "${repo}/tests" -p test_farbspiel_vm_support.py -v
PATH="$(dirname "$BASH"):$PATH" python3 -B "${repo}/tests/farbspiel-hue-stream-runbook.py"
PYTHONDONTWRITEBYTECODE=1 python3 - "$repo" <<'PY'
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap

repo = Path(sys.argv[1])
page = repo / "hosts/hsb1/farbspiel-page.html"
if not page.exists():
    if os.environ.get("FARBSPIEL_REQUIRE_PAGE") == "1":
        raise SystemExit("T134: required page is missing")
    print("T134: legacy page fixture checks skipped; fixture is missing")
else:
    class Page(HTMLParser):
        scripts = 0
        images = 0
        title = ""
        in_title = False
        in_head = False
        def handle_starttag(self, tag, attrs):
            self.scripts += tag == "script"
            self.images += tag == "img"
            if tag == "head":
                self.in_head = True
            self.in_title = tag == "title" and self.in_head
            for key, value in attrs:
                assert not (tag == "script" and key == "src"), "external script"
                if key in ("href", "src", "action", "formaction", "poster", "data"):
                    assert not (value and re.match(r"(?i)(?:[a-z][a-z0-9+.-]*:|//)", value)), "external URL"
        def handle_endtag(self, tag):
            if tag == "title":
                self.in_title = False
            if tag == "head":
                self.in_head = False
        def handle_data(self, data):
            if self.in_title:
                self.title += data
    text = page.read_text()
    parser = Page()
    parser.feed(text)
    assert parser.scripts == 1 and parser.images == 0 and parser.title == "Farbspiel"
    assert not re.search(r"(?i)\b(?:https?|wss?|ftp)://|@import\b", text), "external URL"
    assert not re.search(r'''["']\s*//''', text), "protocol-relative URL"
    for url in re.findall(r"(?i)url\(\s*([^)]*?)\s*\)", text):
        value = url.strip("\"' ")
        assert value.startswith("#") or (value.startswith("/") and not value.startswith("//")), "external CSS URL"
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script\b[^>]*>", text, re.S | re.I)
    assert len(scripts) == 1
    assert re.search(r'''\bimport\(\s*["']/scene\.js["']\s*\)''', scripts[0]), "local scene import"
    subprocess.run(["node", "--check"], input=scripts[0], text=True, check=True)
    print("T134: legacy page fixture title, script, syntax and offline resources verified")

config = (repo / "hosts/hsb1/configuration.nix").read_text()
assert "./farbspiel.nix # OPS-805:" in config
assert 'farbspiel = "http://127.0.0.1:8766/";' in config
assert '"farbspiel.service"' in config
assert re.search(r"^\s*8766\s+# Farbspiel", config, re.M)

packaging = (repo / "hosts/hsb1/farbspiel.nix").read_text()
assert 'url = "https://registry.npmjs.org/three/-/three-0.180.0.tgz";' in packaging, "three source pin"
assert 'hash = "sha512-o+qycAMZrh+TsE01GqWUxUIKR1AL0S8pq7zDkYOQw8GqfX8b8VoCKYUoHbhiX5j+7hr8XsuHDVU6+gkQJQKg9w==";' in packaging, "three SRI pin"
command = re.search(r"^\s*(esbuild scene\.js .*?(?:\\\n.*?)*?)$", packaging, re.M)
assert command, "esbuild command"
assert shlex.split(command[1].replace("\\\n", " ")) == [
    "esbuild", "scene.js", "--bundle", "--minify", "--format=esm", "--platform=browser",
    "--target=es2020", "--legal-comments=eof", "--outfile=bundle.js", "--metafile=meta.json",
], "scene build flags"
checker = re.search(r'^\s*python3 \$\{lightycon\}/service/farbspiel-bundle-check\.py$', packaging, re.M)
assert checker, "bundle checker invocation"
copy = re.search(r'^\s*cp bundle\.js "\$out"$', packaging, re.M)
assert copy and copy.start() > checker.end(), "publish scene after bundle check"
assert 'cp ${lightycon}/service/farbspiel-scene.js scene.js' in packaging, "production scene source"
assert 'rev = "dd52865345318893819ae37e29063895ab2862d4";' in packaging, "producer revision"
assert 'hash = "sha256-fINUrgQ7Tsb4+SgvBGR6O2F6XA1yNYoqk37w0EhdzHs=";' in packaging, "producer hash"
assert 'install -Dm444 ${lightycon}/service/farbspiel.py "$out/service/farbspiel.py"' in packaging
assert 'install -m444 ${lightycon}/service/library.py "$out/service/library.py"' in packaging
v3_files = {
    "service/house.py", "service/lights.py", "service/layout_overlay.py",
    "service/v3_runtime.py", "service/library_v3.py", "service/api_v3.py",
    "service/adapters/__init__.py", "service/adapters/base.py",
    "service/adapters/ha_profiles.py", "service/adapters/ha_recovery.py",
    "service/adapters/home_assistant.py", "service/adapters/hue.py",
    "service/adapters/hue_dtls.py", "service/adapters/hue_stream.py",
    "service/adapters/lametric_sky.py", "service/adapters/lametric_sky_ha.py",
    "service/adapters/nanoleaf.py", "service/adapters/pendant.py",
    "service/adapters/wled.py", "service/adapters/wled_io.py",
    "docs/ha-integration-profiles.json",
}
files = re.search(r"v3RuntimeFiles = \[(.*?)\];", packaging, re.S)
assert files and set(re.findall(r'"([^"]+)"', files[1])) == v3_files, "v3 runtime closure"
operator_files = {"service/ha_route_check.py", "scripts/ha-route-check.py",
                  "service/hue_binding_readout.py", "scripts/hue-binding-readout.py",
                  "service/hue_stream_check.py", "scripts/hue-stream-commissioning-check.py",
                  "service/nanoleaf_orientation_check.py", "scripts/nanoleaf-orientation-check.py",
                  "service/nanoleaf_panel_readout.py", "scripts/nanoleaf-panel-readout.py"}
files = re.search(r"operatorFiles = \[(.*?)\];", packaging, re.S)
assert files and set(re.findall(r'"([^"]+)"', files[1])) == operator_files, "standalone operations tool"
assert 'for file in ${lib.escapeShellArgs (v3RuntimeFiles ++ operatorFiles)}; do' in packaging
assert 'install -Dm444 "${lightycon}/$file" "$out/$file"' in packaging
assert 'makeWrapper ${pythonEnv}/bin/python3 "$out/bin/lightycon-ha-route-check"' in packaging
assert '--add-flags "$out/scripts/ha-route-check.py"' in packaging
assert 'assert "service.ha_route_check" not in sys.modules' in packaging, "HA tool stays outside service imports"
assert 'assert "service.hue_binding_readout" not in sys.modules' in packaging, "Hue tool stays outside service imports"
assert 'assert "service.hue_stream_check" not in sys.modules' in packaging, "Hue stream tool stays outside service imports"
assert 'makeWrapper ${pythonEnv}/bin/python3 "$out/bin/lightycon-hue-binding-readout"' in packaging
assert '--add-flags "$out/scripts/hue-binding-readout.py"' in packaging
assert 'assert "service.nanoleaf_orientation_check" not in sys.modules' in packaging, "orientation tool stays outside service imports"
assert 'makeWrapper ${pythonEnv}/bin/python3 "$out/bin/lightycon-nanoleaf-orientation-check"' in packaging
assert '--add-flags "$out/scripts/nanoleaf-orientation-check.py"' in packaging
assert 'assert "service.nanoleaf_panel_readout" not in sys.modules' in packaging, "panel tool stays outside service imports"
assert 'makeWrapper ${pythonEnv}/bin/python3 "$out/bin/lightycon-nanoleaf-panel-readout"' in packaging
assert '--add-flags "$out/scripts/nanoleaf-panel-readout.py"' in packaging
assert 'importlib.import_module(' in packaging and 'reviewed_profile("nanoleaf") is not None' in packaging, "package build checks imports and profile data"
assert 'v3DevicesFile = secretPath "lightycon-v3-devices.json";' in packaging, "private device bindings, staged by content"
for guard in ('set(hue) <= {"mac", "direct_endpoint", "binding"}',
              'HueBinding(binding["area"], tuple(HueElement(**element)',
              'hue_row["options"]["binding"] = binding',
              'json.dumps(without_hue_binding, ensure_ascii=False) == json.dumps(bridge_only_config, ensure_ascii=False)',
              '"HueAdapter"', '"HueBridgeOnlyAdapter"'):
    assert guard in packaging, guard
assert 'assert set(devices) == {"pendant", "wz-hue-area", "wz-canvas", "vr-sky", "ez-wz-wled-column"}' in packaging, "closed private inventory"
canvas_config = re.search(r'row\("wz-canvas", "nanoleaf", (.*?)\n\s*\]\),', packaging, re.S)
assert canvas_config and canvas_config[1].startswith('listed_only=False, route="direct", routes=['), "Canvas defaults to direct"
assert re.findall(r'"route": "(direct|ha)"', canvas_config[1]) == ["direct", "ha"], "Canvas ordered routes retained"
assert "credential_file" not in canvas_config[1].split('{"route": "ha"', 1)[0], "Canvas direct has no staged credential"
for guard in ('isinstance(panels, list) and 1 <= len(panels) <= 256',
              'type(panel) is int and 1 <= panel <= 65535',
              'panels == sorted(set(panels))',
              'set(canvas_config["options"]) == {"panels", "verified_canvas"}',
              'canvas_config["options"]["verified_canvas"] is True',
              'factory._binding(unverified) == canvas_binding',
              '"options" not in canvas_config',
              'canvas_binding == dict(no_panels_binding, panels=canvas.get("panels", []))'):
    assert guard in packaging, "Canvas panel build guard: " + guard
assert 'ieee = devices["pendant"]["ieee"]' in packaging, "required private pendant IEEE map"
assert 'set(devices["pendant"]) == {"ieee"}' in packaging, "closed pendant entry"
assert 'set(ieee) == set(leaves)' in packaging, "exact pendant topic leaf keys"
assert 're.fullmatch(r"0x[0-9a-f]{16}", value)' in packaging, "canonical lowercase IEEE validation"
assert 'len(ieee) == len(set(ieee.values())) == 2' in packaging, "distinct pendant IEEE refs"
assert 'devices=[{"ieee": ieee[topic.rsplit("/", 1)[1]]} for topic in topics]' in packaging, "pendant refs follow topic order"
assert 'pendant_status["devices"] == expected_pendant_devices' in packaging, "real Runtime status preserves pendant refs"
layout_guard = re.search(r'assertions = \[\s*\{\s*assertion =(.*?);\s*message = "farbspiel v3 canonical paths require', packaging, re.S)
assert layout_guard and all(condition in layout_guard[1] for condition in (
    'config.systemd.services.farbspiel.serviceConfig.DynamicUser',
    'config.systemd.services.farbspiel.serviceConfig.StateDirectory == "farbspiel"',
    'config.systemd.services.farbspiel.serviceConfig.RuntimeDirectory == "farbspiel-v3"',
    '(config.systemd.services.farbspiel.serviceConfig.RuntimeDirectoryPreserve or "no") == "no"',
)), "canonical path guard is a module assertion"
assert not re.search(r'v3Config =\s*(?:#[^\n]*\n\s*)*assert ', packaging), "no assert inside v3Config (infinite recursion, gen 480 follow-up)"
assert 'v3_runtime.load_config(environment)' in packaging, "real pinned-parser proof"
assert 'v3_runtime.Runtime(loaded, producer=farbspiel, allowed_hosts=boundary_options["hosts"])' in packaging and 'rt.close()' in packaging, "real pinned Runtime construction proof"
assert not re.search(r'\b(?:rt|runtime)\.start\(', packaging), "proof never starts runtime"
assert 'docs/v3-runtime.example.json' not in packaging, "no production example rows"
assert 'system.build.farbspielV3Config = v3Config;' in packaging, "config artifact"
v3_bindings = re.findall(r"^[ \t]*v3Enabled = (true|false);$", packaging, re.M)
assert len(v3_bindings) == 1, "one production switch"
assert v3_bindings[0] == "true", "production v3 enabled by OPS-958"
assert "LIGHTYCON_HUE_STREAM_COMMISSIONED" not in packaging, "Hue streaming remains uncommissioned"
boundary = re.search(r'^  boundaryEnvironment = \{(.*?)^  \};', packaging, re.M | re.S)
assert boundary, "shared production boundary environment"
boundary_environment = dict(re.findall(r'(FARBSPIEL_[A-Z_]+) = "([^"\n]+)";', boundary[1]))
assert set(boundary_environment) == {"FARBSPIEL_LISTEN_ADDRESSES", "FARBSPIEL_PORT", "FARBSPIEL_ALLOWED_HOSTS", "FARBSPIEL_ALLOWED_NETWORKS"}
environment = re.search(r'^    environment =\s*\{(.*?)^\s*\}\s*//\s*boundaryEnvironment\s*//\s*lib\.optionalAttrs v3Enabled\s*\{\s*FARBSPIEL_V3_ENABLED = "1";\s*\};', packaging, re.M | re.S)
assert environment and not re.search(r"\bFARBSPIEL_V3_ENABLED\s*=", environment[1]), "v3 flag only through the single switch"
assert re.search(r'LoadCredential =\s*\[\s*"mqtt:\$\{config.age.secrets.hsb1-mqtt-client-env.path\}"\s*\]\s*(?:#[^\n]*\n\s*)*\+\+ lib.optionals v3Enabled \[ "hsb1-lightycon-ha-token" \]', packaging), "optional v3 HA credential unchanged"
assert re.search(r'\+\+ lib.optionals \(v3Enabled && config.age.secrets \? hsb1-lightycon-lametric-sky-key\) \[\s*"sky-key:hsb1-lightycon-lametric-sky-key"\s*\];', packaging), "Sky mapping only when v3 and its agenix declaration exist"
assert 'FARBSPIEL_V3_CONFIG_FILE = "/run/farbspiel-v3/runtime.json";' in environment[1]
assert 'LIGHTYCON_LIBSSL = "${lib.getLib pkgs.openssl}/lib/libssl.so.3";' in environment[1]
assert 'LIGHTYCON_LIBCRYPTO = "${lib.getLib pkgs.openssl}/lib/libcrypto.so.3";' in environment[1]
assert '"credential_file": "/run/farbspiel-v3/ha-authority"' in packaging
assert '"/run/farbspiel-v3/ha-token"' not in packaging, "no obsolete HA custody path"
assert '"ha-token:${config.age.secrets.hsb1-lightycon-ha-token.path}"' not in packaging
assert '"mqtt:${config.age.secrets.hsb1-mqtt-client-env.path}"' in packaging
secret = re.search(r"age\.secrets\.hsb1-lightycon-ha-token = \{(.*?)\};", config, re.S)
assert secret and all(item in secret[1] for item in (
    'file = secretPath "hsb1-lightycon-ha-token.age";',
    'path = "/run/credstore/hsb1-lightycon-ha-token";', 'symlink = true;', 'owner = "root";', 'mode = "0400";',
)), "HA agenix declaration"
sky_secret = re.search(r'age\.secrets\.\$\{\s*if builtins.pathExists "\$\{secretsDir\}/hsb1-lightycon-lametric-sky-key.age" then\s*"hsb1-lightycon-lametric-sky-key"\s*else\s*null\s*\}\s*=\s*\{(.*?)\};', config, re.S)
assert sky_secret and 'secretsDir ? throw "OPS-846: secretsDir comes from flake commonArgs; pass a stub when importing this file directly",' in config, "Sky declaration omitted when absent from the pinned input"
assert all(item in sky_secret[1] for item in (
    'file = secretPath "hsb1-lightycon-lametric-sky-key.age";',
    'path = "/run/credstore/hsb1-lightycon-lametric-sky-key";',
    'symlink = true;', 'owner = "root";', 'mode = "0400";',
)), "Sky mirrors HA agenix custody"
assert 'assert not (runtime / "ha-authority").exists() and not (runtime / "sky-key").exists()' in packaging, "offline proof retains absent authority"
assert 'RuntimeDirectory = "farbspiel-v3";' in packaging and 'RuntimeDirectoryMode = "0700";' in packaging
prestart = re.search(r"^    preStart = ''(.*?)^    '';", packaging, re.M | re.S)
assert prestart and 'if [ "\'\'${FARBSPIEL_V3_ENABLED:-}" = "1" ]; then' in prestart[1]
assert 'set -eu' in prestart[1], "mandatory MQTT copy must fail closed"
assert '/bin/install -m 0600 ${v3Config} "$RUNTIME_DIRECTORY/runtime.json"' in prestart[1]
assert '/bin/install -m 0600 "$CREDENTIALS_DIRECTORY/mqtt" "$RUNTIME_DIRECTORY/mqtt"' in prestart[1]
assert 'if [ -f "$CREDENTIALS_DIRECTORY/hsb1-lightycon-ha-token" ]; then' in prestart[1]
assert '/bin/install -m 0600 "$CREDENTIALS_DIRECTORY/hsb1-lightycon-ha-token" "$RUNTIME_DIRECTORY/ha-authority"' in prestart[1]
assert 'if [ -f "$CREDENTIALS_DIRECTORY/sky-key" ]; then' in prestart[1]
assert '/bin/install -m 0600 "$CREDENTIALS_DIRECTORY/sky-key" "$RUNTIME_DIRECTORY/sky-key"' in prestart[1]
main_unit = re.search(r'^  systemd.services.farbspiel = \{(.*?)^  \};', packaging, re.M | re.S)
assert main_unit and not re.search(r"\b(?:ExecStartPre|PermissionsStartOnly|User)\s*=", main_unit[1]), "use the service's default unprivileged preStart"
main_preserve = re.findall(r'\bRuntimeDirectoryPreserve\s*=\s*"([^"]*)";', main_unit[1])
assert main_preserve in ([], ["no"]), "Farbspiel retains runtime cleanup on stop"
assert '/run/farbspiel-v3' not in prestart[1], "one systemd runtime directory for staged files"
assert 'bin/readlink -f "$FARBSPIEL_STATE_DIRECTORY")/v3"' in packaging, "canonical separate v3 state"
assert 'if [ ! -e "$v3StateDirectory/settings.json" ] && [ -f "$FARBSPIEL_STATE_DIRECTORY/settings.json" ]; then' in prestart[1]
assert 'install -m 0600 "$FARBSPIEL_STATE_DIRECTORY/settings.json" "$v3StateDirectory/settings.json"' in prestart[1]
assert 'if [ ! -e "$v3StateDirectory/pendant-recovery" ]; then' in prestart[1]
assert '/bin/mkdir -m 0700 "$v3StateDirectory/pendant-recovery"' in prestart[1]
assert 'if [ ! -e "$v3StateDirectory/hue-recovery" ]; then' in prestart[1]
assert '/bin/mkdir -m 0700 "$v3StateDirectory/hue-recovery"' in prestart[1]
assert 'if [ ! -e "$v3StateDirectory/pendant-recovery/recovery.json" ]; then' in prestart[1]
assert "( umask 077; set -C; printf '{}' > \"$v3StateDirectory/pendant-recovery/recovery.json\" )" in prestart[1]

# Exercise the actual shell branches with synthetic files and a Python probe;
# never start the producer, read real credentials or open a network connection.
launcher = re.search(r'launcher = pkgs.writeShellScript "farbspiel-start" \'\'(.*?)^  \'\';', packaging, re.M | re.S)
assert launcher, "conditional launcher"
readout = re.search(r'^  systemd.services.farbspiel-hue-binding-readout = \{(.*?)^  \};', packaging, re.M | re.S)
assert readout, "declared manual Hue readout"
readout_script = re.search(r"^    script = ''(.*?)^    '';", readout[1], re.M | re.S)
assert readout_script and 'set -eu' in readout_script[1]
assert 'Type = "oneshot";' in readout[1] and 'User = "farbspiel";' in readout[1]
assert 'TimeoutStopSec = 480;' in readout[1]
assert 'RuntimeDirectory = oneShotRuntimeDirectories.farbspiel-hue-binding-readout;' in readout[1]
assert 'RuntimeDirectoryMode = "0700";' in readout[1]
assert 'RuntimeDirectoryPreserve' not in readout[1], "one-shot runtime must be real and removed on stop"
assert 'install -m 0600 ${v3OneShotConfigs.farbspiel-hue-binding-readout} "$RUNTIME_DIRECTORY/hue-readout.json"' in readout_script[1]
assert not re.search(r'\b(?:wantedBy|requiredBy|wants|requires|conflicts|LoadCredential|Restart|RemainAfterExit)\s*=', readout[1]), "manual only, no authority provisioning or automatic producer changes"
assert 'systemd.timers.farbspiel-hue-binding-readout' not in packaging
inherited = re.search(r'inherit \(config.systemd.services.farbspiel.serviceConfig\)(.*?);', readout[1], re.S)
assert inherited and set(inherited[1].split()) == {
    "DynamicUser", "StateDirectory", "StateDirectoryMode", "UMask",
    "PrivateTmp", "PrivateDevices", "ProtectHome", "ProtectSystem", "ProtectKernelTunables", "ProtectKernelModules",
    "ProtectKernelLogs", "ProtectControlGroups", "NoNewPrivileges", "LockPersonality", "RestrictRealtime",
    "RestrictSUIDSGID", "RestrictAddressFamilies", "SystemCallArchitectures", "IPAddressDeny", "IPAddressAllow",
}, "same service sandbox and state custody"
ha_check = re.search(r'^  systemd.services.farbspiel-ha-route-check = \{(.*?)^  \};', packaging, re.M | re.S)
assert ha_check, "declared manual HA route check"
ha_script = re.search(r"^    script = ''(.*?)^    '';", ha_check[1], re.M | re.S)
assert ha_script and 'set -eu' in ha_script[1]
assert 'after = [ "farbspiel.service" ];' in ha_check[1]
for setting in ('Type = "oneshot";', 'User = "farbspiel";', 'RuntimeDirectory = oneShotRuntimeDirectories.farbspiel-ha-route-check;',
                'RuntimeDirectoryMode = "0700";',
                'LoadCredential = [ "hsb1-lightycon-ha-token" ];',
                'TimeoutStartSec = 480;', 'TimeoutStopSec = 480;'):
    assert setting in ha_check[1], setting
assert not re.search(r'\b(?:wantedBy|requiredBy|wants|requires|conflicts|Restart|RemainAfterExit)\s*=', ha_check[1]), "manual only; no automatic producer changes"
assert 'systemd.timers.farbspiel-ha-route-check' not in packaging
ha_inherited = re.search(r'inherit \(config.systemd.services.farbspiel.serviceConfig\)(.*?);', ha_check[1], re.S)
assert ha_inherited and ha_inherited[1].split() == inherited[1].split(), "exact readout sandbox/state inheritance"
assert 'RuntimeDirectoryPreserve' not in ha_check[1]
assert 'install -m 0600 ${v3OneShotConfigs.farbspiel-ha-route-check} "$RUNTIME_DIRECTORY/ha-route-check.json"' in ha_script[1]
assert 'install -m 0600 "$CREDENTIALS_DIRECTORY/hsb1-lightycon-ha-token" "$RUNTIME_DIRECTORY/ha-authority"' in ha_script[1]
assert not re.search(r'\bif\b|\bsource\b|\bcat\b|\bsystemctl\b', ha_script[1]), "fresh mandatory credential staging; no producer changes"
assert '--config "$RUNTIME_DIRECTORY/ha-route-check.json" --light wz-canvas' in ha_script[1]
assert '--state-directory "$v3StateDirectory" --hold 3' in ha_script[1]
stream_check = re.search(r'^  systemd.services.farbspiel-hue-stream-check = \{(.*?)^  \};', packaging, re.M | re.S)
assert stream_check, "declared manual Hue stream check"
stream_script = re.search(r"^    script = ''(.*?)^    '';", stream_check[1], re.M | re.S)
for setting in ('Type = "oneshot";', 'User = "farbspiel";', 'TimeoutStartSec = 1800;',
                'TimeoutStopSec = 480;', 'RuntimeDirectoryMode = "0700";',
                'RuntimeDirectory = oneShotRuntimeDirectories.farbspiel-hue-stream-check;'):
    assert setting in stream_check[1], setting
assert 'after = [ "farbspiel.service" ];' in stream_check[1]
assert not re.search(r'\b(?:wantedBy|requiredBy|wants|requires|conflicts|Restart|RemainAfterExit|LoadCredential|RuntimeDirectoryPreserve|environment)\s*=', stream_check[1])
assert 'systemd.timers.farbspiel-hue-stream-check' not in packaging
stream_inherited = re.search(r'inherit \(config.systemd.services.farbspiel.serviceConfig\)(.*?);', stream_check[1], re.S)
assert stream_inherited and stream_inherited[1].split() == inherited[1].split()
assert 'makeWrapper ${pythonEnv}/bin/python3 "$out/bin/lightycon-hue-stream-check"' in packaging
wrapper = re.search(r'makeWrapper .*?"\$out/bin/lightycon-hue-stream-check"(.*?)\n        makeWrapper', packaging, re.S)[1]
for fragment in ('--add-flags "$out/scripts/hue-stream-commissioning-check.py"',
                 '--set LIGHTYCON_LIBSSL "${lib.getLib pkgs.openssl}/lib/libssl.so.3"',
                 '--set LIGHTYCON_LIBCRYPTO "${lib.getLib pkgs.openssl}/lib/libcrypto.so.3"'):
    assert fragment in wrapper
subprocess.run([sys.executable, str(repo / "tests/farbspiel-hue-stream-check.py"), "--wrapper"], check=True)
orientation_check = re.search(r'^  systemd.services.farbspiel-nanoleaf-orientation-check = \{(.*?)^  \};', packaging, re.M | re.S)
assert orientation_check, "declared manual direct orientation check"
orientation_script = re.search(r"^    script = ''(.*?)^    '';", orientation_check[1], re.M | re.S)
assert orientation_script and 'set -eu' in orientation_script[1]
assert 'after = [ "farbspiel.service" ];' in orientation_check[1]
for setting in ('Type = "oneshot";', 'User = "farbspiel";', 'RuntimeDirectory = oneShotRuntimeDirectories.farbspiel-nanoleaf-orientation-check;',
                'RuntimeDirectoryMode = "0700";',
                'TimeoutStartSec = 480;', 'TimeoutStopSec = 480;'):
    assert setting in orientation_check[1], setting
assert not re.search(r'\b(?:wantedBy|requiredBy|wants|requires|conflicts|Restart|RemainAfterExit|LoadCredential)\s*=', orientation_check[1])
assert 'systemd.timers.farbspiel-nanoleaf-orientation-check' not in packaging
orientation_inherited = re.search(r'inherit \(config.systemd.services.farbspiel.serviceConfig\)(.*?);', orientation_check[1], re.S)
assert orientation_inherited and orientation_inherited[1].split() == ha_inherited[1].split()
assert 'RuntimeDirectoryPreserve' not in orientation_check[1]
assert 'install -m 0600 ${v3OneShotConfigs.farbspiel-nanoleaf-orientation-check} "$RUNTIME_DIRECTORY/nanoleaf-orientation-check.json"' in orientation_script[1]
assert 'FARBSPIEL_NANOLEAF_ORIENTATION_CONFIG+x' in orientation_script[1], "explicit empty override must refuse"
for guard in ('Path("/run/farbspiel-orientation-check/orientation-candidates")', 'candidate.is_absolute()',
              'candidate.parent != root', 'root.resolve(strict=True) != root',
              'os.O_NOFOLLOW | os.O_NONBLOCK', 'stat.S_ISREG(info.st_mode)',
              'stat.S_IMODE(info.st_mode) != 0o600', 'info.st_uid != os.getuid()',
              'info.st_nlink != 1', 'orientation-candidate-refused'):
    assert guard in orientation_script[1], guard
assert '--config "$RUNTIME_DIRECTORY/nanoleaf-orientation-check.json" --light wz-canvas' in orientation_script[1]
assert '--state-directory "$v3StateDirectory" --hold 20' in orientation_script[1]
assert not re.search(r'CREDENTIALS_DIRECTORY|ha-authority|\bsystemctl\b', orientation_script[1]), "stored direct authority only"
panel_readout = re.search(r'^  systemd.services.farbspiel-nanoleaf-panel-readout = \{(.*?)^  \};', packaging, re.M | re.S)
assert panel_readout, "declared manual panel readout"
panel_script = re.search(r"^    script = ''(.*?)^    '';", panel_readout[1], re.M | re.S)
assert panel_script and 'set -eu' in panel_script[1]
assert 'after = [ "farbspiel.service" ];' in panel_readout[1]
for setting in ('Type = "oneshot";', 'User = "farbspiel";',
                'RuntimeDirectory = oneShotRuntimeDirectories.farbspiel-nanoleaf-panel-readout;',
                'RuntimeDirectoryMode = "0700";',
                'TimeoutStartSec = 480;', 'TimeoutStopSec = 480;'):
    assert setting in panel_readout[1], setting
assert not re.search(r'\b(?:wantedBy|requiredBy|wants|requires|conflicts|Restart|RemainAfterExit|LoadCredential)\s*=', panel_readout[1])
assert 'systemd.timers.farbspiel-nanoleaf-panel-readout' not in packaging
panel_inherited = re.search(r'inherit \(config.systemd.services.farbspiel.serviceConfig\)(.*?);', panel_readout[1], re.S)
assert panel_inherited and panel_inherited[1].split() == orientation_inherited[1].split()
assert 'RuntimeDirectoryPreserve' not in panel_readout[1]
assert 'install -m 0600 ${v3OneShotConfigs.farbspiel-nanoleaf-panel-readout} "$RUNTIME_DIRECTORY/nanoleaf-panel-readout.json"' in panel_script[1]
assert 'if [ ! -e "$v3StateDirectory/canvas-review" ]; then' in panel_script[1]
assert '/bin/mkdir -m 0700 "$v3StateDirectory/canvas-review"' in panel_script[1]
assert '--config "$RUNTIME_DIRECTORY/nanoleaf-panel-readout.json" --light wz-canvas' in panel_script[1]
assert '--state-directory "$v3StateDirectory"' in panel_script[1]
assert '--output "$v3StateDirectory/canvas-review/wz-canvas-panels.json"' in panel_script[1]
assert not re.search(r'CREDENTIALS_DIRECTORY|ha-authority|FARBSPIEL_NANOLEAF_ORIENTATION_CONFIG|\bsystemctl\b', panel_script[1])
oneshot_builder = re.search(r"python3 - \$\{v3Config\} .*? <<'PY'\n(.*?)^[ \t]+PY$", packaging, re.M | re.S)
assert oneshot_builder, "immutable one-shot variant derives from producer output, without IFD"
assert 'system.build.farbspielOneShotConfigs = v3OneShotConfigs;' in packaging
assert 'v3OneShotConfigs = lib.mapAttrs (_: mkV3OneShotConfig) oneShotRuntimeDirectories;' in packaging
runtime_directories = {
    "farbspiel-ha-route-check": "farbspiel-ha-route-check",
    "farbspiel-nanoleaf-orientation-check": "farbspiel-orientation-check",
    "farbspiel-hue-binding-readout": "farbspiel-hue-readout",
    "farbspiel-hue-stream-check": "farbspiel-hue-stream-check",
    "farbspiel-nanoleaf-panel-readout": "farbspiel-panel-readout",
}
assert len(set(runtime_directories.values())) == 5 and "farbspiel-v3" not in runtime_directories.values()
for name, runtime in runtime_directories.items():
    assert f'{name} = "{runtime}";' in packaging

def generate_oneshot_config(original, destination, runtime):
    subprocess.run([sys.executable, "-O", "-", str(original), str(destination), runtime],
                   input=textwrap.dedent(oneshot_builder[1]), text=True, check=True)

with tempfile.TemporaryDirectory(prefix="farbspiel-oneshot-config-") as temporary:
    root = Path(temporary)
    original, variant = root / "producer.json", root / "oneshot.json"
    source_config = {"lights": [{"credential_file": "/run/farbspiel-v3/mqtt",
        "routes": [{"credential_file": "/run/farbspiel-v3/ha-authority"}],
        "options": {"state": "/var/lib/private/farbspiel/v3/recovery.json",
                    "unchanged": "prefix/run/other/keep", "enabled": False}}]}
    for runtime in runtime_directories.values():
        original.write_text(json.dumps(source_config))
        generate_oneshot_config(original, variant, runtime)
        expected = json.loads(original.read_text())
        expected["lights"][0]["credential_file"] = f"/run/{runtime}/mqtt"
        expected["lights"][0]["routes"][0]["credential_file"] = f"/run/{runtime}/ha-authority"
        assert json.loads(variant.read_text()) == expected
        assert "/run/farbspiel-v3" not in variant.read_text()
    # Reject leftovers anywhere, including dict keys and a bare/mid-string root.
    for invalid in ({"path": "/run/farbspiel-v3"},
                    {"path": "prefix/run/farbspiel-v3/keep"},
                    {"/run/farbspiel-v3/key": "unchanged"}):
        original.write_text(json.dumps(invalid))
        refused = subprocess.run([sys.executable, "-O", "-", str(original), str(root / "rejected.json"),
                                  "farbspiel-ha-route-check"],
                                 input=textwrap.dedent(oneshot_builder[1]), text=True, capture_output=True)
        assert refused.returncode != 0 and not (root / "rejected.json").exists()
        assert refused.stderr.strip() == "one-shot config retains a producer runtime reference"
    assert "assert " not in textwrap.dedent(oneshot_builder[1]), "proof must survive python -O"

with tempfile.TemporaryDirectory(prefix="farbspiel-wiring-") as temporary:
    scratch = Path(temporary).resolve()
    state = scratch / "var/lib/private/farbspiel"
    staging = scratch / "run/farbspiel-v3"
    credentials = scratch / "run/credentials/farbspiel.service"
    for directory in (state, staging, credentials):
        directory.mkdir(mode=0o700, parents=True)
    def unchanged_metadata(path):
        metadata = path.stat()
        # Reads may update atime; they must not alter content or custody.
        return tuple(getattr(metadata, name) for name in (
            "st_dev", "st_ino", "st_mode", "st_uid", "st_gid", "st_size",
            "st_nlink", "st_mtime_ns", "st_ctime_ns"))
    legacy = state / "settings.json"
    legacy.write_bytes(b'{"storage_version": 2, "synthetic": "v2 favourites and scenes"}\n')
    legacy.chmod(0o600)
    legacy_bytes, legacy_metadata = legacy.read_bytes(), unchanged_metadata(legacy)
    alias = scratch / "var/lib/farbspiel"
    alias.symlink_to(state, target_is_directory=True)
    generated = scratch / "config.json"
    generated.write_text('{"lights": [], "runtime_reference": "/run/farbspiel-v3/ha-authority"}\n')
    variants = {name: scratch / (runtime + ".json") for name, runtime in runtime_directories.items()}
    for name, runtime in runtime_directories.items():
        generate_oneshot_config(generated, variants[name], runtime)
    assert len({path.read_bytes() for path in variants.values()} | {generated.read_bytes()}) == 6
    result = scratch / "result.json"
    probe = scratch / "probe.py"
    probe.write_text('import json, os\nfrom pathlib import Path\n'
                     'Path(os.environ["FARBSPIEL_TEST_RESULT"]).write_text(json.dumps(os.environ.get("STATE_DIRECTORY")))\n')
    def render(script):
        script = textwrap.dedent(script).replace("''${", "${")
        script = re.sub(r"\$\{pkgs.coreutils\}/bin/(install|mkdir|readlink)",
                        lambda match: shlex.quote(shutil.which(match[1])), script)
        for name, path in variants.items():
            script = script.replace("${v3OneShotConfigs." + name + "}", shlex.quote(str(path)))
        return (script.replace("${v3Config}", shlex.quote(str(generated)))
                .replace("${pythonEnv}/bin/python3", shlex.quote(sys.executable))
                .replace("${producer}/service/farbspiel.py", shlex.quote(str(probe))))
    process_environment = dict(os.environ, FARBSPIEL_STATE_DIRECTORY=str(alias),
                               STATE_DIRECTORY=str(alias), CREDENTIALS_DIRECTORY=str(credentials),
                               RUNTIME_DIRECTORY=str(staging),
                               FARBSPIEL_TEST_RESULT=str(result))
    process_environment.pop("FARBSPIEL_V3_ENABLED", None)
    def run_start(environment):
        for script in (prestart[1], launcher[1]):
            subprocess.run(["bash", "-eu", "-c", render(script)], env=environment, check=True)
    def private_file(path):
        metadata = path.lstat()
        assert stat.S_ISREG(metadata.st_mode) and stat.S_IMODE(metadata.st_mode) == 0o600
        assert metadata.st_uid == os.getuid() and metadata.st_nlink == 1
    def private_directory(path):
        metadata = path.lstat()
        assert stat.S_ISDIR(metadata.st_mode) and stat.S_IMODE(metadata.st_mode) == 0o700
        assert metadata.st_uid == os.getuid()
    for flag in (None, "0", "1"):
        if flag is not None:
            process_environment["FARBSPIEL_V3_ENABLED"] = flag
        if flag == "1":
            refused = subprocess.run(["bash", "-c", render(prestart[1])], env=process_environment,
                                     capture_output=True, text=True)
            assert refused.returncode != 0, "enabled startup must refuse missing MQTT"
            assert list(staging.iterdir()) == [] and not (state / "v3").exists()
            (credentials / "mqtt").write_text("MQTT_HOST=127.0.0.1\nMQTT_USER=synthetic\nMQTT_PASS=synthetic\n")
            (credentials / "mqtt").chmod(0o400)
        run_start(process_environment)
        if flag != "1":
            assert list(staging.iterdir()) == [] and not (state / "v3").exists(), "off must not stage files or touch v3 state"
            assert json.loads(result.read_text()) == str(alias), "off preserves systemd's v2 environment"
        else:
            assert json.loads(result.read_text()) == str(state / "v3"), "v3 state is separate and canonical"
            assert (state / "v3").stat().st_mode & 0o777 == 0o700
            snapshot = state / "v3/settings.json"
            recovery = state / "v3/pendant-recovery/recovery.json"
            hue_recovery = state / "v3/hue-recovery"
            assert set((state / "v3").iterdir()) == {snapshot, recovery.parent, hue_recovery}
            private_directory(hue_recovery)
            assert list(hue_recovery.iterdir()) == []
            hue_recovery_metadata = unchanged_metadata(hue_recovery)
            assert list(recovery.parent.iterdir()) == [recovery]
            private_directory(recovery.parent)
            recovery_directory_metadata = unchanged_metadata(recovery.parent)
            assert recovery.read_bytes() == b"{}", "commission recovery exactly once with the empty object"
            assert recovery.stat().st_size == 2, "empty recovery is the non-empty JSON object, never zero bytes"
            private_file(recovery)
            assert snapshot.read_bytes() == legacy_bytes, "seed the exact v2 bytes when absent"
            metadata = snapshot.stat()
            assert metadata.st_mode & 0o777 == 0o600
            assert metadata.st_uid == os.getuid() and metadata.st_nlink == 1
            assert snapshot.stat().st_ino != legacy.stat().st_ino, "copy, never link the v2 source"
            assert (staging / "runtime.json").read_bytes() == generated.read_bytes()
            assert (staging / "mqtt").read_bytes() == (credentials / "mqtt").read_bytes()
            assert (staging / "mqtt").stat().st_ino != (credentials / "mqtt").stat().st_ino
            assert not (staging / "ha-authority").exists() and not (staging / "sky-key").exists()
            for name in ("runtime.json", "mqtt"):
                private_file(staging / name)
            assert staging.stat().st_mode & 0o777 == 0o700 and staging.stat().st_uid == os.getuid()
            assert (credentials / "mqtt").stat().st_mode & 0o777 == 0o400
            snapshot.write_bytes(b'{"storage_version": 3, "synthetic": "new v3 scene"}\n')
            saved_bytes, saved_metadata = snapshot.read_bytes(), unchanged_metadata(snapshot)
            # With an untouched empty journal, restart must not even replace its inode.
            recovery_metadata = unchanged_metadata(recovery)
            subprocess.run(["bash", "-eu", "-c", render(prestart[1])], env=process_environment, check=True)
            assert recovery.read_bytes() == b"{}" and unchanged_metadata(recovery) == recovery_metadata
            assert unchanged_metadata(recovery.parent) == recovery_directory_metadata, "restart never replaces or changes the recovery directory"
            assert unchanged_metadata(hue_recovery) == hue_recovery_metadata, "restart preserves the Hue recovery directory"
            assert snapshot.read_bytes() == saved_bytes and unchanged_metadata(snapshot) == saved_metadata, "restart never overwrites existing v3 settings"
            candidate = hue_recovery / "binding-candidates.json"
            candidate.write_bytes(b'{"bindings": []}')
            candidate.chmod(0o600)
            candidate_metadata = unchanged_metadata(candidate)
            hue_recovery_metadata = unchanged_metadata(hue_recovery)
            recovery.write_bytes(b'{"synthetic": "uncertain pendant command"}')
            recovery_bytes, recovery_metadata = recovery.read_bytes(), unchanged_metadata(recovery)
            # Model systemd removing/recreating the runtime dir on each restart;
            # exercise absent, HA-only, Sky-only and both optional authorities.
            for have_ha, have_sky in ((False, False), (True, False), (False, True), (True, True)):
                label = str(int(have_ha)) + str(int(have_sky))
                restarted_runtime, restarted_credentials = (scratch / (name + label) for name in ("runtime-", "credentials-"))
                restarted_runtime.mkdir(mode=0o700)
                restarted_credentials.mkdir(mode=0o700)
                shutil.copyfile(credentials / "mqtt", restarted_credentials / "mqtt")
                (restarted_credentials / "mqtt").chmod(0o400)
                for present, name in ((have_ha, "hsb1-lightycon-ha-token"), (have_sky, "sky-key")):
                    if present:
                        (restarted_credentials / name).write_bytes(b"synthetic-test-authority\n")
                        (restarted_credentials / name).chmod(0o400)
                restarted_environment = dict(process_environment, RUNTIME_DIRECTORY=str(restarted_runtime),
                                             CREDENTIALS_DIRECTORY=str(restarted_credentials))
                run_start(restarted_environment)
                for present, name, target in ((True, "mqtt", "mqtt"),
                                               (have_ha, "hsb1-lightycon-ha-token", "ha-authority"),
                                               (have_sky, "sky-key", "sky-key")):
                    copied = restarted_runtime / target
                    assert copied.exists() == present
                    if present:
                        private_file(copied)
                        assert copied.read_bytes() == (restarted_credentials / name).read_bytes()
                        assert copied.stat().st_ino != (restarted_credentials / name).stat().st_ino
                        assert (restarted_credentials / name).stat().st_mode & 0o777 == 0o400
                assert recovery.read_bytes() == recovery_bytes and unchanged_metadata(recovery) == recovery_metadata, "restart preserves uncertain-command journal"
                assert unchanged_metadata(recovery.parent) == recovery_directory_metadata
                private_directory(recovery.parent)
                assert unchanged_metadata(hue_recovery) == hue_recovery_metadata
                assert candidate.read_bytes() == b'{"bindings": []}' and unchanged_metadata(candidate) == candidate_metadata
                private_directory(hue_recovery)
                private_file(candidate)
                private_file(recovery)
                assert snapshot.read_bytes() == saved_bytes and unchanged_metadata(snapshot) == saved_metadata
            process_environment.pop("FARBSPIEL_V3_ENABLED")
            subprocess.run(["bash", "-eu", "-c", render(prestart[1])], env=process_environment, check=True)
            assert snapshot.read_bytes() == saved_bytes and unchanged_metadata(snapshot) == saved_metadata, "off never touches existing v3 settings"
            assert recovery.read_bytes() == recovery_bytes and unchanged_metadata(recovery) == recovery_metadata
            assert unchanged_metadata(recovery.parent) == recovery_directory_metadata
        assert legacy.read_bytes() == legacy_bytes and unchanged_metadata(legacy) == legacy_metadata, "v2 source stays untouched"
    empty_state = scratch / "empty-state"
    empty_state.mkdir(mode=0o700)
    empty_environment = dict(process_environment, FARBSPIEL_STATE_DIRECTORY=str(empty_state),
                             STATE_DIRECTORY=str(empty_state), FARBSPIEL_V3_ENABLED="1")
    for script in (prestart[1], launcher[1]):
        subprocess.run(["bash", "-eu", "-c", render(script)], env=empty_environment, check=True)
    recovery = empty_state / "v3/pendant-recovery/recovery.json"
    hue_recovery = empty_state / "v3/hue-recovery"
    assert set((empty_state / "v3").iterdir()) == {recovery.parent, hue_recovery}, "only recovery directories are commissioned without v2 state"
    private_directory(hue_recovery)
    assert list(hue_recovery.iterdir()) == []
    assert list(recovery.parent.iterdir()) == [recovery]
    private_directory(recovery.parent)
    assert recovery.read_bytes() == b"{}"
    private_file(recovery)
    # Execute the declared one-shot wiring after a synthetic stop discarded
    # runtime copies. A probe records argv only; the upstream tool is tested below.
    readout_runtime = scratch / "readout-runtime"
    readout_runtime.mkdir(mode=0o700)
    readout_probe = scratch / "readout-probe"
    readout_probe.write_text('#!' + sys.executable + '\nimport json, sys\nfrom pathlib import Path\n'
                             'Path(sys.argv[1]).write_text(json.dumps(sys.argv[2:]))\n')
    readout_probe.chmod(0o700)
    one_shot = render(readout_script[1]).replace('${producer}/bin/lightycon-hue-binding-readout',
                   shlex.quote(str(readout_probe)) + ' ' + shlex.quote(str(result)))
    subprocess.run(["bash", "-eu", "-c", one_shot], check=True,
                   env=dict(process_environment, STATE_DIRECTORY=str(alias), RUNTIME_DIRECTORY=str(readout_runtime)))
    assert json.loads(result.read_text()) == ["--config", str(readout_runtime / "hue-readout.json"),
        "--light", "wz-hue-area", "--state-directory", str(state / "v3"),
        "--output", str(state / "v3/hue-recovery/binding-candidates.json")]
    private_file(readout_runtime / "hue-readout.json")
    assert (readout_runtime / "hue-readout.json").read_bytes() == variants["farbspiel-hue-binding-readout"].read_bytes(), "stage the exact per-unit variant"
    assert list(readout_runtime.iterdir()) == [readout_runtime / "hue-readout.json"], "readout stages config only"
    assert unchanged_metadata(candidate) == candidate_metadata, "staging never overwrites candidates"
    # Exact argv and fresh custody after a synthetic stop; only HA is supplied.
    ha_runtime, ha_credentials = (scratch / name for name in ("ha-runtime", "ha-credentials"))
    for directory in (ha_runtime, ha_credentials):
        directory.mkdir(mode=0o700)
    ha_environment = dict(process_environment, STATE_DIRECTORY=str(alias),
                          RUNTIME_DIRECTORY=str(ha_runtime), CREDENTIALS_DIRECTORY=str(ha_credentials))
    ha_command = render(ha_script[1]).replace('${producer}/bin/lightycon-ha-route-check',
                   shlex.quote(str(readout_probe)) + ' ' + shlex.quote(str(result)))
    # A missing credstore lookup must fail even with stale authority on disk.
    stale = ha_runtime / "ha-authority"
    stale.write_bytes(b"synthetic-stale-authority")
    stale.chmod(0o600)
    result.unlink()
    refused = subprocess.run(["bash", "-eu", "-c", ha_command], env=ha_environment,
                             capture_output=True, text=True)
    assert refused.returncode != 0 and not result.exists(), "missing HA credential never invokes the checker"
    authority = ha_credentials / "hsb1-lightycon-ha-token"
    authority.write_bytes(b"synthetic-ha-route-authority")
    authority.chmod(0o400)
    subprocess.run(["bash", "-eu", "-c", ha_command], env=ha_environment, check=True)
    assert json.loads(result.read_text()) == ["--config", str(ha_runtime / "ha-route-check.json"),
        "--light", "wz-canvas", "--state-directory", str(state / "v3"), "--hold", "3"]
    assert {path.name for path in ha_runtime.iterdir()} == {"ha-route-check.json", "ha-authority"}
    for path in ha_runtime.iterdir():
        private_file(path)
    assert (ha_runtime / "ha-route-check.json").read_bytes() == variants["farbspiel-ha-route-check"].read_bytes(), "stage the exact per-unit variant"
    assert stale.read_bytes() == authority.read_bytes() and stale.stat().st_ino != authority.stat().st_ino
    assert unchanged_metadata(candidate) == candidate_metadata
    orientation_runtime = scratch / "orientation-runtime"
    orientation_runtime.mkdir(mode=0o700)
    orientation_command = render(orientation_script[1]).replace('${producer}/bin/lightycon-nanoleaf-orientation-check',
                   shlex.quote(str(readout_probe)) + ' ' + shlex.quote(str(result)))
    subprocess.run(["bash", "-eu", "-c", orientation_command], check=True,
                   env=dict(process_environment, STATE_DIRECTORY=str(alias), RUNTIME_DIRECTORY=str(orientation_runtime)))
    assert json.loads(result.read_text()) == ["--config", str(orientation_runtime / "nanoleaf-orientation-check.json"),
        "--light", "wz-canvas", "--state-directory", str(state / "v3"), "--hold", "20"]
    assert list(orientation_runtime.iterdir()) == [orientation_runtime / "nanoleaf-orientation-check.json"]
    private_file(orientation_runtime / "nanoleaf-orientation-check.json")
    assert (orientation_runtime / "nanoleaf-orientation-check.json").read_bytes() == variants["farbspiel-nanoleaf-orientation-check"].read_bytes(), "stage the exact per-unit variant"
    assert unchanged_metadata(candidate) == candidate_metadata
    panel_runtime = scratch / "run/farbspiel-panel-readout"
    panel_runtime.mkdir(mode=0o700)
    producer_runtime_before = unchanged_metadata(staging), {
        path.name: (path.read_bytes(), unchanged_metadata(path)) for path in staging.iterdir()}
    panel_command = render(panel_script[1]).replace('${producer}/bin/lightycon-nanoleaf-panel-readout',
                   shlex.quote(str(readout_probe)) + ' ' + shlex.quote(str(result)))
    subprocess.run(["bash", "-eu", "-c", panel_command], check=True,
                   env=dict(process_environment, STATE_DIRECTORY=str(alias), RUNTIME_DIRECTORY=str(panel_runtime)))
    assert json.loads(result.read_text()) == ["--config", str(panel_runtime / "nanoleaf-panel-readout.json"),
        "--light", "wz-canvas", "--state-directory", str(state / "v3"),
        "--output", str(state / "v3/canvas-review/wz-canvas-panels.json")]
    assert list(panel_runtime.iterdir()) == [panel_runtime / "nanoleaf-panel-readout.json"]
    private_file(panel_runtime / "nanoleaf-panel-readout.json")
    private_directory(state / "v3/canvas-review")
    assert (panel_runtime / "nanoleaf-panel-readout.json").read_bytes() == variants["farbspiel-nanoleaf-panel-readout"].read_bytes(), "stage the exact per-unit variant"
    assert producer_runtime_before == (unchanged_metadata(staging), {
        path.name: (path.read_bytes(), unchanged_metadata(path)) for path in staging.iterdir()})
print("T134: direct orientation check inherits HA-check sandbox/state, stages only fresh 0600 config and fixes exact argv")
print("T134: panel readout stages its exact private per-unit variant and argv without touching producer runtime")
print("T134: manual Hue readout stages private config in its own disposable runtime directory and inherits the service sandbox/state custody")
print("T134: manual Canvas HA checker inherits readout custody/sandbox, stages fresh 0600 config/authority, refuses missing credentials and fixes exact argv")
print("T134: v2 preserved; MQTT required, HA/Sky optional, private copies verified; recovery and settings seeded once and preserved across restarts")

# Run the actual config derivation's Python with the actual scoped-CI fixture.
# The Linux producer build always runs this proof as a config dependency.
source = os.environ.get("FARBSPIEL_TEST_LIGHTYCON_SOURCE")
if source:
    source = Path(source).resolve()
    # Prove the new row before packaging: an old pin must fail on Hue support,
    # independently of whether that source also lacks the new operator script.
    build = re.search(r"python3 - \$\{lightycon\} .*? <<'PY'\n(.*?)^[ \t]+PY$", packaging, re.M | re.S)
    fixture_text = (repo / "tests/farbspiel-eval.nix").read_text()
    fixture = re.search(r"python3 - \$\{source\}/docs/v3-runtime.example.json .*? <<'PY'\n(.*?)^[ \t]+PY$", fixture_text, re.M | re.S)
    assert build and fixture, "production generator and CI fixture"
    with tempfile.TemporaryDirectory(prefix="farbspiel-parser-") as temporary:
        scratch = Path(temporary).resolve()
        bindings, generated = scratch / "devices.json", scratch / "generated.json"
        fixture_script = textwrap.dedent(fixture[1]).replace(
            "${builtins.toJSON (builtins.toJSON canvasPanels)}", json.dumps("null")).replace(
            "${builtins.toJSON (builtins.toJSON hueBinding)}", json.dumps("null"))
        subprocess.run([sys.executable, "-", str(source / "docs/v3-runtime.example.json"), str(bindings)],
                       input=fixture_script, text=True, check=True)
        generate = [sys.executable, "-", str(source), str(bindings), str(generated)]
        # Render the same non-secret attrset Nix supplies to the build proof.
        generator = textwrap.dedent(build[1]).replace("${builtins.toJSON boundaryEnvironment}", json.dumps(boundary_environment))
        boundary_switch = "TEST_SKIP_BOUNDARY = False"
        assert generator.count(boundary_switch) == 1, "production boundary proof is always enabled"
        assert "TEST_SKIP_BOUNDARY = True" not in generator
        assert generator.count("if not TEST_SKIP_BOUNDARY:") == 1, "production boundary proof guard polarity"
        positive = subprocess.run(generate, input=generator, text=True, capture_output=True)
        if positive.returncode:
            assert not positive.stdout
            raise SystemExit("T134: pinned-source bridge-only Runtime construction/offline proof failed")
        # Drive the real scheduler synchronously: no Runtime.start, executor
        # submissions or network. Cover six health periods / 31 pairing ticks.
        scheduler_proof = textwrap.dedent('''\
            scheduler = rt.scheduler
            assert "wz-hue-area" in scheduler.hue_bridge_only
            initial = rt.clock()
            elapsed = [0.0]
            selected = []
            choose_surface = scheduler._surface
            def surface(lid, adapter, now):
                result = choose_surface(lid, adapter, now)
                if result is not None:
                    selected.append((lid, result, round(now - initial.mono, 6)))
                return result
            with patch.object(rt, "clock", lambda: v3_runtime.Moment(initial.wall + elapsed[0], initial.mono + elapsed[0])), \\
                 patch.object(scheduler, "_surface", side_effect=surface), \\
                 patch.object(hue_adapter.bridge, "poll_pairing", wraps=hue_adapter.bridge.poll_pairing) as polls, \\
                 patch.object(hue_adapter.bridge._transport, "request", side_effect=AssertionError("offline scheduler bridge request")) as requests:
                for tick in range(121):
                    elapsed[0] = tick / 2
                    scheduler.work("wz-hue-area")
                assert selected == [("wz-hue-area", "pairing", float(tick)) for tick in range(0, 61, 2)]
                assert polls.call_count == 31, "pairing cadence changed"
                requests.assert_not_called()
            assert scheduler.errors == 0
            assert set(scheduler.last_attempt) == {("wz-hue-area", "pairing")}
            assert set(scheduler.due) == {("wz-hue-area", "pairing")}
            assert not any("light=wz-hue-area " in call.args[0] and
                           any(code in call.args[0] for code in ("v3-scheduler-refused", "v3-scheduler-error"))
                           for call in warning.call_args_list), "unpaired Hue scheduler noise"
            assert hue_adapter.truth().state == "unpaired" and hue_adapter.bridge._adapters == []
            # The unit stages config only. With the same UID and canonical
            # state, the final tool must refuse a live Runtime, then reach
            # not-paired after stop even without staged MQTT/HA/Sky authority.
            from service.hue_binding_readout import execute as readout
            readout_args = SimpleNamespace(config=str(private_config), light="wz-hue-area",
                state_directory=str(state), output=str(state / "hue-recovery/binding-candidates.json"))
            assert readout(readout_args, environ={}) == ({"error": "v3-runtime-must-be-off"}, 2)
        ''')
        scheduler_marker = '                assert rt.registry.get("ez-wz-wled-column").adapter.truth().state == "listed-only"'
        assert generator.count(scheduler_marker) == 1
        scheduler_generator = generator.replace(scheduler_marker,
            textwrap.indent(scheduler_proof, " " * 16) + scheduler_marker, 1)
        stopped_marker = '            assert rt.closed and rt.shutdown_errors == 0'
        assert scheduler_generator.count(stopped_marker) == 1
        scheduler_generator = scheduler_generator.replace(stopped_marker, stopped_marker + '''
            (runtime / "mqtt").unlink()
            assert readout(readout_args, environ={}) == ({"error": "not-paired"}, 2)
            assert not Path(readout_args.output).exists()''', 1)
        scheduled = subprocess.run(generate, input=scheduler_generator, text=True, capture_output=True)
        assert scheduled.returncode == 0 and not scheduled.stdout and not scheduled.stderr, "pinned Hue scheduler proof"
        print("T134: pinned Hue scheduler: 60 mock seconds, only 31 pairing polls, no refused/error diagnostics or bridge requests")
        print("T134: final Hue readout: live Runtime lock refused; stopped config-only staging reaches not-paired without MQTT/HA/Sky copies or output")
        # Explicit eb767e7 control: fail at missing options.binding, independently
        # of its absent readout script and the older LAN/seed controls below.
        hue_negative = os.environ.get("FARBSPIEL_TEST_LIGHTYCON_HUE_NEGATIVE_SOURCE")
        if hue_negative:
            diagnostic = 'raise SystemExit("farbspiel: private v3 bindings or generated configuration invalid") from None'
            assert generator.count(diagnostic) == 1
            refused = subprocess.run([sys.executable, "-", str(Path(hue_negative).resolve()),
                                      str(bindings), str(scratch / "hue-negative.json")],
                                     input=generator.replace(diagnostic, "raise", 1), text=True, capture_output=True)
            assert refused.returncode != 0 and not refused.stdout
            assert "ConfigurationError: invalid v3 configuration field=binding check=missing" in refused.stderr, "old Hue source must reject absent binding"
            print("T134: eb767e7 negative control refused the bridge-only row at missing options.binding")
        # Each valid Canvas config mutation must reach its intended production
        # assertion, rather than passing on a parser/constructor failure.
        diagnostic = 'raise SystemExit("farbspiel: private v3 bindings or generated configuration invalid") from None'
        assert generator.count(diagnostic) == 1
        canvas_start = 'row("wz-canvas", "nanoleaf", listed_only=False, route="direct", routes=['
        direct_route = '{"route": "direct", "endpoint": canvas["direct_endpoint"]},'
        assert generator.count(canvas_start) == generator.count(direct_route) == 1
        routes = re.search(r'(row\("wz-canvas"[^\n]+routes=\[\n)(.*?)(\n\s*\]\),)', generator, re.S)
        assert routes
        direct, ha = routes[2].split('\n', 1)
        reordered_routes = generator[:routes.start(2)] + ha + '\n' + direct + generator[routes.end(2):]
        canvas_mutants = (
            ("route-ha", generator.replace(canvas_start, canvas_start.replace('route="direct"', 'route="ha"'), 1),
             "Canvas must select direct"),
            ("routes-reordered", reordered_routes, "Canvas route order changed"),
            ("direct-credential", generator.replace(direct_route,
             direct_route.replace('},', ', "credential_file": "/run/farbspiel-v3/canvas-token"},'), 1),
             "Canvas direct must own its token"),
            ("row-credential", generator.replace(canvas_start,
             canvas_start.replace('routes=[', 'credential_file="/run/farbspiel-v3/canvas-token", routes=['), 1),
             "Canvas direct must own its token"),
        )
        for mutation, script, assertion in canvas_mutants:
            refused = subprocess.run(generate, input=script, text=True, capture_output=True)
            assert refused.returncode != 0 and not refused.stdout, mutation
            assert refused.stderr.strip() == "farbspiel: private v3 bindings or generated configuration invalid", mutation
            refused = subprocess.run(generate, input=script.replace(diagnostic, "raise"), text=True, capture_output=True)
            assert refused.returncode != 0 and not refused.stdout, mutation
            assert "AssertionError: " + assertion in refused.stderr, mutation
        print("T134: Canvas route-ha, reordered routes, direct and row credential mutants refused at their intended production assertions")
        old_source = os.environ.get("FARBSPIEL_TEST_LIGHTYCON_OLD_SOURCE")
        if old_source:
            # The input is synthetic. Expose only the assertion internally so
            # the negative control cannot pass because of an unrelated failure.
            diagnostic = 'raise SystemExit("farbspiel: private v3 bindings or generated configuration invalid") from None'
            assert generator.count(diagnostic) == 1
            # Retain OPS-948/958 controls independently of the new bridge-only
            # gate: only these old-source test copies use the legacy Hue row.
            projection = 'checked = proof_paths(deepcopy(config))'
            legacy_projection = projection + '''
        checked["lights"][1] = {key: value for key, value in checked["lights"][1].items()
                                if key not in ("options", "endpoint")}
        checked["lights"][1]["listed_only"] = True'''
            legacy_hue = generator.replace(projection, legacy_projection, 1)
            hue_checks = re.search(r'^        assert hue.options ==.*?^        assert sky_row.credential', legacy_hue, re.M | re.S)
            assert hue_checks
            legacy_hue = legacy_hue[:hue_checks.start()] + '        assert sky_row.credential' + legacy_hue[hue_checks.end():]
            hue_checks = re.search(r'^                hue_adapter =.*?^                assert rt.registry.get\("ez-wz-wled-column"\)', legacy_hue, re.M | re.S)
            assert hue_checks
            legacy_hue = legacy_hue[:hue_checks.start()] + '                assert rt.registry.get("ez-wz-wled-column")' + legacy_hue[hue_checks.end():]
            refused = subprocess.run([sys.executable, "-", str(Path(old_source).resolve()), str(bindings), str(scratch / "old.json")],
                                     input=legacy_hue.replace(diagnostic, "raise"), text=True, capture_output=True)
            assert refused.returncode != 0 and not refused.stdout
            assert "AssertionError: LAN boundary refused" in refused.stderr, "old source must fail at the production LAN boundary"
            print("T134: old-source negative control refused the production LAN reader at rt.api._boundary")
            # Bypass boundary assertions only in this test's script copy, so
            # the old producer independently reaches the v1.1 seed proof.
            seed_control = legacy_hue.replace(boundary_switch, "TEST_SKIP_BOUNDARY = True", 1)
            refused = subprocess.run([sys.executable, "-", str(Path(old_source).resolve()), str(bindings), str(scratch / "old-seed.json")],
                                     input=seed_control.replace(diagnostic, "raise"), text=True, capture_output=True)
            assert refused.returncode != 0 and not refused.stdout
            assert "AssertionError: v1.1 seed import refused" in refused.stderr, "old source must independently fail the v1.1 seed import"
            print("T134: second old-source negative control refused v1.1 seed import with test-only boundary bypass")
        rows = json.loads(generated.read_text())["lights"]
        assert len(rows) == 5
        pendant, hue, canvas, sky, wled = rows
        assert pendant["id"] == "pendant" and pendant["name"] == "ensis-pendant"
        assert pendant["house_enabled"] is True and pendant["listed_only"] is False
        assert pendant["credential_file"] == "/run/farbspiel-v3/mqtt" and "endpoint" not in pendant
        assert pendant["options"]["pendant_recovery_file"] == "/var/lib/private/farbspiel/v3/pendant-recovery/recovery.json"
        assert "pendant_recovery_profile" not in pendant["options"]
        assert pendant["options"]["pendant_topics"] == ["z2m/ez/light/ensis-up", "z2m/ez/light/ensis-down"]
        # IEEE refs follow upper/lower topics, independently of JSON key order.
        synthetic_refs = [{"ieee": "0x00124b0000000001"}, {"ieee": "0x00124b0000000002"}]
        assert pendant["devices"] == synthetic_refs
        private_devices = json.loads(bindings.read_text())
        for lamp, topic, ref in zip(("UP", "DOWN"), pendant["options"]["pendant_topics"], pendant["devices"]):
            assert 'FARBSPIEL_TOPIC_' + lamp + ' = "' + topic + '";' in environment[1]
            assert ref == {"ieee": private_devices["pendant"]["ieee"][topic.rsplit("/", 1)[1]]}
        assert pendant["physical_outputs"] == pendant["options"]["pendant_topics"]
        assert hue["listed_only"] is False and hue["route"] == "direct"
        assert hue["endpoint"] == {"address": "192.0.2.10", "port": 443}
        assert hue["devices"] == [{"mac": "00:17:88:00:00:01"}]
        assert hue["physical_outputs"] == ["wz-hue-area"]
        assert hue["options"] == {"bridge_mac": "00:17:88:00:00:01", "bridge_id": "001788fffe000001",
                                  "recovery_directory": "/var/lib/private/farbspiel/v3/hue-recovery"}
        assert "credential_file" not in hue and "binding" not in hue
        assert canvas["route"] == "direct" and [route["route"] for route in canvas["routes"]] == ["direct", "ha"]
        assert "credential_file" not in canvas and "credential_file" not in canvas["routes"][0]
        assert canvas["routes"][1]["endpoint"] == dict(address="127.0.0.1", port=8123, tls=False)
        assert canvas["routes"][1]["credential_file"] == "/run/farbspiel-v3/ha-authority"
        assert canvas["routes"][1]["ha"]["user"] == "lightycon"
        assert canvas["routes"][1]["ha"]["reviewed"] is True
        assert "options" not in canvas, "Canvas without panels retains its exact config"
        no_panels_config = json.loads(generated.read_text())
        # Execute the production generator and real pinned parser/Runtime for
        # synthetic membership, including both bounds and the count boundary.
        fixture_parameter = "${builtins.toJSON (builtins.toJSON canvasPanels)}"
        assert fixture[1].count(fixture_parameter) == 1
        for panel_ids in ([1], list(range(1, 27)), list(range(1, 256)) + [65535]):
            with_panels_fixture = textwrap.dedent(fixture[1]).replace(
                fixture_parameter, json.dumps(json.dumps(panel_ids))).replace(
                "${builtins.toJSON (builtins.toJSON hueBinding)}", json.dumps("null"))
            subprocess.run([sys.executable, "-", str(source / "docs/v3-runtime.example.json"), str(bindings)],
                           input=with_panels_fixture, text=True, check=True)
            positive = subprocess.run(generate, input=generator, text=True, capture_output=True)
            assert positive.returncode == 0 and not positive.stdout and not positive.stderr, "synthetic panels build proof"
            panels_config = json.loads(generated.read_text())
            assert panels_config["lights"][2]["options"] == {"panels": panel_ids, "verified_canvas": True}
            without_options = json.loads(generated.read_text())
            del without_options["lights"][2]["options"]
            assert without_options == no_panels_config, "only Canvas options.panels changes"
            for name, runtime in runtime_directories.items():
                variant = scratch / (name + "-panels.json")
                generate_oneshot_config(generated, variant, runtime)
                assert json.loads(variant.read_text()) == json.loads(
                    generated.read_text().replace("/run/farbspiel-v3/", f"/run/{runtime}/"))
                assert json.loads(variant.read_text())["lights"][2]["options"] == {"panels": panel_ids, "verified_canvas": True}
        panels_devices = json.loads(bindings.read_text())
        missing_panels = object()
        def refuse_canvas(label, *, panel_ids=missing_panels, script=generator):
            mutant = json.loads(json.dumps(panels_devices))
            if panel_ids is not missing_panels:
                mutant["wz-canvas"]["panels"] = panel_ids
            mutant_file, mutant_output = scratch / "canvas-mutant.json", scratch / "canvas-mutant-output.json"
            mutant_file.write_text(json.dumps(mutant))
            assert not mutant_output.exists(), "invalid Canvas config must not be published"
            refused = subprocess.run([sys.executable, "-", str(source), str(mutant_file), str(mutant_output)],
                                     input=script, text=True, capture_output=True)
            assert refused.returncode != 0 and not refused.stdout, label
            assert refused.stderr.strip() == "farbspiel: private v3 bindings or generated configuration invalid", label
            assert not mutant_output.exists(), label
        for label, panel_ids in (("unsorted", [2, 1]), ("duplicate", [1, 1]),
                                 ("zero", [0]), ("negative", [-1]), ("above-range", [65536]),
                                 ("too-long", list(range(1, 258))), ("empty", []),
                                 ("boolean", [True]), ("float", [1.0]), ("string-ID", ["1"]),
                                 ("null", None), ("scalar", 1), ("not-list", {"1": 1})):
            refuse_canvas(label, panel_ids=panel_ids)
        options_assignment = 'canvas_config["options"] = {"panels": panels, "verified_canvas": True}'
        assert generator.count(options_assignment) == 1
        for key in ("unexpected", "orientation_confirmed"):
            extra_option = options_assignment[:-1] + ', "' + key + '": True}'
            refuse_canvas("extra-option-" + key, script=generator.replace(options_assignment, extra_option, 1))
        for label, value in (("verified-false", "False"), ("verified-int", "1"), ("verified-string", '"true"')):
            refuse_canvas(label, script=generator.replace(options_assignment, options_assignment.replace("True}", value + "}"), 1))
        bindings.write_text(json.dumps(private_devices))
        generated.write_text(json.dumps(no_panels_config))
        # OPS-1007: use the pin's reviewed synthetic binding, never live ids.
        # The source tree (including fakes/memory) is confined to this test child.
        binding_fixture = subprocess.run([sys.executable, "-", str(source)], input='''
import json, os, sys, tempfile
from dataclasses import asdict
from pathlib import Path
candidate = os.path.realpath(sys.argv[1])
assert any(candidate.startswith(os.path.realpath(root) + os.sep)
           for root in (tempfile.gettempdir(), "/tmp", "/nix/store")), "synthetic source must be confined"
source = Path(candidate)
sys.path[:0] = [str(source), str(source / "tests")]
from fakes.hue_bridge_fake import HueBridgeFake
print(json.dumps(asdict(HueBridgeFake().binding)))
''', text=True, capture_output=True, check=True)
        synthetic_binding = json.loads(binding_fixture.stdout)
        binding_parameter = "${builtins.toJSON (builtins.toJSON hueBinding)}"
        assert fixture[1].count(binding_parameter) == 1
        with_binding_fixture = textwrap.dedent(fixture[1]).replace(
            "${builtins.toJSON (builtins.toJSON canvasPanels)}", json.dumps("null")).replace(
            binding_parameter, json.dumps(json.dumps(synthetic_binding)))
        subprocess.run([sys.executable, "-", str(source / "docs/v3-runtime.example.json"), str(bindings)],
                       input=with_binding_fixture, text=True, capture_output=True, check=True)
        bound_devices = json.loads(bindings.read_text())
        expected_devices = json.loads(json.dumps(private_devices))
        expected_devices["wz-hue-area"]["binding"] = synthetic_binding
        assert bound_devices == expected_devices, "hueBinding fixture changes only the private binding"
        bound = subprocess.run(generate, input=generator, text=True, capture_output=True)
        assert bound.returncode == 0 and not bound.stdout and not bound.stderr, "bound Hue Runtime offline proof"
        # Exercise the VM's migration independently of Linux/systemd: the pin
        # itself first writes bridge-only custody, then accepts the bound row.
        runtime_marker = '            rt = v3_runtime.Runtime(loaded, producer=farbspiel, allowed_hosts=boundary_options["hosts"])'
        assert generator.count(runtime_marker) == 1
        first_binding_proof = textwrap.dedent('''\
            prior_lights = tuple(replace(row, options={key: value for key, value in row.options.items() if key != "binding"})
                if row.public.adapter.light == "wz-hue-area" else row for row in loaded.lights)
            prior_config = replace(loaded, lights=prior_lights)
            prior = v3_runtime.Runtime(prior_config, producer=farbspiel, allowed_hosts=boundary_options["hosts"])
            try:
                assert type(prior.registry.get("wz-hue-area").adapter).__name__ == "HueBridgeOnlyAdapter"
            finally:
                prior.close()
            binding_path = state / "lights/wz-hue-area/binding.json"
            bridge_only_bytes = binding_path.read_bytes()
            assert json.loads(bridge_only_bytes) == dict(version=2,
                binding=v3_runtime.revision(factory._binding(prior_lights[1])), journals=[], legacy=None)
        ''')
        migration_generator = generator.replace(runtime_marker,
            textwrap.indent(first_binding_proof, " " * 12) + runtime_marker + '''
            bound_bytes = binding_path.read_bytes()
            assert bound_bytes != bridge_only_bytes
            assert json.loads(bound_bytes) == dict(version=2,
                binding=v3_runtime.revision(factory._binding(loaded.lights[1])), journals=[], legacy=None)
            assert not any("v3-private-state-refused" in call.args[0] for call in warning.call_args_list)''', 1)
        rollback_proof = textwrap.dedent('''\
            rollback = v3_runtime.Runtime(prior_config, producer=farbspiel, allowed_hosts=boundary_options["hosts"])
            try:
                assert type(rollback.registry.get("wz-hue-area").adapter).__name__ == "InertAdapter"
                assert binding_path.read_bytes() == bound_bytes, "rollback overwrote bound evidence"
            finally:
                rollback.close()
        ''')
        migration_generator = migration_generator.replace(stopped_marker,
            stopped_marker + "\n" + textwrap.indent(rollback_proof, " " * 12), 1)
        migrated = subprocess.run(generate, input=migration_generator, text=True, capture_output=True)
        assert migrated.returncode == 0 and not migrated.stdout and not migrated.stderr, "pin-written bridge-only to bound migration and fail-closed rollback"
        bound_config = json.loads(generated.read_text())
        assert bound_config["lights"][1]["options"].pop("binding") == synthetic_binding
        assert json.dumps(bound_config, ensure_ascii=False, indent=2) + "\n" == json.dumps(no_panels_config, ensure_ascii=False, indent=2) + "\n", "only options.binding changes, all rows preserved"
        diagnostic = 'raise SystemExit("farbspiel: private v3 bindings or generated configuration invalid") from None'
        def refuse_binding(label, private=bound_devices, script=generator, assertion=None):
            mutant_file, mutant_output = scratch / "binding-mutant.json", scratch / "binding-mutant-output.json"
            mutant_file.write_text(json.dumps(private))
            assert not mutant_output.exists()
            command = [sys.executable, "-", str(source), str(mutant_file), str(mutant_output)]
            refused = subprocess.run(command, input=script, text=True, capture_output=True)
            assert refused.returncode != 0 and not refused.stdout, label
            assert refused.stderr.strip() == "farbspiel: private v3 bindings or generated configuration invalid", label
            assert not mutant_output.exists(), label
            if assertion:
                refused = subprocess.run(command, input=script.replace(diagnostic, "raise"), text=True, capture_output=True)
                assert "AssertionError: " + assertion in refused.stderr, label
        for label in ("missing-key", "extra-key", "bad-kind", "bad-path-role", "duplicate-service",
                      "strip-outside-channels", "empty-strip", "extra-element-key", "null", "extra-private-key"):
            mutant = json.loads(json.dumps(bound_devices))
            value = mutant["wz-hue-area"]["binding"]
            if label == "missing-key":
                del value["area"]
            elif label == "extra-key":
                value["unexpected"] = True
            elif label in ("bad-kind", "bad-path-role"):
                value["elements"][0]["kind" if label == "bad-kind" else "path_role"] = "invalid"
            elif label == "duplicate-service":
                value["elements"][1]["service"] = value["elements"][0]["service"]
            elif label == "strip-outside-channels":
                value["strip_order"][-1] = 255
            elif label == "empty-strip":
                value["strip_order"] = []
            elif label == "extra-element-key":
                value["elements"][0]["unexpected"] = True
            elif label == "null":
                mutant["wz-hue-area"]["binding"] = None
            else:
                mutant["wz-hue-area"]["unexpected"] = True
            refuse_binding(label, private=mutant)
        assignment = '        hue_row["options"]["binding"] = binding'
        assert generator.count(assignment) == 1
        for label, change in (("hue-name", 'hue_row["name"] = "changed"'),
                              ("hue-extra-key", 'hue_row["unexpected"] = True'),
                              ("hue-house", 'hue_row["house_enabled"] = True'),
                              ("other-row", 'config["lights"][4]["name"] = "changed"')):
            refuse_binding(label, script=generator.replace(assignment, assignment + "\n        " + change, 1),
                           assertion="Hue binding changed another row field")
        bindings.write_text(json.dumps(private_devices))
        generated.write_text(json.dumps(no_panels_config, ensure_ascii=False, indent=2) + "\n")
        print("T134: Hue binding accepted by offline Runtime; pin-written bridge-only state migrates once, removal blocks without rewriting; only options.binding changes; malformed bindings and Hue/other-row changes refused without values or output")
        print("T134: Canvas synthetic panels: 1/26/256 membership, only options.panels plus the verified_canvas constant change, fingerprint proof, all five one-shot variants; invalid lists, extra options, orientation_confirmed and non-True verification refused without output")
        for name, runtime in runtime_directories.items():
            oneshot_generated = scratch / (name + ".json")
            generate_oneshot_config(generated, oneshot_generated, runtime)
            # Compare the complete actual producer rows, including Canvas's
            # direct default and retained HA binding, with an independent
            # serialized-prefix substitution for every one-shot, including Hue.
            assert json.loads(oneshot_generated.read_text()) == json.loads(
                generated.read_text().replace("/run/farbspiel-v3/", f"/run/{runtime}/"))
            assert "/run/farbspiel-v3" not in oneshot_generated.read_text()
            if name != "farbspiel-hue-binding-readout":
                subprocess.run([sys.executable, str(repo / "tests" / (name + ".py")),
                                str(source), str(oneshot_generated)], check=True)
        print("T134: all five one-shot variants equal the complete direct producer config with only their /run prefix changed")
        assert sky["route"] == "direct" and sky["credential_file"] == "/run/farbspiel-v3/sky-key" and "ha" not in sky
        assert not sky["listed_only"] and sky["endpoint"]["port"] == 4343
        assert wled["listed_only"] and "options" not in wled
        assert all(not row["house_enabled"] for row in rows[1:])
        # Fail closed on private endpoint input and on accidentally emitted
        # Hue authority/binding/options. Every run executes the production proof.
        def refuse_hue(mutation, *, script=generator, private=None):
            mutant_file = scratch / "hue-mutant-devices.json"
            mutant_file.write_text(json.dumps(private_devices if private is None else private))
            refused = subprocess.run([sys.executable, "-", str(source), str(mutant_file),
                                      str(scratch / "hue-mutant-generated.json")],
                                     input=script, text=True, capture_output=True)
            assert refused.returncode != 0 and not refused.stdout, mutation
            assert refused.stderr.strip() == "farbspiel: private v3 bindings or generated configuration invalid", mutation
            print("T134: Hue mutant refused: " + mutation)
        for mutation in ("uppercase-MAC", "missing-endpoint", "invalid-IPv4", "IPv6", "wrong-port", "boolean-port", "extra-tls"):
            private = json.loads(bindings.read_text())
            entry = private["wz-hue-area"]
            if mutation == "uppercase-MAC":
                entry["mac"] = "00:17:88:AA:BB:CC"
            elif mutation == "missing-endpoint":
                del entry["direct_endpoint"]
            elif mutation in ("invalid-IPv4", "IPv6"):
                entry["direct_endpoint"]["address"] = "999.0.2.10" if mutation == "invalid-IPv4" else "2001:db8::10"
            elif mutation in ("wrong-port", "boolean-port"):
                entry["direct_endpoint"]["port"] = 80 if mutation == "wrong-port" else True
            else:
                entry["direct_endpoint"]["tls"] = True
            refuse_hue(mutation, private=private)
        derivation = 'bridge_id = compact_mac[:6] + "fffe" + compact_mac[6:]'
        assert generator.count(derivation) == 1
        refuse_hue("wrong-bridge-id", script=generator.replace(derivation, 'bridge_id = compact_mac + "fffe"', 1))
        recovery_option = '"recovery_directory": "/var/lib/private/farbspiel/v3/hue-recovery"}'
        assert generator.count(recovery_option) == 1
        for mutation, field in (("extra-option", '"unexpected": True'), ("binding-present", '"binding": {}')):
            refuse_hue(mutation, script=generator.replace(recovery_option, recovery_option[:-1] + ', ' + field + '}', 1))
        endpoint_field = 'listed_only=False, endpoint=hue_endpoint,'
        assert generator.count(endpoint_field) == 1
        refuse_hue("credential-file-present", script=generator.replace(endpoint_field,
                   endpoint_field + ' credential_file="/run/farbspiel-v3/hue-authority",', 1))
        # Audit EVERY absolute config value, including any added nested routes.
        def absolute_paths(value):
            if isinstance(value, dict):
                for item in value.values():
                    yield from absolute_paths(item)
            elif isinstance(value, list):
                for item in value:
                    yield from absolute_paths(item)
            elif isinstance(value, str) and value.startswith("/"):
                yield value
        assert sorted(absolute_paths(rows)) == sorted((
            "/run/farbspiel-v3/mqtt", "/run/farbspiel-v3/ha-authority",
            "/run/farbspiel-v3/sky-key",
            "/var/lib/private/farbspiel/v3/pendant-recovery/recovery.json",
            "/var/lib/private/farbspiel/v3/hue-recovery",
        )), "complete canonical config path inventory"
        # The production proof must reject a valid pair emitted in wrong order.
        ordered_refs = 'devices=[{"ieee": ieee[topic.rsplit("/", 1)[1]]} for topic in topics]'
        assert generator.count(ordered_refs) == 1
        swapped = generator.replace(ordered_refs, ordered_refs.replace('in topics]', 'in reversed(topics)]'), 1)
        refused = subprocess.run(generate, input=swapped, text=True, capture_output=True)
        assert refused.returncode != 0 and not refused.stdout
        assert refused.stderr.strip() == "farbspiel: private v3 bindings or generated configuration invalid"
        # Valid input is keyed by leaf, so JSON insertion order is irrelevant.
        reordered = json.loads(bindings.read_text())
        reordered["pendant"]["ieee"] = dict(reversed(list(reordered["pendant"]["ieee"].items())))
        bindings.write_text(json.dumps(reordered))
        subprocess.run(generate, input=generator, text=True, check=True)
        assert json.loads(generated.read_text())["lights"][0]["devices"] == synthetic_refs
        bindings.write_text(json.dumps(private_devices))
        for mutation in ("uppercase-hex", "duplicate", "missing-leaf", "extra-leaf", "extra-pendant-key", "missing-pendant"):
            mutant = json.loads(bindings.read_text())
            ieee = mutant["pendant"]["ieee"]
            if mutation == "uppercase-hex":
                ieee["ensis-up"] = "0x" + ieee["ensis-up"][2:].upper()
            elif mutation == "duplicate":
                ieee["ensis-down"] = ieee["ensis-up"]
            elif mutation == "missing-leaf":
                del ieee["ensis-down"]
            elif mutation == "extra-leaf":
                ieee["unexpected"] = ieee["ensis-up"]
            elif mutation == "extra-pendant-key":
                mutant["pendant"]["unexpected"] = True
            else:
                del mutant["pendant"]
            mutant_file = scratch / "mutant-devices.json"
            mutant_file.write_text(json.dumps(mutant))
            refused = subprocess.run([sys.executable, "-", str(source), str(mutant_file), str(scratch / "mutant-generated.json")],
                                     input=generator, text=True, capture_output=True)
            assert refused.returncode != 0 and not refused.stdout, mutation
            assert refused.stderr.strip() == "farbspiel: private v3 bindings or generated configuration invalid", mutation
        print("T134: pendant IEEE registry/status match; swapped refs, uppercase hex, duplicate, missing/extra leaf, extra pendant key and missing pendant refused; map key order preserved")
        # Regression guards: the parser accepts these missing fields, but the
        # actual adapter constructors must refuse them and fail the config build.
        for field in ('credential_file="/run/farbspiel-v3/mqtt",',
                      '"pendant_recovery_file": "/var/lib/private/farbspiel/v3/pendant-recovery/recovery.json"',
                      'credential_file="/run/farbspiel-v3/sky-key"'):
            assert generator.count(field) == 1
            refused = subprocess.run(generate, input=generator.replace(field, "", 1),
                                     text=True, capture_output=True)
            assert refused.returncode != 0 and not refused.stdout
            assert refused.stderr.strip() == "farbspiel: private v3 bindings or generated configuration invalid"
        # Execute the same production proof with only the generated path
        # regressed. Root-prefix-only rewriting must retain the bad symlink.
        canonical_field = '"pendant_recovery_file": "/var/lib/private/farbspiel/v3/pendant-recovery/recovery.json"'
        old_field = '"pendant_recovery_file": "/var/lib/farbspiel/v3/pendant-recovery/recovery.json"'
        assert generator.count(canonical_field) == 1
        refused = subprocess.run(generate, input=generator.replace(canonical_field, old_field, 1),
                                 text=True, capture_output=True)
        assert refused.returncode != 0 and not refused.stdout
        assert refused.stderr.strip() == "farbspiel: private v3 bindings or generated configuration invalid"
        # Missing real bindings must refuse with a value-free diagnostic.
        private = json.loads(bindings.read_text())
        private["ez-wz-wled-column"]["mac"] = None
        bindings.write_text(json.dumps(private))
        refused = subprocess.run(generate, input=generator, text=True, capture_output=True)
        assert refused.returncode != 0 and not refused.stdout
        assert refused.stderr.strip() == "farbspiel: private v3 bindings or generated configuration invalid"
    # Isolate shipped imports from the checkout, including lazy adapter modules.
    with tempfile.TemporaryDirectory(prefix="farbspiel-package-") as temporary:
        scratch = Path(temporary).resolve()
        packaged = scratch / "producer"
        runtime_files = v3_files | {"service/farbspiel.py", "service/library.py"}
        for name in runtime_files | operator_files:
            target = packaged / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, target)
        probe = '''import importlib, json, sys
importlib.import_module("service.farbspiel")
assert not any(name.startswith("service.") and name != "service.farbspiel" for name in sys.modules), "v2 imports no v3 modules"
assert "service.ha_route_check" not in sys.modules
assert "service.hue_binding_readout" not in sys.modules
assert "service.hue_stream_check" not in sys.modules
assert "service.nanoleaf_orientation_check" not in sys.modules
assert "service.nanoleaf_panel_readout" not in sys.modules
for path in json.loads(sys.argv[1]):
    if path.endswith(".py"):
        importlib.import_module(path.removesuffix(".py").removesuffix("/__init__").replace("/", "."))
assert "service.ha_route_check" not in sys.modules
assert "service.hue_binding_readout" not in sys.modules
assert "service.hue_stream_check" not in sys.modules
assert "service.nanoleaf_orientation_check" not in sys.modules
assert "service.nanoleaf_panel_readout" not in sys.modules
from service.adapters.ha_profiles import reviewed_profile
assert reviewed_profile("nanoleaf") is not None
'''
        package_environment = dict(os.environ, PYTHONPATH=str(packaged), PYTHONDONTWRITEBYTECODE="1")
        subprocess.run([sys.executable, "-c", probe, json.dumps(sorted(runtime_files))],
                       cwd=scratch, env=package_environment, check=True)
        command = [sys.executable, str(packaged / "scripts/ha-route-check.py")]
        subprocess.run(command + ["--help"], cwd=scratch, env=package_environment,
                       check=True, capture_output=True)
        refused = subprocess.run(command, cwd=scratch, env=package_environment,
                                 capture_output=True, text=True)
        assert refused.returncode == 2 and not refused.stderr
        assert json.loads(refused.stdout)["verdict"] == "refused"
        command = [sys.executable, str(packaged / "scripts/hue-binding-readout.py")]
        subprocess.run(command + ["--help"], cwd=scratch, env=package_environment,
                       check=True, capture_output=True)
        refused = subprocess.run(command, cwd=scratch, env=package_environment,
                                 capture_output=True, text=True)
        assert refused.returncode == 2 and not refused.stderr
        assert json.loads(refused.stdout) == {"error": "invalid-arguments"}
        command = [sys.executable, str(packaged / "scripts/hue-stream-commissioning-check.py")]
        subprocess.run(command + ["--help"], cwd=scratch, env=package_environment,
                       check=True, capture_output=True)
        refused = subprocess.run(command, cwd=scratch, env=package_environment,
                                 capture_output=True, text=True)
        assert refused.returncode == 2 and not refused.stderr
        assert json.loads(refused.stdout)["verdict"] == "refused"
        command = [sys.executable, str(packaged / "scripts/nanoleaf-orientation-check.py")]
        subprocess.run(command + ["--help"], cwd=scratch, env=package_environment,
                       check=True, capture_output=True)
        refused = subprocess.run(command, cwd=scratch, env=package_environment,
                                 capture_output=True, text=True)
        assert refused.returncode == 2 and not refused.stderr
        assert json.loads(refused.stdout)["verdict"] == "refused"
        command = [sys.executable, str(packaged / "scripts/nanoleaf-panel-readout.py")]
        subprocess.run(command + ["--help"], cwd=scratch, env=package_environment,
                       check=True, capture_output=True)
        refused = subprocess.run(command, cwd=scratch, env=package_environment,
                                 capture_output=True, text=True)
        assert refused.returncode == 2 and not refused.stderr
        assert json.loads(refused.stdout) == {"error": "invalid-arguments"}
        # Preserve the already-live v2 page relabel (OPS-931).
        production_page = (source / "service/farbspiel-page.html").read_text()
        assert "<title>lightycon</title>" in production_page and "<h1>lightycon</h1>" in production_page
    print("T134: isolated pinned runtime imports/profile, separate HA/Hue/orientation/panel tool CLIs and v2 lightycon title verified")
    print("T134: real pinned Runtime constructs/closes five rows in symlinked state layout; LAN/loopback/tailnet client allowed, foreign Host/peer refused; browser same-origin GET/POST reach mocked HTTP dispatch exactly once with expected method/path and body; foreign Origin and cross-site refused; missing X-Farbspiel refused at HTTP and API gates without body read or dispatch; v1.1 seed imported without invalid-state diagnostic or save; old noncanonical path refused; Hue unpaired/not-paired/link-button with no outputs, WLED listed-only, Canvas direct Nanoleaf/unpaired/not-paired/power-button with unchanged binding fingerprint; Sky needs-secret, no network or Runtime.start")
else:
    print("T134: local Runtime proof requires FARBSPIEL_TEST_LIGHTYCON_SOURCE; Linux producer/config builds always check the pin")

assert 'cp ${lightycon}/service/farbspiel-page.html "$out"' in packaging, "production v2 page"
assert '${./farbspiel.py}' not in packaging and 'args.farbspielPage' not in packaging
assert 'system.build.farbspielScene = scene;' in packaging, "scene derivation exposure"
evaluation = (repo / "tests/farbspiel-eval.nix").read_text()
assert "specialArgs.farbspielScene" not in evaluation, "CI must use the production scene"
assert re.search(r"if sceneOnly then\s+system.config.system.build.farbspielScene", evaluation), "scene-only build"
assert re.search(r"else if sourceOnly then\s+source", evaluation), "pinned source-only build"
workflow = (repo / ".github/workflows/check.yml").read_text()
assert 'run: nix-build tests/farbspiel-eval.nix --arg sceneOnly true --no-out-link' in workflow, "CI scene build"
assert 'source=$(nix-build tests/farbspiel-eval.nix --arg sourceOnly true --no-out-link)' in workflow, "CI reuses pinned producer source"
assert 'FARBSPIEL_REQUIRE_VM_FIXTURE=1 FARBSPIEL_TEST_LIGHTYCON_SOURCE="$source" nix-shell' in workflow, "CI requires the VM fixture and executes the pinned CLI proof"
print("T134: pinned v2 siblings/page/scene, three hash, bundle flags/checker and CI wiring verified")
print("T134: v3 package closure, config staging, root HA credential and the single production v3 switch verified statically")
PY

nix-instantiate --parse "${repo}/hosts/hsb1/farbspiel.nix" >/dev/null
nix-instantiate --parse "${repo}/tests/farbspiel-eval.nix" >/dev/null
nix-instantiate --parse "${repo}/hosts/hsb1/configuration.nix" >/dev/null
if [ "$mode" = "--local-only" ]; then
  printf 'T134: offline tests, page and Nix parse checks passed; NixOS evaluation omitted (required before release)\n'
  exit 0
fi

# OPS-897: the lightycon HA token is hybrid-only (pq.hsb1 + csb1 recovery), no classic rule.
secrets_dir=$(bash "${repo}/tests/lib/secrets-dir.sh" "${repo}")
python3 "${repo}/tests/lib/secret_declarations.py" "${secrets_dir}" \
  hsb1-lightycon-ha-token.age pq.hsb1 pq.csb1
python3 "${repo}/tests/lib/secret_declarations.py" "${secrets_dir}" --if-present \
  hsb1-lightycon-lametric-sky-key.age pq.hsb1 pq.csb1

PYTHONDONTWRITEBYTECODE=1 python3 - "$repo" "$mode" "$secrets_dir" <<'PY'
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile

repo = Path(sys.argv[1])
def evaluate(arguments):
    result = subprocess.run(["nix", "eval", "--offline", "--no-write-lock-file", "--json", *arguments],
                            cwd=repo, text=True, capture_output=True)
    if result.returncode:
        sys.stderr.write(result.stderr)
        raise SystemExit(result.returncode)
    return json.loads(result.stdout)

# Exercise the actual declaration in a closed, input-free flake: both source
# trees are store-resident under pure evaluation, like the locked private input.
# No NixOS modules, derivations, network fetches or ciphertext reads are needed.
with tempfile.TemporaryDirectory(prefix="ops967-pure-") as temporary:
    fixture = Path(temporary)
    for name in ("absent", "present"):
        (fixture / name).mkdir()
    (fixture / "present/hsb1-lightycon-lametric-sky-key.age").touch()
    (fixture / "configuration.nix").write_text((repo / "hosts/hsb1/configuration.nix").read_text())
    (fixture / "flake.nix").write_text('''{
      outputs = { self }: let
        host = tree: import ./configuration.nix {
          pkgs = {}; lib = {}; config = {}; inputs = {};
          secretsDir = tree;
          secretPath = rel:
            assert rel != "hsb1-lightycon-lametric-sky-key.age"
              || builtins.pathExists "${tree}/${rel}";
            "/private-secrets/${rel}";
        };
        absent = (host ./absent).age.secrets;
        present = (host ./present).age.secrets;
      in { contract =
        assert !(absent ? hsb1-lightycon-lametric-sky-key);
        assert present.hsb1-lightycon-lametric-sky-key.file
          == "/private-secrets/hsb1-lightycon-lametric-sky-key.age";
        { absent = false; present = true; };
      };
    }''')
    assert evaluate(["--option", "pure-eval", "true", "path:" + str(fixture) + "#contract"]) == dict(absent=False, present=True)
print("T134: pure flake declaration contract passed for both closed source trees (no NixOS/build)")

# OPS-991: evaluate the module with the flake's real secretPath over three synthetic
# secrets revisions. Only a changed devices file may change the generated v3 config
# (and so restart farbspiel). Evaluation only; the real devices file is not involved.
with tempfile.TemporaryDirectory(prefix="ops991-pins-") as temporary:
    pinned = os.environ.get("FARBSPIEL_TEST_NIXPKGS")
    nixpkgs = ('builtins.toPath ' + json.dumps(pinned) if pinned
               else '(builtins.getFlake ' + json.dumps(str(repo)) + ').inputs.nixpkgs.outPath')
    module = '''args: (import (builtins.toPath %s) rec {
      pkgs = import (%s) { system = "x86_64-linux"; };
      inherit (pkgs) lib;
      inherit (args) secretPath secretsDir;
      inputs.nixcfg-secrets = args.secretsDir;
      config = { };
    }).system.build.farbspielV3Config.drvPath''' % (json.dumps(str(repo / "hosts/hsb1/farbspiel.nix")), nixpkgs)
    configs = {}
    for name, devices, other in (("base", "{}", "1"), ("other-secret", "{}", "2"), ("devices", "[]", "1")):
        tree = Path(temporary) / name
        tree.mkdir()
        (tree / "lightycon-v3-devices.json").write_text(devices)
        (tree / "unrelated.age").write_text(other)
        configs[name] = evaluate(["--impure", "--override-input", "nixcfg-secrets", "path:" + str(tree.resolve()),
                                  str(repo) + "#commonArgs", "--apply", module])
assert configs["other-secret"] == configs["base"], "an unrelated secret must not change the v3 config"
assert configs["devices"] != configs["base"], "a changed devices file must change the v3 config"
print("T134: only a changed devices file changes the v3 config across secrets revisions (no build)")

def verify(result, *, v3_enabled, sky_present):
    service = result["service"]
    unit = service["serviceConfig"]
    assert result["unitName"] == "farbspiel.service"
    assert unit["ExecStart"].endswith("-farbspiel-start"), "conditional v2/v3 launcher"
    assert result["source"] == {
        "rev": "dd52865345318893819ae37e29063895ab2862d4",
        "outputHash": "sha256-fINUrgQ7Tsb4+SgvBGR6O2F6XA1yNYoqk37w0EhdzHs=",
    }
    assert unit["LoadCredential"] == (["mqtt:/run/agenix/hsb1-mqtt-client-env"] +
                                      (["hsb1-lightycon-ha-token"] if v3_enabled else []) +
                                      (["sky-key:hsb1-lightycon-lametric-sky-key"] if v3_enabled and sky_present else []))
    assert unit["RuntimeDirectory"] == "farbspiel-v3" and unit["RuntimeDirectoryMode"] == "0700"
    assert unit.get("RuntimeDirectoryPreserve", "no") == "no", "no DynamicUser runtime alias"
    prestart_commands = unit["ExecStartPre"]
    if isinstance(prestart_commands, str):
        prestart_commands = [prestart_commands]
    assert len(prestart_commands) == 1
    assert all(command.startswith("/nix/store/") and not command.startswith("+") for command in prestart_commands)
    ha_secret = dict(result["haSecret"])
    ha_file = ha_secret.pop("fileName")
    assert ha_secret == dict(path="/run/credstore/hsb1-lightycon-ha-token", owner="root", mode="0400", symlink=True)
    # secretPath copies each secret into its own store path "<hash>-<name>" (flake.nix);
    # fixtures pass the bare name.
    assert re.fullmatch(r"(?:[0-9a-df-np-sv-z]{32}-)?hsb1-lightycon-ha-token\.age", ha_file), ha_file
    sky_secret = result["skySecret"]
    assert (sky_secret is not None) == sky_present, "absent file must omit agenix declaration"
    if sky_present:
        sky_secret = dict(sky_secret)
        sky_file = sky_secret.pop("fileName")
        assert sky_secret == dict(path="/run/credstore/hsb1-lightycon-lametric-sky-key",
                                  owner="root", mode="0400", symlink=True)
        assert re.fullmatch(r"(?:[0-9a-df-np-sv-z]{32}-)?hsb1-lightycon-lametric-sky-key\.age", sky_file)
    required = {"service/farbspiel.py", "service/library.py", "service/house.py", "service/lights.py",
                "service/layout_overlay.py", "service/v3_runtime.py", "service/library_v3.py", "service/api_v3.py",
                "docs/ha-integration-profiles.json"}
    required.update("service/adapters/" + name + ".py" for name in (
        "__init__", "base", "ha_profiles", "ha_recovery", "home_assistant", "hue", "hue_dtls", "hue_stream", "lametric_sky",
        "lametric_sky_ha", "nanoleaf", "pendant", "wled", "wled_io"))
    assert set(result["producerFiles"]) == required, "production runtime closure"
    assert set(result["operatorFiles"]) == {"service/ha_route_check.py", "scripts/ha-route-check.py",
                                            "service/hue_binding_readout.py", "scripts/hue-binding-readout.py",
                                            "service/hue_stream_check.py", "scripts/hue-stream-commissioning-check.py",
                                            "service/nanoleaf_orientation_check.py", "scripts/nanoleaf-orientation-check.py",
                                            "service/nanoleaf_panel_readout.py", "scripts/nanoleaf-panel-readout.py"}
    assert service["environment"]["FARBSPIEL_V3_CONFIG_FILE"] == "/run/farbspiel-v3/runtime.json"
    assert result["v3Config"].endswith("-farbspiel-v3-config.json")
    assert result["v3Config"] in service["preStart"]
    assert 'if [ -f "$CREDENTIALS_DIRECTORY/hsb1-lightycon-ha-token" ]; then' in service["preStart"]
    assert 'install -m 0600 "$CREDENTIALS_DIRECTORY/hsb1-lightycon-ha-token" "$RUNTIME_DIRECTORY/ha-authority"' in service["preStart"]
    assert 'install -m 0600 "$CREDENTIALS_DIRECTORY/mqtt" "$RUNTIME_DIRECTORY/mqtt"' in service["preStart"]
    assert 'if [ -f "$CREDENTIALS_DIRECTORY/sky-key" ]; then' in service["preStart"]
    assert 'install -m 0600 "$CREDENTIALS_DIRECTORY/sky-key" "$RUNTIME_DIRECTORY/sky-key"' in service["preStart"]
    assert 'if [ ! -e "$v3StateDirectory/pendant-recovery" ]; then' in service["preStart"]
    assert 'mkdir -m 0700 "$v3StateDirectory/pendant-recovery"' in service["preStart"]
    assert 'if [ ! -e "$v3StateDirectory/hue-recovery" ]; then' in service["preStart"]
    assert 'mkdir -m 0700 "$v3StateDirectory/hue-recovery"' in service["preStart"]
    assert 'if [ ! -e "$v3StateDirectory/pendant-recovery/recovery.json" ]; then' in service["preStart"]
    assert "( umask 077; set -C; printf '{}' > \"$v3StateDirectory/pendant-recovery/recovery.json\" )" in service["preStart"]
    assert '"$RUNTIME_DIRECTORY/runtime.json"' in service["preStart"]
    assert 'set -eu' in service["preStart"]
    assert 'if [ ! -e "$v3StateDirectory/settings.json" ] && [ -f "$FARBSPIEL_STATE_DIRECTORY/settings.json" ]; then' in service["preStart"]
    readout = result["readout"]
    tool = readout["serviceConfig"]
    assert tool["Type"] == "oneshot" and tool["User"] == "farbspiel"
    assert tool["TimeoutStartSec"] == 30 and tool["TimeoutStopSec"] == 480
    assert tool["RuntimeDirectory"] == "farbspiel-hue-readout" and tool["RuntimeDirectoryMode"] == "0700"
    assert "RuntimeDirectoryPreserve" not in tool, "no DynamicUser runtime symlink or preservation"
    assert all(readout[key] == [] for key in ("wantedBy", "requiredBy", "wants", "requires", "conflicts"))
    assert not readout["timer"]
    for key in ("DynamicUser", "StateDirectory", "StateDirectoryMode", "RuntimeDirectoryMode",
                "UMask", "PrivateTmp", "PrivateDevices", "ProtectHome", "ProtectSystem", "ProtectKernelTunables",
                "ProtectKernelModules", "ProtectKernelLogs", "ProtectControlGroups", "NoNewPrivileges",
                "LockPersonality", "RestrictRealtime", "RestrictSUIDSGID", "RestrictAddressFamilies",
                "SystemCallArchitectures", "IPAddressDeny", "IPAddressAllow"):
        assert tool[key] == unit[key], key
    assert 'install -m 0600 ' + result["oneShotConfigs"]["farbspiel-hue-binding-readout"] + ' "$RUNTIME_DIRECTORY/hue-readout.json"' in readout["script"]
    assert len(set(result["oneShotConfigs"].values())) == 5
    assert "--light wz-hue-area" in readout["script"]
    assert '--output "$v3StateDirectory/hue-recovery/binding-candidates.json"' in readout["script"]
    assert "Type=oneshot" in readout["unit"] and "User=farbspiel" in readout["unit"]
    assert "RuntimeDirectory=farbspiel-hue-readout" in readout["unit"]
    assert "RuntimeDirectoryPreserve=yes" not in readout["unit"]
    ha_check = result["haCheck"]
    ha_tool = ha_check["serviceConfig"]
    assert ha_tool["Type"] == "oneshot" and ha_tool["User"] == "farbspiel"
    assert ha_tool["TimeoutStartSec"] == 480 and ha_tool["TimeoutStopSec"] == 480
    assert ha_tool["LoadCredential"] == ["hsb1-lightycon-ha-token"]
    assert ha_tool["RuntimeDirectory"] == "farbspiel-ha-route-check"
    assert "RuntimeDirectoryPreserve" not in ha_tool
    assert not any(key in ha_tool for key in ("Restart", "RemainAfterExit"))
    assert all(ha_check[key] == [] for key in ("wantedBy", "requiredBy", "wants", "requires", "conflicts"))
    assert ha_check["after"] == ["farbspiel.service"] and not ha_check["timer"]
    assert all(ha_tool[key] == value for key, value in tool.items()
               if key not in ("ExecStart", "TimeoutStartSec", "RuntimeDirectory")), "exact readout sandbox/state inheritance"
    assert '--light wz-canvas' in ha_check["script"]
    assert '--state-directory "$v3StateDirectory" --hold 3' in ha_check["script"]
    assert 'install -m 0600 "$CREDENTIALS_DIRECTORY/hsb1-lightycon-ha-token" "$RUNTIME_DIRECTORY/ha-authority"' in ha_check["script"]
    assert 'install -m 0600 ' + result["oneShotConfigs"]["farbspiel-ha-route-check"] + ' "$RUNTIME_DIRECTORY/ha-route-check.json"' in ha_check["script"]
    for setting in ("Type=oneshot", "User=farbspiel", "RuntimeDirectory=farbspiel-ha-route-check",
                    "LoadCredential=hsb1-lightycon-ha-token\n", "After=farbspiel.service"):
        assert setting in ha_check["unit"], setting
    stream = result["streamCheck"]
    tool = stream["serviceConfig"]
    assert stream["after"] == ["farbspiel.service"] and not stream["timer"]
    assert all(stream[key] == [] for key in ("wantedBy", "requiredBy", "wants", "requires", "conflicts"))
    assert "FARBSPIEL_HUE_STREAM_PHASE" not in stream["environment"]
    assert tool["RuntimeDirectory"] == "farbspiel-hue-stream-check" and tool["RuntimeDirectoryMode"] == "0700"
    assert all(key not in tool for key in ("Restart", "RemainAfterExit", "LoadCredential", "RuntimeDirectoryPreserve"))
    assert tool["TimeoutStartSec"] == 1800 and tool["TimeoutStopSec"] == 480, "OPS-1005 identify budget"
    assert {key: value for key, value in tool.items() if key not in ("ExecStart", "RuntimeDirectory", "TimeoutStartSec")} == {
        key: value for key, value in result["orientationCheck"]["serviceConfig"].items()
        if key not in ("ExecStart", "RuntimeDirectory", "TimeoutStartSec")}
    for fragment in ('phase not in ("foreign-active", "own-release", "identify")',
                     'seconds not in tuple(str(n) for n in range(1, 11))', 'sync != "1"',
                     'hue-stream-check-refused', 'Path("/run/farbspiel-hue-stream-check/candidates")'):
        assert fragment in stream["script"]
    assert result["oneShotConfigs"]["farbspiel-hue-stream-check"] in stream["script"]
    orientation = result["orientationCheck"]
    orientation_tool = orientation["serviceConfig"]
    assert {key: value for key, value in orientation_tool.items() if key not in ("ExecStart", "RuntimeDirectory")} == {
        key: value for key, value in ha_tool.items() if key not in ("ExecStart", "LoadCredential", "RuntimeDirectory")}
    assert orientation_tool["RuntimeDirectory"] == "farbspiel-orientation-check"
    assert "LoadCredential" not in orientation_tool
    assert all(orientation[key] == [] for key in ("wantedBy", "requiredBy", "wants", "requires", "conflicts"))
    assert orientation["after"] == ["farbspiel.service"] and not orientation["timer"]
    assert 'install -m 0600 ' + result["oneShotConfigs"]["farbspiel-nanoleaf-orientation-check"] + ' "$RUNTIME_DIRECTORY/nanoleaf-orientation-check.json"' in orientation["script"]
    assert 'FARBSPIEL_NANOLEAF_ORIENTATION_CONFIG+x' in orientation["script"]
    assert 'Path("/run/farbspiel-orientation-check/orientation-candidates")' in orientation["script"]
    assert 'orientation-candidate-refused' in orientation["script"]
    assert '--light wz-canvas' in orientation["script"]
    assert '--state-directory "$v3StateDirectory" --hold 20' in orientation["script"]
    assert "CREDENTIALS_DIRECTORY" not in orientation["script"]
    for setting in ("Type=oneshot", "User=farbspiel", "RuntimeDirectory=farbspiel-orientation-check", "After=farbspiel.service"):
        assert setting in orientation["unit"], setting
    assert "LoadCredential=" not in orientation["unit"]
    panel = result["panelReadout"]
    panel_tool = panel["serviceConfig"]
    assert {key: value for key, value in panel_tool.items() if key not in ("ExecStart", "RuntimeDirectory")} == {
        key: value for key, value in orientation_tool.items() if key not in ("ExecStart", "RuntimeDirectory")}
    assert panel_tool["RuntimeDirectory"] == "farbspiel-panel-readout" and panel_tool["RuntimeDirectoryMode"] == "0700"
    assert "RuntimeDirectoryPreserve" not in panel_tool
    assert all(panel[key] == [] for key in ("wantedBy", "requiredBy", "wants", "requires", "conflicts"))
    assert panel["after"] == ["farbspiel.service"] and not panel["timer"]
    assert 'install -m 0600 ' + result["oneShotConfigs"]["farbspiel-nanoleaf-panel-readout"] + ' "$RUNTIME_DIRECTORY/nanoleaf-panel-readout.json"' in panel["script"]
    assert 'if [ ! -e "$v3StateDirectory/canvas-review" ]; then' in panel["script"]
    assert 'mkdir -m 0700 "$v3StateDirectory/canvas-review"' in panel["script"]
    assert '--light wz-canvas' in panel["script"]
    assert '--state-directory "$v3StateDirectory"' in panel["script"]
    assert '--output "$v3StateDirectory/canvas-review/wz-canvas-panels.json"' in panel["script"]
    assert not re.search(r'CREDENTIALS_DIRECTORY|FARBSPIEL_NANOLEAF_ORIENTATION_CONFIG|\bsystemctl\b', panel["script"])
    for setting in ("Type=oneshot", "User=farbspiel", "RuntimeDirectory=farbspiel-panel-readout", "After=farbspiel.service"):
        assert setting in panel["unit"], setting
    assert "LoadCredential=" not in panel["unit"]
    assert "RuntimeDirectoryPreserve=yes" not in panel["unit"]
    assert unit["DynamicUser"] is True
    assert unit["StateDirectory"] == "farbspiel"
    assert unit["StateDirectoryMode"] == "0700" and unit["UMask"] == "0077"
    assert unit["ProtectSystem"] == "strict" and unit["IPAddressDeny"] == "any"
    assert unit["TimeoutStopSec"] == 10
    assert unit["Restart"] == "on-failure"
    assert unit["SystemCallArchitectures"] == "native"
    allowed = {"127.0.0.0/8", "::1/128", "192.168.1.0/24", "100.64.0.0/10"}
    assert set(unit["IPAddressAllow"]) == allowed
    assert set(unit["RestrictAddressFamilies"]) == {"AF_INET", "AF_INET6"}
    for option in ("PrivateTmp", "PrivateDevices", "ProtectHome", "ProtectKernelTunables",
                   "ProtectKernelModules", "ProtectKernelLogs", "ProtectControlGroups", "NoNewPrivileges",
                   "LockPersonality", "RestrictRealtime", "RestrictSUIDSGID"):
        assert unit[option] is True, option
    environment = service["environment"]
    assert environment["FARBSPIEL_LISTEN_ADDRESSES"] == "127.0.0.1,192.168.1.101,100.64.0.7"
    assert environment["FARBSPIEL_PORT"] == "8766"
    assert environment.get("FARBSPIEL_V3_ENABLED") == ("1" if v3_enabled else None)
    assert "LIGHTYCON_HUE_STREAM_COMMISSIONED" not in environment, "Hue commissioning absent with v3 off or on"
    assert "LIGHTYCON_HUE_STREAM_COMMISSIONED=" not in result["unit"]
    assert "FARBSPIEL_MQTT_HOST" not in environment
    assert "LIGHTYCON_HUE_STREAM_COMMISSIONED" not in environment
    expected_environment = {
        "PYTHONUNBUFFERED": "1",
        "FARBSPIEL_ALLOWED_HOSTS": "127.0.0.1,192.168.1.101,100.64.0.7,localhost,hsb1,hsb1.lan",
        "FARBSPIEL_ALLOWED_NETWORKS": "127.0.0.0/8,::1/128,192.168.1.0/24,100.64.0.0/10",
        "FARBSPIEL_TOPIC_UP": "z2m/ez/light/ensis-up",
        "FARBSPIEL_TOPIC_DOWN": "z2m/ez/light/ensis-down",
        "FARBSPIEL_STATE_DIRECTORY": "/var/lib/farbspiel",
    }
    for key, value in expected_environment.items():
        assert environment[key] == value, key
    ssl, crypto = (environment[key] for key in ("LIGHTYCON_LIBSSL", "LIGHTYCON_LIBCRYPTO"))
    assert re.fullmatch(r"/nix/store/[0-9a-z]{32}-[^/]+/lib/libssl\.so\.3", ssl)
    assert crypto == str(Path(ssl).with_name("libcrypto.so.3")), "same OpenSSL library output"
    for key in ("LIGHTYCON_LIBSSL", "LIGHTYCON_LIBCRYPTO"):
        assert key + "=" + environment[key] in result["unit"]
    for key, name in (("FARBSPIEL_PAGE_FILE", "farbspiel-page.html"),
                      ("FARBSPIEL_SCENE_FILE", "farbspiel-scene.js")):
        assert re.fullmatch(r"/nix/store/[0-9a-z]{32}-" + re.escape(name), environment[key]), key
        assert key + "=" + environment[key] in result["unit"], key
    assert "network-online.target" in service["wants"] and "tailscaled.service" in service["after"]
    assert service["wantedBy"] == ["multi-user.target"]
    assert result["firewall"]["enable"] is False and 8766 in result["firewall"]["allowedTCPPorts"]
    assert "IPAddressDeny=any" in result["unit"]
    assert all(peer in result["unit"] for peer in allowed)
    assert "LoadCredential=mqtt:/run/agenix/hsb1-mqtt-client-env" in result["unit"]
    assert ("LoadCredential=hsb1-lightycon-ha-token\n" in result["unit"]) == v3_enabled
    assert ("LoadCredential=sky-key:hsb1-lightycon-lametric-sky-key\n" in result["unit"]) == (v3_enabled and sky_present)
    assert ("FARBSPIEL_V3_ENABLED=1" in result["unit"]) == v3_enabled
    assert "RuntimeDirectory=farbspiel-v3" in result["unit"] and "RuntimeDirectoryMode=0700" in result["unit"]
    assert all("ExecStartPre=" + command in result["unit"] for command in prestart_commands)
    assert result["pahoVersion"].split(".")[0] == "2", "review callback API on Paho major change"
    assert result["imported"] and result["monitored"]
    assert result["http"] == "http://127.0.0.1:8766/"

source = os.environ.get("FARBSPIEL_TEST_NIXPKGS")
def evaluate_variant(v3_enabled, secrets_dir):
    arguments = '{ v3Enabled = ' + ('true' if v3_enabled else 'false') + '; '
    arguments += 'skySecretsDir = builtins.toPath ' + json.dumps(str(secrets_dir)) + '; '
    if source:
        arguments += 'nixpkgs = builtins.toPath ' + json.dumps(source) + '; '
    arguments += '}'
    return evaluate(["--impure", "--expr", "import ./tests/farbspiel-eval.nix " + arguments])

with tempfile.TemporaryDirectory(prefix="ops967-eval-") as temporary:
    absent, present = (Path(temporary) / name for name in ("absent", "present"))
    absent.mkdir()
    present.mkdir()
    # Synthetic presence marker only; no real ciphertext is read or written.
    (present / "hsb1-lightycon-lametric-sky-key.age").touch()
    variants = {}
    for v3_enabled in (False, True):
        for sky_present, directory in ((False, absent), (True, present)):
            result = evaluate_variant(v3_enabled, directory)
            verify(result, v3_enabled=v3_enabled, sky_present=sky_present)
            variants[v3_enabled, sky_present] = result
    disabled, enabled = variants[False, False], variants[True, False]
    # Adding the secret changes no disabled-v3 unit settings. With v3 enabled,
    # its credential mapping is the only service change.
    assert variants[False, True]["service"] == disabled["service"]
    future = variants[True, True]["service"]
    assert future == dict(enabled["service"], serviceConfig=dict(
        enabled["service"]["serviceConfig"], LoadCredential=[
            *enabled["service"]["serviceConfig"]["LoadCredential"],
            "sky-key:hsb1-lightycon-lametric-sky-key"]))
assert enabled["service"]["environment"] == dict(disabled["service"]["environment"], FARBSPIEL_V3_ENABLED="1")
print("T134: v3 off/on x Sky absent/present verified; absent omits the declaration and mapping, HA unchanged")
print("T134: scoped NixOS unit, credential, firewall, import and status checks passed; paho-mqtt " + enabled["pahoVersion"])
if sys.argv[2] == "--module-only":
    print("T134: full hsb1 flake evaluation explicitly omitted (--module-only); required before release")
else:
    projection = '''system: {
      source = { inherit (system.config.system.build.farbspielProducer.src) rev outputHash; };
      service = { inherit (system.config.systemd.services.farbspiel)
        serviceConfig environment wants after wantedBy preStart; };
      readout = {
        inherit (system.config.systemd.services.farbspiel-hue-binding-readout)
          serviceConfig script wantedBy requiredBy wants requires conflicts;
        unit = system.config.systemd.units."farbspiel-hue-binding-readout.service".text;
        timer = system.config.systemd.timers ? farbspiel-hue-binding-readout;
      };
      haCheck = {
        inherit (system.config.systemd.services.farbspiel-ha-route-check)
          serviceConfig script after wantedBy requiredBy wants requires conflicts;
        unit = system.config.systemd.units."farbspiel-ha-route-check.service".text;
        timer = system.config.systemd.timers ? farbspiel-ha-route-check;
      };
      streamCheck = {
        inherit (system.config.systemd.services.farbspiel-hue-stream-check)
          serviceConfig script environment after wantedBy requiredBy wants requires conflicts;
        unit = system.config.systemd.units."farbspiel-hue-stream-check.service".text;
        timer = system.config.systemd.timers ? farbspiel-hue-stream-check;
      };
      orientationCheck = {
        inherit (system.config.systemd.services.farbspiel-nanoleaf-orientation-check)
          serviceConfig script after wantedBy requiredBy wants requires conflicts;
        unit = system.config.systemd.units."farbspiel-nanoleaf-orientation-check.service".text;
        timer = system.config.systemd.timers ? farbspiel-nanoleaf-orientation-check;
      };
      panelReadout = {
        inherit (system.config.systemd.services.farbspiel-nanoleaf-panel-readout)
          serviceConfig script after wantedBy requiredBy wants requires conflicts;
        unit = system.config.systemd.units."farbspiel-nanoleaf-panel-readout.service".text;
        timer = system.config.systemd.timers ? farbspiel-nanoleaf-panel-readout;
      };
      producerFiles = system.config.system.build.farbspielProducer.runtimeFiles;
      operatorFiles = system.config.system.build.farbspielProducer.operatorFiles;
      v3Config = toString system.config.system.build.farbspielV3Config;
      oneShotConfigs = system.pkgs.lib.mapAttrs (_: value: toString value) system.config.system.build.farbspielOneShotConfigs;
      haSecret = {
        inherit (system.config.age.secrets.hsb1-lightycon-ha-token) path owner mode symlink;
        fileName = builtins.baseNameOf system.config.age.secrets.hsb1-lightycon-ha-token.file;
      };
      skySecret = if system.config.age.secrets ? hsb1-lightycon-lametric-sky-key then {
        inherit (system.config.age.secrets.hsb1-lightycon-lametric-sky-key) path owner mode symlink;
        fileName = builtins.baseNameOf system.config.age.secrets.hsb1-lightycon-lametric-sky-key.file;
      } else null;
      unit = system.config.systemd.units."farbspiel.service".text;
      unitName = system.config.systemd.units."farbspiel.service".name;
      firewall = { inherit (system.config.networking.firewall) enable allowedTCPPorts; };
      pahoVersion = system.pkgs.python3Packages.paho-mqtt.version;
      imported = builtins.elem "farbspiel.service" (builtins.attrNames system.config.systemd.units);
      monitored = builtins.elem "farbspiel.service" system.config.services.hostdash.status.units;
      http = system.config.services.hostdash.status.httpProbes.farbspiel;
    }'''
    full = evaluate([str(repo) + "#nixosConfigurations.hsb1", "--apply", projection])
    # The full hsb1 evaluation is production: verify it with the module's own binding.
    production_bindings = re.findall(r"^[ \t]*v3Enabled = (true|false);$",
                                     (repo / "hosts/hsb1/farbspiel.nix").read_text(), re.M)
    assert len(production_bindings) == 1, "one production v3 binding"
    production_v3 = production_bindings[0] == "true"
    verify(full, v3_enabled=production_v3,
           sky_present=(Path(sys.argv[3]) / "hsb1-lightycon-lametric-sky-key.age").exists())
    scoped = enabled if production_v3 else disabled
    assert (scoped["service"]["environment"]["FARBSPIEL_SCENE_FILE"]
            == full["service"]["environment"]["FARBSPIEL_SCENE_FILE"]), "scoped and hsb1 scene derivations differ"
    print("T134: full hsb1 flake evaluation and matching scoped scene passed (no build)")
PY
