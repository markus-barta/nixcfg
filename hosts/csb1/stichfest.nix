# STICH-2: Stichfest on csb1 (https://stichfest.barta.cm). The two containers are in docker/compose-spec.nix;
# this file has their secrets, their folders and the timer that brings a new image live without a switch.
{
  config,
  lib,
  pkgs,
  secretPath,
  ...
}:
let
  dockerRoot = "/var/lib/csb1-docker";
  update = pkgs.writeShellApplication {
    name = "stichfest-update";
    runtimeInputs = [
      config.virtualisation.docker.package
      pkgs.coreutils
      pkgs.curl
      pkgs.docker-compose
      pkgs.util-linux
    ];
    text = builtins.readFile ./stichfest-update.sh;
  };
  # One fixed command in the container, as the app's user: try the drawing step with the server's key.
  probe = pkgs.writeShellApplication {
    name = "stichfest-probe";
    runtimeInputs = [
      config.virtualisation.docker.package
      pkgs.coreutils
    ];
    text = ''
      # stichfest-probe NAME            runs the probe on /data/probe/NAME
      # stichfest-probe NAME --upload   stores stdin there first
      name="''${1:-}"
      [[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$ ]] || { echo "usage: stichfest-probe NAME [--upload]" >&2; exit 64; }
      if [ "''${2:-}" = --upload ]; then
        docker exec -i stichfest python -c '
      import pathlib, sys
      p = pathlib.Path("/data/probe"); p.mkdir(exist_ok=True)
      b = sys.stdin.buffer.read(25 * 1024 * 1024 + 1)
      sys.exit("larger than 25 MB") if len(b) > 25 * 1024 * 1024 else (p / sys.argv[1]).write_bytes(b)
      ' "$name"
      fi
      exec timeout 330 docker exec stichfest python -m app.probe "/data/probe/$name"
    '';
  };
in
{
  age.secrets = lib.genAttrs [ "csb1-stichfest-env" "csb1-stichfest-auth-env" ] (name: {
    file = secretPath "${name}.age";
    path = "/run/agenix/${name}";
    owner = "root";
    group = "root";
    mode = "0400";
  });

  environment.systemPackages = [ probe ];

  systemd.tmpfiles.rules = [
    # Pictures and results; restic already walks ${dockerRoot}.
    "d ${dockerRoot}/stichfest 0750 10060 10060 -"
    # One address per line in the file `emails`, written by an operator and read by oauth2-proxy
    # (65532), which notices a change by itself. No address belongs in this public repository.
    "d ${dockerRoot}/stichfest-auth 0750 root 65532 -"
    # Only if the file exists: one that was created again by hand must stay readable for the proxy.
    "z ${dockerRoot}/stichfest-auth/emails 0640 root 65532 -"
  ];

  nixcfg.composeStack = {
    serviceRestartTriggers = {
      stichfest = [ config.age.secrets.csb1-stichfest-env.file ];
      stichfest-auth = [ config.age.secrets.csb1-stichfest-auth-env.file ];
    };
    # The weekly update must not stop because of this young image; the timer below pulls it.
    autoUpdate.excludeFromPull = [ "stichfest" ];
  };

  systemd.services.stichfest-update = {
    description = "Bring a new Stichfest image live (tag live, only this container)";
    after = [
      "docker.service"
      "compose-csb1.service"
    ];
    requires = [ "docker.service" ];
    environment.DOCKER_CONFIG = "/run/stichfest-update";
    serviceConfig = {
      Type = "oneshot";
      RuntimeDirectory = "stichfest-update";
      RuntimeDirectoryMode = "0700";
      # Remembers the image that was rejected.
      StateDirectory = "stichfest-update";
      StateDirectoryMode = "0700";
      # Wait for the lock and pull up to 300 s each, then twice a start and 90 s for /health.
      TimeoutStartSec = "1200";
    };
    script = ''
      exec ${lib.getExe update} ${
        lib.escapeShellArgs [
          "/etc/compose/csb1/docker-compose.yml"
          "/run/lock/compose-csb1.lock"
          "csb1"
          config.nixcfg.composeStack.projectDirectory
          config.nixcfg.composeStack.spec.services.stichfest.image
          config.age.secrets.csb1-inspr-site-ghcr-pull.path
        ]
      }
    '';
  };
  systemd.timers.stichfest-update = {
    description = "Look for a new Stichfest image every two minutes";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnBootSec = "5min";
      OnUnitInactiveSec = "2min";
      AccuracySec = "10s";
    };
  };
}
