{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixcfg.composeStack;
  inherit (cfg) stackName;
  state = "/var/lib/compose-${stackName}-update";
  active = "/etc/compose/${stackName}/docker-compose.yml";
  runner = pkgs.writeTextFile {
    name = "compose-before-restic";
    executable = true;
    text = builtins.readFile ./before-restic.sh;
  };
  settings = pkgs.writeText "container-before-${stackName}.json" (
    builtins.toJSON {
      inherit active state;
      stack = stackName;
      project = cfg.project;
      lock = "/run/lock/compose-${stackName}.lock";
      override = "/run/compose-${stackName}-before.json";
      timeout = cfg.autoUpdate.backup.timeout;
      managed = lib.concatLists (
        lib.mapAttrsToList (name: version: [ name ] ++ version."with") cfg.versions
      );
      eligible = lib.attrNames (lib.filterAttrs (_: service: service ? image) cfg.spec.services);
      restic = "restic-cron-hetzner";
      versions = lib.optionals (cfg.versions != { }) (lib.splitString " " cfg.versionsPrefix);
      compose = [
        "${pkgs.docker-compose}/bin/docker-compose"
        "-p"
        cfg.project
        "-f"
        active
      ]
      ++ lib.optionals (cfg.versions != { }) [
        "-f"
        cfg.versionsOverride
      ]
      ++ lib.optionals (cfg.projectDirectory != null) [
        "--project-directory"
        cfg.projectDirectory
      ];
    }
  );
  command = pkgs.writeShellApplication {
    name = "container-before";
    runtimeInputs = [
      config.virtualisation.docker.package
      pkgs.coreutils
      pkgs.jq
      pkgs.util-linux
    ];
    excludeShellChecks = [ "SC2016" ];
    text = "settings=${settings}\n" + builtins.readFile ./container-before.sh;
  };
  enabled = cfg.autoUpdate.backup.enable && cfg.autoUpdate.enable && cfg.reconcile;
in
{
  options.nixcfg.composeStack.autoUpdate.backup = {
    enable = lib.mkEnableOption "restic checkpoints before weekly container updates";
    timeout = lib.mkOption {
      type = lib.types.ints.positive;
      default = 600;
      description = "Seconds allowed for one service's before-update backup.";
    };
  };
  options.nixcfg.composeStack.before = lib.mkOption {
    internal = true;
    readOnly = true;
    type = lib.types.attrs;
    default = {
      inherit enabled;
      command = lib.getExe command;
      update = pkgs.writeShellScript "compose-before-update" ''
        exec ${lib.getExe command} update "$@"
      '';
      override = "/run/compose-${stackName}-before.json";
      resticVolumes = [
        "${runner}:/usr/local/bin/compose-before-restic:ro"
        "${state}/restore:/compose-before-restore"
      ];
    };
  };
  config = lib.mkIf (cfg.enable && enabled) {
    assertions = [
      {
        assertion = cfg.spec.services ? restic-cron-hetzner;
        message = "composeStack: before-update backups need the restic-cron-hetzner service.";
      }
    ];
    environment.systemPackages = [ command ];
    systemd.tmpfiles.rules = [
      "d ${state} 0700 root root -"
      "d ${state}/restore 0700 root root -"
    ];
    systemd.services."compose-${stackName}-update" = {
      postStop = "${lib.getExe command} recover";
      serviceConfig = {
        StateDirectoryMode = "0700";
        TimeoutStartSec = lib.mkForce (
          toString (
            1800 + lib.length (lib.attrNames cfg.spec.services) * (cfg.autoUpdate.backup.timeout + 150)
          )
        );
        TimeoutStopSec = toString (cfg.autoUpdate.backup.timeout + 120);
      };
    };
  };
}
