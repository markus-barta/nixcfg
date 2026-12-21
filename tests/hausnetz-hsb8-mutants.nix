# OPS-506: change the merged hsb8 configuration in one place at a time. The named check in
# hausnetz-hsb8-eval.nix must turn false, and every check there needs at least one such case.
let
  flake = builtins.getFlake ("git+file://" + toString ../.);
  lib = flake.inputs.nixpkgs.lib;
  # NIX-348 needs a revision even to select a host; local edits use HEAD as a fixture (compose-stack-eval.nix).
  evaluated =
    if flake ? rev then
      flake
    else
      (import ../flake.nix).outputs (
        flake.inputs
        // {
          self = flake // {
            rev = lib.removeSuffix "-dirty" flake.dirtyRev;
          };
        }
      );
  hsb8 = evaluated.nixosConfigurations.hsb8;
  checksOf = import ./hausnetz-hsb8-eval.nix;
  inherit (lib) mkForce;

  spec = hsb8.config.nixcfg.composeStack.spec;
  inherit (spec.services) hsb8-home;
  service = name: change: {
    nixcfg.composeStack.spec = mkForce (
      spec
      // {
        services = spec.services // {
          ${name} = spec.services.${name} // change;
        };
      }
    );
  };
  home = service "hsb8-home";
  ports = list: home { ports = [ "80:80" ] ++ list; };
  lan = "192.168.1.100:8378:8378";
  tailnet = "100.64.0.3:8378:8378";
  hausnetz = options: { services.hausnetz = options; };
  proxyWith = text: {
    environment.etc."hsb8-home-hausnetz.conf".source = mkForce (
      builtins.toFile "hsb8-home-hausnetz.conf" (
        builtins.readFile ../hosts/hsb8/docker/hsb8-home-hausnetz.conf + text
      )
    );
  };

  mutants = {
    enabled = [ (hausnetz { enable = mkForce false; }) ];
    emptySite = [ (hausnetz { seed = mkForce ../flake.nix; }) ];
    sourceKept = [ { system.extraDependencies = mkForce [ ]; } ];
    limits = [ { systemd.services.hausnetz.serviceConfig.MemoryMax = mkForce "2G"; } ];
    sweepOn = [ (hausnetz { probe = mkForce false; }) ];
    webCheckOn = [ (hausnetz { discovery.webCheck = mkForce false; }) ];
    leasesCopied = [ (hausnetz { discovery.leasesFile = mkForce null; }) ];
    listenersOnLanOnly = [
      (hausnetz {
        discovery.mdnsInterfaces = mkForce [
          "enp2s0f0"
          "tailscale0"
        ];
      })
      (hausnetz { discovery.openFirewallMdns = mkForce false; })
      (hausnetz { discovery.openFirewallSsdp = mkForce false; })
      { networking.firewall.allowedUDPPorts = [ 5353 ]; }
      { networking.firewall.interfaces.tailscale0.allowedUDPPorts = [ 1901 ]; }
    ];

    # Point 2: LAN and tailnet address only, and neither may take the front page down.
    publishedAddresses = map ports [
      [ ]
      [ lan ]
      [ tailnet ]
      [ "8378:8378" ]
      [ "0.0.0.0:8378:8378" ]
      [ "[::]:8378:8378" ]
      [
        lan
        tailnet
        "8378:8378"
      ]
      [
        lan
        "100.64.0.6:8378:8378"
      ]
      [
        "192.168.1.100:8378:8377"
        tailnet
      ]
    ];
    onlyHomePublishes = [
      (service "mosquitto" {
        ports = [
          "1883:1883"
          "8378:8378"
        ];
      })
      (service "restic-cron-hetzner" { ports = [ "0.0.0.0:8377:8377" ]; })
    ];
    bindsBeforeTailnet = [
      { boot.kernel.sysctl."net.ipv4.ip_nonlocal_bind" = mkForce 0; }
      { nixcfg.composeStack.extraAfter = mkForce [ ]; }
    ];
    proxyReachesHost = [ (home { extra_hosts = [ ]; }) ];
    ownServerFile = [
      { nixcfg.composeStack.extraRestartTriggers = mkForce [ ]; }
      (home { volumes = lib.init hsb8-home.volumes; })
      { environment.etc."hsb8-home-hausnetz.conf".source = mkForce ../modules/files/hostdash-nginx.conf; }
    ];
    frontPageUntouched = [
      {
        environment.etc."hostdash-nginx.conf".source = mkForce ../hosts/hsb8/docker/hsb8-home-strom.conf;
      }
      (home {
        volumes = hsb8-home.volumes ++ [
          "/etc/hsb8-home-hausnetz.conf:/etc/nginx/hostdash-extra/hausnetz.conf:ro"
        ];
      })
      (home { volumes = builtins.filter (v: !(lib.hasInfix "strom.conf" v)) hsb8-home.volumes; })
    ];
    noNewName = [
      {
        services.adguardhome.settings.user_rules = [ "||hausnetz.lan^$dnsrewrite=NOERROR;A;192.168.1.100" ];
      }
      { networking.hosts."192.168.1.100" = [ "hausnetz.lan" ]; }
    ];

    # Point 3: 8377 for the container bridge only.
    firewallOn = [ { networking.firewall.enable = mkForce false; } ];
    bridgeOnly = [
      (hausnetz { firewallInterfaces = mkForce [ ]; })
      (hausnetz { firewallInterfaces = [ "enp2s0f0" ]; })
      (hausnetz { firewallInterfaces = [ "tailscale0" ]; })
      { networking.firewall.allowedTCPPorts = [ 8377 ]; }
      {
        networking.firewall.interfaces.enp2s0f0.allowedTCPPortRanges = [
          {
            from = 8000;
            to = 8999;
          }
        ];
      }
    ];
    proxyPortNotOpened = [ { networking.firewall.allowedTCPPorts = [ 8378 ]; } ];
    onlyLoopbackTrusted = [ { networking.firewall.trustedInterfaces = [ "tailscale0" ]; } ];
    peersAllowed = [
      (hausnetz { allowFrom = [ "100.64.0.0/10" ]; })
      (hausnetz { allowFrom = [ "0.0.0.0/0" ]; })
      (hausnetz {
        allowFrom = mkForce [
          "127.0.0.1/32"
          "::1/128"
        ];
      })
    ];
    hostEnforced = [
      (hausnetz { hostCheck = mkForce "observe"; })
      (hausnetz { allowedHosts = [ "example.org" ]; })
    ];
    tailnetClosedFirst = [
      { systemd.services.hausnetz.requires = mkForce [ ]; }
      { systemd.services.hausnetz.after = mkForce [ "network-online.target" ]; }
      { systemd.services.hausnetz-tailnet-guard.wantedBy = mkForce [ ]; }
      { systemd.services.hausnetz-tailnet-guard.serviceConfig.ExecStart = mkForce "/bin/true"; }
      { systemd.services.hausnetz-tailnet-guard.serviceConfig.RemainAfterExit = mkForce false; }
    ];

    # Point 5: everything that stays off.
    offShellyHealing = [
      (hausnetz { shellyHeal.mode = mkForce "heal"; })
      (hausnetz {
        shellyHeal = {
          mode = mkForce "detect";
          interface = "wlan0";
        };
      })
    ];
    offMqttPresence = [ (hausnetz { shellyHeal.mqttPresence = mkForce true; }) ];
    offStarlink = [ (hausnetz { starlink = mkForce true; }) ];
    offPassiveCapture = [
      (hausnetz { discovery.passive = mkForce true; })
      (hausnetz {
        icmp = "privileged";
        unprivilegedPing = false;
      })
    ];
    offEnergy = [ (hausnetz { energy.enable = mkForce true; }) ];
    offInvoiceReader = [ (hausnetz { energy.enable = mkForce true; }) ];
    offSheets = [ (hausnetz { sheetsDir = "/var/lib/hausnetz-sheets"; }) ];
    offShareOrigin = [ (hausnetz { shareOrigin = "http://100.64.0.3:8378"; }) ];
    offFarbspiel = [
      (hausnetz { lights.farbspiel = "192.168.1.50:8766"; })
      (hausnetz { lights.farbspielLabel = "lamp"; })
    ];
    offOtherSources = [
      (hausnetz { homeAssistant.url = "http://192.168.1.100:8123"; })
      (hausnetz { smarthomeFile = "/var/lib/hausnetz-smarthome/automations.json"; })
      (hausnetz { pictures.enable = true; })
      (hausnetz { extraArgs = [ "--energy" ]; })
    ];
    noSecrets = [
      { age.secrets.hsb0-hausnetz-ha-token.file = ../flake.nix; }
      (hausnetz {
        homeAssistant = {
          url = "http://192.168.1.100:8123";
          tokenFile = "/run/agenix/example";
        };
      })
      { systemd.services.hausnetz.serviceConfig.EnvironmentFile = "/run/agenix/example"; }
    ];
    noHsb0Address = [
      (hausnetz { hostdashSources."hsb0" = "http://192.168.1.99/"; })
      (hausnetz { lights.farbspiel = "192.168.1.101:8766"; })
      (hausnetz { shareOrigin = "http://100.64.0.6:8378"; })
      (hausnetz { allowedHosts = [ "hausnetz.lan" ]; })
      (proxyWith "# http://100.64.0.6:8378")
    ];
    offAutomaticDeployment = [
      { imports = [ ../modules/hausnetz-cd ]; }
      { systemd.timers.hausnetz-cd.timerConfig.OnCalendar = "daily"; }
      (hausnetz { onFailure = [ "notify@%n.service" ]; })
    ];
    noOtherUnits = [ { systemd.services.hausnetz-extra.script = "true"; } ];

    exportBeforeBackup = [
      { systemd.timers.hausnetz-export.timerConfig.OnCalendar = mkForce "*-*-* 02:29:00"; }
      { systemd.timers.hausnetz-export.wantedBy = mkForce [ ]; }
      (service "restic-cron-hetzner" {
        environment = spec.services.restic-cron-hetzner.environment // {
          CRON_BACKUP_EXPRESSION = "30 1 * * *";
        };
      })
    ];
    exportInBackup = [
      {
        systemd.services.hausnetz-export.serviceConfig.WorkingDirectory = mkForce "/run/hausnetz-export";
      }
    ];
  };

  survives =
    check: index: module:
    lib.optional (checksOf (hsb8.extendModules { modules = [ module ]; })).${check}
      "${check} #${toString index}";
in
{
  # The unchanged configuration passes every check and every module assertion.
  baseline = builtins.attrNames (lib.filterAttrs (_: passed: !passed) (checksOf hsb8));
  assertions = map (a: a.message) (builtins.filter (a: !a.assertion) hsb8.config.assertions);
  uncovered = lib.subtractLists (builtins.attrNames mutants) (builtins.attrNames (checksOf hsb8));
  survivors = lib.concatLists (
    lib.mapAttrsToList (check: list: lib.concatLists (lib.imap1 (survives check) list)) mutants
  );
  count = lib.length (lib.concatLists (builtins.attrValues mutants));
  exportScript = hsb8.config.systemd.services.hausnetz-export.script;
  spec = hsb8.config.nixcfg.composeStack.renderedSpec;
}
