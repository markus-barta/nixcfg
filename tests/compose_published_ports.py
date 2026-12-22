"""Rule behind T144: which Compose ports may be open on every interface (OPS-246).

Docker's published ports bypass the NixOS firewall, so `ports = [ "5432:5432" ]` puts a
database on every interface whatever networking.firewall says. This reads declarations
only: no live listener, and no `network_mode: host` service, whose sockets do go through
the firewall, and no Compose file that a host builds outside environment.etc. A port that names a loopback, tailnet or LAN address passes: that is a
choice, not an accident. No address, 0.0.0.0, :: or a public address needs an exception.

Usage: compose_published_ports.py HOST < {"compose/csb1/docker-compose.yml": {"services": {...}}, ...}
       compose_published_ports.py files    (every Compose YAML file in the repository; needs yq)
"""

import ipaddress
import json
from pathlib import Path
import re
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]

# Every port that is open on all interfaces, with its reason:
# host (or path of a Compose YAML file) -> "service published:target/protocol".
# An entry also fails once nothing publishes it any more.
ALLOWED = {
    "csb0": {
        "traefik 80:80/tcp": "public web entry point: redirect to HTTPS and the ACME HTTP challenge",
        "traefik 443:443/tcp": "public web entry point (HTTPS)",
        "traefik 443:443/udp": "public web entry point (HTTP/3)",
        "traefik 8883:8883/tcp": "public MQTT with TLS and HostSNI in front of mosquitto, which itself stays on loopback",
    },
    "csb1": {
        "traefik 80:80/tcp": "public web entry point: redirect to HTTPS and the ACME HTTP challenge",
        "traefik 443:443/tcp": "public web entry point (HTTPS)",
        "traefik 443:443/udp": "public web entry point (HTTP/3)",
    },
    "hsb0": {
        "hsb0-home 80:80/tcp": "HostDash landing page for the home network",
        "ncps 8501:8501/tcp": "Nix binary cache for the hosts at home",
        "speedtest-tracker 8765:80/tcp": "speedtest history page at hsb0.lan:8765",
    },
    "hsb1": {
        "hsb1-home 80:80/tcp": "HostDash landing page for the home network",
        "mosquitto 1883:1883/tcp": "MQTT for the devices at home and for hsb0 (mqttServer in its hausnetz settings)",
        "mosquitto 9001:9001/tcp": "MQTT over WebSocket; this repository records no client of it",
        "zigbee2mqtt 8888:8888/tcp": "Zigbee2MQTT page at hsb1.lan:8888",
        "apprise 8001:8000/tcp": "Apprise page at hsb1.lan:8001",
        "fritz-tripwire 9000:9000/tcp": "webhook that Uptime Kuma on hsb0 calls",
        "opusweb 3102:3102/tcp": "OPUS page at hsb1.lan:3102",
    },
    "hsb8": {
        "hsb8-home 80:80/tcp": "HostDash landing page for the home network",
        "mosquitto 1883:1883/tcp": "MQTT for the devices in that home (eight LAN clients on 2026-12-22)",
    },
    "hsb9": {
        "hsb9-home 80:80/tcp": "HostDash landing page for the home network",
        "mosquitto 1883:1883/tcp": "MQTT broker for home automation, also open in the host firewall",
    },
}
TOP_LEVEL = {"version", "name", "include", "services", "networks", "volumes", "configs", "secrets", "models"}
PRIVATE = [ipaddress.ip_network(net) for net in (
    "127.0.0.0/8", "::1/128",  # loopback
    "100.64.0.0/10", "fd7a:115c:a1e0::/48",  # tailnet (csb0 headscale config.yaml)
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",  # LAN
)]
# Copied by hand for a first setup (hosts/hsb8/tests/T15-docker-homeassistant.md); no host runs it from here.
EXAMPLE = "hosts/hsb8/examples/docker-compose.yml"


def published(entry):
    """Return (host address, "published:target/protocol"); an empty address means all interfaces."""
    if isinstance(entry, dict):
        address, port, target = (entry.get(key) for key in ("host_ip", "published", "target"))
        protocol = entry.get("protocol")
    else:
        # Split like Docker: target last, published port before it, the rest is the
        # address. That also covers IPv6, with or without brackets.
        # The colon of a default such as ${PORT:-8080} separates nothing.
        mapping, _, protocol = re.sub(r"\$\{([^}:]*)[^}]*\}", r"${\1}", str(entry)).partition("/")
        *host, target = mapping.split(":")
        address, port = ":".join(host[:-1]), host[-1] if host else None
    # Without a published port Docker picks a random one.
    return str(address or "").strip("[]"), f"{port or 'random'}:{target}/{protocol or 'tcp'}"


def is_private(address):
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False  # empty, or a ${VARIABLE} whose value is unknown here
    return any(ip in net for net in PRIVATE)


def problems(scope, specs):
    """Check all Compose specs of one host (or one file) against its part of ALLOWED."""
    found, used = [], set()
    allowed = ALLOWED.get(scope, {})
    for name, spec in specs.items():
        if "include" in spec:
            found.append(f"{scope}: {name} uses include, whose ports are not checked")
        for service, definition in (spec.get("services") or {}).items():
            if "extends" in definition:
                found.append(f"{scope}: {name}: {service} uses extends, whose ports are not checked")
            for entry in definition.get("ports") or []:
                address, port = published(entry)
                if is_private(address):
                    continue
                used.add(f"{service} {port}")
                if f"{service} {port}" not in allowed:
                    found.append(
                        f"{scope}: {name}: {service} publishes {port} on {address or 'all interfaces'}, past the "
                        "NixOS firewall. Bind it to 127.0.0.1, the tailnet or the LAN address, or add it with its "
                        "reason to ALLOWED in tests/compose_published_ports.py"
                    )
    for key in sorted(allowed.keys() - used):
        found.append(f"{scope}: nothing publishes {key!r} any more; remove it from ALLOWED")
    return found


def compose_files():
    """YAML and JSON files in the repository that may be Compose files, such as csb1's hausv-next preview."""
    names = subprocess.run(
        ["git", "-C", REPO, "ls-files", "-z", "*.yml", "*.yaml", "*.json"], check=True, capture_output=True, text=True
    ).stdout.split("\0")
    return [n for n in names if n and n != EXAMPLE and mentions_compose_keys(n, (REPO / n).read_text())]


def mentions_compose_keys(name, text):
    """A cheap first look; is_compose decides. JSON may be indented or on one line."""
    pattern = r'"(services|include)"\s*:' if name.endswith(".json") else r"^[\"']?(services|include)\b"
    return re.search(pattern, text, re.M)


def is_compose(spec):
    """Other files may have services that are no objects, or include something next to keys of their own."""
    if not isinstance(spec, dict):
        return False
    services = spec.get("services")
    if isinstance(services, dict) and all(isinstance(definition, dict) for definition in services.values()):
        return True
    own_keys = {key for key in spec if not str(key).startswith("x-")} - TOP_LEVEL
    return "include" in spec and not own_keys


def host_specs(files):
    """Pick the Compose specs out of a host's files: {name: evaluated spec, text of a file in /etc, or its source}."""
    specs = {}
    for name, content in files.items():
        if isinstance(content, dict) and "fromSource" in content:
            # A file of this repository is read by the run for "files"; a built one cannot be read here.
            tracked = re.search(r"-source/(.+)$", content["fromSource"])
            if "compose" in name and not (tracked and tracked[1] in compose_files()):
                sys.exit(f"{name} is a built file, so its ports cannot be checked; declare it as text")
            continue
        if isinstance(content, str):
            try:
                content = json.loads(content)
            except ValueError:
                if re.search(r"^[\"']?(services|include)\b", content, re.M):
                    sys.exit(f"{name} looks like a Compose file but is not JSON, so its ports cannot be checked")
                continue
        if is_compose(content):
            specs[name] = content
    return specs


def main(scope):
    if scope == "files":
        checks = {}
        for name in compose_files():
            parsed = subprocess.run(["yq", "-o=json", ".", REPO / name], check=True, capture_output=True, text=True)
            spec = json.loads(parsed.stdout)
            if is_compose(spec):
                checks[name] = {"file": spec}
    elif scope in ALLOWED:
        checks = {scope: host_specs(json.load(sys.stdin))}
    else:
        return f"{scope} has no entry in ALLOWED in tests/compose_published_ports.py"
    if not checks:
        return "no Compose file found"
    found = [problem for name, specs in checks.items() for problem in problems(name, specs)]
    if found:
        return "\n".join(found)
    print(f"T144 {scope}: published Compose ports OK in", *(checks if scope == "files" else checks[scope]))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
