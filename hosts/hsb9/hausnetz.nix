# HNET-842: local Hausnetz instance. hsb9-home proxies 8378 to this service on 8377.
{
  config,
  pkgs,
  inputs,
  secretPath,
  ...
}:
let
  guard = pkgs.writeShellApplication {
    name = "hausnetz-tailnet-guard";
    runtimeInputs = [ pkgs.iptables ];
    text = builtins.readFile ../hsb8/hausnetz-tailnet-guard.sh;
  };
in
{
  imports = [
    inputs.hausnetz-hsb8.nixosModules.default
    ../../modules/hausnetz-version
    ./hausnetz-car.nix
    ./hausnetz-energy.nix
  ];

  services.hausnetz = {
    enable = true;
    listen = "0.0.0.0:8377";
    allowFrom = [
      "127.0.0.1/32"
      "::1/128"
      "172.18.0.0/16"
    ];
    allowedHosts = [ "hsb9.lan" ];
    hostCheck = "enforce";
    firewallInterfaces = [ "br-+" ];
    discovery = {
      # HNET-842: Home Assistant shares UDP 5353 through SO_REUSEADDR.
      openFirewallMdns = true;
      openFirewallSsdp = true;
      mdnsInterfaces = [ "enp0s10" ];
      ssdpInterfaces = [ "enp0s10" ];
      leasesFile = null;
      passive = false;
    };
    starlink = false;
    shellyHeal = {
      mode = "off";
      mqttPresence = false;
    };
    energy.enable = true;
    # Home Assistant on this host, to read values. Without car.controlTokenFile hausnetz has no way to send a command (T152).
    homeAssistant = {
      url = "http://127.0.0.1:8123";
      tokenFile = config.age.secrets.hsb9-hausnetz-ha-token.path;
    };
  };

  age.secrets.hsb9-hausnetz-ha-token = {
    file = secretPath "hsb9-hausnetz-ha-token.age";
    mode = "400";
  };

  nixcfg.hausnetzVersion = {
    enable = true;
    source = inputs.hausnetz-hsb8;
    inherit (inputs) nixpkgs;
    repository = "/home/mba/hausnetz-version/hausnetz.bundle";
  };

  systemd.services.hausnetz = {
    requires = [ "hausnetz-tailnet-guard.service" ];
    after = [ "hausnetz-tailnet-guard.service" ];
    serviceConfig = {
      MemoryMax = "512M";
      CPUQuota = "50%";
      Nice = 10;
    };
  };

  systemd.services.hausnetz-tailnet-guard = {
    description = "Close Hausnetz ports on the tailnet (HNET-842)";
    wantedBy = [ "multi-user.target" ];
    after = [ "network-pre.target" ];
    before = [ "hausnetz.service" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = "${guard}/bin/hausnetz-tailnet-guard start";
      ExecStop = "${guard}/bin/hausnetz-tailnet-guard stop";
    };
  };

  # HNET-842: keep the source for this generation and bind 8378 before Tailscale is up.
  system.extraDependencies = [ inputs.hausnetz-hsb8.outPath ];
  boot.kernel.sysctl."net.ipv4.ip_nonlocal_bind" = 1;
  nixcfg.composeStack.extraAfter = [ "systemd-sysctl.service" ];

  environment.etc."hsb9-home-hausnetz.conf".source = ./docker/hsb9-home-hausnetz.conf;
  nixcfg.composeStack.extraRestartTriggers = [ ./docker/hsb9-home-hausnetz.conf ];
}
