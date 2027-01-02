# hsb1 - Home Server Barta 1 (formerly miniserver24)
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
    host = "hsb1";
    baseSpec = import ./docker/compose-spec.nix;
    exporter = inputs.hostdash.packages.${pkgs.stdenv.hostPlatform.system}.exporter or null;
    selected = [ "hsb1" ];
  };
  # Serve HostDash without the unpublished /joe static board (Mac projection retired).
  hostdashHsb1 =
    inputs.hostdash.packages.${pkgs.stdenv.hostPlatform.system}.hsb1.overrideAttrs
      (old: {
        postInstall = (old.postInstall or "") + ''
          rm -rf "$out/share/hostdash-hsb1/joe"
          # OPS-1097: the lamps are controlled in hausnetz; :8766 is only the API behind it. The
          # card opens that page and reports the service from host evidence alone, since a browser
          # probe would now measure hausnetz.
          substituteInPlace "$out/share/hostdash-hsb1/config.js" \
            --replace-fail 'url: "http://hsb1.lan:8766/", sameHost: true, port: ":8766"' \
                           'url: "http://hausnetz.lan/#/control", path: "hausnetz.lan", probe: false'
        '';
      });
in
{
  imports = [
    ../../modules/kernel-pin.nix
    ../../modules/kernel-cve-guard.nix
    ./hardware-configuration.nix
    ./disk-config.zfs.nix
    ./media-pool.nix # external 4TB USB — Plex media ZFS pool
    ./media-samba.nix # SMB share for /srv/media (Finder access) — independent of tm-*.nix
    ./tm-pool.nix # external 6TB USB — Time Machine ZFS pool (markus/mailina quotas + sanoid)
    ./tm-samba.nix # Samba + vfs_fruit + Avahi for the tm pool's two shares
    ./tm-watch.nix # OPS-226: pages before a Time Machine dataset fills, and when a Mac stops backing up
    ./babycam-watchdog.nix # NIX-151 — probe + self-heal + MQTT telemetry for the kiosk babycam
    ../../modules/hostdash-status.nix # NIX-280 — same-origin runtime status artifact for HostDash
    ./ir-bridge.nix # FLIRC IR receiver -> Sony Bravia IRCC (returned from hsb2)
    ./ir-bridge-watch.nix # OPS-223: pages when the FLIRC is gone, the bridge is down or the TV's Sony API answers 404
    ./aqara-nightlight.nix # OPS-496: LAN/tailnet Aqara light + quiet built-in sounds
    ./farbspiel.nix # OPS-805: LAN/tailnet colour play; OPS-890 pinned lightycon v2 (v3 OFF)
    ./home-config.nix # OPS-158: local-only, secret-gated history; live config stays read-only
    ./tailnet-watch.nix # OPS-185: second tailnet witness (home failure domain) — pages when this host's tailnet view is broken
    ./mailbridge-watch.nix # OPS-196: OAuth/queue health, independently watched by tailnet-watch
    ../../modules/shared/compose-stack # OPS-116 — containers reconciled at switch
    ../../modules/shared/smartd.nix # OPS-485 — SMART disk-health monitoring (bare metal)
    ../../modules/shared/pq-age-identity.nix # OPS-841 — post-quantum hybrid age identity (pilot)
    ../../modules/uzumaki # Consolidated module: fish, zellij, stasysmo
    ../../modules/funkeykid.nix
    ../../modules/zufahrt-gateway # HAUSV-916 — Howie's /zufahrt + /zufahrt5 gateway (tag:paper-desk only)
    # nixfleet-agent is now loaded via flake input (inputs.nixfleet.nixosModules.nixfleet-agent)

    # INSPR-73 (2026-05-04): system-side ssh-authorized — see the
    # inspr.ssh.authorized.users.mba block further down. force=true
    # because hsb1 hokage-injects external operator keys we do not
    # want admitted on this private/family host.
    inputs.inspr-modules.nixosModules.ssh-authorized
    ../../modules/shared/ssh-authorized-nixos.nix
  ];

  # ============================================================================
  # UZUMAKI MODULE - Fish functions, zellij, stasysmo (all-in-one)
  # ============================================================================
  uzumaki = {
    enable = true;
    role = "server";
    fish.editor = "nano";
    stasysmo.enable = true; # System metrics in Starship prompt
  };

  # Allow unfree package for "FLIRC" IR-USB-Module
  # NOTE: keep disabled unless FLIRC receiver returns to hsb1.
  nixpkgs.config.allowUnfreePredicate =
    pkg:
    builtins.elem (lib.getName pkg) [
      "flirc"
    ];

  # Remap ACME BK03 Power key to F13 to prevent accidental shutdowns
  # and allow using it for custom actions (like babycam toggle)
  services.udev.extraRules = ''
    ACTION=="add|change", SUBSYSTEM=="input", ATTRS{name}=="ACME BK03", RUN+="${pkgs.kbd}/bin/setkeycodes 70 191"
  '';

  # Enable local APC UPS monitoring
  # Notes
  #     - The header '## apcupsd.conf v1.1 ##' with a comment is added by NixOS at the beginning
  #     - We do not need the SCRIPTDIR but it is aded by NixOS too with something like
  #       'SCRIPTDIR /nix/store/randomcharacters-apcupsd-scriptdir'
  services.apcupsd = {
    enable = true;
    configText = ''
      UPSCABLE usb
      UPSTYPE usb
      DEVICE
    '';
  };

  # Enable bluetooth
  hardware.bluetooth.enable = true;

  # ── funkeykid (educational keyboard toy) ─────────────────────────────
  # Architecture:
  #   - Docker container (ghcr.io/markus-barta/funkeykid) handles:
  #     → evdev keyboard listener (ACME BK03 via /dev/input, privileged)
  #     → sound playback (paplay via PipeWire)
  #     → MQTT publish to pixdcon for Pixoo display
  #     → web UI at http://hsb1.lan:8081 (config, test mode, file mgmt)
  #   - NixOS provides hardware-level isolation (always active):
  #     → udev rules: strip ACME BK03 from logind/X11 (no host keypresses)
  #     → logind: ignore power/suspend keys (child safety)
  #     → BT reconnect: auto-connect keyboard on boot
  #   - Docker compose: ./docker/compose-spec.nix (funkeykid service), rendered
  #     by composeStack into the system closure
  #   - Data: ~/docker/mounts/funkeykid/ mounted whole as /data (settings.json, sounds/, images/, ai-generated/, archive/; OPS-701)
  services.funkeykid = {
    enable = false; # systemd service off — Docker container runs instead
    hardwareIsolation = true; # udev + logind isolation (MUST stay on)
    bluetoothReconnect = true; # auto-connect ACME BK03 on boot
  };

  # ZFS configuration
  services.zfs.autoScrub.enable = true;

  # ============================================================================
  # FRITZ!BOX SMB MOUNT - Plex Media Storage
  # ============================================================================
  # RESILIENCE: Multiple layers prevent boot failure if mount unavailable:
  # 1. nofail: Boot continues if mount fails
  # 2. x-systemd.automount: Mount on-demand, not at boot
  # 3. x-systemd.idle-timeout: Unmount when idle (reduces lock issues)
  # 4. x-systemd.device-timeout: Give up quickly if device unavailable
  # 5. _netdev: Wait for network before attempting mount
  # ============================================================================
  fileSystems."/mnt/fritzbox-media" = {
    device = "//192.168.1.5/vr-fritz-box-smb";
    fsType = "cifs";
    options = [
      "credentials=/run/agenix/fritzbox-smb-credentials"
      "uid=1000" # mba user
      "gid=100" # users group
      "iocharset=utf8"
      "file_mode=0644"
      "dir_mode=0755"
      # RESILIENCE OPTIONS (prevent boot failure):
      "nofail" # Don't fail boot if mount unavailable
      "x-systemd.automount" # Mount on first access, not at boot
      "x-systemd.idle-timeout=0" # Never auto-unmount (prevent stale handles)
      "x-systemd.device-timeout=10" # Give up after 10s if device unavailable
      "x-systemd.mount-timeout=10" # Give up after 10s if mount fails
      "_netdev" # Wait for network before attempting
      # CIFS STABILITY OPTIONS (prevent stale file handles):
      "vers=3.0" # Use SMB3 protocol
      "cache=loose" # Better performance, cache aggressively
      "actimeo=30" # Attribute cache timeout
      "noserverino" # Don't use server-provided inode numbers
      "noperm" # Don't check permissions on client side
    ];
  };

  fleet.kernelPin.enable = true; # OPS-617: pin the fixed kernel.
  fleet.kernelCveGuard.enable = true; # OPS-617: guard against vulnerable kernels.

  # Accept the route-information option in router adverts, so the Thread
  # network (Matter, IKEA) is reachable via the Apple border routers
  # (HomePods). The kernel default 0 drops the fd8a:df4a:7ac4:1::/64 route
  # (OPS-545, 2026-11-03). default covers the NIC appearing after
  # systemd-sysctl; the udev rule re-applies the enp3s0f0 key on add.
  boot.kernel.sysctl = {
    "net.ipv6.conf.enp3s0f0.accept_ra_rt_info_max_plen" = 64;
    "net.ipv6.conf.default.accept_ra_rt_info_max_plen" = 64;
    "net.ipv6.conf.all.accept_ra_rt_info_max_plen" = 64;
  };

  # Networking configuration
  networking = {
    nameservers = [
      "192.168.1.99" # miniserver99 / AdGuard Home
      "1.1.1.1" # Cloudflare fallback
    ];
    search = [ "lan" ];
    defaultGateway = "192.168.1.1";
    # A server must not rotate its address: IPv6 privacy (temporary) addresses
    # made hsb1 a "different server" to macOS's NetAuthSysAgent every ~30 min
    # and aborted Time Machine backups with EAUTH (OPS-228, 2026-09-23). The
    # stable EUI-64 SLAAC address stays.
    tempAddresses = "disabled";
    resolvconf.useLocalResolver = false;
    hosts = {
      # This DNS/DHCP server itself - local resolution for core services
      "192.168.1.99" = [
        "hsb0"
        "hsb0.lan"
      ];
      # This server itself
      "192.168.1.101" = [
        "hsb1"
        "hsb1.lan"
      ];
      "192.168.1.32" = [
        "kr-sonnen-batteriespeicher"
        "kr-sonnen-batteriespeicher.lan"
      ];
      "192.168.1.102" = [
        "vr-opus-gateway"
        "vr-opus-gateway.lan"
      ];
      "192.168.1.159" = [
        "wz-pixoo-64-00"
        "wz-pixoo-64-00.lan"
      ];
      "192.168.1.189" = [
        "wz-pixoo-64-01"
        "wz-pixoo-64-01.lan"
      ];
    };
    interfaces.enp3s0f0 = {
      ipv4.addresses = [
        {
          address = "192.168.1.101";
          prefixLength = 24;
        }
      ];
    };
    # Firewall configuration
    firewall = {
      enable = false; # Firewall is disabled due to homekit issues (may be revisited later, so we keep settings)
      allowedTCPPorts = [
        80 # HTTP
        443 # HTTPS
        1880 # Node-RED Web UI
        1883 # MQTT
        8765 # Aqara nightlight UI/API (OPS-496); documentation only while firewall is disabled
        8766 # Farbspiel v2 UI/API (OPS-890); documentation only while firewall is disabled
        9000 # Portainer web
        32400 # Plex Media Server
        445 # Samba (Time Machine shares)
        51827 # HomeKit accessory communication
        554 # HomeKit Secure Video RTSP
        5223 # HomeKit notifications (APNS, Apple Push Notification Service)
      ];
      allowedUDPPorts = [
        443 # HTTPS
        5353 # mDNS for HomeKit: Bonjour discovery and CIAO
        41641 # Tailscale WireGuard
      ];
    };
  };

  # Disable fail2ban since firewall is turned off
  services.fail2ban.enable = false;

  # Increase ulimit for influxdb
  security.pam.loginLimits = [
    {
      domain = "*";
      type = "soft";
      item = "nofile";
      value = "8192";
    }
  ];

  # Enable Fwupd
  # https://nixos.wiki/wiki/Fwupd
  services.fwupd.enable = true;

  # Tailscale VPN client (connects to headscale on csb0)
  services.tailscale = {
    enable = true;
    useRoutingFeatures = "client"; # Client mode only
    # Keep the static resolvers (192.168.1.99 AdGuard + 1.1.1.1). With
    # accept-dns at its default (true), tailscaled REPLACES the whole
    # nameserver list with 100.100.100.100 — the Cloudflare fallback is gone
    # and every lookup depends on tailscaled answering. At boot that races the
    # docker stack: on hsb8 (2026-07-25) Home Assistant started first, its
    # tesla_fleet setup died on a DNS timeout, and a failed setup is never
    # retried — the integration stayed dead for four days (OPS-101).
    # Same pref as hsb9. NOTE: extraUpFlags only applies at `tailscale up`;
    # on an already-authenticated host run `sudo tailscale set
    # --accept-dns=false` once (persists in tailscaled.state).
    extraUpFlags = [ "--accept-dns=false" ];
  };

  # OPS-116 — the container stack, rendered from Nix into the closure.
  #
  # 🟢 CUT OVER 2026-08-01 (OPS-118). switch now reconciles this host's
  # containers: a change to the spec -- or to networking.nameservers, which the
  # spec derives from -- recreates exactly the affected services.
  #
  # 🔴 project = "docker" is not a typo. See hosts/hsb1/docker/compose-spec.nix.
  nixcfg.composeStack = {
    enable = true;
    project = "docker";
    stackName = "hsb1";
    reconcile = true;
    # OPS-141: restic-cron builds from ./restic-cron and binds its scripts
    # relatively (repo is truth per hsb1 doctrine) — without this the build
    # context resolves against the /nix/store compose-file dir (hsb8 lesson).
    projectDirectory = "/home/mba/Code/nixcfg/hosts/hsb1/docker";
    # Carried over from hsb1-stack: hsb1-home mounts /etc/hostdash/hsb1, whose
    # target changes every generation while its compose definition does not, so
    # compose correctly sees no change and it would serve a stale page forever.
    postRecreate = [ "hsb1-home" ];
    extraRestartTriggers = [
      hostdashHsb1
      ../../modules/files/hostdash-nginx.conf
      # Bind-mounted nginx snippet needs container recreation after a switch (OPS-461).
      ./docker/hsb1-home-kig.conf
      ./docker/hsb1-home-baustellenspiel.conf
    ];
    # OPS-1039: a rotated relay key recreates the smtp container and nothing else.
    serviceRestartTriggers.smtp = [ config.age.secrets.hsb1-mailrelay-env.file ];
    # OPS-1184: `sudo container-version put pixdcon2-edge TAG@sha256:DIGEST` brings a new version, without a change here.
    versions.pixdcon2-edge = {
      data = [
        "/home/mba/docker/mounts/pixdcon2-edge"
        "/home/mba/docker/mounts/pixdcon/scenes/pixoo/.state"
      ];
      check = "curl -fsS -m 5 http://127.0.0.1:8080/ | grep -F '<title>pixdcon' >/dev/null";
    };
    # All project-docker services are declared here. PIXD-117: also removes
    # the stopped v1 pixdcon container; its bind-mounted data stays on disk.
    removeOrphans = true;
    autoUpdate.enable = true;
    autoUpdate.backup.enable = true;
    # OPS-430: these images still trust a root that was withdrawn after they were built. Drop a name
    # once its image is newer; scripts/container-root-check.py in the ops repository looks into images.
    hostRootCertificates.services = [
      "fritz-tripwire"
      "matter-server"
      "nodered"
      "turbogmailify"
    ];
    hostRootCertificates.nodeServices = [ "nodered" ];
    # OPS-430 (eMudhra): these images carry their own certifi bundle, which still trusts
    # "emSign ECC Root CA - G3" (certifi < 2026.10.19). Mount the system bundle, which no longer
    # trusts the OPS-424 eMudhra roots, read-only over each one. The source is the bundle's immutable store path:
    # a bundle change re-renders the compose file and recreates the containers instead of pinning a
    # stale inode. Targets are each image's certifi.where() on 2026-10-22; they follow the image's
    # Python version. Drop each entry once its image ships certifi >= 2026.10.19
    # (nodered and funkeykid are our own images: OPS-430 step 12).
    spec =
      let
        s = hostdashPharos.spec;
        caBundle = config.environment.etc."ssl/certs/ca-certificates.crt".source;
        # homeassistant is deliberately NOT here (OPS-430 incident 2026-10-22): HA installs custom-integration
        # requirements at startup; the installer upgrades certifi and failed on the read-only file, leaving certifi
        # without __init__.py. HA's own installer already pulls certifi >= 2026.10.19 on hsb1.
        certifiTargets = {
          apprise = "/usr/local/lib/python3.14/site-packages/certifi/cacert.pem";
          nodered = "/usr/src/node-red/.venv/lib/python3.12/site-packages/certifi/cacert.pem";
          funkeykid = "/usr/local/lib/python3.12/site-packages/certifi/cacert.pem";
        };
        withBundle =
          name: svc:
          if certifiTargets ? ${name} then
            svc // { volumes = svc.volumes ++ [ "${caBundle}:${certifiTargets.${name}}:ro" ]; }
          else
            svc;
        # OPS-667: the module owns the keyboard name; funkeykid gets the same one (locks its UI setting),
        # so udev and the container can never disagree.
        withKeyboard =
          name: svc:
          if name == "funkeykid" then
            svc
            // {
              environment = svc.environment ++ [
                "FUNKEYKID_KEYBOARD=${config.services.funkeykid.keyboardName}"
              ];
            }
          else
            svc;
        # OPS-846: labels that hash a ciphertext are resolved here, where the private secrets
        # input is in scope (PIXD-52: rotating the retained env file recreates v2).
        secretRevs = {
          "pixdcon.env-rev=@OPS846_PIXDCON_ENV_REV@" =
            "pixdcon.env-rev=" + builtins.hashFile "sha256" config.age.secrets.hsb1-pixdcon-env.file;
        };
        withSecretRevs =
          _name: svc:
          if svc ? labels then
            svc
            // {
              labels = map (
                l:
                secretRevs.${l}
                  or (if lib.hasInfix "@OPS846_" l then throw "hsb1 compose label unresolved: ${l}" else l)
              ) svc.labels;
            }
          else
            svc;
      in
      s
      // {
        services = lib.mapAttrs (
          name: svc: withSecretRevs name (withKeyboard name (withBundle name svc))
        ) s.services;
      };
  };

  # PIXD-117: no v1 shadow seed after retirement. Recover a missing v2 config
  # from its protected backup; v1's empty config cannot recreate live devices.

  # Enable FLIRC IR-USB-Module
  # NOTE: receiver RETURNED to hsb1 (2026-06-05) — IR bridge in ./ir-bridge.nix.
  hardware.flirc.enable = true;

  # Additional system packages
  environment.systemPackages = with pkgs; [
    # Python environment for debugging and Microsoft Graph integration
    (python3.withPackages (
      ps: with ps; [
        evdev
        paho-mqtt
        msal
        requests
      ]
    ))

    # agenix CLI — makes `agenix -e` / `just edit-secret` work natively on this
    # NixOS host (was Mac-only via home-manager before). NIX-158 phase 3.
    inputs.agenix.packages.x86_64-linux.default

    # Network-related packages
    samba # Enables remote shutdown of Windows PC via Node-RED and HomeKit voice command
    wol # Facilitates wake-on-LAN for Windows 10 PC in Node-RED, triggered by HomeKit voice command
    mosquitto # Only for mosquitto_sub on system level
    usbutils # Provides lsusb and other USB utilities
    #flirc-bin # Command line tool for programming FLIRC
    evtest # For testing input device events
    ## --------------------------------------
    # Packages for kiosk-mode-vlc-cam viewer
    # Note: Packages vlc, openbox, xset
    #   work together to create a kiosk-mode
    #   camera viewer
    ## --------------------------------------
    vlc # Video playback software
    openbox # Lightweight window manager
    xset # X11 user preference utility tool
    pulseaudio # To enable audio forwarding to a homepod
  ];

  # +X11 and VLC kiosk mode configuration
  # Note: kiosk launcher is HM-managed — hosts/hsb1/files/kiosk-autostart.sh (NIX-158).
  services.xserver = {
    enable = true;
    displayManager.lightdm.enable = true;
    windowManager.openbox.enable = true;
  };
  services.displayManager = {
    autoLogin = {
      enable = true;
      user = "kiosk";
    };
    defaultSession = "none+openbox";
  };

  # Configuration for user "kiosk"
  users.users.kiosk = {
    isNormalUser = true;
    description = "Kiosk User";
    extraGroups = [
      "video"
      "audio"
    ];
    hashedPassword = "!";
    home = "/home/kiosk";
    createHome = true;
  };

  # Home Manager configuration for the kiosk user
  home-manager.users.kiosk = {
    home.stateVersion = "23.11";
    # Ensure necessary packages are available to the kiosk user
    home.packages = with pkgs; [
      vlc
      xset
    ];
    # NIX-158: babycam kiosk launcher, now declarative (was the host-only,
    # hand-maintained /home/kiosk/.config/openbox/autostart). Sources camera
    # creds from agenix (/run/agenix/hsb1-tapo-c210-env), not shredded plaintext.
    home.file.".config/openbox/autostart" = {
      source = ./files/kiosk-autostart.sh;
      executable = true;
    };
  };

  # APC UPS MQTT periodic publishing (NIX-158: inlined declaratively, was the
  # unmanaged /home/mba/scripts/apc-to-mqtt.sh; creds now from agenix, not the
  # retired /home/mba/secrets/smarthome.env plaintext). Modeled on hsb0.
  systemd.services.apc-to-mqtt = {
    description = "Publish APC UPS status to MQTT";
    path = [
      pkgs.gawk
      pkgs.gnused
      pkgs.coreutils
      pkgs.util-linux # logger
    ];
    script = ''
      set -euo pipefail

      # Called by systemd timer (polling) or apcupsd NOTIFYCMD (event-driven)
      EVENT="''${1:-timer}"
      logger -t apc-to-mqtt "Triggered by: $EVENT"

      # Source MQTT credentials from agenix (was /home/mba/secrets/smarthome.env)
      source ${config.age.secrets.hsb1-smarthome-env.path}

      # Query UPS status
      apc_status=$(${pkgs.apcupsd}/bin/apcaccess status)

      # Current timestamp in milliseconds
      current_timestamp=$(date +%s%3N)

      # Convert APC status to JSON
      json_status=$(echo "$apc_status" | awk -v timestamp="$current_timestamp" -v event="$EVENT" '
      BEGIN { print "{" }
      NF > 1 {
          gsub(/^[ \t]+|[ \t]+$/, "", $0)
          key = tolower($1)
          $1 = ""
          gsub(/^[ \t]*: /, "", $0)
          gsub(/^[ \t]+|[ \t]+$/, "", $0)
          value = $0
          gsub(/"/, "\\\"", value)
          printf "  \"%s\": \"%s\",\n", key, value
      }
      END {
          printf "  \"__published\": %s,\n", timestamp
          printf "  \"__event\": \"%s\"\n", event
      }
      ' | sed '$ s/,$//')

      # Add closing brace
      json_status="$json_status
      }"

      logger -t apc-to-mqtt "Publishing to MQTT: $json_status"

      # Publish to MQTT for Back-UPS ES 550.
      # The timer's first run at boot can beat the mosquitto container (OPS-525),
      # so retry briefly. A broker that stays down still fails the unit.
      attempt=1
      until ${pkgs.mosquitto}/bin/mosquitto_pub \
        --topic home/wz/battery/ups550 \
        -u "$MOSQITTO_USER_MS24" \
        -P "$MOSQITTO_PASS_MS24" \
        -h "$MOSQITTO_HOST_MS24" \
        -m "$json_status"; do
        [ "$attempt" -lt 3 ] || exit 1
        attempt=$((attempt + 1))
        sleep 10
      done
    '';
    serviceConfig = {
      Type = "oneshot";
      User = "mba";
    };
  };

  systemd.timers.apc-to-mqtt = {
    description = "Timer for APC UPS MQTT publishing";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnBootSec = "1min";
      OnUnitActiveSec = "1min"; # every 1 minutes
      Unit = "apc-to-mqtt.service";
    };
  };

  # MQTT-based VLC Volume Control Service for NixOS
  #
  # This service listens for MQTT messages on the topic 'home/hsb1/kiosk-vlc-volume'
  # and uses the received value to control VLC's volume via telnet.
  #
  # Features:
  # - Securely reads MQTT credentials from an environment file
  # - Validates incoming volume values (range: 0-512)
  # - Controls VLC volume using its generated runtime password for authentication
  # - Comprehensive logging for easy troubleshooting
  #
  # Dependencies:
  # - Requires mosquitto_sub and netcat packages
  # - Expects MQTT credentials in /run/agenix/hsb1-mqtt-client-env
  # - Reads VLC's generated password from /run/user/1001/kiosk-vlc/telnet-password
  # - Assumes VLC is running and listening on 127.0.0.1:4212 for telnet connections
  #
  # Usage:
  # 1. Ensure VLC is running with telnet interface enabled
  # 2. Publish a message to 'home/hsb1/kiosk-vlc-volume' with a value between 0 and 512
  # 3. The service will set VLC's volume accordingly and log the action
  #
  # Logging:
  # - All actions are logged to systemd journal with identifier 'mqtt-volume-control'
  # - View logs with: journalctl -t mqtt-volume-control -f

  systemd.services.mqtt-volume-control = {
    description = "MQTT-based VLC Volume Control Service";
    after = [ "network.target" ];
    wantedBy = [ "multi-user.target" ];

    environment = {
      MQTT_ENV_FILE = "/run/agenix/hsb1-mqtt-client-env";
      VLC_TELNET_PASSWORD_FILE = "/run/user/1001/kiosk-vlc/telnet-password";
    };

    serviceConfig = {
      ExecStart = pkgs.writeShellScript "mqtt-volume-control" ''
        umask 077

        # Enhanced logging function with timestamps
        log() {
          echo "$(date '+%Y-%m-%d %H:%M:%S') - $1" | ${pkgs.systemd}/bin/systemd-cat -t mqtt-volume-control -p info
        }

        # Log script start
        log "Script starting. Attempting to source MQTT environment variables."

        # Source MQTT environment variables
        if [ -f "$MQTT_ENV_FILE" ]; then
          if [ -r "$MQTT_ENV_FILE" ]; then
            # shellcheck source=/dev/null  # agenix-materialized, absent at lint time
            source "$MQTT_ENV_FILE"
            log "MQTT environment variables sourced successfully."

            # Validate that required variables are set
            if [ -z "$MQTT_HOST" ] || [ -z "$MQTT_USER" ] || [ -z "$MQTT_PASS" ]; then
              log "ERROR: One or more required MQTT variables are not set. Please check $MQTT_ENV_FILE"
              exit 1
            fi
          else
            log "ERROR: MQTT environment file is not readable: $MQTT_ENV_FILE"
            exit 1
          fi
        else
          log "ERROR: MQTT environment file not found: $MQTT_ENV_FILE"
          exit 1
        fi

        # Mosquitto 2.1 reads the rest of each options-file line verbatim.
        # Reject line injection and values exceeding its 1024-byte line buffer.
        # Log only the variable name on failure, never its value.
        for name in MQTT_HOST MQTT_USER MQTT_PASS; do
          value="''${!name}"
          if [[ "$value" == *$'\n'* || "$value" == *$'\r'* ]] ||
            ! (LC_ALL=C; [ "''${#value}" -le 1019 ]); then
            log "ERROR: $name is not a supported single-line MQTT option"
            exit 1
          fi
        done
        unset value
        mqtt_options="$RUNTIME_DIRECTORY/mosquitto.options"
        if ! printf '%s\n' "-h $MQTT_HOST" "-u $MQTT_USER" "-P $MQTT_PASS" > "$mqtt_options"; then
          unset MQTT_PASS
          log "ERROR: Could not write MQTT options file"
          exit 1
        fi
        unset MQTT_PASS
        log "DEBUG: MQTT_HOST=$MQTT_HOST, MQTT_USER=$MQTT_USER"

        # Log MQTT connection attempt
        log "Attempting to connect to MQTT broker at $MQTT_HOST"

        # Main loop: Subscribe to MQTT topic and process incoming messages
        ${pkgs.mosquitto}/bin/mosquitto_sub -o "$mqtt_options" -v -t 'home/hsb1/kiosk-vlc-volume' 2>&1 | while read -r topic volume; do
          if [[ $topic == "home/hsb1/kiosk-vlc-volume" ]]; then
            log "Received message with topic: $topic"
            log "Received message with volume $volume"

            # Validate volume range (0-512)
            if [[ "$volume" =~ ^[0-9]+$ ]] && (( volume >= 0 && volume <= 512 )); then
              log "Valid volume received: $volume"

              # NIX-151: record the user's INTENT the moment it is expressed.
              #
              # This file is the reference the babycam watchdog reconciles
              # against, and it is why the watchdog can tell a DELIBERATE mute
              # (volume 0 at bedtime, with the bedroom door open — a nightly
              # habit) apart from an ACCIDENTAL one (a restarted VLC coming up
              # at 0 and silently staying there, which is the NIX-151 bug).
              # Without it, any watchdog would have to guess, and guessing wrong
              # in either direction is unacceptable: un-muting the house at 3am,
              # or leaving a baby monitor mute.
              #
              # Written BEFORE the telnet push, on purpose: this records what
              # was ASKED FOR, not what succeeded. If the push below fails, the
              # watchdog sees the mismatch and re-applies it within a minute.
              echo "$volume" > /var/lib/babycam-watchdog/desired-volume

              # Re-read on every command: autostart rotates this on each launch.
              if ! { [ -r "$VLC_TELNET_PASSWORD_FILE" ] &&
                IFS= read -r vlc_password < "$VLC_TELNET_PASSWORD_FILE" &&
                [ -n "$vlc_password" ]; }; then
                log "WARN: VLC telnet password missing or unreadable; skipping volume push"
                continue
              fi

              # Send volume command to VLC via telnet
              log "Attempting to set VLC volume to $volume"
              if printf '%s\nvolume %s\nquit\n' "$vlc_password" "$volume" | ${pkgs.netcat}/bin/nc -w 5 127.0.0.1 4212 >/dev/null 2>&1; then
                log "Successfully set VLC volume to $volume"
              else
                log "ERROR: Failed to set VLC volume. Is VLC running and listening on port 4212?"
              fi
            else
              log "ERROR: Invalid volume received: $volume. Must be between 0 and 512."
            fi
          else
            log "DEBUG: Unexpected topic: $topic"
          fi
        done

        # Log unexpected exit
        log "ERROR: mosquitto_sub loop exited unexpectedly. Service will restart."
      '';
      Restart = "always";
      RestartSec = "5s";
      User = "kiosk";
      RuntimeDirectory = "mqtt-volume-control";
      RuntimeDirectoryMode = "0700";
      # NIX-151: shared with babycam-watchdog.service (also User=kiosk), which
      # reads desired-volume from here. systemd creates it as kiosk:kiosk.
      StateDirectory = "babycam-watchdog";
      StateDirectoryMode = "0750";
    };
  };

  # NIX-280 — the host answers for its own services, because a browser cannot.

  services.hostdash.status = {
    enable = true;
    pharosExporter = hostdashPharos.exporter;
    host = "hsb1";
    # OPS-766 / HOSTD-91 — nightlight UI
    httpProbes = {
      scrypted = "https://127.0.0.1:10443/";
      homeassistant = "http://127.0.0.1:8123/";
      nodered = "http://127.0.0.1:1880/";
      zigbee2mqtt = "http://127.0.0.1:8888/";
      opusweb = "http://127.0.0.1:3102/";
      plex = "http://127.0.0.1:32400/web";
      pixdcon = "http://127.0.0.1:8080/";
      funkeykid = "http://127.0.0.1:8081/";
      apprise = "http://127.0.0.1:8001/";
      fritz-tripwire = "http://127.0.0.1:9000/";
      nachtlicht = "http://127.0.0.1:8765/";
      farbspiel = "http://127.0.0.1:8766/";
    };
    units = [
      "babycam-watchdog.timer" # NIX-151 — the babycam's guardian
      "mailbridge-watch.timer"
      "tailnet-watch.timer"
      "mqtt-volume-control.service"
      "apc-to-mqtt.timer"
      "docker.service"
      "sshd.service"
      "zfs-scrub.timer" # OPS-766 — replace the not-found per-pool timers
      # OPS-766 — additional units verified live on hsb1
      "ir-bridge.service"
      "ir-bridge-watch.timer"
      "compose-hsb1-update.timer"
      "samba-smbd.service"
      "tm-watch.timer"
      "aqara-nightlight.service" # HOSTD-91 — nightlight controller
      "farbspiel.service" # OPS-890 — lightycon v2 dining-room colour controller (v3 OFF)
    ];
    # The babycam's health is the richest signal on this host — decoder counters that
    # prove frames and audio are actually MOVING, not a socket poke. Carried through to
    # the dashboard verbatim (HOSTD-10).
    mqttEnvFile = config.age.secrets.hsb1-mqtt-client-env.path;
    mqttExtras.babycam = "home/hsb1/babycam/health";
  };

  hokage = {
    hostName = "hsb1";
    userLogin = "mba";
    userNameLong = "Markus Barta";
    userNameShort = "Markus";
    userEmail = "markus@barta.com";
    role = "server-home";
    useInternalInfrastructure = false;
    useSecrets = true;
    useSharedKey = false;
    zfs.enable = true;
    zfs.hostId = "dabfdb01";
    # hokage default (1.5G) starves the dnode cache under 17 containers:
    # arc_dnode_limit 161MB < ~229MB working set -> arc_prune spins (OPS outage 2026-08-07). 4G alone was not enough either:
    # modules/shared/zfs-arc.nix (OPS-1186).
    zfs.arcMax = 4 * 1024 * 1024 * 1024; # 4 GiB
    audio.enable = true; # Required for VLC kiosk
    programs.git.enableUrlRewriting = false;
    # Point nixbit to Markus' repository (not pbek's default)
    programs.nixbit.repository = "https://github.com/markus-barta/nixcfg.git";
    # NOTE: starship & atuin are configured via common.nix (DRY pattern)
    # Disable catppuccin theming - we use Tokyo Night (see theme-hm.nix)
    catppuccin.enable = false;
  };

  # ============================================================================
  # 🚨 SSH KEY SECURITY - CRITICAL FIX FROM hsb8 INCIDENT (2025-11-22)
  # ============================================================================
  # The external hokage server-home module auto-injects external SSH keys
  # (omega@yubikey, omega@rsa, etc). We use lib.mkForce to REPLACE these
  # with ONLY authorized keys.
  #
  # Security Policy: hsb1 allows mba (Markus) SSH keys.
  # ============================================================================
  users.users.mba = {
    # Prevent PAM lockout: Use actual password hash instead of empty initialHashedPassword
    # This overrides common.nix's initialHashedPassword = "" which causes PAM auth failures
    # Password can be changed with `passwd mba` - then update this hash
    # Fix: P6400 / P5012 - Force null on initialHashedPassword to avoid ambiguity
    initialHashedPassword = lib.mkForce null;
    # Plaintext recovery password lives in 1Password — entry "hsb1" (renamed
    # from "miniserver24"); verified against this hash 2026-06-28 (NIX-198).
    hashedPasswordFile = config.age.secrets.hsb1-recovery-password.path;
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
  # force = true here because hsb1 (server-home / hokage profile) injects
  # external operator keys we do NOT want admitted on this private/family
  # host. mkForce-wrap drops them. (Defence-in-depth: matches the
  # `lib.mkForce` posture the previous manual declaration used.)
  inspr.ssh.authorized = {
    enable = true;
    users.mba = {
      trust = config._inspr.trustPresets.personalHosts;
      force = true;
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

  # OPS-1090: emergency user `sos` with a password of its own, tested every day.
  # The pilot of the rollout.
  nixcfg.emergencyLogin = {
    enable = true;
    tailnetAddress = "100.64.0.7";
    lanNetworks = [ "192.168.1.0/24" ]; # home
  };

  # ============================================================================
  # 🚨 PASSWORDLESS SUDO - Lost when removing serverMba mixin
  # ============================================================================
  security.sudo-rs.wheelNeedsPassword = false;

  # ============================================================================
  # AGENIX SECRETS
  # ============================================================================

  # OPS-841 (PQC pilot): host-local ML-KEM-768 + X25519 age identity, added to
  # age.identityPaths next to the SSH host keys. The pilot canary (secrets-pq.nix) uses it.
  services.pqAgeIdentity.enable = true;

  # OPS-841 step B: throwaway canary wrapped only to hsb1's and csb1's hybrid
  # recipients (secrets/secrets-pq.nix). No service reads it; it proves that
  # agenix decrypts a hybrid-only file with the runtime identity copy.
  age.secrets.hsb1-pqc-canary = {
    file = secretPath "hsb1-pqc-canary.age";
    mode = "0400";
  };

  # Fritz!Box SMB credentials for Plex media mount
  age.secrets.fritzbox-smb-credentials = {
    file = secretPath "fritzbox-smb-credentials.age";
    mode = "400";
    owner = "root";
  };

  # Emergency recovery password verifier for users.users.mba.hashedPasswordFile.
  # Root-owned: the consumer is the `users` activation script as root, not a
  # user-level service, so mba has no reason to read its own verifier.
  # MOVE ONLY — password unchanged; the encrypted value is byte-identical to the
  # live /etc/shadow entry, verified before encrypting.
  age.secrets.hsb1-recovery-password = {
    file = secretPath "hsb1-recovery-password.age";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # Samba credentials — used by media-samba.nix now (markus's line), and by
  # tm-samba.nix (markus + mailina) once that's enabled in NIX-295 step 6/7.
  age.secrets.hsb1-tm-smb-env = {
    file = secretPath "hsb1-tm-smb-env.age";
    mode = "400";
    owner = "root";
  };

  # Restic Hetzner secrets (isolated sub2)
  age.secrets.hsb1-restic-env = {
    file = secretPath "hsb1-restic-env.age";
    mode = "400";
    owner = "root";
  };

  age.secrets.hsb1-restic-ssh-key = {
    file = secretPath "hsb1-restic-ssh-key.age";
    mode = "400";
    owner = "root";
  };

  # ============================================================================
  # NIX-158's hsb1-stack unit lived here. SUPERSEDED by nixcfg.composeStack
  # (OPS-116) below, which does the same reconcile but against a store path in
  # the closure rather than the git working tree — so it cannot be changed by a
  # checkout being dirty or on another branch — and derives container DNS from
  # networking.nameservers instead of the file repeating it.
  #
  # Both ran concurrently for one switch on 2026-08-01 and raced on the same
  # compose project, which is why postRecreate/extraRestartTriggers exist: they
  # carry over hsb1-stack's ExecStartPost and its hostdash trigger verbatim.

  environment.etc."hostdash/hsb1".source = hostdashHsb1;

  # OPS-461: /kig/ on hsb1-home (Kinderzimmer 3D sketch). Snippet + content dir, as hsb0's /videos/.
  environment.etc."hsb1-home-kig.conf".source = ./docker/hsb1-home-kig.conf;
  # OPS-1014: /baustellenspiel/ on hsb1-home (three.js game). Snippet + content dir, as /kig/.
  environment.etc."hsb1-home-baustellenspiel.conf".source = ./docker/hsb1-home-baustellenspiel.conf;
  systemd.tmpfiles.rules = [
    "d /var/lib/kig 0755 mba users - -"
    "d /var/lib/baustellenspiel 0755 mba users - -"
    "d /home/mba/docker/mounts/pixdcon2-edge 0755 mba users -"
  ];

  # ============================================================================
  # OPUS SmartHome Stream to MQTT Bridge
  # ============================================================================
  # Install source code directly from GitHub input
  environment.etc."opus-stream-to-mqtt".source = inputs.opus-stream;

  # Secrets for docker-compose (loaded via agenix)
  age.secrets.opus-stream-hsb1 = {
    file = secretPath "opus-stream-hsb1.age";
    mode = "400";
    owner = "mba"; # Needs to be readable by docker compose
  };

  # PIXDCON MQTT credentials
  age.secrets.hsb1-pixdcon-env = {
    file = secretPath "hsb1-pixdcon-env.age";
    mode = "0400";
    owner = "mba";
  };

  # hsb1 Mosquitto broker config + passwd (server-side), delivered encrypted via
  # agenix. conf carries the inline OPUS greennet bridge credential (vendor-locked,
  # LAN-only). owner/group 1883 = mosquitto's uid after its privilege drop
  # (csb0 pins the whole container to 1883; hsb1's image starts as in-container
  # root and drops). NIX-356: 0400 — owner-read covers the dropped broker,
  # in-container root reads via DAC either way; no host principal needs the file.
  age.secrets.hsb1-mosquitto-conf = {
    file = secretPath "hsb1-mosquitto-conf.age";
    mode = "0400";
    owner = "1883";
    group = "1883";
  };
  age.secrets.hsb1-mosquitto-passwd = {
    file = secretPath "hsb1-mosquitto-passwd.age";
    mode = "0400";
    owner = "1883";
    group = "1883";
  };

  # OPS-175: Resend API key for the smtp relay (replaces the Hover mailbox password).
  age.secrets.hsb1-mailrelay-env = {
    file = secretPath "hsb1-mailrelay-env.age";
    mode = "400";
    owner = "mba";
  };

  # Pharos beacon per-host token. Docker Compose reads it as an env_file.
  age.secrets.pharos-beacon-hsb1-env = {
    file = secretPath "pharos-beacon-hsb1-env.age";
    path = "/run/agenix/pharos-beacon-hsb1-env";
    owner = "mba";
    group = "users";
    mode = "0400";
  };

  # NIX-158 phase 3 P2 — single-consumer service secrets migrated from
  # /home/mba/secrets/*.env. env_file consumers, except fritz (file-mount).
  age.secrets.hsb1-zigbee2mqtt-env = {
    file = secretPath "hsb1-zigbee2mqtt-env.age";
    path = "/run/agenix/hsb1-zigbee2mqtt-env";
    mode = "0400";
    owner = "mba";
  };
  age.secrets.hsb1-funkeykid-api-env = {
    file = secretPath "hsb1-funkeykid-api-env.age";
    path = "/run/agenix/hsb1-funkeykid-api-env";
    mode = "0400";
    owner = "mba";
  };
  # OPS-1123 / FUNK-152: master key for funkeykid's AI-account vault. Never rotate without
  # re-encrypting /data/.vault/ai-accounts.json; without it the vault stays locked.
  age.secrets.hsb1-funkeykid-vault-env = {
    file = secretPath "hsb1-funkeykid-vault-env.age";
    path = "/run/agenix/hsb1-funkeykid-vault-env";
    mode = "0400";
    owner = "mba";
  };
  age.secrets.hsb1-opusweb-env = {
    file = secretPath "hsb1-opusweb-env.age";
    path = "/run/agenix/hsb1-opusweb-env";
    mode = "0400";
    owner = "mba";
  };
  age.secrets.hsb1-fritz-tripwire-env = {
    file = secretPath "hsb1-fritz-tripwire-env.age";
    path = "/run/agenix/hsb1-fritz-tripwire-env";
    mode = "0400";
    owner = "mba";
  };
  # OPS-196: turbogmailify config (Hover IMAP password + Google OAuth client +
  # tokens) for the residue mail bridge. Mounted read-only into the container;
  # turbogmailify never writes it back.
  age.secrets.hsb1-turbogmailify-config = {
    file = secretPath "hsb1-turbogmailify-config.age";
    path = "/run/agenix/hsb1-turbogmailify-config";
    mode = "0400";
    owner = "mba";
  };

  # NIX-158 phase 3 P3 — shared smarthome env (HA + funkeykid + nodered).
  age.secrets.hsb1-smarthome-env = {
    file = secretPath "hsb1-smarthome-env.age";
    path = "/run/agenix/hsb1-smarthome-env";
    mode = "0400";
    owner = "mba";
  };

  # NIX-158 phase 3 P3b — the kiosk secret pair.
  #
  # NIX-356: 0400 owner kiosk (kiosk is an isNormalUser with no dedicated
  # group, so owner-read is the clean shape — same pattern as csb1's pharosd
  # fix in NIX-353). Actual readers, audited 2026-08-12:
  #   - mqtt-client-env: mqtt-volume-control + babycam-watchdog (both
  #     User=kiosk, source it in-process) and hostdash-status (root).
  #   - tapo-c210-env: the same kiosk units plus kiosk-autostart.sh (kiosk
  #     session), and scrypted's env_file — which is read CLIENT-side by the
  #     root-run compose units, never by the container itself (the old
  #     "scrypted container reads it" claim was wrong).
  # The mba diagnostic in docs/AUTOMATIONS.md now uses sudo.
  # HAUSV-916: Howie (Amy's assistant) may trigger the access gate. The token stays on
  # grok-amy-box; hsb1 only holds its sha256. Reach: Headscale admits only tag:paper-desk
  # to tcp 100.64.0.7:8475 (csb0 policy-stage2.hujson, T92).
  nixcfg.zufahrtGateway = {
    enable = true;
    listenAddress = "100.64.0.7";
    tokenHashFile = config.age.secrets.hsb1-zufahrt-gw-token-sha256.path;
    mqttEnvFile = config.age.secrets.hsb1-mqtt-client-env.path;
  };
  age.secrets.hsb1-zufahrt-gw-token-sha256 = {
    file = secretPath "hsb1-zufahrt-gw-token-sha256.age";
    mode = "0400";
  };

  age.secrets.hsb1-mqtt-client-env = {
    file = secretPath "hsb1-mqtt-client-env.age";
    path = "/run/agenix/hsb1-mqtt-client-env";
    mode = "0400";
    owner = "kiosk";
  };
  # OPS-890: v3 HA authority; PQC recipient re-wrap is tracked by OPS-897.
  age.secrets.hsb1-lightycon-ha-token = {
    file = secretPath "hsb1-lightycon-ha-token.age";
    # systemd LoadCredential by identifier: absent authority must not stop MQTT.
    # Keep agenix's generation symlink; systemd follows this named-file lookup.
    path = "/run/credstore/hsb1-lightycon-ha-token";
    symlink = true;
    mode = "0400";
    owner = "root";
  };
  # OPS-967: a null attribute name omits the declaration entirely. Check the
  # locked source, before secretPath attempts to copy the not-yet-sealed file.
  # This is pure: secretsDir is the pinned input's store root (also in CI).
  age.secrets.${
    if builtins.pathExists "${secretsDir}/hsb1-lightycon-lametric-sky-key.age" then
      "hsb1-lightycon-lametric-sky-key"
    else
      null
  } =
    {
      file = secretPath "hsb1-lightycon-lametric-sky-key.age";
      path = "/run/credstore/hsb1-lightycon-lametric-sky-key";
      symlink = true;
      mode = "0400";
      owner = "root";
    };
  age.secrets.hsb1-tapo-c210-env = {
    file = secretPath "hsb1-tapo-c210-env.age";
    path = "/run/agenix/hsb1-tapo-c210-env";
    mode = "0400";
    owner = "kiosk";
  };
}
