# OPS-805: explicitly started colour play for the two dining-room Zigbee lamps.
# OPS-890: pin producer + page + checked scene together; contract v2, v3 OFF.
# Rollout gate: two consecutive reader releases must support v1.1 + v2, and
# protect a pre-rollout state backup before the operator switches generations.
# The first format-changing save keeps settings-v1.json in the same state
# directory (create-only); it supplements, never replaces, the protected backup.
# Before switching, follow hosts/hsb1/docs/RUNBOOK.md's Farbspiel backup commands:
# stop, then keep a dated 0600 settings-pre-v2-<UTC>-<random>.json beside
# settings.json in DynamicUser's real /var/lib/private/farbspiel directory.
# Record that backup path and the pre-rollout system path. Rollback commands
# below run only on hsb1, for an immediate rollback without intervening switches.
# Use the recorded protected backup as restore if settings-v1.json is unusable.
# sudo bash -euo pipefail <<'SH'
# umask 077
# state=/var/lib/private/farbspiel
# systemctl stop farbspiel.service
# saved=$(mktemp "$state/settings-v2-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX.json")
# cp --preserve=mode,ownership -- "$state/settings.json" "$saved"
# chmod 0600 "$saved"
# printf 'Preserved current state: %s\n' "$saved"
# restore="$state/settings-v1.json"
# test -f "$restore"
# install -m 0600 -o "$(stat -c %u "$saved")" -g "$(stat -c %g "$saved")" -- "$restore" "$state/settings.json"
# nixos-rebuild switch --rollback
# systemctl start farbspiel.service
# systemctl is-active --quiet farbspiel.service
# systemctl status farbspiel.service --no-pager
# curl --fail --max-time 10 http://127.0.0.1:8766/api/status
# SH
# Without restoring after a v2 save, v1.1 falls back to defaults; its next save
# overwrites the v2 file, losing the library and favourites. No v2 save yet:
# settings.json is still v1.1; omit restore/test/install, no restore is needed.
{ config, pkgs, ... }:
let
  lightycon = pkgs.fetchFromGitHub {
    owner = "markus-barta";
    repo = "lightycon";
    rev = "3c4b79d07fc85dbba247c902ec3668d01d08bdf3";
    hash = "sha256-JEVCI2WN2neVTXbM5sNfCaGL5VNFcEun18fe8LGPk8w=";
  };
  pythonEnv = pkgs.python3.withPackages (ps: [ ps.paho-mqtt ]);
  # The standalone producer imports library.py by sibling path. Package only
  # the v2 runtime; v3's optional import graph is deliberately absent.
  producer = pkgs.runCommand "farbspiel-producer" { passthru.src = lightycon; } ''
    install -Dm444 ${lightycon}/service/farbspiel.py "$out/service/farbspiel.py"
    install -m444 ${lightycon}/service/library.py "$out/service/library.py"
  '';
  # Copy at build time: evaluation must not read/fetch the upstream page (IFD).
  page = pkgs.runCommand "farbspiel-page.html" { } ''
    cp ${lightycon}/service/farbspiel-page.html "$out"
  '';
  three = pkgs.fetchurl {
    url = "https://registry.npmjs.org/three/-/three-0.180.0.tgz";
    hash = "sha512-o+qycAMZrh+TsE01GqWUxUIKR1AL0S8pq7zDkYOQw8GqfX8b8VoCKYUoHbhiX5j+7hr8XsuHDVU6+gkQJQKg9w==";
  };
  scene =
    pkgs.runCommand "farbspiel-scene.js"
      {
        nativeBuildInputs = [
          pkgs.esbuild
          pkgs.python3
        ];
      }
      ''
        mkdir -p node_modules/three
        tar -xzf ${three} --strip-components=1 -C node_modules/three
        cp ${lightycon}/service/farbspiel-scene.js scene.js
        esbuild scene.js --bundle --minify --format=esm --platform=browser \
          --target=es2020 --legal-comments=eof --outfile=bundle.js --metafile=meta.json
        python3 ${lightycon}/service/farbspiel-bundle-check.py
        cp bundle.js "$out"
      '';
in
{
  # CI builds this asset alone, without building any host system.
  system.build.farbspielScene = scene;
  system.build.farbspielProducer = producer;
  system.build.farbspielPage = page;
  systemd.services.farbspiel = {
    description = "LAN Zigbee colour play (OPS-805)";
    wantedBy = [ "multi-user.target" ];
    after = [
      "network-online.target"
      "tailscaled.service"
    ];
    wants = [
      "network-online.target"
      "tailscaled.service"
    ];
    # IP_FREEBIND keeps LAN/loopback available even before tailnet is assigned.
    startLimitIntervalSec = 0;
    environment = {
      PYTHONUNBUFFERED = "1";
      FARBSPIEL_LISTEN_ADDRESSES = "127.0.0.1,192.168.1.101,100.64.0.7";
      FARBSPIEL_PORT = "8766";
      FARBSPIEL_ALLOWED_HOSTS = "127.0.0.1,192.168.1.101,100.64.0.7,localhost,hsb1,hsb1.lan";
      FARBSPIEL_ALLOWED_NETWORKS = "127.0.0.0/8,::1/128,192.168.1.0/24,100.64.0.0/10";
      FARBSPIEL_TOPIC_UP = "z2m/ez/light/ensis-up";
      FARBSPIEL_TOPIC_DOWN = "z2m/ez/light/ensis-down";
      # The existing local LAN broker is also permitted by the IP filter.
      # v2 accepts a non-loopback credential host only with an explicit host.
      FARBSPIEL_MQTT_HOST = "192.168.1.101";
      FARBSPIEL_STATE_DIRECTORY = "/var/lib/farbspiel";
      FARBSPIEL_PAGE_FILE = "${page}";
      FARBSPIEL_SCENE_FILE = "${scene}";
    };
    serviceConfig = {
      Type = "simple";
      LoadCredential = [ "mqtt:${config.age.secrets.hsb1-mqtt-client-env.path}" ];
      ExecStart = "${pythonEnv}/bin/python3 ${producer}/service/farbspiel.py";
      Restart = "on-failure";
      RestartSec = 5;
      TimeoutStopSec = 10;
      DynamicUser = true;
      StateDirectory = "farbspiel";
      StateDirectoryMode = "0700";
      UMask = "0077";
      PrivateTmp = true;
      PrivateDevices = true;
      ProtectHome = true;
      ProtectSystem = "strict";
      ProtectKernelTunables = true;
      ProtectKernelModules = true;
      ProtectKernelLogs = true;
      ProtectControlGroups = true;
      NoNewPrivileges = true;
      LockPersonality = true;
      RestrictRealtime = true;
      RestrictSUIDSGID = true;
      RestrictAddressFamilies = [
        "AF_INET"
        "AF_INET6"
      ];
      SystemCallArchitectures = "native";
      # hsb1's firewall is disabled for HomeKit. This applies to ingress AND
      # egress; MQTT credentials accept only a local broker. The HTTP handler
      # also checks peer addresses, including when cgroup BPF is unavailable.
      IPAddressDeny = "any";
      IPAddressAllow = [
        "127.0.0.0/8"
        "::1/128"
        "192.168.1.0/24"
        "100.64.0.0/10"
      ];
    };
  };
}
