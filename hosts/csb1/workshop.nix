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
  # data = the live folder, backup = the nightly copies, before-restore-... = states that a restore put aside.
  # Each state is one folder: workshop.sqlite, and drafts.sqlite once there are drafts. They only belong together.
  root = "${dockerRoot}/workshop";
  # SPELD-583: finished pages that the workstation puts here and keeps the originals of. Outside dockerRoot, so not in restic.
  diary = "/var/lib/workshop-diary";
  # Undamaged, and really the workshop's databases with at least one set. "immutable" leaves no side files.
  whole = pkgs.writeShellScript "workshop-state-is-whole" ''
    ask() { ${lib.getExe pkgs.sqlite} "file:$1?immutable=1" "PRAGMA integrity_check; $2"; }
    tables="SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name IN"
    [ "$(ask "$1/workshop.sqlite" "$tables ('sets', 'notebook', 'nights'); SELECT count(*) > 0 FROM sets;")" = $'ok\n3\n1' ] || exit 1
    [ ! -e "$1/drafts.sqlite" ] || [ "$(ask "$1/drafts.sqlite" "$tables ('drafts', 'earlier');")" = $'ok\n2' ] || exit 1
    [ ! -s "$1/drafts.sqlite.from" ] || [ "$(ask "$1/drafts.sqlite.from" "")" = ok ]
  '';
  # skopeo does nothing without such a file, and this host has none. Only archives on this disk, whose checksum is the check.
  policy = pkgs.writeText "workshop-version-policy.json" (
    builtins.toJSON {
      default = [ { type = "reject"; } ];
      transports.docker-archive."" = [ { type = "insecureAcceptAnything"; } ];
    }
  );
  # A new version of the program, the version before, or a list: the only thing that moves the image name workshop:live.
  stack = config.nixcfg.composeStack;
  version = pkgs.writeShellApplication {
    name = "workshop-version";
    runtimeInputs = [
      config.systemd.package
      config.virtualisation.docker.package
      pkgs.coreutils
      pkgs.docker-compose
      pkgs.findutils
      pkgs.gnused
      pkgs.gnutar
      pkgs.jq
      pkgs.skopeo
      pkgs.sqlite
      pkgs.util-linux
    ];
    text = ''
      root=${root}
      versions=${dockerRoot}/workshop-versions
      whole=${whole}
      policy=${policy}
      arch=${pkgs.go.GOARCH}
      compose=(docker-compose -p ${lib.escapeShellArg stack.project} -f /etc/compose/${stack.stackName}/docker-compose.yml --project-directory ${lib.escapeShellArg stack.projectDirectory})
    ''
    + builtins.readFile ./workshop-version.sh;
  };
  # The only way back to an older state: a checked copy of the given folder becomes the live one, the live one is put aside.
  # No switch can start the app meanwhile.
  restore = pkgs.writeShellApplication {
    name = "workshop-restore";
    runtimeInputs = [
      config.virtualisation.docker.package
      pkgs.coreutils
      pkgs.findutils
      pkgs.sqlite
      pkgs.util-linux
    ];
    text = ''
      if [ "$(id -u)" != 0 ] || [ $# != 1 ]; then echo "usage: sudo workshop-restore /path/to/workshop-<time>" >&2; exit 2; fi
      # The backup holds the same lock while it removes old copies, so the given folder stays whole from here on.
      exec 9>/run/lock/compose-csb1.lock
      flock -w 300 9 || { echo "a switch or an update holds the lock, nothing changed" >&2; exit 1; }
      copy=$(realpath -e "$1")
      cd ${root}
      # Only what workshop-backup wrote or this command put aside. Both keep their names when they come out of restic.
      if ! [[ $copy =~ ^[A-Za-z0-9/._-]*/(workshop|before-restore|before-version|failed-version)-[0-9]{8}T[0-9]{6}$ ]] \
        || [ -s "$copy/workshop.sqlite-wal" ] || [ -s "$copy/drafts.sqlite-wal" ] || [ -s "$copy/drafts.sqlite.from-wal" ]; then
        echo "please take a folder backup/workshop-<time>, before-restore-<time>, before-version-<time> or failed-version-<time>, under that name" >&2
        exit 2
      fi
      # Such as drafts under the name they had in an export: they would silently be left out.
      other=$(find "$copy" -mindepth 1 ! -name workshop.sqlite ! -name drafts.sqlite ! -name drafts.sqlite.from \
        ! -name workshop.sqlite-wal ! -name workshop.sqlite-shm ! -name drafts.sqlite-wal ! -name drafts.sqlite-shm)
      if [ -n "$other" ]; then echo "only workshop.sqlite, drafts.sqlite and drafts.sqlite.from belong in there, not: $other" >&2; exit 2; fi
      if [ ! -e "$copy/drafts.sqlite" ]; then echo "note: this state has no drafts"; fi
      old=before-restore-$(date +%Y%m%dT%H%M%S)
      if [ -e "$old" ]; then echo "$old is already there, nothing changed" >&2; exit 1; fi
      # shellcheck disable=SC2317,SC2329 # called by the trap
      tidy() { if [ -e .restore.new ]; then rm -r .restore.new; fi; }
      trap tidy EXIT
      tidy
      install -d -m 700 -o 10061 -g 10061 .restore.new
      for f in workshop.sqlite drafts.sqlite drafts.sqlite.from; do
        if [ -e "$copy/$f" ]; then install -m 600 -o 10061 -g 10061 "$copy/$f" .restore.new/; fi
      done
      ${whole} .restore.new || { echo "this is no undamaged state of the workshop, nothing changed" >&2; exit 1; }
      healthy() {
        for _ in $(seq 60); do
          if [ "$(docker ps --filter name='^workshop$' --filter health=healthy --format x)" = x ]; then return 0; fi
          sleep 1
        done
        return 1
      }
      # Something failed before the copy was in its place: everything as it was.
      # shellcheck disable=SC2317,SC2329 # called by the trap
      back() {
        trap - ERR INT TERM HUP
        if [ -d "$old" ]; then mv -T "$old" data; fi
        if docker start workshop >/dev/null && healthy; then
          echo "the restore failed, the state from before runs again" >&2
        else
          echo "the restore failed; the state from before is back in its place, but the app is not healthy" >&2
        fi
        exit 1
      }
      trap back ERR INT TERM HUP
      docker stop workshop >/dev/null
      # The state from before without side files. If it is too damaged for that, it is kept under a name that is never taken back.
      for f in data/workshop.sqlite data/drafts.sqlite; do
        if [ -e "$f" ]; then sqlite3 "$f" "PRAGMA wal_checkpoint(TRUNCATE);" >/dev/null || true; fi
      done
      if [ -s data/workshop.sqlite-wal ] || [ -s data/drafts.sqlite-wal ] || ! ${whole} data; then
        old=damaged-''${old#before-restore-}
        echo "the state from before is damaged; it is kept as it is, workshop-restore won't take it back" >&2
      fi
      mv -T data "$old"
      mv -T .restore.new data
      trap - ERR INT TERM HUP
      echo "the copy is in place; the state from before: ${root}/$old"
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
  age.secrets =
    lib.genAttrs [ "csb1-workshop-env" "csb1-workshop-auth-env" ] (name: {
      file = secretPath "${name}.age";
      path = "/run/agenix/${name}";
      owner = "root";
      group = "root";
      mode = "0400";
    })
    # Read by the program itself, from a file (SPELD-629). /run is in no backup.
    // lib.genAttrs [ "csb1-workshop-vault-key" ] (name: {
      file = secretPath "${name}.age";
      path = "/run/agenix/${name}";
      owner = "10061";
      group = "10061";
      mode = "0400";
    });

  environment.etc."workshop-auth.yaml".source = ./docker/workshop/auth.yaml;
  environment.systemPackages = [
    restore
    version
  ];

  systemd.tmpfiles.rules = [
    # The data here is the original, there is no other copy; restic already walks ${dockerRoot}.
    "d ${root} 0700 root root -"
    # The running version of the program and the two before it. They are in no registry; restic takes them along.
    "d ${dockerRoot}/workshop-versions 0700 root root -"
    # One subject id per line in the file `subjects`, written by an operator and read by oauth2-proxy (65532).
    "d ${dockerRoot}/workshop-auth 0750 root 65532 -"
  ];
  # One level deeper systemd-tmpfiles refuses to go, because the folder above belongs to an account. Without these folders docker
  # creates them as root and the program can't open its files.
  systemd.services.workshop-folders = {
    description = "The workshop's folders below ${root}";
    wantedBy = [ "compose-csb1.service" ];
    before = [ "compose-csb1.service" ];
    path = [
      pkgs.coreutils
      pkgs.util-linux
    ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    # Wanted, not required: if this fails, the other forty containers must still start.
    script = ''
      set -eu
      exec 9>/run/lock/compose-csb1.lock
      flock -w 240 9 || { echo "a new version, an update, a backup or a restore holds the lock" >&2; exit 1; }
      install -d -m 700 ${root}
      install -d -m 700 -o 10061 -g 10061 ${root}/data ${root}/backup
      # A list that was created again by hand must stay readable for the proxy.
      if [ -e ${dockerRoot}/workshop-auth/subjects ]; then
        chown 0:65532 ${dockerRoot}/workshop-auth/subjects
        chmod 640 ${dockerRoot}/workshop-auth/subjects
      fi
      # The program reads the diary and never writes it. An empty folder `live` is no diary, but harmless.
      install -d -m 750 -o root -g 10061 ${diary}
      if [ ! -e ${diary}/live ] && [ ! -L ${diary}/live ]; then install -d -m 750 -o root -g 10061 ${diary}/live; fi
      if [ -L ${diary}/live ] || [ ! -d ${diary}/live ]; then echo "${diary}/live is no plain folder and was left as it is: move it aside, then restart workshop-folders" >&2; exit 1; fi
    '';
  };

  nixcfg.composeStack = {
    serviceRestartTriggers = {
      workshop = [
        config.age.secrets.csb1-workshop-env.file
        config.age.secrets.csb1-workshop-vault-key.file
      ];
      workshop-auth = [ config.age.secrets.csb1-workshop-auth-env.file ];
    };
    autoUpdate.excludeFromPull = [ "workshop" ]; # in no registry
  };

  # restic may read the live files in the middle of a write. So the app writes a complete copy of both first.
  systemd.services.workshop-backup = {
    description = "Complete copy of the workshop's data, before the nightly backup";
    after = [ "docker.service" ];
    requires = [ "docker.service" ];
    path = [
      config.virtualisation.docker.package
      pkgs.coreutils
      pkgs.findutils
      pkgs.sqlite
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
      cd ${root}/backup
      # To the end not while a switch, an update or a restore works on the container or reads one of the copies.
      exec 9>/run/lock/compose-csb1.lock
      flock -w 120 9 || { echo "a switch, an update or a restore holds the lock" >&2; exit 1; }
      for d in .part .gone; do if [ -e "$d" ]; then rm -r "$d"; fi; done
      install -d -m 700 -o 10061 -g 10061 .part
      timeout -k 10 80 docker exec workshop timeout -k 5 60 node server.mjs backup /backup/.part/workshop.sqlite 9>&-
      if [ -e .part/workshop-drafts.sqlite ]; then
        mv .part/workshop-drafts.sqlite .part/drafts.sqlite
      elif [ -e ../data/drafts.sqlite ]; then
        echo "the drafts are missing in the copy" >&2
        exit 1
      fi
      # The program keeps the chosen starting places in a file of their own and leaves it out of its copy. A place can be a moment
      # newer than the drawing; that is no other state than a drawing that was changed after its place was chosen.
      if [ -e ../data/drafts.sqlite.from ]; then
        sqlite3 -readonly ../data/drafts.sqlite.from ".timeout 2500" ".backup .part/drafts.sqlite.from"
        chown 10061:10061 .part/drafts.sqlite.from
        chmod 600 .part/drafts.sqlite.from
      fi
      ${whole} .part || { echo "the copy is damaged" >&2; exit 1; }
      name="workshop-$(date +%Y%m%dT%H%M%S)"
      if [ -e "$name" ]; then echo "$name is already there" >&2; exit 1; fi
      mv -T .part "$name"
      echo "$name: $(cd "$name" && stat -c '%n %s bytes' ./* | tr '\n' ' ')"
      # Renamed first: half a copy must never stand under a name that workshop-restore takes.
      install -d -m 700 .gone
      find . -maxdepth 1 -type d -name 'workshop-????????T??????' -mtime +13 -exec sh -c 'for d; do mv -T "$d" ".gone/$d.expired"; done' sh {} +
      rm -r .gone
    '';
  };
  systemd.timers.workshop-backup = {
    description = "Copy the workshop's data at 01:05, 25 minutes before restic";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 01:05:00";
      Persistent = true;
      AccuracySec = "1s";
    };
  };
}
