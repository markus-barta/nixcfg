# nix eval --impure --json --file tests/joedesk-watcher-eval.nix
# Use the host flake's root nixpkgs pin without fetching unrelated inputs.
let
  lock = builtins.fromJSON (builtins.readFile ../flake.lock);
  nixpkgs = builtins.fetchTree lock.nodes.${lock.nodes.${lock.root}.inputs.nixpkgs}.locked;
  lib = import "${nixpkgs}/lib";
  evaluate =
    settings:
    import "${nixpkgs}/nixos/lib/eval-config.nix" {
      system = "x86_64-linux";
      modules = [
        ../modules/joedesk-watcher
        {
          system.stateVersion = "24.05";
          nixcfg.joedeskWatcher = settings;
        }
      ];
    };
  disabled = evaluate { };
  options = disabled.options.nixcfg.joedeskWatcher;
  mailbox = "http://100.64.0.6:8471/v1/messages";
  mailboxRejected =
    system:
    lib.any (
      a: !a.assertion && lib.hasPrefix "nixcfg.joedeskWatcher.opsMailboxUrl" a.message
    ) system.config.assertions;
  enabled =
    opsMailboxUrl:
    evaluate {
      enable = true;
      mailboxReady = opsMailboxUrl != null;
      inherit opsMailboxUrl;
    };
  unconfirmed = evaluate {
    enable = true;
    opsMailboxUrl = mailbox;
  };
  render =
    opsMailboxUrl:
    let
      system = enabled opsMailboxUrl;
      cfg = system.config;
      user = cfg.users.users.joedesk-watcher;
      service = cfg.systemd.services.joedesk-watcher;
      timer = cfg.systemd.timers.joedesk-watcher;
      unit = cfg.systemd.units."joedesk-watcher.service".text;
      lines = lib.splitString "\n" unit;
      exec = service.serviceConfig.ExecStart;
    in
    assert !(mailboxRejected system);
    assert cfg.users.groups ? joedesk-watcher;
    assert user.isSystemUser && !user.createHome && user.extraGroups == [ ];
    assert user.group == "joedesk-watcher" && user.home == "/var/lib/joedesk-watcher";
    assert user.shell == "${system.pkgs.shadow}/bin/nologin";
    assert timer.wantedBy == [ "timers.target" ];
    assert timer.timerConfig.OnBootSec == "2min";
    assert timer.timerConfig.OnUnitActiveSec == "15min";
    assert !timer.timerConfig.Persistent && timer.timerConfig.RandomizedDelaySec == "30s";
    assert timer.timerConfig.Unit == "joedesk-watcher.service";
    assert service.wantedBy == [ ] && !service.restartIfChanged;
    assert
      service.environment == {
        TZ = "Europe/Vienna";
        JD_WATCHER_MAILBOX_TO = "amy";
        JD_WATCHER_MAILBOX_URL = if opsMailboxUrl == null then "" else mailbox;
        JD_WATCHER_TICKET = "JOED-149";
      }
      // lib.optionalAttrs (opsMailboxUrl != null) {
        JD_WATCHER_MIN_INTERVAL_SEC = "3600";
      };
    assert opsMailboxUrl != null || builtins.elem ''Environment="JD_WATCHER_MAILBOX_URL="'' lines;
    assert lib.hasPrefix "${system.pkgs.python3}/bin/python3 /nix/store/" exec;
    assert lib.hasSuffix "-joedesk_watcher.py" exec;
    assert
      !(lib.any (s: lib.hasInfix s unit) [
        "GH_TOKEN="
        "GITHUB_TOKEN="
        "LoadCredential="
        "EnvironmentFile="
      ]);
    assert lib.all (s: builtins.elem s lines) [
      "Type=oneshot"
      "ExecStart=${exec}"
      "X-RestartIfChanged=false"
      "TimeoutStartSec=2m"
      "User=joedesk-watcher"
      "Group=joedesk-watcher"
      "StateDirectory=joedesk-watcher"
      "StateDirectoryMode=0700"
      "UMask=0077"
      "LimitCORE=0"
      "ProtectSystem=strict"
      "ProtectHome=true"
      "NoNewPrivileges=true"
      "PrivateTmp=true"
      "PrivateDevices=true"
      "ProtectKernelTunables=true"
      "ProtectKernelModules=true"
      "ProtectControlGroups=true"
      "ProtectKernelLogs=true"
      "ProtectClock=true"
      "ProtectHostname=true"
      "RestrictSUIDSGID=true"
      "LockPersonality=true"
      "RestrictRealtime=true"
      "RestrictNamespaces=true"
      "MemoryDenyWriteExecute=true"
      "RestrictAddressFamilies=AF_INET"
      "RestrictAddressFamilies=AF_INET6"
      "CapabilityBoundingSet="
      "SystemCallArchitectures=native"
      "InaccessiblePaths=-/run/agenix"
      "InaccessiblePaths=-/run/secrets"
      "InaccessiblePaths=-/var/run/docker.sock"
      "UnsetEnvironment=GH_TOKEN"
      "UnsetEnvironment=GITHUB_TOKEN"
      "UnsetEnvironment=HTTPS_PROXY"
      "UnsetEnvironment=HTTP_PROXY"
      "UnsetEnvironment=ALL_PROXY"
      "UnsetEnvironment=NO_PROXY"
      "CPUQuota=25%"
      "CPUWeight=20"
      "MemoryHigh=128M"
      "MemoryMax=256M"
      "TasksMax=16"
      "Nice=10"
      "IOSchedulingClass=idle"
    ];
    {
      service = unit;
      timer = cfg.systemd.units."joedesk-watcher.timer".text;
    };
  custom =
    (evaluate {
      enable = true;
      interval = "1h";
      timeoutSec = "90s";
      ticket = "OPS-272";
      mailboxRecipient = "ops";
      opsMailboxUrl = mailbox;
      mailboxReady = true;
      minNotificationIntervalSec = 7200;
    }).config.systemd;
in
assert !(disabled.config.users.users ? joedesk-watcher);
assert !(disabled.config.users.groups ? joedesk-watcher);
assert !(disabled.config.systemd.services ? joedesk-watcher);
assert !(disabled.config.systemd.timers ? joedesk-watcher);
assert disabled.config.nixcfg.joedeskWatcher.opsMailboxUrl == null;
assert !disabled.config.nixcfg.joedeskWatcher.mailboxReady;
assert mailboxRejected unconfirmed;
assert unconfirmed.config.systemd.services.joedesk-watcher.environment.JD_WATCHER_MAILBOX_URL == "";
assert !(options.minNotificationIntervalSec.type.check 0);
assert !(options.minNotificationIntervalSec.type.check 86401);
assert custom.timers.joedesk-watcher.timerConfig.OnUnitActiveSec == "1h";
assert custom.services.joedesk-watcher.serviceConfig.TimeoutStartSec == "90s";
assert custom.services.joedesk-watcher.environment.JD_WATCHER_MAILBOX_TO == "ops";
assert custom.services.joedesk-watcher.environment.JD_WATCHER_TICKET == "OPS-272";
assert custom.services.joedesk-watcher.environment.JD_WATCHER_MIN_INTERVAL_SEC == "7200";
assert !(options.mailboxRecipient.type.check "other");
# JOED-149: the hsb0 mailbox self sender accepts only JOED-149 to amy.
assert mailboxRejected (evaluate {
  enable = true;
  ticket = "OPS-272";
  mailboxRecipient = "ops";
  opsMailboxUrl = mailbox;
  mailboxReady = true;
});
assert
  !(lib.any options.interval.type.check [
    ""
    "0"
    "0min"
    "no"
    "2m\n"
  ]);
assert
  !(lib.any options.ticket.type.check [
    "x-1"
    "A-1"
    "JOED-1234567"
    "JOED-1\n"
  ]);
assert lib.all (url: mailboxRejected (enabled url)) [
  ""
  "http://100.64.0.7:8471/v1/messages"
  "http://100.64.0.6:8472/v1/messages"
  "https://100.64.0.6:8471/v1/messages"
  "http://user:pass@100.64.0.6:8471/v1/messages"
  "${mailbox}/"
  "${mailbox}?query"
  "${mailbox}#fragment"
  "${mailbox}\n"
];
{
  localOnly = render null;
  withMailbox = render mailbox;
}
