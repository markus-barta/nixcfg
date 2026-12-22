# JOED-149 — read public GitHub state without credentials or a checkout.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixcfg.joedeskWatcher;
  home = "/var/lib/joedesk-watcher";
  mailbox = "http://100.64.0.6:8471/v1/messages";
  timeSpan = lib.types.strMatching "[1-9][0-9]{0,5}(s|sec|m|min|h|d)";
in
{
  options.nixcfg.joedeskWatcher = {
    enable = lib.mkEnableOption "unauthenticated JoeDesk and nixcfg GitHub watcher";
    interval = lib.mkOption {
      type = timeSpan;
      default = "15min";
      description = "Polling interval as a positive integer with a unit (s, sec, m, min, h or d).";
    };
    timeoutSec = lib.mkOption {
      type = timeSpan;
      default = "2m";
      description = "Time limit for a poll, including mailbox delivery.";
    };
    opsMailboxUrl = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = ''
        Send changes to ${mailbox} when approved by OPS. Null logs changes locally.
        With mailboxReady, agentMailbox admits this host's joedesk-watcher UID as
        the send-only sender joedesk-watcher (JOED-149 to amy only), durably
        deduplicates Idempotency-Key and reserves executor unread capacity.
      '';
    };
    mailboxReady = lib.mkEnableOption ''
      delivery after OPS verifies durable TCP idempotency and either reserves
      unread capacity for paper-executor alerts or provides a dedicated watcher
      destination. Coalescing alone cannot protect a shared inbox
    '';
    minNotificationIntervalSec = lib.mkOption {
      type = lib.types.ints.between 1 86400;
      default = 3600;
      description = ''
        Minimum seconds between notifications to the same destination.
        Unsent changes coalesce while an attempted delivery awaits its receipt.
      '';
    };
    mailboxRecipient = lib.mkOption {
      type = lib.types.enum [
        "amy"
        "ops"
      ];
      default = "amy";
      description = "Mailbox recipient for state changes.";
    };
    ticket = lib.mkOption {
      type = lib.types.strMatching "[A-Z][A-Z0-9]{1,9}-[0-9]{1,6}";
      default = "JOED-149";
      description = "Ticket attached to mailbox notifications.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = cfg.opsMailboxUrl == null || cfg.opsMailboxUrl == mailbox;
        message = "nixcfg.joedeskWatcher.opsMailboxUrl must be null or exactly ${mailbox}.";
      }
      {
        assertion = cfg.opsMailboxUrl == null || cfg.mailboxReady;
        message = "nixcfg.joedeskWatcher.opsMailboxUrl requires mailboxReady after OPS verifies TCP idempotency and executor capacity or a dedicated destination.";
      }
      {
        assertion =
          cfg.opsMailboxUrl == null || (cfg.mailboxRecipient == "amy" && cfg.ticket == "JOED-149");
        message = "nixcfg.joedeskWatcher.opsMailboxUrl delivers only JOED-149 to amy; the hsb0 mailbox rejects anything else.";
      }
    ];

    users.groups.joedesk-watcher = { };
    users.users.joedesk-watcher = {
      isSystemUser = true;
      group = "joedesk-watcher";
      inherit home;
      createHome = false;
      shell = "${pkgs.shadow}/bin/nologin";
    };

    systemd.services.joedesk-watcher = {
      description = "Watch JoeDesk pull requests and GitHub Actions";
      restartIfChanged = false;
      enableDefaultPath = false;
      environment = {
        TZ = "Europe/Vienna";
        JD_WATCHER_MAILBOX_TO = cfg.mailboxRecipient;
        JD_WATCHER_MAILBOX_URL = if cfg.opsMailboxUrl != null && cfg.mailboxReady then mailbox else "";
        JD_WATCHER_TICKET = cfg.ticket;
      }
      // lib.optionalAttrs (cfg.opsMailboxUrl != null && cfg.mailboxReady) {
        JD_WATCHER_MIN_INTERVAL_SEC = toString cfg.minNotificationIntervalSec;
      };
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${pkgs.python3}/bin/python3 ${./bin/joedesk_watcher.py}";
        TimeoutStartSec = cfg.timeoutSec;
        User = "joedesk-watcher";
        Group = "joedesk-watcher";
        StateDirectory = "joedesk-watcher";
        StateDirectoryMode = "0700";
        UMask = "0077";
        LimitCORE = 0;

        ProtectSystem = "strict";
        ProtectHome = true;
        NoNewPrivileges = true;
        PrivateTmp = true;
        PrivateDevices = true;
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectControlGroups = true;
        ProtectKernelLogs = true;
        ProtectClock = true;
        ProtectHostname = true;
        RestrictSUIDSGID = true;
        LockPersonality = true;
        RestrictRealtime = true;
        RestrictNamespaces = true;
        MemoryDenyWriteExecute = true;
        RestrictAddressFamilies = [
          "AF_INET"
          "AF_INET6"
        ];
        CapabilityBoundingSet = "";
        SystemCallArchitectures = "native";
        InaccessiblePaths = [
          "-/run/agenix"
          "-/run/secrets"
          "-/var/run/docker.sock"
        ];
        UnsetEnvironment = [
          "GH_TOKEN"
          "GITHUB_TOKEN"
          "HTTPS_PROXY"
          "HTTP_PROXY"
          "ALL_PROXY"
          "NO_PROXY"
        ];

        CPUQuota = "25%";
        CPUWeight = 20;
        MemoryHigh = "128M";
        MemoryMax = "256M";
        TasksMax = 16;
        Nice = 10;
        IOSchedulingClass = "idle";
      };
    };

    systemd.timers.joedesk-watcher = {
      description = "Poll JoeDesk GitHub state";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnBootSec = "2min";
        OnUnitActiveSec = cfg.interval;
        Persistent = false;
        RandomizedDelaySec = "30s";
        Unit = "joedesk-watcher.service";
      };
    };
  };
}
