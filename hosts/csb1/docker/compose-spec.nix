# csb1 container stack — the compose spec, authored in Nix (OPS-116).
#
# Replaces hosts/csb1/docker/docker-compose.yml. Rendered into the closure and
# reconciled at switch by modules/shared/compose-stack, so a resolver-policy
# change can no longer strand a running container (OPS-113).
#
# 🔴 `dns` / `dns_search` MUST NOT appear here — the module injects them from
# config.networking.nameservers into every network_mode: host service.
#
# Largest stack. Live data in paperless/docmost/postgres/minio on csb1_* named
# volumes — the project name is load-bearing above all other hosts.
# traefik holds a STATIC IP on hausv-proxy (10.253.254.2).
#
# Verify any change with:
#   nix shell nixpkgs#yq-go -c ./tests/compose_stack_gate.py csb1
# Incident-history comments carried over from the retired yml (OPS-127).

# Incident-history comments carried over from the retired yml (OPS-127).
# Compose project name: csb1 — named volumes depend on it.

# ── carried from the retired docker-compose.yml ──
# csb1 main docker stack — git-tracked (NIX-110 migration)
#
# Previously at /home/mba/docker/docker-compose.yml; now lives in nixcfg
# matching the csb0 pattern. Deploy with:
#   cd ~/Code/nixcfg/hosts/csb1/docker && docker compose up -d
#
# Project name preserved as `csb1` so all named volumes (csb1_*) and
# networks (csb1_*) survive the cutover without data migration.
#
# Secrets: ALL env_files now use /run/agenix/... paths (M4 migration of
# the loose ~/secrets/ and ./xxx.env files into agenix). Container reads
# at runtime via agenix-decrypted bind. No plaintext secrets in this file.
let
  # NIX-501 — the same opt-in topology imported by configuration.nix. With
  # active=false every list/map helper below returns the pre-Flow spec.
  sharedFlow = import ../shared-flow.nix;
  flowNetwork =
    address:
    if sharedFlow.active then
      {
        traefik = null;
        ${sharedFlow.network.composeKey}.ipv4_address = address;
      }
    else
      [ "traefik" ];
  pharosPublicEnvironment =
    if sharedFlow.active then
      [
        "PHAROS_PUBLIC_ORIGIN=${sharedFlow.publicOrigin}"
        "PHAROS_PUBLIC_BASE_PATH=${sharedFlow.basePaths.pharos}"
      ]
    else
      [ ];
  sharedFlowRouteVolumes =
    if sharedFlow.active then
      [
        (privateBind "/run/inspr-shared-flow/dynamic.yml" "/etc/traefik/dynamic/inspr-shared-flow.yml")
      ]
    else
      [ ];
  # NIX-400: reviewed snapshot of Cloudflare's authoritative public ingress
  # ranges. T58 compares this pin with the two official endpoints online; a
  # range change is a reviewed deployment dependency, never a reason to widen
  # the router to Docker-private peers.
  cloudflare = builtins.fromJSON (builtins.readFile ./traefik/inspr-auth-edge-contract.json);
  cloudflareSourceRanges = builtins.concatStringsSep "," cloudflare.cloudflareRanges;
  # NIX-442 / PHAROS-257 — the same file hosts/csb1/configuration.nix wires
  # the Flow host module from, so compose and the module share one switch.
  #
  # 🔴 Why this is conditional: pharosd panics when PHAROS_FLOW_CONFIG_FILE is
  # set and the config or API key is missing or has the wrong owner/mode/parent.
  # Absent = Flow off, which is the pre-NIX-442 behaviour. Do not set
  # PHAROS_FLOW_ALLOW_LOOPBACK_ORIGIN here; that flag is harness-only.
  flow = import ../pharos-flow-host.nix;
  flowHostEnvironment = if flow.active then [ "PHAROS_FLOW_CONFIG_FILE=${flow.configFile}" ] else [ ];
  # Each credential is its own inode: pharosd compares (device, inode) and
  # refuses a shared API-key/handoff file. Read-only, create_host_path false, so
  # a missing source fails the container start instead of silently binding an
  # empty directory over the mount point.
  privateBind = source: target: {
    type = "bind";
    inherit source target;
    read_only = true;
    bind = {
      create_host_path = false;
    };
  };
  # Directory bind first so the in-container parent is the 0700 uid-10001
  # directory systemd publishes, not a Docker-created root 0755 parent that
  # Flow's parser refuses. The API key is a distinct inode overlay.
  flowHostVolumes =
    if flow.active then
      [
        (privateBind "/run/pharos/flow-host" "/run/pharos/flow-host")
        (privateBind flow.hostApiKeyFile flow.apiKeyFile)
      ]
    else
      [ ];
in
{
  name = "csb1";
  services = {
    # NIX-422 / OPS-196: public pages required for production OAuth.
    barta-public = {
      image = "nginx:stable-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce";
      restart = "unless-stopped";
      read_only = true;
      tmpfs = [
        "/var/cache/nginx"
        "/run"
        "/tmp"
      ];
      volumes = [ "${../web/barta-public}:/usr/share/nginx/html:ro" ];
      networks = [ "traefik" ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=true"
        "traefik.docker.network=traefik"
        "traefik.http.routers.barta-public.rule=Host(`barta.cm`) || Host(`www.barta.cm`)"
        "traefik.http.routers.barta-public.entrypoints=web-secure"
        "traefik.http.routers.barta-public.tls=true"
        "traefik.http.routers.barta-public.tls.certresolver=default"
        "traefik.http.services.barta-public.loadbalancer.server.port=80"
        "traefik.http.routers.barta-public-http.rule=Host(`barta.cm`) || Host(`www.barta.cm`)"
        "traefik.http.routers.barta-public-http.entrypoints=web"
        "traefik.http.routers.barta-public-http.middlewares=barta-public-https@docker"
        "traefik.http.middlewares.barta-public-https.redirectscheme.scheme=https"
      ];
    };
    # OPS-1152: single private pages under barta.cm/<word>-<name> and their files. They live on the host in
    # /var/lib/csb1-docker/barta-pages (copy + atomic rename, RUNBOOK); no name appears in this public repo.
    # The longer rule wins over barta-public, which keeps every other path (OAuth pages).
    barta-pages = {
      image = "nginx:stable-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce";
      restart = "unless-stopped";
      read_only = true;
      tmpfs = [
        "/var/cache/nginx"
        "/run"
        "/tmp"
      ];
      volumes = [
        "/var/lib/csb1-docker/barta-pages:/srv/barta-pages:ro"
        "${../web/barta-pages-nginx.conf}:/etc/nginx/conf.d/default.conf:ro"
      ];
      networks = [ "traefik" ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=true"
        "traefik.docker.network=traefik"
        "traefik.http.routers.barta-pages.rule=Host(`barta.cm`) && PathRegexp(`^/[a-z]+-[a-z0-9]{4,32}(/.*)?$`)"
        "traefik.http.routers.barta-pages.entrypoints=web-secure"
        "traefik.http.routers.barta-pages.tls=true"
        "traefik.http.routers.barta-pages.tls.certresolver=default"
        "traefik.http.services.barta-pages.loadbalancer.server.port=80"
      ];
    };
    # OPS-337: bytepoets.com memorial page (BYTEPOETS 2011–2026); DNS in
    # the private repo markus-barta/barta-iac (cloudflare/<zone>/).
    # Every path serves the page.
    bytepoets-memorial = {
      image = "nginx:stable-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce";
      restart = "unless-stopped";
      read_only = true;
      tmpfs = [
        "/var/cache/nginx"
        "/run"
        "/tmp"
      ];
      volumes = [
        "${../web/bytepoets}:/usr/share/nginx/html:ro"
        "${../web/bytepoets-nginx.conf}:/etc/nginx/conf.d/default.conf:ro"
      ];
      networks = [ "traefik" ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=true"
        "traefik.docker.network=traefik"
        "traefik.http.routers.bytepoets-memorial.rule=Host(`bytepoets.com`) || Host(`www.bytepoets.com`)"
        "traefik.http.routers.bytepoets-memorial.entrypoints=web-secure"
        "traefik.http.routers.bytepoets-memorial.tls=true"
        "traefik.http.routers.bytepoets-memorial.tls.certresolver=default"
        "traefik.http.services.bytepoets-memorial.loadbalancer.server.port=80"
        "traefik.http.routers.bytepoets-memorial-http.rule=Host(`bytepoets.com`) || Host(`www.bytepoets.com`)"
        "traefik.http.routers.bytepoets-memorial-http.entrypoints=web"
        "traefik.http.routers.bytepoets-memorial-http.middlewares=bytepoets-memorial-https@docker"
        "traefik.http.middlewares.bytepoets-memorial-https.redirectscheme.scheme=https"
      ];
    };

    # OPS-340: jhw22-wp.hausv.org, public static page for a private WEG heat-pump project (one index.html,
    # in-page PIN only, noindex). Same pinned read-only nginx as bytepoets-memorial; no backend, no state.
    # OPS-343 (Markus 2026-10-16: iterate fast, no per-version PR/CI): the content is no longer part of the
    # closure. It lives on the host in /var/lib/csb1-docker/jhw22-wp (releases/<id>/ + a relative `current`
    # symlink that nginx follows per request), deployed by copy + atomic symlink swap (RUNBOOK).
    jhw22-wp = {
      image = "nginx:stable-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce";
      restart = "unless-stopped";
      read_only = true;
      tmpfs = [
        "/var/cache/nginx"
        "/run"
        "/tmp"
      ];
      volumes = [
        "/var/lib/csb1-docker/jhw22-wp:/srv/jhw22-wp:ro"
        "${../web/jhw22-wp-nginx.conf}:/etc/nginx/conf.d/default.conf:ro"
      ];
      networks = [ "traefik" ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=true"
        "traefik.docker.network=traefik"
        "traefik.http.routers.jhw22-wp.rule=Host(`jhw22-wp.hausv.org`)"
        "traefik.http.routers.jhw22-wp.entrypoints=web-secure"
        "traefik.http.routers.jhw22-wp.tls=true"
        "traefik.http.routers.jhw22-wp.tls.certresolver=default"
        "traefik.http.routers.jhw22-wp.middlewares=hausv-hsts@file"
        "traefik.http.services.jhw22-wp.loadbalancer.server.port=80"
        "traefik.http.routers.jhw22-wp-http.rule=Host(`jhw22-wp.hausv.org`)"
        "traefik.http.routers.jhw22-wp-http.entrypoints=web"
        "traefik.http.routers.jhw22-wp-http.middlewares=jhw22-wp-https@docker"
        "traefik.http.middlewares.jhw22-wp-https.redirectscheme.scheme=https"
      ];
    };
    # HAUSV-918 / OPS-675: retirement fallback for the private hausv-jhw22
    # project. Priority 1 stays below its running app's default rule-length
    # priority; stopping only hausv-org hands both hosts over without a gap.
    # Unlike jhw22-wp's copy deployments, the approved bytes live in the closure.
    hausv-pause = {
      image = "nginx:stable-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce";
      restart = "unless-stopped";
      user = "101:101";
      read_only = true;
      cap_drop = [ "ALL" ];
      security_opt = [ "no-new-privileges:true" ];
      mem_limit = "32m";
      pids_limit = 32;
      # One worker, an unprivileged listener, and no writable persistent state.
      entrypoint = [ "nginx" ];
      command = [
        "-g"
        "daemon off;"
      ];
      tmpfs = [
        "/tmp:rw,noexec,nosuid,nodev,size=8m,mode=1777"
        "/var/cache/nginx:rw,noexec,nosuid,nodev,size=8m,uid=101,gid=101,mode=0700"
      ];
      volumes = [
        "${./hausv-pause/index.html}:/usr/share/nginx/html/index.html:ro"
        "${./hausv-pause/nginx.conf}:/etc/nginx/nginx.conf:ro"
      ];
      networks = [ "traefik" ];
      healthcheck = {
        test = [
          "CMD-SHELL"
          "wget -q -O - http://127.0.0.1:8080/healthz | grep -Fxq 'hausv-pause ok'"
        ];
        interval = "30s";
        timeout = "3s";
        retries = 3;
        start_period = "5s";
      };
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=true"
        "traefik.docker.network=traefik"
        "traefik.http.routers.hausv-pause.rule=Host(`hausv-legacy.barta.cm`) || Host(`jhw22.hausv.org`)"
        "traefik.http.routers.hausv-pause.priority=1"
        "traefik.http.routers.hausv-pause.entrypoints=web-secure"
        "traefik.http.routers.hausv-pause.tls=true"
        "traefik.http.routers.hausv-pause.tls.certresolver=default"
        "traefik.http.routers.hausv-pause.middlewares=hausv-hsts@file"
        "traefik.http.services.hausv-pause.loadbalancer.server.port=8080"
        "traefik.http.routers.hausv-pause-http.rule=Host(`hausv-legacy.barta.cm`) || Host(`jhw22.hausv.org`)"
        "traefik.http.routers.hausv-pause-http.priority=1"
        "traefik.http.routers.hausv-pause-http.entrypoints=web"
        "traefik.http.routers.hausv-pause-http.middlewares=hausv-pause-https@docker"
        "traefik.http.middlewares.hausv-pause-https.redirectscheme.scheme=https"
      ];
    };
    # AEON-13: PAIMOS AEON app (https://aeon.barta.cm). Which release runs is written down on the host (`container-version
    # list`, OPS-1184); the image pin below is the base until the first `set`, and for a host without a record.
    # Database password, session key, messaging key and the AEON-319 doctrine guard key are
    # host-generated files (aeon-secrets.service);
    # the OIDC client is public (PKCE), so its ID is plain config like PPM's.
    aeon = {
      image = "ghcr.io/inspr-at/aeon:270101065540.0.0-cli@sha256:15b5288eb84c7a38a15121b1ebf217c2ae93cbe8b870d9ef52b86de27f0d8879"; # release 174 Ideal Imager (AEON-3295), CLI-enabled image (serves the matching paimos CLI): see the release notes
      container_name = "aeon";
      restart = "unless-stopped";
      # OPS-809 / AEON-2675: the app drains on SIGTERM for up to 25 s (its
      # default grace); docker's default 10 s would kill it (exit 137).
      stop_grace_period = "30s";
      environment = [
        "AEON_ENV=prod"
        "AEON_ADDR=:8080"
        "AEON_FILES_DIR=/data/files"
        "AEON_PUBLIC_URL=https://aeon.barta.cm"
        # AEON-3295 (release 174): the workspace that runs this instance. A wrong ID stops the server at startup.
        # Release 172 ignores both settings.
        "AEON_OPERATOR_TENANT_ID=5d32191b-252c-4ef4-a406-788316a5ccb7"
        # Traefik reaches aeon from the csb1_traefik network. Without this, all visitors share one sign-in limit.
        "AEON_TRUSTED_PROXIES=172.18.0.0/16"
        # OPS-440 / AEON-1495: Goals "Waiting on you" across instances. The owner's browser reads pma with its own
        # session there; no credential crosses the trust contexts. pma names ppm as its sibling (AGM-169).
        "AEON_INSTANCE_TAG=ppm"
        "AEON_SIBLING_INSTANCES=pma=https://pm.augmentoring.com"
        # AEON-1105 (release 129): live agent chat is default-off; Markus enabled it
        # for ppm only (agm1 stays off). Only "true"/"false" are accepted; anything
        # else stops the server at startup. Releases before 129 ignore the variable.
        "AEON_CHAT_ENABLED=true"
        # AEON-988: release 126 workers exhausted the default pgx pool (4 conns on 4 CPUs); explicit pool 30.
        # AEON-995: the in-app default of 16 (#999) starved under release 135 on 2026-10-16 (pool acquire
        # failures, /api/ready 503), so 30 is back until AEON-1444 lightens the heavy queries.
        "AEON_DATABASE_URL=postgres://aeon@aeon-db:5432/aeon?sslmode=disable&pool_max_conns=30"
        "AEON_DATABASE_PASSWORD_FILE=/run/secrets/aeon-db-password"
        "AEON_SESSION_KEY_FILE=/run/secrets/aeon-session-key"
        "AEON_MESSAGING_KEY_FILE=/run/secrets/aeon-messaging-key"
        "AEON_DOCTRINE_GUARD_KEY_FILE=/run/secrets/aeon-doctrine-guard-key"
        "AEON_PHONE_PUSH_VAPID_FILE=/run/secrets/aeon-phone-push-vapid.json" # OPS-271: AEON-455 phone push
        # OPS-528 step 0 / AEON-2122: admit app push subscriptions through the INSPR push relay on csb0.
        # Exact DNS host only, no relay credentials; empty leaves relay subscriptions disabled.
        "AEON_PHONE_PUSH_RELAY_HOST=push.inspr.at"
        # OPS-269: AEON review GitHub App (paimos-delivery-inspr-at), release 126 webhook route
        "AEON_REVIEW_APP_ID=5223951"
        "AEON_REVIEW_INSTALLATION_ID=168865053"
        "AEON_REVIEW_APP_TENANT_ID=5d32191b-252c-4ef4-a406-788316a5ccb7"
        "AEON_REVIEW_APP_REPOSITORY=inspr-at/paimos"
        "AEON_REVIEW_APP_KEY_FILE=/run/secrets/aeon-review-app-key.pem"
        "AEON_REVIEW_WEBHOOK_SECRET_FILE=/run/secrets/aeon-review-webhook-secret"
        "AEON_OIDC_ISSUER=https://auth.inspr.at"
        "AEON_OIDC_CLIENT_ID=392036080846700555@inspr.at"
        "AEON_BOOTSTRAP_ADMIN_EMAIL=markus@barta.com"
      ];
      volumes = [
        "/var/lib/csb1-docker/aeon-files:/data/files"
        "/var/lib/aeon-secrets/db-password:/run/secrets/aeon-db-password:ro"
        "/var/lib/aeon-secrets/session-key:/run/secrets/aeon-session-key:ro"
        "/var/lib/aeon-secrets/messaging-key:/run/secrets/aeon-messaging-key:ro"
        # Long form with create_host_path false: a missing key fails the start instead of binding a directory.
        (privateBind "/var/lib/aeon-secrets/doctrine-guard-key" "/run/secrets/aeon-doctrine-guard-key")
        (privateBind "/var/lib/aeon-secrets/phone-push-vapid.json" "/run/secrets/aeon-phone-push-vapid.json")
        (privateBind "/var/lib/aeon-secrets/review-app-key.pem" "/run/secrets/aeon-review-app-key.pem")
        (privateBind "/var/lib/aeon-secrets/review-webhook-secret" "/run/secrets/aeon-review-webhook-secret")
      ];
      depends_on = [ "aeon-db" ];
      # Chromium renders quote PDFs in-process (AEON-91): measured cgroup peak 278 MiB
      # for three A4 renders at concurrency 1; 768m leaves headroom (AEON_PDF_CONCURRENCY=1).
      mem_limit = "768m";
      networks = [
        "aeon"
        "traefik"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # composeStack owns this service's image
        # OPS-269: remount rotated credentials without restarting AEON on unrelated switches.
        # OPS-846: resolved in ../configuration.nix (hash of both review ciphertexts from the
        # private secrets input); this file stays a plain attrset that scripts evaluate as is.
        "ops269.review-credentials=@OPS846_REVIEW_CREDENTIALS_REV@"
        "traefik.enable=true"
        "traefik.docker.network=csb1_traefik"
        "traefik.http.routers.aeon.rule=Host(`aeon.barta.cm`)"
        "traefik.http.routers.aeon.tls=true"
        "traefik.http.routers.aeon.tls.certresolver=default"
        "traefik.http.routers.aeon.middlewares=cloudflarewarp@file"
        "traefik.http.services.aeon.loadbalancer.server.port=8080"
        # OPS-308: prevent a poisoned upstream keep-alive connection from being reused.
        "traefik.http.services.aeon.loadbalancer.serversTransport=aeon-noreuse@file"
      ];
    };
    # AEON-12: PAIMOS AEON database (Postgres 18 + pgvector). Superuser and app
    # passwords are host-generated by aeon-secrets.service (never in git or agenix);
    # the app role is created by aeon/initdb without superuser or BYPASSRLS.
    aeon-db = {
      # OPS-619: PostgreSQL 18.7 fixes 52 CVEs. Keep the bookworm base: a newer Debian changes the
      # collation version, and every text index would need a rebuild.
      image = "pgvector/pgvector:0.8.7-pg18@sha256:38681dc6eaf55308e2a4c6de392d131652dcfac70e1263e35cd9b5ea3fe39782";
      container_name = "aeon-db";
      restart = "unless-stopped";
      environment = [
        "POSTGRES_USER=postgres"
        "POSTGRES_PASSWORD_FILE=/run/secrets/aeon-db-superuser-password"
      ];
      # OPS-295/AEON-1106: pg_stat_statements names the statements behind the
      # idle-time load (needs shared_preload_libraries, i.e. a restart; the
      # extension itself is created once in the aeon DB). jit=off: an OLTP
      # workload gains nothing from JIT, which costs per-backend memory.
      command = [
        "postgres"
        "-c"
        "shared_buffers=1GB"
        "-c"
        "max_connections=50"
        "-c"
        "shared_preload_libraries=pg_stat_statements"
        "-c"
        "pg_stat_statements.max=5000"
        "-c"
        "pg_stat_statements.track=top"
        "-c"
        "jit=off"
      ];
      volumes = [
        "aeon_db_data:/var/lib/postgresql"
        "/var/lib/aeon-secrets/db-superuser-password:/run/secrets/aeon-db-superuser-password:ro"
        "/var/lib/aeon-secrets/db-password:/run/secrets/aeon-db-password:ro"
        "${./aeon/initdb}:/docker-entrypoint-initdb.d:ro"
      ];
      # OPS-295: 768m was hit 12x (cgroup OOM kills of Postgres backends ->
      # crash recovery -> 500 bursts) under the agent load since 2026-10-09.
      # OPS-326: 1536m pinned at 99.7 % after release 133 (37 backends, ~1.35 GiB
      # anon; most connections are per-stream LISTEN connections outside the
      # 16-connection pool). Sized for ~40 backends x ~45 MiB + shared_buffers
      # until AEON-1353 multiplexes the listeners.
      # AEON-1444: release 135 backends grow to ~60 MiB (29 backends at
      # 1985/2304 MiB on 2026-10-16), and the in-app pool of 16 starved (AEON-995).
      # 3584m covers max_connections=50 x ~64 MiB + shared_buffers; csb1 has 16 GB.
      # AEON-2029 (2026-10-31, LEAD decision): memory.peak reached 3333/3584 MiB (93 %), backends
      # ~100 MiB each, and the 128MB shared_buffers left the hot pages of a 7.2 GB DB to a ~166 MiB
      # cgroup page cache (DataFileRead waits inside tenant-lock holders). shared_buffers=1GB plus
      # 1.5 GiB more cap: observed peak ~3.3 GiB + 0.9 GiB more buffers = ~4.2 of 5 GiB (covers the observed
      # load, not a worst-case bound for 50 backends). csb1 has 16 GB; the switch kit requires MemAvailable minus the
      # whole new cap to leave >= 2 GiB. Planner settings (effective_cache_size, work_mem) unchanged.
      # OPS-538 (2026-11-02, Markus: "yes raise limits. why not 8GB?"): 29 aeon-main connections held about
      # 3.5 GiB anon on top of ~1 GiB shmem, and 30 connections at the observed 199 MiB top would pass 5 GiB.
      # Everything else on csb1 uses ~4.9 GiB with ZFS ARC capped at 1.5 GiB, so a full 8 GiB leaves ~2.7 GiB
      # plus 10 GiB swap. A ceiling only: shared_buffers and the pool are unchanged. Changing this recreates
      # aeon-db, so it needs its own switch; the release kit stops when aeon-db is replaced during a release.
      mem_limit = "8192m";
      networks = [
        "aeon"
      ];
      # The nightly logical dump publishes only from a healthy database.
      healthcheck = {
        test = [
          "CMD"
          "pg_isready"
          "-U"
          "postgres"
          "-d"
          "aeon"
        ];
        interval = "30s";
        timeout = "5s";
        retries = 5;
        start_period = "20s";
      };
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # composeStack owns this service's image
        "traefik.enable=false"
      ];
    };
    docmost-db = {
      image = "postgres:16-alpine";
      env_file = [
        "/run/agenix/csb1-docmost-postgres-env"
      ];
      volumes = [
        "docmost_db_data:/var/lib/postgresql/data"
      ];
      restart = "unless-stopped";
      networks = [
        "internal"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "traefik.enable=false"
      ];
    };
    docmost-redis = {
      image = "redis:7-alpine";
      restart = "unless-stopped";
      volumes = [
        "docmost_redis_data:/data"
      ];
      networks = [
        "internal"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "traefik.enable=false"
      ];
    };
    docmost = {
      image = "docmost/docmost:latest";
      restart = "unless-stopped";
      depends_on = [
        "docmost-db"
        "docmost-redis"
      ];
      env_file = [
        "/run/agenix/csb1-docmost-config-env"
      ];
      volumes = [
        "docmost_data:/app/data/storage"
      ];
      networks = [
        "internal"
        "traefik"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "traefik.enable=true"
        "traefik.http.routers.docmost.rule=Host(`docmost.barta.cm`)"
        "traefik.http.routers.docmost.tls.certresolver=default"
        "traefik.http.routers.docmost.tls=true"
        "traefik.http.services.docmost.loadbalancer.server.port=3000"
        "traefik.docker.network=csb1_traefik"
        "traefik.http.routers.docmost.middlewares=cloudflarewarp@file"
      ];
    };
    # --- Paperless-ngx Services Begin ---
    paperless-db = {
      image = "postgres:16-alpine";
      restart = "unless-stopped";
      env_file = [
        "/run/agenix/csb1-paperless-postgres-env"
      ];
      volumes = [
        "paperless_db_data:/var/lib/postgresql/data"
      ];
      networks = [
        "internal"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "traefik.enable=false"
      ];
    };
    paperless-redis = {
      image = "redis:7-alpine";
      restart = "unless-stopped";
      volumes = [
        "paperless_redis_data:/data"
      ];
      networks = [
        "internal"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "traefik.enable=false"
      ];
    };
    paperless-tika = {
      image = "apache/tika:latest"; # image no longer available here... ghcr.io/paperless-ngx/tika:latest
      restart = "unless-stopped";
      networks = [
        "internal"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "traefik.enable=false"
      ];
    };
    paperless-gotenberg = {
      image = "gotenberg/gotenberg:8";
      restart = "unless-stopped";
      command = [
        "gotenberg"
        "--chromium-disable-routes=true"
      ];
      networks = [
        "internal"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "traefik.enable=false"
      ];
    };
    paperless = {
      image = "ghcr.io/paperless-ngx/paperless-ngx:latest";
      restart = "unless-stopped";
      depends_on = [
        "paperless-db"
        "paperless-redis"
        "paperless-tika"
        "paperless-gotenberg"
      ];
      env_file = [
        "/run/agenix/csb1-paperless-config-env"
      ];
      volumes = [
        "paperless_data:/usr/src/paperless/data"
        "paperless_media:/usr/src/paperless/media"
        "paperless_consume:/usr/src/paperless/consume"
      ];
      environment = [
        "TZ=Europe/Vienna"
        "PAPERLESS_TIKA_ENABLED=1"
        "PAPERLESS_TIKA_ENDPOINT=http://paperless-tika:9998"
        "PAPERLESS_GOTENBERG_ENDPOINT=http://paperless-gotenberg:3000"
      ];
      networks = [
        "internal"
        "traefik"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "traefik.enable=true"
        "traefik.http.routers.paperless.rule=Host(`paperless.barta.cm`)"
        "traefik.http.routers.paperless.tls.certresolver=default"
        "traefik.http.routers.paperless.tls=true"
        "traefik.http.services.paperless.loadbalancer.server.port=8000"
        "traefik.docker.network=csb1_traefik"
        "traefik.http.routers.paperless.middlewares=cloudflarewarp@file"
      ];
    };
    # NIX-367 / HAUSV-495: Phase-0 PostgreSQL target. HAUSV deliberately has
    # no dependency on this service and receives no database configuration;
    # SQLite remains the live source of truth. The existing external
    # hausv-egress network only makes this service reachable for a future,
    # separately reviewed cutover without publishing port 5432 on the host.
    hausv-postgres = {
      image = "postgres:17-alpine";
      container_name = "hausv-postgres";
      restart = "unless-stopped";
      stop_grace_period = "1m";
      environment = [
        "POSTGRES_USER=postgres"
        "POSTGRES_DB=hausv"
        "POSTGRES_PASSWORD_FILE=/run/secrets/hausv-postgres-admin-password"
      ];
      volumes = [
        "hausv_postgres_data:/var/lib/postgresql/data"
        "./hausv-postgres/init-application-role.sh:/docker-entrypoint-initdb.d/10-application-role.sh:ro"
        "./hausv-postgres/init-backup-role.sh:/docker-entrypoint-initdb.d/20-backup-role.sh:ro"
        "./hausv-postgres/dump-as-backup-role.sh:/usr/local/bin/hausv-dump-as-backup-role:ro"
        {
          type = "bind";
          source = "/run/agenix/csb1-hausv-postgres-admin-password";
          target = "/run/secrets/hausv-postgres-admin-password";
          read_only = true;
          bind.create_host_path = false;
        }
        {
          type = "bind";
          source = "/run/agenix/csb1-hausv-postgres-app-password";
          target = "/run/secrets/hausv-postgres-app-password";
          read_only = true;
          bind.create_host_path = false;
        }
        {
          type = "bind";
          source = "/run/agenix/csb1-hausv-postgres-backup-password";
          target = "/run/secrets/hausv-postgres-backup-password";
          read_only = true;
          bind.create_host_path = false;
        }
      ];
      networks = [
        "hausv-egress"
      ];
      healthcheck = {
        test = [
          "CMD-SHELL"
          ''pg_isready -U postgres -d hausv && test "$(psql -U postgres -d hausv -Atqc "SELECT NOT rolsuper AND NOT rolbypassrls FROM pg_roles WHERE rolname='hausv_app'")" = t''
        ];
        interval = "30s";
        timeout = "5s";
        retries = 5;
        start_period = "20s";
      };
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=false"
      ];
    };
    docker-proxy-traefik = {
      image = "tecnativa/docker-socket-proxy";
      environment = [
        "CONTAINERS=1"
      ];
      volumes = [
        "/var/run/docker.sock:/var/run/docker.sock:ro"
      ];
      networks = [
        "docker-sock-traefik"
      ];
      restart = "always";
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "traefik.enable=false"
      ];
    };
    # NIX-448 / OPS-1077: official Traefik v3.7.20 index digest (fixes CVE-2026-137478
    # auth bypass and CVE-2026-147639 credential redaction). linux/amd64 leaf
    # sha256:cb035e329ea90292290e0199a062aa9bbc78e427356a63a0f8d31e40b058b3bb
    # was independently verified from the registry. Static config is only
    # --configFile; do not add CLI provider flags beside traefik.yml.
    # ACME state lives below ./traefik/ (gitignored, mutable LE cert state).
    # The dedicated HTTP-challenge store serves public DNS zones that are not
    # managed through the Cloudflare credentials used by the default resolver.
    traefik = {
      image = "traefik:v3.7.20@sha256:8301d6f60957a422f98918aacf2b01482abde3e74ead3719aabdb7c64045fe28";
      command = "--configFile=/etc/traefik/traefik.yml";
      restart = "always";
      depends_on = [
        "docker-proxy-traefik"
      ];
      ports = [
        "80:80"
        "443:443/tcp"
        "443:443/udp"
      ];
      # - "8883:8883" #todo: enable if mosquitto installed
      networks = {
        traefik = null;
        docker-sock-traefik = null;
        hausv-proxy = {
          ipv4_address = "10.253.254.2";
        };
      }
      // (
        if sharedFlow.active then
          {
            ${sharedFlow.network.composeKey}.ipv4_address = sharedFlow.network.addresses.traefik;
          }
        else
          { }
      );
      volumes = [
        "./traefik/static.yml:/etc/traefik/traefik.yml"
        "./traefik/dynamic.yml:/etc/traefik/dynamic/dynamic.yml"
        # Generated from the same age-backed environment consumed by
        # inspr-auth. Long-form bind semantics make a missing renderer output
        # fatal instead of letting Docker create an empty directory.
        (privateBind "/run/inspr-edge/dynamic.yml" "/etc/traefik/dynamic/inspr-edge.yml")
        "./traefik/acme.json:/etc/traefik/acme/acme.json:rw"
        "./traefik/acme-http.json:/etc/traefik/acme/acme-http.json:rw"
      ]
      ++ sharedFlowRouteVolumes;
      labels = [
        # OPS-338: checkout replaces these single-file binds with new inodes.
        # Renderer input labels are added in configuration.nix; mutable ACME
        # state must not trigger restarts.
        "ops.static-config-sha256=${builtins.hashFile "sha256" ./traefik/static.yml}"
        "ops.dynamic-config-sha256=${builtins.hashFile "sha256" ./traefik/dynamic.yml}"
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
      ];
      environment = [
        "TZ=Europe/Vienna"
      ];
      env_file = [
        "/run/agenix/traefik-variables"
      ];
    };
    # HostDash — static service dashboard for this host. Built by Nix from
    # markus-barta/hostdash and mounted read-only from /etc/hostdash.
    hostdash-auth = {
      image = "quay.io/oauth2-proxy/oauth2-proxy:v7.15.3";
      restart = "unless-stopped";
      env_file = [
        "/run/agenix/csb-hostdash-oauth2-proxy-env"
      ];
      command = [
        "--http-address=0.0.0.0:4180"
        "--provider=oidc"
        "--oidc-issuer-url=https://auth.inspr.at"
        # OPS-512: Sessions last until logout or 90 days, even for disabled accounts.
        # Renewal is off: forwardAuth does not deliver renewed cookies to the browser,
        # and concurrent requests race over one-time refresh tokens.
        "--scope=openid email profile"
        "--redirect-url=https://cs1.barta.cm/oauth2/callback"
        "--email-domain=barta.com"
        "--cookie-domain=.barta.cm"
        "--whitelist-domain=.barta.cm"
        "--cookie-secure=true"
        "--cookie-samesite=lax"
        "--cookie-expire=2160h" # 90 days; session lasts until explicit Logout
        "--reverse-proxy=true"
        "--trusted-proxy-ip=172.16.0.0/12"
        "--set-xauthrequest=true"
        "--pass-access-token=false"
        "--pass-authorization-header=false"
        "--skip-provider-button=true"
        "--upstream=static://202"
        "--silence-ping-logging=true"
      ];
      networks = [
        "traefik"
      ];
      labels = [
        "traefik.enable=true"
        "traefik.http.routers.hostdash-auth-csb1.rule=Host(`cs1.barta.cm`) && PathPrefix(`/oauth2`)"
        "traefik.http.routers.hostdash-auth-csb1.entrypoints=web-secure"
        "traefik.http.routers.hostdash-auth-csb1.tls=true"
        "traefik.http.routers.hostdash-auth-csb1.tls.certresolver=default"
        "traefik.http.routers.hostdash-auth-csb1.priority=250"
        "traefik.http.services.hostdash-auth-csb1.loadbalancer.server.port=4180"
        "traefik.docker.network=csb1_traefik"
        "com.centurylinklabs.watchtower.enable=false"
      ];
    };
    hostdash = {
      image = "nginx:alpine";
      restart = "unless-stopped";
      environment = [
        "TZ=Europe/Vienna"
      ];
      volumes = [
        "/etc/hostdash/csb1/share/hostdash-csb1:/usr/share/nginx/html:ro"
        # Outside the immutable app root; nginx aliases it at /status/.
        "/var/lib/hostdash-status:/srv/hostdash-status:ro"
        "/etc/hostdash-nginx.conf:/etc/nginx/conf.d/default.conf:ro"
      ];
      networks = [
        "traefik"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "traefik.enable=true"
        "traefik.http.routers.hostdash-csb1.rule=Host(`cs1.barta.cm`) && !(PathPrefix(`/api`) || PathPrefix(`/dashboard`))"
        "traefik.http.routers.hostdash-csb1.entrypoints=web-secure"
        "traefik.http.routers.hostdash-csb1.tls=true"
        "traefik.http.routers.hostdash-csb1.tls.certresolver=default"
        "traefik.http.routers.hostdash-csb1.priority=10"
        "traefik.http.routers.hostdash-csb1.middlewares=hostdash-auth-csb1@docker"
        "traefik.http.middlewares.hostdash-auth-csb1.forwardauth.address=http://hostdash-auth:4180/"
        "traefik.http.middlewares.hostdash-auth-csb1.forwardauth.trustForwardHeader=true"
        "traefik.http.middlewares.hostdash-auth-csb1.forwardauth.authResponseHeaders=X-Auth-Request-User,X-Auth-Request-Email"
        "traefik.http.services.hostdash-csb1.loadbalancer.server.port=80"
        "traefik.docker.network=csb1_traefik"
        "traefik.http.routers.hostdash-csb1-http.rule=Host(`cs1.barta.cm`)"
        "traefik.http.routers.hostdash-csb1-http.entrypoints=web"
        "traefik.http.routers.hostdash-csb1-http.middlewares=hostdash-csb1-https@docker"
        "traefik.http.middlewares.hostdash-csb1-https.redirectscheme.scheme=https"
        "traefik.http.middlewares.hostdash-csb1-https.redirectscheme.permanent=true"
        "traefik.http.routers.hostdash-csb1-ip.rule=Host(`152.53.64.166`) || Host(`100.64.0.4`)"
        "traefik.http.routers.hostdash-csb1-ip.entrypoints=web"
        "traefik.http.routers.hostdash-csb1-ip.priority=200"
        "traefik.http.routers.hostdash-csb1-ip.middlewares=hostdash-csb1-ip-canonical@docker"
        "traefik.http.routers.hostdash-csb1-ip.service=hostdash-csb1"
        "traefik.http.middlewares.hostdash-csb1-ip-canonical.redirectregex.regex=^http://[^/]+/(.*)"
        "traefik.http.middlewares.hostdash-csb1-ip-canonical.redirectregex.replacement=https://cs1.barta.cm/$\${1}"
        "traefik.http.middlewares.hostdash-csb1-ip-canonical.redirectregex.permanent=true"
        "com.centurylinklabs.watchtower.enable=true"
      ];
    };
    smtp = {
      image = "namshi/smtp";
      restart = "always";
      networks = [
        "traefik"
        "smtp"
      ];
      environment = [
        "TZ=Europe/Vienna"
        "SMARTHOST_ADDRESS=smtp.resend.com" # OPS-175: Resend, per-host key, sender domain barta.cm
        "SMARTHOST_PORT=587"
        "SMARTHOST_USER=resend"
        "SMARTHOST_ALIASES=*"
        "RELAY_NETWORKS=:172.0.0.0/8"
      ];
      env_file = [
        "/run/agenix/csb1-mailrelay-env" # SMARTHOST_PASSWORD=<Resend key>
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "traefik.enable=false"
      ];
    };
    restic-cron-hetzner = rec {
      build = "./restic-cron";
      restart = "unless-stopped";
      volumes = [
        "/etc/localtime:/etc/localtime:ro"
        "/var/lib/docker/volumes:/backup/var/lib/docker/volumes:ro"
        "/var/lib/csb1-docker:/backup/var/lib/csb1-docker:ro"
        "/home:/backup/home:ro"
        "/root:/backup/root:ro"
        "/etc:/backup/etc:ro"
        # OPS-1100: own key
        "/run/agenix/csb1-restic-ssh-key:/root/.ssh/id_rsa:ro"
        "./restic-cron/ssh_known_hosts:/root/.ssh/known_hosts:ro"
        "./restic-cron/hetzner/run_backup.sh:/usr/local/bin/run_backup.sh:ro"
        "./restic-cron/hetzner/run_check.sh:/usr/local/bin/run_check.sh:ro"
        "./restic-cron/hetzner/run_cleanup.sh:/usr/local/bin/run_cleanup.sh:ro"
        "./restic-cron/hetzner/start_cron.sh:/usr/local/bin/start_cron.sh:ro"
        "/var/lib/csb1-docker/pharos-backup-status:/pharos-backup-status"
      ];
      environment = {
        RESTIC_BACKUP_OPTIONS = "-r sftp:u387549-sub1@u387549.your-storagebox.de:/";
        # OPS-918: identity for key-rotation tooling and ad-hoc `restic` in the
        # container (same value; the backup script also passes -r).
        RESTIC_REPOSITORY = "sftp:u387549-sub1@u387549.your-storagebox.de:/";
        # OPS-175: Resend accepts From only on the verified barta.cm domain.
        MAIL_FROM = "fleet@barta.cm";
        MAIL_SUBJECT = "💾 Restic Backup netcup csb1 (hetzner)";
        CRON_BACKUP_EXPRESSION = "30 1 * * *";
        PHAROS_BACKUP_STATUS_FILE = "/pharos-backup-status/restic-cron-hetzner.json";
      };
      env_file = [
        "/run/agenix/csb1-restic-cron-hetzner-env"
      ];
      labels = [
        (import ../../../lib/restic-bind-label.nix ./. volumes)
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=false"
      ];
      networks = [
        "smtp"
      ];
    };
    # ============================================
    # Excalidraw - Self-hosted whiteboard
    # ============================================
    excalidraw = {
      image = "excalidraw/excalidraw:latest";
      restart = "unless-stopped";
      networks = [
        "traefik"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "traefik.enable=true"
        "traefik.http.routers.excalidraw.rule=Host(`draw.barta.cm`)"
        "traefik.http.routers.excalidraw.tls.certresolver=default"
        "traefik.http.routers.excalidraw.tls=true"
        "traefik.http.services.excalidraw.loadbalancer.server.port=80"
        "traefik.docker.network=csb1_traefik"
        "traefik.http.routers.excalidraw.middlewares=cloudflarewarp@file"
      ];
    };
    # ============================================
    # jobs-at - KI-Exposition des österreichischen Arbeitsmarkts
    # ============================================
    jobs-at = {
      image = "ghcr.io/markus-barta/jobs-at:latest";
      restart = "unless-stopped";
      networks = [
        "traefik"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "traefik.enable=true"
        "traefik.http.routers.jobs-at.rule=Host(`zukunftschance.ai.barta.cm`)"
        "traefik.http.routers.jobs-at.tls.certresolver=default"
        "traefik.http.routers.jobs-at.tls=true"
        "traefik.http.services.jobs-at.loadbalancer.server.port=80"
        "traefik.docker.network=csb1_traefik"
        "traefik.http.routers.jobs-at.middlewares=cloudflarewarp@file"
      ];
    };
    # ============================================
    # Stichfest (STICH-2): turns a picture into an embroidery file. Secrets, folders and the update
    # timer: ../stichfest.nix. From outside only stichfest-auth
    # reaches the app; it has no route of its own.
    # ============================================
    stichfest = {
      image = "ghcr.io/markus-barta/stichfest:live";
      container_name = "stichfest";
      restart = "unless-stopped";
      user = "10060:10060";
      read_only = true;
      cap_drop = [ "ALL" ];
      security_opt = [ "no-new-privileges:true" ];
      pids_limit = 256;
      mem_limit = "2g";
      cpus = "2";
      tmpfs = [ "/tmp:size=512m,mode=1777" ];
      environment = [
        "TZ=Europe/Vienna"
        "HOME=/tmp"
        "STICHFEST_BASE_URL=https://stichfest.barta.cm"
      ];
      env_file = [
        "/run/agenix/csb1-stichfest-env" # OPENROUTER_API_KEY
      ];
      volumes = [
        "/var/lib/csb1-docker/stichfest:/data"
      ];
      ports = [
        "127.0.0.1:8786:8080" # tests past the sign-in through ssh -L (RUNBOOK); never on another address
      ];
      networks = [ "stichfest" ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=false"
      ];
    };
    # Every request goes through this proxy. It sets X-Forwarded-Email for a signed-in person and drops
    # these headers from outside. Admission: the Zitadel project role stichfest:user AND the address list.
    # No --reverse-proxy: X-Forwarded-Uri must never decide which path is open.
    stichfest-auth = {
      image = "quay.io/oauth2-proxy/oauth2-proxy:v7.15.3";
      restart = "unless-stopped";
      env_file = [
        "/run/agenix/csb1-stichfest-auth-env"
      ];
      command = [
        "--http-address=0.0.0.0:4180"
        "--provider=oidc"
        "--oidc-issuer-url=https://auth.inspr.at"
        "--scope=openid email profile"
        "--code-challenge-method=S256"
        "--redirect-url=https://stichfest.barta.cm/oauth2/callback"
        "--authenticated-emails-file=/etc/stichfest-auth/emails"
        "--cookie-name=__Host-stichfest"
        "--cookie-secure=true"
        "--cookie-samesite=lax"
        "--cookie-expire=720h"
        "--upstream=http://stichfest:8080/"
        "--upstream-timeout=330s"
        "--pass-user-headers=true"
        "--skip-auth-strip-headers=true"
        "--pass-basic-auth=false"
        "--pass-access-token=false"
        "--pass-authorization-header=false"
        "--skip-provider-button=true"
        # Without sign-in: the health check, and the secret links for the embroidery shop. No segment
        # may start with a dot, so the open part cannot lead back to another path. The proxy splits this
        # option at commas: never write a range like {22,} here.
        "--skip-auth-route=GET=^/health$"
        "--skip-auth-route=GET=^/d/[A-Za-z0-9_-]{22}[A-Za-z0-9_-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*/?$"
        # The request log would keep the secret links.
        "--request-logging=false"
        "--silence-ping-logging=true"
      ];
      volumes = [
        "/var/lib/csb1-docker/stichfest-auth:/etc/stichfest-auth:ro"
      ];
      networks = [
        "traefik"
        "stichfest"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=true"
        "traefik.docker.network=csb1_traefik"
        "traefik.http.routers.stichfest.rule=Host(`stichfest.barta.cm`)"
        "traefik.http.routers.stichfest.entrypoints=web-secure"
        "traefik.http.routers.stichfest.tls=true"
        "traefik.http.routers.stichfest.tls.certresolver=default"
        "traefik.http.routers.stichfest.middlewares=stichfest-headers@docker"
        "traefik.http.middlewares.stichfest-headers.headers.stsSeconds=31536000"
        "traefik.http.middlewares.stichfest-headers.headers.customresponseheaders.X-Robots-Tag=noindex, nofollow"
        "traefik.http.middlewares.stichfest-headers.headers.referrerPolicy=no-referrer"
        "traefik.http.services.stichfest.loadbalancer.server.port=4180"
      ];
    };
    # ============================================
    # Workshop (NIX-615): a small tool for ONE person. Secrets, folders and the nightly copy: ../workshop.nix.
    # Two ways in, nothing else: workshop-auth after a sign-in, and the addresses listed below for two programs,
    # each with a bearer key of its own. Every other request without the proxy's key gets 401 from the app itself.
    # ============================================
    workshop = {
      # A fixed local name, in no registry. `workshop-version` moves it to a new version and starts this one container, no switch.
      image = "workshop:live";
      pull_policy = "never";
      container_name = "workshop";
      restart = "unless-stopped";
      user = "10061:10061";
      read_only = true;
      cap_drop = [ "ALL" ];
      security_opt = [ "no-new-privileges:true" ];
      pids_limit = 128;
      mem_limit = "256m";
      cpus = "1";
      tmpfs = [ "/tmp:size=16m,mode=1777" ];
      environment = [
        "TZ=Europe/Vienna"
        "SD_ONLINE=1"
        "SD_ONLINE_EDIT=1"
        "SD_PUBLIC_ORIGIN=https://sd.barta.cm"
        "SD_DIARY_DIR=/diary/live" # only together with SD_DIARY_OWNER, which is in the secret below
        # SPELD-629: with this key the program encrypts the OpenRouter key that is put in through its page. In a file, so that it is
        # neither in the environment nor beside the data that it protects.
        "SD_VAULT_KEY_FILE=/run/secrets/workshop-vault-key"
      ];
      env_file = [
        "/run/agenix/csb1-workshop-env" # the keys of the two ways in, the one admitted subject id (also as SD_DIARY_OWNER), a link
      ];
      volumes = [
        "/var/lib/csb1-docker/workshop/data:/data"
        "/var/lib/csb1-docker/workshop/backup:/backup"
        # Pictures that come in through the pages, as files beside the database: no copy of the data takes them along (SPELD-861).
        "/var/lib/csb1-docker/workshop/pictures:/pictures"
        # The folder above `live`, so that the program sees a new `live` without a restart (SPELD-583).
        "/var/lib/workshop-diary:/diary:ro"
        (privateBind "/run/agenix/csb1-workshop-vault-key" "/run/secrets/workshop-vault-key")
      ];
      healthcheck = {
        test = [
          "CMD"
          "node"
          "-e"
          "fetch('http://127.0.0.1:3080/healthz').then(async r=>{if(r.status!==200||await r.text()!=='ok')process.exit(1)}).catch(()=>process.exit(1))"
        ];
        interval = "30s";
        timeout = "5s";
        # Traefik opens the route only when this is healthy: ask often while it starts.
        start_period = "30s";
        start_interval = "2s";
      };
      networks = [
        "traefik" # for the addresses below only
        "workshop"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=true"
        "traefik.docker.network=csb1_traefik"
        "traefik.http.routers.workshop-api.rule=Host(`sd.barta.cm`) && ((Method(`GET`) && (Path(`/api/game/set`) || Path(`/api/game/level`) || Path(`/api/game/bestiary`))) || (Method(`POST`) && Path(`/api/game/nights`)))"
        "traefik.http.routers.workshop-api.entrypoints=web-secure"
        "traefik.http.routers.workshop-api.tls=true"
        "traefik.http.routers.workshop-api.tls.certresolver=default"
        "traefik.http.routers.workshop-api.priority=1000"
        "traefik.http.routers.workshop-api.service=workshop-api"
        "traefik.http.routers.workshop-api.middlewares=workshop-api-headers@docker,workshop-api-rate@docker,workshop-api-parallel@docker,workshop-api-size@docker"
        # The running game asks for its level once a second (live light), so 60 a minute would leave nothing for the rest.
        "traefik.http.middlewares.workshop-api-rate.ratelimit.average=120"
        "traefik.http.middlewares.workshop-api-rate.ratelimit.period=1m"
        "traefik.http.middlewares.workshop-api-rate.ratelimit.burst=60"
        "traefik.http.middlewares.workshop-api-size.buffering.maxRequestBodyBytes=8192"
        # SPELD-758: once a second while the game runs, so with a rate of its own; it cannot use up the one above.
        "traefik.http.routers.workshop-here.rule=Host(`sd.barta.cm`) && Method(`POST`) && Path(`/api/game/here`)"
        "traefik.http.routers.workshop-here.entrypoints=web-secure"
        "traefik.http.routers.workshop-here.tls=true"
        "traefik.http.routers.workshop-here.tls.certresolver=default"
        "traefik.http.routers.workshop-here.priority=1000"
        "traefik.http.routers.workshop-here.service=workshop-api"
        "traefik.http.routers.workshop-here.middlewares=workshop-api-headers@docker,workshop-here-rate@docker,workshop-api-parallel@docker,workshop-here-size@docker"
        "traefik.http.middlewares.workshop-here-rate.ratelimit.average=120"
        "traefik.http.middlewares.workshop-here-rate.ratelimit.period=1m"
        "traefik.http.middlewares.workshop-here-rate.ratelimit.burst=30"
        "traefik.http.middlewares.workshop-here-size.buffering.maxRequestBodyBytes=512"
        # The pictures of the signs: a few dozen at once when the game starts.
        "traefik.http.routers.workshop-signs.rule=Host(`sd.barta.cm`) && Method(`GET`) && (Path(`/api/game/signs`) || Path(`/api/game/signs/missing`) || PathRegexp(`^/api/game/sign/[0-9a-f]{16}([.]colour)?[.]png$`))"
        "traefik.http.routers.workshop-signs.entrypoints=web-secure"
        "traefik.http.routers.workshop-signs.tls=true"
        "traefik.http.routers.workshop-signs.tls.certresolver=default"
        "traefik.http.routers.workshop-signs.priority=1000"
        "traefik.http.routers.workshop-signs.service=workshop-api"
        "traefik.http.routers.workshop-signs.middlewares=workshop-api-headers@docker,workshop-signs-rate@docker,workshop-api-parallel@docker,workshop-api-size@docker"
        "traefik.http.middlewares.workshop-signs-rate.ratelimit.average=240"
        "traefik.http.middlewares.workshop-signs-rate.ratelimit.period=1m"
        "traefik.http.middlewares.workshop-signs-rate.ratelimit.burst=60"
        "traefik.http.routers.workshop-helpers.rule=Host(`sd.barta.cm`) && ((Method(`POST`) && (Path(`/api/helpers/status`) || Path(`/api/helpers/version`) || PathRegexp(`^/api/helpers/asks/[a-f0-9-]{36}$`))) || (Method(`GET`) && (Path(`/api/helpers/asks`) || Path(`/api/helpers/wishes`) || Path(`/api/helpers/here`))))"
        "traefik.http.routers.workshop-helpers.entrypoints=web-secure"
        "traefik.http.routers.workshop-helpers.tls=true"
        "traefik.http.routers.workshop-helpers.tls.certresolver=default"
        "traefik.http.routers.workshop-helpers.priority=1000"
        "traefik.http.routers.workshop-helpers.service=workshop-api"
        "traefik.http.routers.workshop-helpers.middlewares=workshop-api-headers@docker,workshop-helpers-rate@docker,workshop-api-parallel@docker,workshop-helpers-size@docker"
        "traefik.http.middlewares.workshop-helpers-rate.ratelimit.average=60"
        "traefik.http.middlewares.workshop-helpers-rate.ratelimit.period=1m"
        "traefik.http.middlewares.workshop-helpers-rate.ratelimit.burst=30"
        "traefik.http.middlewares.workshop-helpers-size.buffering.maxRequestBodyBytes=16384"
        # A helper reads and writes the surprises of one level; it always sends the whole sheet (SPELD-830).
        "traefik.http.routers.workshop-surprises.rule=Host(`sd.barta.cm`) && (Method(`GET`) || Method(`POST`)) && PathRegexp(`^/api/helpers/surprises/[A-Za-z0-9]{12}$`)"
        "traefik.http.routers.workshop-surprises.entrypoints=web-secure"
        "traefik.http.routers.workshop-surprises.tls=true"
        "traefik.http.routers.workshop-surprises.tls.certresolver=default"
        "traefik.http.routers.workshop-surprises.priority=1000"
        "traefik.http.routers.workshop-surprises.service=workshop-api"
        "traefik.http.routers.workshop-surprises.middlewares=workshop-api-headers@docker,workshop-helpers-rate@docker,workshop-api-parallel@docker,workshop-surprises-size@docker"
        "traefik.http.middlewares.workshop-surprises-size.buffering.maxRequestBodyBytes=65536"
        # The release page beside the game (SPELD-845): its content, a sign of life every 3 seconds, and the answers.
        "traefik.http.routers.workshop-release.rule=Host(`sd.barta.cm`) && ((Method(`POST`) && (Path(`/api/helpers/release`) || Path(`/api/helpers/live`) || PathRegexp(`^/api/helpers/answers/[A-Za-z0-9_-]{1,64}$`))) || (Method(`GET`) && (Path(`/api/helpers/answers`) || PathRegexp(`^/api/helpers/answers/picture/[A-Za-z0-9_-]{1,64}([.][a-z0-9]{2,5})?$`))))"
        "traefik.http.routers.workshop-release.entrypoints=web-secure"
        "traefik.http.routers.workshop-release.tls=true"
        "traefik.http.routers.workshop-release.tls.certresolver=default"
        "traefik.http.routers.workshop-release.priority=1000"
        "traefik.http.routers.workshop-release.service=workshop-api"
        "traefik.http.routers.workshop-release.middlewares=workshop-api-headers@docker,workshop-release-rate@docker,workshop-api-parallel@docker,workshop-surprises-size@docker"
        "traefik.http.middlewares.workshop-release-rate.ratelimit.average=120"
        "traefik.http.middlewares.workshop-release-rate.ratelimit.period=1m"
        "traefik.http.middlewares.workshop-release-rate.ratelimit.burst=60"
        # Pictures of the things for the level editor, and what it shows (SPELD-857).
        "traefik.http.routers.workshop-pictures.rule=Host(`sd.barta.cm`) && (Method(`GET`) || Method(`POST`)) && PathRegexp(`^/api/helpers/(pictures|show)(/[A-Za-z0-9_-]{1,64}([.][a-z0-9]{2,5})?){0,3}$`)"
        "traefik.http.routers.workshop-pictures.entrypoints=web-secure"
        "traefik.http.routers.workshop-pictures.tls=true"
        "traefik.http.routers.workshop-pictures.tls.certresolver=default"
        "traefik.http.routers.workshop-pictures.priority=1000"
        "traefik.http.routers.workshop-pictures.service=workshop-api"
        "traefik.http.routers.workshop-pictures.middlewares=workshop-api-headers@docker,workshop-release-rate@docker,workshop-api-parallel@docker,workshop-pictures-size@docker"
        "traefik.http.middlewares.workshop-pictures-size.buffering.maxRequestBodyBytes=4194304"
        "traefik.http.middlewares.workshop-api-parallel.inflightreq.amount=8"
        # An empty value takes the header off: nobody gets past the sign-in with these from outside.
        "traefik.http.middlewares.workshop-api-headers.headers.customrequestheaders.X-Workshop-Key="
        "traefik.http.middlewares.workshop-api-headers.headers.customrequestheaders.X-Workshop-User="
        "traefik.http.middlewares.workshop-api-headers.headers.stsSeconds=31536000"
        "traefik.http.services.workshop-api.loadbalancer.server.port=3080"
      ];
    };
    # Admission, three locks: the role workshop:user of the Zitadel project, the list of subject ids on the
    # host, and the app's own list. No open route, and no --reverse-proxy.
    workshop-auth = {
      image = "quay.io/oauth2-proxy/oauth2-proxy:v7.15.3";
      restart = "unless-stopped";
      read_only = true;
      cap_drop = [ "ALL" ];
      security_opt = [ "no-new-privileges:true" ];
      env_file = [
        "/run/agenix/csb1-workshop-auth-env"
      ];
      command = [
        "--alpha-config=/etc/workshop/auth.yaml"
        "--redirect-url=https://sd.barta.cm/oauth2/callback"
        "--authenticated-emails-file=/etc/workshop-people/subjects"
        "--cookie-name=__Host-workshop"
        "--cookie-secure=true"
        "--cookie-samesite=lax"
        "--cookie-expire=720h"
        "--skip-provider-button=true"
        "--request-logging=false"
        "--silence-ping-logging=true"
      ];
      volumes = [
        "/etc/workshop-auth.yaml:/etc/workshop/auth.yaml:ro"
        "/var/lib/csb1-docker/workshop-auth:/etc/workshop-people:ro"
      ];
      networks = [
        "traefik"
        "workshop"
      ];
      labels = [
        "ops.auth-config-sha256=${builtins.hashFile "sha256" ./workshop/auth.yaml}"
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=true"
        "traefik.docker.network=csb1_traefik"
        "traefik.http.routers.workshop.rule=Host(`sd.barta.cm`)"
        "traefik.http.routers.workshop.entrypoints=web-secure"
        "traefik.http.routers.workshop.tls=true"
        "traefik.http.routers.workshop.tls.certresolver=default"
        "traefik.http.routers.workshop.middlewares=workshop-headers@docker"
        "traefik.http.middlewares.workshop-headers.headers.stsSeconds=31536000"
        "traefik.http.middlewares.workshop-headers.headers.customresponseheaders.X-Robots-Tag=noindex, nofollow, noarchive"
        "traefik.http.middlewares.workshop-headers.headers.referrerPolicy=no-referrer"
        "traefik.http.services.workshop.loadbalancer.server.port=4180"
      ];
    };
    # ============================================
    # Classic PPM retired (NIX-584 / AEON-261). pm.barta.cm and
    # flow.inspr.at/paimos redirect to Aeon via ppm-aeon-redirect-routing.nix.
    # The named volume `ppm_data` is kept below so compose does not delete it.
    # ============================================
    # MinIO - Object storage (PPM attachments)
    # ============================================
    minio = {
      image = "minio/minio:RELEASE.2025-01-20T14-49-07Z";
      container_name = "minio";
      restart = "unless-stopped";
      command = "server /data --console-address \":9001\"";
      env_file = [
        "/run/agenix/csb1-minio-env"
      ];
      volumes = [
        "minio_data:/data"
      ];
      networks = [
        "traefik"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "traefik.enable=true"
        "traefik.http.routers.minio-console.rule=Host(`minio.barta.cm`)"
        "traefik.http.routers.minio-console.tls.certresolver=default"
        "traefik.http.routers.minio-console.tls=true"
        "traefik.http.services.minio-console.loadbalancer.server.port=9001"
        "traefik.docker.network=csb1_traefik"
        "traefik.http.routers.minio-console.middlewares=cloudflarewarp@file"
      ];
    };
    # Pharos dashboard (PHAROS-12/39) — INSPR-native FleetCom successor.
    # Public human routes are protected by Zitadel OIDC plus the Pharos operator
    # allowlist below; beacons use tailnet /report and PHAROS-8 machine auth.
    # FleetCom is decommissioned; Pharos is the live fleet dashboard.
    pharosd = {
      # PHAROS-345: Pharos 2, read-only: CVEs, updates and reachability. Pin the
      # verified release index containing the linux/amd64 image and provenance.
      # Rollback needs the pharos_data backup too: runbook, Pharos 2 cutover.
      image = "ghcr.io/inspr-at/pharos/pharosd:261222071525.0.0@sha256:7e6ef67f28969285efd40380b2382492677b5b61676f1d566423fd6092e82143";
      container_name = "pharosd";
      restart = "unless-stopped";
      init = true;
      user = "10001:992";
      read_only = true;
      cap_drop = [
        "ALL"
      ];
      security_opt = [
        "no-new-privileges:true"
      ];
      pids_limit = 128;
      mem_limit = "512m";
      cpus = "1.0";
      tmpfs = [
        "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777"
      ];
      healthcheck = {
        test = [
          "CMD"
          "/usr/local/bin/pharosd"
          "healthcheck"
        ];
        interval = "30s";
        timeout = "3s";
        start_period = "15s";
        retries = 3;
      };
      environment = [
        "PHAROS_ADDR=0.0.0.0:8080"
        "RUST_LOG=info"
        "PHAROS_DB=/data/pharos.json"
        # PHAROS-346: CVE and host data, one file delivered from private ops.
        # A directory mount, so a replaced file shows without a restart.
        "PHAROS_FLEET_DATA_FILE=/fleet-data/fleet.json"
        # PHAROS-343: reachability for hosts, bare TCP and ICMP only.
        "PHAROS_HOST_PROBES_PATH=/config/host-probes.json"
        # PHAROS-344: read-only CLI access. The token itself stays on mbp2607.
        "PHAROS_OPERATOR_TOKEN_HASH_FILE=/run/secrets/pharos-operator-token-hash"
        "PHAROS_REQUIRE_BEACON_TOKEN=1"
        # OPS-514: authenticate existing hosts against their durable store hash.
        # Registration must stay closed: it can overwrite an existing hash.
        "PHAROS_BEACON_TOKEN_MODE=local"
        "PHAROS_ALLOW_LOCAL_REGISTER=false"
        # PHAROS-358 / OPS-921: rotate a beacon token without a gap. Root stages
        # the next token's SHA-256 here; the first report with it promotes it.
        # A directory mount, so a staged file shows without a restart.
        "PHAROS_BEACON_TOKEN_ROTATION_FILE=/run/pharos-beacon-rotation/pending.json"
        # OIDC (PKCE) — public dashboard auth via Zitadel (PHAROS-4). Beacons hit
        # /report (auth-exempt) over the tailnet; humans use https://pharos.barta.cm.
        "PHAROS_OIDC_ISSUER=https://auth.inspr.at"
        "PHAROS_OIDC_CLIENT_ID=379451733002223624@pharos"
        "PHAROS_OIDC_REDIRECT_URI=${
          if sharedFlow.active then
            "${sharedFlow.browserUrls.pharos}/auth/callback"
          else
            "https://pharos.barta.cm/auth/callback"
        }"
        # Authorization identifiers are explicit and value-free, and this list
        # is the only way in. The first is derived only from an OIDC
        # email_verified=true claim; the second is the headless UX test account
        # (OPS-217).
        "PHAROS_ALLOWED_OPERATORS=verified-email-ref:e65b48cbfa4cd57b4ab89eb88eb758b77f8e66bcdd11bc3b86655f358fe12f27,operator-ref:f168f630edf0814cc053c2988d5dee045ee9856e824e5573b439d8d53e88bc25"
      ]
      # NIX-442 / PHAROS-257 — opt-in Flow host. Projection and guarded
      # Review/Start navigation only; no delivery or provider authority.
      ++ flowHostEnvironment
      ++ pharosPublicEnvironment;
      ports = [
        "127.0.0.1:8088:8080"
        "100.64.0.4:8088:8080"
      ];
      volumes = [
        "pharos_data:/data"
        "/var/lib/pharos-fleet:/fleet-data:ro"
        "/var/lib/pharos-beacon-rotation:/run/pharos-beacon-rotation:ro"
        "/etc/pharos/host-probes.json:/config/host-probes.json:ro"
        "/run/agenix/csb1-pharos-operator-token-hash:/run/secrets/pharos-operator-token-hash:ro"
      ]
      ++ flowHostVolumes;
      networks = flowNetwork sharedFlow.network.addresses.pharos;
      labels = [
        "com.centurylinklabs.watchtower.enable=false" # OPS-125: composeStack owns this service's image
        "com.centurylinklabs.watchtower.enable=true"
        "traefik.enable=true"
        "traefik.http.routers.pharos.rule=Host(`pharos.barta.cm`)"
        "traefik.http.routers.pharos.tls.certresolver=default"
        "traefik.http.routers.pharos.tls=true"
        "traefik.http.services.pharos.loadbalancer.server.port=8080"
        "traefik.docker.network=csb1_traefik"
        "traefik.http.routers.pharos.middlewares=cloudflarewarp@file"
      ];
    };
    # Pharos beacon (PHAROS-6) — reports csb1's status + nix freshness to pharosd
    # every 60s. Host network → reaches pharosd at the tailnet IP. Runs as mba
    # (uid 1000) to read the nixcfg checkout natively; git computes commits-behind.
    # (Interim container deploy; native musl Nix-module onboarding is PHAROS-6/7.)
    pharos-beacon = {
      image = "ghcr.io/inspr-at/pharos/pharosd:261222071525.0.0@sha256:7e6ef67f28969285efd40380b2382492677b5b61676f1d566423fd6092e82143";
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
        "/run/agenix/pharos-beacon-csb1-env"
      ];
      environment = [
        # Used only by the inherited image healthcheck; pharos-beacon uses
        # PHAROS_URL below for reports.
        "PHAROS_ADDR=0.0.0.0:8088"
        "PHAROS_URL=http://100.64.0.4:8088"
        "PHAROS_INTERVAL=60"
        "PHAROS_HOSTNAME=csb1"
        "PHAROS_PREFERENCES_FILE=/etc/pharos/host-preferences.json"
        "PHAROS_BACKUP_MODE=status-file"
        "PHAROS_BACKUP_STATUS_FILE=/pharos-backup-status/restic-cron-hetzner.json"
        "PHAROS_CURRENT_KERNEL_MODULES_DIR=/host/run/current-system/kernel-modules/lib/modules"
        "PHAROS_NIX_DEPLOYMENT_EVIDENCE_FILE=/host/pharos-deployment/evidence.json"
        "PHAROS_NIXCFG_REMOTE_URL=https://github.com/markus-barta/nixcfg.git"
        "PHAROS_NIXCFG_REMOTE_REF=refs/heads/main"
        "PHAROS_NIXPKGS_REMOTE_URL=https://github.com/NixOS/nixpkgs.git"
        "NIXCFG_DIR=/nixcfg"
        "GIT_CONFIG_COUNT=1"
        "GIT_CONFIG_KEY_0=safe.directory"
        "GIT_CONFIG_VALUE_0=/nixcfg"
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
        "/var/lib/csb1-docker/pharos-backup-status:/pharos-backup-status:ro"
      ];
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=false"
      ];
    };
    # ============================================
    # OPS-136 — adopted from legacy project `inspr-at`
    # (/home/mba/docker/inspr-at/docker-compose.yml) on the SAME volumes and
    # network. All images pinned at the digests observed live 2026-08-04 —
    # adoption day moves ZERO software versions. The zitadel upgrade (image is
    # from 2024-07-31, ~2 years behind) is its own deliberate ticket.
    # Volumes keep their inspr-at_/paimos_ prefixes via external+name below —
    # renaming them would strand the IdP database.
    # ============================================
    inspr-www = {
      # inspr.at edge: serves www + paimos/pharos/janus/v1/media and paimos.com. Its
      # routers carry ALL inspr.at web properties — downtime here takes the
      # whole family including the Pharos UI.
      image = "caddy:2-alpine@sha256:5f5c8640aae01df9654968d946d8f1a56c497f1dd5c5cda4cf95ab7c14d58648"; # OPS-136: pinned at adoption; floating policy is a later reviewed change
      container_name = "inspr-www";
      restart = "unless-stopped";
      networks = [
        "traefik"
      ];
      volumes = [
        # deploy.sh (INSPR-side) writes immutable builds under releases/ and
        # atomically flips releases/current; site/ is the frozen v1 archive.
        # Paths stay byte-identical to the legacy project on purpose.
        "/home/mba/docker/inspr-at/releases:/srv/releases:ro"
        "/home/mba/docker/inspr-at/media:/srv/media:ro"
        "/home/mba/docker/inspr-at/admin:/srv/admin:ro"
        "/home/mba/docker/inspr-at/site:/srv/v1:ro"
        "/home/mba/docker/inspr-at/Caddyfile:/etc/caddy/Caddyfile:ro"
        "inspr_at_caddy_data:/data"
        "inspr_at_caddy_config:/config"
      ];
      labels = [
        "traefik.enable=true"
        "traefik.docker.network=csb1_traefik"
        # One router per public hostname keeps certificate issuance isolated.
        "traefik.http.routers.inspr-www.rule=Host(`www.inspr.at`)"
        "traefik.http.routers.inspr-www.tls=true"
        "traefik.http.routers.inspr-www.tls.certresolver=default"
        "traefik.http.routers.inspr-www.middlewares=cloudflarewarp@file"
        "traefik.http.routers.inspr-www.service=inspr-sites"
        "traefik.http.routers.inspr-aithema.rule=Host(`aithema.inspr.at`)"
        "traefik.http.routers.inspr-aithema.tls=true"
        "traefik.http.routers.inspr-aithema.tls.certresolver=default"
        "traefik.http.routers.inspr-aithema.middlewares=cloudflarewarp@file"
        "traefik.http.routers.inspr-aithema.service=inspr-sites"
        "traefik.http.routers.inspr-paimos.rule=Host(`paimos.inspr.at`)"
        "traefik.http.routers.inspr-paimos.tls=true"
        "traefik.http.routers.inspr-paimos.tls.certresolver=default"
        "traefik.http.routers.inspr-paimos.middlewares=cloudflarewarp@file"
        "traefik.http.routers.inspr-paimos.service=inspr-sites"
        "traefik.http.routers.inspr-pharos.rule=Host(`pharos.inspr.at`)"
        "traefik.http.routers.inspr-pharos.tls=true"
        "traefik.http.routers.inspr-pharos.tls.certresolver=default"
        "traefik.http.routers.inspr-pharos.middlewares=cloudflarewarp@file"
        "traefik.http.routers.inspr-pharos.service=inspr-sites"
        "traefik.http.routers.inspr-janus.rule=Host(`janus.inspr.at`)"
        "traefik.http.routers.inspr-janus.tls=true"
        "traefik.http.routers.inspr-janus.tls.certresolver=default"
        "traefik.http.routers.inspr-janus.middlewares=cloudflarewarp@file"
        "traefik.http.routers.inspr-janus.service=inspr-sites"
        "traefik.http.routers.inspr-v1.rule=Host(`v1.inspr.at`)"
        "traefik.http.routers.inspr-v1.tls=true"
        "traefik.http.routers.inspr-v1.tls.certresolver=default"
        "traefik.http.routers.inspr-v1.middlewares=cloudflarewarp@file"
        "traefik.http.routers.inspr-v1.service=inspr-sites"
        # Cloudflare-proxied paimos.com shares this edge; preserve router/middleware names.
        "traefik.http.routers.paimos.rule=Host(`paimos.com`) || Host(`www.paimos.com`)"
        "traefik.http.routers.paimos.tls=true"
        "traefik.http.routers.paimos.tls.certresolver=default"
        "traefik.http.routers.paimos.service=inspr-sites"
        "traefik.http.routers.paimos.middlewares=paimos-www-redirect@docker,cloudflarewarp@file"
        "traefik.http.middlewares.paimos-www-redirect.redirectregex.regex=^https?://www\\.paimos\\.com/(.*)"
        "traefik.http.middlewares.paimos-www-redirect.redirectregex.replacement=https://paimos.com/$\${1}"
        "traefik.http.middlewares.paimos-www-redirect.redirectregex.permanent=true"
        # DNS-only hostname: direct requests must not use cloudflarewarp.
        "traefik.http.routers.inspr-media.rule=Host(`media.inspr.at`)"
        "traefik.http.routers.inspr-media.tls=true"
        "traefik.http.routers.inspr-media.tls.certresolver=default"
        "traefik.http.routers.inspr-media.middlewares=inspr-media-inflight@docker"
        "traefik.http.routers.inspr-media.service=inspr-sites"
        # Explicit remote-address ipStrategy: inFlightReq defaults to requestHost (one global bucket).
        "traefik.http.middlewares.inspr-media-inflight.inflightreq.amount=16"
        "traefik.http.middlewares.inspr-media-inflight.inflightreq.sourcecriterion.ipstrategy.depth=0"
        # Catch first-time plain-HTTP visits before HSTS can apply.
        "traefik.http.routers.inspr-sites-http.rule=Host(`inspr.at`) || Host(`www.inspr.at`) || Host(`aithema.inspr.at`) || Host(`paimos.inspr.at`) || Host(`pharos.inspr.at`) || Host(`janus.inspr.at`) || Host(`v1.inspr.at`) || Host(`media.inspr.at`) || Host(`paimos.com`) || Host(`www.paimos.com`)"
        "traefik.http.routers.inspr-sites-http.entrypoints=web"
        "traefik.http.routers.inspr-sites-http.middlewares=inspr-sites-https@docker"
        "traefik.http.routers.inspr-sites-http.service=inspr-sites"
        "traefik.http.middlewares.inspr-sites-https.redirectscheme.scheme=https"
        "traefik.http.middlewares.inspr-sites-https.redirectscheme.permanent=true"
        "traefik.http.middlewares.inspr-edge-hsts.headers.stsSeconds=31536000"
        "traefik.http.middlewares.inspr-edge-hsts.headers.stsIncludeSubdomains=true"
        "traefik.http.middlewares.inspr-edge-hsts.headers.stsPreload=true"
        # Apex stays routable for identity paths; www is canonical otherwise.
        "traefik.http.routers.inspr-apex.rule=Host(`inspr.at`)"
        "traefik.http.routers.inspr-apex.tls=true"
        "traefik.http.routers.inspr-apex.tls.certresolver=default"
        "traefik.http.routers.inspr-apex.middlewares=inspr-edge-hsts@docker,inspr-canonical-redirect@docker,cloudflarewarp@file"
        "traefik.http.routers.inspr-apex.service=inspr-sites"
        "traefik.http.middlewares.inspr-canonical-redirect.redirectregex.regex=^https?://inspr\\.at/(.*)"
        "traefik.http.middlewares.inspr-canonical-redirect.redirectregex.replacement=https://www.inspr.at/$\${1}"
        "traefik.http.middlewares.inspr-canonical-redirect.redirectregex.permanent=true"
        "traefik.http.services.inspr-sites.loadbalancer.server.port=80"
        "com.centurylinklabs.watchtower.enable=false" # OPS-136: composeStack owns this service now (was =true under watchtower)
      ];
    };
    inspr-auth = {
      # Go OIDC sessions for inspr.at/{enter,login,welcome,logout} and
      # paimos.com/admin (INSPR-576, inspr-site #82).
      # Source: inspr-at/inspr-site `auth/`, built and published by its
      # auth-image workflow (INSPR-253): BuildKit provenance + SPDX SBOM,
      # cosign-signed with the workflow OIDC identity, Trivy-gated since 0.2.0.
      # 4c0466b = isolated paimos.com/admin sign-in scope (inspr-site #82).
      # First rollback: restore 0.3.0 and remove the admin env_file below.
      #   ghcr.io/inspr-at/inspr-site/inspr-auth:0.3.0@sha256:568eccb310c58b12d64b329007ec483fcfed0b7688ad9b87b9cce80cdd74dfd0
      # 0.3.0 = edge-attested passwordless registration (INSPR-310/NIX-405).
      # Older rollback artifacts:
      #   ghcr.io/inspr-at/inspr-site/inspr-auth:0.2.0@sha256:d1fc446ff49f03617d574b775fc9435f035f24ad7b280b9024f1b6b53560838f
      # The earlier 2026-05-11 rescue build remains a last-resort target (same
      # manifest digest,
      # re-homed into this private package, cosign custody-signed):
      #   ghcr.io/inspr-at/inspr-site/inspr-auth:legacy-20260511@sha256:090c82cff2dd3c5efddfb73c445f22c34898d8e9653abd9cbb746ca26125d59f
      # The units pull this private package through composeStack.registryLogins
      # (NIX-384); the old public ghcr.io/inspr-at/inspr-auth package is being
      # deleted (INSPR-253).
      image = "ghcr.io/inspr-at/inspr-site/inspr-auth:sha-4c0466b59e23d3bc31670007899888e4129a79f7@sha256:1de76e53c2984ec1417f1415a45ff2f3451476c07c3ff92909a7ae380451a460";
      container_name = "inspr-auth";
      restart = "unless-stopped";
      networks = [
        "traefik"
      ];
      environment = {
        OIDC_ISSUER = "https://auth.inspr.at";
        BASE_URL = "https://inspr.at";
        LISTEN = ":8080";
        # INSPR-310 resolves this exact Docker-owned service name on every
        # request before accepting the plugin marker and edge token.
        ENTER_TRUSTED_PROXY_HOST = "traefik";
      };
      env_file = [
        # OIDC_CLIENT_ID, OIDC_CLIENT_SECRET, COOKIE_KEY, INSPR_AUTH_SA_PAT,
        # ZITADEL_API_PAT, ENTER_EDGE_TOKEN — see
        # secrets/csb1-inspr-auth-env.age. The last value is also loaded by
        # inspr-edge-config.service; there is one secret source, not two
        # independently rotatable copies.
        "/run/agenix/csb1-inspr-auth-env"
        # INSPR-576: ADMIN_BASE_URL, ADMIN_OIDC_CLIENT_ID,
        # ADMIN_OIDC_CLIENT_SECRET, ADMIN_COOKIE_KEY, ADMIN_ALLOWED_SUBJECTS.
        # Partly set ADMIN_* prevents startup; an empty allowlist denies all.
        # Only inspr-auth loads this file; the edge renderer keeps the first.
        "/run/agenix/csb1-inspr-auth-admin-env"
      ];
      labels = [
        "traefik.enable=true"
        "traefik.docker.network=csb1_traefik"
        # Priority 100 > inspr-www's default so these paths win on the apex.
        "traefik.http.routers.inspr-auth.rule=Host(`inspr.at`) && (PathPrefix(`/enter`) || PathPrefix(`/login`) || PathPrefix(`/welcome`) || PathPrefix(`/logout`))"
        "traefik.http.routers.inspr-auth.priority=100"
        "traefik.http.routers.inspr-auth.tls=true"
        "traefik.http.routers.inspr-auth.tls.certresolver=default"
        # Order is the security boundary: reject every non-Cloudflare source,
        # then derive the client identity, then overwrite (never trust) the
        # private app attestation header. HSTS remains last and orthogonal.
        "traefik.http.routers.inspr-auth.middlewares=inspr-auth-cloudflare-only@docker,cloudflarewarp@file,inspr-auth-edge-token@file,inspr-edge-hsts@docker"
        "traefik.http.middlewares.inspr-auth-cloudflare-only.ipallowlist.sourcerange=${cloudflareSourceRanges}"
        "traefik.http.services.inspr-auth.loadbalancer.server.port=8080"
        "com.centurylinklabs.watchtower.enable=false"
      ];
    };
    zitadel-postgres = {
      # 🔴 THE identity database. external+name volume below — a project-
      # prefixed volume here would start the IdP on an empty database.
      # OPS-136: pinned — never float a database engine.
      # OPS-619: 16.13 → 16.16 (2026-11-12 security release). Stays on Alpine 3.23,
      # so ICU (76.1) and musl (1.2.5) keep their versions and no index needs a
      # REINDEX for sort order. Alpine 3.25 (the 16-alpine tag) brings ICU 78.
      image = "postgres:16.16-alpine3.23@sha256:9cd3f3bf488bc5b8baa92709d87b7dfd903e6f479bddc87052ffc34adcedfa06";
      container_name = "zitadel-postgres";
      restart = "unless-stopped";
      stop_grace_period = "120s";
      networks = [
        "traefik"
      ];
      environment = {
        POSTGRES_USER = "zitadel";
        POSTGRES_DB = "zitadel";
      };
      env_file = [
        # POSTGRES_PASSWORD — init-only on an existing volume (recovery
        # material); see secrets/csb1-zitadel-postgres-env.age
        "/run/agenix/csb1-zitadel-postgres-env"
      ];
      volumes = [
        "zitadel_postgres_data:/var/lib/postgresql/data"
      ];
      healthcheck = {
        test = [
          "CMD"
          "pg_isready"
          "-U"
          "zitadel"
        ];
        interval = "10s";
        timeout = "5s";
        retries = 6;
      };
      labels = [
        "com.centurylinklabs.watchtower.enable=false"
        "traefik.enable=false"
      ];
    };
    zitadel = {
      # IdP at auth.inspr.at. OPS-618: v2.54.8 (stable@sha256:5fb493fd…, 2024)
      # → v4.20.4 (≥ 4.17.3: 4 critical account-takeover advisories). Direct
      # jump rehearsed on a copy of this DB (154 migrations, 0 failed); the
      # migrations run inside `start-from-init` below. v4 switches on web keys:
      # the JWKS is rebuilt (old v2 key no longer published). Rollback =
      # revert this line + restore the pre-switch pg_dump (OPS-618 plan).
      # OPS-1101: v4.20.4 → v4.22.1 (3 critical, 5 high advisories), rehearsed
      # on a copy of this DB with the way back.
      image = "ghcr.io/zitadel/zitadel:v4.22.1@sha256:51439038cac3dfeaf866581875ef38152538cc9068f66eed8066581f303cb228";
      container_name = "zitadel";
      restart = "unless-stopped";
      depends_on = {
        zitadel-postgres = {
          condition = "service_healthy";
        };
      };
      networks = [
        "traefik"
      ];
      # OPS-136: was `--masterkey <value>` via .env interpolation — the key
      # rode the container command line (visible in inspect/proc). Now read
      # from ZITADEL_MASTERKEY env (agenix). Flag verified on this exact
      # image (P0, 2026-08-04).
      command = [
        "start-from-init"
        "--masterkeyFromEnv"
        "--tlsMode"
        "external"
      ];
      environment = {
        ZITADEL_DATABASE_POSTGRES_HOST = "zitadel-postgres";
        ZITADEL_DATABASE_POSTGRES_PORT = "5432";
        ZITADEL_DATABASE_POSTGRES_DATABASE = "zitadel";
        ZITADEL_DATABASE_POSTGRES_USER_USERNAME = "zitadel";
        ZITADEL_DATABASE_POSTGRES_USER_SSL_MODE = "disable";
        ZITADEL_DATABASE_POSTGRES_ADMIN_USERNAME = "zitadel";
        ZITADEL_DATABASE_POSTGRES_ADMIN_SSL_MODE = "disable";
        # NOTE: changing ExternalDomain after first init requires reset.
        ZITADEL_EXTERNALDOMAIN = "auth.inspr.at";
        ZITADEL_EXTERNALPORT = "443";
        ZITADEL_EXTERNALSECURE = "true";
        # Traefik terminates TLS; zitadel listens HTTP on the docker net.
        ZITADEL_TLS_ENABLED = "false";
        ZITADEL_PORT = "8080";
        # First-instance bootstrap — inert on the existing database, kept
        # for empty-volume disaster recovery fidelity. Password via agenix.
        ZITADEL_FIRSTINSTANCE_ORG_HUMAN_USERNAME = "zitadel-admin";
        ZITADEL_FIRSTINSTANCE_ORG_HUMAN_FIRSTNAME = "Zitadel";
        ZITADEL_FIRSTINSTANCE_ORG_HUMAN_LASTNAME = "Admin";
        ZITADEL_FIRSTINSTANCE_ORG_HUMAN_EMAIL_ADDRESS = "admin@auth.inspr.at";
        ZITADEL_FIRSTINSTANCE_ORG_HUMAN_EMAIL_VERIFIED = "true";
        ZITADEL_FIRSTINSTANCE_ORG_HUMAN_PASSWORDCHANGEREQUIRED = "false";
        ZITADEL_FIRSTINSTANCE_ORG_NAME = "INSPR";
        ZITADEL_FIRSTINSTANCE_ORG_MACHINE_MACHINE_USERNAME = "bootstrap-sa";
        ZITADEL_FIRSTINSTANCE_ORG_MACHINE_MACHINE_NAME = "Bootstrap";
        ZITADEL_FIRSTINSTANCE_ORG_MACHINE_PAT_EXPIRATIONDATE = "2099-12-31T23:59:59Z";
        ZITADEL_FIRSTINSTANCE_PATPATH = "/machinekey/pat.txt";
      };
      env_file = [
        # ZITADEL_MASTERKEY, ZITADEL_DATABASE_POSTGRES_USER_PASSWORD,
        # ZITADEL_DATABASE_POSTGRES_ADMIN_PASSWORD,
        # ZITADEL_FIRSTINSTANCE_ORG_HUMAN_PASSWORD — csb1-zitadel-env.age
        "/run/agenix/csb1-zitadel-env"
      ];
      volumes = [
        # Bind (not named volume): host dir is chowned to UID 1000 so
        # zitadel's non-root user can write the bootstrap PAT (legacy fix).
        "/home/mba/docker/inspr-at/.machinekey:/machinekey"
      ];
      labels = [
        "traefik.enable=true"
        "traefik.docker.network=csb1_traefik"
        "traefik.http.routers.zitadel.rule=Host(`auth.inspr.at`)"
        "traefik.http.routers.zitadel.tls=true"
        "traefik.http.routers.zitadel.tls.certresolver=default"
        # DNS-only hostname: Traefik sets the client address itself (OPS-395).
        "traefik.http.routers.zitadel.middlewares=inspr-edge-hsts@docker"
        "traefik.http.routers.zitadel-http.rule=Host(`auth.inspr.at`)"
        "traefik.http.routers.zitadel-http.entrypoints=web"
        "traefik.http.routers.zitadel-http.middlewares=inspr-sites-https@docker"
        "traefik.http.routers.zitadel-http.service=zitadel"
        "traefik.http.services.zitadel.loadbalancer.server.port=8080"
        # zitadel speaks h2c on the backend for its gRPC services; without
        # this the console breaks while /oauth/v2/* still works.
        "traefik.http.services.zitadel.loadbalancer.server.scheme=h2c"
        "com.centurylinklabs.watchtower.enable=false"
      ];
    };
    # ============================================
    # OPS-136 — adopted from legacy project `paimos`
    # (/home/mba/docker/paimos/docker-compose.yml)
    # ============================================
    paimos-www = {
      # INSPR-572: idle with Traefik off; retain the container pending separate retirement.
      image = "caddy:2-alpine@sha256:5f5c8640aae01df9654968d946d8f1a56c497f1dd5c5cda4cf95ab7c14d58648"; # OPS-136: pinned at adoption; floating policy is a later reviewed change
      container_name = "paimos-www";
      restart = "unless-stopped";
      networks = [
        "traefik"
      ];
      volumes = [
        "/home/mba/docker/paimos/Caddyfile:/etc/caddy/Caddyfile:ro"
        "paimos_caddy_data:/data"
        "paimos_caddy_config:/config"
      ];
      labels = [
        "traefik.enable=false"
        "com.centurylinklabs.watchtower.enable=false" # OPS-136: composeStack owns this service now (was =true under watchtower)
      ];
    };
  };
  volumes = {
    pharos_data = { };
    aeon_db_data = { }; # AEON-12
    docmost_db_data = { };
    docmost_redis_data = { };
    docmost_data = { };
    paperless_db_data = { };
    paperless_redis_data = { };
    paperless_data = { };
    paperless_media = { };
    paperless_consume = { };
    hausv_postgres_data = { };
    # NIX-584: classic PPM data. Declared so compose never deletes it. No
    # running service mounts it.
    ppm_data = { };
    minio_data = { };
    # OPS-136 — volumes adopted from the legacy inspr-at/paimos projects.
    # 🔴 external + name is load-bearing: without it, project csb1 would
    # create fresh empty `csb1_*` volumes and the IdP would boot on a blank
    # database. Names must stay byte-identical to the legacy prefixes.
    inspr_at_caddy_data = {
      external = true;
      name = "inspr-at_caddy_data";
    };
    inspr_at_caddy_config = {
      external = true;
      name = "inspr-at_caddy_config";
    };
    zitadel_postgres_data = {
      external = true;
      name = "inspr-at_zitadel_postgres_data";
    };
    paimos_caddy_data = {
      external = true;
      name = "paimos_caddy_data";
    };
    paimos_caddy_config = {
      external = true;
      name = "paimos_caddy_config";
    };
  };
  networks = {
    internal = null;
    # AEON-12: database-only network; the app joins it plus traefik.
    aeon = {
      internal = true;
    };
    traefik = null;
    smtp = null;
    hausv-proxy = {
      internal = true;
      ipam = {
        config = [
          {
            subnet = "10.253.254.0/29";
          }
        ];
      };
    };
    hausv-egress = null;
    stichfest = null; # the app and its sign-in proxy only
    workshop = null; # the app and its sign-in proxy only
    docker-sock-traefik = {
      internal = true;
    };
  }
  // (
    if sharedFlow.active then
      {
        # Created and exact-checked by inspr-shared-flow-network.service before
        # Aithema or Compose starts. External ownership removes the creation race.
        ${sharedFlow.network.composeKey} = {
          external = true;
          name = sharedFlow.network.dockerName;
        };
      }
    else
      { }
  );
}

# ── comments from the retired yml that could not be auto-anchored ──
# [traefik]       # HostDash owns / on cs1.barta.cm; keep Traefik's API on /api and
# [traefik]       # /dashboard if the dashboard is enabled later.
# [pharosd]       # The beacon image inherits pharosd's loopback readiness probe. Publish
# [pharosd]       # the same listener locally so that role-specific health stays truthful.
# [pharosd]       # Tailnet bind kept for beacon ingestion (/report stays auth-exempt).
# [restic-cron-hetzner] # 1:30am (was on: CRON_BACKUP_EXPRESSION: "30 1 * * *")
