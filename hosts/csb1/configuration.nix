# csb1 - Cloud Server Barta 1 (Netcup VPS)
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
    host = "csb1";
    baseSpec = import ./docker/compose-spec.nix;
    exporter = inputs.hostdash.packages.${pkgs.stdenv.hostPlatform.system}.exporter or null;
    # NIX-612: csb1 is the single opt-in canary sender. Roll back by emptying the list.
    selected = [ "csb1" ];
  };
  hostdashCsb1 = inputs.hostdash.packages.${pkgs.stdenv.hostPlatform.system}.csb1;
  # NIX-442 — the one reviewed source of truth for the Pharos Flow host.
  # hosts/csb1/docker/compose-spec.nix imports the same file, so pharosd's
  # environment and this host's module wiring cannot disagree about whether
  # Flow is live. tests/T71 asserts that agreement.
  pharosFlowHost = import ./pharos-flow-host.nix;
  # NIX-501 — one deployment boundary and one value-free topology shared with
  # Compose. The controller flips sharedFlow.active only after the protected
  # Aithema inputs pass the activation preflight below.
  sharedFlow = import ./shared-flow.nix;
  # NIX-584: classic Paimos is retired. Keep pm.barta.cm and
  # flow.inspr.at/paimos redirecting to Aeon /from-classic (browser 302, API 410).
  legacyFlowFragment = lib.recursiveUpdate (import ./legacy-flow-routing.nix { }) (
    import ./ppm-aeon-redirect-routing.nix { }
  );
  legacyFlowFragmentFile = pkgs.writeText "csb1-legacy-flow-routing.json" (
    builtins.toJSON legacyFlowFragment
  );
  sharedFlowRenderer = pkgs.writeShellApplication {
    name = "render-csb1-shared-flow-config";
    runtimeInputs = [
      pkgs.coreutils
      pkgs.yq-go
    ];
    text = builtins.readFile ./scripts/render-shared-flow-config.sh;
  };
  # NIX-367 / HAUSV-495 / HAUSV-559: transactionally consistent logical dump.
  # Runs as hausv_backup (BYPASSRLS, not superuser) because FORCE ROW LEVEL
  # SECURITY makes pg_dump fail as hausv_app. Restic already walks
  # /var/lib/csb1-docker and picks up this atomically published directory
  # without any backup include/exclude change.
  hausvPostgresBackupSnapshot = pkgs.writeShellScript "hausv-postgres-backup-snapshot" ''
    set -eu
    umask 077

    container=hausv-postgres
    snapshot_dir=/var/lib/csb1-docker/hausv-postgres-backup-snapshot
    staging_dir=/var/lib/csb1-docker/.hausv-postgres-backup-snapshot.staging
    previous_dir=/var/lib/csb1-docker/.hausv-postgres-backup-snapshot.previous

    running="$(${pkgs.docker}/bin/docker inspect --format '{{.State.Running}}' "$container" 2>/dev/null || true)"
    health="$(${pkgs.docker}/bin/docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$container" 2>/dev/null || true)"
    if [ "$running" != true ] || [ "$health" != healthy ]; then
      echo "hausv-postgres is not healthy; keeping the previous recovery point" >&2
      exit 1
    fi

    ${pkgs.coreutils}/bin/rm -rf "$staging_dir"
    ${pkgs.coreutils}/bin/install -d -m 0700 "$staging_dir"
    if ! ${pkgs.docker}/bin/docker exec --user postgres "$container" \
      /usr/local/bin/hausv-dump-as-backup-role >"$staging_dir/hausv.dump"; then
      echo "hausv-postgres pg_dump failed; keeping the previous recovery point" >&2
      exit 1
    fi
    [ -s "$staging_dir/hausv.dump" ]
    ${pkgs.postgresql_17}/bin/pg_restore --list "$staging_dir/hausv.dump" >/dev/null
    ${pkgs.coreutils}/bin/date -u +%Y-%m-%dT%H:%M:%SZ >"$staging_dir/SNAPSHOT-CREATED-UTC"
    ${pkgs.coreutils}/bin/sync "$staging_dir"

    ${pkgs.coreutils}/bin/rm -rf "$previous_dir"
    if [ -e "$snapshot_dir" ]; then
      ${pkgs.coreutils}/bin/mv "$snapshot_dir" "$previous_dir"
    fi
    ${pkgs.coreutils}/bin/mv "$staging_dir" "$snapshot_dir"
    ${pkgs.coreutils}/bin/rm -rf "$previous_dir"
    echo "hausv-postgres recovery point published"
  '';
  # AEON-73: use the container-local postgres role so FORCE ROW LEVEL SECURITY
  # cannot omit tenant rows. No password file is read; the local socket uses
  # the image's existing local authentication. Match the container's PG 18
  # archive format when validating. Restic includes this directory at 01:30.
  aeonPostgresBackupSnapshot = pkgs.writeShellScript "aeon-postgres-backup-snapshot" ''
    set -eu
    umask 077

    container=aeon-db
    snapshot_dir=/var/lib/csb1-docker/aeon-postgres-backup-snapshot
    staging_dir=/var/lib/csb1-docker/.aeon-postgres-backup-snapshot.staging
    previous_dir=/var/lib/csb1-docker/.aeon-postgres-backup-snapshot.previous

    running="$(${pkgs.docker}/bin/docker inspect --format '{{.State.Running}}' "$container" 2>/dev/null || true)"
    health="$(${pkgs.docker}/bin/docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$container" 2>/dev/null || true)"
    if [ "$running" != true ] || [ "$health" != healthy ]; then
      echo "aeon-db is not healthy; keeping the previous recovery point" >&2
      exit 1
    fi

    ${pkgs.coreutils}/bin/rm -rf "$staging_dir"
    ${pkgs.coreutils}/bin/install -d -m 0700 "$staging_dir"
    # OPS-936: a killed `docker exec` leaves pg_dump running in the container with
    # its locks. So the container ends it, before the unit's own TimeoutStartSec,
    # and the session name lets aeonPostgresBackupCleanup find exactly this dump.
    if ! ${pkgs.docker}/bin/docker exec --user postgres \
      --env PGAPPNAME=aeon-postgres-backup-snapshot "$container" \
      timeout --kill-after=15 840 \
      pg_dump -U postgres -d aeon -Fc --lock-wait-timeout=60s >"$staging_dir/aeon.dump"; then
      echo "aeon-db pg_dump failed; keeping the previous recovery point" >&2
      exit 1
    fi
    [ -s "$staging_dir/aeon.dump" ]
    ${pkgs.postgresql_18}/bin/pg_restore --list "$staging_dir/aeon.dump" >/dev/null
    ${pkgs.coreutils}/bin/date -u +%Y-%m-%dT%H:%M:%SZ >"$staging_dir/SNAPSHOT-CREATED-UTC"
    ${pkgs.coreutils}/bin/sync "$staging_dir"

    ${pkgs.coreutils}/bin/rm -rf "$previous_dir"
    if [ -e "$snapshot_dir" ]; then
      ${pkgs.coreutils}/bin/mv "$snapshot_dir" "$previous_dir"
    fi
    ${pkgs.coreutils}/bin/mv "$staging_dir" "$snapshot_dir"
    ${pkgs.coreutils}/bin/rm -rf "$previous_dir"
    echo "aeon-postgres recovery point published"
  '';
  # OPS-936: after a stopped or failed run, end a dump session that outlived it.
  # The session name is set only by the script above, so no other session matches.
  aeonPostgresBackupCleanup = pkgs.writeShellScript "aeon-postgres-backup-cleanup" ''
    set -eu
    [ "$SERVICE_RESULT" != success ] || exit 0
    ended="$(${pkgs.docker}/bin/docker exec --user postgres aeon-db \
      timeout 20 psql -XAtq -v ON_ERROR_STOP=1 -U postgres -d aeon -c "
        SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity
        WHERE application_name = 'aeon-postgres-backup-snapshot'
          AND datname = 'aeon' AND usename = 'postgres'
          AND backend_type = 'client backend'")"
    echo "aeon-postgres leftover dump sessions ended: $ended"
  '';

  # OPS-1056: these three postgres:16 services use their image's local
  # bootstrap role. Resolve it inside the container, never in the store.
  # Docmost and Paperless have no Docker healthcheck, so probe the socket.
  postgres16Snapshot = name: container: {
    description = "Publish a consistent ${name} PostgreSQL recovery point";
    requires = [ "docker.service" ];
    after = [
      "docker.service"
      "compose-csb1.service"
    ];
    serviceConfig = {
      Type = "oneshot";
      TimeoutStartSec = "720";
      ExecStart = pkgs.writeShellScript "${name}-postgres-backup-snapshot" ''
        set -eu
        umask 077

        root=/var/lib/csb1-docker
        snapshot_dir=$root/${name}-postgres-backup-snapshot
        staging_dir=$root/.${name}-postgres-backup-snapshot.staging
        previous_dir=$root/.${name}-postgres-backup-snapshot.previous
        dump=$staging_dir/${name}.dump

        ${pkgs.coreutils}/bin/rm -rf "$staging_dir"
        ${pkgs.coreutils}/bin/install -d -m 0700 "$staging_dir"
        if ! ${pkgs.docker}/bin/docker exec --user postgres ${container} sh -eu -c '
          role="''${POSTGRES_USER:-postgres}"
          db="''${POSTGRES_DB:-$role}"
          pg_isready -q -U "$role" -d "$db"
          exec pg_dump -U "$role" -d "$db" -Fc
        ' >"$dump"; then
          echo "${container} unavailable or pg_dump failed; keeping the previous recovery point" >&2
          exit 1
        fi
        [ -s "$dump" ]
        ${pkgs.postgresql_16}/bin/pg_restore --list "$dump" >/dev/null
        ${pkgs.coreutils}/bin/date -u +%Y-%m-%dT%H:%M:%SZ >"$staging_dir/SNAPSHOT-CREATED-UTC"
        ${pkgs.coreutils}/bin/sync "$staging_dir"

        if [ -e "$snapshot_dir" ]; then
          ${pkgs.coreutils}/bin/rm -rf "$previous_dir"
          ${pkgs.coreutils}/bin/mv -T "$snapshot_dir" "$previous_dir"
        fi
        if ! ${pkgs.coreutils}/bin/mv -T "$staging_dir" "$snapshot_dir"; then
          if [ -e "$previous_dir" ]; then
            ${pkgs.coreutils}/bin/mv -T "$previous_dir" "$snapshot_dir"
          fi
          exit 1
        fi
        ${pkgs.coreutils}/bin/rm -rf "$previous_dir"
        echo "${name}-postgres recovery point published"
      '';
    };
  };

  postgres16Timer = name: time: {
    description = "Dump ${name} PostgreSQL before the daily restic backup";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* ${time}:00";
      Persistent = true;
      Unit = "${name}-postgres-backup-snapshot.service";
    };
  };
in
{
  imports = [
    ../../modules/kernel-pin.nix
    ../../modules/kernel-cve-guard.nix
    ../../modules/hostdash-status.nix # OPS-775 — same-origin board evidence
    ../../modules/shared/compose-stack # OPS-116 — containers reconciled at switch
    ../../modules/shared/pq-age-identity.nix # OPS-841 — post-quantum hybrid age identity (recovery host for the pilot)
    ./peer-watch.nix # OPS-107: watch csb0's poller so its silence is noticed
    ./tailnet-watch.nix # OPS-181: page when this host's tailnet view is persistently broken
    ./aeon-watch.nix # OPS-307: API 5xx rate plus public DB/authentication-path probes
    ./fleet-drift.nix # OPS-187: page when a fleet host's deployed nixcfg is persistently behind main (reads pharosd's store)
    ./fleet-backup-watch.nix # OPS-485: page when a fleet backup has not succeeded within its schedule (reads pharosd's store)
    ./hausnetz-cd-alert.nix # OPS-705: independent one-shot Telegram alarm, existing credential
    ./garage-bot-watch.nix # OPS-604: page when the garage Telegram bot (Node-RED on csb0) stops polling
    ./hausvogt-health-watch.nix # OPS-675: read-only public health witness for the new Hausvogt
    ./stichfest.nix # STICH-2: secrets, folders and update timer of stichfest.barta.cm
    ./workshop.nix # NIX-615: secrets, folders and nightly copy of sd.barta.cm
    ./docker-image-gc.nix # OPS-327: daily GC of unused release images + old build cache (never prune -a)
    ../../modules/shared/fleet-alerts/heartbeat.nix # OPS-107: let csb0 see this poller is alive
    ./hardware-configuration.nix
    ./disk-config.zfs.nix
    ./hausv-alerts.nix
    ./hausv-next.nix # NIX-368 / HAUSV-513: isolated tailnet fixture preview
    ../../modules/uzumaki # Consolidated module: fish, zellij, stasysmo
    ../../modules/pharos-flow-host # NIX-442 / PHAROS-257 — opt-in Flow host config
    # nixfleet-agent is now loaded via flake input (inputs.nixfleet.nixosModules.nixfleet-agent)

    # INSPR-73 (2026-05-04): system-side ssh-authorized — see the
    # inspr.ssh.authorized.users.mba block further down. force=true
    # because csb1 hokage-injects external operator keys we do not
    # want admitted on this private server. extraKeys carries:
    #   - one-off mba@miniserver24 (= mba@hsb1) ed25519 (Node-RED automation)
    #   - PPM CI deploy key (command-restricted to test-report uploads)
    #   - VID admin upload key (rrsync, no delete, restricted to admin/)
    inputs.inspr-modules.nixosModules.ssh-authorized
    ../../modules/shared/ssh-authorized-nixos.nix
    # NIX-447: published routing-edge module, active when shared Flow is active
    # (services.inspr.routingEdge below; existingTraefikVersion comes from
    # shared-flow.nix). NIX-448 pins the host Traefik image, 3.7.20 since OPS-1077,
    # run under allowUnpinnedTraefik until inspr-modules pins it (INSPR-593).
    # This is not the existing inspr-auth edge.
    inputs.inspr-modules.nixosModules.routing-edge
    # NIX-498: consume the published Aithema 0.7 workspace module, but keep
    # production activation with INSPR-386 until real runtime custody, IAM and
    # routing proof exist.
    inputs.inspr-modules.nixosModules.aithema-workspace
  ];

  # OPS-116 — the container stack, rendered from Nix into the closure.
  #
  # 🟡 reconcile = false while this host is prepared: the spec lands in /etc and
  # can be diffed against the running stack, but switch does NOT run
  # `compose up -d`. Flip to true only when the cutover is intended.
  #
  # 🔴 project must stay "csb1" — named volumes are prefixed with it.
  nixcfg.composeStack = {
    enable = true;
    project = "csb1";
    stackName = "csb1";
    # 🟢 CUT OVER 2026-08-01 (OPS-122).
    # 🟢 OPS-136 COMPLETE (2026-08-04): the former inspr-at/paimos legacy
    # projects (zitadel, zitadel-postgres, inspr-auth, inspr-www, paimos-www)
    # are adopted into this spec — all digest/ID-pinned, on their original
    # volumes via external+name. Cutover took 24 s of downtime; the
    # zero-change --dry-run gate passed before this flip. 🔴 The legacy tree
    # /home/mba/docker is STILL LIVE: the 2026-08-12 NIX-116 archive attempt
    # was reverted the same evening — five running containers bind-mount it
    # (zitadel .machinekey, inspr-www, paimos-www, amt-start, amtweb-preview).
    # Re-archive only after those mounts migrate (reopened NIX-116, OPS-144).
    reconcile = true;
    projectDirectory = "/home/mba/Code/nixcfg/hosts/csb1/docker";
    postRecreate = [
      "hostdash-auth"
      "hostdash"
    ];
    # OPS-1184: PAIMOS comes live with DEVOPS's own script (two dumps, barrier, memory check, exact migrations), without a
    # switch of this host. In its middle stands `container-version set aeon`; the image line in the spec is only the base.
    versions.aeon.handOver = true;
    # 🔴 removeOrphans stays FALSE on csb1, permanently-until-audited: project
    # csb1 also holds containers the closure does not declare (leftovers).
    # Profile-gated services are exempt from orphan handling (QA-2 verified),
    # but false is the only safe default here.
    #
    # OPS-125 completed 2026-08-01: every csb1 service carries the watchtower
    # enable=false label, so the composeStack autoUpdate timer below owns their
    # images. Watchtower itself was REMOVED 2026-08-02 (OPS-129 ⑥): its last
    # real job was Saturday-polling the foreign containers the closure does not
    # own (zitadel, inspr-*, paimos-www, amt-*) — those get adopted into this
    # spec via OPS-136. The enable=false labels STAY: inert without watchtower,
    # and dropping them would force-recreate every container for zero
    # behavioural change. Remove opportunistically per-service.
    autoUpdate.enable = true;
    # OPS-430: these images still trust a root that was withdrawn after they were built. Drop a name
    # once its image is newer; scripts/container-root-check.py in the ops repository looks into images.
    hostRootCertificates.services = [
      "excalidraw"
      "hostdash-auth"
      "inspr-auth"
      "inspr-www"
      "jobs-at"
      "minio"
      "paimos-www"
      "stichfest-auth"
      "workshop-auth"
    ];
    # OPS-297: MinIO withdrew its community images from Docker Hub and quay.io,
    # so `pull minio` is denied and aborted the whole weekly update (failing
    # since at least 2026-09-26, nothing updated). minio keeps running on the
    # local image. Weekly pull exclusion plus `up -d --pull never` ensures the
    # updater never pulls minio. If the local image is missing, the updater
    # fails; restore it with `docker load -i` from this exact backup on csb1:
    # /home/mba/image-backups/minio-RELEASE.2025-01-20T14-49-07Z-627b1a274e41.tar.gz
    autoUpdate.excludeFromPull = [ "minio" ];
    # NIX-384: inspr-auth comes from the PRIVATE inspr-site GHCR package, so the
    # root-run reconcile and update units log in to ghcr.io first (see the
    # module option). Guarded on the ciphertext like the secret above; until
    # the operator has created it the units behave exactly as before.
    registryLogins = lib.mkIf (builtins.pathExists "${secretsDir}/csb1-inspr-site-ghcr-pull.age") [
      {
        registry = "ghcr.io";
        username = "markus-barta";
        passwordFile = "/run/agenix/csb1-inspr-site-ghcr-pull";
      }
    ];
    # NIX-400: the renderer and Compose must rerun together on ciphertext or
    # renderer changes so Traefik and inspr-auth cannot retain different token
    # generations. The explicit dependency below upgrades this Wants/After to
    # Requires for csb1: a missing private fragment must block reconciliation.
    extraAfter = [ "inspr-edge-config.service" ];
    extraRestartTriggers = [
      hostdashCsb1
      ../../modules/files/hostdash-nginx.conf
      config.age.secrets.traefik-variables.file
      config.age.secrets.csb1-inspr-auth-env.file
      # INSPR-576: rerun Compose on admin credential rotation; Compose hashes
      # the resolved env_file contents and recreates inspr-auth as needed.
      config.age.secrets.csb1-inspr-auth-admin-env.file
      config.age.secrets.csb1-aeon-review-app-key.file
      config.age.secrets.csb1-aeon-review-webhook-secret.file
      ./scripts/render-inspr-edge-config.sh
      ./shared-flow.nix
      ./legacy-flow-routing.nix
      ./scripts/render-shared-flow-config.sh
    ]
    ++ lib.optionals sharedFlow.active [
      config.services.inspr.routingEdge.generatedFragmentFile
      legacyFlowFragmentFile
    ];
    # OPS-1039: a rotated relay key recreates the smtp container and nothing else.
    serviceRestartTriggers.smtp = [ config.age.secrets.csb1-mailrelay-env.file ];
    spec =
      let
        spec = hostdashPharos.spec;
      in
      spec
      // {
        services = spec.services // {
          traefik = spec.services.traefik // {
            # OPS-338: single-file binds retain old inodes after mv -f or a
            # RuntimeDirectory replacement. Mirror both renderers' restartTriggers
            # so Compose rebinds their outputs when the inputs change. Hash only
            # public ciphertext and source; derivation paths avoid IFD.
            labels =
              spec.services.traefik.labels
              ++ [
                "ops.inspr-edge-inputs-sha256=${
                  builtins.hashString "sha256" (
                    builtins.toJSON [
                      (builtins.hashFile "sha256" config.age.secrets.csb1-inspr-auth-env.file)
                      (builtins.hashFile "sha256" ./scripts/render-inspr-edge-config.sh)
                    ]
                  )
                }"
              ]
              ++ lib.optionals sharedFlow.active [
                "ops.shared-flow-inputs-sha256=${
                  builtins.hashString "sha256" (
                    builtins.toJSON [
                      (builtins.unsafeDiscardStringContext "${config.services.inspr.routingEdge.generatedFragmentFile}")
                      (builtins.unsafeDiscardStringContext "${legacyFlowFragmentFile}")
                      (builtins.hashFile "sha256" ./scripts/render-shared-flow-config.sh)
                    ]
                  )
                }"
              ];
          };
          # OPS-269 / OPS-846: remount rotated review credentials without restarting AEON on
          # unrelated switches. The label is resolved here because the ciphertexts come from the
          # private secrets input; same value as when compose-spec.nix hashed them itself.
          aeon = spec.services.aeon // {
            labels = map (
              l:
              if l == "ops269.review-credentials=@OPS846_REVIEW_CREDENTIALS_REV@" then
                import ./review-credentials-label.nix config.age.secrets.csb1-aeon-review-app-key.file
                  config.age.secrets.csb1-aeon-review-webhook-secret.file
              else if lib.hasInfix "@OPS846_" l then
                throw "csb1 compose label unresolved: ${l}"
              else
                l
            ) spec.services.aeon.labels;
          };
          # SPELD-629: the same for the file with the workshop's vault key. Compose doesn't look into a bind mount: without this the
          # container would keep the old key until its next start, and what it encrypts until then would be lost.
          workshop = spec.services.workshop // {
            labels = spec.services.workshop.labels ++ [
              "ops.workshop-vault-key-sha256=${builtins.hashFile "sha256" config.age.secrets.csb1-workshop-vault-key.file}"
            ];
          };
        };
      };
  };

  # The token never enters the Nix store, Docker labels, argv, or logs.
  # systemd reads the existing root-only agenix env file, and the renderer
  # writes only a mode-0400 runtime fragment consumed by Traefik's file
  # provider. inspr-auth consumes the same env_file in compose-spec.nix.
  systemd.services.inspr-edge-config = {
    description = "Render the private inspr-auth Traefik edge attestation";
    wantedBy = [ "multi-user.target" ];
    before = [ "compose-csb1.service" ];
    after = [ "agenix.service" ];
    restartTriggers = [
      config.age.secrets.csb1-inspr-auth-env.file
      ./scripts/render-inspr-edge-config.sh
    ];
    path = [ pkgs.coreutils ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      EnvironmentFile = config.age.secrets.csb1-inspr-auth-env.path;
      RuntimeDirectory = "inspr-edge";
      RuntimeDirectoryMode = "0700";
      RuntimeDirectoryPreserve = "restart";
      UMask = "0077";
      NoNewPrivileges = true;
      PrivateTmp = true;
      ProtectHome = true;
      ProtectSystem = "strict";
    };
    script = ''
      exec ${pkgs.bash}/bin/bash ${./scripts/render-inspr-edge-config.sh} \
        /run/inspr-edge/dynamic.yml
    '';
  };

  # A failed/missing renderer is a hard dependency, not an advisory Wants.
  # This merges with composeStack's docker.service requirement.
  # AEON-12: host-generated secrets for PAIMOS AEON (database passwords, session
  # key, messaging key, AEON-319 doctrine guard key, OPS-271 / AEON-455 phone push
  # VAPID key pair). Generated once on csb1 and never leave it (not in git, not in agenix);
  # 0444 files inside a 0700 root directory, so only the containers that bind-mount
  # them (non-root users) can read them.
  systemd.services.aeon-secrets = {
    description = "Generate PAIMOS AEON host secrets and install review App credentials";
    wantedBy = [ "multi-user.target" ];
    after = [ "agenix.service" ];
    restartTriggers = [
      config.age.secrets.csb1-aeon-review-app-key.file
      config.age.secrets.csb1-aeon-review-webhook-secret.file
    ];
    # Declared from this side so compose-csb1's own requires list (pinned by T58) stays unchanged.
    # The weekly updater also runs `up -d`, so it must not start the stack before these exist.
    requiredBy = [
      "compose-csb1.service"
      "compose-csb1-update.service"
    ];
    before = [
      "compose-csb1.service"
      "compose-csb1-update.service"
    ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    path = [
      pkgs.coreutils
      pkgs.openssl
    ];
    script = ''
      d=/var/lib/aeon-secrets
      install -d -m 0700 -o root -g root "$d"
      for f in db-superuser-password db-password session-key messaging-key doctrine-guard-key; do
        # A bind mount started before the file existed leaves an empty directory; rmdir only removes that.
        if [ -d "$d/$f" ]; then rmdir "$d/$f"; fi
        if [ ! -s "$d/$f" ]; then
          umask 0277
          # 20 random bytes as hex: always exactly 40 characters (Aeon requires at least 32).
          od -An -tx1 -N20 /dev/urandom | tr -d ' \n' > "$d/$f.tmp"
          if [ "$(wc -c < "$d/$f.tmp")" -ne 40 ]; then
            echo "aeon-secrets: generated $f has the wrong length" >&2
            exit 1
          fi
          chmod 0444 "$d/$f.tmp"
          mv "$d/$f.tmp" "$d/$f"
        fi
      done
      # OPS-271: phone push VAPID key pair (JSON, self-checked; format in the script).
      v="$d/phone-push-vapid.json"
      if [ -d "$v" ]; then rmdir "$v"; fi
      if [ ! -s "$v" ]; then
        ${pkgs.bash}/bin/bash ${./scripts/aeon-phone-push-vapid.sh} "$v"
      fi
      # OPS-269: physical owner-only files for USER 65532; refresh on every start.
      # Install into temporary files, then atomically replace each bind source.
      install -m 0400 -o 65532 -g 65532 "${config.age.secrets.csb1-aeon-review-app-key.path}" "$d/review-app-key.pem.tmp"
      install -m 0400 -o 65532 -g 65532 "${config.age.secrets.csb1-aeon-review-webhook-secret.path}" "$d/review-webhook-secret.tmp"
      if [ "$(LC_ALL=C tr -d '[:space:]' < "$d/review-webhook-secret.tmp" | wc -c)" -lt 32 ]; then
        echo "aeon-secrets: review webhook secret requires at least 32 non-whitespace bytes" >&2
        exit 1
      fi
      mv -fT "$d/review-app-key.pem.tmp" "$d/review-app-key.pem"
      mv -fT "$d/review-webhook-secret.tmp" "$d/review-webhook-secret"
    '';
  };

  systemd.services.compose-csb1 = {
    requires = [
      "inspr-edge-config.service"
    ]
    ++ lib.optionals sharedFlow.active [
      "aithema-workspace.service"
      "inspr-shared-flow-config.service"
      "inspr-shared-flow-network.service"
    ];
    after = [
      "inspr-edge-config.service"
    ]
    ++ lib.optionals sharedFlow.active [
      "aithema-workspace.service"
      "inspr-shared-flow-config.service"
      "inspr-shared-flow-network.service"
    ];
  };

  # NIX-501 — the production contract and upstreams exist now, but every
  # effect stays absent until the one shared selector is flipped. The module
  # compiler output is merged with legacy-flow-routing.nix by the runtime
  # renderer below; no route library is reimplemented here.
  services.inspr.routingEdge = lib.recursiveUpdate {
    enable = sharedFlow.active;
    package = inputs.inspr-modules.packages.x86_64-linux.routing-edge;
    deploymentMode = "external-file-provider";
    # OPS-1077: csb1 runs Traefik 3.7.20 (CVE-2026-137478, CVE-2026-147639) while the
    # routing-edge compiler still pins 3.7.13. Same 3.7 file-provider syntax; T75 proves
    # providers, plugin and redirects on the real 3.7.20 image. Operator claim until
    # inspr-modules pins 3.7.20; then set this back to false.
    allowUnpinnedTraefik = true;
    entrypoint.name = "web-secure";
    external = {
      certificateResolver = "public-http";
      resourceNamespace = "inspr-routing-edge";
      providerFile = "traefik/dynamic/inspr-routing-edge.yml";
    };
  } (lib.optionalAttrs sharedFlow.active sharedFlow.routingEdgeActivation);

  # NIX-501 — Aithema is native so its protected config remains a systemd
  # credential outside the store. The explicit inactive branch preserves the
  # old zero-effect evaluation; sharedFlow.active remains the deployment gate.
  services.inspr.aithemaWorkspace = lib.mkMerge [
    {
      package = inputs.inspr-modules.packages.x86_64-linux.aithema-workspace;
      stateDirectory = "aithema-workspace";
    }
    (lib.mkIf sharedFlow.active {
      enable = true;
      configFile = sharedFlow.aithema.configFile;
      # NIX-504: consumed by the coordinated inspr-modules v0.15.1 pin.
      speech = sharedFlow.aithema.speech;
    })
    (lib.mkIf (!sharedFlow.active) {
      enable = false;
      configFile = null;
    })
  ];

  # NIX-574: the package must enforce restricted project membership before the
  # separately managed operator map can admit a scoped human reviewer.
  assertions = lib.optionals (sharedFlow.active && config.services.inspr.aithemaWorkspace.enable) [
    {
      assertion =
        config.services.inspr.aithemaWorkspace.package.passthru.supportsRestrictedProjects or false;
      message = "services.inspr.aithemaWorkspace requires a package with restricted-project enforcement.";
    }
  ];

  # Validate only the topology and protection contract, never render or log
  # the operator-owned JSON. A missing or mismatched file
  # blocks the switch before any route, network, or app environment can be
  # reconciled.
  system.activationScripts.sharedFlowRuntimeConfig = lib.mkIf sharedFlow.active {
    deps = [ "agenix" ];
    text = ''
      runtime_config=${lib.escapeShellArg sharedFlow.aithema.configFile}
      expected_listen_host=${lib.escapeShellArg sharedFlow.network.addresses.host}
      expected_listen_port=${toString sharedFlow.ports.aithema}
      expected_data_dir=${lib.escapeShellArg sharedFlow.aithema.dataDirectory}
      expected_public_origin=${lib.escapeShellArg sharedFlow.publicOrigin}
      expected_public_base_path=${lib.escapeShellArg sharedFlow.basePaths.aithema}
      stat_bin=${pkgs.coreutils}/bin/stat
      jq_bin=${pkgs.jq}/bin/jq

      # AITHEMA-RUNTIME-CONFIG-PREFLIGHT-BEGIN
      shared_flow_check_protected_file() (
        protected_path="$1"
        protected_label="$2"
        expected_metadata="$3"
        if [ ! -f "$protected_path" ] || [ -L "$protected_path" ]; then
          echo "shared Flow activation blocked: $protected_label is missing or not a regular file" >&2
          return 1
        fi
        if [ "$("$stat_bin" -c '%u:%g:%a' "$protected_path")" != "$expected_metadata" ]; then
          echo "shared Flow activation blocked: $protected_label must be root:root mode 0400" >&2
          return 1
        fi
      )

      shared_flow_check_runtime_config() (
        "$jq_bin" -e \
        --arg listen_host "$expected_listen_host" \
        --argjson listen_port "$expected_listen_port" \
        --arg data_dir "$expected_data_dir" \
        --arg public_origin "$expected_public_origin" \
        --arg public_base_path "$expected_public_base_path" \
        'type == "object"
         and .mode == "production"
         and .listenHost == $listen_host
         and .listenPort == $listen_port
         and .dataDir == $data_dir
         and .publicOrigin == $public_origin
         and .publicBasePath == $public_base_path
         and (.identity | type == "object" and .kind == "jwt-jwks")
         and (.identity.browser_login | type == "object" and (.client_id | type == "string" and length > 0))
         and (.identity.memberships | type == "array" and length > 0)
         and (.providers | type == "object")
         and all(.providers[]; type != "object" or .kind != "paimos-harness")' \
        "$runtime_config" >/dev/null
      )
      # AITHEMA-RUNTIME-CONFIG-PREFLIGHT-END

      shared_flow_check_protected_file \
        "$runtime_config" "protected Aithema runtime config" "0:0:400" || exit 1
      if ! shared_flow_check_runtime_config; then
        echo "shared Flow activation blocked: protected Aithema runtime config does not match the reviewed topology, identity, and provider prerequisites" >&2
        exit 1
      fi
    '';
  };

  # The private bridge exists before Aithema binds its gateway address and is
  # declared external to Compose so the stack cannot race network creation.
  # Existing topology is checked exactly; this unit never replaces a network.
  systemd.services.inspr-shared-flow-network = lib.mkIf sharedFlow.active {
    description = "Ensure the private csb1 shared Flow bridge";
    requires = [ "docker.service" ];
    after = [ "docker.service" ];
    before = [
      "aithema-workspace.service"
      "compose-csb1.service"
    ];
    wantedBy = [ "multi-user.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    script = ''
      docker=${config.virtualisation.docker.package}/bin/docker
      network=${lib.escapeShellArg sharedFlow.network.dockerName}
      expected=${lib.escapeShellArg "bridge|true|${sharedFlow.network.subnet}|${sharedFlow.network.gateway}|${sharedFlow.network.bridgeInterface}"}
      if "$docker" network ls --filter "name=^$network$" --format '{{.Name}}' | ${pkgs.gnugrep}/bin/grep -Fxq "$network"; then
        actual="$($docker network inspect --format '{{.Driver}}|{{.Internal}}|{{(index .IPAM.Config 0).Subnet}}|{{(index .IPAM.Config 0).Gateway}}|{{index .Options "com.docker.network.bridge.name"}}' "$network")"
        if [ "$actual" != "$expected" ]; then
          echo "shared Flow network blocked: existing network does not match the reviewed private topology" >&2
          exit 1
        fi
      else
        "$docker" network create \
          --driver bridge \
          --internal \
          --subnet ${lib.escapeShellArg sharedFlow.network.subnet} \
          --gateway ${lib.escapeShellArg sharedFlow.network.gateway} \
          --opt com.docker.network.bridge.name=${lib.escapeShellArg sharedFlow.network.bridgeInterface} \
          "$network" >/dev/null
      fi
    '';
  };

  systemd.services.aithema-workspace = lib.mkIf sharedFlow.active {
    requires = [ "inspr-shared-flow-network.service" ];
    after = [ "inspr-shared-flow-network.service" ];
    restartTriggers = [ config.age.secrets.csb1-aithema-workspace-config.file ];
  };

  # Traefik consumes one collision-checked fragment containing both the shared
  # compiler output and the existing legacy compatibility routes.
  systemd.services.inspr-shared-flow-config = lib.mkIf sharedFlow.active {
    description = "Render the csb1 shared and legacy Flow routing fragment";
    before = [ "compose-csb1.service" ];
    wantedBy = [ "multi-user.target" ];
    restartTriggers = [
      config.services.inspr.routingEdge.generatedFragmentFile
      legacyFlowFragmentFile
      ./scripts/render-shared-flow-config.sh
    ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      RuntimeDirectory = "inspr-shared-flow";
      RuntimeDirectoryMode = "0755";
      RuntimeDirectoryPreserve = "restart";
      UMask = "0022";
      NoNewPrivileges = true;
      PrivateTmp = true;
      ProtectHome = true;
      ProtectSystem = "strict";
    };
    script = ''
      exec ${lib.getExe sharedFlowRenderer} \
        /run/inspr-shared-flow/dynamic.yml \
        ${config.services.inspr.routingEdge.generatedFragmentFile} \
        ${legacyFlowFragmentFile} \
        inspr-routing-edge
    '';
  };

  # ============================================================================
  # UZUMAKI MODULE CONFIGURATION
  # ============================================================================
  uzumaki = {
    enable = true;
    role = "server";
    ncps.enable = false; # Cloud server: Never sees hsb0
  };

  # NIX-584: the classic Paimos v1 external-stage adapter (PHAROS-206) is
  # unwired. It only spoke classic Paimos and was never activated. The generic
  # module remains in-tree for a future Aeon adapter.

  # ==========================================================================
  # NIX-442 — Pharos Flow host (PHAROS-257)
  # ==========================================================================
  # Lands INERT: `activate = false` and `bindings = [ ]` until a reviewed
  # project/host/operator tuple and a dedicated Flow API-key file exist.
  # Nothing below carries a credential value. Live configuration is a
  # separate operator step; this wiring is not an authenticated four-app stream.
  #
  # 🔴 pharosd panics at startup on an incomplete Flow config, so the
  # compose-side env var is gated by the SAME switch — see
  # hosts/csb1/pharos-flow-host.nix.
  inspr.pharosFlowHost = {
    enable = true;
    activate = pharosFlowHost.active;
    inherit (pharosFlowHost)
      paimosOrigin
      hostId
      instanceLabel
      configFile
      apiKeyFile
      ;
    paimosPublicUrl = if sharedFlow.active then sharedFlow.browserUrls.paimos else null;
    # pharosd runs as 10001:992; Flow requires the parent directory, config
    # file and API key to be owned by that uid with no group/other bits.
    containerUid = 10001;
    # 🔴 No live binding. A first Paimos project is bound only after the
    # operator records real project_id / host allowlist / operator_refs.
    bindings = [ ];
  };

  # ============================================================================
  # BOOTLOADER CONFIGURATION
  # ============================================================================
  fleet.kernelPin.enable = true; # OPS-617: NoisyTCP fix, csb1 rollout.
  fleet.kernelCveGuard.enable = true; # OPS-617: guard the pinned kernel.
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
  # initrd unit. The explicit ordering preserves the cloud-host boot contract
  # without opting back into the deprecated scripted stage 1.
  boot.initrd.network.enable = true;
  boot.initrd.systemd.services.csb1-zpool-import-after-network = {
    description = "Import csb1 ZFS pools after initrd networking";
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
  # 🚨 STATIC IP CONFIG - Prevents lockout during deploy (incident 2025-12-05)
  # Root cause: NetworkManager had no connection profile after generation switch
  # Fix: Declarative static IP that NixOS manages, NM ignores
  networking = {
    hostName = "csb1";
    hostId = "dabfdc02"; # Required for ZFS
    networkmanager.enable = true;

    # Static IP for Netcup VPS
    interfaces.ens3 = {
      useDHCP = false;
      ipv4.addresses = [
        {
          address = "152.53.64.166";
          prefixLength = 24;
        }
      ];
    };

    defaultGateway = "152.53.64.1";
    nameservers = [
      "8.8.8.8"
      "8.8.4.4"
    ];

    # Machine clients retain their origin-only HTTPS URLs and certificate SNI,
    # but reach the local Traefik address once the shared Flow stack is active.
    hosts = lib.mkIf sharedFlow.active {
      ${sharedFlow.network.addresses.traefik} = [
        "pharos.barta.cm"
      ];
    };

    # Tell NetworkManager NOT to manage ens3 (we configure it statically)
    networkmanager.unmanaged = [ "ens3" ];

    # NIX-354: NM force-enables wpa_supplicant for its default wifi backend —
    # on this wifi-less VPS the daemon does nothing, and its dynamically
    # allocated group had squatted gid 993, colliding with the statically
    # declared Janus custody group (retired in OPS-907; the static-id gate caught
    # it on its first run, 2026-08-12). Dropping wireless removes service and group
    # declaratively; NM keeps managing nothing, as before.
    wireless.enable = lib.mkForce false;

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
      # Aithema binds only the private bridge gateway. The host firewall admits
      # its native listener solely from Traefik's fixed address; all other
      # bridge peers and every public interface retain the default denial.
      extraCommands = lib.mkIf sharedFlow.active ''
        iptables -w -D nixos-fw \
          -i ${sharedFlow.network.bridgeInterface} \
          -s ${sharedFlow.network.addresses.traefik}/32 \
          -d ${sharedFlow.network.addresses.host}/32 \
          -p tcp --dport ${toString sharedFlow.ports.aithema} \
          -j ACCEPT 2>/dev/null || true
        iptables -w -I nixos-fw 1 \
          -i ${sharedFlow.network.bridgeInterface} \
          -s ${sharedFlow.network.addresses.traefik}/32 \
          -d ${sharedFlow.network.addresses.host}/32 \
          -p tcp --dport ${toString sharedFlow.ports.aithema} \
          -j ACCEPT
      '';
      extraStopCommands = lib.mkIf sharedFlow.active ''
        iptables -w -D nixos-fw \
          -i ${sharedFlow.network.bridgeInterface} \
          -s ${sharedFlow.network.addresses.traefik}/32 \
          -d ${sharedFlow.network.addresses.host}/32 \
          -p tcp --dport ${toString sharedFlow.ports.aithema} \
          -j ACCEPT 2>/dev/null || true
      '';
    };
  };

  # Tailscale VPN client (connects to headscale on csb0)
  services.tailscale = {
    enable = true;
    useRoutingFeatures = "client"; # Client mode only
    # See csb0: tailscaled replaces the nameserver list rather than adding to it,
    # leaving no fallback if it is not answering. csb1 runs the NIX-332 HAUSV
    # alert poller, which needs api.telegram.org to deliver anything (OPS-109).
    # extraUpFlags only applies at `tailscale up`; live hosts also need
    # `sudo tailscale set --accept-dns=false`.
    extraUpFlags = [ "--accept-dns=false" ];
  };

  # ============================================================================
  # DOCKER COMPOSE SETUP - Declarative directory structure
  # ============================================================================
  # Separation of concerns:
  # - hosts/csb1/docker/ (this repo) = the compose stack, rendered into /etc
  # - /var/lib/csb1-docker/ = runtime directory (mutable state)
  # - /run/agenix/ = decrypted secrets (ephemeral)
  # - /home/mba/docker = 🔴 STILL LIVE legacy tree — the 2026-08-12 NIX-116
  #   archive attempt was reverted: five running containers bind-mount it
  #   (zitadel .machinekey, inspr-www, paimos-www, amt-start, amtweb-preview).
  #   Blocked on OPS-144 + mount migration; see reopened NIX-116.

  systemd.tmpfiles.rules =
    let
      dockerRoot = "/var/lib/csb1-docker";
      composeRoot = "/home/mba/Code/nixcfg/hosts/csb1/docker";
    in
    [
      # Create runtime directory structure
      "d ${dockerRoot} 0755 mba users -"
      "d ${dockerRoot}/traefik 0755 mba users -"
      # PHAROS-346: the fleet data file, written by mba, read-only in pharosd.
      "d /var/lib/pharos-fleet 0755 mba users -"
      # PHAROS-358 / OPS-921: staged beacon token hashes (hashes only, never a
      # token), written by root, read-only in pharosd. Empty between rotations.
      "d /var/lib/pharos-beacon-rotation 0755 root root -"
      # Aeon uses gcr.io/distroless/static:nonroot (UID/GID 65532).
      "d ${dockerRoot}/aeon-files 0750 65532 65532 -"
      "d ${dockerRoot}/aeon-postgres-backup-snapshot 0700 root root -"
      "d ${dockerRoot}/docmost-postgres-backup-snapshot 0700 root root -"
      "d ${dockerRoot}/paperless-postgres-backup-snapshot 0700 root root -"
      "d ${dockerRoot}/zitadel-postgres-backup-snapshot 0700 root root -"
      "d ${dockerRoot}/hausv-org 0750 65532 65532 -"
      # OPS-343: WEG page content (copy deploys; nginx in jhw22-wp reads it read-only).
      "d ${dockerRoot}/jhw22-wp 0755 mba users -"
      "d ${dockerRoot}/jhw22-wp/releases 0755 mba users -"
      # OPS-1152: single private pages (copy deploys; nginx in barta-pages reads them read-only).
      "d ${dockerRoot}/barta-pages 0755 mba users -"
      "d ${dockerRoot}/hausv-org-backup-snapshot 0700 root root -"
      "d ${dockerRoot}/hausv-postgres-backup-snapshot 0700 root root -"

      # Create mutable files (Docker writes to these)
      "f ${dockerRoot}/traefik/acme.json 0600 root root -"
      # Compose still mounts Traefik state relative to the checked-out stack.
      # Pre-create both bind sources so Docker can never replace a missing
      # source with a directory during an automated stack recreation.
      "f ${composeRoot}/traefik/acme.json 0600 root root -"
      "f ${composeRoot}/traefik/acme-http.json 0600 root root -"
      # Retained for private product deploys, the final snapshot and image GC.
      "f /run/lock/compose-hausv.lock 0660 root users -"
      # Coordination lock for the AEON switch kit and other sessions changing
      # this host's nixcfg-managed release state. /run/lock is empty after boot.
      "f /run/lock/aeon-nixcfg.lock 0660 root users -"
      # /home/mba/docker is still live — NIX-116 archive reverted (see above).
      # INSPR-572: OPS writes as mba via rsync; film files are write-once per
      # films/<ep>/v<n>/ version. Only films/manifest.json is replaced in place;
      # rsync's temp file plus rename inside media/ is fine.
      # deploy.sh never touches media/. Write inside it, never replace or rename
      # the directory: the read-only inspr-www bind mount keeps the old inode.
      # inspr-site's Caddyfile serves media.inspr.at from /srv/media once its
      # INSPR-572 release deploys; until then Caddy answers 404.
      # Deliberately included in nightly restic: immutable files deduplicate;
      # no media exclude.
      "d /home/mba/docker/inspr-at/media 0755 mba users -"
      # INSPR-576: VID uploads here; inspr-www mounts it read-only at /srv/admin.
      "d /home/mba/docker/inspr-at/admin 0755 mba users -"
    ];

  # csb1-hostdash lived here — SUPERSEDED by composeStack postRecreate
  # (OPS-116/122): hostdash-auth → hostdash; Traefik follows container events.

  services.hostdash.status = {
    enable = true;
    pharosExporter = hostdashPharos.exporter;
    host = "csb1";
    units = [
      "aeon-watch.timer"
    ]
    ++ lib.optional sharedFlow.active "aithema-workspace.service"
    ++ [
      "hausv-alerts.timer"
      "compose-csb1-update.timer"
      "aeon-postgres-backup-snapshot.timer"
      "docmost-postgres-backup-snapshot.timer"
      "paperless-postgres-backup-snapshot.timer"
      "zitadel-postgres-backup-snapshot.timer"
      "hausv-postgres-backup-snapshot.timer"
      "fleet-peer-watch.timer"
      "tailnet-watch.timer"
      "fleet-drift.timer"
      "fleet-heartbeat.socket"
      "docker.service"
      "sshd.service"
    ];
    httpProbes = {
      pharosd = "http://127.0.0.1:8088/healthz";
    };
  };

  # OPS-1056: allow 12 minutes per dump in separate 15-minute slots before AEON.
  systemd.services.docmost-postgres-backup-snapshot = postgres16Snapshot "docmost" "csb1-docmost-db-1";
  systemd.services.paperless-postgres-backup-snapshot = postgres16Snapshot "paperless" "csb1-paperless-db-1";
  systemd.services.zitadel-postgres-backup-snapshot = postgres16Snapshot "zitadel" "zitadel-postgres";
  systemd.timers.docmost-postgres-backup-snapshot = postgres16Timer "docmost" "00:05";
  systemd.timers.paperless-postgres-backup-snapshot = postgres16Timer "paperless" "00:20";
  systemd.timers.zitadel-postgres-backup-snapshot = postgres16Timer "zitadel" "00:35";

  # HAUSV-918 / OPS-675: hausv-backup-snapshot's script, unit and 01:20
  # timer are retired. Keep both data directories and their tmpfiles rules;
  # Restic retains the final snapshot and the stopped application's data.

  # PostgreSQL is not yet an application dependency. Its logical dump runs
  # before the unchanged SQLite/blob snapshot and the unchanged Restic job.
  systemd.services.hausv-postgres-backup-snapshot = {
    description = "Publish a consistent HAUSV PostgreSQL recovery point";
    requires = [ "docker.service" ];
    after = [
      "docker.service"
      "compose-csb1.service"
    ];
    serviceConfig = {
      Type = "oneshot";
      ExecStart = hausvPostgresBackupSnapshot;
      TimeoutStartSec = "180";
    };
  };

  systemd.timers.hausv-postgres-backup-snapshot = {
    description = "Dump HAUSV PostgreSQL before the daily restic backup";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 01:10:00";
      Persistent = true;
      Unit = "hausv-postgres-backup-snapshot.service";
    };
  };

  # AEON-73: the ~778 MB dump now exceeds 3 minutes. Started at 00:50, it is over by
  # 01:08:30 even if the timer fires a minute late and all five stop phases time out:
  # before HAUSV's 01:10 dump and Restic's 01:30 backup.
  systemd.services.aeon-postgres-backup-snapshot = {
    description = "Publish a consistent Aeon PostgreSQL recovery point";
    requires = [ "docker.service" ];
    after = [
      "docker.service"
      "compose-csb1.service"
    ];
    serviceConfig = {
      Type = "oneshot";
      ExecStart = aeonPostgresBackupSnapshot;
      ExecStopPost = aeonPostgresBackupCleanup;
      TimeoutStartSec = "900";
      TimeoutStopSec = "30";
    };
  };

  systemd.timers.aeon-postgres-backup-snapshot = {
    description = "Dump Aeon PostgreSQL before the daily restic backup";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 00:50:00";
      Persistent = true;
      Unit = "aeon-postgres-backup-snapshot.service";
    };
  };

  environment.etc = {
    "hostdash/csb1".source = hostdashCsb1;
    # PHAROS-343: pharosd refuses a symlink, so mode makes this a real root-owned
    # file. It reads the registry once at start.
    "pharos/host-probes.json" = {
      source = ./docker/pharos/host-probes.json;
      mode = "0444";
    };
  };

  users.groups = {
    pharos-container.gid = 992;
  };
  users.users = {
    pharos-container = {
      uid = 10001;
      group = "pharos-container";
      isSystemUser = true;
    };
  };

  # ============================================================================
  # MOSQUITTO MQTT BROKER PERMISSIONS
  # ============================================================================
  users.groups.mosquitto = {
    gid = 1883;
  };

  # The mosquittoPermissions activation script lived here — removed in
  # NIX-116: it only chowned /home/mba/docker/mosquitto, a directory that no
  # longer exists in the (still live) legacy tree; csb1 runs no mosquitto —
  # the brokers live on csb0 and hsb1.

  # ============================================================================
  # PPM CI DEPLOY — restricted script for test report uploads
  # ============================================================================
  # GitHub Actions sends: tar czf - reports/ | ssh -p 2222 mba@... ppm-deploy-reports
  # The command= restriction in authorized_keys ensures this key can ONLY run this script.
  environment.etc."ppm-deploy-reports.sh" = {
    mode = "0755";
    text = ''
      #!/bin/sh
      set -eu
      docker exec ppm mkdir -p /app/data/test-reports
      TMPDIR=$(mktemp -d)
      tar xzf - -C "$TMPDIR"
      docker cp "$TMPDIR/." ppm:/app/data/test-reports/
      rm -rf "$TMPDIR"
      echo "ok: reports deployed"
    '';
  };

  # /etc/paimos-deploy.sh was removed in NIX-359. Classic PPM is retired
  # (NIX-584 / AEON-261). See docs/PPM-RUNBOOK.md for its history.

  # ============================================================================
  # HOKAGE MODULE CONFIGURATION
  # ============================================================================
  hokage = {
    catppuccin.enable = false; # Use Tokyo Night theme instead
    hostName = "csb1";
    userLogin = "mba";
    userNameLong = "Markus Barta";
    userNameShort = "Markus";
    userEmail = "markus@barta.com";
    role = "server-remote";
    useInternalInfrastructure = false;
    useSecrets = true;
    useSharedKey = false;
    zfs.enable = true;
    zfs.hostId = "dabfdc02";
    programs.git.enableUrlRewriting = false;
    # Point nixbit to Markus' repository (not pbek's default)
    programs.nixbit.repository = "https://github.com/markus-barta/nixcfg.git";
    # NOTE: starship & atuin are configured via common.nix (DRY pattern)
  };

  # ============================================================================
  # 🚨 SSH KEY SECURITY - CRITICAL FIX FROM hsb8/hsb1 INCIDENTS
  # ============================================================================
  # The external hokage server-cloud module auto-injects external SSH keys
  # (omega@yubikey, omega@rsa, etc). We use lib.mkForce to REPLACE these
  # with ONLY authorized keys.
  #
  # Security Policy: csb1 allows mba (Markus) SSH keys only.
  #
  # See: docs/SSH-KEY-SECURITY.md
  # ============================================================================
  users.users.mba = {
    extraGroups = [ "mosquitto" ];

    # Fix: Remove evaluation warning by forcing null on initialHashedPassword
    initialHashedPassword = lib.mkForce null;

    # 🚨 EMERGENCY RECOVERY PASSWORD — Netcup VNC console login if SSH fails.
    # Per-host (NIX-198, 2026-06-28): mirrors the LIVE /etc/shadow value so
    # config == reality and a reinstall reproduces it. Plaintext in 1Password
    # vault "Familie Barta", entry "csb1 - system login". (Supersedes the
    # INSPR-87 "converge to the shared $6$" plan — see note below.)
    hashedPasswordFile = config.age.secrets.csb1-recovery-password.path;

    # NOTE: openssh.authorizedKeys.keys removed in INSPR-73 — the system-side
    # render is now declarative via inspr.ssh.authorized.users.mba below.
    # The 2 command-restricted keys (PPM CI, VID admin upload) live in
    # extraKeys and are preserved verbatim with their command="..." prefix.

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
  # force = true here because csb1 (server-home / hokage profile) injects
  # external operator keys we do NOT want admitted on this private server.
  # mkForce-wrap drops them. (Defence-in-depth: matches the lib.mkForce
  # posture the previous manual declaration used.)
  #
  # extraKeys carries 3 csb1-specific entries:
  #   - mba@miniserver24 (= mba@hsb1) ed25519 — Node-RED automation
  #   - PPM CI deploy key (command-restricted to test-report uploads only)
  #   - VID admin upload key (rrsync, no delete, restricted to admin/)
  # The two command="..." keys are CRITICAL — the prefix is what enforces
  # the principle-of-least-authority. They are preserved verbatim here.
  #
  # NOTE (NIX-198, 2026-06-28): csb1 is now PER-HOST — the hash declared above
  # mirrors the live /etc/shadow value (config == reality, 1Password entry
  # "csb1 - system login"). This SUPERSEDES the INSPR-87 "option α" plan to
  # converge csb1 onto the shared $6$, which never took effect: under
  # mutableUsers=true a passwd-set live password is preserved across
  # `nixos-rebuild switch`, so the shared hash never activated. SSH key-auth
  # (RSA + the ed25519s admitted here) is unaffected — no lockout risk.
  inspr.ssh.authorized = {
    enable = true;
    users.mba = {
      trust = config._inspr.trustPresets.personalHosts;
      force = true;
      extraKeys = [
        # hsb1 (miniserver24): Node-RED container SSH automation
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAhUleyXsqtdA4LC17BshpLAw0X1vMLNKp+lOLpf2bw1 mba@miniserver24"
        # PPM CI deploy key — command-restricted to test report uploads only
        "command=\"/etc/ppm-deploy-reports.sh\",no-port-forwarding,no-agent-forwarding,no-pty ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIN2B8Ya6hnF5nxhZ7uBtN/YfChRRHIjsv+GIa01XdiI1 ppm-ci-deploy"
        # INSPR-576: nixpkgs rrsync includes Python and an absolute rsync path.
        # No deletions, shell, PTY, forwarding or user rc via this upload key.
        "command=\"${pkgs.rrsync}/bin/rrsync -no-del /home/mba/docker/inspr-at/admin\",restrict ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJn7weE26GvDJ5RmNV2WgWpmNddlvQrywDxurwialSdU vid-admin-upload"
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

  # This rationale applies only while emergency login is off.
  # SSH password auth: DELIBERATE, not temporary (INSPR-80, decided 2026-08-18).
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
  # Enabled on the second host of the rollout, after hsb1.
  nixcfg.emergencyLogin = {
    enable = true;
    tailnetAddress = "100.64.0.4";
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

  # ============================================================================
  # THEMING - Managed via theme-hm.nix
  # ============================================================================
  # Starship, Zellij, and Eza colors are auto-applied by:
  #   modules/uzumaki/common.nix → modules/shared/theme-hm.nix
  #
  # Theme: Blue (cloud server identity)
  # See: modules/shared/theme-palettes.nix for color definitions
  #
  # Note: Zellij, fish functions, and stasysmo come from modules/uzumaki

  # ============================================================================
  # NIXFLEET AGENT - Disabled (decommissioned, replaced by FleetCom DSC26-52)
  # ============================================================================
  # age.secrets.nixfleet-token.file = ../../secrets/nixfleet-token.age;

  # Traefik Cloudflare API token (for DNS-01 ACME challenge).
  # NIX-353: 0400 — read client-side by the root-run compose units only.
  # NIX-116: default path — the old custom path was only a compatibility
  # symlink into the legacy tree; the spec's env_file has read
  # /run/agenix/traefik-variables since OPS-121. (Valid regardless of the
  # legacy tree's fate — the NIX-116 archive itself was reverted.)
  # OPS-841 (PQC pilot): host-local ML-KEM-768 + X25519 age identity. csb1 is the
  # recovery host: hybrid-only files for other servers also name csb1's recipient, so
  # csb1 can re-wrap them if their host is lost. Not the Macs' files (OPS-905): their
  # spare key is only in 1Password.
  services.pqAgeIdentity.enable = true;

  age.secrets.traefik-variables = {
    file = secretPath "traefik-variables.age";
    path = "/run/agenix/traefik-variables";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # Emergency recovery password verifier for users.users.mba.hashedPasswordFile.
  # Root-owned by design: the consumer is the `users` activation script running
  # as root, not a user-level service, so mba has no reason to read its own
  # verifier. Ordering is safe — agenixInstall precedes users in the activation
  # script (verified per host: csb0 60/411, csb1 60/951).
  age.secrets.csb1-recovery-password = {
    file = secretPath "csb1-recovery-password.age";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # OPS-269: aeon-secrets copies these out of the rotating agenix symlink tree.
  age.secrets.csb1-aeon-review-app-key = {
    file = secretPath "csb1-aeon-review-app-key.age";
    path = "/run/agenix/csb1-aeon-review-app-key";
    owner = "root";
    group = "root";
    mode = "0400";
  };
  age.secrets.csb1-aeon-review-webhook-secret = {
    file = secretPath "csb1-aeon-review-webhook-secret.age";
    path = "/run/agenix/csb1-aeon-review-webhook-secret";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # NIX-501: the protected direct-API workspace config is installed on every
  # boot/switch. Keep the regular file outside /run/agenix: that directory is
  # a rotating generation symlink, so symlink=false beneath it would be lost
  # when agenix advances its generation. No contents enter Nix evaluation.
  age.secrets.csb1-aithema-workspace-config = lib.mkIf sharedFlow.active {
    file = secretPath "csb1-aithema-workspace-config.age";
    path = sharedFlow.aithema.configFile;
    owner = "root";
    group = "root";
    mode = "0400";
    symlink = false;
  };

  # PHAROS-344: pharosd runs as 10001:992 and reads this once at start.
  age.secrets.csb1-pharos-operator-token-hash = {
    file = secretPath "csb1-pharos-operator-token-hash.age";
    path = "/run/agenix/csb1-pharos-operator-token-hash";
    owner = "root";
    group = "pharos-container";
    mode = "0440";
  };

  # Pharos beacon per-host token. Docker Compose reads it as an env_file.
  age.secrets.pharos-beacon-csb1-env = {
    file = secretPath "pharos-beacon-csb1-env.age";
    path = "/run/agenix/pharos-beacon-csb1-env";
    owner = "mba";
    group = "users";
    mode = "0400";
  };

  # NIX-353: 0400 — read client-side by the root-run compose units only.
  age.secrets.csb-hostdash-oauth2-proxy-env = {
    file = secretPath "csb-hostdash-oauth2-proxy-env.age";
    path = "/run/agenix/csb-hostdash-oauth2-proxy-env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # WEG Portal env is activated once secrets/csb1-hausv-org-env.age exists.
  # This keeps csb1 evaluation green while the secret is intentionally absent.
  #
  # NIX-351: 0440 root:users, deliberately NOT 0400 root:root — compose reads
  # env_file client-side, and next to the root-run reconcile/update units the
  # manual release path (hausv-org/scripts/deploy.sh) runs `docker compose up`
  # as mba. Group `users` on csb1 includes mba, markus and the root-equivalent
  # emergency accounts sos and sostest (both in wheel with passwordless sudo).
  # sostest is locked outside console tests. The pharos system user is excluded.
  age.secrets.csb1-hausv-org-env =
    lib.mkIf (builtins.pathExists "${secretsDir}/csb1-hausv-org-env.age")
      {
        file = secretPath "csb1-hausv-org-env.age";
        path = "/run/agenix/csb1-hausv-org-env";
        owner = "root";
        group = "users";
        mode = "0440";
      };

  # NIX-384: GHCR pull token for the private inspr-site packages
  # (ghcr.io/inspr-at/inspr-site/inspr-auth, INSPR-253). Classic PAT, scope
  # read:packages only, no expiration; 1Password ghcr.pull.inspr-at/inspr-site.
  # Read CLIENT-side by the root-run compose units only, so the NIX-353 default
  # applies: 0400 root:root. Contents: raw token (single line). Guarded on the
  # ciphertext so the branch evaluates before the operator has run `agenix -e`.
  age.secrets.csb1-inspr-site-ghcr-pull =
    lib.mkIf (builtins.pathExists "${secretsDir}/csb1-inspr-site-ghcr-pull.age")
      {
        file = secretPath "csb1-inspr-site-ghcr-pull.age";
        path = "/run/agenix/csb1-inspr-site-ghcr-pull";
        owner = "root";
        group = "root";
        mode = "0400";
      };

  # NIX-367 / HAUSV-495: separate bootstrap and application credentials. The
  # service receives both through read-only bind mounts; HAUSV receives neither
  # in Phase 0, so SQLite remains the source of truth.
  # Owned by the numeric uid the postgres image runs as (70), not by a
  # supplementary group. The entrypoint drops privileges with gosu, which
  # re-initialises supplementary groups from the image's /etc/group and
  # therefore discards anything added via compose `group_add` — so a
  # group-readable projection is unreadable by the actual server process
  # (NIX-369). Owning the file by uid 70 removes the interaction entirely and
  # is narrower than the previous root:group form.
  age.secrets.csb1-hausv-postgres-admin-password = {
    file = secretPath "csb1-hausv-postgres-admin-password.age";
    path = "/run/agenix/csb1-hausv-postgres-admin-password";
    owner = "70";
    mode = "0400";
  };

  age.secrets.csb1-hausv-postgres-app-password = {
    file = secretPath "csb1-hausv-postgres-app-password.age";
    path = "/run/agenix/csb1-hausv-postgres-app-password";
    owner = "70";
    mode = "0400";
  };

  # HAUSV-559: dump role password. Same uid-70 projection as the other
  # hausv-postgres secrets — gosu discards supplementary groups (NIX-369).
  age.secrets.csb1-hausv-postgres-backup-password = {
    file = secretPath "csb1-hausv-postgres-backup-password.age";
    path = "/run/agenix/csb1-hausv-postgres-backup-password";
    owner = "70";
    mode = "0400";
  };

  # === NIX-110: csb1 docker stack migration — bulk env file refactor ===
  # All env files for services in /home/mba/docker/docker-compose.yml that
  # previously lived in ~/secrets/ or ./xxx.env are now in agenix.
  #
  # NIX-353 (2026-08-12): every env_file below is read CLIENT-side by the
  # root-run compose units (reconcile / weekly update), so 0400 root:root is
  # the correct default — the former 0644 entries are aligned to it. The two
  # deliberate exceptions carry their own justification: csb1-hausv-org-env
  # (0440 root:users, NIX-351) and csb1-watchtower-env (0440 owner-10001,
  # in-container reader).

  # OPS-136 — identity-provider stack secrets (adopted inspr-at/paimos
  # projects). 🔴 mode 0400 deliberately: these hold the zitadel masterkey and
  # IdP DB credentials. Compose reads env_file client-side, and the
  # reconcile/update units run as root. (The older 0644 entries this comment
  # once contrasted against were aligned by NIX-353.)
  age.secrets.csb1-zitadel-env = {
    file = secretPath "csb1-zitadel-env.age";
    path = "/run/agenix/csb1-zitadel-env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  age.secrets.csb1-zitadel-postgres-env = {
    file = secretPath "csb1-zitadel-postgres-env.age";
    path = "/run/agenix/csb1-zitadel-postgres-env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  age.secrets.csb1-inspr-auth-env = {
    file = secretPath "csb1-inspr-auth-env.age";
    path = "/run/agenix/csb1-inspr-auth-env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  age.secrets.csb1-inspr-auth-admin-env = {
    file = secretPath "csb1-inspr-auth-admin-env.age";
    path = "/run/agenix/csb1-inspr-auth-admin-env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  age.secrets.csb1-docmost-postgres-env = {
    file = secretPath "csb1-docmost-postgres-env.age";
    path = "/run/agenix/csb1-docmost-postgres-env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  age.secrets.csb1-docmost-config-env = {
    file = secretPath "csb1-docmost-config-env.age";
    path = "/run/agenix/csb1-docmost-config-env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  age.secrets.csb1-paperless-postgres-env = {
    file = secretPath "csb1-paperless-postgres-env.age";
    path = "/run/agenix/csb1-paperless-postgres-env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  age.secrets.csb1-paperless-config-env = {
    file = secretPath "csb1-paperless-config-env.age";
    path = "/run/agenix/csb1-paperless-config-env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # OPS-175: Resend API key for the smtp relay (replaces the Hover mailbox password).
  age.secrets.csb1-mailrelay-env = {
    file = secretPath "csb1-mailrelay-env.age";
    path = "/run/agenix/csb1-mailrelay-env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  age.secrets.csb1-restic-cron-hetzner-env = {
    file = secretPath "csb1-restic-cron-hetzner-env.age";
    path = "/run/agenix/csb1-restic-cron-hetzner-env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # SSH private key for restic-cron, csb1's own (OPS-1100). Root 0400: an SSH
  # identity mounted into the root-run restic container.
  age.secrets.csb1-restic-ssh-key = {
    file = secretPath "csb1-restic-ssh-key.age";
    owner = "root";
    group = "root";
    mode = "0400";
  };

  # Despite the name: watchtower is gone (OPS-129 ⑥, 2026-08-02). This env
  # feeds the hausv alert poller (T34) and the other csb1 pollers. Rename only
  # together with a deliberate secret rotation.
  # OPS-523: pharosd no longer mounts it since Pharos 2 (PHAROS-345), so the
  # owner 10001 explained below has no reader left; the root pollers remain.
  # NIX-353: 0440 with pharosd's container uid as OWNER (the signing-key
  # pattern below), deliberately NOT group pharos-container — gid 992 is
  # ALSO held by the dynamically allocated mandb group on live csb1, so a
  # group-992 read bit would admit the mandb user (found live 2026-08-12).
  # pharosd (uid 10001 in-container) reads its ro bind mount as owner; the
  # hausv-alerts (User=root Group=root) and peer-watch (root) pollers read
  # via the group bit. NOT 0400: that would break the root-group readers if
  # caps ever drop DAC_OVERRIDE, and the owner is not root here.
  age.secrets.csb1-watchtower-env = {
    file = secretPath "csb1-watchtower-env.age";
    path = "/run/agenix/csb1-watchtower-env";
    owner = "10001";
    group = "root";
    mode = "0440";
  };

  # MinIO Docker env (PPM attachment storage)
  # Format: KEY=VALUE (MINIO_ROOT_USER, MINIO_ROOT_PASSWORD)
  age.secrets.csb1-minio-env = {
    file = secretPath "csb1-minio-env.age";
    path = "/run/agenix/csb1-minio-env";
    owner = "root";
    group = "root";
    mode = "0400";
  };

}
