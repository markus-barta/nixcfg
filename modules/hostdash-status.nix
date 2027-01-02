# HostDash runtime status artifact — shared module (NIX-280).
#
# WHY THIS EXISTS
# ===============
# HostDash's only status signal used to be a browser `fetch(url, {mode:"no-cors"})`.
# That response is OPAQUE by design — status code, headers and body all unreadable —
# and `.then()` fires merely because the request did not network-error. So:
#
#   * a service returning HTTP 500          -> shown "Online"
#   * a self-signed cert (Scrypted)         -> shown "Down", while running fine
#   * running, but not on the browser's path-> shown "Down"
#   * no HTTP endpoint at all               -> never probed; 9 of 19 services on hsb1
#
# Roughly half the board displayed a state nobody had measured. That is the same
# failure class as the babycam that showed a perfect picture and made no sound
# (NIX-151): a monitor reporting health it cannot verify is worse than no monitor,
# because it is trusted.
#
# Whether a service is RUNNING cannot be known client-side. Ever. So the HOST says so,
# and this module is the host saying it.
#
# SAME-ORIGIN OR NOTHING
# ======================
# The artifact must be served from the SAME ORIGIN as index.html, or the browser gets
# an opaque response again and we have achieved nothing. The dashboard is already
# served by an nginx container per host; this mounts the artifact beside it.
#
# NOT into the app directory, though: that is an immutable /nix/store bind mount, and
# Docker cannot create a mountpoint inside a read-only mount —
#     mkdirat .../usr/share/nginx/html/status: read-only file system
# which leaves the container stuck in `Created` and the dashboard offline (learned the
# hard way on hsb1, 2026-07-14). Hence: mount outside the app root, and let nginx
# `alias` it back under the same origin. See ./files/hostdash-nginx.conf.
#
# FRESHNESS IS PART OF THE CONTRACT
# =================================
# `generated` is written every cycle. HostDash treats an artifact older than a few
# minutes as UNKNOWN, never as healthy. A dead generator whose last file still says
# "running" would leave the board green forever — the same bug, one layer down.
{
  config,
  pkgs,
  lib,
  ...
}:
let
  cfg = config.services.hostdash.status;
  statusDir = "/var/lib/hostdash-status";

  exportEnabled = cfg.pharosExporter != null;
  exportDir = "/var/lib/hostdash-pharos";
  exportSnapshot = pkgs.writeShellApplication {
    name = "hostdash-export-snapshot";
    runtimeInputs = [ pkgs.coreutils ];
    text = ''
      pending=$(mktemp "${exportDir}/.services.XXXXXXXX")
      trap 'unlink "$pending"' EXIT
      ${cfg.pharosExporter}/bin/hostdash-export-services \
        ${lib.escapeShellArg "/etc/hostdash/${cfg.host}/share/hostdash-${cfg.host}"} \
        ${statusDir}/status.json ${lib.escapeShellArg cfg.host} > "$pending"
      test -s "$pending"
      chmod 0644 "$pending"
      mv -fT "$pending" "${exportDir}/services.json"
      trap - EXIT
    '';
  };

  httpProbe = pkgs.writeShellApplication {
    name = "hostdash-http-probe";
    runtimeInputs = with pkgs; [
      curl
      jq
    ];
    text = builtins.readFile ./files/hostdash-http-probe.sh;
  };

  httpRound = pkgs.writeShellApplication {
    name = "hostdash-http-round";
    runtimeInputs = with pkgs; [
      coreutils
      jq
      httpProbe
    ];
    text = builtins.readFile ./files/hostdash-http-round.sh;
  };

  generator = pkgs.writeShellApplication {
    name = "hostdash-status";
    runtimeInputs = with pkgs; [
      docker
      systemd
      coreutils
      jq
      mosquitto
      gnugrep
      httpRound
    ];
    text = ''
      OUT="${statusDir}/status.json"
      TMP="$(mktemp "${statusDir}/.status.XXXXXX")"
      trap 'rm -f "$TMP"' EXIT

      # --- host-side HTTP checks (NIX-343) -----------------------------------
      # Browser no-cors probes cannot read status codes. Probe the service over
      # loopback so this measures application health rather than the viewer's
      # network path; the helper is bounded and maps no response to code 0.
      # Run first so containers recreated during the recheck are read afterwards.
      http_json="{}"
      ${lib.optionalString (cfg.httpProbes != { }) ''
        http_json="$(hostdash-http-round ${
          lib.concatStringsSep " " (
            lib.mapAttrsToList (key: url: "${lib.escapeShellArg key} ${lib.escapeShellArg url}") cfg.httpProbes
          )
        })"
      ''}

      # --- containers ---------------------------------------------------------
      # `docker ps` is ground truth the browser can never see. On hsb1 this alone
      # recovers 7 of the 9 services that have no HTTP endpoint and so were never
      # checked at all — merely drawn.
      #
      # `running` and `health` stay SEPARATE fields: a container can be Up while its
      # healthcheck is failing, and collapsing those into one boolean is how a
      # dashboard starts lying.
      containers="$(docker ps --all --format '{{json .}}' 2>/dev/null \
        | jq -s 'map({
            key: .Names,
            value: {
              running: (.State == "running"),
              state: .State,
              status: .Status,
              health: (
                if   (.Status | test("\\(healthy\\)"))          then "healthy"
                elif (.Status | test("\\(unhealthy\\)"))        then "unhealthy"
                elif (.Status | test("\\(health: starting\\)")) then "starting"
                else null end
              )
            }
          }) | from_entries' 2>/dev/null || echo '{}')"

      # --- systemd units ------------------------------------------------------
      units_json="{}"
      jobs_json="{}"
      for u in ${lib.concatStringsSep " " cfg.units}; do
        active="$(systemctl is-active "$u" 2>/dev/null || true)"
        enabled="$(systemctl is-enabled "$u" 2>/dev/null || true)"
        # OPS-772: with the type and the last result the board can tell a oneshot that has
        # finished from a daemon that is down. Only services have a type. One call, so that
        # state and result belong to the same moment.
        type="" result="" last=""
        if [[ "$u" == *.service ]]; then
          while IFS='=' read -r name value; do
            case "$name" in
              ActiveState) active="$value" ;;
              ExecMainExitTimestamp) last="$value" ;;
              Result) result="$value" ;;
              Type) type="$value" ;;
            esac
          done < <(systemctl show --timestamp=unix \
            -p ActiveState,ExecMainExitTimestamp,Result,Type "$u" 2>/dev/null)
        fi
        units_json="$(jq -c \
          --arg u "$u" --arg a "''${active:-unknown}" --arg e "''${enabled:-unknown}" --arg t "$type" \
          '. + {($u): ({running: ($a == "active" or $a == "activating"), active: $a, enabled: $e}
            + (if $t == "" then {} else {type: $t} end))}' \
          <<<"$units_json")"
        # No result before the first run since boot, and none while the unit starts or stops:
        # ExecStartPost or ExecStopPost can still fail after ExecStart has succeeded.
        if [[ "$type" == oneshot && "$last" == @* && "$active" != *activating ]]; then
          jobs_json="$(jq -c --arg u "$u" --arg r "$result" --argjson last "''${last#@}" \
            '. + {($u): {ok: ($r == "success"), last: $last}}' <<<"$jobs_json")"
        fi
      done

      # --- planned pauses (HOSTD-100) -----------------------------------------
      # A service that its own supervisor switches off on a schedule is stopped, not broken.
      # The supervisor's file says so: its state, the next opening and the time of its last
      # look. Only a complete "planned_off" without an incident is passed on, and of that only
      # the two times. How old the word may be is decided where it is shown.
      planned_json="{}"
      ${lib.concatStringsSep "\n" (
        lib.mapAttrsToList (name: file: ''
          if word="$(jq -er '
              select(.state == "planned_off" and has("incident") and .incident == null)
              | [.next_opening, .updated_at]
              | select(all(type == "string"
                  and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+(Z|[+-][0-9]{2}:[0-9]{2})$")))
              | join(" ")' ${lib.escapeShellArg file} 2>/dev/null)" &&
            back="$(date -d "''${word% *}" +%s 2>/dev/null)" &&
            looked="$(date -d "''${word#* }" +%s 2>/dev/null)"; then
            planned_json="$(jq -c --arg k ${lib.escapeShellArg name} --argjson until "$back" --argjson seen "$looked" \
              '. + {($k): {until: $until, seen: $seen}}' <<<"$planned_json")"
          fi
        '') cfg.plannedPauses
      )}

      # --- extras: retained MQTT topics ---------------------------------------
      # Richer, service-specific health than any socket poke — e.g. hsb1's babycam
      # publishes decoder counters proving frames and audio are genuinely MOVING.
      # Passed through VERBATIM: interpretation belongs to whoever renders it, not
      # here. (Notably `desired_volume: 0` is a normal, deliberate state — see
      # NIX-151 — and must not be mangled into a fault on the way past.)
      extras="{}"
      ${lib.optionalString (cfg.mqttEnvFile != null) ''
        ${lib.concatStringsSep "\n" (
          lib.mapAttrsToList (name: topic: ''
            val="$(
              # shellcheck source=/dev/null  # agenix-materialized, absent at lint time
              . ${cfg.mqttEnvFile}
              # OPS-562: from the printf builtin through a pipe, because every local process can
              # read arguments. mosquitto takes the rest of each line verbatim.
              printf '%s\n' "-h $MQTT_HOST" "-u $MQTT_USER" "-P $MQTT_PASS" |
                timeout 5 mosquitto_sub -o /dev/stdin -t '${topic}' -C 1 -W 3 2>/dev/null || true
            )"
            if [ -n "$val" ] && jq -e . >/dev/null 2>&1 <<<"$val"; then
              extras="$(jq -c --arg k '${name}' --argjson v "$val" '. + {($k): $v}' <<<"$extras")"
            else
              extras="$(jq -c --arg k '${name}' '. + {($k): null}' <<<"$extras")"
            fi
          '') cfg.mqttExtras
        )}
      ''}

      # --- assemble -----------------------------------------------------------
      jq -n \
        --argjson containers "$containers" \
        --argjson units "$units_json" \
        --argjson jobs "$jobs_json" \
        --argjson extras "$extras" \
        --argjson http "$http_json" \
        --argjson planned "$planned_json" \
        --arg host "${cfg.host}" \
        --argjson generated "$(date +%s)" \
        '({
           schema: "inspr.hostdash.status.v1",
           version: 1,
           host: $host,
           generated: $generated,
           containers: $containers,
           units: $units,
           extras: $extras
         } + (if ($jobs | length) > 0 then { jobs: $jobs } else { } end)
           + (if ($planned | length) > 0 then { planned: $planned } else { } end)
           + (if ($http | length) > 0 then { http: $http } else { } end))' > "$TMP"

      # Atomic swap — nginx must never serve a half-written file.
      chmod 0644 "$TMP"
      mv -f "$TMP" "$OUT"
      trap - EXIT
    '';
  };
in
{
  options.services.hostdash.status = {
    enable = lib.mkEnableOption "the HostDash runtime status artifact (NIX-280)";

    pharosExporter = lib.mkOption {
      type = lib.types.nullOr lib.types.package;
      default = null;
      description = "Optional host-only exporter. The beacon must mount its isolated output directory.";
    };

    host = lib.mkOption {
      type = lib.types.str;
      description = "Host name stamped into the artifact.";
      example = "hsb1";
    };

    units = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = ''
        systemd units to report. Containers are enumerated automatically, so this is
        only for things systemd owns.

        Do NOT list units that are *meant* to be absent: a unit reported as permanently
        "Stopped" is noise, not signal. (FleetCom was listed here briefly before we
        established it had been decommissioned fleet-wide; the right fix was deleting
        its dashboard cards, not reporting its corpse.)
      '';
      example = [ "sshd.service" ];
    };

    mqttEnvFile = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      description = "Env file with MQTT_HOST/MQTT_USER/MQTT_PASS, sourced (never printed).";
    };

    mqttExtras = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = "Extra health blobs to fold in, as name -> retained MQTT topic.";
      example = {
        babycam = "home/hsb1/babycam/health";
      };
    };

    plannedPauses = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = ''
        Services that a supervisor switches off on a schedule, as container or unit name to
        the supervisor's JSON file with `state`, `incident`, `next_opening` and `updated_at`.
        While its state is `planned_off`, HostDash shows a stopped service as off as planned
        instead of down; without fresh word it stays down.
      '';
      example = {
        ib-gateway = "/run/ib-gateway-session/status.json";
      };
    };

    httpProbes = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = ''
        Services to check over HTTP from the host, as container or unit name to
        loopback URL. URLs must use 127.0.0.1: the probe measures the service,
        not the viewer's network path. Self-signed loopback TLS is accepted.
      '';
      example = {
        scrypted = "https://127.0.0.1:10443/";
        homeassistant = "http://127.0.0.1:8123/";
      };
    };
  };

  config = lib.mkIf cfg.enable {
    assertions =
      lib.mapAttrsToList (key: _: {
        assertion = builtins.match "^[A-Za-z0-9_.-]+$" key != null;
        message = "services.hostdash.status.plannedPauses keys must be container or unit names";
      }) cfg.plannedPauses
      ++ lib.concatLists (
        lib.mapAttrsToList (key: url: [
          {
            assertion = builtins.match "^[A-Za-z0-9_.-]+$" key != null;
            message = "services.hostdash.status.httpProbes keys must be container or unit names";
          }
          {
            assertion = builtins.match "^https?://127\\.0\\.0\\.1(:[0-9]+)?(/.*)?$" url != null;
            message = "services.hostdash.status.httpProbes.${key} must use an http://127.0.0.1 or https://127.0.0.1 URL";
          }
        ]) cfg.httpProbes
      );

    # NIX-612: pre-create the directory before Compose can create a root-owned
    # bind source. The login-less writer has no Docker or telemetry credentials.
    users.groups.hostdash-export = lib.mkIf exportEnabled { };
    users.users.hostdash-export = lib.mkIf exportEnabled {
      isSystemUser = true;
      group = "hostdash-export";
    };
    systemd.tmpfiles.rules = lib.optionals exportEnabled [
      "d ${exportDir} 0755 hostdash-export hostdash-export -"
    ];
    systemd.services.hostdash-export = lib.mkIf exportEnabled {
      description = "Project host-reported board services for the Pharos beacon";
      after = [ "hostdash-status.service" ];
      serviceConfig = {
        Type = "oneshot";
        ExecStart = lib.getExe exportSnapshot;
        User = "hostdash-export";
        Group = "hostdash-export";
        # NIX-613: the status timer can start this unit before tmpfiles has run for a new
        # generation. systemd creates the directory ahead of the sandbox, which needs it.
        # Same owner and mode as the tmpfiles rule, so an existing directory stays as it is.
        StateDirectory = baseNameOf exportDir;
        StateDirectoryMode = "0755";
        UMask = "0077";
        TimeoutStartSec = "10s";
        NoNewPrivileges = true;
        PrivateNetwork = true;
        PrivateDevices = true;
        PrivateTmp = true;
        ProtectHome = true;
        ProtectSystem = "strict";
        ReadWritePaths = [ exportDir ];
        InaccessiblePaths = [
          "-/run/agenix"
          "-/run/secrets"
          "-/run/docker.sock"
        ];
      };
    };

    systemd.services.hostdash-status = {
      # A separate unit keeps export failures out of the local board's refresh.
      onSuccess = lib.optional exportEnabled "hostdash-export.service";
      description = "Generate the HostDash runtime status artifact (NIX-280)";
      after = [ "docker.service" ];
      serviceConfig = {
        Type = "oneshot";
        ExecStart = lib.getExe generator;
        User = "root"; # needs the docker socket, and reads the agenix MQTT env
        StateDirectory = "hostdash-status";
        StateDirectoryMode = "0755"; # nginx reads this from inside its container
        TimeoutStartSec = "60s";
      };
    };

    systemd.timers.hostdash-status = {
      description = "Refresh the HostDash status artifact every minute";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnBootSec = "1min";
        OnUnitActiveSec = "60s";
        AccuracySec = "10s";
        Unit = "hostdash-status.service";
      };
    };

    # Serving config for the per-host nginx container. Lives in nixcfg rather than in
    # the HostDash package because it is deployment topology, not app content.
    environment.etc."hostdash-nginx.conf".source = ./files/hostdash-nginx.conf;
  };
}
