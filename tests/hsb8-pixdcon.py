"""OPS-1126: contract of the pixdcon container on hsb8; T37 pipes the evaluated host in."""

import copy
import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HSB8 = Path(__file__).resolve().parent.parent / "hosts/hsb8"
TAILNET = "100.64.0.3"
GUARD = "pixdcon-tailnet-guard.service"
# The approved devices, on purpose a second time: nobody gets access by a change of the list alone.
DEVICES = ["100.64.0.14", "100.64.0.2"]
# Docker must not create the source: without the guard's directory the container does not start.
GUARD_MOUNT = {"type": "bind", "source": "/run/pixdcon-tailnet-guard", "target": "/run/tailnet-guard",
               "read_only": True, "bind": {"create_host_path": False}}
# OPS-1159: the broker has no login, so pixdcon only reads values there and takes no command.
MQTT = {"MOSQUITTO_HOST": "mosquitto", "PIXDCON2_MQTT_ANONYMOUS": "1", "PIXDCON2_MQTT_CONTROL": "0"}
# Every image that hsb8 had pinned before sha-565e36f. None of them knows PIXDCON2_MQTT_CONTROL, so none is kept
# from taking commands. The list is complete and stays as it is; later images know the setting.
TOO_OLD = {
    "720bed1945774711d17d80da6c942e0a57ebc700a6e0d5c86f77bbcffcac80d3",  # sha-0d47fcb
    "752370b947342b2dd89eb15151b27f52fee667e9c9e5f18a1e12bd2e257b84bb",  # sha-1246fd7
    "79004b561185d819ea29108babadea7b50be60fdf2ed50e6933f54c3343c2fe7",  # sha-2b29295
    "c4b06b6f7a745548f5022bf34821f874175b65740402958ff9d3923112ada515",  # sha-4ebc630
    "bca0d9f93a798799795800a42852b3efa64842c16c19db71443cb6f7607a357d",  # sha-5e7bc50
    "99d50a0ab8ca55c9b14fea9be43127b61a232551b9b87169ceb129354cbbe3f1",  # sha-672a9da
    "1dda62833bdf535bd9b288a0c22fbcb3665e6d6d3f1d69e1b06c4085dc618c73",  # sha-7c7036d
    "69648c0c1ce05cfa2799892ce68287f752db7c211c697157401121e8992c243f",  # sha-9e0d79b
    "94a32e1c3fe0ebecf6c3dea48cb3408fc5396b49c6d346615aee3040049626d8",  # sha-c3bd2cb
}


def servers():
    """Tailnet addresses of the fleet's own servers, as their configurations state them."""
    for path in HSB8.parent.glob("*/configuration.nix"):
        for line in path.read_text().splitlines():
            key, _, value = line.partition(" = ")
            if key.strip() == "tailnetAddress":
                yield value.strip('";')


SERVERS = set(servers())
assert TAILNET in SERVERS and len(SERVERS) >= 6, SERVERS


def is_device(address):
    """One tailnet IPv4 address, no range, no name and none of the servers."""
    try:
        return ipaddress.IPv4Address(address) in ipaddress.ip_network("100.64.0.0/10") and address not in SERVERS
    except ValueError:
        return False


def problems(host):
    service, found = host["service"], []

    def require(condition, message):
        if not condition:
            found.append(message)

    tag, _, digest = service["image"].partition("@sha256:")
    require(tag.startswith("ghcr.io/markus-barta/pixdcon2:") and "@" not in tag
            and len(digest) == 64 and set(digest) <= set("0123456789abcdef") and set(digest) != {"0"},
            "the image must be pinned by a real digest, or the weekly update replaces it")
    require(digest not in TOO_OLD, "this image takes commands over MQTT: go back by generation, not by the image")

    require(host["lan"] and service.get("ports") == [f"{ip}:8080:8080" for ip in [*host["lan"], TAILNET]],
            "8080 must be published on the LAN and the tailnet address of the host and nowhere else")
    require(service.get("network_mode") is None, "a host network would listen on every address")
    firewall = host["firewall"]
    for name, rules in {"every interface": firewall, **firewall["interfaces"]}.items():
        opened = [range(port, port + 1) for port in rules["allowedTCPPorts"]]
        opened += [range(r["from"], r["to"] + 1) for r in rules["allowedTCPPortRanges"]]
        require(not any(8080 in ports for ports in opened), f"the NixOS firewall opens 8080 on {name}")

    # check_guard below proves what the script does with the addresses it is given.
    guard, unit = host["guard"], host["guard"]["serviceConfig"]
    program, *devices = unit["ExecStart"].split(" ")
    require(program.endswith("/bin/pixdcon-tailnet-guard"), "the guard's program")
    require(devices == DEVICES, "the list must be exactly the approved devices (DEVICES in this test)")
    require(all(map(is_device, devices)), "the list holds single tailnet addresses of devices: no range, no server")
    require(unit["Type"] == "oneshot" and unit["RemainAfterExit"] is True and guard["wantedBy"] == ["multi-user.target"],
            "the guard is a service of every boot, and done only when its rules are in place")
    require("docker.service" in guard["before"], "dockerd restarts the container at boot, so the guard comes before it")
    require(GUARD in host["compose"]["requires"] and GUARD in host["compose"]["after"],
            "compose must wait for the guard and must not run without it")
    require(not guard["preStop"] and not guard["postStop"] and "ExecStop" not in unit and "ExecStopPost" not in unit,
            "ending the guard must not remove its rules while the container runs")
    require(guard["reloadIfChanged"] is True and unit.get("ExecReload") == unit["ExecStart"],
            "a changed list must replace the rules without a restart, which would run compose again")
    require(unit.get("RuntimeDirectory") == "pixdcon-tailnet-guard" and "RuntimeDirectoryPreserve" not in unit,
            "the directory that the container needs must exist only while the guard is active")
    # At boot Docker publishes the tailnet address before Tailscale has set it (../hosts/hsb8/hausnetz.nix).
    require(host["nonlocalBind"] == 1, "net.ipv4.ip_nonlocal_bind must be 1, or the container has no network after a boot")

    require(service.get("read_only") is True and service.get("cap_drop") == ["ALL"]
            and service.get("security_opt") == ["no-new-privileges:true"] and not service.get("privileged"),
            "read-only root, no capabilities and no-new-privileges")
    require(service.get("mem_limit") == "1g", "memory limit")
    env = dict(item.split("=", 1) for item in service["environment"])
    require(env.get("PIXDCON_CONFIG_PATH") == "/data/config.json" and env.get("WEB_PORT") == "8080", "environment")
    require("env_file" not in service and len(env) == len(service["environment"])
            and {key: value for key, value in env.items() if "MQTT" in key or "MOSQUITTO" in key} == MQTT,
            "MQTT only with these three settings: this host's broker, no login, no commands")

    # Without the directory Docker creates one with open permissions; without config.json the page cannot save.
    require(service["volumes"] == ["/var/lib/pixdcon:/data", GUARD_MOUNT],
            "/data, a directory, and the guard's own directory are the only mounts")
    require("d /var/lib/pixdcon 0700 root root - -" in host["tmpfiles"], "root's own data directory")
    rules = [rule.split() for rule in host["tmpfiles"] if "/var/lib/pixdcon/" in rule]
    require([rule[:6] for rule in rules] == [["C", "/var/lib/pixdcon/config.json", "0600", "root", "root", "-"]],
            "config.json is copied only while it is missing (C, not C+ or f+)")
    require([json.loads(text) for text in host["start"]] == [{"devices": [], "scenes": {}}],
            "empty start configuration")
    # tests/hsb8-hsb9-restic.py proves that the backup script keeps the files below it.
    require("/var/lib:/backup/var/lib:ro" in host["restic"], "Restic must read /var/lib")
    return found


def mutants(host):
    """Every one of these must be refused, or a check above says nothing."""

    def mutant(change):
        copied = copy.deepcopy(host)
        change(copied)
        return copied

    service = lambda **new: lambda h: h["service"].update(new)
    yield "tag without digest", mutant(service(image="ghcr.io/markus-barta/pixdcon2:latest"))
    yield "digest of zeros", mutant(service(image="ghcr.io/markus-barta/pixdcon2:latest@sha256:" + "0" * 64))
    yield "short digest", mutant(service(image="ghcr.io/markus-barta/pixdcon2:latest@sha256:0123abcd"))
    for digest in sorted(TOO_OLD):
        yield f"older image {digest[:8]}", mutant(service(image="ghcr.io/markus-barta/pixdcon2:old@sha256:" + digest))
    yield "another image", mutant(service(image="ghcr.io/someone/pixdcon2:latest@sha256:" + "1" * 64))
    yield "devices in the start configuration", mutant(lambda h: h.update(start=['{"devices": [1], "scenes": {}}']))
    for port in ("8080:8080", "0.0.0.0:8080:8080", "[::]:8080:8080", "100.64.0.3:8080:8080", "192.168.1.101:8080:8080"):
        yield f"published as {port}", mutant(service(ports=[port]))
        yield f"also published as {port}", mutant(lambda h: h["service"]["ports"].append(port))
    yield "host network", mutant(service(network_mode="host"))
    yield "open firewall", mutant(lambda h: h["firewall"]["allowedTCPPorts"].append(8080))
    yield "open firewall range", mutant(lambda h: h["firewall"]["allowedTCPPortRanges"].append({"from": 8000, "to": 8100}))
    yield "open on the tailnet", mutant(lambda h: h["firewall"]["interfaces"].update(
        tailscale0={"allowedTCPPorts": [8080], "allowedTCPPortRanges": []}))
    guard, unit = lambda **new: lambda h: h["guard"].update(new), lambda **new: lambda h: h["guard"]["serviceConfig"].update(new)

    def devices(change):
        """The same list for start and reload, so that only the list itself can be refused."""
        program, *listed = host["guard"]["serviceConfig"]["ExecStart"].split(" ")
        command = " ".join([program, *change(listed)])
        return mutant(unit(ExecStart=command, ExecReload=command))

    for address in ("100.64.0.9", "100.64.0.0/10", "100.64.0.14/31", "0.0.0.0/0", "100.64.0.4", TAILNET, "192.168.1.14", "phone"):
        yield f"list widened by {address}", devices(lambda listed: [*listed, address])
    yield "empty list", devices(lambda listed: [])
    yield "another device instead", devices(lambda listed: [listed[0], "100.64.0.9"])
    yield "another program", mutant(unit(ExecStart="/bin/true 100.64.0.14", ExecReload="/bin/true 100.64.0.14"))
    for key in ("requires", "after"):
        yield f"guard missing in {key} of compose", mutant(lambda h: h["compose"][key].remove(GUARD))
    yield "docker does not wait for the guard", mutant(guard(before=[]))
    yield "guard not started at boot", mutant(guard(wantedBy=[]))
    yield "guard that counts as done too early", mutant(unit(Type="simple"))
    yield "guard that opens the page when it stops", mutant(unit(ExecStop="iptables -F"))
    yield "guard that opens the page after its stop", mutant(guard(postStop="iptables -F"))
    yield "restart for a changed list", mutant(guard(reloadIfChanged=False))
    yield "reload with another list", mutant(unit(ExecReload="/bin/true"))
    yield "guard without its directory", mutant(unit(RuntimeDirectory="other"))
    yield "directory that outlives the guard", mutant(unit(RuntimeDirectoryPreserve="yes"))
    yield "container that starts without the guard", mutant(lambda h: h["service"]["volumes"].pop())
    yield "Docker creates the guard's directory", mutant(lambda h: h["service"]["volumes"][1]["bind"].update(create_host_path=True))
    yield "no bind before Tailscale is up", mutant(lambda h: h.update(nonlocalBind=0))
    yield "writable root", mutant(service(read_only=False))
    yield "env file", mutant(service(env_file=["/run/agenix/x"]))
    for key, value in MQTT.items():
        yield f"without {key}", mutant(lambda h: h["service"]["environment"].remove(f"{key}={value}"))
    for line in ("PIXDCON2_MQTT_CONTROL=1", "MOSQUITTO_HOST=192.168.1.100", "MOSQUITTO_USER=x", "PIXDCON2_MQTT_BASE=x"):
        yield f"also {line}", mutant(lambda h: h["service"]["environment"].append(line))
    yield "commands over MQTT", mutant(service(environment=[
        "PIXDCON2_MQTT_CONTROL=1" if item.startswith("PIXDCON2_MQTT_CONTROL") else item for item in host["service"]["environment"]]))
    yield "single-file mount", mutant(service(volumes=["/var/lib/pixdcon/config.json:/data/config.json", GUARD_MOUNT]))
    yield "data outside the backup", mutant(service(volumes=["/srv/pixdcon:/data", GUARD_MOUNT]))
    yield "no data directory", mutant(lambda h: h["tmpfiles"].remove("d /var/lib/pixdcon 0700 root root - -"))
    for kind in ("C+ ", "f+ "):
        yield f"overwritten by {kind}", mutant(lambda h: h.update(tmpfiles=[
            re.sub("^C ", kind, rule) if "/var/lib/pixdcon/" in rule else rule for rule in h["tmpfiles"]]))
    yield "no start configuration", mutant(lambda h: h.update(tmpfiles=[r for r in h["tmpfiles"] if not r.startswith("C /var/lib/pixdcon/")]))
    yield "/var/lib not in the backup", mutant(lambda h: h["restic"].remove("/var/lib:/backup/var/lib:ro"))


# --- the guard's script against fake iptables tools, never against the rules of this machine ---
# The fake applies what one call does, as one step, and records the table after every step.
FAKE = f"#!{sys.executable}\n" + '''import json, os, sys
from pathlib import Path
root, tool, args = Path(sys.argv[0]).parent, Path(sys.argv[0]).name, sys.argv[1:]
steps = (root / "steps").read_text().splitlines()
table = json.loads(steps[-1])
assert args[:2] == ["-w", "30"], args
action = args[4] if tool == "iptables" else "restore"
if action == os.environ["FAIL"]:
    sys.exit(4)
if action == "restore":
    lines = sys.stdin.read().splitlines()
    assert lines[0] == "*raw" and lines[-1] == "COMMIT", lines
    if args[2:] != ["--noflush"]:
        table = {"PREROUTING": []}
    for line in lines[1:-1]:
        if line[0] == ":":  # creates the chain, or empties it
            table[line[1:].split()[0]] = []
        else:
            append, chain, rule = line.split(" ", 2)
            assert append == "-A", line
            table[chain].append(rule)
else:
    chain, rule = args[5], " ".join(args[6:])
    assert args[2:4] == ["-t", "raw"] and action in ("-C", "-I", "-D"), args
    if action == "-C":
        sys.exit(rule not in table[chain])
    table[chain].insert(0, rule) if action == "-I" else table[chain].remove(rule)
with open(root / "steps", "a") as log:
    log.write(json.dumps(table) + "\\n")
'''


def dropped(table, source, interface="tailscale0", port="8080"):
    """Walk the raw table for one TCP packet, in the order of its rules."""
    packet = {"-i": interface, "-p": "tcp", "--dport": port, "-d": f"{TAILNET}/32"}

    def verdict(chain):
        for rule in table[chain]:
            words = rule.split()
            match = dict(zip(words[::2], words[1::2]))
            target, network = match.pop("-j"), match.pop("-s", "0.0.0.0/0")
            inside = ipaddress.ip_address(source) in ipaddress.ip_network(network, strict=False)
            if not inside or any(packet[key] != value for key, value in match.items()):
                continue
            result = target if target in ("ACCEPT", "DROP", "RETURN") else verdict(target)
            if result != "RETURN":
                return result
            if target == "RETURN":
                break
        return "RETURN"

    return verdict("PREROUTING") == "DROP"


def check_guard(script):
    listed = ("100.64.0.14", "100.64.0.2")
    sources = {f"100.64.{net}.{n}" for net in (0, 1) for n in range(256)} | {"100.100.100.100", "192.168.1.14"}
    others = ["-i tailscale0 -p tcp --dport 8377 -j DROP", "-d 172.18.0.5/32 -j DROP"]  # hausnetz, Docker

    with tempfile.TemporaryDirectory(prefix="ops1126-guard-") as directory:
        root = Path(directory)
        for tool in ("iptables", "iptables-restore"):
            (root / tool).write_text(FAKE)
            (root / tool).chmod(0o700)

        def run(before, devices=listed, fail=""):
            (root / "steps").write_text(json.dumps(before) + "\n")
            env = {"PATH": f"{root}:{os.environ['PATH']}", "FAIL": fail}
            code = subprocess.run(["bash", "-s", "--", *devices], input=script, env=env, text=True,
                                  capture_output=True, timeout=60).returncode
            return code, [json.loads(line) for line in (root / "steps").read_text().splitlines()]

        def closed(table, devices):
            """Every other tailnet device is refused; nothing else is touched."""
            assert {s for s in sources if not dropped(table, s)} == set(devices), devices
            assert not dropped(table, "192.168.1.14", interface="enp2s0f0"), "LAN"
            assert not dropped(table, "100.64.0.9", port="8378") and dropped(table, "100.64.0.14", port="8377")
            assert len(table["PREROUTING"]) == 3 and table["PREROUTING"][-2:] == others, table

        boot = {"PREROUTING": others}
        code, steps = run(boot)
        assert code == 0
        closed(steps[-1], listed)
        active = steps[-1]
        # The same list, a shorter, a longer and an empty one, over the rules of the previous start:
        # never open in between, no second jump.
        for devices in (listed, listed[:1], (*listed, "100.64.0.9"), ()):
            code, steps = run(active, devices)
            assert code == 0
            closed(steps[-1], devices)
            assert all(dropped(step, "100.64.0.77") for step in steps), steps
        # A start that ended after its first call, and one whose chain lost its rules.
        for before in ({**active, "PREROUTING": others}, {**active, "pixdcon-tailnet": []}):
            code, steps = run(before)
            assert code == 0
            closed(steps[-1], listed)
        # A failed call fails the unit, so compose does not run at boot.
        assert all(run(boot, fail=action)[0] != 0 for action in ("restore", "-I"))

        def refuses_all(table):
            """Nobody on the tailnet, listed or not; the LAN and the other rules are untouched."""
            assert all(dropped(table, s) for s in sources), table
            assert not dropped(table, "192.168.1.14", interface="enp2s0f0") and not dropped(table, listed[0], port="8378")
            assert table["PREROUTING"][0] == "-i tailscale0 -p tcp --dport 8080 -j DROP" and table["PREROUTING"][-2:] == others

        # The list cannot be replaced, at boot or while a removed device could still get in: closed for
        # everybody, and a second failure changes nothing. The next success opens it for the new list only,
        # after that list is in place. One more run changes nothing either.
        fewer = listed[:1]
        for before in (boot, active):
            code, steps = run(before, fewer, fail="restore")
            assert code != 0
            refuses_all(steps[-1])
            failed = steps[-1]
            code, steps = run(failed, fewer, fail="restore")
            assert code != 0 and steps == [failed]
            code, steps = run(failed, fewer)
            assert code == 0
            closed(steps[-1], fewer)
            assert all(dropped(step, listed[1]) for step in steps), steps
            repaired = steps[-1]
            code, steps = run(repaired, fewer)
            assert code == 0 and all(step == repaired for step in steps), steps
            code, steps = run(failed, fewer, fail="-D")
            assert code != 0 and all(dropped(steps[-1], s) for s in sources)
            # A busy table is not "no DROP": the unit fails, stays closed, and the next success opens it.
            code, steps = run(failed, fewer, fail="-C")
            assert code != 0 and all(dropped(steps[-1], s) for s in sources), steps
            code, steps = run(steps[-1], fewer)
            assert code == 0 and {s for s in sources if not dropped(steps[-1], s)} == set(fewer), steps


def check_guard_mutants(script):
    accept, drop = 'echo "-A $chain -s $device/32 -j RETURN"', 'echo "-A $chain -j DROP"'
    order = f"  for device; do\n    {accept}\n  done\n"
    closing = "trap '[ $? -eq 0 ] || ensure DROP' EXIT\n"
    reopen = script[script.index("rc=0\n"):]
    for name, old, new in (
        ("drop missing", f"  {drop}\n", ""),
        ("order reversed", f"{order}  {drop}\n", f"  {drop}\n{order}"),
        ("list widened to a range", "$device/32", "$device/24"),
        ("everybody let in", f"  {drop}\n", f'  echo "-A $chain -j RETURN"\n  {drop}\n'),
        ("every interface", "-i tailscale0 ", ""),
        ("another port", "--dport 8080", "--dport 8378"),
        ("other rules flushed", "-w 30 --noflush", "-w 30"),
        ("one more rule per call", '"${raw[@]}" -C "${page[@]}" -j "$1" 2>/dev/null || ', ""),
        ("old list stays after an error", closing, ""),
        ("an error is no error", closing, "trap '[ $? -eq 0 ] || { ensure DROP; exit 0; }' EXIT\n"),
        ("closed for good after an error", reopen, ""),
        ("busy table taken for no DROP", '[ "$rc" -eq 1 ] || exit "$rc"\n', ""),
        ("opened again before the new list is in place", "# One transaction", f"{reopen}\n# One transaction"),
        ("list emptied first, in a step of its own", "{\n  echo", 'printf "*raw\\n:pixdcon-tailnet - [0:0]\\nCOMMIT\\n" | iptables-restore -w 30 --noflush\n{\n  echo'),
        ("failure ignored", "set -euo pipefail", "set -u"),
    ):
        assert script.count(old) == 1, (name, old)
        try:
            check_guard(script.replace(old, new))
        except AssertionError:
            continue
        raise SystemExit(f"self-check: the guard contract accepted: {name}")


if __name__ == "__main__":
    evaluated = json.load(sys.stdin)
    if found := problems(evaluated):
        sys.exit("OPS-1126 hsb8 pixdcon failed:\n" + "\n".join(found))
    accepted = [name for name, bad in mutants(evaluated) if not problems(bad)]
    assert not accepted, f"self-check: accepted {accepted}"
    guard_script = (HSB8 / "pixdcon-tailnet-guard.sh").read_text()
    check_guard(guard_script)
    check_guard_mutants(guard_script)
    print("OPS-1126 hsb8 pixdcon contract and tailnet guard OK")
