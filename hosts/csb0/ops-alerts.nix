# Fleet alert poller — OPS-104, on the shared OPS-107 engine.
#
# WHY THIS EXISTS
# ===============
# On 2026-07-25 hsb8 rebooted, Home Assistant started before the resolver
# answered, and its tesla_fleet setup died on a DNS timeout. HA never retries a
# failed config-entry setup, so the parents' Tesla integration was DEAD FOR FOUR
# DAYS. Nobody noticed. It surfaced by accident, while looking at an API bill.
#
# The reason nobody noticed is structural: an alert that lives inside Home
# Assistant cannot tell you Home Assistant is broken. It also cannot tell you the
# box is off or the container is crash-looping. Something outside has to look in.
#
# It is also the only way to reach Markus from two of the three houses. hsb8 has
# no mobile_app registration and hsb9 no notification channel at all, so their own
# alerts can only write to a UI nobody opens.
#
# WHAT CHANGED IN OPS-107
# =======================
# The durability mechanics now come from modules/shared/fleet-alerts/engine.py,
# adopted from the more mature hausv-alerts poller on csb1 (NIX-332). That fixed
# two real bugs in this poller's first implementation:
#
#   * a failed Telegram send marked the problem announced and never retried, so
#     an alert was silently LOST if the channel was down -- in the very tool built
#     to catch silent failures
#   * state was written with a plain json.dump, so a crash mid-write corrupted it
#     and every existing problem re-announced on the next run
#
# Exit 2 means "could not deliver". SuccessExitStatus keeps 0 and 1 as success, so
# an undeliverable alert deliberately shows up in `systemctl --failed` too.
#
# WHY NOT UPTIME KUMA (it runs on this very host)
# ==============================================
# It can express reachability, and with JSON-query monitors even entity states.
# But that is monitors hand-made in a database: invisible to review, gone after a
# reinstall, with HA tokens pasted into a web form. Both pollers already deliver
# Telegram themselves, so Kuma would add a config surface for no gain.
{
  config,
  pkgs,
  lib,
  ...
}:
let
  fleetLib = import ../../modules/shared/fleet-alerts/lib.nix { inherit pkgs lib; };

  # Tailnet IPs, not names: MagicDNS is permanently off fleet-wide, and hsb8/hsb9
  # sit on foreign LANs where .lan means nothing. Re-check `tailscale status` if a
  # host is ever replaced.
  #
  # witness = the entity proving the Tesla config entry is loaded. Checked for
  # `unavailable` ONLY. `unknown` is what a healthy but SLEEPING car reports,
  # because tesla_fleet sets updated_once only after a successful vehicle_data
  # fetch -- alerting on it would fire permanently on a parked car.
  targets = [
    {
      name = "hsb1";
      url = "http://100.64.0.7:8123";
      tokenVar = "HA_TOKEN_HSB1";
      witness = "binary_sensor.model_x_markus_status";
      budgetEntity = "counter.tesla_x_month";
      budgetLimit = 1920; # 80% of the Model X's 2400/month cap
    }
    {
      name = "hsb8";
      url = "http://100.64.0.3:8123";
      tokenVar = "HA_TOKEN_HSB8";
      witness = "binary_sensor.my_status";
      budgetEntity = "counter.tesla_y_month";
      budgetLimit = 480; # 80% of the Model Y's 600/month cap
    }
    {
      # No Tesla integration here yet (OPS-80 — needs the in-laws present). Still
      # worth polling: this is the only thing that would notice hsb9's Home
      # Assistant being down at all.
      name = "hsb9";
      url = "http://100.64.0.12:8123";
      tokenVar = "HA_TOKEN_HSB9";
    }
  ];

  # csb1's hausv-alerts runs every 5 min; three missed runs before we call it
  # stopped, so a slow cycle or a brief reboot does not page anyone.
  peers = [
    {
      name = "csb1";
      address = "100.64.0.4";
      port = 9107;
      maxAgeSeconds = 15 * 60;
    }
  ];

  # OPS-115. hsb1's Node-RED publishes a retained timestamp every 60s THROUGH the
  # csb0 broker, so this heartbeat traverses exactly the hop a Telegram /zufahrt
  # takes and goes stale for the same reasons a real command would be dropped.
  #
  # 127.0.0.1 because the broker is a container on this host, published on
  # loopback for precisely this (see hosts/csb0/docker/docker-compose.yml). No
  # DNS, no TLS, no tailscaled -- the check must not share a dependency with the
  # failure it is meant to catch.
  #
  # 10 min = ten missed publishes. Long enough that a Node-RED redeploy or a
  # brief broker restart does not page anyone; short enough that the two-day
  # silence of 2026-07-29 becomes a 10-minute one.
  smarthomeLinks = [
    {
      name = "hsb1 smart-home link";
      host = "127.0.0.1";
      port = 1883;
      topic = "scom/jhw22/heartbeat/hsb1";
      maxAgeSeconds = 10 * 60;
    }
  ];

  # OPS-1090. Every server proves once a day at 09:00 that its emergency user can log in by
  # password and become root, and answers on the tailnet with its time stamps. The list comes
  # with csb0's own switch, which is the last one of the rollout. `console`: Netcup servers,
  # where the login through the provider's console is tested as well.
  emergencyLogins = lib.optionals config.nixcfg.emergencyLogin.enable (
    map (host: host // { port = 9108; }) [
      {
        name = "hsb0";
        address = "100.64.0.6";
        console = false;
      }
      {
        name = "hsb1";
        address = "100.64.0.7";
        console = false;
      }
      {
        name = "hsb8";
        address = "100.64.0.3";
        console = false;
      }
      {
        name = "hsb9";
        address = "100.64.0.12";
        console = false;
      }
      {
        name = "csb0";
        address = "100.64.0.8";
        console = true;
      }
      {
        name = "csb1";
        address = "100.64.0.4";
        console = true;
      }
    ]
  );

  # OPS-485. The physical servers answer with the warnings of their smartd
  # (modules/shared/smartd.nix). Virtual servers have no disks to watch.
  diskHosts = map (host: host // { port = 9109; }) [
    {
      name = "hsb0";
      address = "100.64.0.6";
    }
    {
      name = "hsb1";
      address = "100.64.0.7";
    }
    {
      name = "hsb8";
      address = "100.64.0.3";
    }
    {
      name = "hsb9";
      address = "100.64.0.12";
    }
  ];

  # OPS-284. Every server answers with the free space of its pools and disks
  # (modules/shared/free-space.nix), and the two Macs as well (modules/uzumaki/free-space.nix). `floors`: percent that must stay free. A disk named here must
  # be there; one that is not named has the usual limit of 15 %.
  spaceHosts = map (host: host // { port = 9110; }) [
    {
      name = "hsb0";
      address = "100.64.0.6";
      floors = {
        zroot = 15;
        "/boot" = 15;
      };
    }
    {
      name = "hsb1";
      address = "100.64.0.7";
      floors = {
        zroot = 15;
        "/boot" = 15;
        media = 5;
        # Full by design: tm-watch keeps the two Time Machine budgets, which leave 5 % (tm-caps.nix).
        tm = 3;
      };
    }
    {
      name = "hsb8";
      address = "100.64.0.3";
      floors = {
        zroot = 15;
        "/boot" = 15;
      };
    }
    {
      name = "hsb9";
      address = "100.64.0.12";
      floors."/" = 15;
    }
    {
      name = "csb0";
      address = "100.64.0.8";
      floors = {
        zroot = 15;
        "/boot" = 15;
      };
    }
    {
      name = "csb1";
      address = "100.64.0.4";
      floors = {
        zroot = 15;
        "/boot" = 15;
      };
    }
    # 5 % of these disks are 93 GiB. From 100 GiB down the Mac collects its Nix store by itself.
    {
      name = "mbp2606";
      address = "100.64.0.13";
      sleeps = true;
      floors.Data = 5;
    }
    {
      name = "mbp2607";
      address = "100.64.0.14";
      sleeps = true;
      floors.Data = 5;
    }
  ];

  # paho-mqtt only for the OPS-115 probe. Everything else here is stdlib on
  # purpose; a protocol implementation is the one place where hand-rolling the
  # bytes would be worse than the dependency.
  pollerPython = pkgs.python3.withPackages (ps: [ ps.paho-mqtt ]);

  poller = fleetLib.mkPoller {
    name = "ops-alerts";
    checks = ./ops-alerts-checks.py;
    substitutions = {
      TARGETS_JSON = builtins.toJSON targets;
      PEERS_JSON = builtins.toJSON peers;
      SMARTHOME_LINKS_JSON = builtins.toJSON smarthomeLinks;
      EMERGENCY_LOGINS_JSON = builtins.toJSON emergencyLogins;
      DISK_HOSTS_JSON = builtins.toJSON diskHosts;
      SPACE_HOSTS_JSON = builtins.toJSON spaceHosts;
    };
  };
in
{
  nixcfg.fleetAlerts.heartbeat = {
    enable = true;
    statePath = "/var/lib/ops-alerts/state.json";
    tailnetAddress = "100.64.0.8";
  };

  systemd.services.ops-alerts = {
    description = "Fleet alert poller — watch all HA instances, report to Telegram (OPS-104)";
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${pollerPython}/bin/python3 ${poller}/checks.py";
      # HA tokens + Telegram credentials. systemd reads this directly, so the
      # values never pass through a shell or a command line.
      # Second file adds MQTT_USER / MQTT_PASS for the OPS-115 broker probe. Kept
      # as a separate agenix secret rather than merged into the poller's own env
      # so the broker credential kicks around in exactly one place and can be
      # rotated without touching the HA tokens.
      EnvironmentFile = [
        config.age.secrets.csb0-ops-alerts-env.path
        config.age.secrets.mqtt-csb0.path
      ];
      StateDirectory = "ops-alerts";
      StateDirectoryMode = "0700";
      # 0 = clean, 1 = problems found (both are a successful RUN); 2 = could not
      # deliver, which must fail the unit so it is visible in systemctl --failed.
      SuccessExitStatus = [
        0
        1
      ];
      PrivateTmp = true;
      ProtectHome = true;
      ProtectSystem = "strict";
      NoNewPrivileges = true;
      # Above the sum of all probe timeouts, so that a run in which nothing answers still reports.
      TimeoutStartSec = "480";
    };
  };

  systemd.timers.ops-alerts = {
    description = "Fleet alert poller schedule (OPS-104)";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      # 15 min: fast enough that a dead integration is caught within the hour,
      # slow enough to stay quiet.
      OnCalendar = "*:0/15";
      # Not immediately at boot — the network and tailnet must come up first, or
      # the first run reports the entire fleet down.
      OnBootSec = "5min";
      RandomizedDelaySec = "60";
      Persistent = true;
    };
  };
}
