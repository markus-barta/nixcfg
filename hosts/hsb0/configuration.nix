# hsb0 server for Markus
# Primary Purpose: DNS and DHCP server running AdGuard Home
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
    host = "hsb0";
    baseSpec = import ./docker/compose-spec.nix;
    exporter = inputs.hostdash.packages.${pkgs.stdenv.hostPlatform.system}.exporter or null;
    selected = [ "hsb0" ];
  };
  joeRelease = builtins.fromJSON (builtins.readFile ../csb0/joedesk-release.json);
  joeSet = joeRelease.sets.${joeRelease.active};
  joePushV2 = joeSet.board.data_schema == "v2";
  # OPS-392: disable only staging for rollback; preserve its durable high water.
  joeHouseholdV2StageEnabled = true;
  # JOED-102: only the stager may write the receipt-scan checkpoint.
  joeStageCheckpointDir = "/var/lib/joe-household-v2-stage-checkpoint";
  # OPS-774 / HNET-236: keep the pinned board aligned with this host's routes and status.
  hostdashHsb0 =
    inputs.hostdash.packages.${pkgs.stdenv.hostPlatform.system}.hsb0.overrideAttrs
      (old: {
        postInstall = (old.postInstall or "") + ''
          substituteInPlace "$out/share/hostdash-hsb0/config.js" \
            --replace-fail 'url: "http://hsb0.lan/ops/", sameHost: true, path: "/ops/"' \
                           'url: "http://hausnetz.lan/", sameHost: false, path: "/"' \
            --replace-fail 'name: "In flight", purpose:' \
                           'name: "In flight", container: "hsb0-home", purpose:'
        '';
      });
  joeBoardPusherSource = lib.cleanSourceWith {
    name = "joe-board-pusher-source";
    src = ./docker/joe-board-pusher;
    filter =
      path: type:
      let
        name = builtins.baseNameOf path;
        relative = lib.removePrefix (toString ./docker/joe-board-pusher + "/") (toString path);
      in
      if type == "directory" then
        !builtins.elem name [
          "node_modules"
          "fixtures"
          "tests"
        ]
      else
        builtins.elem name [
          "Dockerfile"
          "package.json"
          "package-lock.json"
          "official-sdk.lock.json"
          "install-official-sdk.py"
          "official-window-reader.py"
        ]
        || builtins.elem relative [
          "contracts.lock.json"
          "contracts/common.schema.json"
          "contracts/data.schema.json"
          "contracts/fleet-config.schema.json"
          "contracts/healthz.schema.json"
          "contracts/history.schema.json"
          "contracts/manifest.json"
          "contracts/reason.schema.json"
          "contracts/results.schema.json"
        ]
        || (lib.hasSuffix ".mjs" name && !lib.hasSuffix ".test.mjs" name);
  };
  joeComposeBase = hostdashPharos.spec;
  joeComposeSpec = joeComposeBase // {
    services = builtins.removeAttrs joeComposeBase.services (
      lib.optional (!joeHouseholdV2StageEnabled) "joe-household-v2-stage"
    );
  };
  # Image tag is pinned explicitly below; source stays for build context + restart triggers.

  # ============================================================================
  # DNS ALLOWLIST - Domains that bypass ad-blocking
  # ============================================================================
  # Add domains here that need to be whitelisted for devices to function
  # Format: "@@||domain.example.com^" (AdGuard Home allowlist syntax)
  # Source: sudo grep 'DEVICE_IP' /var/lib/private/AdGuardHome/data/querylog.json | jq -r '.QH' | sort -u
  # ============================================================================
  dnsAllowlist = [
    # Roborock Vacuum (192.168.1.235 / roborock-vacuum-a226)
    "@@||mqtt-eu-3.roborock.com^" # MQTT broker
    "@@||api-eu.roborock.com^" # API endpoint
    "@@||eu-app.roborock.com^" # App backend
    "@@||euiot.roborock.com^" # IoT endpoint
    "@@||v-eu-2.roborock.com^" # Voice/firmware
    "@@||v-eu-3.roborock.com^" # Voice/firmware
    "@@||vivianspro-eu-1316693915.cos.eu-frankfurt.myqcloud.com^" # Tencent COS (maps)
    "@@||conf-eu-1316693915.cos.eu-frankfurt.myqcloud.com^" # Tencent COS (config)
    "@@||anonymousinfo-eu-1316693915.cos.eu-frankfurt.myqcloud.com^" # Tencent COS (telemetry)
    "@@||cdn.awsde0.fds.api.mi-img.com^" # Xiaomi CDN (firmware/images)
  ];

  # DNS rewrite rules (internal hostnames)
  dnsRewrites = [
    "||csb0^$dnsrewrite=NOERROR;CNAME;cs0.barta.cm"
    "||csb1^$dnsrewrite=NOERROR;CNAME;cs1.barta.cm"
    "||hausnetz.lan^$dnsrewrite=NOERROR;A;192.168.1.99"
    # DHCP option 15 supplies lan, but direct single-label DNS queries need a rule too.
    "||hausnetz^$dnsrewrite=NOERROR;A;192.168.1.99"
  ];
in
assert joeSet.pusher != null && joeSet.executor != null;
{
  imports = [
    ../../modules/kernel-pin.nix
    ../../modules/kernel-cve-guard.nix
    ../../modules/adguard-users-secret.nix # OPS-372 — runtime-only admin verifier
    inputs.hausnetz.nixosModules.default # OPS-207 — only hsb0 runs hausnetz
    ../../modules/hausnetz-cd # OPS-705 — switched off (OPS-1184)
    ../../modules/hausnetz-version # OPS-1184 — the program comes from a link, not from the unit
    ./lg-devmode-renew.nix # OPS-309 — daily webOS Developer Mode renewal
    ./fritz-guest-uplink.nix # OPS-401 — transit uplink for the 7530's guest network (wallboxes)
    ../../modules/shared/compose-stack # OPS-116 — containers reconciled at switch
    ../../modules/shared/smartd.nix # OPS-485 — SMART disk-health monitoring (bare metal)
    ../../modules/shared/pq-age-identity.nix # OPS-841 — post-quantum hybrid age identity (phase C0)
    ../../modules/ib-gateway-session # HOSTD-58 — paper Gateway session supervisor
    ../../modules/paper-desk-executor # OPS-266 — tailnet paper desk executor
    ../../modules/joe-results-producer # JOED-39 — paper-only Results producer
    ../../modules/joedesk-watcher # JOED-149 — unauthenticated JoeDesk/nixcfg state watcher
    ../../modules/agent-mailbox # OPS-272 — Amy/OPS tailnet text mailbox
    ../../modules/joedesk-driver # JoeDesk delivery driver (user service) — DRAFT, disabled
    ./hardware-configuration.nix
    ./disk-config.zfs.nix
    ../../modules/hostdash-status.nix # NIX-280 — same-origin runtime status artifact for HostDash
    ../../modules/uzumaki # Consolidated module: fish, zellij, stasysmo
    # nixfleet-agent is now loaded via flake input (inputs.nixfleet.nixosModules.nixfleet-agent)

    # INSPR-73 (2026-05-04): system-side ssh-authorized — see the
    # inspr.ssh.authorized.users.mba block further down. force=true
    # because hsb0 hokage-injects external operator keys we do not
    # want admitted on this private/family host.
    inputs.inspr-modules.nixosModules.ssh-authorized
    ../../modules/shared/ssh-authorized-nixos.nix
  ];

  fleet.kernelPin.enable = true; # OPS-617: pin the fixed kernel.
  fleet.kernelCveGuard.enable = true; # OPS-617: guard against vulnerable kernels.

  # OPS-207: bridged HostDash reaches the host; TCP 8377 stays closed on the LAN.
  # Options: hausnetz@41063ad3 nix/module.nix:44-278.
  # seed keeps its null default (:65-73). discovery.leasesFile defaults to
  # AdGuard's leases.json because AdGuard runs DHCP here (:30-38,154-174).
  # HNET-228 (approved 2026-10-17, see the ticket): a root hausnetz-leases unit
  # copies it to /run/hausnetz-leases (0640, group hausnetz-leases); hausnetz
  # reads only the copy (:333-385,462-463). Leases are optional enrichment, not
  # a dependency.
  # The module owns the initially empty StateDirectory (:428); no data import.
  inspr.hausnetzCd = {
    enable = true;
    # OPS-1184: off, releases come with hausnetz-version. The module still makes /run/hsb0-deploy.lock; all of it goes
    # away after the first real release by command.
    allowLive = false;
  };

  # OPS-1184: `sudo hausnetz-version put vVERSION` brings a release without a change here, as long as it needs no other
  # options or rights. The pin in flake.nix is the frame, and the release that runs until the first one by command.
  nixcfg.hausnetzVersion = {
    enable = true;
    source = inputs.hausnetz;
    inherit (inputs) nixpkgs;
    deployLock = "/run/hsb0-deploy.lock";
  };

  services.hausnetz = {
    enable = true;
    listen = "0.0.0.0:8377";
    # HNET-417 (pin 57): the process answers 403 to any TCP peer outside this list; proxy headers are
    # ignored. nginx in hsb0-home dials from docker_default (172.18.0.0/16). SYN captures on 2026-11-01
    # showed no other production peer and no container sits on docker0. A missing bridge passes eval,
    # then nginx gets 403. A rollback below pin 57 must remove this option as well.
    allowFrom = [
      "127.0.0.1/32"
      "::1/128"
      "172.18.0.0/16"
    ];
    # HNET-236 (pin 23): the HostDash declaration for this host is read-only enrichment (GET only, no
    # proxies, no redirects, 4 s timeout, 1 MiB/64 KiB caps, outside the instance lock); the key is
    # the HostDash declaration name, the base keeps /config.js and /status/ at the root after OPS-413.
    # OPS-374: hsb1's board too. Neither board has a manifest.json; hausnetz then reads config.js. Both
    # hosts are read at the same time: a missing or slow hsb1 shows as "unknown" and holds up only the
    # list of declared services, by at most 4 s every 30 s.
    hostdashSources = {
      "hsb0" = "http://192.168.1.99/";
      "hsb1" = "http://192.168.1.101/";
    };
    # HNET-732 (pin 99, OPS-820; go for both targets on the Desk, capability review done): Lights in Smarthome.
    # hausnetz dials only Farbspiel on hsb1 at this literal address (GET /api/status, POST /api/settings, /api/start,
    # /api/stop; no redirects, no proxy) while a page with the section is open or on a press; Farbspiel accepts
    # 192.168.1.0/24 peers and Host 192.168.1.101:8766. allowedHosts: a press must carry Host hausnetz.lan (nginx
    # server_name in hsb0-home) or a literal address, so a page under a foreign name cannot press (DNS rebinding).
    # A rollback below pin 99 must remove both options.
    lights.farbspiel = "192.168.1.101:8766";
    # HNET-763 (pin 104, OPS-842; capability review YES): the caption under Farbspiel's name on the Control page,
    # display text only (sent to no service). Keeps today's caption; the empty default would drop it. A rollback
    # below pin 104 must remove this option first (older modules refuse it).
    lights.farbspielLabel = "Ensis pendant, dining room";
    allowedHosts = [ "hausnetz.lan" ];
    # HNET-735 step 2 (OPS-843): refuse (421) every write and every read beyond the page, its files, /healthz
    # and /readyz whose Host is neither a literal address, localhost nor allowedHosts. The 24 h observe window
    # from 2026-12-02 20:35 logged no request that enforce would refuse. Rollback: remove this line (observe).
    hostCheck = "enforce";
    firewallInterfaces = [
      "br-+"
      "docker0"
    ];
    discovery = {
      openFirewallMdns = true;
      # OPS-355: nix/module.nix:217-248,326-330; UDP 1901 on mdnsInterfaces only.
      openFirewallSsdp = true;
      mdnsInterfaces = [ "enp2s0f0" ];
      # OPS-355 (approved 2026-10-17, see the ticket): ARP/DHCP listener
      # between scans; passiveInterfaces defaults to mdnsInterfaces (LAN only,
      # asserted non-empty). Grants the unit CAP_NET_RAW and AF_PACKET only
      # (nix/module.nix:30,250-276,290-295,449-456,479-480); nothing is sent.
      passive = true;
      # OPS-355 (approved 2026-10-17, see the ticket): the web source (HNET-238,
      # discovery.webCheck, :176-187) and the Starlink dish status (HNET-48,
      # top-level starlink, :81-92) keep their module defaults (on). Both are
      # outgoing only, with no firewall or capability change; false adds
      # --web-check=false or --starlink=false to the unit (:406-407).
    };
    # HNET-45 (Markus's go 2026-10-27 09:12, new capability; see the ticket):
    # recover Shellies that fell back to their own AP over the spare BCM4331
    # radio (OPS-470). Options: hausnetz@26472082 (pin 50; adds shellyHeal.addressing, default dhcp) nix/module.nix.
    # The module runs its own wpa_supplicant on the interface, keeps it
    # NM-unmanaged and isolates it with an INPUT drop and its own FORWARD
    # chain (:454-490, :512-545). Credential paths are runtime strings
    # passed through LoadCredential (:671), so the agenix files below stay
    # root 0400.
    # Rollout: detect ran first with pin 48, heal followed on 2026-10-27, and
    # the first real attempt showed the built-in b43 associates but passes no
    # data. Since 2026-10-27 17:02 an Edimax EW-7811Un USB stick (RTL8188CUS,
    # in-kernel rtl8192cu) is plugged into hsb0; heal runs on it (Markus: "use
    # what works best", HNET-45). Its name is USB-path based (stable on this
    # port). The b43 stays loaded, idle and NM-unmanaged (wl* glob). The Shelly
    # fallback AP ignored the static default .200 (no ARP reply, 17:17) but
    # serves a DHCP client at .2 (Markus's phone, 17:2x), so the radio uses
    # 192.168.33.2/24 until the DHCP mode (HNET-407) ships; no gateway or DNS.
    shellyHeal = {
      mode = "heal";
      interface = "wlp0s26f7u1u3";
      # Pin 50 defaults to DHCP; hsb0 keeps the proven static .2 until a heal
      # succeeds, then DHCP comes as its own change (HNET-45/HNET-407).
      addressing = "static";
      address = "192.168.33.2/24";
      # Supervised first run; the module default is "5m".
      scanInterval = "1m";
      wifiSsid = "JHW2211-2.4";
      wifiPskFile = config.age.secrets.hsb0-hausnetz-wifi-psk.path;
      mqttServer = "192.168.1.101:1883";
      mqttUser = "smarthome";
      mqttPasswordFile = config.age.secrets.hsb0-hausnetz-mqtt-password.path;
      telegramCredentialFile = config.age.secrets.hsb0-hausnetz-telegram.path;
      allowMacsFile = config.age.secrets.hsb0-hausnetz-shelly-allow.path;
      # HNET-44 (pin 56; Markus on Desk b12218e9, 2026-10-30: "Yes, read-only,
      # Shellies on the heal list"): one receive-only MQTT session to the broker
      # above carrying one "<prefix>/#" filter per allowlisted Shelly (its whole
      # topic subtree); never publishes, no will. Prefixes come from periodic
      # read-only LAN HTTP GETs of each allowlisted Shelly's identity and MQTT
      # config. Reuses the mqtt-password and shelly-allow LoadCredential
      # entries; no new listener, port or secret. Set explicitly (module default
      # is also true) so the approved capability is visible here; false opts out.
      mqttPresence = true;
    };
    # HNET-431 (pin 59; Markus via LEAD, 2026-11-02 17:30: "permission granted for HNET"): one
    # Smarthome automations file, read by hausnetz. The module adds group hausnetz-smarthome, a tmpfiles
    # rule for this folder (root, that group, 2775) and the group on the unit; no listener, port or
    # outbound path. mba writes the file (below), by temp file and rename, mode 0640.
    smarthomeFile = "/var/lib/hausnetz-smarthome/automations.json";
    # OPS-582 / HNET-469: static HTML sheets; publish HTML first, sheets.json last by atomic rename.
    # Writers join hausnetz-sheets and publish 0640 files.
    sheetsDir = "/var/lib/hausnetz-sheets";
    # OPS-1112 / HNET-883 (pin 132; capability review by MAC-LEAD 2026-12-18): Sheets "Copy link" builds the
    # link from this tailnet address, so it works in the family tailnet only. Rollback: remove this line;
    # a re-pin below 132 must remove it too (older modules lack the option).
    shareOrigin = "http://100.64.0.6:8378";
    # OPS-1089 / HNET-871 (pin 127; Markus 2026-12-17 11:16, new capability; see the ticket): a private energy
    # store in hausnetz's own state directory, and the invoice reader: a root-owned socket (group
    # hausnetz-invoice) that starts one confined process per PDF, without network. No new port, outbound
    # connection or credential. The page has no login yet (HNET-840). Rollback: remove this line; the energy
    # folder stays. A re-pin below 122 must remove it too (older modules lack the option).
    energy.enable = true;
    # HNET-837: the sensors for the live values and the links to the other houses. In a file on this host, because it holds
    # the addresses of devices; root-owned, readable by the service, read at the start of hausnetz.
    energy.liveFile = "/var/lib/hausnetz-energy/live-2027.json";
    # HNET-1000: hourly market prices from api.awattar.at (public data, the request names only a month)
    energy.marketPrices = true;
    # HNET-1000: the finished report of 2026 and the guest's parking place; both files lie on this host only
    energy.yearsDir = "/var/lib/hausnetz-energy/years";
    energy.guestFile = "/var/lib/hausnetz-energy/guest.json";
    # HNET-994: map, film and tab icon of this house; the files lie on the host only
    placeDir = "/var/lib/hausnetz-place";
    # OPS-703 / HNET-556 (pin 65; Markus 2026-11-26 07:10Z, go record on HNET-556): read-only link to
    # Home Assistant on hsb1 for floors, areas and devices. The client sends only the auth message and
    # three registry list commands (module :344-375). HA user "hausnetz" is non-admin (system-read-only,
    # local_only, OPS-673). Plain http only to this literal LAN IP inside localNetworks; no hostname.
    # Writes, admin rights, other hosts or networks need a new go. Rollback below pin 65 must also
    # remove this block (r64's module has no homeAssistant options).
    homeAssistant = {
      url = "http://192.168.1.101:8123";
      localNetworks = [ "192.168.1.0/24" ];
      tokenFile = config.age.secrets.hsb0-hausnetz-ha-token.path;
    };
    # HNET-979 (pin 144; new capability, the owner's go is on the ticket): charges
    # the car when power is cheap. hausnetz reads seven values of the car and the hourly prices with the token above. With
    # controlTokenFile (HA user "hausnetz-car": no admin, local only) it sends four fixed commands: charging on, charging
    # off, charge limit 50 to 100, read again; only while the car is plugged in at home, and nothing in the mode "Aus",
    # which is how it starts. Rollback: previous generation, or drop controlTokenFile to only read. Before a re-pin
    # below 146 drop model and modelTurn; below 144 choose "Aus" and drop this block (older modules lack the options).
    car = {
      name = "Model X";
      entities = "model_x_markus";
      price = "sensor.epex_spot_data_total_price";
      batteryKWh = 86;
      wallKW = 11;
      # A path on the server, as text: the licence is for private use only, so the file stays out of this repo and the store.
      picture = "/var/lib/hausnetz-car/model-x.webp";
      # HNET-983: the same model in 3D (GLB, at most 4 MiB), same place, same licence. modelTurn brings its front to the left.
      model = "/var/lib/hausnetz-car/model-x.glb";
      modelTurn = 132;
      credits = [
        {
          text = "3D-Modell: geyges, angepasst";
          link = "https://sketchfab.com/3d-models/tesla-model-x-plaid-2021-10e3e02cb14e40419e54151d2144c01a";
        }
        {
          text = "Räder: BloxBloger, CC BY-NC 4.0, angepasst";
          link = "https://sketchfab.com/3d-models/2025-tesla-model-y-619601e7800d418da5922c4fa7833f74";
        }
      ];
      controlTokenFile = config.age.secrets.hsb0-hausnetz-car-control-token.path;
    };
  };
  # HNET-431 / OPS-582: mba publishes the Smarthome automations file and static sheets above.
  users.users.mba.extraGroups = [
    "hausnetz-smarthome"
    "hausnetz-sheets"
  ];
  systemd.services.hausnetz.serviceConfig = {
    MemoryMax = "512M";
    CPUQuota = "50%";
    Nice = 10;
  };

  # OPS-1051: capture in-memory state before the independent 02:00 Restic run.
  systemd.services.hausnetz-export = {
    description = "Save a verified Hausnetz export for Restic";
    after = [ "hausnetz.service" ];
    path = with pkgs; [
      coreutils
      curl
      unzip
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
        --header 'Host: hausnetz.lan' --output "$tmp" http://127.0.0.1:8377/api/export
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

  # HNET-45: Shelly recovery credentials, read only by systemd through the
  # hausnetz unit's LoadCredential. Telegram is token then chat id, and the
  # allowlist is one MAC per line, so no MAC is ever in this public repo.
  age.secrets.hsb0-hausnetz-wifi-psk = {
    file = secretPath "hsb0-hausnetz-wifi-psk.age";
    mode = "400";
  };
  age.secrets.hsb0-hausnetz-mqtt-password = {
    file = secretPath "hsb0-hausnetz-mqtt-password.age";
    mode = "400";
  };
  age.secrets.hsb0-hausnetz-telegram = {
    file = secretPath "hsb0-hausnetz-telegram.age";
    mode = "400";
  };
  age.secrets.hsb0-hausnetz-shelly-allow = {
    file = secretPath "hsb0-hausnetz-shelly-allow.age";
    mode = "400";
  };
  # OPS-703: HA token of the non-admin user "hausnetz" (OPS-673), root 0400, handed to the unit only
  # through LoadCredential (hausnetz-ha-token); never in the store.
  age.secrets.hsb0-hausnetz-ha-token = {
    file = secretPath "hsb0-hausnetz-ha-token.age";
    mode = "400";
  };
  # HNET-979: HA token of the non-admin user "hausnetz-car", the only one that may switch the car. Same handling
  # (LoadCredential hausnetz-car-control-token).
  age.secrets.hsb0-hausnetz-car-control-token = {
    file = secretPath "hsb0-hausnetz-car-control-token.age";
    mode = "400";
  };

  # NixOS does not include ssh_config.d. Match localuser scopes the existing
  # read-only deploy key to root's private-input fetches, not other users.
  programs.ssh.extraConfig = lib.mkBefore ''
    Match host github.com localuser root
      IdentityFile /root/.ssh/hausnetz_deploy
      IdentitiesOnly yes
    Host *
  '';
  # Published host key: https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints
  programs.ssh.knownHosts."github.com".publicKey =
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl";

  # OPS-266 — paper intents from tailnet desks. No token and no GitHub queue.
  nixcfg.paperDeskExecutor.enable = true;
  # In v1 mode, flag-off restores the previous matching image. Never retag it.
  nixcfg.paperDeskExecutor.image = lib.mkIf (
    !joeHouseholdV2StageEnabled && !joePushV2
  ) "hsb0-joe-board-pusher:flat-net-reconcile-perf-202610010310";
  # JOED-39: paper-only Results producer to csb0's v2 inbox (OPS-354); switch gates in the RUNBOOK.
  nixcfg.joeResultsProducer = {
    # The inbox route exists only on the v2 board: a rollback to v1 (active != "v2") turns the producer off
    # in the same hsb0 switch, so the bearer is never posted to a missing route (JOED nix1059 gate).
    enable = joeRelease.active == "v2";
    endpoint = "https://cs0.barta.cm/joe/inbox/results";
    ingressHost = "cs0.barta.cm";
    # csb0's declarative public IPv4: hosts/csb0/configuration.nix, ens3.
    ingressAddress = "89.58.63.96";
    # OPS-556: DEVOPS sets a fixed Vienna YYYY-MM-DD at deployment after JOED review.
    # JOED-196 (JOED Opus gate H1, 2026-11-16): 2026-11-18, the first day fully after the
    # JOED-196 activation (Tue 11-17 22:30), so no mirrored J/Joe close is ever recorded.
    # Keep this pin on rollback; null disables recording and admits no earlier days.
    equityCloseFirstDay = "2026-11-18";
    # Default KEEP policy and existing household token (systemd LoadCredential).
  };
  # JOED-43 capture-only (Amy 2026-10-18, Markus Desk 0da0c361): durable Results
  # capture remains fail-open in the executor and shares the producer's KEEP set.
  nixcfg.paperDeskExecutor.resultsCaptureEnabled = true;
  # High-volume paper learning. j, j2, j5 and joe: 25 new orders a New York
  # day, 10 concurrent names, EUR 300 daily risk. j3, j4 and joel stay at the
  # Stage-0 defaults (2, 3, EUR 50). Fleet caps are 40 names and EUR 1350
  # (4 * 300 + 3 * 50). perNameRiskEur, notional, KEEP and HALT stay put.
  nixcfg.paperDeskExecutor.brakes = {
    fleetConcurrent = 40;
    fleetDailyRiskEur = 1350;
    desks =
      lib.genAttrs
        [
          "j"
          "j2"
          "j5"
          "joe"
        ]
        (_desk: {
          newPerDay = 25;
          concurrent = 10;
          dailyRiskEur = 300;
        });
  };

  # OPS-272 — caller identity comes from the tailnet source address.
  nixcfg.agentMailbox.enable = true;

  # JOED-149 — deliver to amy through the hsb0 mailbox self-address sender.
  nixcfg.joedeskWatcher = {
    enable = true;
    opsMailboxUrl =
      with config.nixcfg.agentMailbox;
      "http://${listenAddress}:${toString listenPort}/v1/messages";
    mailboxReady = true;
  };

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
    stackName = "hsb0";
    # 🟢 CUT OVER 2026-08-01 (OPS-120).
    reconcile = true;
    projectDirectory = "/home/mba/Code/nixcfg/hosts/hsb0/docker";
    postRecreate = [ "hsb0-home" ];
    extraRestartTriggers = [
      hostdashHsb0
      joeBoardPusherSource
      # Bind-mounted nginx configuration needs container recreation after a switch.
      ../../modules/files/hostdash-nginx.conf
      ./docker/hsb0-home-hausnetz-redirect.conf
      ./docker/hsb0-home-hausnetz.conf
      ./docker/hsb0-home-inflight.conf
      ./docker/hsb0-home-videos.conf
      ./docker/hsb0-home-fleet.conf
    ];
    # OPS-1039: a rotated relay key recreates the smtp container and nothing else.
    serviceRestartTriggers.smtp = [ config.age.secrets.hsb0-mailrelay-env.file ];
    # ncps must not start on an empty /var/lib/ncps — the old docker-ncps
    # ordering unit was a phantom (QA-2). Wants+After, not Requires: the stack
    # must not fail outright if the cache mount does.
    extraAfter = [ "var-lib-ncps.mount" ];
    # Safe HERE: all project-docker containers are declared in the spec
    # (verified live 2026-08-01) — reaps the retired watchtower container.
    removeOrphans = true;
    autoUpdate.enable = true;
    # OPS-430: these images still trust a root that was withdrawn after they were built. Drop a name
    # once its image is newer; scripts/container-root-check.py in the ops repository looks into images.
    hostRootCertificates.services = [ "ncps" ];
    # OPS-789: held by hausnetz-cd and every manual switch, build and rollback included.
    autoUpdate.deployLocks = [ "/run/hsb0-deploy.lock" ];
    autoUpdate.excludeFromPull = [
      "joe-board-pusher"
    ]
    ++ lib.optional joeHouseholdV2StageEnabled "joe-household-v2-stage";
    # OPS-556 / JOED-196 r24 (desk equity closes, fixed first day 2026-11-18): household-v2-switch-set-r24-202611172230, selected
    # only by the release set. Shared-image rollback retains r23 (OPS-556); the separate
    # current v1 set retains household-v2-switch-set-r16d-202610201800. No rebuild on switch.
    spec = lib.recursiveUpdate joeComposeSpec (
      lib.recursiveUpdate
        {
          services.paper-desk-executor = config.nixcfg.paperDeskExecutor.serviceSpec;
          services.joe-board-pusher = {
            build = "${joeBoardPusherSource}";
            image =
              if joeHouseholdV2StageEnabled || joePushV2 then
                joeSet.pusher.image
              else
                "hsb0-joe-board-pusher:flat-net-reconcile-perf-202610010310";
            pull_policy = "never";
            environment =
              (map (
                entry:
                if lib.hasPrefix "JOE_EQUITY_CLOSE_FIRST_DAY=" entry then
                  "JOE_EQUITY_CLOSE_FIRST_DAY=${
                    if config.nixcfg.joeResultsProducer.equityCloseFirstDay == null then
                      ""
                    else
                      config.nixcfg.joeResultsProducer.equityCloseFirstDay
                  }"
                else
                  entry
              ) joeComposeBase.services.joe-board-pusher.environment)
              ++ [
                "JOE_EXECUTOR_CLIENT_IDS=${builtins.toJSON (builtins.attrValues config.nixcfg.paperDeskExecutor.clientIds)}"
              ]
              ++ lib.optional joeHouseholdV2StageEnabled "JOE_V2_STAGE_SOCKET=/run/joe-household-v2/stage.sock"
              ++ lib.optional joePushV2 "JOE_PUSH_SCHEMA=inspr.joe.household.v2"
              # JOED-149: revision 11 adds proven desk DAY conversion observations.
              # The pusher and stager both need it (README "Two proven Today conversions").
              # Set both to "10" for rollback; remove both to return to rev 9.
              # v2 set only: the v1 "current" set keeps its pre-v2 baseline (v2-contracts test).
              ++ lib.optional joePushV2 "JOE_V2_CONTRACT_REV=11";
          }
          // lib.optionalAttrs (joeHouseholdV2StageEnabled || joePushV2) {
            volumes =
              joeComposeBase.services.joe-board-pusher.volumes
              ++ lib.optional joeHouseholdV2StageEnabled "/run/joe-household-v2:/run/joe-household-v2:rw"
              ++ lib.optional joePushV2 "/var/lib/joe-board-pusher/v2:/var/lib/joe-board-pusher/v2:ro";
          };
        }
        (
          lib.recursiveUpdate
            (lib.optionalAttrs config.nixcfg.agentMailbox.enable {
              services.agent-mailbox = config.nixcfg.agentMailbox.serviceSpec;
            })
            (
              lib.optionalAttrs joeHouseholdV2StageEnabled {
                services.joe-household-v2-stage = {
                  build = "${joeBoardPusherSource}";
                  image = joeSet.pusher.image;
                  pull_policy = "never";
                }
                // lib.optionalAttrs joePushV2 {
                  # JOED-149: the supervisor forwards revision 11 to the stager child.
                  # JOED-102: append, never replace. recursiveUpdate replaces lists, so a bare list here
                  # would drop the base JOE_V2_STAGE_CHECKPOINT_DIR and bring back the full cold scan.
                  environment = (joeComposeBase.services.joe-household-v2-stage.environment or [ ]) ++ [
                    "JOE_V2_CONTRACT_REV=11"
                  ];
                };
              }
            )
        )
    );
  };

  # JOED-102 (L1): protect the checkpoint from other writers in the evaluated compose spec,
  # so a list-replacing overlay or a new mount fails the build before any switch.
  # Paths are compared canonically (repeated slashes, ".", "..", relative and "~" sources), indirect
  # mounts (volumes_from the stager, named volumes bound to a host path) count as mounts, and the
  # environment is judged by its effective value (bare keys inherit; the last assignment wins).
  # Residual: env_file contents cannot be read at eval time. The mount checks are the real boundary.
  assertions =
    let
      stack = config.nixcfg.composeStack;
      services = stack.spec.services;
      topVolumes = stack.spec.volumes or { };
      stageName = "joe-household-v2-stage";
      stage = services.${stageName} or null;
      checkpointVar = "JOE_V2_STAGE_CHECKPOINT_DIR";
      canon =
        p:
        let
          abs =
            if lib.hasPrefix "/" p then
              p
            else if p == "~" || lib.hasPrefix "~/" p then
              "/root/${lib.removePrefix "~" p}"
            else
              "${stack.projectDirectory}/${p}";
          step =
            acc: seg:
            if seg == "" || seg == "." then
              acc
            else if seg == ".." then
              (if acc == [ ] then [ ] else lib.init acc)
            else
              acc ++ [ seg ];
        in
        "/" + lib.concatStringsSep "/" (builtins.foldl' step [ ] (lib.splitString "/" abs));
      isPath = src: lib.hasPrefix "/" src || lib.hasPrefix "." src || lib.hasPrefix "~" src;
      # host path behind a named volume, if its driver binds one
      namedPath =
        name:
        let
          device = (topVolumes.${name} or { }).driver_opts.device or null;
        in
        if device == null then null else canon (toString device);
      hostPath =
        v:
        if builtins.isAttrs v then
          (
            if (v.type or "volume") == "bind" then
              canon (toString (v.source or ""))
            else if (v.type or "volume") == "volume" && (v.source or null) != null then
              namedPath v.source
            else
              null
          )
        else
          let
            src = builtins.head (lib.splitString ":" (toString v));
          in
          if isPath src then canon src else namedPath src;
      # equal to, inside, or above the checkpoint dir ("/" is above everything)
      overlaps =
        p:
        p != null
        && (
          p == joeStageCheckpointDir
          || lib.hasPrefix "${joeStageCheckpointDir}/" p
          || p == "/"
          || lib.hasPrefix "${p}/" joeStageCheckpointDir
        );
      fromStage =
        ref:
        let
          bare = lib.removePrefix "container:" (lib.removePrefix "service:" (toString ref));
          target = builtins.head (lib.splitString ":" bare);
        in
        target == stageName || target == (stage.container_name or stageName);
      envPairs =
        s:
        let
          e = s.environment or [ ];
        in
        if builtins.isList e then
          map (
            entry:
            let
              parts = lib.splitString "=" (toString entry);
            in
            {
              key = builtins.head parts;
              value = if builtins.length parts > 1 then lib.concatStringsSep "=" (builtins.tail parts) else null;
            }
          ) e
        else
          lib.mapAttrsToList (k: v: {
            key = k;
            value = if v == null then null else toString v;
          }) e;
      effective =
        s:
        let
          hits = builtins.filter (pair: pair.key == checkpointVar) (envPairs s);
        in
        if hits == [ ] then null else (lib.last hits).value;
      leaking = lib.attrNames (
        lib.filterAttrs (
          name: s:
          name != stageName
          && (
            # OPS-1051: this exact read-only backup bind cannot write the checkpoint.
            # Check every other mount, even on the backup service.
            lib.any (
              v: !(name == "restic-cron-hetzner" && v == "/var/lib:/backup/var/lib:ro") && overlaps (hostPath v)
            ) (s.volumes or [ ])
            || lib.any fromStage (s.volumes_from or [ ])
            || lib.any (pair: pair.key == checkpointVar) (envPairs s)
          )
        ) services
      );
    in
    [
      {
        assertion =
          stage == null
          || (
            effective stage == joeStageCheckpointDir
            && lib.elem "${joeStageCheckpointDir}:${joeStageCheckpointDir}:rw" (stage.volumes or [ ])
          );
        message = "JOED-102: joe-household-v2-stage must end up with ${checkpointVar}=${joeStageCheckpointDir} (effective value; a later or empty assignment disables it) and its rw mount (did an overlay replace the environment or volumes list instead of appending?)";
      }
      {
        assertion = leaking == [ ];
        message = "JOED-102: only joe-household-v2-stage may mount or name ${joeStageCheckpointDir} except for restic-cron-hetzner's exact read-only /var/lib bind; offending services: ${lib.concatStringsSep ", " leaking}";
      }
    ];

  # OPS-128: hsb0 was the one host with the prune SERVICE but no TIMER — docker
  # had never pruned and reached 108 G (dangling images + openclaw build cache)
  # before the 2026-08-02 cleanup. Same weekly safe-tier prune hsb8 runs;
  # dangling-only, never `-a`.
  virtualisation.docker.autoPrune = {
    enable = true;
    dates = "weekly";
  };
  # OPS-1127: "system prune" also deletes stopped containers, on 2026-12-21 the planned-off
  # ib-gateway with its image. Images and build cache only; an image that a stopped
  # container uses is kept.
  systemd.services.docker-prune.serviceConfig.ExecStart = lib.mkForce [
    "${lib.getExe config.virtualisation.docker.package} image prune -f"
    "${lib.getExe config.virtualisation.docker.package} builder prune -f"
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

  # NOTE: starship and atuin are configured in common.nix (via commonServerModules)

  # ZFS configuration
  services.zfs.autoScrub.enable = true;

  # ============================================================================
  # UPS Monitoring — Eaton Ellipse PRO 650 DIN via NUT (NIX-297 / NIX-135)
  # ============================================================================
  # WAS: services.apcupsd (APC Back-UPS BX500MI). That unit is FAULTY — it falsely
  # rejects healthy mains as "high line voltage" and cuts to battery for no reason
  # (LINEV 230-234 V against a HITRANS of 295 V, independently confirmed against the
  # Sonnen powermeter). It has been replaced by an Eaton, so apcupsd has to go: it is
  # APC-only.
  #
  # apcupsd DOES half-talk to the Eaton over generic USB HID, which is a trap worth
  # naming: it reports model/serial/charge/runtime, but `OUTPUTV` and `LINEFREQ` come
  # back as 0.0 and `LINEV` is MISSING ENTIRELY. The failure that started NIX-135 was a
  # UPS lying about line voltage — running it on a stack that cannot read line voltage
  # at all would be a poor joke. Partial telemetry that looks complete is exactly the
  # class of bug this fleet keeps getting bitten by.
  #
  # NUT is vendor-neutral, fully local, no cloud. `nut-scanner -U` identified the device
  # unprompted and picked the driver itself:
  #     driver "usbhid-ups" | vendorid 0463 | productid FFFF
  #     vendor "EATON"      | product "Ellipse PRO" | serial "G355V01095"
  # which is the HCL "support level 5" claim holding up in practice.
  services.apcupsd.enable = false;

  power.ups = {
    enable = true;
    mode = "standalone"; # driver + upsd + upsmon, all on this host. No network exposure.

    ups.eaton = {
      driver = "usbhid-ups";
      port = "auto";
      description = "Eaton Ellipse PRO 650 DIN (hsb0)";
      directives = [
        # Pin the device explicitly. `auto` alone would happily bind whatever HID power
        # device turns up, which on a host that has already had one UPS swapped under it
        # is not a theoretical concern.
        "vendorid = 0463"
        "productid = FFFF"

        # THRESHOLDS — the point of this migration, not a detail.
        #
        # apcupsd ran on its defaults: MBATTCHG 10%, MINTIMEL 5 min. On 2026-07-13 that
        # produced the near-deadlock Markus hit — the UPS kept flipping to battery on
        # phantom "high line voltage", and 5 minutes is not enough margin to shut a ZFS
        # host down calmly, especially with a battery whose true runtime we now know is
        # ~35 min under load.
        #
        # `ignorelb` tells NUT to DISREGARD the UPS's own low-battery flag and use these
        # thresholds instead. That is deliberate: this whole ticket exists because a UPS
        # lied about its own state. We decide when to shut down, from charge and runtime
        # we can actually see — not from a flag the hardware raises when it feels like it.
        "ignorelb"
        "override.battery.charge.low = 30" # %
        "override.battery.runtime.low = 900" # seconds = 15 min
      ];
    };

    # upsd listens on loopback only. Nothing off-host needs to talk to it, and an open
    # UPS control port is a way to be shut down by a stranger.
    upsd.listen = [ { address = "127.0.0.1"; } ];

    users.upsmon = {
      # Password is GENERATED ON THE HOST (see nut-upsmon-password.service below) and
      # never enters git. It authenticates upsmon to upsd across a loopback socket —
      # there is no meaningful attacker here, and inventing an agenix ceremony for it
      # would be security theatre with a rotation burden attached.
      passwordFile = "/var/lib/nut/upsmon.pass";
      upsmon = "primary";
      # Needed so nut-beeper-off.service below can actually silence the thing.
      instcmds = [ "beeper.disable" ];
    };

    # powerValue = 1: this UPS really does feed hsb0, so upsmon may shut it down.
    #
    # ⚠️ THIS IS ONLY TRUE WHILE hsb0 IS PLUGGED INTO THE EATON. It is stated explicitly
    # rather than left to the default, because getting it wrong cost us the host:
    #
    # On 2026-07-14, with the Eaton on mains + USB but carrying NO LOAD, it reported
    #     ups.status: OL CHRG OFF
    # and to upsmon an OFF output means "not supplying power". Its count of live supplies
    # fell below MINSUPPLIES (1), so it did exactly what it is built to do — SHUTDOWNCMD.
    # It shut hsb0 down BECAUSE THE UPS WAS NOT POWERING IT. hsb0 is the LAN's DNS, so
    # the whole house lost name resolution, and the box needed a physical power button.
    #
    # With the load actually on the Eaton the status is `OL CHRG`, the OFF flag is gone,
    # and ups.load reads 8% — so this setting now describes reality and upsmon is a real
    # shutdown guard at the 30% / 15min thresholds above.
    #
    # IF THE LOAD IS EVER TAKEN OFF THE EATON (bench testing, a swap, an RMA), set
    # powerValue = 0 AND upsmon.settings.MINSUPPLIES = 0 first, or upsmon will shut this
    # host down the moment the UPS output goes idle.
    upsmon.monitor.eaton = {
      system = "eaton@localhost";
      user = "upsmon";
      powerValue = 1;
    };
  };

  # Generate upsd's local password once, on the host. Must exist BEFORE upsd/upsmon
  # start: the NixOS module passes it via systemd LoadCredential, and a missing file
  # makes those units fail outright rather than degrade.
  systemd.services.nut-upsmon-password = {
    description = "Generate the local upsd password for upsmon (NIX-297)";
    wantedBy = [ "multi-user.target" ];
    before = [
      "upsd.service"
      "upsmon.service"
    ];
    requiredBy = [
      "upsd.service"
      "upsmon.service"
    ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    script = ''
      install -d -m 0750 /var/lib/nut
      if [ ! -s /var/lib/nut/upsmon.pass ]; then
        umask 077
        ${pkgs.openssl}/bin/openssl rand -base64 24 | tr -d '\n' > /var/lib/nut/upsmon.pass
        chmod 0400 /var/lib/nut/upsmon.pass
      fi
    '';
  };

  # MQTT credentials for UPS status publishing
  # Format: MQTT_HOST, MQTT_USER, MQTT_PASS (sourced by bash)
  # Edit: agenix -e mqtt-hsb0.age (in the nixcfg-secrets checkout)
  age.secrets.mqtt-hsb0 = {
    file = secretPath "mqtt-hsb0.age";
    mode = "400";
    owner = "root";
    group = "root";
  };

  # OPS-175: Resend API key for the smtp relay (replaces the Hover mailbox password).
  age.secrets.hsb0-mailrelay-env = {
    file = secretPath "hsb0-mailrelay-env.age";
    mode = "400";
    owner = "mba";
  };

  # Emergency recovery password verifier for users.users.mba.hashedPasswordFile.
  # Deliberately root-owned, unlike the sibling secrets above: the consumer is
  # the `users` activation script running as root, not a user-level service.
  # Giving it owner = "mba" would hand the account holder its own verifier for
  # no reason.
  age.secrets.hsb0-recovery-password = {
    file = secretPath "hsb0-recovery-password.age";
    mode = "400";
  };

  # Systemd service: Publish UPS status to MQTT as JSON
  # 🔇 SILENCE THE BEEPER. This is a hard requirement, not a preference.
  #
  # The Eaton ships with `ups.beeper.status: enabled`. Markus's son sleeps in the room
  # next door, and the old APC's alarm woke him at every power blip — which is why that
  # unit's beeper was deliberately disabled and why "the alarm stays off" is a standing
  # rule. A UPS that screams at 3am gets unplugged, and then it protects nothing.
  #
  # Telemetry is the alarm now: MQTT -> Node-RED -> Telegram/Pushover. The box itself
  # stays quiet.
  #
  # Runs on every boot rather than once by hand: the setting lives in the UPS's own
  # NVRAM, and a firmware reset or a swapped unit would silently bring the noise back.
  # Idempotent — disabling an already-disabled beeper is a no-op.
  systemd.services.nut-beeper-off = {
    description = "Disable the UPS beeper (sleeping child — see NIX-135)";
    after = [ "upsd.service" ];
    requires = [ "upsd.service" ];
    wantedBy = [ "multi-user.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    script = ''
      # NOTE: upscmd takes the password as an argv parameter — there is no file or stdin
      # option — so it is briefly visible in /proc. Accepted: this credential only
      # authenticates to a loopback-only upsd, it is host-generated, and it guards
      # nothing beyond "may silence a beeper".
      pass="$(cat /var/lib/nut/upsmon.pass)"

      # RETRY, and verify the OUTCOME rather than the exit code.
      #
      # `upsc eaton` answering does NOT mean upsd is ready to authenticate an instcmd:
      # on the very first deploy this service ran the instant upsd restarted, upsc
      # succeeded, upscmd failed, and the beeper stayed ON — while the journal happily
      # recorded that we had tried. The identical command run by hand ten seconds later
      # returned OK. A beeper that is silent by luck is not silent.
      for attempt in $(seq 1 15); do
        ${config.power.ups.package}/bin/upscmd -u upsmon -p "$pass" eaton beeper.disable >/dev/null 2>&1 || true
        sleep 1
        state="$(${config.power.ups.package}/bin/upsc eaton ups.beeper.status 2>/dev/null || true)"
        if [ "$state" = "disabled" ]; then
          ${pkgs.util-linux}/bin/logger -t nut-beeper-off "OK: UPS beeper disabled (attempt $attempt)"
          exit 0
        fi
        sleep 2
      done

      # Loud, because the failure mode here is a 3am scream next to a sleeping child.
      ${pkgs.util-linux}/bin/logger -t nut-beeper-off "ERROR: UPS beeper is still '$state' after 15 attempts — IT MAY SOUND"
    '';
  };

  # Publish UPS status to MQTT — ported from apcaccess to NUT's `upsc` (NIX-297).
  #
  # THE TOPIC AND THE PAYLOAD KEYS ARE A CONTRACT. Node-RED's UPS alerting (Telegram +
  # Pushover) reads exactly `upsname`, `model`, `status`, `bcharge` and `timeleft`, and
  # routes on `upsname`. Swapping apcupsd for NUT must be INVISIBLE downstream, so this
  # translates NUT's variable names back into the established shape rather than making
  # every consumer chase the rename.
  #
  # Fixed on the way past: the old awk emitted values WITH THEIR UNITS ("84.0 Percent",
  # "65.6 Minutes"), while the alert template does `bcharge & " % (" & timeleft & " min)"`
  # — so a real alert would have read "84.0 Percent % (65.6 Minutes min)". The flow's own
  # `testvalues` node uses plain numbers (bcharge: 85, timeleft: 120); that is the shape
  # it was always meant to receive. bcharge is now a number, and timeleft is a number in
  # MINUTES (NUT reports runtime in seconds).
  systemd.services.ups-mqtt-publish = {
    description = "Publish UPS status (NUT) to MQTT";
    after = [
      "upsd.service"
      "network-online.target"
    ];
    wants = [ "network-online.target" ];
    path = [
      pkgs.coreutils
      pkgs.jq
      pkgs.gnugrep
      pkgs.gawk
    ];
    script = ''
      set -euo pipefail

      # shellcheck source=/dev/null  # agenix-materialized, absent at lint time
      source ${config.age.secrets.mqtt-hsb0.path}

      # `upsc` prints "var: value" lines. If the driver is not talking to the UPS this
      # fails outright — which is correct: publishing a cheerful stale payload while the
      # UPS is unreachable is exactly how a dead UPS goes unnoticed for seven weeks.
      raw="$(${config.power.ups.package}/bin/upsc eaton 2>/dev/null || true)"

      get() { printf '%s\n' "$raw" | ${pkgs.gnugrep}/bin/grep -m1 "^$1:" | ${pkgs.gnused}/bin/sed "s|^$1: ||" || true; }

      if [ -z "$raw" ]; then
        # Say so, loudly and in-band, instead of going quiet. A consumer that stops
        # hearing from us cannot tell "all is well" from "the publisher died".
        status="COMMLOST"
        model=""; bcharge=0; timeleft=0; linev=0; battv=0; loadpct=0; serial=""
      else
        model="$(get 'device.model')"; [ -n "$model" ] || model="$(get 'ups.model')"
        serial="$(get 'device.serial')"; [ -n "$serial" ] || serial="$(get 'ups.serial')"
        bcharge="$(get 'battery.charge')"; bcharge="''${bcharge:-0}"
        runtime="$(get 'battery.runtime')"; runtime="''${runtime:-0}"
        timeleft="$(${pkgs.gawk}/bin/awk -v s="$runtime" 'BEGIN{printf "%.1f", s/60}')"
        linev="$(get 'input.voltage')"; linev="''${linev:-0}"
        battv="$(get 'battery.voltage')"; battv="''${battv:-0}"
        loadpct="$(get 'ups.load')"; loadpct="''${loadpct:-0}"

        # NUT's ups.status is a terse flag string (OL, OB, OB LB, OL CHRG ...). The alert
        # message says "<model> is now <status>", so it must read like something a human
        # wrote. Mapped to the apcupsd vocabulary the consumers already know.
        nutstat="$(get 'ups.status')"
        case "$nutstat" in
          *LB*)   status="LOWBATT" ;;
          *OB*)   status="ONBATT" ;;
          *OL*)   status="ONLINE" ;;
          "")     status="UNKNOWN" ;;
          *)      status="$nutstat" ;;
        esac
      fi

      # `upsname` is the ROUTING KEY: Node-RED sets msg.topic from it and switches on
      # "ups350vr". Keep it, or the alerts silently stop matching — which is precisely
      # the bug that left this UPS unwatched for seven weeks.
      payload="$(${pkgs.jq}/bin/jq -n \
        --arg upsname "ups350vr" \
        --arg hostname "hsb0" \
        --arg model    "''${model:-Eaton Ellipse PRO 650 DIN}" \
        --arg status   "$status" \
        --arg serialno "$serial" \
        --arg nutstat  "''${nutstat:-}" \
        --argjson bcharge  "''${bcharge:-0}" \
        --argjson timeleft "''${timeleft:-0}" \
        --argjson linev    "''${linev:-0}" \
        --argjson battv    "''${battv:-0}" \
        --argjson loadpct  "''${loadpct:-0}" \
        --argjson published "$(date +%s%3N)" \
        '{upsname:$upsname, hostname:$hostname, model:$model, status:$status,
          bcharge:$bcharge, timeleft:$timeleft, linev:$linev, battv:$battv,
          loadpct:$loadpct, serialno:$serialno, nut_status:$nutstat,
          driver:"usbhid-ups", __published:$published}')"

      ${pkgs.mosquitto}/bin/mosquitto_pub \
        --topic home/vr/battery/ups350 \
        -u "$MQTT_USER" -P "$MQTT_PASS" -h "$MQTT_HOST" \
        -m "$payload"
    '';
    serviceConfig = {
      Type = "oneshot";
      # root: reads the agenix MQTT secret
    };
  };

  # Timer: Run every minute
  systemd.timers.ups-mqtt-publish = {
    description = "Timer for APC UPS MQTT publishing";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnBootSec = "1min";
      OnUnitActiveSec = "1min";
      Unit = "ups-mqtt-publish.service";
    };
  };

  # AdGuard Home - DNS and DHCP server with ad-blocking
  # Web interface: http://192.168.1.99:3000
  services.adguardhome = {
    usersSecretFile = secretPath "hsb0-adguard-users.age";
    # Existence guard only; hsb0 never decrypts the peer's ciphertext.
    usersSecretPeers = [ "${secretsDir}/hsb8-adguard-users.age" ]; # OPS-846: existence check in the private input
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
        # AdGuard's default is 20 lookups per second counted per /24, so for the
        # whole house together; everything above gets no answer. Count per device.
        ratelimit = 100;
        ratelimit_subnet_len_ipv4 = 32;
      };

      rewrites = [ ];

      # Custom filtering rules: allowlist + DNS rewrites
      user_rules = dnsAllowlist ++ dnsRewrites;

      # Admin users are injected from the root-only agenix secret at startup.

      dhcp = {
        enabled = true;
        interface_name = "enp2s0f0";
        dhcpv4 = {
          gateway_ip = "192.168.1.1";
          subnet_mask = "255.255.255.0";
          range_start = "192.168.1.201";
          range_end = "192.168.1.254";
          lease_duration = 86400; # 24 hours
          icmp_timeout_msec = 1000;

          # Add DHCP Option 15 (domain name)
          # Format: "option_code type value"
          # See: https://github.com/AdguardTeam/AdGuardHome/wiki/DHCP
          options = [
            "15 text lan"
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
  systemd.services.adguardhome.preStart = lib.mkAfter ''
    leases_dir="/var/lib/private/AdGuardHome/data"
    leases_file="$leases_dir/leases.json"
    install -d "$leases_dir"

    # Read static leases from agenix-decrypted JSON file
    # Agenix automatically decrypts to /run/agenix/<secret-name>
    static_leases_file="/run/agenix/static-leases-hsb0"

    # Validate that the agenix secret file exists
    if [ ! -f "$static_leases_file" ]; then
      echo "ERROR: Static leases file not found at $static_leases_file"
      echo "This should have been decrypted by agenix during activation."
      exit 1
    fi

    # Validate JSON format
    if ! ${pkgs.jq}/bin/jq empty "$static_leases_file" 2>/dev/null; then
      echo "ERROR: Invalid JSON in static leases file: $static_leases_file"
      echo "Use 'agenix -e static-leases-hsb0.age (in the nixcfg-secrets checkout)' to fix the format."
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
      # First run: create leases file with static entries only
      ${pkgs.jq}/bin/jq --argjson static "$(cat "$static_leases_file")" '
        {version: 1, leases: ($static | map(. + {static: true, expires: ""}))}
      ' <<< '{}' > "$tmp"
    fi

    # Atomic update
    mv "$tmp" "$leases_file"
    echo "✓ Loaded $(${pkgs.jq}/bin/jq '[.leases[] | select(.static == true)] | length' "$leases_file") static DHCP leases"
  '';

  # Networking configuration - Triple redundancy for core infrastructure
  # 1. /etc/hosts: Immediate resolution without network/DNS dependency
  # 2. Search domain (.lan): Client-side domain appending
  # 3. DNS server (AdGuard Home): Full DNS resolution with blocking/filtering
  # Critical devices get guaranteed resolution even if DNS server fails
  networking = {
    # Use localhost for DNS since AdGuard Home runs locally, with a public
    # fallback behind it. OPS-109: taking tailscaled out of the resolver path
    # (see services.tailscale below) leaves this host resolving solely through
    # its own AdGuard, and a loopback-only list means a stopped AdGuard leaves
    # hsb0 with no DNS at all beyond the /etc/hosts entries below -- on the very
    # host the rest of the LAN resolves through.
    nameservers = [
      "127.0.0.1" # AdGuard Home (local) — normal path, keeps filtering + .lan
      "1.1.1.1" # fallback, only reached if AdGuard does not answer
    ];
    # openresolv defaults to resolv_conf_local_only=YES: with a loopback entry
    # present it writes ONLY that one and silently discards the rest, which is
    # how hsb8's 1.1.1.1 fallback sat unused for months (nixcfg #153). Without
    # this the fallback above would be decorative.
    resolvconf.extraConfig = "resolv_conf_local_only=NO";
    search = [ "lan" ];
    defaultGateway = "192.168.1.1";

    # Critical infrastructure hosts - guaranteed resolution via /etc/hosts
    # Provides fallback when DNS server (AdGuard Home) is unavailable
    # Both short names and FQDNs for maximum compatibility
    hosts = {
      # Network switch - core infrastructure, must be reachable for network management
      "192.168.1.3" = [
        "vr-netgear-gs724"
        "vr-netgear-gs724.lan"
      ];
      # Fritz!Box — mesh/Wi-Fi only, NOT the default gateway. Routing moved to
      # the TP-Link Omada at 192.168.1.1 in the Starlink migration; see
      # networking.defaultGateway above. (Stale "gateway" label fixed 2026-08-07.)
      "192.168.1.5" = [
        "vr-fritz-box"
        "vr-fritz-box.lan"
      ];
      # Solar battery storage - power monitoring, critical for energy management
      "192.168.1.32" = [
        "kr-sonnen-batteriespeicher"
        "kr-sonnen-batteriespeicher.lan"
      ];
      # This DNS/DHCP server itself - self-resolution for services and management
      "192.168.1.99" = [
        "hsb0"
        "hsb0.lan"
        # OPS-774: system-resolver acceptance must survive an AdGuard restart.
        "hausnetz.lan"
        "hausnetz"
      ];
      # Home automation server + MQTT broker - runs Node-RED, Home Assistant, cameras, notifications + MQTT for IoT devices
      "192.168.1.101" = [
        "hsb1"
        "hsb1.lan"
        "mosquitto"
        "mosquitto.lan"
      ];
      # Smart home controller - for controlling lights, roller-blinds, ... and expose them to HomeKit as bridge
      "192.168.1.102" = [
        "vr-opus-gateway"
        "vr-opus-gateway.lan"
      ];
      # Smart home status display 1 - shows system health and status information
      "192.168.1.159" = [
        "wz-pixoo-64-00"
        "wz-pixoo-64-00.lan"
      ];
      # Smart home status display 2 - shows system health and status information
      "192.168.1.189" = [
        "wz-pixoo-64-01"
        "wz-pixoo-64-01.lan"
      ];
    };
    interfaces.enp2s0f0 = {
      ipv4.addresses = [
        {
          address = "192.168.1.99";
          prefixLength = 24;
        }
      ];
    };
    # Firewall configuration for DNS/DHCP server
    firewall = {
      enable = true;
      allowedTCPPorts = [
        53 # DNS
        3000 # AdGuard Home web interface
        3001 # Uptime Kuma web interface
        8501 # NCPS binary cache proxy
        4002 # IB Gateway paper API (bound to Tailscale IP only in compose)
        80 # HTTP (for future use)
        443 # HTTPS (for future use)
      ];
      allowedUDPPorts = [
        53 # DNS
        67 # DHCP
        41641 # Tailscale WireGuard
      ];
    };
  };

  # ============================================================================
  # Uptime Kuma - Service Monitoring
  # ============================================================================
  # Monitors service uptime and availability. Web interface: http://192.168.1.99:3001
  # Uses native NixOS service (no Docker required).
  # ============================================================================
  services.uptime-kuma = {
    enable = true;
    settings = {
      PORT = "3001";
      HOST = "0.0.0.0"; # Listen on all interfaces
    };
  };

  # Apprise support for Uptime Kuma with Environment Variable expansion.
  # This allows using $VAR_NAME in the Apprise URL within the Uptime Kuma UI.
  # Tokens are stored securely in agenix and expanded by the wrapper script.
  systemd.services.uptime-kuma = {
    path = [
      (pkgs.writeShellScriptBin "apprise" ''
        # Apprise Wrapper for Environment Variable Expansion
        # Usage in Uptime Kuma UI: tgram://$TELEGRAM_TOKEN/ChatID

        args=()
        for arg in "$@"; do
          # Use envsubst to safely expand environment variables
          # We provide the variables from the EnvironmentFile
          expanded_arg=$(echo "$arg" | ${pkgs.gettext}/bin/envsubst)
          args+=("$expanded_arg")
        done

        exec ${pkgs.apprise}/bin/apprise "''${args[@]}"
      '')
    ];
    serviceConfig.EnvironmentFile = [ config.age.secrets.uptime-kuma-env.path ];
    # OPS-430: apprise (nixpkgs certifi) sends the notifications over HTTPS; use the system bundle
    # (no OPS-424 eMudhra roots) instead of certifi's own copy.
    environment.NIX_SSL_CERT_FILE = "/etc/ssl/certs/ca-certificates.crt";
  };

  # Enable Fwupd for firmware updates
  # https://nixos.wiki/wiki/Fwupd
  services.fwupd.enable = true;

  # Tailscale VPN client (connects to headscale on csb0)
  services.tailscale = {
    enable = true;
    useRoutingFeatures = "client"; # Client mode only
    # hsb0 IS the LAN's DNS server (AdGuard Home), yet its own queries were going
    # out through tailscaled at 100.100.100.100 rather than through AdGuard --
    # tailscaled replaces the nameserver list instead of adding to it. That also
    # means a boot where tailscaled is not ready leaves the host that everything
    # else resolves through unable to resolve (OPS-109; hsb8 lost four days to
    # this shape). extraUpFlags only applies at `tailscale up`; live hosts also
    # need `sudo tailscale set --accept-dns=false`.
    extraUpFlags = [ "--accept-dns=false" ];
  };

  # Additional system packages for DNS/DHCP server
  environment.systemPackages = with pkgs; [
    # Network diagnostic tools
    dig
    tcpdump
    nmap
    # UPS monitoring
    apcupsd # For apcaccess CLI
    mosquitto # For mosquitto_sub debugging
    # Secret management tools
    rage # Modern age encryption tool (for agenix)
    inputs.agenix.packages.${pkgs.stdenv.hostPlatform.system}.default # agenix CLI
    # Notifications
    apprise # Apprise CLI for Uptime Kuma and manual alerts
  ];

  # Agenix secrets configuration
  # Static DHCP leases: encrypted JSON array in git, decrypted at activation
  # Format: [{"mac": "AA:BB:CC:DD:EE:FF", "ip": "192.168.1.100", "hostname": "device-name"}]
  # Edit with: agenix -e static-leases-hsb0.age (in the nixcfg-secrets checkout)
  age.secrets.static-leases-hsb0 = {
    file = secretPath "static-leases-hsb0.age";
    # Agenix creates /run/agenix/static-leases-hsb0 automatically
    # The 'path' attribute is optional and defaults to /run/agenix/<secret-name>
    mode = "444"; # World-readable (not sensitive data, just DHCP assignments)
    owner = "root";
    group = "root";
  };

  # Uptime Kuma secrets (e.g., APPRISE_TELEGRAM_TOKEN)
  age.secrets.uptime-kuma-env = {
    file = secretPath "uptime-kuma-env.age";
    mode = "400";
    owner = "root";
  };

  # NCPS signing key for binary cache proxy
  age.secrets.ncps-key = {
    file = secretPath "ncps-key.age";
    mode = "400";
    owner = "root";
  };

  # Restic Hetzner secrets (own account, OPS-1100)
  age.secrets.hsb0-restic-env = {
    file = secretPath "hsb0-restic-env.age"; # default 0400 root, Compose runs as root
  };

  age.secrets.hsb0-restic-ssh-key = {
    file = secretPath "hsb0-restic-ssh-key.age";
    # No explicit mode — agenix default 0400 (csb0's proven-working state).
    # The 2026-02-13 mode="444" made OpenSSH REFUSE the key inside the restic
    # container ("bad permissions") — private keys must not be world-readable.
  };

  age.secrets.hsb0-speedtest-tracker-app-key = {
    file = secretPath "hsb0-speedtest-tracker-app-key.age";
    mode = "400";
    owner = "root";
    group = "root";
  };

  # Home Assistant long-lived token of the HA owner account (admin). The OpenClaw
  # gateway that introduced it is retired (OPS-860, 2026-12-05); agents use the token in place
  # on hsb0 (node script against HA on hsb1, operator decision A 2026-11-28, PPM runbooks
  # host-hsb0/host-hsb1). The name is kept so those routes keep working.
  age.secrets.hsb0-openclaw-hass-token = {
    file = secretPath "hsb0-openclaw-hass-token.age";
    # Only the agents' route reads it, over ssh as mba (OPS-1106).
    owner = "mba";
    mode = "0400";
  };

  # ============================================================================
  # IB Gateway (paper) — started by ib-gateway-session only (see IB-GATEWAY.md)
  # ============================================================================
  # Password via agenix (do NOT invent passwords here). Paste via:
  #   just edit-secret hsb0-ib-gateway-password.age
  # Image runs as uid 1000; activationScript must chown settings dir.
  age.secrets.hsb0-ib-gateway-password = {
    file = secretPath "hsb0-ib-gateway-password.age";
    # Read by the container's user ibgateway, uid 1000. The bind mount keeps the
    # numeric owner; on the host that uid is mba (OPS-1106).
    owner = "1000";
    mode = "0400";
  };

  # Docker reads the account pin and Gateway login identity as root. Required
  # env_file wiring makes a missing file fail compose startup (OPS-317/369).
  age.secrets.hsb0-ib-desk-env = {
    file = secretPath "hsb0-ib-desk-env.age";
    path = "/run/agenix/hsb0-ib-desk-env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # Shared with csb0 joe-board inbox (machine-token). Raw token only.
  age.secrets.joe-board-push-token = {
    file = secretPath "joe-board-push-token.age";
    path = "/run/agenix/joe-board-push-token";
    # Read by the pusher container's user node, uid 1000. The Results producer gets
    # its copy from systemd (LoadCredential), which reads as root (OPS-1106).
    owner = "1000";
    mode = "0400";
  };

  system.activationScripts.ib-gateway = ''
    mkdir -p /var/lib/ib-gateway/tws_settings
    chown -R 1000:1000 /var/lib/ib-gateway
  '';

  # OPS-521: boot race. ib-gateway publishes its port on the tailnet address
  # (100.64.0.6:4002, compose-spec.nix). At boot dockerd restores the container
  # before tailscaled has assigned that address; the journal of the 2026-11-22
  # boot shows "failed to bind host port 100.64.0.6:4002/tcp: cannot assign
  # requested address" -> "failed to set up container networking", and the
  # container then sits Up with no network until someone recreates it (every
  # hsb0 reboot reproduced it). Allowing IPv4 binds to a not-yet-present local
  # address lets Docker publish the port at once; it starts answering as soon
  # as tailscale brings 100.64.0.6 up. No boot-order coupling between docker
  # and tailscaled. Side effect: a service bound to a wrong IPv4 address no
  # longer fails loudly at bind time.
  boot.kernel.sysctl."net.ipv4.ip_nonlocal_bind" = 1;

  # HOSTD-58/59, OPS-1127: off 22:55 Vienna to 02:00 New York and at weekends
  # (weekendOff), one automatic login per day, no restart during the day. Alerts
  # use the managed house mail relay and Aeon inbox (NIX-584). Addresses are
  # encrypted; the inbox sender key is enrolled separately.
  age.secrets.hsb0-gateway-notify-config = {
    file = secretPath "hsb0-gateway-notify-config.age";
    mode = "0400";
  };
  nixcfg.ibGatewaySession = {
    enable = true;
    alert = {
      enable = true;
      transport = "email-agent-bus";
      destinationFile = config.age.secrets.hsb0-gateway-notify-config.path;
      # Chat stays skipped until the Aeon notifier key is enrolled.
      aeonNotifierKeyFile = null;
    };
  };

  # ============================================================================
  # HostDash — static LAN service dashboard for hsb0
  # ============================================================================
  # hsb0-home-dashboard lived here — SUPERSEDED by composeStack postRecreate
  # (OPS-116/120), same pattern as hsb1/hsb9. Its "not fully systemd-owned"
  # caveat was stale: all 8 project containers carry compose labels matching
  # the spec (verified live 2026-08-01).

  environment.etc."hostdash/hsb0".source = hostdashHsb0;
  # OPS-353: /inflight/ location for hsb0-home (mounted into the HostDash include point).
  environment.etc."hsb0-home-inflight.conf".source = ./docker/hsb0-home-inflight.conf;
  # OPS-380: /videos/ location (VID's video overview, AEON-1480), same pattern as /inflight/.
  environment.etc."hsb0-home-videos.conf".source = ./docker/hsb0-home-videos.conf;
  # OPS-508/509: /fleet/ location (fleet overview) and the old /pharosfleet redirect, same pattern as /videos/.
  environment.etc."hsb0-home-fleet.conf".source = ./docker/hsb0-home-fleet.conf;
  # OPS-774: use the shared HostDash default server; hausnetz has its own conf.d vhost.
  environment.etc."hsb0-home-hausnetz-redirect.conf".source =
    ./docker/hsb0-home-hausnetz-redirect.conf;
  environment.etc."hsb0-home-hausnetz.conf".source = ./docker/hsb0-home-hausnetz.conf;

  # ============================================================================
  # NCPS - Nix binary Cache Proxy Service
  # ============================================================================
  # Local binary cache that proxies and caches upstream stores.
  # Speeds up rebuilds across the home LAN and reduces WAN bandwidth.
  # Web UI / Stats: http://192.168.1.99:8501
  #
  # MIGRATED TO DOCKER (2026-01-11): Native service removed to avoid migration issues.
  # See: hosts/hsb0/docker/docker-compose.yml
  # ============================================================================

  # RESILIENCE: NCPS container data must depend on its ZFS mount.
  # We keep the mount defined here so systemd manages it.
  # A `systemd.services.docker-ncps` ordering block lived here — a PHANTOM:
  # that unit name is oci-containers naming, never used in this repo, so the
  # ordering guaranteed nothing (QA-2). The real ordering now lives on
  # compose-hsb0.service via composeStack.extraAfter.

  # Fresh-install ownership for ncps paths. ncps runs as uid 994 (kalbasit/ncps
  # image). /storage (the ZFS mount) and the decoupled /dbstorage dir must be
  # writable by 994 or the container crash-loops on first start — docker would
  # otherwise auto-create /var/lib/ncps-db as root:root. tmpfiles is idempotent;
  # live hosts already have these (set once, persisted on-disk).
  systemd.tmpfiles.rules = [
    "d /var/lib/hausnetz-export 0700 root root - -"
    # HNET-979: the picture of the car for the Energy page (services.hausnetz.car.picture), put there by hand.
    "d /var/lib/hausnetz-car 0755 root root - -"
    "d /var/lib/ncps    0700 994 992 - -"
    "d /var/lib/ncps-db 0755 994 992 - -"
    # Official node:22-alpine runs the Dockerfile's USER node as uid/gid 1000.
    "d /var/lib/joe-board-pusher 0700 1000 1000 - -"
    "d /var/lib/joe-board-pusher/v2 0700 1000 1000 - -"
    # OPS-556: uid 1000 owns both services; no additional group access is needed.
    "d /var/lib/joe-desk-equity-closes 0700 1000 1000 - -"
    "d /run/joe-household-v2 0700 1000 1000 - -"
    # JOED-102: only the stager writes the checkpoint. Restic reads it via /var/lib. The pusher has no access.
    "d ${joeStageCheckpointDir} 0700 1000 1000 - -"
    # OPS-353: In-flight page content; mba pushes index.html, hsb0-home reads it (ro mount).
    "d /var/lib/inflight 0755 mba users - -"
    # OPS-380: video overview page content; mba pushes index.html, hsb0-home reads it (ro mount).
    "d /var/lib/videos 0755 mba users - -"
    # OPS-508: fleet overview page content; mba pushes index.html, hsb0-home reads it (ro mount).
    # OPS-509: served at /fleet/. The directory keeps its name: a move needs a new publish right after the
    # switch, a publisher change at the same moment, and a cleanup by hand.
    "d /var/lib/pharosfleet 0755 mba users - -"
  ];

  # Fix: P6400 / P5012 - Remove evaluation warning by forcing null on initialHashedPassword
  users.users.mba.initialHashedPassword = lib.mkForce null;

  # ============================================================================
  # Cache Warmer — populate local NCPS with the LAN fleet's substitutable deps
  # ============================================================================
  # NIX-155: the previous warmer used `nix build --dry-run`, which downloads
  # NOTHING (it only evaluates) — so NCPS was never actually warmed (proven: a
  # real run transferred 0 bytes). This rewrite does a REAL warm.
  #
  # How it works, per host config:
  #   1. `nix build --dry-run` to split the closure into "will be built"
  #      (host-specific, unwarmable) and "will be fetched" (substitutable deps).
  #   2. Realise ONLY the substitutable set THROUGH ncps (substituters overridden
  #      to ncps), so ncps proxies + caches each NAR from its upstreams. The
  #      host toplevel itself is never on a public cache (built per-host), so we
  #      deliberately warm the dependency closure, not the toplevel.
  #   3. `--max-jobs 0` => never build, substitute only. This is what lets the
  #      darwin (macOS) configs warm on this x86_64-linux host: their prebuilt
  #      NARs are fetched, nothing is compiled.
  #
  # Host list is STATIC and LAN-only by design: offsite hosts (csb0/csb1/
  # hsb8/hsb9) do not pull from this cache, so warming them is pointless.
  # Future: define the "local fleet" set in FleetCom and generate this list
  # (tracked in NIX-155).
  #
  # Schedule: Sat & Mon 04:00. ncps LRU now runs every 6h (00/06/12/18) for
  # deadlock safety (see docker-compose.yml), so a warm is trimmed within ~2h;
  # acceptable trade — recently-USED paths survive LRU, and never wedging the
  # cache matters more than a warmed-but-unused path surviving the full day.
  # ============================================================================
  systemd.services.ncps-warmer = {
    description = "Warm local NCPS with LAN fleet substitutable closures";
    after = [
      # was "ncps.service" — another phantom (no such unit ever existed);
      # the ncps container is brought up by the stack reconcile.
      "compose-hsb0.service"
      "network-online.target"
    ];
    wants = [ "network-online.target" ];
    path = [
      pkgs.nix
      pkgs.git
      pkgs.openssh # git pull uses the ssh remote (git-personal:); without it: "cannot run ssh"
      pkgs.gawk
      pkgs.findutils
      pkgs.coreutils
    ];
    script = ''
      set -uo pipefail
      NCPS="http://hsb0.lan:8501"
      REPO="/home/mba/Code/nixcfg"

      # Warm the latest committed fleet state, not just whatever was last
      # switched. Read-only ff pull; never auto-update the flake lock.
      git -C "$REPO" pull --ff-only || echo "warmer: git pull skipped (dirty/no-ff)"
      cd "$REPO"

      warm() {
        local name="$1" ref="$2" skip_private_github="''${3:-false}" plan paths n source
        # mba has no hausnetz deploy-key access. Missing private source/cache
        # must fail hsb0; only mbp2607 opts into the OPS-600 GitHub refusal skip.
        if ! plan="$(nix build "$ref" --dry-run 2>&1)"; then
          if [ "$skip_private_github" = true ] && source="$(printf '%s\n' "$plan" | awk '
            # Nix opens traces with a bare error header; only messages count.
            /^[[:space:]]*error:[[:space:]]*$/ { next }
            /error:/ {
              if (match($0, /unable to download \047https?:\/\/github[.]com\/[A-Za-z0-9-]+\/[A-Za-z0-9_.-]+(\/[^\047]*|[?][^\047]*)?\047: HTTP error (401|403|404)([^0-9]|$)/)) {
                source = substr($0, RSTART, RLENGTH)
                sub(/^unable to download \047https?:\/\//, "", source)
                split(source, parts, /[\/?\047]/)
                source = parts[1] "/" parts[2] "/" parts[3]
              } else other_error = 1
            }
            END { if (source != "" && !other_error) print source; else exit 1 }
          ')"; then
            echo "warmer: $name — SKIPPED: private source $source not reachable for mba (OPS-600); nothing warmed for $name"
            skipped_hosts+=("$name")
            return 0
          fi
          echo "warmer: $name — evaluation/dry-run FAILED" >&2
          if [ "$name" = hsb0 ]; then
            echo "warmer: hsb0 — mba has no hausnetz access; warming requires the private source already available to mba" >&2
          fi
          if [ "$name" = mbp2607 ]; then
            # Keep the useful error tail, excluding URL query strings.
            printf '%s\n' "$plan" | tail -n 5 | awk '{ gsub(/[?][^[:space:]\047\042]*/, ""); print }' >&2
          fi
          return 1
        fi
        # Substitutable closure paths only ("will be fetched"); the
        # "will be built" host-specific derivations are skipped.
        paths="$(printf '%s\n' "$plan" \
          | awk '/will be fetched/{f=1;next} /will be built/{f=0} f && /\/nix\/store\//{gsub(/^ +/,"");print}')"
        if [ -z "$paths" ]; then
          echo "warmer: $name — nothing to fetch (already cached)"; return 0
        fi
        n="$(printf '%s\n' "$paths" | wc -l | tr -d '[:space:]')"
        if printf '%s\n' "$paths" \
          | xargs nix-store --realise --option substituters "$NCPS" --option max-jobs 0 >/dev/null 2>&1; then
          echo "warmer: $name — warmed $n paths"
        else
          echo "warmer: $name — PARTIAL ($n paths attempted; some unsubstitutable)"
        fi
      }

      # STATIC LAN list (NIX-155). NixOS hosts:
      failed=0
      skipped_hosts=()
      warm hsb1      ".#nixosConfigurations.hsb1.config.system.build.toplevel" || failed=1
      warm hsb0      ".#nixosConfigurations.hsb0.config.system.build.toplevel" || failed=1
      # macOS Home-Manager hosts (warm their prebuilt deps; no darwin builder needed):
      # OPS-600: skip only refused GitHub source downloads (HTTP 401/403/404).
      warm mbp2607   '.#homeConfigurations."markus@mbp2607".activationPackage' true || failed=1
      if [ "$failed" -ne 0 ]; then
        echo "warmer: FAILED — one or more evaluations/dry-runs failed" >&2
        exit 1
      fi
      if [ "''${#skipped_hosts[@]}" -gt 0 ]; then
        echo "warmer: done (skipped: ''${skipped_hosts[*]})"
      else
        echo "warmer: done"
      fi
    '';
    serviceConfig = {
      Type = "oneshot";
      WorkingDirectory = "/home/mba/Code/nixcfg";
      User = "mba";
      TimeoutStartSec = "3h";
      # Be gentle on the family server during the warm.
      Nice = 19;
      IOSchedulingClass = "idle";
      CPUWeight = 20;
    };
  };

  systemd.timers.ncps-warmer = {
    description = "Timer for NCPS Cache Warmer";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      # Sat & Mon 04:00 — after the 03:00 LRU so warmed paths aren't trimmed.
      OnCalendar = [
        "Sat 04:00:00"
        "Mon 04:00:00"
      ];
      Persistent = true;
      Unit = "ncps-warmer.service";
    };
  };

  # NIX-280 — the host answers for its own services, because a browser cannot.
  # Same rationale as hsb1: HostDash's browser probe returns an OPAQUE response and
  # can neither read a status code nor see a service that has no HTTP endpoint at all.
  services.hostdash.status = {
    enable = true;
    pharosExporter = hostdashPharos.exporter;
    host = "hsb0";
    # In flight is a static alias served by hsb0-home, not a systemd service.
    httpProbes = {
      "adguardhome.service" = "http://127.0.0.1:3000/";
      hsb0-home = "http://127.0.0.1:80/inflight/";
      ncps = "http://127.0.0.1:8501/";
      speedtest-tracker = "http://127.0.0.1:8765/";
    };
    units = [
      # The LAN's DNS. Everything `.lan` resolves through this one service — if it is
      # down, every hostname on the network dies with it, and a dashboard that could
      # not see that would be worse than useless.
      "adguardhome.service"
      "hausnetz.service"
      "ncps-warmer.timer"
      "ib-gateway-session.timer"
      "uptime-kuma.service" # native NixOS service; not a compose container
      "compose-hsb0-update.timer"
      "lg-devmode-renew.timer"
      # The UPS daemon (NIX-135: the APC unit itself is faulty and is being replaced
      # by an Eaton, at which point this becomes NUT — see NIX-297).
      #
      # CAVEAT worth knowing: `apcupsd.service` being "running" does NOT mean the UPS
      # is being monitored. As of 2026-07-14 it is `active` while apcaccess reports
      # STATUS: COMMLOST — the daemon is up and talking to nothing. The unit state is
      # the truth about the DAEMON, not about the UPS. Reporting UPS health properly
      # belongs with the NUT migration (NIX-297), where it can be published as real
      # telemetry rather than inferred from a process being alive.
      "apcupsd.service"
      "ups-mqtt-publish.timer" # publishes UPS state to MQTT
      "docker.service"
      "sshd.service"
    ];
  };

  hokage = {
    catppuccin.enable = false; # Use Tokyo Night theme instead
    hostName = "hsb0";
    userLogin = "mba";
    userNameLong = "Markus Barta";
    userNameShort = "Markus";
    userEmail = "markus@barta.com";
    role = "server-home";
    useInternalInfrastructure = false;
    useSecrets = true;
    useSharedKey = false;
    zfs.enable = true;
    zfs.hostId = "dabfdb02";
    audio.enable = false;
    programs.git.enableUrlRewriting = false;
    # Point nixbit to Markus' repository (not pbek's default)
    programs.nixbit.repository = "https://github.com/markus-barta/nixcfg.git";
    # NOTE: atuin disabled in common.nix (via commonServerModules)
  };

  # NOTE: Starship configured in common.nix (via commonServerModules)

  # ============================================================================
  # StaSysMo - Starship System Monitoring
  # ============================================================================
  # Displays CPU, RAM, Load, Swap in the prompt with threshold-based coloring.
  # Daemon writes to service-owned /run/stasysmo; default 2000 ms, clamped 500..60000.
  # ============================================================================
  services.stasysmo.enable = true;

  # ============================================================================
  # 🚨 SSH KEY SECURITY
  # ============================================================================
  # The hokage server-home module auto-injects external SSH keys (omega@*).
  # We use lib.mkForce to REPLACE (not append) with our own keys only.
  # ============================================================================

  users.users.mba = {
    # 🚨 EMERGENCY RECOVERY PASSWORD — console/Tailscale access if SSH keys fail.
    # Plaintext in 1Password vault "Familie Barta", entry "hsb0 - system login".
    #
    # 🔴 The verifier is agenix-managed and MUST NOT be inlined here again.
    # This repository is PUBLIC. Until 2026-08-17 the yescrypt hash sat in this
    # file as `hashedPassword = "$y$..."`, and a committed verifier permits
    # unlimited offline guessing by anyone, with no fail2ban and no logs. The
    # password was rotated and the verifier moved to
    # secrets/hsb0-recovery-password.age. The superseded hash remains in this
    # repository's git history, which is why the password itself was changed
    # rather than merely relocated.
    #
    # Ordering is safe: `hashedPasswordFile` is read by the `users` activation
    # script as root, which runs after agenixInstall — verified on the live
    # activation script (agenix line 60, users line 921).
    #
    # NIX-198 previously required config to mirror the live /etc/shadow value so
    # a reinstall reproduced it; that property is preserved, the hash just lives
    # encrypted now. (INSPR-79 added the password fallback; relates to INSPR-78
    # per-host ed25519 / INSPR-76 shared-RSA retirement.)
    hashedPasswordFile = config.age.secrets.hsb0-recovery-password.path;
    # NOTE: openssh.authorizedKeys.keys removed in INSPR-73 — the system-side
    # render is now declarative via inspr.ssh.authorized.users.mba below.
  };

  # 🚨 SSH PASSWORD AUTH FALLBACK (INSPR-79)
  # This rationale applies only while emergency login is off.
  # hsb0 is home-LAN only (no public IP, accessible only via Tailscale +
  # actual home network), so password auth is acceptable risk for the
  # defence-in-depth recovery path. Pairs with the hashedPassword above.
  # See INSPR-80 for the longer-term keep-or-remove decision applying to
  # this and the equivalent csb0/csb1/msbp settings.
  #
  # OPS-1090 replaces this: with the emergency login on, passwords work from the tailnet and the
  # home LAN only.
  services.openssh.settings.PasswordAuthentication = lib.mkIf (!config.nixcfg.emergencyLogin.enable) (
    lib.mkForce true
  );

  # OPS-1090: emergency user `sos` with a password of its own, tested every day.
  # Enabled on the fifth host of the rollout, after hsb9.
  nixcfg.emergencyLogin = {
    enable = true;
    tailnetAddress = "100.64.0.6";
    lanNetworks = [ "192.168.1.0/24" ];
    # `mba` keeps its password login here, limited to the same networks.
    passwordUsers = [
      "sos"
      "mba"
    ];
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
  # force = true here — hsb0 hokage-injects external operator keys we do
  # NOT want admitted on this private/family host. mkForce-wrap drops them.
  # (Defence-in-depth: matches the lib.mkForce posture the previous manual
  # declaration used.)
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

  # ============================================================================
  # 🚨 PASSWORDLESS SUDO - Also lost when removing serverMba mixin
  # ============================================================================
  # The serverMba mixin provided passwordless sudo, which is also lost.
  # Re-enable it explicitly to prevent sudo failures.
  # ============================================================================

  security.sudo-rs.wheelNeedsPassword = false;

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
  age.secrets.pharos-beacon-hsb0-env = {
    file = secretPath "pharos-beacon-hsb0-env.age";
    path = "/run/agenix/pharos-beacon-hsb0-env";
    owner = "mba";
    group = "users";
    mode = "0400";
  };

  # JoeDesk delivery driver (draft, disabled; modules/joedesk-driver/README.md).
  # Enabling needs Markus's go plus two agenix secrets, shown here as placeholders
  # (the encrypted files live in the private nixcfg-secrets input, not in this repo):
  #
  #   age.secrets.hsb0-jd-driver-env = {   # one line: GH_TOKEN=<fine-grained PAT>
  #     file = secretPath "hsb0-jd-driver-env.age";
  #     owner = "mba";
  #     group = "users";
  #     mode = "0400";
  #   };
  #   age.secrets.hsb0-jd-csb0-switch-key = {   # ssh private key, csb0 forced command only
  #     file = secretPath "hsb0-jd-csb0-switch-key.age";
  #     owner = "mba";
  #     group = "users";
  #     mode = "0400";
  #   };
  #   nixcfg.joedeskDriver = {
  #     enable = true;
  #     autoStart = false;
  #     environmentFile = config.age.secrets.hsb0-jd-driver-env.path;
  #     csb0SwitchHook = {
  #       identityFile = config.age.secrets.hsb0-jd-csb0-switch-key.path;
  #       knownHostsEntry = "<csb0 tailnet address> ssh-ed25519 <csb0 host public key>";
  #     };
  #   };
  nixcfg.joedeskDriver.enable = false;
}
