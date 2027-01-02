# csb0 - Cloud Server Barta 0 (Netcup VPS)
# Smart Home Hub: Node-RED, MQTT, Telegram Bot
# Hokage Migration: 2025-11-29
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
    host = "csb0";
    baseSpec = import ./docker/compose-spec.nix;
    exporter = inputs.hostdash.packages.${pkgs.stdenv.hostPlatform.system}.exporter or null;
    selected = [ "csb0" ];
  };
  joeRelease = builtins.fromJSON (builtins.readFile ./joedesk-release.json);
  joeSet = joeRelease.sets.${joeRelease.active};
  hostdashCsb0 = inputs.hostdash.packages.${pkgs.stdenv.hostPlatform.system}.csb0;
in
assert inputs.joedesk.rev == joeSet.board.rev;
{
  imports = [
    ../../modules/kernel-pin.nix
    ../../modules/kernel-cve-guard.nix
    ../../modules/hostdash-status.nix # OPS-775 — same-origin board evidence
    ../../modules/joedesk-driver/switch-target.nix # JoeDesk switch trigger (forced command) — DRAFT, disabled
    ../../modules/shared/compose-stack # OPS-116 — containers reconciled at switch
    ../../modules/shared/pq-age-identity.nix # OPS-841 — post-quantum hybrid age identity (phase C0)
    ./hardware-configuration.nix
    ./disk-config.zfs.nix
    ./push-relay.nix # OPS-528: independent, ciphertext-gated Compose project
    ./ops-alerts.nix # OPS-104: watch all three HA instances, report to Telegram
    ../../modules/shared/fleet-alerts/heartbeat.nix # OPS-107: let csb1 see this poller is alive
    ../../modules/uzumaki # Consolidated module: fish, zellij, stasysmo
    # nixfleet-agent is now loaded via flake input (inputs.nixfleet.nixosModules.nixfleet-agent)

    # INSPR-73 (2026-05-04): system-side ssh-authorized — see the
    # inspr.ssh.authorized.users.mba block further down. force=true
    # because csb0 hokage-injects external operator keys we do not
    # want admitted on this private server. extraKeys carries the
    # one-off mba@miniserver24 (= mba@hsb1) ed25519 used by node-red
    # container ssh automation.
    inputs.inspr-modules.nixosModules.ssh-authorized
    ../../modules/shared/ssh-authorized-nixos.nix
  ];

  # OPS-116 — the container stack, rendered from Nix into the closure.
  #
  # 🟡 reconcile = false while this host is prepared: the spec lands in /etc and
  # can be diffed against the running stack, but switch does NOT run
  # `compose up -d`. Flip to true only when the cutover is intended.
  #
  # 🔴 project must stay "csb0" — named volumes are prefixed with it.
  nixcfg.composeStack = {
    enable = true;
    project = "csb0";
    stackName = "csb0";
    # 🟢 CUT OVER 2026-08-01 (OPS-121).
    reconcile = true;
    projectDirectory = "/home/mba/Code/nixcfg/hosts/csb0/docker";
    # Order matters: auth before dashboard before the edge (was the
    # csb0-hostdash unit's documented sequence).
    postRecreate = [
      "hostdash-auth"
      "hostdash"
      "traefik"
    ];
    extraRestartTriggers = [
      hostdashCsb0
      ../../modules/files/hostdash-nginx.conf
    ];
    # Safe HERE: all project-csb0 containers are declared in the spec
    # (verified live) — reaps the retired watchtower container.
    removeOrphans = true;
    autoUpdate.enable = true;
    # OPS-430: these images still trust a root that was withdrawn after they were built. Drop a name
    # once its image is newer; scripts/container-root-check.py in the ops repository looks into images.
    hostRootCertificates.services = [
      "hostdash-auth"
      "restic-cron-hetzner"
      "uptime-kuma"
    ];
    hostRootCertificates.nodeServices = [ "uptime-kuma" ];
    # OPS-1184: `sudo container-version put joe-board VERSION@sha256:DIGEST` brings a new version of the JoeDesk board, without
    # a change here. The set's image is only the base; the set moves when the contracts for hsb0's helpers do.
    versions.joe-board = {
      data = [ "/var/lib/joe-board" ];
      # The tag is the version that the image itself names.
      accept = ''
        tag=''${1%@*}
        [ "$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.version"}}' "$1")" = "''${tag##*:}" ]
      '';
      # Well means: it answers, it is the version of its image, and it has taken a snapshot from hsb0 since it was started.
      check = ''
        version=$(docker ps --filter 'name=^joe-board$' --format '{{.Label "org.opencontainers.image.version"}}')
        since=$(docker inspect -f '{{.State.StartedAt}}' joe-board)
        up=$(($(date +%s) - $(date -d "$since" +%s))) # may be a second too much
        docker exec joe-board node -e 'fetch("http://127.0.0.1:8080/joe/healthz").then((r) => (r.ok ? r.text() : "{}")).then(console.log)' |
          jq -e --arg version "$version" --argjson up "$up" '.version == $version and
            (.snapshotAgeSeconds | type == "number" and . >= 0 and . < 120 and . < $up - 1)' >/dev/null
      '';
      # Trading hours, with five minutes before them for a change that is under way.
      notAt = [
        "15:05-15:50"
        "21:50-22:20"
      ];
    };
    # The package is public, as its repository is. With the login it would also work if that changes; it is the same read-only
    # token as for the relay (OPS-528).
    registryLogins = lib.mkIf (builtins.pathExists "${secretsDir}/csb1-inspr-site-ghcr-pull.age") [
      {
        registry = "ghcr.io";
        username = "markus-barta";
        passwordFile = "/run/agenix/csb1-inspr-site-ghcr-pull";
      }
    ];
    spec = lib.recursiveUpdate hostdashPharos.spec { services.joe-board.image = joeSet.board.image; };
  };

  # OPS-528: pre-create HTTP-01 state as a private regular file before Compose
  # can turn a missing bind source into a directory. `f` preserves its contents.
  systemd.tmpfiles.rules = [
    "f ${config.nixcfg.composeStack.projectDirectory}/traefik/acme-http.json 0600 root root -"
  ];

  # ============================================================================
  # UZUMAKI MODULE CONFIGURATION
  # ============================================================================
  uzumaki = {
    enable = true;
    role = "server";
    ncps.enable = false; # Cloud server: Never sees hsb0
  };

  # ============================================================================
  # BOOTLOADER CONFIGURATION
  # ============================================================================
  fleet.kernelPin.enable = true; # OPS-617: NoisyTCP fix, csb0 rollout only.
  fleet.kernelCveGuard.enable = true;
  boot.supportedFilesystems = [ "zfs" ];

  boot.loader.grub = {
    enable = true;
    zfsSupport = true;
    efiSupport = true;
    efiInstallAsRemovable = true;
    mirroredBoots = [
      {
        devices = [ "nodev" ];
        path = "/boot";
      }
    ];
  };

  # Keep the historical post-network ZFS import, now as a supported systemd
  # initrd unit rather than the deprecated scripted stage 1.
  boot.initrd.network.enable = true;
  boot.initrd.systemd.services.csb0-zpool-import-after-network = {
    description = "Import csb0 ZFS pools after initrd networking";
    wantedBy = [ "initrd.target" ];
    wants = [ "network-online.target" ];
    after = [ "network-online.target" ];
    before = [ "sysroot.mount" ];
    unitConfig.DefaultDependencies = false;
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = "${config.boot.zfs.package}/bin/zpool import -a"; # OPS-617: match the pinned module.
    };
  };

  # ============================================================================
  # ZFS CONFIGURATION
  # ============================================================================
  services.zfs.autoScrub.enable = true;

  # ============================================================================
  # NETWORKING
  # ============================================================================
  # 🚨 STATIC IP CONFIG - Prevents lockout during deploy (learned from csb1 incident 2025-12-05)
  # Root cause: NetworkManager had no connection profile after generation switch
  # Fix: Declarative static IP that NixOS manages, NM ignores
  networking = {
    hostName = "csb0";
    hostId = "ad684098"; # Generated from machine-id 2026-01-10
    networkmanager.enable = true;

    # Static IP: Netcup VPS - NEW SERVER (2026-01-10)
    interfaces.ens3 = {
      useDHCP = false;
      ipv4.addresses = [
        {
          address = "89.58.63.96";
          prefixLength = 22; # /22 = 89.58.60.0 - 89.58.63.255
        }
      ];
    };

    defaultGateway = "89.58.60.1"; # Gateway from Netcup SCP
    nameservers = [
      "46.38.225.230" # Netcup primary DNS
      "46.38.252.230" # Netcup secondary DNS
    ];

    # Tell NetworkManager NOT to manage ens3 or eth0 (we configure statically)
    networkmanager.unmanaged = [
      "ens3"
      "eth0"
    ];

    # Disable DHCP globally (static IP server)
    useDHCP = false;

    # Firewall - allow web traffic and SSH
    firewall = {
      allowedTCPPorts = [
        80 # HTTP
        443 # HTTPS
        2222 # SSH (hardened port)
      ];
      allowedUDPPorts = [
        41641 # Tailscale WireGuard
      ];
      # OPS-184: drop an orphaned ex-employer Tailscale client (85.125.96.34, UPC-business
      # static, RIPE MarineXChange Software GmbH, Graz). Its headscale node record was deleted
      # at the June 2026 exit, but the device still long-polls hs.barta.cm every ~15 s and
      # fills the headscale log with 'node not found' 404s (~5760/day since 2026-06-15,
      # attribution confirmed 2026-08-21 via socket byte counters). There is nothing left
      # to revoke server-side, so the block lives here. Docker-published ports (443 → traefik
      # → headscale) traverse DOCKER-USER, host ports traverse nixos-fw; both get the rule.
      # Docker creates DOCKER-USER itself; creating it first keeps this order-independent.
      # Trade-off accepted by the operator: a shared business NAT could catch a bystander.
      extraCommands = ''
        iptables -w -N DOCKER-USER 2>/dev/null || true
        iptables -w -D DOCKER-USER -s 85.125.96.34 -j DROP 2>/dev/null || true
        iptables -w -I DOCKER-USER 1 -s 85.125.96.34 -j DROP
        iptables -w -I nixos-fw 1 -s 85.125.96.34 -j DROP
      '';
      extraStopCommands = ''
        iptables -w -D DOCKER-USER -s 85.125.96.34 -j DROP 2>/dev/null || true
      '';
    };
  };

  # Tailscale VPN client (connects to headscale on csb0)
  # Note: csb0 runs the headscale server AND is a client node on its own network
  services.tailscale = {
    enable = true;
    useRoutingFeatures = "client"; # Client mode only
    # Keep the static Netcup resolvers. With accept-dns at its default (true),
    # tailscaled REPLACES the whole nameserver list with 100.100.100.100, so both
    # configured resolvers disappear and every lookup depends on tailscaled
    # answering. On this host that is acute: csb0 runs the OPS-104 fleet alert
    # poller, which must resolve api.telegram.org to report anything at all, and
    # it runs headscale itself -- so the resolver would depend on tailscaled,
    # which depends on the control plane running in a container here. hsb8 lost
    # its Tesla integration for four days to exactly this at boot (OPS-109,
    # nixcfg #153). NOTE: extraUpFlags only applies at `tailscale up`; on an
    # already-authenticated host run `sudo tailscale set --accept-dns=false`.
    extraUpFlags = [ "--accept-dns=false" ];
  };

  # ============================================================================
  # MOSQUITTO MQTT BROKER PERMISSIONS
  # ============================================================================
  users.groups.mosquitto = {
    gid = 1883;
  };

  # ============================================================================
  # HOKAGE MODULE CONFIGURATION
  # ============================================================================
  hokage = {
    catppuccin.enable = false; # Use Tokyo Night theme instead
    hostName = "csb0";
    userLogin = "mba";
    userNameLong = "Markus Barta";
    userNameShort = "Markus";
    userEmail = "markus@barta.com";
    role = "server-remote";
    useInternalInfrastructure = false;
    useSecrets = true;
    useSharedKey = false;
    zfs.enable = true;
    zfs.hostId = "ad684098";
    programs.git.enableUrlRewriting = false;
    # Point nixbit to Markus' repository (not pbek's default)
    programs.nixbit.repository = "https://github.com/markus-barta/nixcfg.git";
    # NOTE: starship & atuin are configured via common.nix (DRY pattern)
  };

  # ============================================================================
  # 🚨 SSH KEY SECURITY - CRITICAL FIX FROM hsb8/hsb1/csb1 INCIDENTS
  # ============================================================================
  # The external hokage server-remote module auto-injects external SSH keys
  # (omega@yubikey, omega@rsa, etc). We use lib.mkForce to REPLACE these
  # with ONLY authorized keys.
  #
  # Security Policy: csb0 allows mba (Markus) SSH keys only.
  #
  # See: docs/SSH-KEY-SECURITY.md
  # ============================================================================
  users.users.mba = {
    extraGroups = [ "mosquitto" ];

    # Fix: P6400 - Remove evaluation warning by forcing null on initialHashedPassword
    initialHashedPassword = lib.mkForce null;

    # 🚨 EMERGENCY RECOVERY PASSWORD — Netcup VNC console login if SSH fails.
    # Per-host (NIX-198, verified 2026-06-28): committed hash == live /etc/shadow.
    # Plaintext in 1Password vault "Familie Barta", entry "csb0 - system login".
    # (This $6$ was the old csb-shared hash; csb0 is now its sole holder — the
    # other hosts moved to their own per-host hashes. Same plaintext as the
    # legacy "csb0 • cs0 • csb1 • cs1 • nix shell" entry.)
    hashedPasswordFile = config.age.secrets.csb0-recovery-password.path;

    # NOTE: openssh.authorizedKeys.keys removed in INSPR-73 — the system-side
    # render is now declarative via inspr.ssh.authorized.users.mba below.
  };

  # ============================================================================
  # INSPR-73 (2026-05-04) — Declarative SSH inbound trust (NixOS + HM)
  # ============================================================================
  # System-side: inspr-modules nixosModules.ssh-authorized renders into
  # users.users.mba.openssh.authorizedKeys.keys → /etc/ssh/authorized_keys.d/mba.
  # HM-side: inspr-modules homeManagerModules.ssh-authorized renders into
  # ~/.ssh/authorized_keys (marker block).
  # Both consume the same shared keyring at modules/shared/ssh-keyring.nix.
  #
  # force = true here because csb0 (server-home / hokage profile) injects
  # external operator keys we do NOT want admitted on this private server.
  # mkForce-wrap drops them. (Defence-in-depth: matches the lib.mkForce
  # posture the previous manual declaration used.)
  #
  # extraKeys carries the one-off mba@miniserver24 ed25519 — used by the
  # Node-RED container's SSH automation calls into csb0. Not in the shared
  # keyring because it is csb-context only (not fleet-shared).
  inspr.ssh.authorized = {
    enable = true;
    users.mba = {
      trust = config._inspr.trustPresets.personalHosts;
      force = true;
      extraKeys = [
        # hsb1 (miniserver24): Node-RED container SSH automation
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAhUleyXsqtdA4LC17BshpLAw0X1vMLNKp+lOLpf2bw1 mba@miniserver24"
      ];
    };
  };

  home-manager.users.mba =
    { config, ... }:
    {
      imports = [
        inputs.inspr-modules.homeManagerModules.ssh-authorized
        ../../modules/shared/ssh-authorized.nix
      ];
      inspr.ssh.authorized = {
        enable = true;
        trust = config._inspr.trustPresets.personalHosts;
      };
    };

  # ============================================================================
  # SSH CONFIGURATION
  # ============================================================================
  services.openssh.ports = [ 2222 ];

  # SSH password auth: DELIBERATE, not temporary (INSPR-80, decided 2026-08-18).
  # This rationale applies only while emergency login is off.
  #
  # This was once a migration fallback with a TODO to remove it. That TODO is
  # resolved: it stays, as the recovery path if key auth fails. The hsb1 lockout
  # is why it exists — a host with only key auth and a broken key is a host you
  # visit in person, and these two are in a datacentre.
  #
  # The risk was reassessed when the /etc/shadow verifiers were moved out of this
  # PUBLIC repo. Offline attack on the verifier is not the concern: yescrypt
  # $y$j9T$ is N=4096, r=32, 16 MiB per guess, which against a strong random
  # password is astronomically infeasible. Online guessing is bounded by
  # fail2ban, PermitRootLogin no, and a nonstandard port; 0 failed attempts in
  # the 24h sampled.
  #
  # What makes this acceptable is the credential, not the setting: the password
  # is 1Password-generated and unique per host. If that ever stops being true,
  # this decision must be revisited.
  #
  # OPS-1090 replaces this: with the emergency login on, passwords work from the tailnet only.
  services.openssh.settings.PasswordAuthentication = lib.mkIf (!config.nixcfg.emergencyLogin.enable) (
    lib.mkForce true
  );

  # OPS-1090: emergency user `sos` with a password of its own, tested every day.
  # Enabled on the sixth host of the rollout, after hsb0.
  nixcfg.emergencyLogin = {
    enable = true;
    tailnetAddress = "100.64.0.8";
    # `mba` keeps its password login here, limited to the same networks.
    passwordUsers = [
      "sos"
      "mba"
    ];
  };

  # ============================================================================
  # PASSWORDLESS SUDO
  # ============================================================================
  security.sudo-rs.wheelNeedsPassword = false;

  # csb0-hostdash lived here — SUPERSEDED by composeStack postRecreate
  # (OPS-116/121): hostdash-auth → hostdash → traefik, same order.

  environment.etc."hostdash/csb0".source = hostdashCsb0;

  services.hostdash.status = {
    enable = true;
    pharosExporter = hostdashPharos.exporter;
    host = "csb0";
    units = [
      "ops-alerts.timer"
      "fleet-heartbeat.socket"
      "compose-csb0-update.timer"
      "docker.service"
      "sshd.service"
    ];
  };

  # ============================================================================
  # THEMING - Managed via theme-hm.nix
  # ============================================================================
  # Starship, Zellij, and Eza colors are auto-applied by:
  #   modules/common.nix → modules/shared/theme-hm.nix
  #
  # Theme: Ice Blue (soft sky blue for cloud server identity)
  # See: modules/shared/theme-palettes.nix for color definitions
  #
  # Note: Zellij, fish functions, and stasysmo come from modules/uzumaki

  # OPS-841 (PQC phase C0): this host's own ML-KEM-768 + X25519 age identity.
  # Hybrid files for this host also name csb1's recipient for recovery.
  # No secret uses it yet.
  services.pqAgeIdentity.enable = true;

  # ============================================================================
  # NIXFLEET AGENT - Disabled (decommissioned, replaced by FleetCom DSC26-52)
  # ============================================================================
  # age.secrets.nixfleet-token.file = ../../secrets/nixfleet-token.age;
  age.secrets.nodered-env = {
    file = secretPath "nodered-env.age";
    owner = "mba";
  };

  # Emergency recovery password verifier for users.users.mba.hashedPasswordFile.
  # Root-owned by design: the consumer is the `users` activation script running
  # as root, not a user-level service, so mba has no reason to read its own
  # verifier. Ordering is safe — agenixInstall precedes users in the activation
  # script (verified per host: csb0 60/411, csb1 60/951).
  age.secrets.csb0-recovery-password = {
    file = secretPath "csb0-recovery-password.age";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # OPS-104: HA tokens + Telegram credentials for the fleet alert poller
  # (units and targets live in ./ops-alerts.nix). Root-owned — the poller runs
  # as root and nothing else needs to read it.
  age.secrets.csb0-ops-alerts-env.file = secretPath "csb0-ops-alerts-env.age";
  # NIX-356: 0400 — the compose service pins `user: 1883:1883`, so mosquitto
  # reads both ro bind mounts as their owner; nothing on the host side needs
  # group or world bits.
  age.secrets.mosquitto-passwd = {
    file = secretPath "mosquitto-passwd.age";
    mode = "0400";
    owner = "1883";
    group = "1883";
  };
  age.secrets.mosquitto-conf = {
    file = secretPath "mosquitto-conf.age";
    mode = "0400";
    owner = "1883";
    group = "1883";
  };
  age.secrets.csb0-restic-ssh-key = {
    file = secretPath "csb0-restic-ssh-key.age";
    owner = "mba";
  };
  age.secrets.csb0-restic-env = {
    file = secretPath "csb0-restic-env.age";
    owner = "mba";
  };
  age.secrets.uptime-kuma-env = {
    file = secretPath "uptime-kuma-env.age";
    owner = "mba";
  };
  # NIX-356: 0400 — the spec's env_file reads /run/agenix/traefik-variables
  # client-side via the root-run composeStack units (OPS-121); the declared
  # path is only the compatibility symlink. Mirrors the csb1 flip (NIX-353).
  age.secrets.traefik-variables = {
    file = secretPath "traefik-variables.age";
    path = "/var/lib/csb0-docker/traefik/variables.env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # OPS-528 / NIX-384: GHCR pull token (read:packages) for the private INSPR
  # push relay image. Read only by the relay's own compose unit, which does its
  # own per-unit `docker login --password-stdin` (DOCKER_CONFIG is per unit,
  # never daemon-wide; compose-csb0 pulls nothing private). 0400 root:root,
  # raw token (single line). Requires csb0 as a recipient of the ciphertext
  # (secrets.nix) and Markus's one-file rekey before this host can decrypt it.
  age.secrets.csb1-inspr-site-ghcr-pull =
    lib.mkIf (builtins.pathExists "${secretsDir}/csb1-inspr-site-ghcr-pull.age")
      {
        file = secretPath "csb1-inspr-site-ghcr-pull.age";
        path = "/run/agenix/csb1-inspr-site-ghcr-pull";
        owner = "root";
        group = "root";
        mode = "0400";
      };

  # NIX-356: 0400 — read client-side by the root-run compose units only.
  age.secrets.csb-hostdash-oauth2-proxy-env = {
    file = secretPath "csb-hostdash-oauth2-proxy-env.age";
    path = "/run/agenix/csb-hostdash-oauth2-proxy-env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # Joe board inbox machine token (shared with hsb0 pusher). Raw token bytes.
  age.secrets.joe-board-push-token = {
    file = secretPath "joe-board-push-token.age";
    path = "/run/agenix/joe-board-push-token";
    # Read only by the joe-board container's user node, uid 1000 (OPS-1106).
    owner = "1000";
    group = "root";
    mode = "0400";
  };

  system.activationScripts.joe-board = ''
    mkdir -p /var/lib/joe-board
    # node user in joe-board image is uid 1000
    chown -R 1000:1000 /var/lib/joe-board
  '';

  # NIX-356: 0400 root:root — the only reader is ops-alerts.service via
  # EnvironmentFile (read by the root manager). Matches the documented
  # mqtt-hsb0 pattern in docs/SECRETS.md; no interactive mba workflow exists
  # for this file (the former mba ownership was historical).
  age.secrets.mqtt-csb0 = {
    file = secretPath "mqtt-csb0.age";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # services.nixfleet-agent = {
  #   enable = true;
  #   url = "wss://fleet.barta.cm/ws";
  #   interval = 5;
  #   tokenFile = "/run/agenix/nixfleet-token";
  #   repoUrl = "https://github.com/markus-barta/nixcfg.git";
  #   user = "mba";
  #   logLevel = "info";
  #   location = "cloud";
  #   deviceType = "server";
  # };

  # Pharos beacon per-host token. Docker Compose reads it as an env_file.
  age.secrets.pharos-beacon-csb0-env = {
    file = secretPath "pharos-beacon-csb0-env.age";
    path = "/run/agenix/pharos-beacon-csb0-env";
    owner = "mba";
    group = "users";
    mode = "0400";
  };

  # ============================================================================
  # UPTIME KUMA - Cloud services monitoring
  # ============================================================================
  # Uptime Kuma now runs as Docker service (consistent with other services)
  # Configuration moved to hosts/csb0/scripts/docker-compose.yml
  # See P6000 task for details
}
