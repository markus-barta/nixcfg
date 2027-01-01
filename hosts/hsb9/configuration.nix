# hsb9 server - Parents-in-law home automation server (Mac mini Late 2009)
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
  ...
}:
let
  hostdashPharos = import ../../lib/hostdash-pharos.nix {
    host = "hsb9";
    baseSpec = import ./docker/compose-spec.nix;
    exporter = inputs.hostdash.packages.${pkgs.stdenv.hostPlatform.system}.exporter or null;
    selected = [ "hsb9" ];
  };
  hostdashHsb9 = inputs.hostdash.packages.${pkgs.stdenv.hostPlatform.system}.hsb9;

  # ============================================================================
  # LOCATION CONFIGURATION
  # ============================================================================
  # Set location before deploying:
  # - "jhw22"          = Markus' home (192.168.1.1 gateway, hsb0 DNS)
  # - "parents-in-law" = Live since 2026-05-31: 192.168.1.1 gateway, Cloudflare DNS (confirmed on-site)
  # ============================================================================
  location = "parents-in-law"; # was "jhw22" — physically moved 2026-05-31 (NIX-138)

  gatewayIP =
    # Both sites route via .1 today. jhw22 was the Fritz!Box at .5 until the
    # Starlink/Omada migration; coming home on .5 would leave hsb9 without a
    # route (fixed 2026-08-07, dormant branch — hsb9 is at parents-in-law).
    if location == "jhw22" then
      "192.168.1.1" # Markus' home: TP-Link Omada
    else
      "192.168.1.1"; # Parents-in-law: Fritz!Box (confirmed on-site 2026-05-31)

  dnsServers =
    if location == "jhw22" then
      [
        "192.168.1.99" # Markus' home: miniserver99 (AdGuard Home)
        "1.1.1.1" # Cloudflare fallback
      ]
    else
      [
        "1.1.1.1" # Parents-in-law: Cloudflare (no local AdGuard there)
        "1.0.0.1"
      ];

  staticIP =
    if location == "jhw22" then
      "192.168.1.203" # Current DHCP-reserved address at Markus' home
    else
      "192.168.1.200"; # Live static address at parents-in-law (since 2026-05-31)
in
{
  imports = [
    ../../modules/kernel-pin.nix
    ../../modules/kernel-cve-guard.nix
    ../../modules/hostdash-status.nix # OPS-746 — runtime status for the local board
    ../../modules/shared/compose-stack # OPS-116 — containers reconciled at switch
    ../../modules/shared/pq-age-identity.nix # OPS-841 — post-quantum hybrid age identity (phase C0)
    ../../modules/shared/smartd.nix # OPS-485 — SMART disk-health monitoring (bare metal)
    ./hardware-configuration.nix
    ./hausnetz.nix # HNET-842 — local network map and energy store
    ../../modules/uzumaki

    # INSPR-73: System-side ssh-authorized — mba-only with mkForce to
    # drop hokage's external operator-key injection (family-server rule).
    # Mirrors hsb8's pattern but single-user (no `gb`).
    inputs.inspr-modules.nixosModules.ssh-authorized
    ../../modules/shared/ssh-authorized-nixos.nix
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
    stackName = "hsb9";
    # 🟢 CUT OVER 2026-08-01 (OPS-119): switch reconciles this host's containers.
    reconcile = true;
    projectDirectory = "/home/mba/Code/nixcfg/hosts/hsb9/docker";
    # Carried over from hsb9-home-dashboard: hsb9-home mounts /etc/hostdash/hsb9,
    # whose target changes per generation while its compose definition does not.
    # Media content has its own compose hash; a dashboard/config change must
    # only force-recreate the nginx container, not interrupt media playback.
    postRecreate = [ "hsb9-home" ];
    extraRestartTriggers = [
      hostdashHsb9
      ./docker/media
      ./docker/home.conf
    ];
    # Safe HERE because every project-docker container on hsb9 is declared in
    # the spec (verified live 2026-08-01) — this is what removes the retired
    # watchtower container at first reconcile. Do NOT copy to hsb1 (health-pixoo
    # legacy) or csb1 (undeclared leftovers) without their own audits.
    removeOrphans = true;
    # OPS-125: the one updater — weekly pull+up through compose replaces
    # watchtower. Same Saturday cadence.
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
        services =
          s.services
          // {
            homeassistant = s.services.homeassistant // {
              volumes = s.services.homeassistant.volumes ++ [
                "${caBundle}:/usr/local/lib/python3.14/site-packages/certifi/cacert.pem:ro"
              ];
            };
          }
          // lib.optionalAttrs (config.services.hausnetz.enable or false) {
            # HNET-842: keep the front page and add a separate proxy on LAN and tailnet.
            hsb9-home = s.services.hsb9-home // {
              ports = s.services.hsb9-home.ports ++ [
                "192.168.1.200:8378:8378"
                "100.64.0.12:8378:8378"
              ];
              extra_hosts = [ "host.docker.internal:host-gateway" ];
              volumes = s.services.hsb9-home.volumes ++ [
                "/etc/hsb9-home-hausnetz.conf:/etc/nginx/conf.d/hausnetz.conf:ro"
              ];
            };
          };
      };
  };

  # OPS-746: containers are enumerated automatically; only systemd-owned
  # services need explicit units. HTTP probe keys match the board's containers.
  services.hostdash.status = {
    enable = true;
    pharosExporter = hostdashPharos.exporter;
    host = "hsb9";
    units = [
      "compose-hsb9-update.timer"
      "docker.service"
      "sshd.service"
    ];
    httpProbes = {
      homeassistant = "http://127.0.0.1:8123/";
      hsb9-media = "http://127.0.0.1/fernsehen/healthz";
    };
  };

  # ==========================================================================
  # UZUMAKI MODULE
  # ==========================================================================
  uzumaki = {
    enable = true;
    role = "server";
    ncps.enable = false; # Eventually offsite; no LAN binary-cache reachable
  };

  # ==========================================================================
  # HOKAGE MODULE
  # ==========================================================================
  hokage = {
    catppuccin.enable = false; # Use Tokyo Night
    hostName = "hsb9";
    userLogin = "mba";
    userNameLong = "Markus Barta";
    userNameShort = "Markus";
    userEmail = "markus@barta.com";
    role = "server-home";
    useInternalInfrastructure = false;
    useSecrets = false; # No agenix secrets yet (flip when MQTT/HA wired)
    useSharedKey = false;
    zfs.enable = false; # ext4 root (4 GB RAM is below ZFS comfort)
    audio.enable = false; # Headless
    programs.git.enableUrlRewriting = false;
    programs.nixbit.repository = "https://github.com/markus-barta/nixcfg.git";
  };

  # Validate location setting
  assertions = [
    {
      assertion = location == "jhw22" || location == "parents-in-law";
      message = "location must be 'jhw22' or 'parents-in-law'. Current: ${location}";
    }
  ];

  # ==========================================================================
  # BOOT — Macmini3,1: 32-bit EFI, install GRUB to MBR (BIOS/CSM path)
  # ==========================================================================
  boot.loader.grub = {
    enable = true;
    devices = [ "/dev/sda" ];
    useOSProber = false;
    efiSupport = false;
  };

  # Pin kernel 6.18 (matches msbp's stable Mac mini 2009 config). Kernel
  # 6.12.x had a forcedeth (NVIDIA MCP79 NIC) regression on this hardware
  # that was a contributing factor to the install-day boot hangs.
  # OPS-617: kernel now comes from fleet.kernelPin.
  fleet.kernelPin.enable = true; # OPS-617: pin the fixed kernel.
  fleet.kernelCveGuard.enable = true; # OPS-617: guard against vulnerable kernels.

  # OPS-617: unattended-reboot insurance (offsite, often nobody on site). A
  # kernel panic, a hard lockup (NMI watchdog) or an RCU stall (how the NIX-138
  # forcedeth wedge ends) reboots the box after 10 s instead of hanging until
  # someone power-cycles it. nv_tco (MCP79) is a working hardware watchdog:
  # systemd pets it, so a full freeze resets the box after 30 s. Loading it in
  # the initrd makes /dev/watchdog exist when stage-2 systemd starts (~10.4 s),
  # so it is armed before the point where the 2026-10-31 boot froze (10.86 s);
  # udev alone loads it only at ~14 s. It also covers runtime freezes like the
  # silent 2026-11-11 hang that stayed down until 11-15. nv_tco accepts 3-38 s,
  # so the shutdown watchdog is set to 30 s too (systemd's 10 min default is
  # rejected by the driver).
  boot.kernelParams = [
    "panic=10"
    "nmi_watchdog=panic"
    "sysctl.kernel.panic_on_rcu_stall=1"
  ];
  boot.initrd.kernelModules = [ "nv_tco" ];
  systemd.settings.Manager = {
    RuntimeWatchdogSec = "30s";
    RebootWatchdogSec = "30s";
  };

  # NIX-138 root cause workaround: `dhcpcd`'s broadcast-before-link-up
  # races forcedeth's TX-queue init on this NIC, wedging the queue and
  # cascading into a CPU#1 RCU stall. Static IP (below) avoids it.

  # NIX-138 diagnostic insurance: dump forcedeth TX ring on next watchdog.
  boot.extraModprobeConfig = ''
    options forcedeth debug_tx_timeout=1
  '';

  # BCM4321 WiFi (b43) — no firmware ships; we're wired-only. Blacklist
  # to silence the boot-time "Firmware file b43/ucode11.fw not found" errors.
  boot.blacklistedKernelModules = [
    "b43"
    "b43legacy"
  ];

  hardware.enableRedistributableFirmware = true;

  # ==========================================================================
  # NETWORK
  # ==========================================================================
  networking = {
    hostName = "hsb9";
    networkmanager.enable = false;
    useDHCP = false;
    defaultGateway = gatewayIP;
    nameservers = dnsServers;
    search = [ "lan" ]; # both sites: ".local" collides with mDNS (RFC 6762)

    interfaces.enp0s10 = {
      useDHCP = false;
      ipv4.addresses = [
        {
          address = staticIP;
          prefixLength = 24;
        }
      ];
    };

    firewall = {
      enable = true;
      allowedTCPPorts = [
        22 # SSH
        80 # HostDash
        1883 # MQTT (mosquitto)
        8123 # Home Assistant
        # 8080 # Zigbee2MQTT UI — open when the dongle lands (NIX-140)
      ];
      allowedUDPPorts = [
        41641 # Tailscale
      ];
    };
  };

  # Local fallback for site DNS: hsb9 runs with Cloudflare resolvers at the
  # parents-in-law site, so declare its own LAN names explicitly.
  networking.hosts = {
    "${staticIP}" = [
      "hsb9"
      "hsb9.lan"
    ];
  };

  # ==========================================================================
  # SSH — family-server lockdown (mba only)
  # ==========================================================================
  # ssh-authorized: drop hokage's external operator-key admissions. mba's
  # personal-host keys are the only inbound trust on hsb9.
  inspr.ssh.authorized = {
    enable = true;
    users.mba = {
      trust = config._inspr.trustPresets.personalHosts;
      force = true;
    };
  };

  services.openssh = {
    enable = true;
    settings = {
      PermitRootLogin = "prohibit-password";
      PasswordAuthentication = false;
    };
  };

  # ==========================================================================
  # SYSTEM
  # ==========================================================================
  time.timeZone = "Europe/Vienna";
  i18n.defaultLocale = "en_US.UTF-8";
  # OPS-1090: Emergency login uses the shared German layout from common.nix.
  console.keyMap = lib.mkIf (!config.nixcfg.emergencyLogin.enable) "us";

  security.sudo.wheelNeedsPassword = false;
  # NixOS unstable defaults to sudo-rs (Rust rewrite). The classic sudo
  # toggle above is a no-op when sudo-rs is the actual binary. Set both.
  security.sudo-rs.wheelNeedsPassword = false;

  # ==========================================================================
  # CONSOLE RECOVERY PASSWORD (NIX-198 per-host standardisation, 2026-06-28)
  # ==========================================================================
  # hsb9 lives offsite at the parents-in-law behind a Fritz!Box, reachable only
  # via Tailscale — without a console password a network/Tailscale outage left
  # NO way in. This hash mirrors the LIVE /etc/shadow value (set via `passwd`),
  # so config == reality and a reinstall reproduces it. Plaintext in 1Password
  # vault "Familie Barta", entry "hsb9 - system login". SSH key auth unaffected;
  # `mba` still requires a key for SSH.
  users.users.mba.initialHashedPassword = lib.mkForce null;
  users.users.mba.hashedPasswordFile = config.age.secrets.hsb9-recovery-password.path;

  # OPS-1090: emergency user `sos` with a password of its own, tested every day.
  # Enabled on the fourth host of the rollout, after hsb8.
  nixcfg.emergencyLogin = {
    enable = true;
    tailnetAddress = "100.64.0.12";
    lanNetworks = [ "192.168.1.0/24" ]; # the parents-in-law's house
  };

  # ==========================================================================
  # TAILSCALE — joins the fleet's Headscale at hs.barta.cm
  # ==========================================================================
  # `tailscale up` after first rebuild:
  #   sudo tailscale up --login-server=https://hs.barta.cm --authkey=<preauth>
  # (preauth key generated on csb0 via headscale CLI)
  services.tailscale = {
    enable = true;
    useRoutingFeatures = "client";
    # hsb9 keeps its static resolver (.99 / 1.1.1.1) — do NOT let tailscaled
    # take over resolvconf. With accept-dns left at the default (true), a
    # logged-out tailscaled grabbed resolvconf and emptied /etc/resolv.conf,
    # which then blocked it from reaching hs.barta.cm to log in (NIX-138
    # chicken-and-egg). The live pref is already set via `tailscale up
    # --accept-dns=false` (persisted in tailscaled.state); this documents it
    # and covers any future authKeyFile-driven auto-up.
    extraUpFlags = [ "--accept-dns=false" ];
  };

  zramSwap = {
    enable = true;
    memoryPercent = 50;
    algorithm = "zstd";
  };

  nix.settings = {
    experimental-features = [
      "nix-command"
      "flakes"
    ];
    trusted-users = [
      "root"
      "@wheel"
    ];
  };

  environment.systemPackages = with pkgs; [
    git
    vim
    curl
    wget
    htop
    tmux
    file
    pciutils
    usbutils
    ethtool
  ];

  # hsb9-home-dashboard lived here — SUPERSEDED by composeStack postRecreate
  # (OPS-116/119), same pattern as hsb1 (#190): it force-recreated hsb9-home
  # against the git WORKING TREE and would have raced compose-hsb9 at switch.

  environment.etc."hostdash/hsb9".source = hostdashHsb9;

  # OPS-729: app and proxy configuration are immutable generation inputs.
  environment.etc."hsb9-media".source = ./docker/media;
  environment.etc."hsb9-home.conf".source = ./docker/home.conf;

  # GID 101 matches the nginx:alpine worker group. No setuid/setgid bits.
  # Originals are kept elsewhere: this data must stay out of backup sources.
  systemd.tmpfiles.rules = [
    "d /srv/media 0755 root root -"
    "d /srv/media/fernsehaufnahmen 0750 10429 101 -"
    "d /srv/media/fernsehaufnahmen/.trash 0750 10429 101 -"
    "d /srv/media/fernsehaufnahmen/.thumbs 0750 10429 101 -"
  ];

  # OPS-841 (PQC phase C0): this host's own ML-KEM-768 + X25519 age identity.
  # Hybrid files for this host also name csb1's recipient for recovery.
  # No secret uses it yet.
  services.pqAgeIdentity.enable = true;

  # Pharos beacon per-host token. Docker Compose reads it as an env_file.
  age.secrets.pharos-beacon-hsb9-env = {
    file = secretPath "pharos-beacon-hsb9-env.age";
    path = "/run/agenix/pharos-beacon-hsb9-env";
    owner = "mba";
    group = "users";
    mode = "0400";
  };

  # Emergency recovery password verifier for users.users.mba.hashedPasswordFile.
  # Root-owned: the consumer is the `users` activation script as root, not a
  # user-level service, so mba has no reason to read its own verifier.
  # MOVE ONLY — password unchanged; the encrypted value is byte-identical to the
  # live /etc/shadow entry, verified before encrypting.
  age.secrets.hsb9-recovery-password = {
    file = secretPath "hsb9-recovery-password.age";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # OPS-53, OPS-1100: off-box restic backups — own key + password (agenix
  # default 0400 root; the container reads via bind. csb0/hsb0 pattern; the
  # explicit mode=444 that broke hsb0 for 7 months is deliberately absent).
  age.secrets.hsb9-restic-ssh-key = {
    file = secretPath "hsb9-restic-ssh-key.age";
  };
  age.secrets.hsb9-restic-env = {
    file = secretPath "hsb9-restic-env.age";
  };

  # hsb9 was installed at NixOS 25.05; common.nix's "24.11" is the fleet
  # baseline. mkForce keeps per-host stateVersion semantics correct.
  system.stateVersion = lib.mkForce "25.05";
}
