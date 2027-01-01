#!/usr/bin/env python3
"""OPS-506: hsb8 hausnetz contracts. Reads the evaluated tests/hausnetz-hsb8-mutants.nix on stdin."""

import copy
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.chdir(Path(__file__).resolve().parent.parent)
data = json.load(sys.stdin)

# --- evaluated configuration ----------------------------------------------
assert data["baseline"] == [], f"failed checks: {data['baseline']}"
assert data["assertions"] == [], data["assertions"]
assert data["uncovered"] == [], f"checks without a must-fail case: {data['uncovered']}"
assert data["survivors"] == [], f"must-fail cases that passed: {data['survivors']}"
assert data["count"] >= 100, data["count"]
car = "steered with its own key" if data["withCar"] else "omitted"
print(f"HNET-842 merged hsb8 configuration with Energy, car {car}, and {data['count']} must-fail variants: OK",
      flush=True)

# --- pin (HNET-842: releases by command have their own rules) --------------
# hsb8 only gets a release that hsb0 already had, so hsb0's pin must be in an older commit than hsb8's. The same
# release on both is fine then. Only the first-parent line of origin/main counts, as far as HEAD contains it: there a
# pull request is one commit, so it cannot give one release to both. Before the merge, neither its merge commit nor
# the commits of a branch are on that line, so both see the same history: main without the pull request.
def git(*arguments, **options):
    return subprocess.check_output(["git", *arguments], text=True, **options)


def pins_on_main(*repository):
    """The lock nodes of hsb0 and hsb8 on main, newest first, back to hsb0's first pin."""
    contained = set(git(*repository, "rev-list", "HEAD").split())
    for commit in git(*repository, "rev-list", "--first-parent", "refs/remotes/origin/main", "--", "flake.lock").split():
        if commit in contained:
            nodes = json.loads(git(*repository, "show", f"{commit}:flake.lock"))["nodes"]
            if "hausnetz" not in nodes:
                return
            yield nodes["hausnetz"], nodes.get("hausnetz-hsb8")


def check_pin(lock, history):
    inputs = lock["nodes"][lock["root"]]["inputs"]
    assert (inputs["hausnetz"], inputs["hausnetz-hsb8"]) == ("hausnetz", "hausnetz-hsb8")
    node = lock["nodes"]["hausnetz-hsb8"]
    rev = node["locked"]["rev"]
    before = False  # older than the commit that gave hsb8 this release?
    for hsb0, hsb8 in history:
        before = before or hsb8 is None or hsb8["locked"]["rev"] != rev
        if before and hsb0["locked"]["rev"] == rev:
            # Revision, hash, lastModified, revCount and origin, exactly as hsb0 had them.
            assert node == hsb0, (node, hsb0)
            return rev
    raise AssertionError(f"hsb0 did not have {rev} on main before hsb8 (this needs the full history of an up-to-date "
                         "origin/main, and main merged into the branch)")


lock = json.loads(Path("flake.lock").read_text())
history = list(pins_on_main())
rev = check_pin(lock, history)
pin_mutants = (
    ("a release hsb0 gets in the same change", lambda hsb8, hsb0: [
        node[key].update(rev="1" * 40) for node in (hsb8, hsb0) for key in ("locked", "original")]),
    ("a release hsb0 never ran", lambda hsb8, _: hsb8["locked"].update(rev="0" * 40)),
    ("revCount", lambda hsb8, _: hsb8["locked"].update(revCount=hsb8["locked"]["revCount"] + 1)),
    ("lastModified", lambda hsb8, _: hsb8["locked"].update(lastModified=hsb8["locked"]["lastModified"] + 1)),
    ("narHash", lambda hsb8, _: hsb8["locked"].update(narHash=f"sha256-{'A' * 43}=")),
    ("original", lambda hsb8, _: hsb8["original"].update(rev="0" * 40)),
)
for label, change in pin_mutants:
    changed = copy.deepcopy(lock)
    change(changed["nodes"]["hausnetz-hsb8"], changed["nodes"]["hausnetz"])
    try:
        check_pin(changed, history)
    except AssertionError:
        continue
    raise SystemExit(f"pin contract accepted: {label}")

# The rule itself, against small histories. Each commit: its parents, then hsb0's and hsb8's release.
COMMITS = {
    "start": ([], "AZ"),
    "hsb0 B": (["start"], "BZ"),
    "then hsb8 B": (["hsb0 B"], "BB"),
    "merge of then hsb8 B": (["hsb0 B", "then hsb8 B"], "BB"),
    "hsb0 C": (["then hsb8 B"], "CB"),
    "hsb0 C and hsb8 B": (["hsb0 B"], "CB"),
    "then hsb8 C": (["hsb0 C"], "CC"),
    "hsb8 back to B": (["then hsb8 C"], "CB"),
    "both B": (["start"], "BB"),
    "merge of both B": (["start", "both B"], "BB"),
    "hsb0 C after both B": (["merge of both B"], "CB"),
    "branch hsb0 B": (["start"], "BZ"),
    "branch hsb8 B": (["branch hsb0 B"], "BB"),
    "merge of the branch": (["start", "branch hsb8 B"], "BB"),
    "hsb8 B alone": (["start"], "AB"),
    "merge of hsb8 B alone": (["hsb0 B", "hsb8 B alone"], "BB"),
    "hsb0 B after hsb8": (["hsb8 B alone"], "BB"),
}
# (origin/main, the commit under test, accepted?)
HISTORIES = (
    ("then hsb8 B", "then hsb8 B", True),
    ("hsb0 B", "then hsb8 B", True),  # as a branch
    ("hsb0 B", "merge of then hsb8 B", True),  # as a pull request
    ("merge of then hsb8 B", "merge of then hsb8 B", True),
    ("hsb0 C", "hsb0 C", True),  # one release behind
    ("hsb0 B", "hsb0 C and hsb8 B", True),
    ("hsb8 back to B", "hsb8 back to B", True),
    ("hsb0 B", "merge of hsb8 B alone", True),
    # Both pins in one commit: as a branch, as a pull request, merged, and after hsb0's next release.
    ("start", "both B", False),
    ("start", "merge of both B", False),
    ("merge of both B", "merge of both B", False),
    ("hsb0 C after both B", "hsb0 C after both B", False),
    # Both pins in two commits of one branch.
    ("start", "branch hsb8 B", False),
    ("start", "merge of the branch", False),
    ("merge of the branch", "merge of the branch", False),
    # hsb0 never had it, got it after hsb8, or has it on main, but not in the history of this branch.
    ("hsb8 B alone", "hsb8 B alone", False),
    ("hsb0 B after hsb8", "hsb0 B after hsb8", False),
    ("hsb0 B", "hsb8 B alone", False),
)


def small_lock(pins):
    nodes = {name: {"locked": {"rev": release}} for name, release in zip(("hausnetz", "hausnetz-hsb8"), pins)}
    return {"root": "root", "nodes": {"root": {"inputs": {name: name for name in nodes}}, **nodes}}


with tempfile.TemporaryDirectory(prefix="ops1139-") as directory:
    repository = ("--git-dir", directory)
    git(*repository, "init", "--quiet", "--bare", "--initial-branch=main")
    made = {}
    for name, (parents, pins) in COMMITS.items():
        blob = git(*repository, "hash-object", "-w", "--stdin", input=json.dumps(small_lock(pins))).strip()
        tree = git(*repository, "mktree", input=f"100644 blob {blob}\tflake.lock\n").strip()
        made[name] = git(*repository, "-c", "user.name=T143", "-c", "user.email=t143@example.invalid", "commit-tree", tree,
                         "-m", name, *(argument for parent in parents for argument in ("-p", made[parent]))).strip()
    for main, head, accepted in HISTORIES:
        git(*repository, "update-ref", "refs/remotes/origin/main", made[main])
        git(*repository, "update-ref", "--no-deref", "HEAD", made[head])
        try:
            result = check_pin(small_lock(COMMITS[head][1]), pins_on_main(*repository)) == COMMITS[head][1][1]
        except AssertionError:
            result = False
        assert result == accepted, f"pin rule: {head!r} with main at {main!r} gave {result}"

flake = Path("flake.nix").read_text()
block = re.search(r"\n    hausnetz-hsb8 = \{\n(.*?)\n    \};", flake, re.S)[1]
assert block.split("\n") == [
    f'      url = "git+ssh://git@github.com/inspr-at/hausnetz?rev={rev}";',
    '      inputs.nixpkgs.follows = "nixpkgs";',
]
# HNET-842: both family houses use this pin.
importers = {str(p) for p in Path("hosts").rglob("*.nix") if "inputs.hausnetz-hsb8" in p.read_text()}
assert importers == {"hosts/hsb8/hausnetz.nix", "hosts/hsb9/hausnetz.nix"}, importers

# --- export ---------------------------------------------------------------
# T37 runs hsb0's export script against good, broken and login-bearing archives. hsb8 has the same script,
# without hsb0's host name.
hsb0 = json.loads(subprocess.check_output(["nix-instantiate", "--eval", "--strict", "--json", "--expr", """
  (import ./hosts/hsb0/configuration.nix {
    pkgs = {}; config = {}; inputs = {}; lib.mkBefore = x: x;
  }).systemd.services.hausnetz-export.script
"""], text=True))
name = "--header 'Host: hausnetz.lan' "
assert name in hsb0 and data["exportScript"] == hsb0.replace(name, ""), "export script differs from hsb0"
print(f"OPS-506 pin against main's lock history with {len(pin_mutants)} must-fail variants and {len(HISTORIES)} small "
      "histories, export script: OK", flush=True)

# --- tailnet guard --------------------------------------------------------
# The real script against fake iptables binaries, never against host rules.
FAKE = f"#!{sys.executable}\n" + r'''import json, os, sys
from pathlib import Path
state = Path(os.environ["RULES"])
rules = json.loads(state.read_text())
args = sys.argv[1:]
assert args[:4] == ["-w", "30", "-t", "raw"], args
action, rule = args[4], " ".join([Path(sys.argv[0]).name, *args[5:]])
with open(os.environ["CALLS"], "a") as log:
    log.write(action + "\n")
if action == os.environ.get("FAIL") and os.environ.get("FAIL_RULE", "") in rule:
    print("fixture failure", file=sys.stderr)
    sys.exit(4)
count = rules.get(rule, 0)
if action == "-C":
    sys.exit(0 if count else 1)
rules[rule] = count + {"-I": 1, "-D": -1}[action]
assert rules[rule] >= 0
state.write_text(json.dumps({r: n for r, n in rules.items() if n}))
'''
EXPECTED = {
    f"{tool} PREROUTING -i tailscale0 {match} -m comment --comment OPS-506-hausnetz-{label} -j DROP"
    for tool in ("iptables", "ip6tables")
    for match, label in (("-p tcp --dport 8377", "http"),
                         ("-p udp -m multiport --dports 5353,1901", "discovery"))
}


def check_guard(script):
    with tempfile.TemporaryDirectory(prefix="ops506-guard-") as directory:
        root = Path(directory)
        for tool in ("iptables", "ip6tables"):
            (root / tool).write_text(FAKE)
            (root / tool).chmod(0o700)
        rules, calls = root / "rules", root / "calls"

        def run(action, before, **fail):
            rules.write_text(json.dumps({rule: n for rule, n in before.items() if n}))
            calls.write_text("")
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}", RULES=str(rules), CALLS=str(calls), **fail)
            result = subprocess.run(["bash", "-s", action], input=script, env=env, text=True, capture_output=True, timeout=60)
            return result, json.loads(rules.read_text()), calls.read_text().split()

        all_once = dict.fromkeys(EXPECTED, 1)
        other = {"iptables PREROUTING -s 192.0.2.1 -j DROP": 1}
        result, after, _ = run("start", other)
        assert result.returncode == 0 and after == {**all_once, **other}, (result.stderr, after)
        result, after, done = run("start", all_once)  # idempotent
        assert result.returncode == 0 and after == all_once and set(done) == {"-C"}, (result.stderr, after)
        for copies in (0, 1, 10):
            result, after, _ = run("stop", {**dict.fromkeys(EXPECTED, copies), **other})
            assert result.returncode == 0 and after == other, (copies, result.stderr, after)
        result, after, done = run("stop", dict.fromkeys(EXPECTED, 11))  # bounded
        assert result.returncode == 1 and done.count("-D") == 10, (result.stderr, done)
        # Any failing call stops the unit, so hausnetz does not start behind an open port.
        for action, fail in (("start", "-C"), ("start", "-I"), ("stop", "-C"), ("stop", "-D")):
            before = {} if action == "start" else all_once
            for rule in EXPECTED:
                result, after, done = run(action, before, FAIL=fail, FAIL_RULE=rule)
                assert result.returncode == 4 and "fixture failure" in result.stderr, (action, fail, result)
                assert rule not in after if action == "start" else rule in after, (action, fail, after)
                assert done[-1] == fail, (action, fail, done)
        assert run("restart", {})[0].returncode == 2


guard = Path("hosts/hsb8/hausnetz-tailnet-guard.sh").read_text()
check_guard(guard)
guard_mutants = (
    ("for tool in iptables ip6tables", "for tool in iptables"),
    ("-i tailscale0 -p tcp", "-p tcp"),
    ("--dport 8377", "--dport 8378"),
    ("5353,1901", "5353"),
    ('[ "$rc" -le 1 ] || fail', '[ "$rc" -le 9 ] || fail'),
    ('[ "$rc" -eq 0 ] || fail "$rc" "$tool -I $*"', ":"),
    ('[ "$deleted" -lt 10 ]', '[ "$deleted" -lt 99 ]'),
)
for before, after in guard_mutants:
    assert guard.count(before) >= 1, before
    try:
        check_guard(guard.replace(before, after))
    except AssertionError:
        continue
    raise SystemExit(f"guard contract accepted: {after!r}")
print(f"OPS-506 tailnet guard start/stop/failure and {len(guard_mutants)} must-fail variants: OK", flush=True)


# --- nginx ----------------------------------------------------------------
def blocks(text, directive):
    """Balanced nginx blocks as (argument, normalised body), without comments."""
    tokens = [t for t in re.findall(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|#[^\n]*|[{};]|[^\s{};]+', text) if t[0] != "#"]
    result = []
    for i, token in enumerate(tokens):
        if token == directive:
            start = end = tokens.index("{", i) + 1
            depth = 1
            while depth:
                depth += (tokens[end] == "{") - (tokens[end] == "}")
                end += 1
            result.append((" ".join(tokens[i + 1:start - 1]), " ".join(tokens[start:end - 1])))
    return result


# hsb0's proxy contract and native nginx tests (hsb0-nginx-contract.py) cover these two locations. hsb8 has the
# same directives, with one access list for LAN and tailnet and with the port kept in Host.
lan_server, _, tailnet_server = [body for _, body in blocks(Path("hosts/hsb0/docker/hsb0-home-hausnetz.conf").read_text(), "server")]
ACL = "allow 192.168.1.0/24 ; allow 172.18.0.1 ; deny all ;"
WANT = {
    "/": dict(blocks(tailnet_server, "location"))["/"].replace("allow 172.18.0.1 ; deny all ;", ACL),
    "= /api/import": dict(blocks(lan_server, "location"))["= /api/import"]
    .replace("allow 192.168.1.0/24 ; deny all ;", ACL).replace("Host $host ;", "Host $host:8378 ;"),
}


def check_proxy(text):
    (argument, server), = blocks(text, "server")
    locations = blocks(server, "location")
    assert not argument and len(locations) == 2 and dict(locations) == WANT, locations
    rest = server
    for path, body in locations:
        rest = rest.replace(f"location {path} {{ {body} }}", "")
    assert rest.split() == "listen 8378 ; server_name _ ;".split(), rest


proxy = Path("hosts/hsb8/docker/hsb8-home-hausnetz.conf").read_text()
check_proxy(proxy)
proxy_mutants = (
    ("listen       8378;", "listen 80;"),
    ("listen       8378;", "listen 8378; listen [::]:8378;"),
    ("listen       8378;", "listen 8378; listen 80 default_server;"),
    ("allow 192.168.1.0/24;", "allow all;"),
    ("allow 172.18.0.1;", "allow 172.18.0.0/16;"),
    ("allow 172.18.0.1;", "allow 100.64.0.0/10;"),
    ("deny all;", ""),
    ("$host:8378;", "$host;"),
    ("$host:8378;", "$proxy_host;"),
    (":8377/;", ":8378/;"),
    ("client_max_body_size 13m;", "client_max_body_size 257m;"),
    ('add_header Cache-Control "no-store" always;', ""),
    ("    location / {", "    location /status/ { alias /srv/hostdash-status/; }\n    location / {"),
)
for before, after in proxy_mutants:
    assert before in proxy, before
    try:
        check_proxy(proxy.replace(before, after, 1))
    except AssertionError:
        continue
    raise SystemExit(f"proxy contract accepted: {after!r}")
print(f"OPS-506 nginx server equals hsb0's proven proxy and {len(proxy_mutants)} must-fail variants: OK", flush=True)

nginx = shutil.which("nginx")
if nginx is None:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        raise SystemExit("nginx is required in CI")
    print("OPS-506 native nginx checks: SKIPPED, no nginx here; CI runs them")
    raise SystemExit(0)

FILES = {
    "/etc/hostdash-nginx.conf": "modules/files/hostdash-nginx.conf",
    "/etc/hsb8-home-strom.conf": "hosts/hsb8/docker/hsb8-home-strom.conf",
    "/etc/hsb8-home-hausnetz.conf": "hosts/hsb8/docker/hsb8-home-hausnetz.conf",
}
mounts = {}
for volume in data["spec"]["services"]["hsb8-home"]["volumes"]:
    source, target, mode = volume.split(":")
    if target.startswith("/etc/nginx/"):
        assert mode == "ro" and target not in mounts, volume
        mounts[target] = Path(FILES[source]).read_text()
HAUSNETZ = "/etc/nginx/conf.d/hausnetz.conf"
assert set(mounts) == {"/etc/nginx/conf.d/default.conf", "/etc/nginx/hostdash-extra/strom.conf", HAUSNETZ}


def request(endpoint, path, host, method="GET"):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(3)
        client.connect(str(endpoint))
        client.sendall(f"{method} {path} HTTP/1.0\r\nHost: {host}\r\nX-Forwarded-For: 192.168.1.42\r\n\r\n".encode())
        response = b""
        while chunk := client.recv(65536):
            response += chunk
    # Only the clock may differ between two runs.
    return re.sub(rb"\r\nDate: [^\r]*", b"", response)


def serve(directory, configs, admit, check):
    """Run nginx on Unix sockets: one for port 80, one for 8378, one as the hausnetz upstream."""
    web, status, strom = (directory / name for name in ("html", "status", "strom"))
    for folder, name, text in ((web, "index.html", "board\n"), (web, "config.js", "config\n"), (web, "manifest.json", "{}\n"),
                               (status, "status.json", '{"fixture":true}\n'), (strom, "index.html", "strom\n")):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
        os.utime(folder / name, (0, 0))
    port80, port8378 = directory / "80.sock", directory / "8378.sock"
    for target, text in configs.items():
        text = re.sub(r"(?m)^\s*listen\s+\[::\]:80;", "", text)
        text = re.sub(r"(?m)^\s*listen\s+80;", f"    listen unix:{port80};", text)
        text = re.sub(r"(?m)^\s*listen\s+8378;", f"    listen unix:{port8378};", text)
        for old, new in (("/etc/nginx/", f"{directory}/etc/nginx/"), ("/usr/share/nginx/html", str(web)),
                         ("/srv/hostdash-status/", f"{status}/"), ("/srv/strom/", f"{strom}/"),
                         ("host.docker.internal:8377", "ops506_hausnetz"),
                         ("allow 192.168.1.0/24;", "allow unix:;" if admit else "allow 192.168.1.0/24;")):
            text = text.replace(old, new)
        path = directory / target.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    main = directory / "nginx.conf"
    main.write_text(
        f'daemon off;\nmaster_process off;\nerror_log stderr;\npid "{directory}/nginx.pid";\nevents {{}}\nhttp {{\naccess_log off;\n'
        + "".join(f'{kind}_temp_path "{directory}/{kind}";\n' for kind in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
        + f"upstream ops506_hausnetz {{ server unix:{directory}/up.sock; }}\n"
        + f'server {{ listen unix:{directory}/up.sock; location / {{ return 200 "$request_method $request_uri $http_host [$http_connection]"; }} }}\n'
        + f'include "{directory}/etc/nginx/conf.d/*.conf";\n}}\n')
    for stale in directory.glob("*.sock"):
        stale.unlink()
    command = [nginx, "-e", str(directory / "error.log"), "-p", f"{directory}/", "-c", str(main)]
    tested = subprocess.run(command + ["-t"], text=True, capture_output=True)
    assert tested.returncode == 0, tested.stderr
    with (directory / "server.log").open("w+") as log:
        server = subprocess.Popen(command, stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 5
            while not port80.exists() and server.poll() is None and time.monotonic() < deadline:
                time.sleep(0.025)
            assert server.poll() is None and port80.exists(), log.name
            return check(port80, port8378)
        finally:
            server.terminate()
            server.wait(timeout=5)


def front(port80, _):
    hosts = ("192.168.1.100", "hsb8.lan", "100.64.0.3", "unknown.invalid")
    paths = ("/", "/config.js", "/manifest.json", "/status/status.json", "/status/", "/strom", "/strom/", "/api/import", "/healthz")
    return {(host, path, method): request(port80, path, host, method) for host in hosts for path in paths for method in ("GET", "POST")}


def proxied(_, port8378):
    for host in ("192.168.1.100:8378", "100.64.0.3:8378", "hsb8.lan:8378"):
        for path in ("/", "/healthz", "/api/export?x=a%2Fb", "/api/import", "/status/", "/strom/"):
            head, _, body = request(port8378, path, host).partition(b"\r\n\r\n")
            assert head.split(b"\r\n")[0].split()[1] == b"200", (host, path, head)
            assert body.decode() == f"GET {path} {host} []", (host, path, body)
            assert b"\r\nCache-Control: no-store" in head, head


def denied(_, port8378):
    for path in ("/", "/api/import", "/healthz"):
        assert request(port8378, path, "192.168.1.100:8378").split()[1] == b"403", path


with tempfile.TemporaryDirectory(prefix="ops506-", dir="/tmp") as temporary:
    root = Path(temporary)
    without = {target: text for target, text in mounts.items() if target != HAUSNETZ}
    for admit in (True, False):
        # The same directory, so that paths in responses cannot differ.
        before = serve(root / f"front{admit:d}", without, admit, front)
        after = serve(root / f"front{admit:d}", mounts, admit, front)
        assert before == after, "port 80 changed"
        assert before["192.168.1.100", "/", "GET"].endswith(b"board\n")
    serve(root / "proxied", mounts, True, proxied)
    serve(root / "denied", mounts, False, denied)
print("OPS-506 native nginx: port 80 byte-identical with and without hausnetz, 8378 proxy, Host with port, denied peers: OK")
