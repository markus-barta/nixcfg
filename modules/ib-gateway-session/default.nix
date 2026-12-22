# Paper IB Gateway session supervisor — HOSTD-58, planned nightly off time OPS-1127.
#
# This unit is the only thing that starts ib-gateway: once per New York day at
# 02:00 New York, with a daily budget on disk, through the composeStack lock.
# It stops the gateway at 22:55 Vienna. The compose profile and restart = "no"
# (asserted below) keep every other path (switch, weekly update, reboot) from
# starting it, and its entry script (asserted too) submits the password at most
# once per container. Runbook: hosts/hsb0/docs/IB-GATEWAY.md.
{
  config,
  pkgs,
  lib,
  ...
}:
let
  cfg = config.nixcfg.ibGatewaySession;
  stack = config.nixcfg.composeStack;
  fleetEngine = ../shared/fleet-alerts/engine.py;
  blocker = "alert adapter disabled: nixcfg.ibGatewaySession.alert.enable is false. hsb0 has no declared WATCHTOWER_NOTIFICATION_URL secret. To activate Amy paging, add an agenix env decryptable by hsb0 with WATCHTOWER_NOTIFICATION_URL (same fleet-alerts shape as csb1-watchtower-env / hsb1-tailnet-watch-env), then set alert.enable=true, alert.transport=shoutrrr, alert.notificationEnvFile to that path. openclaw-gateway is retired (OPS-860) so agent-bus is not a live receiver. Do not invent an endpoint.";
  gateway = stack.spec.services.ib-gateway or { };
  passwordFile = "/run/agenix/hsb0-ib-gateway-password";
  supervisor = pkgs.runCommand "ib-gateway-session-supervisor" { } ''
    mkdir -p "$out"
    cp ${./supervisor.py} "$out/supervisor.py"
    cp ${fleetEngine} "$out/engine.py"
    cp ${./notification_state.py} "$out/notification_state.py"
    cp ${./notification_delivery.py} "$out/notification_delivery.py"
  '';
in
{
  options.nixcfg.ibGatewaySession = {
    enable = lib.mkEnableOption "paper IB Gateway session supervisor on hsb0";

    weekendOff = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Keep the gateway off from the Friday 22:55 Vienna stop until the Monday 02:00 New York start (OPS-1127).";
    };

    alert = {
      enable = lib.mkEnableOption "send bounded session alerts through a declared adapter";
      transport = lib.mkOption {
        type = lib.types.enum [
          "none"
          "agent-bus"
          "shoutrrr"
          "email-agent-bus"
        ];
        default = "none";
        description = ''
          Declared mechanic only. `none` is the default: hsb0 has no
          WATCHTOWER_NOTIFICATION_URL secret, and OpenClaw is retired (OPS-860). Do not
          invent a Telegram URL. The shoutrrr path uses the existing
          fleet-alerts engine once notificationEnvFile is set.
        '';
      };
      destinationFile = lib.mkOption {
        type = lib.types.nullOr lib.types.path;
        default = null;
        description = "Managed private JSON with email destination and the Amy Aeon inbox binding; loaded as a systemd credential.";
      };
      aeonNotifierKeyFile = lib.mkOption {
        type = lib.types.nullOr lib.types.path;
        default = null;
        description = "OPS-232 / NIX-584: dedicated Aeon inbox sender key (inbox.send + inbox.receipt only). Required for chat once destinations select grok.backend = \"aeon\".";
      };
      notificationEnvFile = lib.mkOption {
        type = lib.types.nullOr lib.types.path;
        default = null;
        description = ''
          Agenix env file containing WATCHTOWER_NOTIFICATION_URL in the same
          shoutrrr form as csb1-watchtower-env / hsb1-tailnet-watch-env. Null
          means no receiver is declared on this host.
        '';
      };
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion =
          !(cfg.alert.enable && cfg.alert.transport == "email-agent-bus")
          || cfg.alert.destinationFile != null;
        message = "ibGatewaySession email-agent-bus requires managed destinations";
      }
      {
        assertion = stack.enable;
        message = "ibGatewaySession requires nixcfg.composeStack so starts use the managed compose lock";
      }
      {
        assertion = lib.hasAttr "ib-gateway" (stack.spec.services or { });
        message = "ibGatewaySession: spec has no ib-gateway service to supervise";
      }
      {
        assertion = (gateway.profiles or [ ]) == [ "ib" ] && (gateway.restart or null) == "no";
        message = "ibGatewaySession: ib-gateway needs profiles = [ \"ib\" ] and restart = \"no\", or a switch, an update or a reboot logs in by itself";
      }
      {
        assertion =
          !(lib.elem "ib-gateway" stack.postRecreate)
          && lib.all (
            service:
            let
              needs = service.depends_on or [ ];
            in
            !(lib.elem "ib-gateway" (if builtins.isAttrs needs then lib.attrNames needs else needs))
          ) (lib.attrValues (stack.spec.services or { }));
        message = "ibGatewaySession: ib-gateway must not be in postRecreate or in any depends_on; both would start it";
      }
      {
        assertion =
          (gateway.entrypoint or null) == [
            "/bin/bash"
            "/ib-gateway-once.sh"
          ]
          && lib.elem "${./ib-gateway-once.sh}:/ib-gateway-once.sh:ro" (gateway.volumes or [ ]);
        message = "ibGatewaySession: ib-gateway needs ib-gateway-once.sh as its entrypoint, or IBC submits a refused password again and again";
      }
      {
        assertion = lib.elem "${passwordFile}:/run/secrets/ib-gateway-password:ro" (gateway.volumes or [ ]);
        message = "ibGatewaySession: the ib-gateway password mount differs from the file checked before a start";
      }
    ];

    systemd.services.ib-gateway-session = {
      description = "Paper IB Gateway session supervisor (HOSTD-58, OPS-1127)";
      # Not after the compose unit: a slow stack run must not delay the 22:55 stop.
      # Starts are serialized with it by the compose lock.
      after = [ "docker.service" ];
      wants = [ "docker.service" ];
      serviceConfig = {
        Type = "oneshot";
        LoadCredential = lib.optionals (cfg.alert.enable && cfg.alert.transport == "email-agent-bus") (
          [ "destinations.json:${toString cfg.alert.destinationFile}" ]
          ++ lib.optional (
            cfg.alert.aeonNotifierKeyFile != null
          ) "aeon-notifier-key:${toString cfg.alert.aeonNotifierKeyFile}"
        );
        ExecStart = "${pkgs.python3}/bin/python3 ${supervisor}/supervisor.py";
        StateDirectory = "ib-gateway-session";
        StateDirectoryMode = "0700";
        # status.json for other services, the operator's manual-start request, sent pages.
        RuntimeDirectory = "ib-gateway-session";
        RuntimeDirectoryMode = "0755";
        RuntimeDirectoryPreserve = true;
        SuccessExitStatus = [ 0 ];
        # Waiting for the compose lock, recreating the container and paging.
        TimeoutStartSec = "15min";
      };
      environment = {
        PYTHONTZPATH = "${pkgs.tzdata}/share/zoneinfo";
        IBGSS_WEEKEND_OFF = if cfg.weekendOff then "1" else "0";
        IBGSS_PASSWORD_FILE = passwordFile;
        IBGSS_GATEWAY_IMAGE = gateway.image;
        IBGSS_STATE_PATH = "/var/lib/ib-gateway-session/supervisor.json";
        IBGSS_ALERT_STATE_PATH = "/run/ib-gateway-session/alerts.json";
        IBGSS_OPERATOR_CLEAR_PATH = "/var/lib/ib-gateway-session/operator-clear";
        IBGSS_COMPOSE_LOCK = "/run/lock/compose-${stack.stackName}.lock";
        IBGSS_COMPOSE_FILE = "${stack.renderedFile}";
        IBGSS_COMPOSE_PROJECT = stack.project;
        IBGSS_COMPOSE_PROJECT_DIR = lib.optionalString (
          stack.projectDirectory != null
        ) stack.projectDirectory;
        IBGSS_COMPOSE_BIN = "${pkgs.docker-compose}/bin/docker-compose";
        IBGSS_FLOCK_BIN = "${pkgs.util-linux}/bin/flock";
        IBGSS_DOCKER_BIN = "${config.virtualisation.docker.package}/bin/docker";
        IBGSS_STARTUP_GRACE_SEC = "720";
        IBGSS_STALE_GENERATED_AT_SEC = "600";
        IBGSS_ALERT_ENABLE = if cfg.alert.enable then "1" else "0";
        IBGSS_ALERT_TRANSPORT = cfg.alert.transport;
        IBGSS_NOTIFICATION_ENV = lib.optionalString (cfg.alert.notificationEnvFile != null) (
          toString cfg.alert.notificationEnvFile
        );
        IBGSS_ALERT_BLOCKER = blocker;
      };
      path = [
        config.virtualisation.docker.package
        pkgs.docker-compose
        pkgs.util-linux
        pkgs.coreutils
      ];
    };

    systemd.timers.ib-gateway-session = {
      description = "Recurring paper IB Gateway session check (HOSTD-58, OPS-1127)";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        # Wall-clock aligned: 22:55 Vienna and 02:00 New York are both on this grid.
        OnCalendar = "*:0/5";
        AccuracySec = "1s";
        Unit = "ib-gateway-session.service";
      };
    };
  };
}
