#!/usr/bin/env bash
# OPS-805/OPS-890: legacy fixture regressions and production v2 pin/unit checks.
# Local Python/page/fake tests intentionally retain the v1.1 fixture files;
# they do not prove upstream v2 behaviour. CI evaluates the production module.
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
PYTHONDONTWRITEBYTECODE=1 python3 - "$repo" <<'PY'
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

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
assert 'rev = "3c4b79d07fc85dbba247c902ec3668d01d08bdf3";' in packaging, "producer revision"
assert 'hash = "sha256-JEVCI2WN2neVTXbM5sNfCaGL5VNFcEun18fe8LGPk8w=";' in packaging, "producer hash"
assert 'install -Dm444 ${lightycon}/service/farbspiel.py "$out/service/farbspiel.py"' in packaging
assert 'install -m444 ${lightycon}/service/library.py "$out/service/library.py"' in packaging
assert 'cp ${lightycon}/service/farbspiel-page.html "$out"' in packaging, "production v2 page"
assert '${./farbspiel.py}' not in packaging and 'args.farbspielPage' not in packaging
assert 'system.build.farbspielScene = scene;' in packaging, "scene derivation exposure"
evaluation = (repo / "tests/farbspiel-eval.nix").read_text()
assert "specialArgs.farbspielScene" not in evaluation, "CI must use the production scene"
assert re.search(r"if sceneOnly then\s+system.config.system.build.farbspielScene", evaluation), "scene-only build"
workflow = (repo / ".github/workflows/check.yml").read_text()
assert 'run: nix-build tests/farbspiel-eval.nix --arg sceneOnly true --no-out-link' in workflow, "CI scene build"
print("T134: pinned v2 siblings/page/scene, three hash, bundle flags/checker and CI wiring verified")
PY

nix-instantiate --parse "${repo}/hosts/hsb1/farbspiel.nix" >/dev/null
nix-instantiate --parse "${repo}/tests/farbspiel-eval.nix" >/dev/null
if [ "$mode" = "--local-only" ]; then
  printf 'T134: offline tests, page and Nix parse checks passed; NixOS evaluation omitted (required before release)\n'
  exit 0
fi

PYTHONDONTWRITEBYTECODE=1 python3 - "$repo" "$mode" <<'PY'
import json
import os
from pathlib import Path
import subprocess
import sys

repo = Path(sys.argv[1])
def evaluate(arguments):
    result = subprocess.run(["nix", "eval", "--offline", "--no-write-lock-file", "--json", *arguments],
                            cwd=repo, text=True, capture_output=True)
    if result.returncode:
        sys.stderr.write(result.stderr)
        raise SystemExit(result.returncode)
    return json.loads(result.stdout)

def verify(result):
    service = result["service"]
    unit = service["serviceConfig"]
    assert result["unitName"] == "farbspiel.service"
    assert unit["ExecStart"].endswith("-farbspiel-producer/service/farbspiel.py") and "/bin/python3 " in unit["ExecStart"]
    assert result["source"] == {
        "rev": "3c4b79d07fc85dbba247c902ec3668d01d08bdf3",
        "outputHash": "sha256-JEVCI2WN2neVTXbM5sNfCaGL5VNFcEun18fe8LGPk8w=",
    }
    assert unit["LoadCredential"] == ["mqtt:/run/agenix/hsb1-mqtt-client-env"]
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
    assert "FARBSPIEL_V3_ENABLED" not in environment
    assert "FARBSPIEL_MQTT_HOST" not in environment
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
    import re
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
    assert result["pahoVersion"].split(".")[0] == "2", "review callback API on Paho major change"
    assert result["imported"] and result["monitored"]
    assert result["http"] == "http://127.0.0.1:8766/"

source = os.environ.get("FARBSPIEL_TEST_NIXPKGS")
arguments = '{ nixpkgs = builtins.toPath ' + json.dumps(source) + '; }' if source else '{}'
result = evaluate(["--impure", "--expr", "import ./tests/farbspiel-eval.nix " + arguments])
verify(result)
print("T134: scoped NixOS unit, credential, firewall, import and status checks passed; paho-mqtt " + result["pahoVersion"])
if sys.argv[2] == "--module-only":
    print("T134: full hsb1 flake evaluation explicitly omitted (--module-only); required before release")
else:
    projection = '''system: {
      source = { inherit (system.config.system.build.farbspielProducer.src) rev outputHash; };
      service = { inherit (system.config.systemd.services.farbspiel)
        serviceConfig environment wants after wantedBy; };
      unit = system.config.systemd.units."farbspiel.service".text;
      unitName = system.config.systemd.units."farbspiel.service".name;
      firewall = { inherit (system.config.networking.firewall) enable allowedTCPPorts; };
      pahoVersion = system.pkgs.python3Packages.paho-mqtt.version;
      imported = builtins.elem "farbspiel.service" (builtins.attrNames system.config.systemd.units);
      monitored = builtins.elem "farbspiel.service" system.config.services.hostdash.status.units;
      http = system.config.services.hostdash.status.httpProbes.farbspiel;
    }'''
    full = evaluate([str(repo) + "#nixosConfigurations.hsb1", "--apply", projection])
    verify(full)
    assert (result["service"]["environment"]["FARBSPIEL_SCENE_FILE"]
            == full["service"]["environment"]["FARBSPIEL_SCENE_FILE"]), "scoped and hsb1 scene derivations differ"
    print("T134: full hsb1 flake evaluation and matching scoped scene passed (no build)")
PY
