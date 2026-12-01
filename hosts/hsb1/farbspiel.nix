# OPS-805: explicitly started colour play for the two dining-room Zigbee lamps.
{ config, pkgs, ... }@args:
let
  pythonEnv = pkgs.python3.withPackages (ps: [ ps.paho-mqtt ]);
  page = pkgs.writeText "farbspiel-page.html" (
    builtins.readFile (args.farbspielPage or ./farbspiel-page.html)
  );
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
        cp ${args.farbspielScene or ./farbspiel-scene.js} scene.js
        esbuild scene.js --bundle --minify --format=esm --platform=browser \
          --target=es2020 --legal-comments=eof --outfile="$out" --metafile=meta.json
        python3 ${./farbspiel-bundle-check.py} "$out" meta.json
      '';
in
{
  # CI builds this asset alone, without building any host system.
  system.build.farbspielScene = scene;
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
      FARBSPIEL_PAGE_FILE = "${page}";
      FARBSPIEL_SCENE_FILE = "${scene}";
    };
    serviceConfig = {
      Type = "simple";
      LoadCredential = [ "mqtt:${config.age.secrets.hsb1-mqtt-client-env.path}" ];
      ExecStart = "${pythonEnv}/bin/python3 ${./farbspiel.py}";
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
