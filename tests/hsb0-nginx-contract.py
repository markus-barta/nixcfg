#!/usr/bin/env python3
"""OPS-774: render hsb0's mounted nginx configs, validate scope, routes and CSP."""

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--static-only", action="store_true", help="check config/JS contracts; explicitly skip native nginx validation")
args = parser.parse_args()


def read(path):
    return (ROOT / path).read_text()


def blocks(text, directive, unique=True):
    """Read balanced nginx blocks, ignoring braces inside strings/comments."""
    tokens = re.findall(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|#[^\n]*|[{};]|[^\s{};]+', text)
    tokens = [token for token in tokens if not token.startswith("#")]
    result = []
    for i, token in enumerate(tokens):
        if token != directive:
            continue
        opening = tokens.index("{", i)
        depth = 1
        closing = opening + 1
        while depth:
            depth += (tokens[closing] == "{") - (tokens[closing] == "}")
            closing += 1
        result.append((" ".join(tokens[i + 1:opening]), " ".join(tokens[opening + 1:closing - 1])))
    return dict(result) if unique else result


def check_proxy_contract(config):
    """Freeze the pre-OPS-774 peer/header contract, separately for every location."""
    # OPS-1013 must append its listener without changing either LAN block's bytes.
    lan, marker, _ = config.partition("\n# OPS-1013:")
    assert marker and hashlib.sha256(lan.encode()).hexdigest() == (
        "0662be9a0de44dac51d9645eda5042dbcba6d2b037d181b38ce666be23916e4e"
    ), "LAN nginx blocks changed"
    servers = [body for _, body in blocks(config, "server", unique=False)]
    assert len(servers) == 3
    server, short, tailnet = servers
    assert re.findall(r"\bserver_name\s+([^;]+?)\s*;", server) == ["hausnetz.lan"]
    assert re.findall(r"\bserver_name\s+([^;]+?)\s*;", short) == ["hausnetz"]
    locations = blocks(server, "location")
    upstreams = {
        "/": "http://host.docker.internal:8377/",
        "= /api/import": "http://host.docker.internal:8377/api/import",
        "= /ops": None,
        "/ops/": None,
        "@hausnetz_ops_redirect": None,
    }
    assert set(locations) == set(upstreams)
    # Both former proxy locations sent these exact headers. X-Real-IP and
    # Upgrade were absent: preserve their absence, and keep Connection empty
    # for HTTP/1.1 SSE rather than introducing a WebSocket upgrade.
    headers = [
        ("Connection", '""'),
        ("Host", "$host"),
        ("X-Forwarded-For", "$proxy_add_x_forwarded_for"),
        ("X-Forwarded-Proto", "$scheme"),
    ]
    header_pattern = r"\bproxy_set_header\s+(\S+)\s+([^;]+?)\s*;"
    upstream_pattern = r"\bproxy_pass\s+([^;]+?)\s*;"
    for path, upstream in upstreams.items():
        body = locations[path]
        assert re.findall(header_pattern, body) == (headers if upstream else []), path
        assert re.findall(upstream_pattern, body) == ([upstream] if upstream else []), path
        if upstream:
            for directive in ("proxy_http_version 1.1 ;", "proxy_buffering off ;", "proxy_cache off ;"):
                assert directive in body, (path, directive)
    # No server-scope overrides or includes may silently change inheritance.
    assert len(re.findall(header_pattern, server)) == 2 * len(headers)
    assert len(re.findall(upstream_pattern, server)) == 2
    assert not re.search(r"\binclude\s", server)
    ops_redirect = locations["@hausnetz_ops_redirect"]
    # Scope the write-preserving guard to this location: the short-host guard
    # must never hide its removal or a change to the methods that reach 301.
    assert blocks(ops_redirect, "if", unique=False)[0] == (
        "($request_method !~ ^(GET|HEAD)$)",
        "rewrite ^/ops(?:/(.*))?$ /$1 last ;",
    )
    # Rendering collapses these onto a Unix socket, so freeze both real listeners.
    assert re.findall(r"\blisten\s+([^;]+?)\s*;", short) == ["80", "[::]:80"]
    short_locations = blocks(short, "location")
    assert set(short_locations) == {"/", "@hausnetz_short_redirect"}
    assert short_locations["/"] == 'allow 192.168.1.0/24 ; deny all ; try_files "" @hausnetz_short_redirect ;'
    target = short_locations["@hausnetz_short_redirect"]
    assert 'if ($request_method !~ ^(GET|HEAD)$) { return 404 ; }' in target
    assert target.endswith("return 301 http://hausnetz.lan$request_uri ;")
    assert not re.search(r"\b(?:proxy_pass|include)\s", short)
    for header in (
        'Cache-Control "no-store"',
        'X-Robots-Tag "noindex, nofollow"',
        'Referrer-Policy "no-referrer"',
        'Content-Security-Policy "default-src \'none\'; base-uri \'none\'; form-action \'none\'; frame-ancestors \'none\'"',
    ):
        assert f"add_header {header} always ;" in target

    # The tailnet listener has only a root proxy, never the LAN legacy routes.
    assert re.findall(r"\blisten\s+([^;]+?)\s*;", tailnet) == ["8378"]
    assert re.findall(r"\bserver_name\s+([^;]+?)\s*;", tailnet) == ["_"]
    tailnet_locations = blocks(tailnet, "location", unique=False)
    assert len(tailnet_locations) == 1 and tailnet_locations[0][0] == "/"
    root = tailnet_locations[0][1]
    assert re.findall(r"\b(allow|deny)\s+([^;]+?)\s*;", root) == [
        ("allow", "172.18.0.1"), ("deny", "all"),
    ]
    # Host keeps the port so hausnetz's same-origin check (Origin == "http://" + Host) passes
    # for http://100.64.0.6:8378; every other directive matches the LAN root proxy.
    assert root.count("proxy_set_header Host $host:8378 ;") == 1
    assert root == locations["/"].replace(
        "allow 192.168.1.0/24 ;",
        "allow 172.18.0.1 ;",
        1,
    ).replace("proxy_set_header Host $host ;", "proxy_set_header Host $host:8378 ;", 1), (
        "tailnet must preserve the LAN root proxy directives, with Host $host:8378"
    )
    assert tailnet == f"listen 8378 ; server_name _ ; location / {{ {root} }}"


def check_home_ports(home):
    """OPS-1013: no wildcard/LAN/IPv6/alternate publication of the tailnet listener."""
    assert home["ports"] == ["80:80", "100.64.0.6:8378:8378"]


def check_board_cache(config):
    locations = blocks(config, "location")
    root = locations["/"]
    assert not blocks(root, "location"), "board root must not contain nested locations"
    for directive in ("etag off ;", "if_modified_since off ;",
                      'add_header Cache-Control "no-store" always ;'):
        assert directive in root, directive
    assert 'add_header Cache-Control "no-store" always ;' in locations["/status/"]


shared = read("modules/files/hostdash-nginx.conf")
check_board_cache(shared)
# Each directive must be in the board root, not merely elsewhere in the file.
cache_mutants = []
for directive in ("etag off;", "if_modified_since off;",
                  'add_header Cache-Control "no-store" always;'):
    removed = shared.replace(directive, "", 1)
    cache_mutants.append((f"removed {directive}", removed))
    cache_mutants.append((f"moved {directive}", removed.replace(
        "location /status/ {", f"location /status/ {{\n        {directive}", 1)))
cache_mutants.append(("no-cache instead of no-store", shared.replace(
    'Cache-Control "no-store"', 'Cache-Control "no-cache"', 1)))
for label, changed in cache_mutants:
    try:
        check_board_cache(changed)
    except AssertionError:
        pass
    else:
        raise AssertionError(f"board cache checker accepted {label}")
print("OPS-784 board cache scope/status contract and 7 cache mutants: OK", flush=True)
app = (ROOT / "hosts/hsb0/docker/hsb0-home-hausnetz.conf").read_bytes().decode()
check_proxy_contract(app)
ops_guard = """if ($request_method !~ ^(GET|HEAD)$) {
            rewrite ^/ops(?:/(.*))?$ /$1 last;
        }"""
short_access = """server_name  hausnetz;

    location / {
        allow 192.168.1.0/24;
        deny all;"""
short_guard = """if ($request_method !~ ^(GET|HEAD)$) {
            return 404;
        }"""
# Negative fixtures ensure header/peer drift cannot pass the contract checker.
for before, after in (
    ("proxy_set_header Host $host;", "proxy_set_header Host $proxy_host;"),
    ("proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;", ""),
    ("proxy_set_header X-Forwarded-Proto $scheme;", "proxy_set_header X-Forwarded-Proto https;"),
    ('proxy_set_header Connection "";', 'proxy_set_header Connection "upgrade";'),
    ('proxy_set_header Connection "";', 'proxy_set_header Connection ""; proxy_set_header Upgrade $http_upgrade;'),
    ("proxy_set_header Host $host;", "proxy_set_header Host $host; proxy_set_header X-Real-IP $remote_addr;"),
    ("host.docker.internal:8377/api/import;", "host.docker.internal:8378/api/import;"),
    ("host.docker.internal:8377/;", "127.0.0.1:8377/;"),
    ("server_name  hausnetz.lan;", "server_name  hausnetz.lan hausnetz;"),
    ("http://hausnetz.lan$request_uri;", "http://hausnetz.lan/;"),
    ("http://hausnetz.lan$request_uri;", "http://hausnetz.lan$uri;"),
    # App legacy POST protection: remove, widen, or always match the guard.
    (ops_guard, ""),
    (ops_guard, ops_guard.replace("GET|HEAD", "GET|HEAD|POST")),
    (ops_guard, ops_guard.replace("!~ ^(GET|HEAD)$", "~ ^")),
    # Target the short vhost only; the app retains its own access/method rules.
    (short_access, short_access.replace("allow 192.168.1.0/24;\n        deny all;", "")),
    (short_guard, short_guard.replace("GET|HEAD", "GET|HEAD|POST")),
    ("listen  [::]:80;\n    server_name  hausnetz;", "server_name  hausnetz;"),
):
    assert before in app
    try:
        check_proxy_contract(app.replace(before, after, 1))
    except AssertionError:
        pass
    else:
        raise AssertionError(f"proxy contract accepted drift: {after!r}")

# Mutate only the new server so a LAN regression cannot mask a missing check.
lan, marker, tailnet = app.partition("\n# OPS-1013:")
tailnet_mutants = (
    ("listen       8378;", "listen 80;"),
    ("listen       8378;", "listen 8378; listen [::]:8378;"),
    ("server_name  _;", "server_name hausnetz.lan;"),
    ("allow 172.18.0.1;", "allow 172.18.0.0/16;"),
    ("allow 172.18.0.1;", "allow 100.64.0.0/10;"),
    ("allow 172.18.0.1;", "allow 172.18.0.2;"),
    ("allow 172.18.0.1;", ""),
    ("deny all;", "allow all;"),
    ("allow 172.18.0.1;", "deny all; allow 172.18.0.1;"),
    ("deny all;", "allow 192.168.1.0/24; deny all;"),
    ("location / {", "location = /api/import {"),
    ("location / {", "location = /ops { return 200; } location / {"),
    ("proxy_pass http://host.docker.internal:8377/;", "proxy_pass http://host.docker.internal:8378/;"),
    ("proxy_set_header Host $host:8378;", "proxy_set_header Host $proxy_host;"),
    ("proxy_set_header Host $host:8378;", "proxy_set_header Host $host;"),
    ("proxy_set_header Host $host:8378;", "proxy_set_header Host $http_host;"),
    ("proxy_set_header Host $host:8378;", "proxy_set_header Host $host:$server_port;"),
    ('proxy_set_header Connection "";', 'proxy_set_header Connection "upgrade";'),
    ("proxy_buffering off;", "proxy_buffering on;"),
    ("proxy_cache off;", ""),
    ("proxy_read_timeout 1h;", "proxy_read_timeout 1m;"),
    ("proxy_hide_header Cache-Control;", ""),
    ('add_header Cache-Control "no-store" always;', ""),
    ('add_header X-Robots-Tag "noindex, nofollow" always;', ""),
    ('add_header Referrer-Policy "no-referrer" always;', ""),
    ("client_max_body_size 13m;", "client_max_body_size 257m;"),
)
for before, after in tailnet_mutants:
    assert before in tailnet, before
    try:
        check_proxy_contract(lan + marker + tailnet.replace(before, after, 1))
    except AssertionError:
        pass
    else:
        raise AssertionError(f"tailnet proxy contract accepted drift: {after!r}")
redirect = read("hosts/hsb0/docker/hsb0-home-hausnetz-redirect.conf")
extras = {
    name: read(f"hosts/hsb0/docker/hsb0-home-{name}.conf")
    for name in ("inflight", "videos", "fleet", "hausnetz-redirect")
}
assert extras["hausnetz-redirect"] == redirect
module = read("modules/hostdash-status.nix")
assert 'environment.etc."hostdash-nginx.conf".source = ./files/hostdash-nginx.conf;' in module
assert not (ROOT / "hosts/hsb0/docker/front-page-nginx.conf").exists()

# Evaluate the actual compose volumes and their declared /etc sources offline.
# The shared module's source is asserted above; any host override takes precedence.
spec = json.loads(subprocess.check_output([
    "nix-instantiate", "--eval", "--strict", "--json", "--expr", r'''
let
  home = (import ./hosts/hsb0/docker/compose-spec.nix).services.hsb0-home;
  host = import ./hosts/hsb0/configuration.nix {
    pkgs = {}; config = {}; inputs = {}; lib.mkBefore = x: x;
  };
  mounts = builtins.filter (v: builtins.match "/etc/[^:]+:/etc/nginx/.*" v != null) home.volumes;
  sourceFor = v: let
    source = builtins.head (builtins.split ":" v);
    name = builtins.substring 5 (builtins.stringLength source - 5) source;
  in {
    name = source;
    value = toString (if name == "hostdash-nginx.conf" then
      host.environment.etc.${name}.source or ./modules/files/hostdash-nginx.conf
    else host.environment.etc.${name}.source);
  };
in { inherit home; sources = builtins.listToAttrs (map sourceFor mounts); }
''',
], cwd=ROOT, text=True))
check_home_ports(spec["home"])
port_mutants = (
    ["80:80"],
    ["80:80", "8378:8378"],
    ["80:80", "0.0.0.0:8378:8378"],
    ["80:80", "192.168.1.99:8378:8378"],
    ["80:80", "[::]:8378:8378"],
    ["80:80", "100.64.0.6:8378:8377"],
    ["80:80", "100.64.0.6:8378:8378", "8378:8378"],
    ["80:80", "100.64.0.6:8378:8378", "0.0.0.0:8378:8378"],
    ["80:80", "100.64.0.6:8378:8378", {"target": 8378, "published": 8378}],
)
for ports in port_mutants:
    try:
        check_home_ports(dict(spec["home"], ports=ports))
    except AssertionError:
        pass
    else:
        raise AssertionError(f"tailnet port checker accepted drift: {ports!r}")
print(f"OPS-1013 unchanged LAN bytes, tailnet root/allow-list/proxy and {len(tailnet_mutants)} nginx/{len(port_mutants)} port mutants: OK", flush=True)
sources = {source: Path(path).read_text() for source, path in spec["sources"].items()}


def mounted_configs(volumes):
    configs = {}
    for volume in volumes:
        source, destination, mode = volume.split(":")
        if not destination.startswith("/etc/nginx/"):
            continue
        assert mode == "ro" and destination not in configs, volume
        configs[destination] = sources[source]
    return configs


def check_layout(configs):
    assert set(configs) == {
        "/etc/nginx/conf.d/default.conf", "/etc/nginx/conf.d/hausnetz.conf",
        *(f"/etc/nginx/hostdash-extra/{name}.conf" for name in extras),
    }, sorted(configs)
    assert configs["/etc/nginx/conf.d/default.conf"] == shared
    vhost = configs["/etc/nginx/conf.d/hausnetz.conf"]
    assert not re.search(r"\blisten\s+[^;]*\bdefault_server\b", vhost)
    check_proxy_contract(vhost)
    for name, content in extras.items():
        assert configs[f"/etc/nginx/hostdash-extra/{name}.conf"] == content


volumes = spec["home"]["volumes"]
configs = mounted_configs(volumes)
check_layout(configs)
nested = mounted_configs(volumes + [
    "/etc/hsb0-home-hausnetz.conf:/etc/nginx/hostdash-extra/hausnetz.conf:ro",
])
extra_config = mounted_configs(volumes + [
    "/etc/hsb0-home-hausnetz.conf:/etc/nginx/conf.d/unexpected.conf:ro",
])
default_app = dict(configs)
default_app["/etc/nginx/conf.d/hausnetz.conf"] = re.sub(r"listen\s+80;", "listen 80 default_server;", app, count=1)
default_short = dict(configs)
default_short["/etc/nginx/conf.d/hausnetz.conf"] = app.replace("server_name  hausnetz;", "listen 80 default_server; server_name hausnetz;", 1)
assert default_app != configs
for label, changed in (("nested server", nested), ("extra conf.d", extra_config), ("app default_server", default_app), ("short default_server", default_short)):
    try:
        check_layout(changed)
    except AssertionError:
        pass
    else:
        raise AssertionError(f"mount/layout checker accepted {label}")

# Static declaration checks; actual Host selection is tested by native nginx
# below, rather than by selecting a server in Python from its own server_name.
assert list(blocks(shared, "server")) == [""]
assert [name for name, _ in blocks(app, "server", unique=False)] == ["", "", ""]
assert re.search(r"server_name\s+_;", shared)
assert re.search(r"server_name\s+hausnetz\.lan;", app)
assert re.search(r"server_name\s+hausnetz;", app)
locations = blocks(shared, "location")
assert "try_files $uri $uri/ =404 ;" in locations["/"]
assert re.search(r"root\s+/usr/share/nginx/html;", shared)
assert "proxy_pass" not in shared
assert "alias /srv/hostdash-status/ ;" in locations["/status/"]
assert "include /etc/nginx/hostdash-extra/*.conf;" in shared
for route in ("inflight", "videos", "fleet"):
    assert f"/{route}/" in blocks(extras[route], "location")

redirect_locations = blocks(redirect, "location")
for path in ("= /hostdash", "= /hostdash/"):
    assert 'try_files "" @hostdash_redirect ;' in redirect_locations[path]
hostdash_redirect = redirect_locations["@hostdash_redirect"]
assert 'if ($request_method !~ ^(GET|HEAD)$) { return 404 ; }' in hostdash_redirect
assert "absolute_redirect off ;" in hostdash_redirect
assert "return 301 / ;" in hostdash_redirect
for path in ("= /ops", "/ops/"):
    assert 'try_files "" @hausnetz_legacy_redirect ;' in redirect_locations[path]
legacy = redirect_locations["@hausnetz_legacy_redirect"]
assert 'if ($request_method !~ ^(GET|HEAD)$) { return 404 ; }' in legacy
assert 'if ($request_uri ~ "^/ops(?:/)?(.*)$" ) { return 301 http://hausnetz.lan/$1 ; }' in legacy
assert legacy.endswith("return 404 ;")
for path in ("= /hausnetz", "= /hausnetz/"):
    assert 'try_files "" @hausnetz_redirect ;' in redirect_locations[path]
assert "default_type text/html ;" in redirect_locations["@hausnetz_redirect"]
page = re.search(r"return 200 '([^']+)';", redirect)[1]


class ScriptParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.scripts = []
        self.in_script = False

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            assert not attrs, "script element must have no attributes"
            self.scripts.append("")
            self.in_script = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False

    def handle_data(self, data):
        if self.in_script:
            self.scripts[-1] += data


script_parser = ScriptParser()
script_parser.feed(page)
script_parser.close()
assert len(script_parser.scripts) == 1 and not script_parser.in_script
script, = script_parser.scripts
assert '<a href="http://hausnetz.lan/">' in page
assert not re.search(r"<(?:link|img|iframe)|\bsrc=|\bstyle=|\bon\w+=", page)
digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
policy = re.search(r'add_header Content-Security-Policy "([^"]+)" always ;', redirect_locations["@hausnetz_redirect"])[1]
assert f"script-src 'sha256-{digest}';" in policy
assert "default-src 'none';" in policy and "unsafe-inline" not in policy
assert "base-uri 'none';" in policy and "frame-ancestors 'none'" in policy
subprocess.run([
    "node", "-e", """
const vm = require('node:vm');
const assert = require('node:assert/strict');
for (const hash of ['', '#/devices', '#/devices?filter=a%2Fb&name=two']) {
  let target;
  vm.runInNewContext(process.argv[1], {location: {hash, replace: value => target = value}});
  assert.equal(target, 'http://hausnetz.lan/' + hash);
}
""", script,
], check=True)
print("OPS-774 evaluated mounts/layout negatives, proxy headers/8377 peer, legacy redirects and fragment/CSP static contracts: OK", flush=True)
if args.static_only:
    print("OPS-774 native nginx validation: SKIPPED (--static-only); required in CI")
    raise SystemExit(0)

# Validate the volume-derived layout with nginx itself, then exercise its Host
# and redirect handling over a Unix socket (no network, upstream or browser).
nginx = shutil.which("nginx")
if nginx is None:
    raise SystemExit("nginx is required: run T99 with the CI python3/nginx/nodejs toolchain")
with tempfile.TemporaryDirectory(prefix="ops774-nginx-", dir="/tmp") as temporary:
    prefix = Path(temporary)

    def render(mounted, directory, probes=False, lan=False, tailnet=False):
        directory.mkdir()
        # Reproduce immutable Nix-store validators: epoch mtime and fixed sizes.
        web = directory / "html"
        web.mkdir()
        for name, content in (("index.html", "board fixture\n"), ("config.js", "window.config = {};\n")):
            asset = web / name
            asset.write_text(content)
            os.utime(asset, (0, 0))
        status = directory / "status"
        status.mkdir()
        (status / "status.json").write_text('{"fixture": true}\n')
        fleet = directory / "fleet"
        fleet.mkdir()
        for name in ("index.html", ".index.html.0123456789abcdef.tmp"):
            (fleet / name).write_text("fleet fixture\n")
        endpoint = directory / "http.sock"
        tailnet_endpoint = directory / "tailnet.sock"
        for destination, source in mounted.items():
            target = directory / destination.lstrip("/")
            target.parent.mkdir(parents=True, exist_ok=True)
            # Keep TCP ports separate in the fixture: LAN vhosts share one Unix
            # listener, while 8378 uses its own. Preserve default_server semantics.
            listeners = re.findall(r"(?m)^\s*listen\s+([^;]+);", source)
            content = re.sub(
                r"(?m)^\s*listen\s+(80|\[::\]:80|8378)([^;]*);",
                lambda match: "" if match[1] == "[::]:80" else (
                    f"\n    listen unix:{tailnet_endpoint if match[1] == '8378' else endpoint}{match[2]};"
                ),
                source,
            )
            if listeners:
                if probes:
                    site = "hausnetz" if destination == "/etc/nginx/conf.d/hausnetz.conf" else "HostDash"
                    # A test-only exact location exposes nginx's server selection
                    # without involving LAN access policy or a live hausnetz peer.
                    content = content.replace("server {", f'server {{\n    location = /__ops774_host_probe {{ return 200 "{site}"; }}', 1)
            content = content.replace("/etc/nginx/", str(directory / "etc/nginx") + "/")
            content = content.replace("/usr/share/nginx/html", str(web))
            content = content.replace("/srv/hostdash-status/", str(status) + "/")
            content = content.replace("/srv/fleet/", str(fleet) + "/")
            # A local Unix upstream exercises the actual proxy locations without
            # contacting hausnetz. Only this fixture can treat Unix clients as LAN.
            content = content.replace("host.docker.internal:8377", "ops783_hausnetz")
            if lan:
                content = content.replace("allow 192.168.1.0/24;", "allow unix:;")
            if tailnet:
                # Only this fixture admits Unix clients as an allowed tailnet peer.
                content = content.replace("allow 172.18.0.1;", "allow unix:;")
            target.write_text(content)
        wrapper = directory / "nginx.conf"
        wrapper.write_text(
            f'daemon off;\nmaster_process off;\nerror_log stderr;\npid "{directory}/nginx.pid";\nevents {{}}\nhttp {{\naccess_log off;\n'
            + "".join(f'{kind}_temp_path "{directory}/{kind}";\n' for kind in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
            + f'upstream ops783_hausnetz {{ server unix:{directory}/upstream.sock; }}\n'
            + f'server {{ listen unix:{directory}/upstream.sock;\n'
            + 'location / { return 200 "$request_method $request_uri $http_host [$http_connection] [$http_upgrade]"; }\n'
            + 'location = /api/events { default_type text/event-stream; return 200 "data: fixture\\n\\n"; }\n}\n'
            + f'include "{directory}/etc/nginx/conf.d/*.conf";\n}}\n'
        )
        return [nginx, "-e", str(directory / "error.log"), "-p", str(directory) + "/", "-c", str(wrapper)], endpoint

    good = prefix / "good"
    command, _ = render(configs, good)
    result = subprocess.run(command + ["-T"], text=True, capture_output=True)
    # A sandbox refusal is a failure, never a passing config or negative fixture.
    assert result.returncode == 0, result.stderr
    assert "conflicting server name" not in result.stderr, result.stderr
    assert not re.search(r"\blisten\s+[^;]*\b8378\b", result.stdout), "unmapped native TCP listener"
    assert "tailnet.sock;" in result.stdout, "missing separate tailnet fixture listener"
    for destination in configs:
        target = good / destination.lstrip("/")
        assert "# configuration file " + str(target) + ":" in result.stdout
    confd = good / "etc/nginx/conf.d"
    assert result.stdout.index(f"{confd}/default.conf:") < result.stdout.index(f"{confd}/hausnetz.conf:")

    bad_command, _ = render(nested, prefix / "nested")
    rejected = subprocess.run(bad_command + ["-t"], text=True, capture_output=True)
    assert rejected.returncode != 0 and '"server" directive is not allowed here' in rejected.stderr, rejected.stderr

    def request(endpoint, method="GET", path="/__ops774_host_probe", host="hsb0", http_version="1.0", extra_headers="", body=""):
        # An absent HTTP/1.0 Host selects the default server; nginx rejects an empty Host with 400.
        header = "" if host is None else f"Host: {host}\r\n"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(3)
            client.connect(str(endpoint))
            payload = body.encode()
            client.sendall(f"{method} {path} HTTP/{http_version}\r\n{header}Connection: close\r\n{extra_headers}Content-Length: {len(payload)}\r\n\r\n".encode() + payload)
            response = b""
            while chunk := client.recv(65536):
                response += chunk
        head, _, body = response.partition(b"\r\n\r\n")
        lines = head.decode().split("\r\n")
        headers = dict(line.split(": ", 1) for line in lines[1:] if ": " in line)
        return int(lines[0].split()[1]), headers, body.decode()

    def serve_and_check(mounted, directory, check, lan=False, tailnet=False):
        command, endpoint = render(mounted, directory, probes=True, lan=lan, tailnet=tailnet)
        with (directory / "server.log").open("w+") as log:
            server = subprocess.Popen(command, stdout=log, stderr=log)
            try:
                deadline = time.monotonic() + 3
                while not endpoint.exists() and server.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.025)
                if server.poll() is not None or not endpoint.exists():
                    log.seek(0)
                    raise AssertionError(log.read())
                check(endpoint)
            finally:
                server.terminate()
                server.wait(timeout=5)

    def check_requests(endpoint):
        for path, content in (("/", "board fixture\n"), ("/config.js", "window.config = {};\n")):
            # nginx's former ETag was the hex mtime plus the hex byte length.
            old_etag = f'"0-{len(content.encode()):x}"'
            for conditional in ("", f"If-None-Match: {old_etag}\r\n",
                                "If-Modified-Since: Thu, 01 Jan 1970 00:00:00 GMT\r\n",
                                f"If-None-Match: {old_etag}\r\nIf-Modified-Since: Thu, 01 Jan 1970 00:00:00 GMT\r\n"):
                status, headers, body = request(endpoint, path=path, extra_headers=conditional)
                assert status == 200 and body == content, (path, conditional, status, body)
                assert headers.get("Cache-Control") == "no-store", (path, headers)
                assert "ETag" not in headers, (path, headers)
        status, headers, _ = request(endpoint, path="/status/status.json")
        assert status == 200 and headers.get("Cache-Control") == "no-store", (status, headers)
        # An empty HTTP/1.1 Host is a protocol error, never an app request.
        status, _, body = request(endpoint, host="", http_version="1.1")
        assert status == 400 and "hausnetz" not in body, (status, body)
        # An empty HTTP/1.0 Host is also a protocol error.
        status, _, body = request(endpoint, host="", http_version="1.0")
        assert status == 400 and "hausnetz" not in body, (status, body)
        # Retain the absent HTTP/1.0 Host probe for default-server routing.
        for host in ("hsb0", "hsb0.lan", "192.168.1.99", "unknown.invalid", None,
                     "hausnetz.lan", "HAUSNETZ.LAN", "HAUSNETZ.LAN:80", "hausnetz.lan."):
            expected = "hausnetz" if host in ("hausnetz.lan", "HAUSNETZ.LAN", "HAUSNETZ.LAN:80", "hausnetz.lan.") else "HostDash"
            status, _, body = request(endpoint, host=host)
            assert (status, body) == (200, expected), (host, status, body)
        for path, suffix in (
            ("/ops", ""), ("/ops/", ""), ("/ops?x=a%2Fb&x=two", "?x=a%2Fb&x=two"),
            ("/ops/api/meta?x=a%2Fb&x=two", "api/meta?x=a%2Fb&x=two"),
            ("/ops//evil.invalid/%2F?next=http://evil.invalid/", "/evil.invalid/%2F?next=http://evil.invalid/"),
        ):
            for method in ("GET", "HEAD"):
                status, headers, body = request(endpoint, method, path, host="evil.invalid")
                assert status == 301 and headers.get("Location") == "http://hausnetz.lan/" + suffix, (path, headers)
                if method == "HEAD":
                    assert body == ""
            for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
                status, headers, _ = request(endpoint, method, path)
                assert status in (404, 421) and "Location" not in headers, (method, path, status, headers)
        assert request(endpoint, path="/opss")[0] == 404

        # OPS-780: only the two old dashboard entrypoints redirect, on the
        # default server; queries are deliberately dropped and Host is unused.
        for path in ("/hostdash", "/hostdash/", "/hostdash?x=a%2Fb&x=two", "/hostdash/?next=//evil.invalid/"):
            for host in ("hsb0", "hsb0.lan", "evil.invalid", None):
                for method in ("GET", "HEAD"):
                    status, headers, body = request(endpoint, method, path, host=host)
                    assert status == 301 and headers.get("Location") == "/", (method, path, host, status, headers)
                    assert headers.get("Cache-Control") == "no-store", headers
                    assert headers.get("Content-Security-Policy") == "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'", headers
                    if method == "HEAD":
                        assert body == ""
            for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
                status, headers, _ = request(endpoint, method, path)
                assert status == 404 and "Location" not in headers, (method, path, status, headers)
                assert headers.get("Cache-Control") == "no-store", headers
                assert "default-src 'none'" in headers.get("Content-Security-Policy", ""), headers
            for method in ("GET", "HEAD", "POST"):
                status, headers, _ = request(endpoint, method, path, host="hausnetz.lan")
                # The Unix socket is outside the app's LAN allowlist.
                assert status == 403 and "Location" not in headers, (method, path, status, headers)
        for path in ("/hostdash/anything", "/hostdash/api/meta?x=1", "/hostdash//evil.invalid/", "/hostdashboard"):
            for method in ("GET", "HEAD", "POST"):
                status, headers, _ = request(endpoint, method, path)
                assert status == 404 and "Location" not in headers, (method, path, status, headers)

        # OPS-509: the page is at /fleet/; its old address keeps the raw rest of the path and the query.
        status, headers, body = request(endpoint, path="/fleet/")
        assert (status, body) == (200, "fleet fixture\n"), (status, body)
        for name, value in (("Cache-Control", "no-store"), ("X-Robots-Tag", "noindex, nofollow"), ("Referrer-Policy", "no-referrer")):
            assert headers.get(name) == value, (name, headers)
        for path in ("/fleet/.index.html.0123456789abcdef.tmp", "/fleet/missing", "/fleetx", "/pharosfleetx"):
            status, headers, _ = request(endpoint, path=path)
            assert status == 404 and "Location" not in headers, (path, status, headers)
        for path, target in (
            ("/fleet", "/fleet/"), ("/pharosfleet", "/fleet/"), ("/pharosfleet/", "/fleet/"),
            ("/pharosfleet?x=a%2Fb&x=two", "/fleet/?x=a%2Fb&x=two"),
            ("/pharosfleet/index.html", "/fleet/index.html"),
            ("/pharosfleet/a%20b/c?x=1", "/fleet/a%20b/c?x=1"),
            ("/pharosfleet//evil.invalid/", "/fleet//evil.invalid/"),
            ("/pharosfleet/%0d%0aX-Injected:%201", "/fleet/%0d%0aX-Injected:%201"),
            ("/%70harosfleet/index.html", "/fleet/"), ("//pharosfleet/", "/fleet/"),
            ("//pharosfleet/index.html?x=1", "/fleet/index.html?x=1"),
        ):
            for host in ("hsb0", "100.64.0.6"):
                for method in ("GET", "HEAD"):
                    status, headers, _ = request(endpoint, method, path, host)
                    assert status == 301 and headers.get("Location") == target, (method, path, host, status, headers)
                    assert "X-Injected" not in headers, headers
                    if path != "/fleet":
                        assert headers.get("Cache-Control") == "no-store", (path, headers)

        # Production allow/deny remains intact: Unix clients are outside the LAN.
        # A supplied forwarding header must not grant access to either vhost.
        for host in ("hausnetz", "hausnetz.lan"):
            for path in ("/", "/api/meta?x=1", "/%2Ftest?q=2", "/ops", "/api/events", "/api/ws"):
                for method in ("GET", "HEAD", "POST", "PUT", "DELETE"):
                    status, headers, _ = request(endpoint, method, path, host, extra_headers="X-Forwarded-For: 192.168.1.42\r\n")
                    assert status == 403 and "Location" not in headers, (host, method, path, status, headers)

        # A forged forwarding header must not admit a peer outside the tailnet list.
        for path in ("/", "/healthz", "/api/lights/farbspiel", "/ops", "/api/import"):
            for peer in ("172.18.0.1", "100.64.0.1", "100.64.0.9"):
                status, headers, _ = request(
                    endpoint.with_name("tailnet.sock"), path=path, host="100.64.0.6:8378",
                    extra_headers=f"X-Forwarded-For: {peer}\r\n",
                )
                assert status == 403 and "Location" not in headers, (path, peer, status, headers)

    serve_and_check(configs, prefix / "requests", check_requests)

    def check_lan_requests(endpoint):
        # The canonical host strips /ops for reads, but internally rewrites
        # legacy POSTs so they reach the app with their original method.
        status, headers, body = request(endpoint, path="/ops/x?q=1", host="hausnetz.lan")
        assert status == 301 and headers.get("Location") == "/x?q=1", (status, headers, body)
        status, headers, body = request(endpoint, "POST", "/ops/api/x", "hausnetz.lan", body="legacy-body")
        assert status == 200 and "Location" not in headers, (status, headers, body)
        assert body == "POST /api/x hausnetz.lan [] []", body
        for host in ("hausnetz", "HAUSNETZ", "hausnetz:80", "hausnetz."):
            for path in ("/", "/api/meta?x=1", "/%2Ftest?q=2", "/ops/api/meta?x=a%2Fb&x=two", "//evil.invalid/%2F?q=2"):
                for method in ("GET", "HEAD"):
                    status, headers, body = request(endpoint, method, path, host)
                    assert status == 301 and headers.get("Location") == "http://hausnetz.lan" + path, (host, method, path, status, headers)
                    assert headers.get("Cache-Control") == "no-store", headers
                    assert headers.get("X-Robots-Tag") == "noindex, nofollow", headers
                    assert headers.get("Referrer-Policy") == "no-referrer", headers
                    assert headers.get("Content-Security-Policy") == "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'", headers
                    if method == "HEAD":
                        assert body == ""
                for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
                    status, headers, _ = request(endpoint, method, path, host)
                    assert status == 404 and "Location" not in headers, (method, path, status, headers)
                    assert headers.get("Cache-Control") == "no-store", headers
        for path in ("/", "/api/meta?x=1", "/api/ws"):
            for method in ("GET", "HEAD"):
                status, headers, body = request(endpoint, method, path, "hausnetz.lan")
                assert status == 200 and "Location" not in headers, (method, path, status, headers)
                assert headers.get("Cache-Control") == "no-store", headers
                assert body == (f"GET {path} hausnetz.lan [] []" if method == "GET" else ""), body
        # The existing proxy deliberately omits WebSocket Upgrade/Connection.
        status, headers, body = request(endpoint, path="/api/ws", host="hausnetz.lan", extra_headers="Upgrade: websocket\r\n")
        assert status == 200 and body == "GET /api/ws hausnetz.lan [] []", (status, headers, body)
        status, headers, body = request(endpoint, path="/api/events", host="hausnetz.lan")
        assert status == 200 and headers.get("Content-Type") == "text/event-stream", (status, headers)
        assert headers.get("Cache-Control") == "no-store" and body == "data: fixture\n\n", (headers, body)

    serve_and_check(configs, prefix / "lan", check_lan_requests, lan=True)

    def check_tailnet_requests(endpoint):
        tailnet_endpoint = endpoint.with_name("tailnet.sock")
        for path in ("/", "/healthz", "/api/lights/farbspiel", "/ops", "/ops/api/meta?x=a%2Fb", "/api/import"):
            for method in ("GET", "HEAD", "POST"):
                status, headers, body = request(
                    tailnet_endpoint, method, path, "100.64.0.6:8378", body="fixture",
                )
                assert status == 200 and "Location" not in headers, (method, path, status, headers)
                assert body == (f"{method} {path} 100.64.0.6:8378 [] []" if method != "HEAD" else ""), body
                assert headers.get("Cache-Control") == "no-store", headers
                assert headers.get("X-Robots-Tag") == "noindex, nofollow", headers
                assert headers.get("Referrer-Policy") == "no-referrer", headers
        status, headers, body = request(tailnet_endpoint, path="/api/events", host="100.64.0.6:8378")
        assert status == 200 and headers.get("Content-Type") == "text/event-stream", (status, headers)
        assert headers.get("Cache-Control") == "no-store" and body == "data: fixture\n\n", (headers, body)
        # Admitting the tailnet fixture must never admit that client on the LAN vhost.
        assert request(endpoint, path="/", host="hausnetz.lan")[0] == 403

    serve_and_check(configs, prefix / "tailnet", check_tailnet_requests, tailnet=True)

    def reject_wrong_default(endpoint):
        # Prove an absent Host detects default_server on the app.
        status, _, body = request(endpoint, host=None)
        assert (status, body) == (200, "hausnetz"), (None, status, body)

    serve_and_check(default_app, prefix / "wrong-default", reject_wrong_default)
print("OPS-774 volume-derived nginx config/nested-server rejection, native Host routing and GET/HEAD-only legacy redirects: OK")
print("OPS-780 exact HostDash GET/HEAD 301s, relative Location/query drop, headers, method/path negatives and hausnetz isolation: OK")
print("OPS-509 /fleet/ page, hidden staging file and the old address's 301s with raw path/query: OK")
print("OPS-783 short-host GET/HEAD 301s, raw path/query, headers, method/access negatives and canonical app/SSE/WebSocket contracts: OK")
print("OPS-784 board/config.js 200/no-store/no-ETag with old validators, status no-store: OK")
print("OPS-1013 separate tailnet listener, denied peers/forged headers and allowed fixture root/API/legacy paths/SSE: OK")
