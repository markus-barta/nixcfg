"""OPS-1126: contract of the pixdcon container on hsb8; T37 pipes the evaluated host in."""

import copy
import json
import re
import sys


def problems(host):
    service, found = host["service"], []

    def require(condition, message):
        if not condition:
            found.append(message)

    tag, _, digest = service["image"].partition("@sha256:")
    require(tag.startswith("ghcr.io/markus-barta/pixdcon2:") and "@" not in tag
            and len(digest) == 64 and set(digest) <= set("0123456789abcdef") and set(digest) != {"0"},
            "the image must be pinned by a real digest, or the weekly update replaces it")

    require(host["lan"] and service.get("ports") == [f"{ip}:8080:8080" for ip in host["lan"]],
            "8080 must be published on the LAN address of the host and nowhere else")
    require(service.get("network_mode") is None, "a host network would listen on every address")
    firewall = host["firewall"]
    for name, rules in {"every interface": firewall, **firewall["interfaces"]}.items():
        opened = [range(port, port + 1) for port in rules["allowedTCPPorts"]]
        opened += [range(r["from"], r["to"] + 1) for r in rules["allowedTCPPortRanges"]]
        require(not any(8080 in ports for ports in opened), f"the NixOS firewall opens 8080 on {name}")

    require(service.get("read_only") is True and service.get("cap_drop") == ["ALL"]
            and service.get("security_opt") == ["no-new-privileges:true"] and not service.get("privileged"),
            "read-only root, no capabilities and no-new-privileges")
    require(service.get("mem_limit") == "1g", "memory limit")
    env = dict(item.split("=", 1) for item in service["environment"])
    require(env.get("PIXDCON_CONFIG_PATH") == "/data/config.json" and env.get("WEB_PORT") == "8080", "environment")
    require("env_file" not in service and not any(key.startswith("MOSQUITTO") for key in env), "MQTT must stay off")

    # Without the directory Docker creates one with open permissions; without config.json the page cannot save.
    require(service["volumes"] == ["/var/lib/pixdcon:/data"], "/data is the only mount, and a directory")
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
    yield "another image", mutant(service(image="ghcr.io/someone/pixdcon2:latest@sha256:" + "1" * 64))
    yield "devices in the start configuration", mutant(lambda h: h.update(start=['{"devices": [1], "scenes": {}}']))
    for port in ("8080:8080", "0.0.0.0:8080:8080", "100.64.0.3:8080:8080", "192.168.1.101:8080:8080"):
        yield f"published as {port}", mutant(service(ports=[port]))
    yield "also on the tailnet", mutant(lambda h: h["service"]["ports"].append("100.64.0.3:8080:8080"))
    yield "host network", mutant(service(network_mode="host"))
    yield "open firewall", mutant(lambda h: h["firewall"]["allowedTCPPorts"].append(8080))
    yield "open firewall range", mutant(lambda h: h["firewall"]["allowedTCPPortRanges"].append({"from": 8000, "to": 8100}))
    yield "open on the tailnet", mutant(lambda h: h["firewall"]["interfaces"].update(
        tailscale0={"allowedTCPPorts": [8080], "allowedTCPPortRanges": []}))
    yield "writable root", mutant(service(read_only=False))
    yield "env file", mutant(service(env_file=["/run/agenix/x"]))
    yield "single-file mount", mutant(service(volumes=["/var/lib/pixdcon/config.json:/data/config.json"]))
    yield "data outside the backup", mutant(service(volumes=["/srv/pixdcon:/data"]))
    yield "no data directory", mutant(lambda h: h["tmpfiles"].remove("d /var/lib/pixdcon 0700 root root - -"))
    for kind in ("C+ ", "f+ "):
        yield f"overwritten by {kind}", mutant(lambda h: h.update(tmpfiles=[
            re.sub("^C ", kind, rule) if "/var/lib/pixdcon/" in rule else rule for rule in h["tmpfiles"]]))
    yield "no start configuration", mutant(lambda h: h.update(tmpfiles=[r for r in h["tmpfiles"] if not r.startswith("C /var/lib/pixdcon/")]))
    yield "/var/lib not in the backup", mutant(lambda h: h["restic"].remove("/var/lib:/backup/var/lib:ro"))


if __name__ == "__main__":
    evaluated = json.load(sys.stdin)
    if found := problems(evaluated):
        sys.exit("OPS-1126 hsb8 pixdcon failed:\n" + "\n".join(found))
    accepted = [name for name, bad in mutants(evaluated) if not problems(bad)]
    assert not accepted, f"self-check: accepted {accepted}"
    print("OPS-1126 hsb8 pixdcon contract OK")
