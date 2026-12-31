# Host-local paper desk executor for hsb0 (OPS-266).
# Desks submit intents over the tailnet. The host enforces Stage-0 brakes and
# talks to the paper Gateway. No GitHub queue or token; the paper-account pin
# comes from agenix.
{
  config,
  pkgs,
  lib,
  ...
}:
let
  joeRelease = builtins.fromJSON (builtins.readFile ../../hosts/csb0/joedesk-release.json);
  joeSet = joeRelease.sets.${joeRelease.active};
  cfg = config.nixcfg.paperDeskExecutor;
  stack = config.nixcfg.composeStack;
  # Keep in sync with DESKS in policy.mjs. Unknown names are rejected.
  deskNames = [
    "j"
    "j2"
    "j3"
    "j4"
    "j5"
    "joe"
    "joel"
  ];
  deskBrakeOption =
    _:
    lib.mkOption {
      type = lib.types.submodule {
        options = {
          newPerDay = lib.mkOption {
            type = lib.types.nullOr lib.types.ints.positive;
            default = null;
            description = "New placements admitted for this desk on the New York day. Null keeps 2.";
          };
          concurrent = lib.mkOption {
            type = lib.types.nullOr lib.types.ints.positive;
            default = null;
            description = "Concurrent non-KEEP names for this desk. Null keeps 3.";
          };
          dailyRiskEur = lib.mkOption {
            type = lib.types.nullOr lib.types.ints.positive;
            default = null;
            description = "Daily risk ceiling in EUR for this desk. Null keeps 50.";
          };
        };
      };
      default = { };
      description = "Brake override for one paper desk.";
    };
  effectiveLimit = value: default: if value == null then default else value;
  deskLimit =
    field: default: name:
    effectiveLimit cfg.brakes.desks.${name}.${field} default;
  # Null fields are omitted. An empty object keeps every Stage-0 default.
  compactAttrs =
    value:
    if builtins.isAttrs value then
      lib.filterAttrs (_name: item: item != null && item != { }) (
        lib.mapAttrs (_name: compactAttrs) value
      )
    else
      value;
  brakeConfigJson = builtins.toJSON (compactAttrs cfg.brakes);
  localMailbox = config.nixcfg.agentMailbox.enable or false;
  ledgerName = baseNameOf cfg.ownershipLedgerFile;
  ledgerDir = dirOf cfg.ownershipLedgerFile;
  allPeers = lib.unique (cfg.peerAllowlist ++ cfg.adminPeerAllowlist);
  deskPeers = lib.subtractLists [ "100.64.0.14" ] cfg.peerAllowlist;
  tailnetPeer =
    peer:
    lib.match "100[.](6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])[.]([0-9]|[1-9][0-9]|1[0-9][0-9]|2[0-4][0-9]|25[0-5])[.]([0-9]|[1-9][0-9]|1[0-9][0-9]|2[0-4][0-9]|25[0-5])" peer
    != null;
  source = pkgs.runCommand "paper-desk-executor-source" { } ''
    mkdir -p "$out/client"
    cp ${./policy.mjs} "$out/policy.mjs"
    cp ${./security.mjs} "$out/security.mjs"
    cp ${../tailnet-peers/peers.mjs} "$out/peers.mjs"
    cp ${./fx-sampler.mjs} "$out/fx-sampler.mjs"
    cp ${./ib.mjs} "$out/ib.mjs"
    cp ${./market-data.mjs} "$out/market-data.mjs"
    cp ${./book.mjs} "$out/book.mjs"
    cp ${./attribution.mjs} "$out/attribution.mjs"
    cp ${./state.mjs} "$out/state.mjs"
    cp ${./local-mailbox-client.mjs} "$out/local-mailbox-client.mjs"
    cp ${./mailbox-alerts.mjs} "$out/mailbox-alerts.mjs"
    cp ${./send-test-alert.mjs} "$out/send-test-alert.mjs"
    cp ${./executor.mjs} "$out/executor.mjs"
    cp ${./server.mjs} "$out/server.mjs"
    substituteInPlace "$out/server.mjs" --replace-fail '"../tailnet-peers/peers.mjs"' '"./peers.mjs"'
    cp ${./client/paper-intent.mjs} "$out/client/paper-intent.mjs"
    ${lib.optionalString cfg.resultsCaptureEnabled ''
      cp -r ${import ../joe-results-producer/source.nix { inherit pkgs; }} "$out/results"
      ${pkgs.nodejs}/bin/node "$out/results/verify-contracts.mjs"
    ''}
  '';
  environment = [
    "IB_DESK_GATEWAY_HOST=100.64.0.6"
    "IB_DESK_GATEWAY_PORT=${toString cfg.gatewayPort}"
    "IB_DESK_OWNERSHIP_LEDGER=/pusher-state/${ledgerName}"
    "IB_DESK_CLIENT_IDS=${builtins.toJSON cfg.clientIds}"
    "IB_DESK_MARKET_DATA_CLIENT_ID=${toString cfg.marketDataClientId}"
    "IB_DESK_BOOK_CLIENT_ID=${toString cfg.bookClientId}"
    "PAPER_DESK_BOOK_ACCOUNT_ENABLED=${lib.boolToString cfg.bookAccountEnabled}"
    "IB_DESK_OWNERSHIP_CLIENT_IDS=${builtins.toJSON cfg.ownershipClientIds}"
    "PAPER_DESK_BIND=${cfg.listenAddress}"
    "PAPER_DESK_PORT=${toString cfg.listenPort}"
    "PAPER_DESK_ALLOW=${builtins.toJSON cfg.peerAllowlist}"
    "PAPER_DESK_PEERS_FILE=/run/tailnet-peers/peers.json"
    "PAPER_DESK_IDENTITIES=${
      builtins.toJSON (lib.unique (map (rule: rule.identity) config.nixcfg.tailnetPeers.rules))
    }"
    "PAPER_DESK_ADMIN_ALLOW=${builtins.toJSON cfg.adminPeerAllowlist}"
    "PAPER_DESK_FOREIGN_ALERT_SINCE=${cfg.foreignAlertSince}"
    "PAPER_DESK_FOREIGN_ALERT_RETENTION_DAYS=${toString cfg.foreignAlertRetentionDays}"
    "PAPER_DESK_RECON_RETENTION_HOURS=${toString cfg.reconRetentionHours}"
    "PAPER_DESK_STATE_DIR=/state"
    "PAPER_DESK_BLOCK_ON_INIT_DAY=${lib.boolToString cfg.blockOnInitDay}"
    "PAPER_DESK_RESULTS_HEALTH_PORT=${toString cfg.resultsHealthPort}"
    "PAPER_DESK_RESULTS_CAPTURE=${lib.boolToString cfg.resultsCaptureEnabled}"
    "PAPER_DESK_RESULTS_KEEP=${builtins.toJSON cfg.resultsKeepSymbols}"
    "PAPER_DESK_BRAKES=${brakeConfigJson}"
    "IB_DESK_MAX_DELAYED_MARK_AGE_SECONDS=${toString cfg.maxDelayedMarkAgeSeconds}"
  ]
  ++ lib.optionals localMailbox [
    "PAPER_DESK_MAILBOX_SOCKET=/run/agent-mailbox-local/sender/mailbox.sock"
  ];
  peerRules =
    action:
    lib.concatMapStringsSep "\n" (
      peer:
      "iptables ${action} nixos-fw -i tailscale0 -s ${peer} -d ${cfg.listenAddress} -p tcp --dport ${toString cfg.listenPort} -j nixos-fw-accept"
    ) allPeers;
in
{
  imports = [ ../tailnet-peers ];

  options.nixcfg.paperDeskExecutor = {
    enable = lib.mkEnableOption "tailnet paper desk executor on hsb0";

    resultsCaptureEnabled = lib.mkEnableOption "durable read-only Results capture before ledger compaction (JOED-20)";

    resultsHealthPort = lib.mkOption {
      type = lib.types.port;
      default = 8472;
      description = "Capture-only loopback health port; 8471 remains reserved for the mailbox.";
    };

    resultsKeepSymbols = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [
        "SXR8"
        "TSLA"
      ];
      description = "Full Results exclusion policy; independent of the executor's trading KEEP floor.";
    };

    listenAddress = lib.mkOption {
      type = lib.types.str;
      default = "100.64.0.6";
      description = "Tailnet address the executor binds. It must stay the hsb0 tailnet address.";
    };

    listenPort = lib.mkOption {
      type = lib.types.port;
      default = 8470;
      description = "TCP port on tailscale0. It is not opened on LAN or WAN.";
    };

    gatewayPort = lib.mkOption {
      type = lib.types.port;
      default = 4002;
      description = "Paper Gateway API port. Live port 4001 is refused.";
    };

    peerAllowlist = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [
        "100.64.0.14" # mbp2607, OPS tests
      ];
      description = "Tailnet source addresses allowed to call the executor. Any other source receives 403.";
    };

    adminPeerAllowlist = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "100.64.0.14" ];
      description = "Tailnet sources permitted to assign executions or acknowledge them as external. Desk peers are always refused before reading a request body.";
    };

    foreignAlertSince = lib.mkOption {
      type = lib.types.str;
      default = "2026-10-12T00:00:00Z";
      description = "UTC cutover for execution alerts, the placement attribution gate and retired executor-client ownership. Older foreign executions receive silent receipts and one backlog summary audit event; newly observed post-cutover fills older than 14 days produce a late summary.";
    };

    foreignAlertRetentionDays = lib.mkOption {
      type = lib.types.ints.positive;
      default = 14;
      description = "Days to retain full foreign alert receipts. Compact execution receipts prevent duplicate alerts after pruning.";
    };

    reconRetentionHours = lib.mkOption {
      type = lib.types.either lib.types.int lib.types.float;
      default = 48;
      description = "Hours to retain read-only recon receipts, from 16/60 (16 minutes, covering validity plus clock skew) through 336 (14 days). Fractional hours are rounded to milliseconds.";
    };

    image = lib.mkOption {
      type = lib.types.str;
      # OPS-556 / JOED-196 shared image (after OPS-556 r23): hsb0-joe-board-pusher:household-v2-switch-set-r24-202611172230.
      # Activation and rollback select the executor pin from the same release set.
      default = joeSet.executor.image;
      description = "Pinned local image used only for Node and @stoqey/ib. The pusher service is unchanged.";
    };

    ownershipLedgerFile = lib.mkOption {
      type = lib.types.str;
      default = "/var/lib/joe-board-pusher/family-history.json";
      description = "Read-only durable execution history used to attribute desk-owned positions.";
    };

    keepSymbols = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [
        "SXR8"
        "TSLA"
      ];
    };

    serviceSpec = lib.mkOption {
      type = lib.types.attrs;
      readOnly = true;
      internal = true;
      description = "Executor service merged into the host compose specification.";
    };

    blockOnInitDay = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Optional paper-only ledger initialization-day brake.";
    };

    maxDelayedMarkAgeSeconds = lib.mkOption {
      type = lib.types.ints.positive;
      default = 1200;
      description = "Maximum delayed last data age for modify-stop, in seconds. Unknown ages are refused; recon only reports ages.";
    };

    brakes = lib.mkOption {
      type = lib.types.submodule {
        options = {
          fleetConcurrent = lib.mkOption {
            type = lib.types.nullOr lib.types.ints.positive;
            default = null;
            description = "Fleet concurrent-name cap. Null keeps the Stage-0 default of 6.";
          };
          fleetDailyRiskEur = lib.mkOption {
            type = lib.types.nullOr lib.types.ints.positive;
            default = null;
            description = "Fleet-wide daily risk ceiling in EUR. Null keeps the Stage-0 default of 50, the historical account-wide daily cap.";
          };
          desks = lib.mkOption {
            type = lib.types.submodule { options = lib.genAttrs deskNames deskBrakeOption; };
            default = { };
            description = "Per-desk overrides. Null fields keep newPerDay 2, concurrent 3 and dailyRiskEur 50.";
          };
        };
      };
      default = { };
      description = "Stage-0 brake overrides published as PAPER_DESK_BRAKES. perNameRiskEur, notionalEur, stop rules, KEEP and HALT are not configurable here.";
    };

    clientIds = lib.mkOption {
      type = lib.types.attrsOf lib.types.int;
      default = {
        recon = 700;
        executor = 705;
      };
      description = "Distinct recon and shared placing client IDs; desk ownership is enforced by orderRef.";
    };

    marketDataClientId = lib.mkOption {
      type = lib.types.ints.positive;
      default = 707;
      description = "Read-only quote/history client ID, disjoint from every order, legacy ownership and pusher client.";
    };

    bookClientId = lib.mkOption {
      type = lib.types.ints.positive;
      default = 708;
      description = "Read-only account/positions/open-orders client, distinct from all order, market data and pusher clients.";
    };

    bookAccountEnabled = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Enable account book reads only after OPS verifies coexistence with the pusher's account subscription and summary request limits.";
    };

    ownershipClientIds = lib.mkOption {
      type = lib.types.attrsOf (lib.types.listOf lib.types.int);
      default = {
        # Existing J-family IDs come from the durable pusher ownership policy.
        # New requests use the dedicated IDs above.
        j = [
          27
          28
          29
          50
          51
          52
          53
          54
          55
          56
          76
          78
          79
          80
          83
          702
        ];
        j2 = [ 706 ];
        j5 = [ 703 ];
        joe = [
          22
          89
          90
          91
          119
          130
          131
          148
          151
          152
          701
        ];
        joel = [ 704 ];
      };
      description = "Historical client IDs that may suggest a desk for foreign activity. They never prove desk ownership.";
    };
  };

  config = lib.mkIf cfg.enable {
    nixcfg.tailnetPeers.enable = lib.mkDefault true;
    assertions = [
      {
        assertion = cfg.resultsHealthPort == 8472;
        message = "paperDeskExecutor Results health listens only on loopback port 8472";
      }
      {
        assertion = cfg.reconRetentionHours >= 16.0 / 60.0 && cfg.reconRetentionHours <= 336;
        message = "paperDeskExecutor reconRetentionHours must be between 16/60 and 336 hours (16 minutes to 14 days)";
      }
      {
        assertion = stack.enable;
        message = "paperDeskExecutor requires nixcfg.composeStack";
      }
      {
        assertion = lib.hasAttr "ib-gateway" (stack.spec.services or { });
        message = "paperDeskExecutor requires the declared paper ib-gateway service";
      }
      {
        assertion =
          (stack.spec.services.ib-gateway.environment or [ ]) != [ ]
          && builtins.elem "TRADING_MODE=paper" stack.spec.services.ib-gateway.environment
          && !(lib.any (value: lib.hasInfix "4001" value) (stack.spec.services.ib-gateway.ports or [ ]));
        message = "paperDeskExecutor refuses a non-paper Gateway or any published live port 4001";
      }
      {
        assertion = cfg.gatewayPort == 4002;
        message = "paperDeskExecutor live port 4001 is refused; the Gateway port must be 4002";
      }
      {
        assertion = cfg.listenAddress == "100.64.0.6";
        message = "paperDeskExecutor listens only on the hsb0 tailnet address 100.64.0.6";
      }
      {
        assertion = cfg.listenPort == 8470;
        message = "paperDeskExecutor listens only on port 8470";
      }
      {
        assertion = !(lib.elem cfg.listenPort config.networking.firewall.allowedTCPPorts);
        message = "paperDeskExecutor port 8470 must not be open on every interface";
      }
      {
        assertion = cfg.peerAllowlist != [ ] && lib.all tailnetPeer cfg.peerAllowlist;
        message = "paperDeskExecutor peers must be tailnet addresses in 100.64.0.0/10";
      }
      {
        assertion = cfg.adminPeerAllowlist != [ ] && lib.all tailnetPeer cfg.adminPeerAllowlist;
        message = "paperDeskExecutor admin peers must be tailnet addresses in 100.64.0.0/10";
      }
      {
        assertion = lib.intersectLists cfg.adminPeerAllowlist deskPeers == [ ];
        message = "paperDeskExecutor admin peers must not overlap with any order-allowlisted desk peer or the desk box";
      }
      {
        assertion =
          cfg.keepSymbols == [
            "SXR8"
            "TSLA"
          ];
        message = "paperDeskExecutor KEEP must remain exactly SXR8 and TSLA";
      }
      {
        assertion =
          effectiveLimit cfg.brakes.fleetDailyRiskEur 50
          >= lib.foldl' lib.max 50 (map (deskLimit "dailyRiskEur" 50) deskNames);
        message = "paperDeskExecutor fleetDailyRiskEur must be at least every desk dailyRiskEur (default 50)";
      }
      {
        assertion =
          effectiveLimit cfg.brakes.fleetConcurrent 6
          >= lib.foldl' lib.max 3 (map (deskLimit "concurrent" 3) deskNames);
        message = "paperDeskExecutor fleetConcurrent must be at least every desk concurrent limit (default 3)";
      }
      {
        # policy.mjs refuses the same at startup: 80 names of at most EUR 5000
        # (EUR 25 risk at the closest stop of 0.5%) are EUR 400000 (OPS-1190).
        assertion = effectiveLimit cfg.brakes.fleetConcurrent 6 <= 80;
        message = "paperDeskExecutor fleetConcurrent above 80 allows more than EUR 400000 in total";
      }
      {
        assertion =
          cfg.marketDataClientId != cfg.bookClientId
          && cfg.marketDataClientId != 708
          && cfg.marketDataClientId != 709
          && !(lib.elem cfg.marketDataClientId (lib.attrValues cfg.clientIds))
          && !(lib.elem cfg.marketDataClientId (lib.concatLists (lib.attrValues cfg.ownershipClientIds)))
          && !(lib.elem cfg.marketDataClientId [
            92
            94
            700
            701
            702
            703
            704
            705
            706
          ]);
        message = "paperDeskExecutor market data client must be distinct from all order and pusher clients";
      }
      {
        assertion =
          cfg.bookClientId != cfg.marketDataClientId
          && cfg.bookClientId != 709
          && !(lib.elem cfg.bookClientId (lib.attrValues cfg.clientIds))
          && !(lib.elem cfg.bookClientId (lib.concatLists (lib.attrValues cfg.ownershipClientIds)))
          && !(lib.elem cfg.bookClientId [
            40
            92
            94
            700
            701
            702
            703
            704
            705
            706
            707
          ]);
        message = "paperDeskExecutor book client must be distinct from all existing clients";
      }
      {
        assertion =
          !(lib.elem 709 (lib.attrValues cfg.clientIds))
          && !(lib.elem 709 (lib.concatLists (lib.attrValues cfg.ownershipClientIds)))
          && cfg.clientIds.recon > 0
          && cfg.clientIds.executor > 0
          && cfg.clientIds.recon != cfg.clientIds.executor
          && !(lib.elem cfg.clientIds.executor (lib.concatLists (lib.attrValues cfg.ownershipClientIds)))
          && !(lib.elem cfg.clientIds.recon (lib.concatLists (lib.attrValues cfg.ownershipClientIds)))
          &&
            lib.length (lib.unique (lib.concatLists (lib.attrValues cfg.ownershipClientIds)))
            == lib.length (lib.concatLists (lib.attrValues cfg.ownershipClientIds));
        message = "paperDeskExecutor shared client must be distinct from recon and legacy ownership IDs";
      }
      {
        assertion =
          !(lib.elem cfg.listenPort (
            config.networking.firewall.interfaces.tailscale0.allowedTCPPorts or [ ]
          ));
        message = "paperDeskExecutor requires source-specific firewall rules on tailscale0";
      }
      {
        assertion = ledgerDir == "/var/lib/joe-board-pusher" && ledgerName != "";
        message = "paperDeskExecutor ownership ledger must stay inside /var/lib/joe-board-pusher";
      }
      {
        assertion =
          lib.hasAttr "joe-board-pusher" (stack.spec.services or { })
          && stack.spec.services.joe-board-pusher.image == cfg.image;
        message = "paperDeskExecutor runtime image must match the existing pinned joe-board-pusher image";
      }
    ];

    # Clear the former service account's supplementary membership on upgrades;
    # merely removing its declaration can leave it behind with mutableUsers.
    users.groups.paper-desk-executor = { };
    users.users.paper-desk-executor = {
      isSystemUser = true;
      group = "paper-desk-executor";
      extraGroups = lib.mkForce [ ];
    };

    # Root manages compose; the app has no docker socket or docker-group user.
    nixcfg.composeStack = {
      autoUpdate.excludeFromPull = [ "paper-desk-executor" ];
      extraRestartTriggers = [ source ];
    };
    nixcfg.paperDeskExecutor.serviceSpec = {
      image = cfg.image;
      pull_policy = "never";
      container_name = "paper-desk-executor";
      restart = "unless-stopped";
      # Required for tailnet-only bind and the tailnet-bound paper Gateway.
      network_mode = "host";
      user = "1000:1000";
      read_only = true;
      cap_drop = [ "ALL" ];
      security_opt = [ "no-new-privileges:true" ];
      pids_limit = 64;
      # OPS-331: the one-time recon migration of a full 16 MiB ledger peaks at
      # about 206 MiB RSS in a bare Node 22 process (real ledger, retry included);
      # with the server's own ~57 MiB that left too little room under 256m.
      mem_limit = "384m";
      tmpfs = [ "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777" ];
      volumes = [
        "/run/tailnet-peers:/run/tailnet-peers:ro"
        "${source}:/executor:ro"
        "/var/lib/paper-desk-executor:/state:rw"
        "${ledgerDir}:/pusher-state:ro"
      ]
      ++ lib.optionals localMailbox [ "/run/agent-mailbox-local:/run/agent-mailbox-local:ro" ];
      env_file = [ config.age.secrets.hsb0-ib-desk-env.path ];
      inherit environment;
      entrypoint = [ "node" ];
      command = [ "/executor/server.mjs" ];
      labels = [
        "traefik.enable=false"
        "com.centurylinklabs.watchtower.enable=false"
      ];
    };

    networking.firewall = {
      # Tailscale's ts-input can accept peers before nixos-fw is reached.
      # Restrict this one port in raw PREROUTING as well as the Nix filter.
      extraCommands = ''
        ${pkgs.coreutils}/bin/mkdir -p /run/lock || true
        (
        ${pkgs.util-linux}/bin/flock -w 30 -x 9 || echo "tailnet admission lock unavailable; continuing unlocked" >&2
        iptables -t raw -N paper-desk-peers 2>/dev/null || true
        iptables -t raw -N paper-desk-dyn 2>/dev/null || true
        iptables -N paper-desk-dyn-fw 2>/dev/null || true
        iptables -t raw -F paper-desk-peers
        ${lib.concatMapStringsSep "\n" (
          peer: "iptables -t raw -A paper-desk-peers -s ${peer} -j RETURN"
        ) allPeers}
        iptables -t raw -A paper-desk-peers -j paper-desk-dyn
        iptables -t raw -A paper-desk-peers -s 100.64.0.0/10 -m limit --limit 2/min --limit-burst 2 -j LOG --log-prefix "tailnet-refused-${toString cfg.listenPort} "
        iptables -t raw -A paper-desk-peers -s 100.64.0.0/10 -m comment --comment "tailnet-refused-${toString cfg.listenPort}" -j DROP
        iptables -t raw -A paper-desk-peers -j DROP
        iptables -t raw -C PREROUTING -i tailscale0 -d ${cfg.listenAddress} -p tcp --dport ${toString cfg.listenPort} -j paper-desk-peers 2>/dev/null || \
          iptables -t raw -I PREROUTING -i tailscale0 -d ${cfg.listenAddress} -p tcp --dport ${toString cfg.listenPort} -j paper-desk-peers
        ${peerRules "-I"}
        iptables -C nixos-fw -j paper-desk-dyn-fw 2>/dev/null || iptables -I nixos-fw -j paper-desk-dyn-fw
        ) 9>/run/lock/tailnet-peer-sync.lock || echo "tailnet admission firewall hook failed" >&2
      '';
      extraStopCommands = ''
        ${pkgs.coreutils}/bin/mkdir -p /run/lock || true
        (
        ${pkgs.util-linux}/bin/flock -w 30 -x 9 || echo "tailnet admission lock unavailable; continuing unlocked" >&2
        iptables -t raw -D PREROUTING -i tailscale0 -d ${cfg.listenAddress} -p tcp --dport ${toString cfg.listenPort} -j paper-desk-peers 2>/dev/null || true
        iptables -t raw -F paper-desk-peers 2>/dev/null || true
        iptables -t raw -X paper-desk-peers 2>/dev/null || true
        iptables -D nixos-fw -j paper-desk-dyn-fw 2>/dev/null || true
        ) 9>/run/lock/tailnet-peer-sync.lock || echo "tailnet admission firewall hook failed" >&2
      '';
    };

    systemd.tmpfiles.rules = [
      "d /var/lib/paper-desk-executor 0700 1000 1000 - -"
      # Never create HALT here: an empty file halts the desks (OPS-333).
      # Repair ownership when upgrading the former root-owned ledger.
      "Z /var/lib/paper-desk-executor - 1000 1000 - -"
      "z /var/lib/paper-desk-executor/HALT 0600 1000 1000 - -"
      "z /var/lib/paper-desk-executor/ledger.json 0600 1000 1000 - -"
      "z /var/lib/paper-desk-executor/audit.jsonl 0600 1000 1000 - -"
    ];
  };
}
