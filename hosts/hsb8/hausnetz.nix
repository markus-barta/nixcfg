# OPS-506: hausnetz for the parents' network (ww87, 192.168.1.0/24). An instance of its own: own pin
# (flake input hausnetz-hsb8), an empty state directory and nothing shared with hsb0. RUNBOOK § hausnetz.
# Browser -> nginx in hsb8-home on port 8378 (docker/hsb8-home-hausnetz.conf) -> this service on 8377.
{ pkgs, inputs, ... }:
let
  guard = pkgs.writeShellApplication {
    name = "hausnetz-tailnet-guard";
    runtimeInputs = [ pkgs.iptables ];
    text = builtins.readFile ./hausnetz-tailnet-guard.sh;
  };
in
{
  imports = [
    inputs.hausnetz-hsb8.nixosModules.default
    ../../modules/hausnetz-version
    ./hausnetz-car.nix
    ./hausnetz-energy.nix
  ];

  # HNET-842: the workstation supplies the bundle for releases by command.
  nixcfg.hausnetzVersion = {
    enable = true;
    source = inputs.hausnetz-hsb8;
    inherit (inputs) nixpkgs;
    repository = "/home/mba/hausnetz-version/hausnetz.bundle";
    deployLock = "/run/hsb8-deploy.lock";
  };

  # Options: hausnetz@4fdb7781 nix/module.nix. No login, as on hsb0; seed stays null (empty site).
  services.hausnetz = {
    enable = true;
    listen = "0.0.0.0:8377";
    # Every other TCP peer gets 403. 172.18.0.0/16 is docker_default on hsb8 (measured 2026-12-21),
    # the bridge nginx dials from. If Docker ever recreates it with another subnet, 8378 answers 403.
    allowFrom = [
      "127.0.0.1/32"
      "::1/128"
      "172.18.0.0/16"
    ];
    # Literal addresses always pass the Host check; hsb8.lan is this server's existing name.
    allowedHosts = [ "hsb8.lan" ];
    hostCheck = "enforce";
    # host.docker.internal is docker0's address, but nginx's packets arrive on its own bridge (br-*).
    firewallInterfaces = [ "br-+" ];
    hostdashSources."hsb8" = "http://192.168.1.100/";
    discovery = {
      # On: sweep, ARP table, web check and, as on hsb0, AdGuard's leases through the module's root copy
      # unit (all module defaults), plus the two listeners. Home Assistant also listens on UDP 5353:
      # both set SO_REUSEADDR, so Linux lets them share the port and gives each its own copy of every
      # multicast answer. Unicast stays with Home Assistant's more specific 192.168.1.100 socket.
      openFirewallMdns = true;
      openFirewallSsdp = true;
      mdnsInterfaces = [ "enp2s0f0" ];
      passive = false; # no ARP/DHCP capture, so no CAP_NET_RAW
    };
    # HNET-842: Energy and the confined invoice reader on its own Unix socket.
    energy.enable = true;
    # Off here (T143 also checks sheets, share origin, Smarthome, Farbspiel and pictures).
    starlink = false; # DSL through the Fritz!Box, no dish
    shellyHeal = {
      mode = "off";
      mqttPresence = false;
    };
  };

  systemd.services.hausnetz = {
    # Never listen before the tailnet is closed.
    requires = [ "hausnetz-tailnet-guard.service" ];
    after = [ "hausnetz-tailnet-guard.service" ];
    serviceConfig = {
      MemoryMax = "512M";
      CPUQuota = "50%";
      Nice = 10;
    };
  };

  # allowFrom only answers 403; this closes the port itself on tailscale0. Independent of firewall reloads.
  systemd.services.hausnetz-tailnet-guard = {
    description = "Close hausnetz's own ports on the tailnet (OPS-506)";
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

  # hsb8 has no key for the private repository. The source is copied to this store once per pin; keep it
  # through garbage collection for as long as a generation uses it.
  system.extraDependencies = [ inputs.hausnetz-hsb8.outPath ];

  # Same boot race as OPS-521 on hsb0: hsb8-home publishes 8378 on 100.64.0.3, and at boot dockerd restores the
  # container before tailscaled has set that address. With the default 0 the bind fails and hsb8-home comes up
  # without any network, LAN page included. With 1 Docker binds at once and the tailnet port answers as soon as
  # the address appears. Side effect: a service bound to a wrong IPv4 address no longer fails at bind time.
  boot.kernel.sysctl."net.ipv4.ip_nonlocal_bind" = 1;
  # The same guarantee during a switch: the setting is live before compose recreates hsb8-home.
  nixcfg.composeStack.extraAfter = [ "systemd-sysctl.service" ];

  environment.etc."hsb8-home-hausnetz.conf".source = ./docker/hsb8-home-hausnetz.conf;
  nixcfg.composeStack.extraRestartTriggers = [ ./docker/hsb8-home-hausnetz.conf ];

  # Restic already reads /var/lib at 02:30. This adds a verified export, which also holds what hausnetz still
  # has only in memory (hsb0: OPS-1051). 01:50 exists on every day, 02:20 does not when summer time starts.
  systemd.tmpfiles.rules = [ "d /var/lib/hausnetz-export 0700 root root - -" ];
  systemd.services.hausnetz-export = {
    description = "Save a verified Hausnetz export for Restic";
    after = [ "hausnetz.service" ];
    path = [
      pkgs.coreutils
      pkgs.curl
      pkgs.unzip
    ];
    serviceConfig = {
      Type = "oneshot";
      User = "root";
      UMask = "0077";
      WorkingDirectory = "/var/lib/hausnetz-export";
      TimeoutStartSec = "3min";
    };
    script = ''
      set -euo pipefail
      export LC_ALL=C
      tmp=$(mktemp .partial.XXXXXXXX)
      trap 'unlink "$tmp"' EXIT
      curl --disable --fail --max-time 120 --silent --show-error --noproxy '*' \
        --output "$tmp" http://127.0.0.1:8377/api/export
      unzip -t "$tmp" >/dev/null
      # Restic cannot filter individual members if the export format changes.
      members=$(unzip -Z1 "$tmp")
      if [[ "$members" == *fritzbox-source.json* || "$members" == *ai-assist.json* ||
            "$members" == *.fritzbox-source-* || "$members" == *.ai-assist-* ]]; then
        echo "Refusing Hausnetz export containing a login file" >&2
        exit 1
      fi

      stamp=$(date -u +%Y%m%dT%H%M%SZ)
      dest="hausnetz-export-$stamp.zip"
      [[ ! -e "$dest" ]]
      mv "$tmp" "$dest"
      trap - EXIT

      # Fixed-width UTC names sort oldest first. Prune only after publication.
      archives=(hausnetz-export-????????T??????Z.zip)
      for ((i = 0; i < ''${#archives[@]} - 7; i++)); do
        unlink "''${archives[i]}"
      done
    '';
  };
  systemd.timers.hausnetz-export = {
    description = "Daily Hausnetz export before Restic";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 01:50:00";
      Persistent = true;
      Unit = "hausnetz-export.service";
    };
  };
}
