# NIX-615: the workshop on csb1 (https://sd.barta.cm), a small tool for one person. The two containers are
# in docker/compose-spec.nix; this file has their secrets, their folders and the copy before the nightly backup.
{
  config,
  lib,
  pkgs,
  secretPath,
  ...
}:
let
  dockerRoot = "/var/lib/csb1-docker";
in
{
  age.secrets = lib.genAttrs [ "csb1-workshop-env" "csb1-workshop-auth-env" ] (name: {
    file = secretPath "${name}.age";
    path = "/run/agenix/${name}";
    owner = "root";
    group = "root";
    mode = "0400";
  });

  environment.etc."workshop-auth.yaml".source = ./docker/workshop/auth.yaml;

  systemd.tmpfiles.rules = [
    # The database here is the original, there is no other copy; restic already walks ${dockerRoot}.
    "d ${dockerRoot}/workshop 0700 10061 10061 -"
    "d ${dockerRoot}/workshop/backup 0700 10061 10061 -"
    # One subject id per line in the file `subjects`, written by an operator and read by oauth2-proxy (65532).
    "d ${dockerRoot}/workshop-auth 0750 root 65532 -"
    # Only if the file exists: one that was created again by hand must stay readable for the proxy.
    "z ${dockerRoot}/workshop-auth/subjects 0640 root 65532 -"
  ];

  nixcfg.composeStack = {
    serviceRestartTriggers = {
      workshop = [ config.age.secrets.csb1-workshop-env.file ];
      workshop-auth = [ config.age.secrets.csb1-workshop-auth-env.file ];
    };
    autoUpdate.excludeFromPull = [ "workshop" ]; # in no registry
  };

  # restic may read the live file in the middle of a write. So the app writes a complete copy first.
  systemd.services.workshop-backup = {
    description = "Complete copy of the workshop's database, before the nightly backup";
    after = [ "docker.service" ];
    requires = [ "docker.service" ];
    path = [
      config.virtualisation.docker.package
      pkgs.coreutils
      pkgs.findutils
    ];
    serviceConfig = {
      Type = "oneshot";
      TimeoutStartSec = "300";
    };
    script = ''
      set -euo pipefail
      name="workshop-$(date +%Y%m%dT%H%M%S).sqlite"
      timeout -k 10 120 docker exec workshop node server.mjs backup "/data/backup/$name"
      # The copy must open and be whole, or this unit fails and the older copies stay. "immutable" leaves no
      # side files beside it.
      timeout -k 10 120 docker exec workshop node -e '
        const { DatabaseSync } = require("node:sqlite");
        const copy = new DatabaseSync(new URL("file://" + process.argv[1] + "?immutable=1"), { readOnly: true });
        const [row] = copy.prepare("PRAGMA integrity_check").all();
        if (row.integrity_check !== "ok") { console.error("the copy is damaged"); process.exit(1); }
      ' "/data/backup/$name"
      echo "$name $(stat -c %s ${dockerRoot}/workshop/backup/"$name") bytes"
      find ${dockerRoot}/workshop/backup -maxdepth 1 -type f -name 'workshop-????????T??????.sqlite' -mtime +14 -delete
    '';
  };
  systemd.timers.workshop-backup = {
    description = "Copy the workshop's database at 01:10, twenty minutes before restic";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 01:10:00";
      Persistent = true;
      AccuracySec = "1min";
    };
  };
}
