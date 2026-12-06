# OPS-805: explicitly started colour play for the two dining-room Zigbee lamps.
# OPS-890: pin producer + page + checked scene together; contract v2, v3 OFF.
# Rollout gate: two consecutive reader releases must support v1.1 + v2, and
# protect a pre-rollout state backup before the operator switches generations.
# The first format-changing save keeps settings-v1.json in the same state
# directory (create-only); it supplements, never replaces, the protected backup.
# Run from workstation bash or zsh; on hsb1 itself start bash first (login: fish).
# The bodies are grouped so bash parses them fully before running any command.
# Mirror of hosts/hsb1/docs/RUNBOOK.md: backup, post-switch check, rollback.
# Backups stay root:root 0600 in /root/farbspiel-backups (root:root 0700):
# systemd re-chowns a DynamicUser StateDirectory, and its service can unlink files.
# Backup leaves the service stopped until the switch; start it if abandoning rollout.
# Record the printed protected backup path and pre-rollout system path.
# Backup before the separately authorized rollout switch:
# ssh mba@hsb1.lan 'sudo bash -euo pipefail -s' <<'SH'
# {
#   umask 077
#   state=/var/lib/private/farbspiel
#   test -s "$state/settings.json"
#   install -d -m 0700 -o root -g root /root/farbspiel-backups
#   systemctl stop farbspiel.service </dev/null
#   backup=$(mktemp "/root/farbspiel-backups/settings-pre-v2-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX.json")
#   install -m 0600 -o root -g root -- "$state/settings.json" "$backup"
#   stat -c '%a %U:%G %n' "$backup"
#   readlink -f /run/current-system
# }
# SH
# After the authorized forward switch:
# ssh mba@hsb1.lan 'sudo bash -euo pipefail -s' <<'SH'
# {
#   systemctl start farbspiel.service </dev/null
#   systemctl is-active --quiet farbspiel.service </dev/null
#   curl --fail --silent --show-error --max-time 10 --retry 10 --retry-connrefused --retry-delay 1 http://127.0.0.1:8766/api/status </dev/null
#   readlink -f /run/current-system
# }
# SH
# Set pre to that recorded system path; use restore_override for a protected
# backup if settings-v1.json is missing or unusable. Otherwise leave it empty.
# The block selects the restore itself and keeps the current settings owner/group.
# Retain both backups and the preserved v2 copy.
# ssh mba@hsb1.lan 'sudo bash -euo pipefail -s' <<'SH'
# {
#   pre=RECORDED_SYSTEM_PATH
#   restore_override=""
#   test -x "$pre/bin/switch-to-configuration"
#   umask 077
#   state=/var/lib/private/farbspiel
#   test -s "$state/settings.json"
#   owner=$(stat -c %u "$state/settings.json")
#   group=$(stat -c %g "$state/settings.json")
#   restore=""
#   if test -n "$restore_override"; then
#     test -s "$restore_override"
#     restore=$restore_override
#   elif test -e "$state/settings-v1.json"; then
#     restore="$state/settings-v1.json"
#     test -s "$restore"
#   else
#     printf 'No v2 save happened; settings.json is still v1.1; no restore needed.\n'
#   fi
#   install -d -m 0700 -o root -g root /root/farbspiel-backups
#   systemctl stop farbspiel.service </dev/null
#   saved=$(mktemp "/root/farbspiel-backups/settings-v2-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX.json")
#   install -m 0600 -o root -g root -- "$state/settings.json" "$saved"
#   printf 'Preserved current state: %s\n' "$saved"
#   if test -n "$restore"; then
#     install -m 0600 -o "$owner" -g "$group" -- "$restore" "$state/settings.json"
#   fi
#   nix-env --profile /nix/var/nix/profiles/system --set "$pre" </dev/null
#   "$pre/bin/switch-to-configuration" switch </dev/null
#   systemctl start farbspiel.service </dev/null
#   systemctl is-active --quiet farbspiel.service </dev/null
#   curl --fail --silent --show-error --max-time 10 --retry 10 --retry-connrefused --retry-delay 1 http://127.0.0.1:8766/api/status </dev/null
# }
# SH
# After any v2 save, v1.1 rejects the v2 settings and falls back to defaults;
# its next save overwrites the v2 file, losing the library and favourites.
# Without a v2 save, settings.json is still v1.1; the block skips the restore.
# Do not re-run the rollback block after it succeeded. If the check fails, inspect
# on hsb1 with sudo systemctl status farbspiel.service --no-pager </dev/null and
# sudo journalctl -u farbspiel.service --no-pager </dev/null before further action.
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
      # No explicit broker host: v2 uses the credential file's loopback host,
      # as v1.1 does. Do not use the host's LAN address: Docker DNATs it to
      # the bridge, which the unit's egress allow-list blocks.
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
