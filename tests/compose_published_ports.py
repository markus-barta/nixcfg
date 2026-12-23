"""Rule behind T144: which Compose ports may be open on every interface (OPS-246).

Docker's published ports bypass the NixOS firewall, so `ports = [ "5432:5432" ]` puts a
database on every interface whatever networking.firewall says. This reads declarations
only: no live listener, and no `network_mode: host` service, whose sockets do go through
the firewall, and no Compose file that a host builds outside environment.etc. A port that names a loopback, tailnet or LAN address passes: that is a
choice, not an accident. No address, 0.0.0.0, :: or a public address needs an exception.

A second rule keeps units with an IP allow-list away from these ports on the host's own address
(OPS-895): Docker rewrites that destination to the container's bridge address before the filter of the
unit sees it, and the filter drops it without a word. Allowed are loopback, which goes through
docker-proxy, or an allow-list with the bridge network. The rule reads the unit and the files it names
directly, generated or source. It does not cover: an address from a secret or from a file that such a
file or a source folder names; a bare host name outside a host option or URL (ping hsb1); whether a container listens on the address that a unit uses at all; and
units without an IP allow-list.

Usage: compose_published_ports.py HOST < {"files": {"compose/csb1/docker-compose.yml": {"services": {...}}, ...},
                                          "own": {"192.168.1.101": ["hsb1.lan"]},
                                          "units": {"a.service": {"unit": "...", "/nix/store/...-a.py": "..."}}}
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
# Docker takes the network of a stack from here, unless the Compose file names a subnet.
DOCKER_POOL = "172.16.0.0/12"
# The setting that an address belongs to is the last one before it: --mqtt-host X, "host": "X", HOSTS=a,X
# In argparse the option comes before its default: "--mqtt-host", default="X"
# The limit of 200 characters keeps the search linear on long runs of dashes.
SETTING = re.compile(r"""(?<![\w-])(--?[\w-]{1,200})["']?[= ,]|(?!default\b)\b([\w.-]{1,200})(?:["']?\s*=|["']\s*:|:\s)""")
# A bare name such as hsb1 is an address only in such a setting, with a port or in a URL: HOSTNAME=hsb1 is a label.
ADDRESS = re.compile(r"(?:^-h|host|broker|server|address|addr|url|endpoint)$", re.I)
# Settings with addresses that the unit itself answers on, or that it lets in.
LISTENING = re.compile(r"listen|bind|allow", re.I)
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


def allow_list(lines):
    """The networks in IPAddressAllow; its other words (localhost, link-local, multicast) hold no bridge network."""
    for line in lines:
        name, _, words = line.partition("=")
        for word in words.replace("any", "0.0.0.0/0 ::/0").split() if name == "IPAddressAllow" else []:
            try:
                yield ipaddress.ip_network(word)
            except ValueError:
                continue


def blocked_ports(specs, address, allowed):
    """Published ports that this allow-list closes when a unit uses one of the host's own addresses."""

    def is_open(subnet):
        subnet = ipaddress.ip_network(subnet)
        return any(subnet.version == net.version and subnet.subnet_of(net) for net in allowed)

    ports = set()
    for spec in specs.values():
        for definition in (spec.get("services") or {}).values():
            networks = [(spec.get("networks") or {}).get(name) or {} for name in definition.get("networks") or ["default"]]
            subnets = [part.get("subnet", DOCKER_POOL) for net in networks for part in (net.get("ipam") or {}).get("config") or [{}]]
            if definition.get("network_mode") == "host" or all(map(is_open, subnets)):
                continue
            for bound, port in map(published, definition.get("ports") or []):
                numbers = re.match(r"(\d+)(?:-(\d+))?:", port)  # Not random: no unit can name that one.
                if numbers and bound in ("", "0.0.0.0", "::", address):
                    ports.update(range(int(numbers[1]), int(numbers[2] or numbers[1]) + 1))
    return ports


def named_port(setting, before, after, text):
    """The port that belongs to a host setting: --mqtt-host X --mqtt-port 1883, "host": "X", "port": 1883, -h X -p 1883."""
    prefix = ADDRESS.sub("", setting)
    option = r"-p\b" if setting == "-h" else re.escape(prefix) + "port"
    port = re.compile(rf"""(?<![\w-]){option}["'\s=:,]+(\d+)""", re.I)
    # On the same line, in the same braces and the same command, or anywhere in the file if the name is
    # specific: MQTT_HOST, MQTT_PORT.
    end = r"[{}|;]|&&" if setting == "-h" else r"[{}|]"
    found = port.search(re.split(end, after)[0]) or port.search(re.split(end, before)[-1])
    found = found or re.search(r"\w", prefix) and port.search(text)
    return found[1] if found else None


def own_address_problems(scope, specs, own, units):
    """Units with an IP allow-list that use an own address of the host for a published port."""
    found = [] if own else [f"{scope}: the evaluated host has no address, so its units cannot be checked"]
    for unit, files in units.items():
        known = {path[44:].removesuffix(".drv") for path in files}  # Without /nix/store/ and the hash.
        found += [f"{scope}: {unit}: the check did not get the text of {script}"
                  for script in re.findall(r"/nix/store/\w{32}-([^/\s\"']+\.(?:py|mjs|js|sh))(?![\w/.-])", files["unit"]) if script not in known]
        allowed = list(allow_list(files["unit"].splitlines()))
        for address, names in own.items():
            blocked = blocked_ports(specs, address, allowed)
            for text in files.values() if blocked else []:
                # Generated files come as their derivation, which escapes quotes and line ends.
                text = text.replace("\\n", "\n").replace("\\", "")
                for setting, used, port in address_uses(text, [address, *names]):
                    if port and int(port) not in blocked:
                        continue
                    found.append(
                        f"{scope}: {unit}: {setting} uses the host's own address {used}, "
                        + (f"where a container publishes port {port}" if port else f"names no port, and containers publish {sorted(blocked)}")
                        + ". Docker rewrites that to the bridge address, which IPAddressAllow drops (OPS-895). "
                        "Use 127.0.0.1, or allow the bridge network"
                    )
    return found


def address_uses(text, names):
    """Yield (setting, address, port or None) for every own address that is a destination in this text."""
    uses = re.compile(  # neither a part of a longer name or path nor a network such as 192.168.1.101/32
        rf"(?<![\w.-])(?<![^/]/)\[?({'|'.join(map(re.escape, names))})\]?"
        # the port follows a colon, or as the next argument: nc X 1883, connect("X", 1883)
        r"""(?::(\d+)|["']?(?:\s*,\s*|\s+)["']?(\d+)(?![\w.:-]))?(?![\w-]|\.\w|/\d)""", re.I
    )
    last = None
    for line in text.splitlines():
        for use in uses.finditer(line):
            before, port = line[: use.start()], use[2] or use[3]
            # A list over several lines has its name in an earlier one. An address with a port stands for itself.
            setting = setting_in(before) or not port and last or "a script"
            is_label = re.fullmatch(r"[a-z][^.]*", use[1], re.I) and not (
                port or before.endswith(("/", "@")) or ADDRESS.search(setting)
            )
            if not (line.lstrip().startswith("#") or LISTENING.search(setting) or is_label):
                yield setting, use[1], port or named_port(setting, before, line[use.end() :], text)
        last = (setting_in(line) or last) if line.strip() else None


def setting_in(text):
    keys = SETTING.findall(text)
    return "".join(keys[-1]) if keys else None


def compose_files():
    """YAML and JSON files in the repository that may be Compose files, such as csb1's hausv-next preview."""
    names = subprocess.run(
        ["git", "-C", REPO, "ls-files", "-z", "*.yml", "*.yaml", "*.json"], check=True, capture_output=True, text=True
    ).stdout.split("\0")
    return [n for n in names if n and n != EXAMPLE and mentions_compose_keys((REPO / n).read_text())]


def mentions_compose_keys(text):
    """A cheap first look at any depth, because YAML files may hold JSON on one line; is_compose decides."""
    return re.search(r"\b(services|include)[\"']?\s*:", text)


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
            tracked = content["fromSource"].partition("-source/")[2]
            if "compose" in name and tracked not in compose_files():
                sys.exit(f"{name} is a built file, so its ports cannot be checked; declare it as text")
            continue
        if isinstance(content, str):
            try:
                content = json.loads(content)
            except ValueError:
                if re.search(r"^[\"']?(services|include)[\"']?\s*:", content, re.M):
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
        host = json.load(sys.stdin)
        checks = {scope: host_specs(host["files"])}
    else:
        return f"{scope} has no entry in ALLOWED in tests/compose_published_ports.py"
    if not checks:
        return "no Compose file found"
    found = [problem for name, specs in checks.items() for problem in problems(name, specs)]
    if scope != "files":
        found += own_address_problems(scope, checks[scope], host["own"], host["units"])
    if found:
        return "\n".join(found)
    print(f"T144 {scope}: published Compose ports OK in", *(checks if scope == "files" else checks[scope]))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
