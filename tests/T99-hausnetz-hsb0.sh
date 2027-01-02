#!/usr/bin/env bash
# OPS-207/355: offline declaration/proxy/CI contract; full merged config checked in CI.
set -euo pipefail
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo"

for source in flake.nix hosts/hsb0/configuration.nix hosts/hsb0/docker/compose-spec.nix tests/hausnetz-hsb0-eval.nix; do
  nix-instantiate --parse "$source" >/dev/null
done

# Evaluate the actual host declarations and compose service without fetching
# inputs or realizing derivations. Stub external artifacts for restart triggers.
# shellcheck disable=SC2016 # Python assertions intentionally contain literal dollar signs.
nix-instantiate --eval --strict --json --expr '
  let
    # HNET-45: the Shelly recovery credentials are agenix runtime paths.
    healSecrets = [ "wifi-psk" "mqtt-password" "telegram" "shelly-allow" ];
    # OPS-703: the read-only Home Assistant token is one more runtime agenix path. HNET-979: so is the one that switches the car.
    runtimeSecrets = healSecrets ++ [ "ha-token" "car-control-token" ];
    host = import ./hosts/hsb0/configuration.nix {
      config.age.secrets = builtins.listToAttrs (map (n: {
        name = "hsb0-hausnetz-" + n;
        value.path = "/run/agenix/hsb0-hausnetz-" + n;
      }) runtimeSecrets);
      pkgs.stdenv.hostPlatform.system = "fixture";
      inputs.hostdash.packages.fixture.hsb0.overrideAttrs = f: (f {}) // {
        __toString = _: "hostdash-fixture";
      };
      lib.mkBefore = x: x;
      lib.mkForce = x: x;
      lib.cleanSourceWith = _: "pusher-fixture";
    };
    compose = import ./hosts/hsb0/docker/compose-spec.nix;
  in {
    service = host.services.hausnetz;
    limits = host.systemd.services.hausnetz.serviceConfig;
    firewall = host.networking.firewall;
    ssh = host.programs.ssh;
    proxySource = toString host.environment.etc."hsb0-home-hausnetz.conf".source;
    # The shared module supplies the default config; hsb0 must not override it.
    hasFrontPageOverride = host.environment.etc ? "hostdash-nginx.conf";
    redirectSource = toString host.environment.etc."hsb0-home-hausnetz-redirect.conf".source;
    dnsRules = host.services.adguardhome.settings.user_rules;
    hosts = host.networking.hosts;
    dhcpOptions = host.services.adguardhome.settings.dhcp.dhcpv4.options;
    postRecreate = host.nixcfg.composeStack.postRecreate;
    restartTriggers = map toString host.nixcfg.composeStack.extraRestartTriggers;
    hostdashPostInstall = (builtins.head host.nixcfg.composeStack.extraRestartTriggers).postInstall;
    home = compose.services.hsb0-home;
    hostdashStatus = host.services.hostdash.status;
    healSecretModes = builtins.listToAttrs (map (n: {
      name = n;
      value = (builtins.getAttr ("hsb0-hausnetz-" + n) host.age.secrets).mode;
    }) runtimeSecrets);
  }
' | python3 -c '
import json, sys
c = json.load(sys.stdin)
s, fw, home = c["service"], c["firewall"], c["home"]
assert s["enable"] and s["listen"] == "0.0.0.0:8377"
assert s["allowFrom"] == ["127.0.0.1/32", "::1/128", "172.18.0.0/16"]  # HNET-417: loopback + the bridge nginx dials from
assert s["firewallInterfaces"] == ["br-+", "docker0"]
assert s["discovery"] == {"openFirewallMdns": True, "openFirewallSsdp": True, "mdnsInterfaces": ["enp2s0f0"], "passive": True}
assert s["smarthomeFile"] == "/var/lib/hausnetz-smarthome/automations.json"  # HNET-431: Markus 2026-11-02 17:30, one file, nothing wider
assert s["energy"] == {"enable": True, "liveFile": "/var/lib/hausnetz-energy/live-2027.json", "marketPrices": True, "yearsDir": "/var/lib/hausnetz-energy/years", "guestFile": "/var/lib/hausnetz-energy/guest.json"}, s["energy"]  # OPS-1089, HNET-837
assert s["placeDir"] == "/var/lib/hausnetz-place", s["placeDir"]  # HNET-994
assert "seed" not in s and "leasesFile" not in s["discovery"] and "extraArgs" not in s and "starlink" not in s
# HNET-45 (OPS-470): Shelly recovery in heal mode on the USB stick (rtl8192cu, path-based name); credentials only as runtime agenix paths.
assert s["shellyHeal"] == {"mode": "heal", "interface": "wlp0s26f7u1u3", "addressing": "static", "address": "192.168.33.2/24", "scanInterval": "1m", "wifiSsid": "JHW2211-2.4",
    "wifiPskFile": "/run/agenix/hsb0-hausnetz-wifi-psk", "mqttServer": "192.168.1.101:1883", "mqttUser": "smarthome",
    "mqttPasswordFile": "/run/agenix/hsb0-hausnetz-mqtt-password", "telegramCredentialFile": "/run/agenix/hsb0-hausnetz-telegram",
    "allowMacsFile": "/run/agenix/hsb0-hausnetz-shelly-allow", "mqttPresence": True}, s["shellyHeal"]  # HNET-44: Desk b12218e9
assert c["healSecretModes"] == {n: "400" for n in ("wifi-psk", "mqtt-password", "telegram", "shelly-allow", "ha-token", "car-control-token")}, c["healSecretModes"]
# OPS-703 (HNET pin 65; Markus go on HNET-556 2026-11-26): read-only HA reader, literal LAN IP inside localNetworks, token only as a runtime agenix path.
assert s["homeAssistant"] == {"url": "http://192.168.1.101:8123", "localNetworks": ["192.168.1.0/24"], "tokenFile": "/run/agenix/hsb0-hausnetz-ha-token"}, s["homeAssistant"]
# HNET-979 (HNET pin 144; go on the ticket): the car. Its own token only as a runtime agenix path, never the reading one; the picture as text, so it never gets into the store.
car = s["car"]
assert {k: car[k] for k in car if k != "credits"} == {"name": "Model X", "entities": "model_x_markus", "price": "sensor.epex_spot_data_total_price", "batteryKWh": 86, "wallKW": 11,
    "picture": "/var/lib/hausnetz-car/model-x.webp", "model": "/var/lib/hausnetz-car/model-x.glb", "modelTurn": 132, "controlTokenFile": "/run/agenix/hsb0-hausnetz-car-control-token"}, car
assert [c2["link"].startswith("https://sketchfab.com/3d-models/") for c2 in car["credits"]] == [True, True], car["credits"]
assert fw["enable"] and 8377 not in fw["allowedTCPPorts"] and all(p not in fw["allowedUDPPorts"] for p in (5353, 1901))
assert c["limits"] == {"MemoryMax": "512M", "CPUQuota": "50%", "Nice": 10}
assert home.get("network_mode", "bridge") == "bridge"
assert home["ports"] == ["80:80", "100.64.0.6:8378:8378"]  # OPS-1013: IPv4 tailnet bind only.
assert home["extra_hosts"] == ["host.docker.internal:host-gateway"]
assert "/etc/hsb0-home-hausnetz.conf:/etc/nginx/conf.d/hausnetz.conf:ro" in home["volumes"]
assert "/etc/hsb0-home-hausnetz-redirect.conf:/etc/nginx/hostdash-extra/hausnetz-redirect.conf:ro" in home["volumes"]
assert "/etc/hostdash-nginx.conf:/etc/nginx/conf.d/default.conf:ro" in home["volumes"]
assert "/var/lib/videos:/srv/videos:ro" in home["volumes"]  # OPS-380
assert "/etc/hsb0-home-videos.conf:/etc/nginx/hostdash-extra/videos.conf:ro" in home["volumes"]
assert "/var/lib/pharosfleet:/srv/fleet:ro" in home["volumes"]  # OPS-508/509
assert "/etc/hsb0-home-fleet.conf:/etc/nginx/hostdash-extra/fleet.conf:ro" in home["volumes"]
assert c["proxySource"].endswith("/hosts/hsb0/docker/hsb0-home-hausnetz.conf")
assert c["hasFrontPageOverride"] is False
assert c["redirectSource"].endswith("/hosts/hsb0/docker/hsb0-home-hausnetz-redirect.conf")
assert any(t.endswith("/modules/files/hostdash-nginx.conf") for t in c["restartTriggers"])
assert c["postRecreate"] == ["hsb0-home"]
assert "url: \"http://hausnetz.lan/\", sameHost: false, path: \"/\"" in c["hostdashPostInstall"]
for name in ("hausnetz.lan", "hausnetz"):
    assert f"||{name}^$dnsrewrite=NOERROR;A;192.168.1.99" in c["dnsRules"]
assert c["hosts"]["192.168.1.99"] == ["hsb0", "hsb0.lan", "hausnetz.lan", "hausnetz"]
for name in ("hausnetz.lan", "hausnetz"):
    assert [ip for ip, names in c["hosts"].items() if name in names] == ["192.168.1.99"]
assert "15 text lan" in c["dhcpOptions"]
for snippet in ("hsb0-home-hausnetz-redirect.conf", "hsb0-home-hausnetz.conf", "hsb0-home-inflight.conf", "hsb0-home-videos.conf", "hsb0-home-fleet.conf"):
    assert any(t.endswith("/hosts/hsb0/docker/" + snippet) for t in c["restartTriggers"]), snippet
ssh = c["ssh"]
assert "Match host github.com localuser root" in ssh["extraConfig"]
assert "IdentityFile /root/.ssh/hausnetz_deploy" in ssh["extraConfig"]
assert "IdentitiesOnly yes" in ssh["extraConfig"]
assert ssh["extraConfig"].strip().endswith("Host *")
assert ssh["knownHosts"]["github.com"]["publicKey"] == "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
status = c["hostdashStatus"]
assert status["enable"] and status["host"] == "hsb0"
assert {
    "hausnetz.service", "ncps-warmer.timer", "ib-gateway-session.timer",
    "uptime-kuma.service", "compose-hsb0-update.timer", "lg-devmode-renew.timer",
}.issubset(status["units"])
assert status["httpProbes"]["hsb0-home"] == "http://127.0.0.1:80/inflight/"
print("OPS-207 evaluated host declarations: OK")
'

python3 - <<'PY'
import copy
import json
import re
import os
import stat
import subprocess
import tempfile
from pathlib import Path

# Exercise the actual merged-config checker offline, including negative cases
# for a global/ranged opening or an SSDP reply port on another interface.
# CI separately applies this checker to the full real module merge.
fixture = {
    'services': {'hausnetz': {
        'enable': True, 'listen': '0.0.0.0:8377', 'firewallInterfaces': ['br-+', 'docker0'],
        'seed': None, 'extraArgs': [], 'starlink': True,
        'hostdashSources': {'hsb0': 'http://192.168.1.99/', 'hsb1': 'http://192.168.1.101/'},
        'energy': {'enable': True}, 'discovery': {
            'leasesFile': '/var/lib/AdGuardHome/data/leases.json', 'openFirewallMdns': True, 'mdnsInterfaces': ['enp2s0f0'],
            'openFirewallSsdp': True, 'ssdpPort': 1901, 'ssdpInterfaces': ['enp2s0f0'],
            'passive': True, 'passiveInterfaces': ['enp2s0f0'], 'webCheck': True}},
        'adguardhome': {'settings': {'user_rules': [
            '||hausnetz.lan^$dnsrewrite=NOERROR;A;192.168.1.99',
            '||hausnetz^$dnsrewrite=NOERROR;A;192.168.1.99']}}},
    'networking': {'hosts': {'192.168.1.99': ['hsb0', 'hsb0.lan', 'hausnetz.lan', 'hausnetz']},
        'nftables': {'enable': False}, 'firewall': {
        'enable': True, 'trustedInterfaces': [], 'allowedTCPPorts': [], 'allowedTCPPortRanges': [],
        'allowedUDPPorts': [], 'allowedUDPPortRanges': [], 'interfaces': {
            'br-+': {'allowedTCPPorts': [8377]}, 'docker0': {'allowedTCPPorts': [8377]},
            'enp2s0f0': {'allowedUDPPorts': [5353, 1901]}}}},
    'systemd': {'services': {'hausnetz': {'serviceConfig': {
        'StateDirectory': 'hausnetz', 'ExecStart': '"hausnetz" "--allow-from" "127.0.0.1/32,::1/128,172.18.0.0/16" "--ssdp-port" "1901" "--shelly-heal-mqtt-presence=true" "--hostdash" "hsb0=http://192.168.1.99/" "--hostdash" "hsb1=http://192.168.1.101/" "--passive" "--passive-interfaces" "enp2s0f0" "--energy" "--energy-reader-socket" "/run/hausnetz-invoice-reader.sock"',
        'RestrictAddressFamilies': ['AF_INET', 'AF_INET6', 'AF_NETLINK', 'AF_PACKET', 'AF_UNIX'],
        'MemoryMax': '512M', 'CPUQuota': '50%', 'Nice': 10, 'SupplementaryGroups': ['hausnetz-leases', 'hausnetz-shelly', 'hausnetz-smarthome', 'hausnetz-sheets', 'hausnetz-invoice']}},
        'hausnetz-invoice-reader@': {'serviceConfig': {'PrivateNetwork': True, 'RestrictAddressFamilies': ['AF_UNIX'], 'DynamicUser': True, 'NoNewPrivileges': True}}},
        'sockets': {'hausnetz-invoice-reader': {'listenStreams': ['/run/hausnetz-invoice-reader.sock'], 'socketConfig': {
            'SocketUser': 'root', 'SocketGroup': 'hausnetz-invoice', 'SocketMode': '0660', 'Accept': True, 'MaxConnections': 1}}}},
    'environment': {'etc': {
        'hostdash-nginx.conf': {'source': '/modules/files/hostdash-nginx.conf'},
        'hsb0-home-hausnetz.conf': {'source': '/hosts/hsb0/docker/hsb0-home-hausnetz.conf'},
        'hsb0-home-hausnetz-redirect.conf': {'source': '/hosts/hsb0/docker/hsb0-home-hausnetz-redirect.conf'}}},
    'nixcfg': {'composeStack': {'extraRestartTriggers': [
        '/hosts/hsb0/docker/hsb0-home-hausnetz.conf', '/hosts/hsb0/docker/hsb0-home-inflight.conf',
        '/hosts/hsb0/docker/hsb0-home-videos.conf', '/hosts/hsb0/docker/hsb0-home-fleet.conf',
        '/modules/files/hostdash-nginx.conf', '/hosts/hsb0/docker/hsb0-home-hausnetz-redirect.conf']}},
}

def check_fixture(config):
    expression = 'import ./tests/hausnetz-hsb0-eval.nix { config = builtins.fromJSON ' + json.dumps(json.dumps(config)) + "; lib = {" + '''
      hasInfix = needle: text: builtins.replaceStrings [ needle ] [ "" ] text != text;
      hasSuffix = suffix: text: let
        offset = builtins.stringLength text - builtins.stringLength suffix;
      in offset >= 0 && builtins.substring offset (builtins.stringLength suffix) text == suffix;
    }; }
'''
    return json.loads(subprocess.check_output(['nix-instantiate', '--eval', '--strict', '--json', '--expr', expression], text=True))

checks = check_fixture(fixture)
assert all(checks.values()), checks
for path, value, failed_check in (
    (('networking', 'firewall', 'allowedUDPPorts'), [1901], 'noGlobalSsdp'),
    (('networking', 'firewall', 'allowedUDPPortRanges'), [{'from': 1900, 'to': 1902}], 'noGlobalSsdp'),
    (('networking', 'firewall', 'interfaces', 'docker0', 'allowedUDPPorts'), [1901], 'noOtherInterfaceSsdp'),
    (('networking', 'firewall', 'interfaces', 'docker0', 'allowedUDPPortRanges'), [{'from': 1900, 'to': 1902}], 'noOtherInterfaceSsdp'),
    (('networking', 'firewall', 'interfaces', 'enp2s0f0', 'allowedUDPPorts'), [5353], 'ssdpReachable'),
    (('services', 'hausnetz', 'discovery', 'ssdpInterfaces'), ['docker0'], 'ssdpLanOnly'),
    (('services', 'hausnetz', 'discovery', 'ssdpPort'), 1900, 'ssdpPort'),
    (('services', 'hausnetz', 'discovery', 'openFirewallSsdp'), False, 'ssdpEnabled'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'ExecStart'), '"hausnetz"', 'ssdpArgument'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'RestrictAddressFamilies'), ['AF_INET', 'AF_UNIX'], 'netlinkAllowed'),
    (('services', 'hausnetz', 'discovery', 'passive'), False, 'passiveEnabled'),
    (('services', 'hausnetz', 'discovery', 'webCheck'), False, 'webCheckAllowed'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'ExecStart'), '"hausnetz" "--ssdp-port" "1901" "--web-check=false" "--passive" "--passive-interfaces" "enp2s0f0"', 'noWebCheckFlag'),
    (('services', 'hausnetz', 'starlink'), False, 'starlinkAllowed'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'ExecStart'), '"hausnetz" "--ssdp-port" "1901" "--starlink=false" "--passive" "--passive-interfaces" "enp2s0f0"', 'noStarlinkFlag'),
    (('services', 'hausnetz', 'discovery', 'leasesFile'), None, 'leasesFromAdguard'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'SupplementaryGroups'), [], 'leasesCopyGroupOnly'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'SupplementaryGroups'), ['hausnetz-leases'], 'leasesCopyGroupOnly'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'SupplementaryGroups'), ['hausnetz-leases', 'hausnetz-shelly'], 'leasesCopyGroupOnly'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'SupplementaryGroups'), ['hausnetz-leases', 'hausnetz-shelly', 'hausnetz-smarthome'], 'leasesCopyGroupOnly'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'SupplementaryGroups'), ['hausnetz-leases', 'hausnetz-shelly', 'hausnetz-smarthome', 'hausnetz-sheets'], 'leasesCopyGroupOnly'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'SupplementaryGroups'), ['hausnetz-leases', 'hausnetz-shelly', 'hausnetz-smarthome', 'hausnetz-sheets', 'hausnetz-invoice', 'wheel'], 'leasesCopyGroupOnly'),
    (('services', 'hausnetz', 'hostdashSources'), {'hsb0': 'http://192.168.1.99/'}, 'hostdashSources'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'ExecStart'), '"hausnetz" "--hostdash" "hsb0=http://192.168.1.99/"', 'hostdashArguments'),
    (('services', 'hausnetz', 'energy', 'enable'), False, 'energyEnabled'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'ExecStart'), '"hausnetz" "--energy" "--energy-reader-socket" "/run/other.sock"', 'energyArguments'),
    (('systemd', 'sockets', 'hausnetz-invoice-reader', 'listenStreams'), ['0.0.0.0:8379'], 'invoiceSocketPrivate'),
    (('systemd', 'sockets', 'hausnetz-invoice-reader', 'listenStreams'), ['/run/hausnetz-invoice-reader.sock', '0.0.0.0:8379'], 'invoiceSocketPrivate'),
    (('systemd', 'sockets', 'hausnetz-invoice-reader', 'listenDatagrams'), ['0.0.0.0:8379'], 'invoiceSocketPrivate'),
    (('systemd', 'sockets', 'hausnetz-invoice-reader', 'socketConfig', 'ListenStream'), '0.0.0.0:8379', 'invoiceSocketPrivate'),
    (('systemd', 'sockets', 'hausnetz-invoice-reader', 'socketConfig', 'ListenDatagram'), '0.0.0.0:8379', 'invoiceSocketPrivate'),
    (('systemd', 'sockets', 'hausnetz-invoice-reader', 'socketConfig', 'SocketMode'), '0666', 'invoiceSocketPrivate'),
    (('systemd', 'sockets', 'hausnetz-invoice-reader', 'socketConfig', 'SocketGroup'), 'users', 'invoiceSocketPrivate'),
    (('systemd', 'services', 'hausnetz-invoice-reader@', 'serviceConfig', 'PrivateNetwork'), False, 'invoiceReaderIsolated'),
    (('systemd', 'services', 'hausnetz-invoice-reader@', 'serviceConfig', 'RestrictAddressFamilies'), ['AF_UNIX', 'AF_INET'], 'invoiceReaderIsolated'),
    (('systemd', 'services', 'hausnetz-invoice-reader@', 'serviceConfig', 'DynamicUser'), False, 'invoiceReaderIsolated'),
    (('services', 'hausnetz', 'discovery', 'passiveInterfaces'), ['enp2s0f0', 'docker0'], 'passiveLanOnly'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'ExecStart'), '"hausnetz" "--ssdp-port" "1901"', 'passiveArgument'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'ExecStart'), '"hausnetz" "--ssdp-port" "1901" "--passive" "--passive-interfaces" "enp2s0f0"', 'mqttPresenceArgument'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'ExecStart'), '"hausnetz" "--ssdp-port" "1901" "--shelly-heal-mqtt-presence=false" "--passive" "--passive-interfaces" "enp2s0f0"', 'mqttPresenceArgument'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'ExecStart'), '"hausnetz" "--ssdp-port" "1901" "--shelly-heal-mqtt-presence=true" "--passive" "--passive-interfaces" "enp2s0f0"', 'allowFromArgument'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'ExecStart'), '"hausnetz" "--allow-from" "127.0.0.1/32,::1/128,172.17.0.0/16,172.18.0.0/16" "--ssdp-port" "1901"', 'allowFromArgument'),
    (('systemd', 'services', 'hausnetz', 'serviceConfig', 'RestrictAddressFamilies'), ['AF_INET', 'AF_NETLINK', 'AF_UNIX'], 'packetAllowed'),
    (('environment', 'etc', 'hostdash-nginx.conf', 'source'), '/hosts/hsb0/docker/front-page-nginx.conf', 'hostdashDefaultSource'),
    (('services', 'adguardhome', 'settings', 'user_rules'), [], 'hausnetzDns'),
    (('networking', 'hosts'), {}, 'hausnetzHosts'),
    (('networking', 'hosts', '192.168.1.99'), ['hsb0', 'hsb0.lan', 'hausnetz'], 'hausnetzHosts'),
    (('networking', 'hosts', '192.168.1.99'), ['hsb0', 'hsb0.lan', 'hausnetz.lan'], 'hausnetzHosts'),
    (('networking', 'hosts', '192.168.1.99'), ['hausnetz.lan', 'hausnetz'], 'hausnetzHosts'),
    (('networking', 'hosts', '192.168.1.100'), ['hausnetz.lan'], 'hausnetzHosts'),
    (('nixcfg', 'composeStack', 'extraRestartTriggers'), fixture['nixcfg']['composeStack']['extraRestartTriggers'][:-1], 'proxyRestartTriggers'),
    (('nixcfg', 'composeStack', 'extraRestartTriggers'), fixture['nixcfg']['composeStack']['extraRestartTriggers'][:-2] + fixture['nixcfg']['composeStack']['extraRestartTriggers'][-1:], 'hostdashRestartTrigger'),
    (('nixcfg', 'composeStack', 'extraRestartTriggers'), ['/hosts/hsb0/docker/hsb0-home-hausnetz.conf'], 'proxyRestartTriggers'),
    (('nixcfg', 'composeStack', 'extraRestartTriggers'), ['/hosts/hsb0/docker/hsb0-home-inflight.conf'], 'proxyRestartTriggers'),
    (('nixcfg', 'composeStack', 'extraRestartTriggers'), ['/hosts/hsb0/docker/hsb0-home-hausnetz.conf', '/hosts/hsb0/docker/hsb0-home-inflight.conf'], 'proxyRestartTriggers'),
    (('nixcfg', 'composeStack', 'extraRestartTriggers'), ['/hosts/hsb0/docker/hsb0-home-hausnetz.conf', '/hosts/hsb0/docker/hsb0-home-inflight.conf', '/hosts/hsb0/docker/hsb0-home-videos.conf'], 'proxyRestartTriggers'),
):
    changed = copy.deepcopy(fixture)
    node = changed
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    assert check_fixture(changed)[failed_check] is False, failed_check

proxy = Path('hosts/hsb0/docker/hsb0-home-hausnetz.conf').read_text()
redirect = re.search(r'location = /ops\s*\{([^}]+)\}', proxy)[1]
legacy = re.search(r'location /ops/\s*\{([^}]+)\}', proxy)[1]
app = re.search(r'location /\s*\{([^}]+)\}', proxy)[1]
archive = re.search(r'location = /api/import\s*\{([^}]+)\}', proxy)[1]
for location in (redirect, legacy, app, archive):
    assert re.search(r'allow 192\.168\.1\.0/24;\s*deny all;', location)
# Redirect only after access checks; internally rewrite writes before returning 301.
for location in (redirect, legacy):
    assert not re.search(r'^\s*return\s', location, re.M)
    assert 'try_files "" @hausnetz_ops_redirect;' in location
assert 'client_max_body_size 257m;' in legacy
# Read the named block with balanced braces, including its nested if blocks.
# A matching guard in the short-host vhost must not satisfy this assertion.
tokens = re.findall(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|#[^\n]*|[{};]|[^\s{};]+', proxy)
tokens = [token for token in tokens if not token.startswith('#')]
start = tokens.index('@hausnetz_ops_redirect')
# Earlier try_files references carry a trailing semicolon token.
while tokens[start + 1] != '{':
    start = tokens.index('@hausnetz_ops_redirect', start + 1)
depth, end = 1, start + 2
while depth:
    depth += (tokens[end] == '{') - (tokens[end] == '}')
    end += 1
ops_redirect = ' '.join(tokens[start + 2:end - 1])
assert 'if ($request_method !~ ^(GET|HEAD)$) { rewrite ^/ops(?:/(.*))?$ /$1 last ; }' in ops_redirect
assert 'if ($request_uri ~ "^/ops(?:/+)?(.*)$" ) { return 301 /$1 ; }' in ops_redirect
assert 'client_max_body_size 13m;' in app
assert 'client_max_body_size 257m;' in archive
assert 'proxy_pass http://host.docker.internal:8377/;' in app
assert 'proxy_pass http://host.docker.internal:8377/api/import;' in archive
settings = lambda location: [line.strip() for line in location.splitlines() if line.strip()]
assert settings(archive.replace('257m;', '13m;').replace(':8377/api/import;', ':8377/;')) == settings(app)
for location in (app, archive):
    for directive in ('proxy_buffering off;', 'proxy_http_version 1.1;',
                      'proxy_set_header Connection "";', 'proxy_read_timeout 1h;',
                      'proxy_cache off;', 'proxy_hide_header Cache-Control;',
                      'add_header Cache-Control "no-store" always;'):
        assert directive in location, directive
# OPS-774: the rendered nginx servers and redirect CSP are checked below.

pin = '411c3b93f5cb8e89d5376b71473d7c9ba7865aaa'  # HNET pin 157 (v270102121347.0.0); repo in inspr-at
# hsb8's input may name the same release, so only the hausnetz block counts.
block = Path('flake.nix').read_text().split('\n    hausnetz = {\n', 1)[1].split('\n    };\n', 1)[0]
assert f'      url = "git+ssh://git@github.com/inspr-at/hausnetz?rev={pin}";' in block.split('\n'), block
lock = json.loads(Path('flake.lock').read_text())
assert lock['nodes'][lock['root']]['inputs']['hausnetz'] == 'hausnetz'
node = lock['nodes']['hausnetz']
assert node['inputs'] == {'nixpkgs': ['nixpkgs']}
for source in ('locked', 'original'):
    assert node[source]['type'] == 'git' and node[source]['rev'] == pin
    assert node[source]['url'] == 'ssh://git@github.com/inspr-at/hausnetz'
assert node['locked']['narHash'] == 'sha256-HZWwNQde6nZcHF7wUi1AkW9dIklcmPUiKLal9E9ujwc='
assert node['locked']['lastModified'] == 1798892047
assert node['locked']['revCount'] == 4234  # git rev-list --count of the pin (pin 146: 3819 + 415)
imports = [p for p in Path('hosts').rglob('*.nix') if 'inputs.hausnetz.nixosModules.default' in p.read_text()]
assert imports == [Path('hosts/hsb0/configuration.nix')], imports

workflows = ('check', 'pharos-system-update', 'update-flake-lock', 'pharos-release-rollout')
for name in workflows:
    text = Path(f'.github/workflows/{name}.yml').read_text()
    # OPS-911: allow only the GitHub App helper in a step env isolated from hausnetz.
    allowed_git_config = 0
    job_section = re.search(r'^jobs:\n(.*?)(?=^[^\s#]|\Z)', text, re.M | re.S)[1]
    for block in re.findall(r'^    steps:\n(.*?)(?=^ {0,4}[^\s#]|\Z)', job_section, re.M | re.S):
        for step in re.split(r'^      - ', block, flags=re.M)[1:]:
            if 'GIT_CONFIG_' not in step:
                continue
            assert not re.search(r'hausnetz|GIT_SSH_COMMAND', step, re.I), name
            env = re.search(r'(?:\A|^ {8})env:\n(.*?)(?=^ {0,8}\S|\Z)', step, re.M | re.S)
            assert env, name
            entries = re.split(r'^ {10}(?=\S)', env[1], flags=re.M)
            config = sorted(entry.rstrip() for entry in entries if 'GIT_CONFIG_' in entry)
            assert config == [
                'GIT_CONFIG_COUNT: "1"',
                'GIT_CONFIG_KEY_0: credential.https://github.com.helper',
                'GIT_CONFIG_VALUE_0: "!gh auth git-credential"',
            ], name
            allowed_git_config += len(config)
    # Account for every occurrence, including job/workflow env and shell scripts.
    assert text.count('GIT_CONFIG_') == allowed_git_config, name
    assert 'HAUSNETZ_DEPLOY_KEY' not in text.split('jobs:', 1)[0], name
    uses = list(re.finditer(r'uses: \./\.github/actions/hausnetz-input\n\s+with:\n\s+deploy-key: \$\{\{ secrets\.HAUSNETZ_DEPLOY_KEY \}\}', text))
    assert len(uses) == (3 if name == 'check' else 0 if name in ('update-flake-lock', 'pharos-release-rollout') else 1), name
    assert text.count('secrets.HAUSNETZ_DEPLOY_KEY') == len(uses), name
    if name == 'check':
        jobs = dict(re.findall(r'^  ([\w-]+):\n(.*?)(?=^  [\w-]+:\n|\Z)', text.split('jobs:', 1)[1], re.M | re.S))
        assert 'secrets.NIXCFG_AUTOMATION_APP_' not in text
        assert 'secrets.INSPR_RELEASE_READER_APP_' not in text
        assert "if: matrix.host == 'hsb0' || matrix.host == 'hsb8' || matrix.host == 'hsb9'\n        uses: ./.github/actions/hausnetz-input" in jobs['check']
        private_shards = [name for name, job in jobs.items()
                          if name.startswith('pharos-contracts-') and 'uses: ./.github/actions/hausnetz-input' in job]
        assert len(private_shards) == 2, private_shards
        for shard in private_shards:
            assert "if: steps.pin.outputs.pin_only != 'true'\n        uses: ./.github/actions/hausnetz-input" in jobs[shard]
        assert all('hausnetz-input' not in job for name, job in jobs.items() if name not in ('check', *private_shards))

# Only T38 (every host) and, in its own shard, T37 (hsb8) get the SSH override; later evals reuse the
# stored locked sources. The private key is cleaned up in the next step even when the consumer fails.
consumers, cleanup_scripts = {}, set()
for shard in private_shards:
    steps = re.split(r'^      - ', jobs[shard], flags=re.M)[1:]
    key_index, = [i for i, step in enumerate(steps) if 'uses: ./.github/actions/hausnetz-input' in step]
    consumer, = re.findall(r'^        run: .*?tests/(T\d+)-', steps[key_index + 1], re.M)
    consumers[consumer] = steps
    assert 'id: hausnetz-input' in steps[key_index]
    assert 'persist-ssh-command: "false"' in steps[key_index]
    assert 'GIT_SSH_COMMAND: ${{ steps.hausnetz-input.outputs.git-ssh-command }}' in steps[key_index + 1]
    assert all('GIT_SSH_COMMAND' not in step for step in steps[key_index + 2:])
    cleanup = steps[key_index + 2]
    assert re.match(r'name: Clean up private hsb[08] input access \(OPS-(355|506)\)\n', cleanup), cleanup
    assert "if: always() && steps.pin.outputs.pin_only != 'true'\n" in cleanup
    # The YAML ends the script at the first blank line or comment of the next step.
    cleanup_scripts.add('\n'.join(line[10:] for line in re.split(r'\n(?=\n|      #)', cleanup.split('        run: |\n', 1)[1])[0].splitlines()))
assert sorted(consumers) == ['T37', 'T38'], sorted(consumers)
cleanup_script, = cleanup_scripts
assert any('run: bash tests/T14-pharos-system-update.sh' in step for step in consumers['T38'])

# Execute the real composite action script with a non-secret fixture. No SSH
# connection is made; prove file modes, host pinning and absence from logs/env.
action = Path('.github/actions/hausnetz-input/action.yml').read_text()
script = '\n'.join(line[8:] for line in action.split('      run: |\n', 1)[1].splitlines())
assert 'HAUSNETZ_DEPLOY_KEY: ${{ inputs.deploy-key }}' in action
assert 'ssh-keyscan ' not in script
with tempfile.TemporaryDirectory(prefix='ops207-ci-') as tmp:
    output = Path(tmp, 'github-env')
    output.write_text('')
    step_output = Path(tmp, 'github-output')
    fixture_key = 'OPS-207 non-secret deploy-key fixture'
    child_env = dict(os.environ, RUNNER_TEMP=tmp, GITHUB_ENV=str(output), GITHUB_OUTPUT=str(step_output),
                     HAUSNETZ_DEPLOY_KEY=fixture_key, PERSIST_SSH_COMMAND='true')
    result = subprocess.run(['bash', '-c', script], env=child_env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert fixture_key not in result.stdout + result.stderr + output.read_text() + step_output.read_text()
    ssh_dir, = Path(tmp).glob('hausnetz-ssh.*')
    assert stat.S_IMODE(ssh_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((ssh_dir / 'key').stat().st_mode) == 0o600
    assert (ssh_dir / 'key').read_text() == fixture_key + '\n'
    assert (ssh_dir / 'known_hosts').read_text() == 'github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl\n'
    assert all(option in output.read_text() for option in ('-F /dev/null', 'IdentitiesOnly=yes', 'BatchMode=yes', 'UserKnownHostsFile=', 'GlobalKnownHostsFile=/dev/null', 'StrictHostKeyChecking=yes'))
    assert step_output.read_text().removeprefix('git-ssh-command=') == output.read_text().removeprefix('GIT_SSH_COMMAND=')
    child_env['HAUSNETZ_DEPLOY_KEY'] = ''
    result = subprocess.run(['bash', '-c', script], env=child_env, capture_output=True, text=True)
    assert result.returncode != 0 and 'HAUSNETZ_DEPLOY_KEY is required' in result.stderr
    unrelated = Path(tmp, 'unrelated-job-file')
    unrelated.write_text('keep')
    for _ in range(2):  # Cleanup also tolerates a skipped or failed key step.
        result = subprocess.run(['bash', '-c', cleanup_script], env=child_env, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        assert not list(Path(tmp).glob('hausnetz-ssh.*'))
        assert unrelated.read_text() == 'keep'

    # T38-only mode never exports the override to the job environment, so
    # subsequent steps truly have it unset rather than set to an empty string.
    output.write_text('')
    step_output.write_text('')
    child_env.update(HAUSNETZ_DEPLOY_KEY=fixture_key, PERSIST_SSH_COMMAND='false')
    result = subprocess.run(['bash', '-c', script], env=child_env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert output.read_text() == ''
    assert step_output.read_text().startswith('git-ssh-command=ssh ')
    assert fixture_key not in result.stdout + result.stderr + step_output.read_text()
    result = subprocess.run(['bash', '-c', cleanup_script], env=child_env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert not list(Path(tmp).glob('hausnetz-ssh.*'))
    assert output.read_text() == ''

# Run the declared warmer against a fake Nix. Fail hsb0 while allowing later
# hosts to warm, and prove that a dry-run failure cannot look already cached.
warmer = subprocess.check_output(['nix-instantiate', '--eval', '--strict', '--json', '--expr', '''
  (import ./hosts/hsb0/configuration.nix {
    pkgs = {}; config = {}; inputs = {}; lib.mkBefore = x: x;
  }).systemd.services.ncps-warmer.script
'''], text=True)
warmer = json.loads(warmer)
with tempfile.TemporaryDirectory(prefix='ops207-warmer-') as tmp:
    root = Path(tmp)
    (root / 'git').write_text('#!/usr/bin/env bash\nexit 0\n')
    (root / 'nix').write_text('''#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$WARMER_CALLS"
if [[ "$*" == *nixosConfigurations.hsb0* && "$FAIL_HSB0" == 1 ]]; then
  echo 'fixture: private input unavailable' >&2
  exit 1
fi
if [[ "$WARMER_FETCH" == 1 ]]; then
  printf 'these paths will be fetched:\\n  /nix/store/fixture-substitute\\n' >&2
fi
''')
    (root / 'nix-store').write_text('''#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$WARMER_REALISED"
''')
    for command in ('git', 'nix', 'nix-store'):
        (root / command).chmod(0o700)
    # Preserve the real declared script, replacing only its checkout directory.
    script = warmer.replace('REPO="/home/mba/Code/nixcfg"', f'REPO="{root}"')
    child_env = dict(os.environ, PATH=f'{root}:' + os.environ['PATH'], WARMER_CALLS=str(root / 'calls'), WARMER_REALISED=str(root / 'realised'))
    for fail, fetch in (('1', '0'), ('0', '0'), ('0', '1')):
        child_env.update(FAIL_HSB0=fail, WARMER_FETCH=fetch)
        result = subprocess.run(['bash', '-c', script], env=child_env, capture_output=True, text=True)
        if fail == '1':
            assert result.returncode != 0
            assert 'warmer: hsb0 — evaluation/dry-run FAILED' in result.stderr
            assert 'warmer: hsb0 — nothing to fetch' not in result.stdout
            assert 'warmer: mbp2607' in result.stdout and 'warmer: done' not in result.stdout
        else:
            assert result.returncode == 0, result.stderr
            assert 'warmer: done' in result.stdout
            assert ('warmer: hsb0 — warmed 1 paths' if fetch == '1' else 'warmer: hsb0 — nothing to fetch (already cached)') in result.stdout, result.stdout
    assert '/nix/store/fixture-substitute' in (root / 'realised').read_text()

# Run the selection expression from each real update path against a lock fixture.
fixture = {"root": "root", "nodes": {"root": {"inputs": {"nixpkgs": "nixpkgs", "hausnetz": "hausnetz", "hausnetz-hsb8": "hausnetz-hsb8", "home-manager": "hm", "alias": ["nixpkgs"]}}}}
for path in ('.github/workflows/update-flake-lock.yml', 'scripts/prepare-pharos-system-update.sh'):
    text = Path(path).read_text()
    expression = re.search(r"jq -r '([^']+)' flake.lock", text)[1]
    selection = subprocess.check_output(['jq', '-r', expression], input=json.dumps(fixture).encode()).decode().split()
    assert selection == ['home-manager', 'nixpkgs'], (path, selection)
assert 'inputs: ${{ steps.inputs.outputs.inputs }}' in Path('.github/workflows/update-flake-lock.yml').read_text()
assert 'nix flake update "${update_inputs[@]}"' in Path('scripts/prepare-pharos-system-update.sh').read_text()
ci = Path('.github/workflows/check.yml').read_text()
assert 'bash tests/T99-hausnetz-hsb0.sh' in ci and 'import ./tests/hausnetz-hsb0-eval.nix' in ci
step = ci.split('      - name: Verify hausnetz in the full hsb0 configuration (OPS-207)\n', 1)[1].split('  # ===', 1)[0]
command = '\n'.join(line[10:] for line in step.split('        run: |\n', 1)[1].splitlines() if line.strip())
assert command in Path('hosts/hsb0/docs/RUNBOOK.md').read_text(), 'runbook must carry the exact CI command'
print('OPS-207 proxy and CI contracts: OK')
PY

python3 tests/hsb0-nginx-contract.py "$@"
