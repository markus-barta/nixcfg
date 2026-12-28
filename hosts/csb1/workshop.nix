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
  # Undamaged, and really a database of the workshop with at least one set. "immutable" leaves no side files beside a copy.
  whole = pkgs.writeShellScript "workshop-copy-is-whole" ''
    [ "$(${lib.getExe pkgs.sqlite} "file:$1?immutable=1" "
      PRAGMA integrity_check;
      SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name IN ('sets', 'notebook', 'nights');
      SELECT count(*) > 0 FROM sets;")" = $'ok\n3\n1' ]
  '';
  # The only way back to an older state. It keeps the state from before, and no switch can start the app meanwhile.
  restore = pkgs.writeShellApplication {
    name = "workshop-restore";
    runtimeInputs = [
      config.virtualisation.docker.package
      pkgs.coreutils
      pkgs.sqlite
      pkgs.util-linux
    ];
    text = ''
      if [ "$(id -u)" != 0 ] || [ $# != 1 ]; then echo "usage: sudo workshop-restore /path/to/copy.sqlite" >&2; exit 2; fi
      copy=$(realpath -e "$1")
      [[ $copy =~ ^[A-Za-z0-9/._-]+$ ]] || { echo "please use a plain path" >&2; exit 2; }
      # A live file may keep its last changes in the "-wal" file beside it: only the copies of workshop-backup, and what this
      # command itself put aside. Both keep their names when they come out of restic.
      if [ -s "$copy-wal" ] || ! [[ $copy =~ /(workshop-[0-9]{8}T[0-9]{6}\.sqlite|before-restore-[0-9]{8}T[0-9]{6}-[A-Za-z0-9]{4}/workshop\.sqlite)$ ]]; then
        echo "please take backup/workshop-<time>.sqlite or before-restore-<time>-…/workshop.sqlite, under that name" >&2
        exit 2
      fi
      exec 9>/run/lock/compose-csb1.lock
      flock -w 300 9 || { echo "a switch or an update holds the lock, nothing changed" >&2; exit 1; }
      new=${data}/.restore.new
      old=
      # However it ends: no staged copy and no empty folder stay behind.
      # shellcheck disable=SC2317,SC2329 # called by the trap
      tidy() {
        rm -f "$new"
        if [ -n "$old" ]; then rmdir "$old" 2>/dev/null || true; fi
      }
      trap tidy EXIT
      install -m 600 -o 10061 -g 10061 "$copy" "$new"
      ${whole} "$new" || { echo "this is no undamaged copy of the workshop, nothing changed" >&2; exit 1; }
      old=$(mktemp -d ${data}/before-restore-"$(date +%Y%m%dT%H%M%S)"-XXXX)
      shopt -s nullglob
      healthy() {
        for _ in $(seq 60); do
          if [ "$(docker ps --filter name='^workshop$' --filter health=healthy --format x)" = x ]; then return 0; fi
          sleep 1
        done
        return 1
      }
      # Something failed before the new file was in its place: everything as it was.
      # shellcheck disable=SC2317,SC2329 # called by the trap
      back() {
        trap - ERR INT TERM HUP
        for f in "$old"/workshop.sqlite*; do mv "$f" ${data}/; done
        if docker start workshop >/dev/null && healthy; then
          echo "the restore failed, the state from before runs again" >&2
        else
          echo "the restore failed; the state from before is back in its place, but the app is not healthy" >&2
        fi
        exit 1
      }
      trap back ERR INT TERM HUP
      docker stop workshop >/dev/null
      # The state from before as one complete file. If it is too damaged for that, its files are kept as they are.
      if ! sqlite3 ${data}/workshop.sqlite "PRAGMA wal_checkpoint(TRUNCATE);" >/dev/null \
        || [ -s ${data}/workshop.sqlite-wal ] || ! ${whole} ${data}/workshop.sqlite; then
        damaged=''${old/before-restore-/damaged-}
        mv "$old" "$damaged"
        old=$damaged
        echo "the state from before is damaged; its files are kept as they are, workshop-restore won't take them back" >&2
      fi
      for f in ${data}/workshop.sqlite*; do mv "$f" "$old/"; done
      mv "$new" ${data}/workshop.sqlite
      trap - ERR INT TERM HUP
      echo "the copy is in place; the state from before: $old"
      if docker start workshop >/dev/null && healthy; then
        echo "restored and running"
      else
        echo "restored, but the app is not healthy" >&2
        exit 1
      fi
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
      pkgs.util-linux
    ];
    # Three more tries, so that a switch at that moment doesn't cost a night's copy.
    startLimitIntervalSec = 1800;
    startLimitBurst = 4;
    serviceConfig = {
      Type = "oneshot";
      TimeoutStartSec = "240"; # four times this and three pauses fit in before restic
      Restart = "on-failure";
      RestartSec = "60";
    };
    # A copy gets its final name only when it is whole. If this fails, the older copies stay.
    script = ''
      set -euo pipefail
      cd ${data}/backup
      find . -maxdepth 1 -type f -name '.workshop-*.part' -delete
      name="workshop-$(date +%Y%m%dT%H%M%S).sqlite"
      # Not while a switch, an update or a restore works on the container.
      flock -w 120 /run/lock/compose-csb1.lock timeout -k 10 80 docker exec workshop timeout -k 5 60 node server.mjs backup "/data/backup/.$name.part"
      ${whole} "$PWD/.$name.part" || { echo "the copy is damaged" >&2; exit 1; }
      if [ -e "$name" ]; then echo "$name is already there" >&2; exit 1; fi
      mv ".$name.part" "$name"
      echo "$name $(stat -c %s "$name") bytes"
      find . -maxdepth 1 -type f -name 'workshop-????????T??????.sqlite' -mtime +13 -delete
    '';
  };
  systemd.timers.workshop-backup = {
    description = "Copy the workshop's database at 01:05, 25 minutes before restic";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 01:05:00";
      Persistent = true;
      AccuracySec = "1s";
    };
  };
}
