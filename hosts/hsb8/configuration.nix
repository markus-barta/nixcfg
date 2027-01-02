# hsb8 server - Parents' home automation server
{
  pkgs,
  lib,
  config,
  inputs,
  # OPS-846: always passed by the module system (flake commonArgs, private nixcfg-secrets
  # input). A direct import (tests) must pass stubs; these defaults only explain that.
  secretPath ? (
    rel:
    throw "OPS-846: secretPath comes from flake commonArgs; pass a stub when importing this file directly (${rel})"
  ),
  secretsDir ? throw "OPS-846: secretsDir comes from flake commonArgs; pass a stub when importing this file directly",
  ...
}:
let
  hostdashPharos = import ../../lib/hostdash-pharos.nix {
    host = "hsb8";
    baseSpec = import ./docker/compose-spec.nix;
    exporter = inputs.hostdash.packages.${pkgs.stdenv.hostPlatform.system}.exporter or null;
    selected = [ "hsb8" ];
  };
  hostdashBaseHsb8 = inputs.hostdash.packages.${pkgs.stdenv.hostPlatform.system}.hsb8;
  hostdashHsb8 = pkgs.runCommand "hostdash-hsb8-with-manifest" { } ''
    mkdir -p "$out/share/hostdash-hsb8"
    cp -R ${hostdashBaseHsb8}/share/hostdash-hsb8/. "$out/share/hostdash-hsb8/"
    cp ${config.services.hostdash.manifest.source} "$out/share/hostdash-hsb8/manifest.json"
  '';

  # ============================================================================
  # DNS ALLOWLIST - Domains that bypass ad-blocking
  # ============================================================================
  # Add domains here that need to be whitelisted for devices to function
  # Format: "@@||domain.example.com^" (AdGuard Home allowlist syntax)
  # Source: AdGuard query logs for each device IP
  # Usage: grep '<device-ip>' querylog.json | jq -r '.QH' | sort -u
  # ============================================================================
  dnsAllowlist = [
    # No devices require allowlisting yet
    # Add entries here as needed when smart home devices are deployed
  ];

  # ============================================================================
  # LOCATION CONFIGURATION
  # ============================================================================
  # Set location before deploying:
  # - "jhw22" = Markus' home (192.168.1.1 gateway, uses hsb0 DNS)
  # - "ww87"  = Parents' home (192.168.1.1 gateway, runs local AdGuard DNS)
  location = "ww87"; # Deployed to parents' home

  # Location-specific network settings
  gatewayIP =
    # Both sites route via .1 today. jhw22 was the Fritz!Box at .5 until the
    # Starlink/Omada migration; returning hsb8 home on .5 would have left it
    # without a route (fixed 2026-08-07, dormant branch — hsb8 is at ww87).
    if location == "jhw22" then
      "192.168.1.1" # Markus' home: TP-Link Omada
    else
      "192.168.1.1"; # Parents' home: Fritz!Box

  dnsServers =
    if location == "jhw22" then
      [
        "192.168.1.99" # Markus' home: miniserver99 (AdGuard Home)
        "1.1.1.1" # Cloudflare fallback
      ]
    else
      [
        "127.0.0.1" # Parents' home: Local AdGuard Home
        "1.1.1.1" # Cloudflare fallback
      ];

  # AdGuard Home enabled only at parents' home
  enableAdGuard = location == "ww87";
in
{
  imports = [
    ../../modules/kernel-pin.nix
    ../../modules/kernel-cve-guard.nix
    ../../modules/hostdash-status.nix # OPS-775 — same-origin board evidence
    ../../modules/adguard-users-secret.nix # OPS-372 — runtime-only admin verifier
    ../../modules/shared/compose-stack # OPS-116 — containers reconciled at switch
    ../../modules/shared/pq-age-identity.nix # OPS-841 — post-quantum hybrid age identity (phase C0)
    ../../modules/shared/smartd.nix # OPS-485 — SMART disk-health monitoring (bare metal)
    ./hardware-configuration.nix
    ./disk-config.zfs.nix
    ./pixdcon-tailnet.nix # OPS-1126 — who may open the picture page over Tailscale
    ./hausnetz.nix # OPS-506 — network map of the parents' house, own pin and state
    ../../modules/uzumaki # Consolidated module: fish, zellij, stasysmo
    # nixfleet-agent is now loaded via flake input (inputs.nixfleet.nixosModules.nixfleet-agent)

    # INSPR-73 (2026-05-04): system-side ssh-authorized — see the
    # inspr.ssh.authorized.users.{mba,gb} block further down. force=true
    # for both because hsb8 hokage-injects external operator keys we do
    # NOT want admitted on this private/family server. Multi-user: mba
    # gets the personalHosts preset (legacy + 2 ed25519s); gb gets the
    # gerhardOnly preset (Gerhard's RSA-3072 personal key).
    inputs.inspr-modules.nixosModules.ssh-authorized
    ../../modules/shared/ssh-authorized-nixos.nix
  ];

  fleet.kernelPin.enable = true; # OPS-617: pin the fixed kernel.
  fleet.kernelCveGuard.enable = true; # OPS-617: guard against vulnerable kernels.

  # OPS-617: unattended-reboot insurance (offsite, often nobody on site). A
  # kernel panic, a hard lockup (NMI watchdog) or an RCU stall reboots the box
  # after 10 s instead of hanging until someone power-cycles it. The iTCO
  # hardware watchdog is disabled by this Mac mini's firmware, so there is no
  # hardware watchdog to arm.
  boot.kernelParams = [
    "panic=10"
    "nmi_watchdog=panic"
    "sysctl.kernel.panic_on_rcu_stall=1"
  ];

  # OPS-116 — the container stack, rendered from Nix into the closure.
  #
  # 🟡 reconcile = false while this host is prepared: the spec lands in /etc and
  # can be diffed against the running stack, but switch does NOT run
  # `compose up -d`. Flip to true only when the cutover is intended.
  #
  # 🔴 project must stay "docker" — named volumes are prefixed with it.
  nixcfg.composeStack = {
    enable = true;
    project = "docker";
    stackName = "hsb8";
    # 🟢 CUT OVER 2026-08-01 (OPS-123).
    reconcile = true;
    # OPS-53: the restic-cron service builds from ./restic-cron and binds its
    # scripts relatively — without this the build context resolves against the
    # /nix/store compose-file dir ("path /nix/store/restic-cron not found").
    projectDirectory = "/home/mba/Code/nixcfg/hosts/hsb8/docker";
    postRecreate = [ "hsb8-home" ];
    extraRestartTriggers = [
      hostdashHsb8
      ../../modules/files/hostdash-nginx.conf
      ./docker/hsb8-home-strom.conf
    ];
    # OPS-1184: `sudo container-version put pixdcon TAG@sha256:DIGEST` brings a new version, without a change here.
    versions.pixdcon = {
      data = [ "/var/lib/pixdcon" ];
      # An image that doesn't know PIXDCON2_MQTT_CONTROL would take commands from the broker, so it must never start (OPS-1159).
      accept = ''
        docker run --rm --network none --entrypoint grep "$1" -rlF PIXDCON2_MQTT_CONTROL /app/src >/dev/null
      '';
      check = ''
        curl -fsS -m 5 http://192.168.1.100:8080/ | grep -F '<title>pixdcon' >/dev/null
        docker logs pixdcon 2>&1 | grep -F "No commands over MQTT (PIXDCON2_MQTT_CONTROL)" >/dev/null
      '';
    };
    # Safe HERE: all 5 project-docker containers are declared in the spec
    # (verified live) — reaps the retired watchtower container.
    removeOrphans = true;
    autoUpdate.enable = true;
    autoUpdate.backup.enable = true;
    # OPS-430: these images still trust a root that was withdrawn after they were built. Drop a name
    # once its image is newer; scripts/container-root-check.py in the ops repository looks into images.
    hostRootCertificates.services = [ "restic-cron-hetzner" ];
    # OPS-430 (eMudhra): Home Assistant's own certifi bundle still trusts "emSign ECC Root CA - G3"
    # (upstream image, certifi < 2026.10.19). Mount the system bundle, which no longer trusts the
    # OPS-424 eMudhra roots, read-only over it. The source is the bundle's immutable store path: a bundle change
    # re-renders the compose file and recreates the container instead of pinning a stale inode.
    # The target follows the image's Python (3.14 on 2026-10-22). Drop once HA ships certifi >= 2026.10.19.
    spec =
      let
        s = hostdashPharos.spec;
        caBundle = config.environment.etc."ssl/certs/ca-certificates.crt".source;
      in
      s
      // {
        services = s.services // {
          homeassistant = s.services.homeassistant // {
            volumes = s.services.homeassistant.volumes ++ [
              "${caBundle}:/usr/local/lib/python3.14/site-packages/certifi/cacert.pem:ro"
            ];
          };
        };
      };
  };

  # ============================================================================
  # UZUMAKI MODULE CONFIGURATION
  # ============================================================================
  uzumaki = {
    enable = true;
    role = "server";
    ncps.enable = false; # Offsite from hsb0 (lives at ww87, not on home LAN) — hsb0.lan unreachable
  };

  # NOTE: starship and atuin are configured in common.nix (via commonServerModules)

  # Validate location setting
  assertions = [
    {
      assertion = location == "jhw22" || location == "ww87";
      message = "location must be either 'jhw22' (Markus home) or 'ww87' (Parents home). Current: ${location}";
    }
  ];

  # Network configuration with location-specific settings
  networking = {
    defaultGateway = gatewayIP;
    nameservers = dnsServers;
    search = if location == "ww87" then [ "local" ] else [ "lan" ];

    # openresolv defaults to resolv_conf_local_only=YES: as soon as ONE
    # nameserver is on loopback it writes only that one and silently drops the
    # rest. At ww87 that made the 1.1.1.1 fallback in dnsServers dead weight —
    # /etc/resolv.conf held 127.0.0.1 alone, so every lookup on this host
    # depended on the local AdGuard being up. Keep both entries so a
    # not-yet-started (or broken) AdGuard degrades to Cloudflare instead of
    # failing resolution outright — see the tailscale accept-dns note below
    # and OPS-101 for the boot race this class of failure caused.
    resolvconf.extraConfig = "resolv_conf_local_only=NO";

    # Static IP: 192.168.1.100 (same at both locations)
    interfaces.enp2s0f0 = {
      ipv4.addresses = [
        {
          address = "192.168.1.100";
          prefixLength = 24;
        }
      ];
    };

    # Tell NetworkManager to not manage this interface (it's statically configured)
    networkmanager.unmanaged = [ "enp2s0f0" ];

    # Explicitly disable DHCP on this interface
    useDHCP = false;
    interfaces.enp2s0f0.useDHCP = false;

    # Firewall configuration
    firewall = {
      enable = true;
      allowedTCPPorts = [
        80 # HTTP
        443 # HTTPS
        1883 # MQTT (Mosquitto)
        8123 # Home Assistant Web UI
        8883 # MQTT over TLS (future)
      ]
      ++ lib.optionals enableAdGuard [
        53 # DNS (AdGuard Home)
        3000 # AdGuard Home web interface
      ];
      allowedUDPPorts = [
        443 # HTTPS
        41641 # Tailscale WireGuard
      ]
      ++ lib.optionals enableAdGuard [
        53 # DNS (AdGuard Home)
        67 # DHCP (AdGuard Home - if enabled)
      ];
    };
  };

  # AdGuard Home - DNS and DHCP server with ad-blocking (only at parents' home)
  # Based on miniserver99's proven configuration
  # Web interface: http://192.168.1.100:3000
  services.adguardhome = lib.mkIf enableAdGuard {
    usersSecretFile = secretPath "hsb8-adguard-users.age";
    # Existence guard only; hsb8 never decrypts the peer's ciphertext.
    usersSecretPeers = [ "${secretsDir}/hsb0-adguard-users.age" ]; # OPS-846: existence check in the private input
    enable = true;
    host = "0.0.0.0";
    port = 3000;
    mutableSettings = false; # Use declarative configuration
    settings = {
      dns = {
        bind_hosts = [ "0.0.0.0" ];
        port = 53;
        # Use Cloudflare DNS as upstream
        bootstrap_dns = [
          "1.1.1.1"
          "1.0.0.1"
        ];
        upstream_dns = [
          "1.1.1.1"
          "1.0.0.1"
        ];
        # Enable DNS cache
        cache_size = 4194304; # 4MB
        cache_ttl_min = 0;
        cache_ttl_max = 0;
        cache_optimistic = true;
      };

      rewrites = [ ];

      # Custom filtering rules (allowlist + any user-defined rules)
      user_rules = dnsAllowlist;

      # Admin users are injected from the root-only agenix secret at startup.

      dhcp = {
        enabled = true; # DHCP server enabled for ww87
        interface_name = "enp2s0f0";
        dhcpv4 = {
          gateway_ip = "192.168.1.1";
          subnet_mask = "255.255.255.0";
          range_start = "192.168.1.225";
          range_end = "192.168.1.254";
          lease_duration = 86400; # 24 hours
          icmp_timeout_msec = 1000;

          # Add DHCP Option 15 (domain name)
          # Format: "option_code type value"
          # See: https://github.com/AdguardTeam/AdGuardHome/wiki/DHCP
          options = [
            "15 text local"
          ];

          # Static DHCP leases are managed via agenix and loaded at runtime
          # See preStart script below for implementation
          static_leases = [ ];
        };
      };

      # Filtering settings
      filtering = {
        protection_enabled = true;
        filtering_enabled = true;
      };

      # Query log settings
      querylog = {
        enabled = true;
        interval = "2160h"; # 90 days
        size_memory = 1000;
      };

      # Statistics
      statistics = {
        enabled = true;
        interval = "2160h"; # 90 days
      };
    };
  };

  # Static DHCP Leases Management
  # Leases are stored encrypted in git and decrypted at system activation
  systemd.services.adguardhome.preStart = lib.mkIf enableAdGuard (
    lib.mkAfter ''
      leases_dir="/var/lib/private/AdGuardHome/data"
      leases_file="$leases_dir/leases.json"
      install -d "$leases_dir"

      # Read static leases from agenix-decrypted JSON file
      # Agenix automatically decrypts to /run/agenix/<secret-name>
      static_leases_file="/run/agenix/static-leases-hsb8"

      # Validate that the agenix secret file exists
      if [ ! -f "$static_leases_file" ]; then
        echo "ERROR: Static leases file not found at $static_leases_file"
        echo "This should have been decrypted by agenix during activation."
        exit 1
      fi

      # Validate JSON format
      if ! ${pkgs.jq}/bin/jq empty "$static_leases_file" 2>/dev/null; then
        echo "ERROR: Invalid JSON in static leases file: $static_leases_file"
        echo "Use 'agenix -e static-leases-hsb8.age (in the nixcfg-secrets checkout)' to fix the format."
        exit 1
      fi

      # Merge static leases with existing dynamic leases
      tmp="$(mktemp)"

      if [ -f "$leases_file" ]; then
        # Merge: keep dynamic leases, replace/add static leases
        ${pkgs.jq}/bin/jq --argjson static "$(cat "$static_leases_file")" '
          def normalize_mac($mac): ($mac | ascii_downcase);
          def static_entries: $static | map(.mac |= normalize_mac(.));
          def without_static($list):
            ($list // [])
            | map(
                (.mac | ascii_downcase) as $m
                | (.static // false) as $is_static
                | (static_entries | map(.mac) | index($m)) as $idx
                | select($idx == null and ($is_static | not))
              );
          def build_static:
            static_entries | map(. + {static: true, expires: ""});
          {version: (.version // 1), leases: without_static(.leases) + build_static}
        ' "$leases_file" > "$tmp"
      else
        ${pkgs.jq}/bin/jq --argjson static "$(cat "$static_leases_file")" '
          {version: 1, leases: ($static | map(. + {static: true, expires: ""}))}
        ' <<< '{}' > "$tmp"
      fi

      mv "$tmp" "$leases_file"
      echo "✓ Loaded $(${pkgs.jq}/bin/jq '[.leases[] | select(.static == true)] | length' "$leases_file") static DHCP leases"
    ''
  );

  # ============================================================================
  # INSPR-73 (2026-05-04) — Declarative SSH inbound trust (NixOS, multi-user)
  # ============================================================================
  # System-side: inspr-modules nixosModules.ssh-authorized renders into
  # users.users.<u>.openssh.authorizedKeys.keys → /etc/ssh/authorized_keys.d/<u>.
  # Both mba and gb consume from the same shared keyring at
  # modules/shared/ssh-keyring.nix.
  #
  # Security Policy (unchanged):
  # - hsb8 admits ONLY mba (Markus) + gb (Gerhard/father) keys
  # - NO external access (omega/Yubikey) on personal/family servers
  #
  # force = true on both users because hsb8's server-home / hokage profile
  # injects external operator keys we do NOT want admitted on this
  # private/family server. mkForce-wrap drops them. (Defence-in-depth:
  # matches the lib.mkForce posture the previous manual declarations used.)
  #
  # NOTE: hsb8 has NO HM-side ssh-authorized wire-up (unlike the 5
  # workstation-class personal hosts). The HM module only renders for
  # the user it runs as (typically `mba`); the multi-user system-side
  # render via this NixOS module is the right shape for hsb8's mba+gb
  # admittance pattern. If we later want HM-managed ~/.ssh/authorized_keys
  # for mba on hsb8 too, add a `home-manager.users.mba = { ... }` block
  # with the same trust = personalHosts assignment as the other 5 hosts.
  inspr.ssh.authorized = {
    enable = true;
    users.mba = {
      trust = config._inspr.trustPresets.personalHosts;
      force = true;
    };
    users.gb = {
      trust = config._inspr.trustPresets.gerhardOnly;
      force = true;
    };
  };

  # Declarative git config for gb user (Gerhard) - mirrors hokage for mba
  system.activationScripts.gbGitConfig = lib.stringAfter [ "users" ] ''
      if [ -d /home/gb ]; then
        mkdir -p /home/gb/.config/git
        cat > /home/gb/.gitconfig << 'EOF'
    [user]
        name = Gerhard Barta
        email = gerhard@barta.com
    [credential]
        helper = store
    [init]
        defaultBranch = main
    [core]
        editor = nano
    EOF
        chown -R gb:users /home/gb/.config/git
        chmod 600 /home/gb/.gitconfig
      fi
  '';

  # Helper script to enable ww87 location (for moving to parents' home)
  environment.systemPackages = [
    (pkgs.writeScriptBin "enable-ww87" ''
      #!/usr/bin/env bash
      set -euo pipefail

      # ============================================================================
      # enable-ww87 - Switch hsb8 to Parents' Home Configuration
      # ============================================================================
      # This script switches the server to "ww87" location configuration:
      # - Changes gateway from 192.168.1.5 → 192.168.1.1
      # - Enables AdGuard Home (DNS + DHCP server)
      # - Changes search domain from "lan" → "local"
      # - Switches DNS from miniserver99 → local AdGuard
      #
      # DHCP: ENABLED since the ww87 takeover (2026 — hsb8 is the ww87
      # DHCP server; confirmed live 2026-07-04). If relocating to a site
      # with an existing DHCP server, set dhcp.enabled = false FIRST:
      # 1. Edit ~/Code/nixcfg/hosts/hsb8/configuration.nix
      # 2. Change: dhcp.enabled = true → false
      # 3. Run: nixos-rebuild switch --flake ~/Code/nixcfg#hsb8
      # ============================================================================

      NIXCFG_DIR="$HOME/nixcfg"
      CONFIG_FILE="$NIXCFG_DIR/hosts/hsb8/configuration.nix"

      echo "🏠 Enabling ww87 (Parents' Home) Configuration..."
      echo

      # Check if we're already at ww87
      if grep -q 'location = "ww87"' "$CONFIG_FILE"; then
        echo "✅ Already configured for ww87 location!"
        echo
        echo "Current configuration:"
        echo "  - Location: ww87 (Parents' home)"
        echo "  - Gateway: 192.168.1.1"
        echo "  - DNS: 127.0.0.1 (local AdGuard Home)"
        echo "  - Search: local"
        echo
        systemctl is-active adguardhome >/dev/null 2>&1 && echo "  - AdGuard Home: ✅ Running" || echo "  - AdGuard Home: ⚠️  Not running"
        echo
        echo "DHCP: enabled (ww87 takeover, 2026). To disable, edit:"
        echo "  $CONFIG_FILE  (dhcp.enabled = true → false)"
        exit 0
      fi

      # Check current location
      if ! grep -q 'location = "jhw22"' "$CONFIG_FILE"; then
        echo "❌ Error: Unexpected location setting in configuration"
        echo "Expected: location = \"jhw22\""
        echo "Please check: $CONFIG_FILE"
        exit 1
      fi

      cd "$NIXCFG_DIR"

      # Show current git status
      echo "📊 Current git status:"
      git status --short
      echo

      # Change location setting
      echo "🔧 Changing location from jhw22 → ww87..."
      sed -i 's/location = "jhw22"/location = "ww87"/' "$CONFIG_FILE"

      # Verify the change
      if ! grep -q 'location = "ww87"' "$CONFIG_FILE"; then
        echo "❌ Error: Failed to update location setting"
        exit 1
      fi
      echo "✅ Location updated in configuration"
      echo

      # Show the change
      echo "📝 Configuration change:"
      git diff hosts/hsb8/configuration.nix | grep -A2 -B2 "location ="
      echo

      # Apply the configuration FIRST (before committing/pushing)
      echo "🚀 Applying new configuration..."
      echo "This will:"
      echo "  - Enable AdGuard Home (DNS on port 53, Web UI on port 3000)"
      echo "  - Switch gateway to 192.168.1.1"
      echo "  - Use local DNS (127.0.0.1)"
      echo "  - Change search domain to 'local'"
      echo
      echo "⚠️  Network will be reconfigured. You may lose SSH connection briefly."
      echo
      read -p "Press Enter to continue or Ctrl+C to cancel..."
      echo

      nixos-rebuild switch --flake .#hsb8

      echo
      echo "✅ Configuration applied successfully!"
      echo

      # Commit and push AFTER network is reconfigured
      echo "💾 Committing change..."
      git add hosts/hsb8/configuration.nix
      git commit -m "feat(hsb8): enable ww87 location (parents' home)"
      echo

      echo "📤 Pushing to remote..."
      git push
      echo

      echo
      echo "✅ Successfully enabled ww87 configuration!"
      echo
      echo "📡 AdGuard Home Status:"
      systemctl status adguardhome --no-pager | head -5
      echo
      echo "🌐 Network Configuration:"
      ip addr show enp2s0f0 | grep "inet "
      ip route show default
      echo
      echo "🔗 AdGuard Home Web Interface:"
      echo "   http://192.168.1.100:3000"
      echo "   User: admin / Pass: admin"
      echo
      echo "DHCP server: ENABLED (ww87 takeover, 2026)."
      echo "To disable (e.g. before relocating):"
      echo "  1. Edit: $CONFIG_FILE"
      echo "  2. Change: dhcp.enabled = true → false"
      echo "  3. Run: nixos-rebuild switch --flake ~/Code/nixcfg#hsb8"
      echo
      echo "✨ Done! The server is now configured for parents' home."
    '')
  ]
  ++ lib.optionals enableAdGuard (
    with pkgs;
    [
      # Network diagnostic tools
      dig
      tcpdump
      nmap
      # Secret management tools
      rage # Modern age encryption tool (for agenix)
      inputs.agenix.packages.${pkgs.stdenv.hostPlatform.system}.default # agenix CLI
    ]
  );

  # Enable Fwupd for firmware updates
  # https://nixos.wiki/wiki/Fwupd
  services.fwupd.enable = true;

  # Tailscale VPN client (connects to headscale on csb0)
  services.tailscale = {
    enable = true;
    useRoutingFeatures = "client"; # Client mode only
    # Keep the static resolvers (127.0.0.1 local AdGuard + 1.1.1.1). With
    # accept-dns at its default (true), tailscaled REPLACES the whole
    # nameserver list with 100.100.100.100 — the Cloudflare fallback is gone
    # and every lookup depends on tailscaled answering. At boot that races the
    # docker stack: 2026-07-25 this host rebooted, Home Assistant started
    # before the resolver answered, tesla_fleet setup died on a DNS timeout,
    # and a failed setup is never retried — dead for four days (OPS-101).
    # Same pref as hsb9. NOTE: extraUpFlags only applies at `tailscale up`;
    # on an already-authenticated host run `sudo tailscale set
    # --accept-dns=false` once (persists in tailscaled.state).
    extraUpFlags = [ "--accept-dns=false" ];
  };

  # Passwordless sudo for wheel group (required for remote deployment)
  security.sudo-rs.wheelNeedsPassword = false;

  # ============================================================================
  # DOCKER CONFIGURATION
  # ============================================================================
  # Docker for running Home Assistant and related services (gb user)
  # Based on miniserver24 setup: ~/docker/docker-compose.yml
  # ============================================================================

  virtualisation.docker = {
    enable = true;
    enableOnBoot = true;
    autoPrune = {
      enable = true;
      dates = "weekly";
    };
  };

  # Keep a container stopped for its before-update backup available for recovery.
  systemd.services.docker-prune.serviceConfig.ExecStart =
    lib.mkIf config.nixcfg.composeStack.autoUpdate.backup.enable
      (
        lib.mkForce [
          "${lib.getExe config.virtualisation.docker.package} image prune -f"
          "${lib.getExe config.virtualisation.docker.package} builder prune -f"
        ]
      );

  # Add gb user to docker group for container management
  users.users.gb.extraGroups = [ "docker" ];

  # ============================================================================
  # CONSOLE RECOVERY PASSWORD (NIX-198 per-host standardisation, 2026-06-28)
  # ============================================================================
  # Console/KVM login for mba if SSH/Tailscale fails. This hash mirrors the LIVE
  # /etc/shadow value (set via `passwd`), so config == reality and a reinstall
  # reproduces it. Plaintext in 1Password vault "Familie Barta", entry
  # "hsb8 - system login". `mba` still requires a key for SSH.
  # (Replaced an undocumented imperative password that was set 2025-11-22.)
  users.users.mba.initialHashedPassword = lib.mkForce null;
  users.users.mba.hashedPasswordFile = config.age.secrets.hsb8-recovery-password.path;

  # OPS-1090: emergency user `sos` with a password of its own, tested every day.
  # Enabled on the third host of the rollout, after csb1.
  nixcfg.emergencyLogin = {
    enable = true;
    tailnetAddress = "100.64.0.3";
    lanNetworks = [ "192.168.1.0/24" ]; # the parents' house
  };

  # Docker stack (NIX-230): migrating from gb-user-owned
  # the retired /home/gb/docker/docker-compose.yml (now gone) to the managed
  # hosts/hsb8/docker/docker-compose.yml (homeassistant, mosquitto,
  # watchtower + fleetcom-agent, pharos-beacon). Data at /srv/hsb8/mounts.
  # See hsb8-stack.service below (gated on the NIX-237 cutover marker).
  # - Watchtower for automatic updates
  #
  # Note: Docker Compose setup must be configured manually by gb user
  # Reference: miniserver24:/home/mba/docker/

  # ============================================================================
  # BLUETOOTH SUPPORT (for Home Assistant)
  # ============================================================================
  hardware.bluetooth = {
    enable = true;
    powerOnBoot = true;
  };
  services.blueman.enable = false; # No GUI needed on server

  # ============================================================================
  # HOKAGE MODULE CONFIGURATION
  # ============================================================================
  # Using external hokage consumer pattern from github:pbek/nixcfg
  # This provides server-home role with explicit configuration
  # ============================================================================

  hokage = {
    catppuccin.enable = false; # Use Tokyo Night theme instead
    hostName = "hsb8";
    userLogin = "mba"; # Primary user for hokage
    userNameLong = "Markus Barta"; # Full name (prevents "Patrizio Bekerle" default)
    userNameShort = "Markus"; # Short name
    userEmail = "markus@barta.com"; # Email (used by git config)
    role = "server-home"; # Explicit role (replaces serverMba mixin)
    useInternalInfrastructure = false; # Not using pbek's infrastructure
    useSecrets = true; # Using agenix secrets for static DHCP leases
    useSharedKey = false; # Not using shared SSH keys
    zfs.enable = true; # Enable ZFS support
    zfs.hostId = "cdbc4e20"; # ZFS host ID (required)
    audio.enable = false; # No audio on server
    programs.git.enableUrlRewriting = false; # No internal git rewrites
    # Point nixbit to Markus' repository (not pbek's default)
    programs.nixbit.repository = "https://github.com/markus-barta/nixcfg.git";
    # NOTE: atuin disabled in common.nix (via commonServerModules)

    # Multi-user configuration (both mba and gb)
    users = [
      "mba"
      "gb"
    ];
  };

  # NOTE: Starship configured in common.nix (via commonServerModules)

  # Host-specific fish abbreviation override (c instead of cl for clear)
  programs.fish.shellAbbrs.c = "clear";

  # ============================================================================
  # AGENIX SECRETS CONFIGURATION
  # ============================================================================
  # Static DHCP leases: encrypted JSON array in git, decrypted at activation
  # Format: [{"mac": "AA:BB:CC:DD:EE:FF", "ip": "192.168.1.100", "hostname": "device-name"}]
  # Edit with: agenix -e static-leases-hsb8.age (in the nixcfg-secrets checkout)
  # ============================================================================

  age.secrets.static-leases-hsb8 = lib.mkIf enableAdGuard {
    file = secretPath "static-leases-hsb8.age";
    # Agenix creates /run/agenix/static-leases-hsb8 automatically
    # The 'path' attribute is optional and defaults to /run/agenix/<secret-name>
    mode = "444"; # World-readable (not sensitive data, just DHCP assignments)
    owner = "root";
    group = "root";
  };

  # ============================================================================
  # Local /etc/hosts - Privacy-focused hostnames for critical infrastructure
  # ============================================================================
  # Provides fallback DNS resolution when AdGuard Home is unavailable
  # Uses encoded/cryptic hostnames to avoid revealing device details in git
  # ============================================================================
  networking.hosts = {
    # Self-reference - hsb8 itself
    "192.168.1.100" = [
      "hsb8"
      "hsb8.lan"
    ];
    # Critical infrastructure - add more as needed
    # Example format (uncomment and adapt):
    # "192.168.1.99" = [ "hsb0" "hsb0.lan" ];  # DNS/DHCP server
  };

  # ============================================================================
  # NIXFLEET AGENT - Disabled (decommissioned, replaced by FleetCom DSC26-52)
  # ============================================================================
  # age.secrets.nixfleet-token.file = ../../secrets/nixfleet-token.age;

  # services.nixfleet-agent = {
  #   enable = true;
  #   url = "wss://fleet.barta.cm/ws";
  #   interval = 5;
  #   tokenFile = "/run/agenix/nixfleet-token";
  #   repoUrl = "https://github.com/markus-barta/nixcfg.git";
  #   user = "mba";
  #   logLevel = "info";
  #   location = "home";
  #   deviceType = "server";
  # };

  # OPS-841 (PQC phase C0): this host's own ML-KEM-768 + X25519 age identity.
  # Hybrid files for this host also name csb1's recipient for recovery.
  # No secret uses it yet.
  services.pqAgeIdentity.enable = true;

  # Pharos beacon per-host token. Docker Compose reads it as an env_file.
  age.secrets.pharos-beacon-hsb8-env = {
    file = secretPath "pharos-beacon-hsb8-env.age";
    path = "/run/agenix/pharos-beacon-hsb8-env";
    owner = "mba";
    group = "users";
    mode = "0400";
  };

  # Emergency recovery password verifier for users.users.mba.hashedPasswordFile.
  # Root-owned: the consumer is the `users` activation script as root, not a
  # user-level service, so mba has no reason to read its own verifier.
  # MOVE ONLY — password unchanged; the encrypted value is byte-identical to the
  # live /etc/shadow entry, verified before encrypting.
  age.secrets.hsb8-recovery-password = {
    file = secretPath "hsb8-recovery-password.age";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # OPS-53, OPS-1100: off-box restic backups — own key + password (agenix
  # default 0400 root; the container reads via bind. csb0/hsb0 pattern; the
  # explicit mode=444 that broke hsb0 for 7 months is deliberately absent).
  age.secrets.hsb8-restic-ssh-key = {
    file = secretPath "hsb8-restic-ssh-key.age";
  };
  age.secrets.hsb8-restic-env = {
    file = secretPath "hsb8-restic-env.age";
  };

  # ============================================================================
  # HostDash — static LAN service dashboard for hsb8
  # ============================================================================
  # hsb8-home-dashboard lived here — SUPERSEDED by composeStack postRecreate
  # (OPS-116/123), same pattern as hsb1/hsb9/hsb0.

  environment.etc."hostdash/hsb8".source = hostdashHsb8;

  # OPS-1050: keep /strom/ content outside the immutable HostDash package.
  environment.etc."hsb8-home-strom.conf".source = ./docker/hsb8-home-strom.conf;
  systemd.tmpfiles.rules = [
    "d /var/lib/strom 0755 mba users - -"
    # OPS-1126: data of the pixdcon container, which runs as root. Restic reads all of /var/lib. "C" copies the
    # empty start configuration only while config.json is missing; it never overwrites what the page saved.
    "d /var/lib/pixdcon 0700 root root - -"
    "C /var/lib/pixdcon/config.json 0600 root root - ${builtins.toFile "pixdcon-config.json" ''{"devices": [], "scenes": {}}''}"
  ];

  services.hostdash.status = {
    enable = true;
    pharosExporter = hostdashPharos.exporter;
    host = "hsb8";
    units = lib.optional enableAdGuard "adguardhome.service" ++ [
      "compose-hsb8-update.timer"
      "docker.service"
      "sshd.service"
    ];
    httpProbes = {
      homeassistant = "http://127.0.0.1:8123/";
    }
    // lib.optionalAttrs enableAdGuard {
      "adguardhome.service" = "http://127.0.0.1:3000/";
    };
  };

  # German texts follow hosts/hsb8/config.js in the hostdash repository (HOSTD-83).
  services.hostdash.manifest = {
    enable = true;
    host = {
      name = "hsb8";
      role = {
        en = "parents' home";
        de = "Zuhause";
      };
      os = "NixOS";
      fqdn = "hsb8.lan";
      ip = "192.168.1.100";
      site = location;
      title = {
        en = "hsb8 · parents' home";
        de = "hsb8 · Zuhause";
      };
      heading = "Services";
      access = {
        lanHostname = "hsb8.lan";
        lanIp = "192.168.1.100";
        tailnet = "hsb8";
      };
    };
    meta = [
      {
        text = "hosts/hsb8/docker";
        code = true;
      }
      {
        text = "hsb8-home";
        code = true;
      }
      {
        text = {
          en = "Europe/Vienna";
          de = "Europa/Wien";
        };
      }
    ];
    wings = [
      {
        id = "network";
        name = {
          en = "Network Core";
          de = "Netzwerk";
        };
        color = "var(--home)";
        icon = "radio-tower";
      }
      {
        id = "home";
        name = {
          en = "Home Automation";
          de = "Hausautomation";
        };
        color = "var(--media)";
        icon = "house";
      }
      {
        id = "ops";
        name = {
          en = "Fleet & Ops";
          de = "Betrieb";
        };
        color = "var(--signals)";
        icon = "radar";
      }
      {
        id = "housekeeping";
        name = {
          en = "Housekeeping";
          de = "Wartung";
        };
        color = "var(--infra)";
        icon = "refresh-cw";
      }
    ];
    services = [
      {
        wing = "network";
        name = "AdGuard Home";
        unit = "adguardhome.service";
        purpose = {
          en = "Local DNS, DHCP, filtering, and leases";
          de = "Lokales DNS, Adressvergabe (DHCP) und Werbefilter";
        };
        icon = "logo-adguard";
        url = "http://hsb8.lan:3000/";
        sameHost = true;
        port = ":3000";
      }
      {
        wing = "home";
        name = "Home Assistant";
        container = "homeassistant";
        purpose = {
          en = "Parents' home automation hub";
          de = "Zentrale der Hausautomation";
        };
        icon = "logo-ha";
        url = "http://hsb8.lan:8123/";
        sameHost = true;
        port = ":8123";
      }
      {
        # Static page served by hsb8-home's own nginx (OPS-1050, /strom/). HOSTD-98.
        wing = "home";
        name = "Strom";
        container = "hsb8-home";
        purpose = "Stromrechnung, Monat für Monat und Tag für Tag";
        icon = "file-text";
        url = "http://hsb8.lan/strom/";
        sameHost = true;
        path = "/strom/";
      }
      {
        # Picture page for the photo frame and the pixel displays (OPS-1126). On Tailscale it
        # opens only for the devices in ./pixdcon-tailnet.nix.
        wing = "home";
        name = "pixdcon";
        container = "pixdcon";
        purpose = {
          en = "Photo frames and pixel displays";
          de = "Bilderrahmen und Pixelanzeigen";
        };
        icon = "logo-pixdcon";
        url = "http://hsb8.lan:8080/";
        sameHost = true;
        port = ":8080";
      }
      {
        wing = "home";
        name = "Mosquitto";
        container = "mosquitto";
        purpose = {
          en = "MQTT broker for local automations";
          de = "Nachrichtenzentrale (MQTT) für die Hausautomation";
        };
        icon = "logo-mqtt";
        passive = true;
        foot = {
          en = ":1883 · broker";
          de = ":1883 · Broker";
        };
        statusPolicy.source = "passive";
      }
      {
        wing = "ops";
        name = "pharos-beacon";
        container = "pharos-beacon";
        purpose = {
          en = "Host status to pharosd on csb1";
          de = "Meldet den Gerätestatus an pharosd auf csb1";
        };
        icon = "radar";
        passive = true;
        foot = {
          en = "beacon · outbound only";
          de = "Beacon · nur ausgehend";
        };
        statusPolicy.source = "pharos-runtime";
      }
      {
        wing = "housekeeping";
        name = "restic";
        container = "restic-cron-hetzner";
        purpose = {
          en = "Nightly backup to Hetzner Storage Box";
          de = "Nächtliche Sicherung zur Hetzner Storage Box";
        };
        icon = "hard-drive-download";
        passive = true;
        foot = {
          en = "02:30 daily · backup";
          de = "02:30 täglich · Sicherung";
        };
        statusPolicy.source = "passive";
      }
      {
        # Watchtower was retired and is reaped by removeOrphans; the card
        # outlived it and kept advertising a container that does not exist.
        # The real updater is compose-hsb8-update.timer (OPS-125).
        wing = "housekeeping";
        name = {
          en = "Container updates";
          de = "Container-Updates";
        };
        unit = "compose-hsb8-update.timer";
        purpose = {
          en = "Weekly image pull + stack converge (compose-hsb8-update)";
          de = "Wöchentliche Updates für den Compose-Stack";
        };
        icon = "refresh-cw";
        passive = true;
        foot = {
          en = "Sat 05:00 · intentionally silent; check journal";
          de = "Sa 05:00 · absichtlich ohne Meldung; siehe Journal";
        };
        statusPolicy.source = "passive";
      }
    ];
    privilegedActions = {
      mode = "janus";
      janusRequired = true;
    };
  };

  # hsb8-stack (NIX-236/237) lived here — SUPERSEDED by composeStack
  # (OPS-116/123). It was the twin of hsb1's NIX-158 unit and would have raced
  # compose-hsb8 on the same switch, exactly as hsb1's first cutover attempt
  # did. Its /srv/hsb8/.cutover-done condition retires with it.
}
