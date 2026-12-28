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
  data = "${dockerRoot}/workshop";
  # "immutable" leaves no side files beside a copy.
  whole = pkgs.writeShellScript "workshop-copy-is-whole" ''
    [ "$(${lib.getExe pkgs.sqlite} "file:$1?immutable=1" "PRAGMA integrity_check")" = ok ]
  '';
  # The only way back to an older state. It keeps the state from before, and no switch can start the app meanwhile.
  restore = pkgs.writeShellApplication {
    name = "workshop-restore";
    runtimeInputs = [
      config.virtualisation.docker.package
      pkgs.coreutils
      pkgs.util-linux
    ];
    text = ''
      if [ "$(id -u)" != 0 ] || [ $# != 1 ]; then echo "usage: sudo workshop-restore /path/to/copy.sqlite" >&2; exit 2; fi
      copy=$(realpath -e "$1")
      [[ $copy =~ ^[A-Za-z0-9/._-]+$ ]] || { echo "please use a plain path" >&2; exit 2; }
      exec 9>/run/lock/compose-csb1.lock
      flock -w 300 9 || { echo "a switch or an update holds the lock, nothing changed" >&2; exit 1; }
      ${whole} "$copy" || { echo "this copy is damaged, nothing changed" >&2; exit 1; }
      install -m 600 -o 10061 -g 10061 "$copy" ${data}/.restore.new
      old=$(mktemp -d ${data}/before-restore-"$(date +%Y%m%dT%H%M%S)"-XXXX)
      trap 'echo "STOPPED HALFWAY. The state from before is in $old, look before you start the container" >&2' ERR
      docker stop workshop >/dev/null
      shopt -s nullglob
      for f in ${data}/workshop.sqlite ${data}/workshop.sqlite-*; do [ ! -e "$f" ] || mv "$f" "$old/"; done
      mv ${data}/.restore.new ${data}/workshop.sqlite
      docker start workshop >/dev/null
      for _ in $(seq 60); do
        if [ "$(docker ps --filter name='^workshop$' --filter health=healthy --format x)" = x ]; then
          echo "restored and running; before: $old"
          exit 0
        fi
        sleep 1
      done
      echo "restored, but the app is not healthy after a minute; before: $old" >&2
      exit 1
    '';
  };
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
  environment.systemPackages = [ restore ];

  systemd.tmpfiles.rules = [
    # The database here is the original, there is no other copy; restic already walks ${dockerRoot}.
    "d ${data} 0700 10061 10061 -"
    "d ${data}/backup 0700 10061 10061 -"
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
    # A copy gets its final name only when it is whole. If this fails, the older copies stay.
    script = ''
      set -euo pipefail
      cd ${data}/backup
      find . -maxdepth 1 -type f -name '.workshop-*.part' -delete
      name="workshop-$(date +%Y%m%dT%H%M%S).sqlite"
      timeout -k 10 120 docker exec workshop node server.mjs backup "/data/backup/.$name.part"
      ${whole} "$PWD/.$name.part" || { echo "the copy is damaged" >&2; exit 1; }
      mv ".$name.part" "$name"
      echo "$name $(stat -c %s "$name") bytes"
      find . -maxdepth 1 -type f -name 'workshop-????????T??????.sqlite' -mtime +13 -delete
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
