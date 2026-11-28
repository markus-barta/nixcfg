#!/usr/bin/env python3
"""OPS-774: render hsb0's mounted nginx configs, validate scope, routes and CSP."""

import argparse
import base64
import hashlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--static-only", action="store_true", help="check config/JS contracts; explicitly skip native nginx validation")
args = parser.parse_args()


def read(path):
    return (ROOT / path).read_text()


def blocks(text, directive):
    """Read balanced nginx blocks, ignoring braces inside strings/comments."""
    tokens = re.findall(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|#[^\n]*|[{};]|[^\s{};]+', text)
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
    return dict(result)


def check_proxy_contract(config):
    """Freeze the pre-OPS-774 peer/header contract, separately for every location."""
    locations = blocks(config, "location")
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
    server, = blocks(config, "server").values()
    assert len(re.findall(header_pattern, server)) == 2 * len(headers)
    assert len(re.findall(upstream_pattern, server)) == 2
    assert not re.search(r"\binclude\s", server)


shared = read("modules/files/hostdash-nginx.conf")
app = read("hosts/hsb0/docker/hsb0-home-hausnetz.conf")
check_proxy_contract(app)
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
):
    assert before in app
    try:
        check_proxy_contract(app.replace(before, after, 1))
    except AssertionError:
        pass
    else:
        raise AssertionError(f"proxy contract accepted drift: {after!r}")
redirect = read("hosts/hsb0/docker/hsb0-home-hausnetz-redirect.conf")
extras = {
    name: read(f"hosts/hsb0/docker/hsb0-home-{name}.conf")
    for name in ("inflight", "videos", "pharosfleet", "hausnetz-redirect")
}
assert extras["hausnetz-redirect"] == redirect
module = read("modules/hostdash-status.nix")
assert 'environment.etc."hostdash-nginx.conf".source = ./files/hostdash-nginx.conf;' in module
assert not (ROOT / "hosts/hsb0/docker/front-page-nginx.conf").exists()

# nginx loads default.conf first: its first server is the fallback for every
# unmatched Host, while the two explicit names select the independent app origin.
assert list(blocks(shared, "server")) == [""]
assert list(blocks(app, "server")) == [""]
assert re.search(r"server_name\s+_;", shared)
assert re.search(r"server_name\s+hausnetz\.lan\s+hausnetz;", app)
assert "default_server" not in app
for hostname in ("hsb0", "hsb0.lan", "192.168.1.99", "unknown.invalid", "hausnetz.lan", "hausnetz"):
    selected = app if hostname in re.search(r"server_name\s+([^;]+);", app)[1].split() else shared
    locations = blocks(selected, "location")
    if hostname in ("hausnetz.lan", "hausnetz"):
        assert set(locations) == {"/", "= /ops", "/ops/", "@hausnetz_ops_redirect", "= /api/import"}
        assert "proxy_pass http://host.docker.internal:8377/ ;" in locations["/"]
        assert "proxy_pass http://host.docker.internal:8377/api/import ;" in locations["= /api/import"]
    else:
        assert "try_files $uri $uri/ =404 ;" in locations["/"], hostname
        assert re.search(r"root\s+/usr/share/nginx/html;", selected)
        assert "proxy_pass" not in selected
        assert "alias /srv/hostdash-status/ ;" in locations["/status/"]
        assert "include /etc/nginx/hostdash-extra/*.conf;" in selected
        for route in ("inflight", "videos", "pharosfleet"):
            assert f"/{route}/" in blocks(extras[route], "location")

redirect_locations = blocks(redirect, "location")
for path in ("= /hausnetz", "= /hausnetz/"):
    assert 'try_files "" @hausnetz_redirect ;' in redirect_locations[path]
assert "default_type text/html ;" in redirect_locations["@hausnetz_redirect"]
page = re.search(r"return 200 '([^']+)';", redirect)[1]
script, = re.findall(r"<script>(.*?)</script>", page)
assert '<a href="http://hausnetz.lan/">' in page
assert not re.search(r"<(?:link|img|iframe)|\bsrc=|\bstyle=|\bon\w+=", page)
digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
policy = re.search(r'add_header Content-Security-Policy "([^"]+)" always;', redirect)[1]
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
print("OPS-774 Host routing, per-location proxy headers/8377 peer, redirect fragment/CSP static contracts: OK", flush=True)
if args.static_only:
    print("OPS-774 native nginx validation: SKIPPED (--static-only); required in CI")
    raise SystemExit(0)

# Use the repo's native nginx -t pattern (T127), with only fixture paths,
# listeners and Docker's runtime-only DNS name substituted. No server is started.
nginx = shutil.which("nginx")
if nginx is None:
    raise SystemExit("nginx is required: run T99 with the CI python3/nginx/nodejs toolchain")
with tempfile.TemporaryDirectory(prefix="ops774-nginx-") as temporary:
    prefix = Path(temporary)
    confd = prefix / "conf.d"
    extra = prefix / "extra"
    confd.mkdir()
    extra.mkdir()
    substitutions = {
        "/etc/nginx/hostdash-extra/": str(extra) + "/",
        "host.docker.internal": "127.0.0.1",
    }

    def fixture(text):
        text = re.sub(r"(?m)^\s*listen\s+[^;]+;", "", text)
        for original, replacement in substitutions.items():
            text = text.replace(original, replacement)
        return text

    for filename, source in (("default.conf", shared), ("hausnetz.conf", app)):
        copied = fixture(source).replace("server {", "server {\n    listen 127.0.0.1:49178;", 1)
        (confd / filename).write_text(copied)
    for name, source in extras.items():
        (extra / f"{name}.conf").write_text(source)
    wrapper = prefix / "nginx.conf"
    wrapper.write_text(
        f'error_log stderr;\npid "{prefix}/nginx.pid";\nevents {{}}\nhttp {{\naccess_log off;\n'
        + "".join(f'{kind}_temp_path "{prefix}/{kind}";\n' for kind in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
        + f'include "{confd}/*.conf";\n}}\n'
    )
    result = subprocess.run([nginx, "-T", "-e", str(prefix / "error.log"), "-p", str(prefix) + "/", "-c", str(wrapper)],
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert "conflicting server name" not in result.stderr, result.stderr
    for filename in ("default.conf", "hausnetz.conf"):
        assert f"# configuration file {confd}/{filename}:" in result.stdout
    for name in extras:
        assert f"# configuration file {extra}/{name}.conf:" in result.stdout
    assert result.stdout.index(f"{confd}/default.conf:") < result.stdout.index(f"{confd}/hausnetz.conf:")
print("OPS-774 rendered nginx config, Host routing, redirect fragment/CSP: OK")
