# OPS-1184: services whose version is not a matter of the configuration. The spec keeps everything around the program (user,
# network, keys, folders, limits) and one base image, which only counts on a host that has no record yet. Which version runs
# stands in the record /var/lib/container-versions/<stackName>.json. Only `container-version` writes it, compose reads it as a
# second file. So a new version needs no change here, no switch and waits for nobody.
# Each compose call of the stack goes through `container-version compose ...`, which holds the lock of the stack from before the
# second file is made until compose is done.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixcfg.composeStack;
  inherit (cfg) versions stackName;
  services = cfg.spec.services or { };
  # repository:tag@sha256:digest
  parts = image: builtins.match "([^@]+):([^:/@]+)@(sha256:[0-9a-f]{64})" image;
  home = "/var/lib/container-versions";
  question =
    name: kind: text:
    lib.optionalString (text != "") (
      lib.getExe (
        pkgs.writeShellApplication {
          name = "container-version-${kind}-${name}";
          runtimeInputs = [
            config.virtualisation.docker.package
            pkgs.curl
            pkgs.gnugrep
            pkgs.jq
          ];
          inherit text;
        }
      )
    );
  settings = pkgs.writeText "container-versions-${stackName}.json" (
    builtins.toJSON {
      stack = stackName;
      record = "${home}/${stackName}.json";
      data = "${home}/data";
      override = cfg.versionsOverride;
      lock = "/run/lock/compose-${stackName}.lock";
      deployLocks = [ "/run/nixos/switch-to-configuration.lock" ] ++ cfg.autoUpdate.deployLocks;
      arch = pkgs.go.GOARCH;
      logins = cfg.registryLogins;
      # Where the switch puts this file. A command from before a switch must not go on with what it knows.
      active = "/etc/container-versions/${stackName}.json";
      # container-version adds the second file.
      compose = [
        "docker-compose"
        "-p"
        cfg.project
      ]
      ++ lib.optionals (cfg.projectDirectory != null) [
        "--project-directory"
        cfg.projectDirectory
      ]
      ++ [
        "-f"
        (toString cfg.renderedFile)
      ];
      services = lib.mapAttrs (name: version: {
        inherit (version)
          "with"
          data
          notAt
          wait
          ;
        base = services.${name}.image;
        inherit (version) handOver;
        repository = lib.head (parts services.${name}.image);
        containers = map (service: services.${service}.container_name) ([ name ] ++ version."with");
        accept = question name "accept" version.accept;
        check = question name "check" version.check;
      }) versions;
    }
  );
  command = pkgs.writeShellApplication {
    name = "container-version";
    runtimeInputs = [
      config.systemd.package
      config.virtualisation.docker.package
      pkgs.coreutils
      pkgs.docker-compose
      pkgs.findutils
      pkgs.gawk
      pkgs.gnugrep
      pkgs.jq
      pkgs.skopeo
      pkgs.util-linux
    ];
    excludeShellChecks = [ "SC2016" ]; # $n in single quotes is jq's
    text = "settings=${settings}\n" + builtins.readFile ./container-version.sh;
  };
  folders = lib.concatMap (version: version.data) (lib.attrValues versions);
  every = lib.concatMap (name: [ name ] ++ versions.${name}."with") (lib.attrNames versions);
in
{
  options.nixcfg.composeStack = {
    versions = lib.mkOption {
      default = { };
      description = ''
        Services of our own whose version `container-version` sets on the host (OPS-1184), by service name.
      '';
      type = lib.types.attrsOf (
        lib.types.submodule {
          options = {
            "with" = lib.mkOption {
              type = lib.types.listOf lib.types.str;
              default = [ ];
              description = "Further services of this stack that run the same image and change together with it.";
            };
            data = lib.mkOption {
              type = lib.types.listOf (lib.types.strMatching "/.+[^/]");
              default = [ ];
              description = "Folders on the host that are copied before a change and come back if the new version does not work.";
            };
            handOver = lib.mkOption {
              type = lib.types.bool;
              default = false;
              description = ''
                A script of its own brings this program live: backups, questions and the way back are its business. `put` and
                `back` refuse, only `container-version set` works, which writes the version down and starts it, together with
                its `with`. New settings come before, with a switch: it starts the version that is written down with them.
              '';
            };
            accept = lib.mkOption {
              type = lib.types.lines;
              default = "";
              description = "Shell lines that look into the new image, $1, before anything is stopped. If they fail, it never starts.";
            };
            check = lib.mkOption {
              type = lib.types.lines;
              default = "";
              description = "Shell lines that succeed when the program answers, beyond the health check of its image.";
            };
            wait = lib.mkOption {
              type = lib.types.ints.between 20 600;
              default = 120;
              description = "Seconds that the program gets to be well.";
            };
            notAt = lib.mkOption {
              type = lib.types.listOf (
                lib.types.strMatching "([01][0-9]|2[0-3]):[0-5][0-9]-([01][0-9]|2[0-3]):[0-5][0-9]"
              );
              default = [ ];
              example = [ "15:10-15:50" ];
              description = "Times of the day, in the host's time zone, at which it is not changed.";
            };
          };
        }
      );
    };
    versionsOverride = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
      internal = true;
      default = "/run/container-versions/${stackName}.json";
      description = "The second compose file, made from the record.";
    };
    versionsPrefix = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
      internal = true;
      default = "${lib.getExe command} compose";
      description = "In front of a command that needs the second compose file. Takes the lock of the stack for it.";
    };
  };

  config = lib.mkIf (cfg.enable && versions != { }) {
    assertions = [
      {
        assertion = lib.all (service: services ? ${service}) every && lib.allUnique every;
        message = "composeStack.versions names a service that the spec does not have, or one twice.";
      }
      {
        assertion = lib.all (
          service: services.${service} ? container_name && parts (services.${service}.image or "") != null
        ) every;
        message = "composeStack.versions: each service needs a container_name and a base image repository:tag@sha256:digest.";
      }
      {
        assertion = lib.all (
          name: lib.all (service: services.${service}.image == services.${name}.image) versions.${name}."with"
        ) (lib.attrNames versions);
        message = "composeStack.versions: services that change together need the same base image.";
      }
      {
        assertion = lib.all (
          service: builtins.match "[A-Za-z0-9_-]+" (services.${service}.container_name or "") != null
        ) every;
        message = "composeStack.versions: a container_name is asked for as a pattern, so only letters, digits, _ and - are allowed.";
      }
      {
        assertion = lib.all (
          path: lib.count (other: lib.hasPrefix "${path}/" "${other}/") folders == 1
        ) folders;
        message = "composeStack.versions: no data folder may stand twice or lie in another one.";
      }
      {
        assertion = lib.all (
          version:
          version.handOver
          -> version.data == [ ] && version.accept == "" && version.check == "" && version.notAt == [ ]
        ) (lib.attrValues versions);
        message = "composeStack.versions: with handOver nobody uses data, accept, check or notAt; the program's own script does that.";
      }
      {
        assertion = !lib.any (lib.hasInfix ".container-version-") folders;
        message = "composeStack.versions: .container-version-* are the command's own folders.";
      }
    ];
    environment.systemPackages = [ command ];
    environment.etc."container-versions/${stackName}.json".source = settings;
    # The command writes with umask 077. Were it the first after a boot, a script run by a person could not open the lock.
    systemd.tmpfiles.rules = [ "f /run/lock/compose-${stackName}.lock 0644 root root -" ];
    # Whether what runs is what is written down. A failed unit is what the daily look at the hosts reports.
    systemd.services.container-versions-check = {
      description = "Compare the running container versions with the record (OPS-1184)";
      after = [ "compose-${stackName}.service" ];
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${lib.getExe command} check";
      };
    };
    systemd.timers.container-versions-check = {
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "*:07/15";
        RandomizedDelaySec = "1m";
      };
    };
  };
}
