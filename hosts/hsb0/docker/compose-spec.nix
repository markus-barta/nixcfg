# hsb0 container stack — the compose spec, authored in Nix (OPS-116).
#
# Replaces hosts/hsb0/docker/docker-compose.yml. Rendered into the closure and
# reconciled at switch by modules/shared/compose-stack, so a resolver-policy
# change can no longer strand a running container (OPS-113).
#
# 🔴 `dns` / `dns_search` MUST NOT appear here — the module injects them from
# config.networking.nameservers into every network_mode: host service.
#
# 🔴 project is "docker", not "hsb0" — this file carries no `name:` key, so compose
# derived the project from the containing directory. Verified on the live host
# 2026-08-01. hsb0 also runs the LAN's AdGuard: its nameserver is 127.0.0.1, which
# is the HOST's loopback and is correct ONLY because these are host-network
# services.
#
# Verify any change with:
#   nix shell nixpkgs#yq-go -c ./tests/compose_stack_gate.py hsb0
# Incident-history comments carried over from the retired yml (OPS-127).
#
# Dropped (now supplied by the composeStack module):
#   openclaw-gateway.dns = ['127.0.0.1', '1.1.1.1']
#   openclaw-gateway.dns_search = ['lan']
#   pharos-beacon.dns = ['127.0.0.1', '1.1.1.1']
#   pharos-beacon.dns_search = ['lan']
#   x-host-dns (anchor)
#   x-host-dns-search (anchor)

{
  services = {
    restic-cron-hetzner = {
      build = "./restic-cron";
      container_name = "restic-cron-hetzner";
      restart = "unless-stopped";
      volumes = [
        "/etc/localtime:/etc/localtime:ro"
        "/var/lib/AdGuardHome:/backup/var/lib/AdGuardHome:ro"
        "/var/lib/ncps:/backup/var/lib/ncps:ro"
        "/etc:/backup/etc:ro"
        # Use SSH key from agenix (shared with csb0)
        "/run/agenix/restic-hetzner-ssh-key:/root/.ssh/id_rsa:ro"
        "./restic-cron/ssh_known_hosts:/root/.ssh/known_hosts:ro"
        # BIND MOUNTS: Local scripts override container defaults
        "./restic-cron/hetzner/run_backup.sh:/usr/local/bin/run_backup.sh:ro"
        "./restic-cron/hetzner/run_check.sh:/usr/local/bin/run_check.sh:ro"
        "./restic-cron/hetzner/run_cleanup.sh:/usr/local/bin/run_cleanup.sh:ro"
        "./restic-cron/hetzner/start_cron.sh:/usr/local/bin/start_cron.sh:ro"
        # OPS-140: Pharos dead-man's-switch status file (csb0/csb1 pattern)
        "/var/lib/hsb0-docker/pharos-backup-status:/pharos-backup-status"
      ];
      environment = {
        # Target shared sub1 but in a dedicated folder /hsb0
        RESTIC_REPOSITORY = "sftp:u387549-sub1@u387549.your-storagebox.de:23/hsb0";
        # OPS-175: Resend accepts From only on the verified barta.cm domain.
        MAIL_FROM = "fleet@barta.cm";
        MAIL_SUBJECT = "💾 Restic backup report (hsb0)";
        CRON_BACKUP_EXPRESSION = "0 2 * * *";
        PHAROS_BACKUP_STATUS_FILE = "/pharos-backup-status/restic-cron-hetzner.json";
      };
      env_file = [
        # Load RESTIC_PASSWORD from agenix (shared with csb0)
        "/run/agenix/restic-hetzner-env"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=false"
      ];
    };
    smtp = {
      image = "namshi/smtp";
      restart = "unless-stopped";
      environment = [
        "TZ=Europe/Vienna"
        "SMARTHOST_ADDRESS=smtp.resend.com" # OPS-175: Resend, per-host key, sender domain barta.cm
        "SMARTHOST_PORT=587"
        "SMARTHOST_USER=resend"
        "SMARTHOST_ALIASES=*"
        "RELAY_NETWORKS=:172.0.0.0/8"
      ];
      env_file = [
        # NIX-6 / OPS-175: authenticated relay; SMARTHOST_PASSWORD is now a
        # per-host Resend key rather than the Hover mailbox credential.
        "/run/agenix/hsb0-mailrelay-env"
      ];
      labels = [
        "traefik.enable=false"
        "com.centurylinklabs.watchtower.enable=false"
      ];
    };
    openclaw-gateway = {
      # Disabled 2026-09-09 to free RAM; unused for now. Reactivate by removing
      # the `profiles` line (or activating profile `openclaw`) and switching.
      profiles = [ "openclaw" ];
      build = "./openclaw-gateway";
      container_name = "openclaw-gateway";
      restart = "unless-stopped";
      network_mode = "host";
      volumes = [
        # Shared OpenClaw state (all agents live under here)
        "/var/lib/openclaw-gateway/data:/home/node/.openclaw:rw"
        # Git-managed config (read-only source, copied to data volume at boot)
        "./openclaw-gateway/openclaw.json:/home/node/.openclaw-config/openclaw.json:ro"
        # SHARED secrets (both agents use these)
        "/run/agenix/hsb0-elevenlabs-api-key:/run/secrets/elevenlabs-api-key:ro"
        "/run/agenix/hsb0-groq-api-key:/run/secrets/groq-api-key:ro"
        "/run/agenix/hsb0-uptime-kuma-api-key:/run/secrets/uptime-kuma-api-key:ro"
        "/run/agenix/hsb0-openclaw-gateway-token:/run/secrets/gateway-token:ro"
        # FleetCom operator-token + pubkey mounts removed (FLEET-198): FleetCom
        # decommissioned. The entrypoint's FLEET-52 pre-seed now no-ops (guarded);
        # entrypoint block + fleetcom-pubkey.pem cleanup tracked in FLEET-200.
        "/run/agenix/hsb0-openclaw-openrouter-key:/run/secrets/openrouter-key:ro"
        "/run/agenix/hsb0-openclaw-brave-key:/run/secrets/brave-key:ro"
        "/run/agenix/hsb0-openclaw-hass-token:/run/secrets/hass-token:ro"
        "/run/agenix/hsb0-openclaw-opus-gateway:/home/node/.openclaw/credentials/opus-gateway.env:ro"
        # PPM API key (pm.barta.cm) — shared by Merlin + Nimue (NIX-80).
        "/run/agenix/hsb0-ppm-api-key:/run/secrets/ppm-api-key:ro"
        # MERLIN-specific secrets
        "/run/agenix/hsb0-openclaw-telegram-token:/run/secrets/telegram-token-merlin:ro"
        "/run/agenix/hsb0-openclaw-github-pat:/run/secrets/github-pat-merlin:ro"
        "/run/agenix/hsb0-gogcli-keyring-password:/run/secrets/gogcli-keyring-password:ro"
        "/run/agenix/hsb0-merlin-ssh-key:/run/secrets/merlin-ssh-key:ro"
        "./openclaw-gateway/ssh_config:/home/node/.ssh/config:ro"
        # NIMUE-specific secrets
        "/run/agenix/hsb0-nimue-telegram-token:/run/secrets/telegram-token-nimue:ro"
        "/run/agenix/hsb0-nimue-github-pat:/run/secrets/github-pat-nimue:ro"
        "/run/agenix/hsb0-nimue-gogcli-keyring-password:/run/secrets/gogcli-keyring-password-nimue:ro"
        "/run/agenix/hsb0-nimue-gogcli-credentials:/run/secrets/nimue-gogcli-credentials:ro"
        "/run/agenix/hsb0-nimue-icloud-password:/run/secrets/icloud-password-nimue:ro"
        # TODO: Uncomment when Azure AD app (Merlin-AI-hsb0-cal) is created
        # - /run/agenix/hsb0-openclaw-m365-cal-client-id:/run/secrets/m365-cal-client-id:ro
        # - /run/agenix/hsb0-openclaw-m365-cal-tenant-id:/run/secrets/m365-cal-tenant-id:ro
        # - /run/agenix/hsb0-openclaw-m365-cal-client-secret:/run/secrets/m365-cal-client-secret:ro
        # Per-agent external tool configs (isolated paths, NOT shared)
        "/var/lib/openclaw-gateway/merlin-vdirsyncer:/home/node/.config/merlin/vdirsyncer:rw"
        "/var/lib/openclaw-gateway/merlin-khal:/home/node/.config/merlin/khal:rw"
        "/var/lib/openclaw-gateway/merlin-gogcli:/home/node/.config/merlin/gogcli:rw"
        "/var/lib/openclaw-gateway/nimue-vdirsyncer:/home/node/.config/nimue/vdirsyncer:rw"
        "/var/lib/openclaw-gateway/nimue-khal:/home/node/.config/nimue/khal:rw"
        "/var/lib/openclaw-gateway/nimue-gogcli:/home/node/.config/nimue/gogcli:rw"
      ];
      # GOG_ACCOUNT and GOG_KEYRING_BACKEND are intentionally NOT here —
      # they differ per agent and are injected by entrypoint.sh per-agent.
      # bind=lan (0.0.0.0) means gateway listens on loopback + LAN + tailnet.
      # CLI inside container defaults to ws://127.0.0.1 — no URL override needed,
      # no TLS fingerprint issues. Browser uses https://100.64.0.6:18789.
      user = "node";
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
      ];
    };
    ncps = {
      # Pinned (was :latest). 2026-06-13: ':latest' silently jumped v0.6.1 ->
      # v0.10.0-rc14, which crash-loops on the existing DB ("no such table:
      # config" on serve) and also broke Cachix nar-URL parsing. Hold at the
      # last-known-good release; bump deliberately + test before moving the pin.
      image = "kalbasit/ncps:v0.6.1";
      container_name = "ncps";
      restart = "unless-stopped";
      ports = [
        "8501:8501"
      ];
      volumes = [
        "/var/lib/ncps:/storage"
        # ROOT-CAUSE FIX (2026-07-01): the SQLite index lives on a SEPARATE fs
        # (/var/lib/ncps-db on zroot/root) — NOT inside the quota'd /storage
        # dataset. Before, a full /storage (at ZFS quota) meant SQLite couldn't
        # write, so ncps crash-looped AND its own LRU eviction couldn't run to
        # recover → permanent self-wedge needing manual intervention (happened
        # twice). With the DB decoupled, /storage filling only fails NEW nar
        # writes; the DB stays writable, LRU still runs on schedule, trims
        # /storage, and ncps auto-recovers with zero human action. docker
        # auto-creates this host dir on fresh installs; live hosts get the
        # existing db.sqlite* moved here once.
        "/var/lib/ncps-db:/dbstorage"
        "/run/agenix/ncps-key:/run/secrets/ncps-key:ro"
      ];
      entrypoint = [
        "/bin/ncps"
      ];
      command = [
        "serve"
        "--cache-hostname=hsb0.lan"
        "--cache-database-url=sqlite:/dbstorage/db.sqlite?_pragma=foreign_keys(1)"
        "--cache-storage-local=/storage"
        "--cache-temp-path=/tmp"
        "--server-addr=0.0.0.0:8501"
        "--cache-allow-put-verb"
        "--cache-max-size=42G"
        "--cache-lru-schedule=0 */6 * * *"
        "--cache-secret-key-path=/run/secrets/ncps-key"
        "--cache-upstream-url=https://cache.nixos.org"
        "--cache-upstream-public-key=cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY="
      ];
      # nix-community.cachix.org dropped 2026-06-13: ncps v0.6.1 can't parse
      # Cachix UUID-style nar URLs (nar/<uuid>.nar.zst) -> HTTP 500 on
      # nix-community-only paths (surfaced during a home-manager switch).
      # Clients keep it as a direct substituter, so those paths fall through
      # cleanly (404 miss), just not LAN-cached. Re-add if a newer ncps fixes it.
      environment = [
        "NCPS_LOG_LEVEL=info"
        "ANALYTICS_REPORTING_ENABLED=false"
        # Force HTTP/1.1 to upstreams. ncps's Go http2 client stalls against
        # Fastly (cache.nixos.org CDN): pooled h2 conns hang with "http2: timeout
        # awaiting response headers", marking upstreams unhealthy -> HTTP 500 to
        # clients on every cache miss, while fresh curl/h2 still works. Disabling
        # the Go http2 client transport avoids the stall. (NIX, 2026-05-30)
        "GODEBUG=http2client=0"
      ];
    };
    # Speedtest Tracker — periodic Ookla speedtest + history UI (NIX-171 follow-up).
    # Measures the home WAN (Starlink) from hsb0, the network-core/DNS box.
    # Standalone: own SQLite DB + web dashboard, no Grafana/InfluxDB involved.
    # UI: http://hsb0.lan:8765 (or tailnet 100.64.0.6:8765). Schedule: every 15 min.
    # APP_KEY is root-only agenix material consumed through LinuxServer FILE__.
    speedtest-tracker = {
      image = "lscr.io/linuxserver/speedtest-tracker:latest";
      container_name = "speedtest-tracker";
      restart = "unless-stopped";
      ports = [
        "8765:80"
      ];
      volumes = [
        "/var/lib/speedtest-tracker:/config"
        "/run/agenix/hsb0-speedtest-tracker-app-key:/run/secrets/speedtest-tracker-app-key:ro"
      ];
      environment = [
        "PUID=1000"
        "PGID=1000"
        "TZ=Europe/Vienna"
        "FILE__APP_KEY=/run/secrets/speedtest-tracker-app-key"
        "APP_URL=http://hsb0.lan:8765"
        "DB_CONNECTION=sqlite"
        "SPEEDTEST_SCHEDULE=*/15 * * * *"
        # Pin to a fixed Ookla server (Timewarp IT Consulting GmbH, Graz) so
        # results are comparable run-to-run instead of a roaming auto-pick.
        "SPEEDTEST_SERVERS=45732"
      ];
      labels = [
        "traefik.enable=false"
        "com.centurylinklabs.watchtower.enable=true"
      ];
    };
    # Pharos beacon (PHAROS-6) — reports this host's status + nix freshness to
    # pharosd (csb1) every 60s; succeeds the FleetCom bosun agent above.
    pharos-beacon = {
      image = "ghcr.io/inspr-at/pharos/pharosd:261031180823.0.0@sha256:822fe56a34822576bd64d89ceeeae0062dfbe5b660adb50c71a434763c746b0c";
      container_name = "pharos-beacon";
      restart = "unless-stopped";
      init = true;
      read_only = true;
      cap_drop = [
        "ALL"
      ];
      security_opt = [
        "no-new-privileges:true"
      ];
      pids_limit = 64;
      mem_limit = "256m";
      cpus = "0.5";
      tmpfs = [
        "/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777"
      ];
      network_mode = "host";
      user = "1000:1000";
      entrypoint = [
        "/usr/local/bin/pharos-beacon"
      ];
      env_file = [
        "/run/agenix/pharos-beacon-hsb0-env"
      ];
      environment = [
        "PHAROS_URL=http://100.64.0.4:8088"
        "PHAROS_INTERVAL=60"
        "PHAROS_HOSTNAME=hsb0"
        "PHAROS_PREFERENCES_FILE=/etc/pharos/host-preferences.json"
        "PHAROS_CURRENT_KERNEL_MODULES_DIR=/host/run/current-system/kernel-modules/lib/modules"
        "PHAROS_NIX_DEPLOYMENT_EVIDENCE_FILE=/host/pharos-deployment/evidence.json"
        "PHAROS_NIXCFG_REMOTE_URL=https://github.com/markus-barta/nixcfg.git"
        "PHAROS_NIXCFG_REMOTE_REF=refs/heads/main"
        "PHAROS_NIXPKGS_REMOTE_URL=https://github.com/NixOS/nixpkgs.git"
        "NIXCFG_DIR=/nixcfg"
        "GIT_CONFIG_COUNT=1"
        "GIT_CONFIG_KEY_0=safe.directory"
        "GIT_CONFIG_VALUE_0=/nixcfg"
        # OPS-140: read the restic status file for backup posture reporting
        "PHAROS_BACKUP_MODE=status-file"
        "PHAROS_BACKUP_STATUS_FILE=/pharos-backup-status/restic-cron-hetzner.json"
      ];
      volumes = [
        "/home/mba/Code/nixcfg:/nixcfg:ro"
        "/run/pharos-deployment:/host/pharos-deployment:ro" # OPS-186: directory, not the file — see flake.nix activation script
        "/etc/NIXOS:/etc/NIXOS:ro"
        "/run/pharos-preferences:/etc/pharos:ro"
        "/run/current-system/kernel-modules/lib/modules:/host/run/current-system/kernel-modules/lib/modules:ro"
        # PHAROS-341: the next boot's kernel. Directories at their own paths, so later generations are visible.
        "/nix/var/nix/profiles:/nix/var/nix/profiles:ro"
        "/nix/store:/nix/store:ro"
        "/var/lib/hsb0-docker/pharos-backup-status:/pharos-backup-status:ro"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
      ];
    };
    # IB Gateway (paper) — Interactive Brokers API for desks (Joe/Joel/J).
    # Enabled paper IB Gateway on hsb0 (2026-09-09). Default compose up starts it.
    # Image channel matches Mac IB Gateway 10.45 (stable = 10.45.1j).
    # Docs: https://github.com/gnzsnz/ib-gateway-docker
    #
    # Paper only: host Tailscale 100.64.0.6:4002 -> container socat 4004 -> internal 4002.
    # Do NOT publish live 4001/4003. Do NOT bind 0.0.0.0 or LAN 192.168.1.99 (plaintext IB API).
    # Mac must NOT run Gateway or an SSH -L tunnel; desks connect over Tailscale directly.
    # See hosts/hsb0/docs/IB-GATEWAY.md.
    ib-gateway = {
      image = "ghcr.io/gnzsnz/ib-gateway:10.45";
      container_name = "ib-gateway";
      restart = "unless-stopped";
      # Cap so Gateway cannot starve AdGuard/DNS on this 8G host.
      mem_limit = "1280m";
      ports = [
        "100.64.0.6:4002:4004"
      ];
      volumes = [
        "/var/lib/ib-gateway/tws_settings:/home/ibgateway/tws_settings"
        "/run/agenix/hsb0-ib-gateway-password:/run/secrets/ib-gateway-password:ro"
      ];
      env_file = [ "/run/agenix/hsb0-ib-desk-env" ];
      environment = [
        # One IBKR login for paper + live; TRADING_MODE picks the session.
        # Login identity: see the private PPM runbook `host-hsb0`.
        "TWS_PASSWORD_FILE=/run/secrets/ib-gateway-password"
        "TRADING_MODE=paper"
        # Permit paper API writes; client policy still controls order authority.
        "READ_ONLY_API=no"
        "TWS_SETTINGS_PATH=/home/ibgateway/tws_settings"
        "JAVA_HEAP_SIZE=768"
        "TIME_ZONE=Europe/Vienna"
        "TZ=Europe/Vienna"
        "EXISTING_SESSION_DETECTED_ACTION=primary"
        "TWS_ACCEPT_INCOMING=accept"
        "TWOFA_TIMEOUT_ACTION=restart"
        "RELOGIN_AFTER_TWOFA_TIMEOUT=yes"
        # IBC format hh:mm AM/PM; evening Vienna daily restart (avoids daily 2FA).
        "AUTO_RESTART_TIME=11:00 PM"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=false"
      ];
      # HOSTD-58: prove the paper API (internal 4002), not socat 4004.
      # Unhealthy here is not farm-ready and does not restart the container;
      # session recovery is the ib-gateway-session supervisor (one-attempt budget).
      healthcheck = {
        test = [
          "CMD-SHELL"
          "awk 'BEGIN { ok = 0 } $1 != \"sl\" && toupper($4) == \"0A\" { n = split($2, a, \":\"); if (tolower(a[n]) == \"0fa2\") ok = 1 } END { exit (ok ? 0 : 1) }' /proc/net/tcp /proc/net/tcp6"
        ];
        interval = "30s";
        timeout = "3s";
        retries = 3;
        start_period = "180s";
      };
    };

    # Joe board pusher — paper Gateway reporting client → csb0 inbox every 30s.
    # host network so Tailscale-bound 100.64.0.6:4002 is reachable. Never live 4001.
    joe-board-pusher = {
      build = "./joe-board-pusher";
      container_name = "joe-board-pusher";
      restart = "unless-stopped";
      network_mode = "host";
      env_file = [ "/run/agenix/hsb0-ib-desk-env" ];
      environment = [
        "TZ=Europe/Vienna"
        "JOE_PUSH_INTERVAL_SEC=30"
        # OPS-556: disabled until a fixed first eligible day is set at deployment.
        "JOE_EQUITY_CLOSE_FIRST_DAY="
      ];
      volumes = [
        "/run/agenix/joe-board-push-token:/run/secrets/joe-board-push-token:ro"
        # Durable execution state: /var/lib/joe-board-pusher/family-ledger.json.
        "/var/lib/joe-board-pusher:/var/lib/joe-board-pusher:rw"
        # Only this narrow outcome stream is handed to the Results producer.
        "/var/lib/joe-desk-equity-closes:/var/lib/joe-desk-equity-closes:rw"
        # OPS-392: intent ownership evidence only; follow atomic ledger replacement.
        "/var/lib/paper-desk-executor:/var/lib/paper-desk-executor:ro"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=false"
      ];
    };

    # OPS-392: staging only; independently limited and unable to reach a broker/inbox.
    joe-household-v2-stage = {
      container_name = "joe-household-v2-stage";
      command = [
        "node"
        "v2-stage-supervisor.mjs"
      ];
      restart = "unless-stopped";
      network_mode = "none";
      mem_limit = "128m";
      memswap_limit = "128m";
      # JOED-100 (2026-10-27): 0.25 starved the worker's cold start (full receipts.jsonl scan, ~11 MB) past the
      # supervisor's 5 s ready watchdog, so every recreate looped on worker_timeout and the board went stale.
      cpus = 1.0;
      pids_limit = 32;
      read_only = true;
      cap_drop = [ "ALL" ];
      security_opt = [ "no-new-privileges:true" ];
      user = "1000:1000";
      # JOED-102: the receipt-scan checkpoint (bounded cold start) lives in stager-only storage. No other
      # service may mount it or see the variable (eval-time assertion in ../configuration.nix). Overlays
      # must APPEND to this list: recursiveUpdate replaces lists, which would silently drop the checkpoint.
      environment = [ "JOE_V2_STAGE_CHECKPOINT_DIR=/var/lib/joe-household-v2-stage-checkpoint" ];
      volumes = [
        "/var/lib/joe-board-pusher/v2:/var/lib/joe-board-pusher/v2:rw"
        "/run/joe-household-v2:/run/joe-household-v2:rw"
        "/var/lib/joe-household-v2-stage-checkpoint:/var/lib/joe-household-v2-stage-checkpoint:rw"
      ];
    };

    # hsb0-home — HostDash service landing page for this host. Static HTML/CSS/JS
    # served by nginx on :80, built from markus-barta/hostdash via Nix and mounted
    # read-only from /etc.
    hsb0-home = {
      image = "nginx:alpine";
      container_name = "hsb0-home";
      restart = "unless-stopped";
      extra_hosts = [ "host.docker.internal:host-gateway" ];
      ports = [
        "80:80"
      ];
      environment = [
        "TZ=Europe/Vienna"
      ];
      volumes = [
        "/etc/hostdash/hsb0/share/hostdash-hsb0:/usr/share/nginx/html:ro"
        # NIX-280: runtime status artifact, served SAME-ORIGIN at ./status/status.json.
        #
        # Same-origin is the whole point: HostDash's browser probe uses no-cors, whose
        # response is OPAQUE (an HTTP 500 reads as "up", a self-signed cert reads as
        # "down"), and a cross-origin status endpoint would inherit exactly that
        # blindness. Served beside index.html, the JSON is fully readable and `running`
        # becomes knowable — including for services with no HTTP endpoint at all, which
        # no browser could ever probe.
        #
        # NOTE the mount path: NOT /usr/share/nginx/html/status. That parent is an
        # immutable /nix/store bind mount, and Docker cannot create a mountpoint inside a
        # read-only mount — it fails with "mkdirat .../status: read-only file system" and
        # leaves the container stuck in `Created`, taking the dashboard offline (learned
        # the hard way on hsb1, 2026-07-14). Mounted outside the app root; nginx aliases
        # it back under the same origin.
        "/var/lib/hostdash-status:/srv/hostdash-status:ro"
        "/etc/hostdash-nginx.conf:/etc/nginx/conf.d/default.conf:ro"
        # OPS-353: the In-flight page. Content dir outside the read-only app root (same reason
        # as /status/ above); the location snippet goes into the shared conf's include point.
        "/var/lib/inflight:/srv/inflight:ro"
        "/etc/hsb0-home-inflight.conf:/etc/nginx/hostdash-extra/inflight.conf:ro"
        # OPS-380: the video overview page, same pattern as /inflight/.
        "/var/lib/videos:/srv/videos:ro"
        "/etc/hsb0-home-videos.conf:/etc/nginx/hostdash-extra/videos.conf:ro"
        # OPS-508: the Pharos fleet overview page, same pattern as /videos/.
        "/var/lib/pharosfleet:/srv/pharosfleet:ro"
        "/etc/hsb0-home-pharosfleet.conf:/etc/nginx/hostdash-extra/pharosfleet.conf:ro"
        # OPS-774: server blocks belong at http scope, outside HostDash's location include.
        "/etc/hsb0-home-hausnetz.conf:/etc/nginx/conf.d/hausnetz.conf:ro"
        "/etc/hsb0-home-hausnetz-redirect.conf:/etc/nginx/hostdash-extra/hausnetz-redirect.conf:ro"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=true"
        "traefik.enable=false"
      ];
    };
  };
}

# ── comments from the retired yml that could not be auto-anchored ──
# [ncps]       # DB on /dbstorage (own fs), decoupled from the quota'd /storage — see the
# [ncps]       # volumes block above. This is what makes a full cache self-recover.
# [ncps]       # cache-max-size is enforced ONLY by the LRU cron below, not as a live cap.
# [ncps]       # Must stay well under the ZFS quota (64G, disk-config.zfs.nix): between LRU
# [ncps]       # runs ncps keeps caching with no ceiling, so headroom (quota - this) must
# [ncps]       # exceed the largest inter-run burst (the fleet warmer). 8G was too thin and
# [ncps]       # deadlocked twice; 22G + 6-hourly LRU is the durable margin. NIX (2026-07-01).
# [ncps]       # Every 6h (was daily 0 3 * * *): shrinks the max accumulation window 4x so a
# [ncps]       # warmer/heavy-build burst can't sit until the next day and overflow the FS.
# [restic-cron-hetzner] # 2:00am (was on: CRON_BACKUP_EXPRESSION: "0 2 * * *")
