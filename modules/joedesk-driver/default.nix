# JoeDesk continuous-delivery driver as a systemd USER service (DRAFT, disabled).
#
# What it is: modules/joedesk-driver/src/ (README.md there) polls JoeDesk worker PRs,
# merges green ones, cuts a release PR, pins it into nixcfg, merges that pin PR and
# then runs an optional switch hook. See README.md in this directory for the list of
# unattended actions and the approvals this needs before enable = true.
#
# Nothing here is active by default:
#   * nixcfg.joedeskDriver.enable = false  -> no unit, no package, no user change.
#   * autoStart = false (even when enabled) -> the unit is installed but not wanted by
#     default.target, so it only runs when someone starts it by hand.
#   * JD_CYCLE unset -> the driver idles ("set JD_CYCLE to arm a worker roster").
#
# No secret is stored here. GH_TOKEN comes from environmentFile (an agenix path),
# the csb0 trigger key from csb0SwitchHook.identityFile (an agenix path). Hook strings
# end up in the world-readable Nix store, so they must never contain a credential.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixcfg.joedeskDriver;
  hook = cfg.csb0SwitchHook;

  # Dependencies the scripts call. The wrapper prefixes PATH with them, so the
  # unit does not depend on the login shell's PATH.
  runtimeDeps =
    with pkgs;
    [
      bash
      coreutils
      curl
      diffutils
      findutils
      gawk
      git
      cfg.ghPackage
      gnugrep
      gnused
      jq
      cfg.nodejsPackage
      config.nix.package
      openssh
      python3
      util-linux
    ]
    ++ lib.optional (cfg.codexPackage != null) cfg.codexPackage;

  package = pkgs.stdenvNoCC.mkDerivation {
    pname = "jd-driver";
    version = "0-draft";
    src = lib.cleanSource ./src;
    nativeBuildInputs = [ pkgs.makeWrapper ];
    dontBuild = true;
    installPhase = ''
      runHook preInstall
      libexec=$out/libexec/jd-driver
      mkdir -p "$libexec" $out/bin
      cp -r jd-driver jd-integrate jd-release jd-pin lib "$libexec/"
      patchShebangs "$libexec"
      for tool in jd-driver jd-integrate jd-release jd-pin; do
        makeWrapper "$libexec/$tool" "$out/bin/$tool" \
          --prefix PATH : ${lib.makeBinPath runtimeDeps}
      done
      runHook postInstall
    '';
  };

  # Own git identity and no inherited user config: the service account's
  # ~/.gitconfig must not add url rewrites to another credential, signing or hooks.
  gitConfig = pkgs.writeText "jd-driver-gitconfig" ''
    [user]
      name = ${cfg.gitIdentity.name}
      email = ${cfg.gitIdentity.email}
    [core]
      hooksPath = /dev/null
    [advice]
      detachedHead = false
  '';

  # Runs under bash -euo pipefail with JD_PIN_SHA exported by the driver.
  # ssh exit 255 (no connection) is transient: exit 75 makes the driver retry.
  switchHookCommand =
    let
      knownHosts = pkgs.writeText "jd-csb0-known-hosts" ''
        ${hook.knownHostsEntry}
      '';
    in
    ''
      rc=0
      ssh -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes \
        -o UserKnownHostsFile=${knownHosts} -o ConnectTimeout=20 \
        -p ${toString hook.port} -i ${hook.identityFile} \
        ${hook.user}@${hook.host} "$JD_PIN_SHA" || rc=$?
      if [ "$rc" -eq 255 ]; then exit 75; fi
      exit "$rc"
    '';

  inherit (cfg) dataDir;
  environment = {
    GIT_CONFIG_GLOBAL = "${gitConfig}";
    GIT_CONFIG_SYSTEM = "/dev/null";
    JD_GH = lib.getExe cfg.ghPackage;
    JD_JOEDESK_DIR = "${dataDir}/joedesk";
    JD_NIXCFG_DIR = "${dataDir}/nixcfg";
    JD_TMP_ROOT = "${dataDir}/tmp";
    JD_DONE_DIR = "${dataDir}/done";
    JD_STATE_DIR = "${dataDir}/state";
    JD_LANES = lib.concatStringsSep " " cfg.lanes;
    JD_INTERVAL = toString cfg.intervalSeconds;
    JD_REVIEW_GATE = cfg.reviewGate;
    JD_HEALTHZ_URL = cfg.healthzUrl;
  }
  // lib.optionalAttrs (cfg.cycle != null) { JD_CYCLE = cfg.cycle; }
  // lib.optionalAttrs (hook != null) { JD_SWITCH_HOOK = switchHookCommand; }
  // lib.optionalAttrs (cfg.notifyHook != null) { JD_NOTIFY_HOOK = cfg.notifyHook; }
  // lib.optionalAttrs (cfg.nextCycleHook != null) { JD_NEXT_CYCLE_HOOK = cfg.nextCycleHook; }
  // lib.optionalAttrs (cfg.workerHook != null) { JD_WORKER_HOOK = cfg.workerHook; }
  // cfg.extraEnvironment;
in
{
  options.nixcfg.joedeskDriver = {
    enable = lib.mkEnableOption "the JoeDesk delivery driver as a systemd user service (installs the unit; does not start it unless autoStart)";

    autoStart = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = ''
        Wire the unit into default.target of the service user. Keep false until the
        dry run (jd-driver --dry-run --once) was reviewed and Markus approved
        continuous operation. Even then the driver idles until a cycle is armed.
      '';
    };

    user = lib.mkOption {
      type = lib.types.str;
      default = "mba";
      description = ''
        Account whose systemd user manager runs the service. The unit carries
        ConditionUser, so other users' managers skip it. The account needs lingering.
      '';
    };

    environmentFile = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      example = lib.literalExpression "config.age.secrets.hsb0-jd-driver-env.path";
      description = ''
        Runtime path (agenix) of a mode-0400 file with a line GH_TOKEN=... for the
        service user: a fine-grained PAT limited to markus-barta/joedesk and
        markus-barta/nixcfg. Never a Nix store path.
      '';
    };

    dataDir = lib.mkOption {
      type = lib.types.str;
      default = "${config.users.users.${cfg.user}.home}/.local/share/jd-driver";
      description = ''
        Holds joedesk/ and nixcfg/ (dedicated clones with GitHub origin, created by
        hand before the first run, not the deploy checkout in ~/Code/nixcfg),
        tmp/, done/ and state/ (lock, state.json, live.json). Absolute path (no systemd specifiers).
      '';
    };

    ghPackage = lib.mkOption {
      type = lib.types.package;
      default = pkgs.gh;
      defaultText = lib.literalExpression "pkgs.gh";
      description = "gh CLI used for every GitHub read, push credential and merge.";
    };
    minimumGhVersion = lib.mkOption {
      type = lib.types.str;
      default = "2.107";
      description = "Stated minimum in the driver README. The scripts do not check it themselves.";
    };
    nodejsPackage = lib.mkOption {
      type = lib.types.package;
      default = pkgs.nodejs_24;
      defaultText = lib.literalExpression "pkgs.nodejs_24";
      description = "Node 22 or newer (includes npm).";
    };
    codexPackage = lib.mkOption {
      type = lib.types.nullOr lib.types.package;
      default = null;
      description = "codex CLI >= 0.177, only for reviewGate = codex or a worker hook that calls it.";
    };

    cycle = lib.mkOption {
      type = lib.types.nullOr (lib.types.strMatching "^[a-z0-9]+$");
      default = null;
      description = "Initial JD_CYCLE. Null keeps the driver idle. Stored state takes precedence.";
    };
    lanes = lib.mkOption {
      type = lib.types.listOf (lib.types.strMatching "^[a-z0-9][a-z0-9_-]*$");
      default = [
        "data"
        "server"
        "ux"
      ];
      description = "Expected worker lanes (branch work/joed-<cycle>-<lane>).";
    };
    intervalSeconds = lib.mkOption {
      type = lib.types.ints.positive;
      default = 30;
      description = "Seconds between polls.";
    };
    reviewGate = lib.mkOption {
      type = lib.types.enum [
        "none"
        "codex"
        "claude"
      ];
      default = "none";
      description = ''
        Extra review before a merge. The driver's own default is none, meaning
        a PR is merged on green CI alone. codex needs codexPackage and a login.
      '';
    };
    healthzUrl = lib.mkOption {
      type = lib.types.str;
      default = "https://cs0.barta.cm/joe/healthz";
      description = "The top-level JSON version must equal the released version.";
    };
    gitIdentity = {
      name = lib.mkOption {
        type = lib.types.str;
        default = "JoeDesk driver";
        description = "Commit author and committer name for generated commits.";
      };
      email = lib.mkOption {
        type = lib.types.str;
        default = "joedesk-driver@users.noreply.github.com";
        description = "Commit author and committer email for generated commits.";
      };
    };

    csb0SwitchHook = lib.mkOption {
      default = null;
      description = ''
        Optional JD_SWITCH_HOOK: ssh to the forced-command account declared by
        nixcfg.joedeskSwitchTarget on csb0, passing the merged pin commit.
        Null means the driver only logs "switch needed" and waits for a human switch.
      '';
      type = lib.types.nullOr (
        lib.types.submodule {
          options = {
            host = lib.mkOption {
              type = lib.types.str;
              default = "100.64.0.8";
              description = "csb0 tailnet address.";
            };
            port = lib.mkOption {
              type = lib.types.port;
              default = 2222;
              description = "csb0 sshd port.";
            };
            user = lib.mkOption {
              type = lib.types.str;
              default = "jd-deploy";
              description = "Forced-command account on csb0.";
            };
            identityFile = lib.mkOption {
              type = lib.types.path;
              example = lib.literalExpression "config.age.secrets.hsb0-jd-csb0-switch-key.path";
              description = "Runtime path (agenix) of the private key. Never a Nix store path.";
            };
            knownHostsEntry = lib.mkOption {
              type = lib.types.str;
              description = "known_hosts line (public) pinning csb0's host key for the address above.";
            };
          };
        }
      );
    };
    notifyHook = lib.mkOption {
      type = lib.types.nullOr lib.types.lines;
      default = null;
      description = "JD_NOTIFY_HOOK. No credentials in this string (world-readable store).";
    };
    nextCycleHook = lib.mkOption {
      type = lib.types.nullOr lib.types.lines;
      default = null;
      description = "JD_NEXT_CYCLE_HOOK. Without it the driver stops in phase done after one cycle.";
    };
    workerHook = lib.mkOption {
      type = lib.types.nullOr lib.types.lines;
      default = null;
      description = "JD_WORKER_HOOK, launches the workers. Unattended code agents are decided separately.";
    };
    extraEnvironment = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = "Further JD_* settings (check lists etc). No credentials.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = cfg.environmentFile != null;
        message = "nixcfg.joedeskDriver: set environmentFile (agenix path with GH_TOKEN=...).";
      }
      {
        assertion = lib.versionAtLeast cfg.ghPackage.version cfg.minimumGhVersion;
        message = "nixcfg.joedeskDriver: gh ${cfg.ghPackage.version} is older than the stated minimum ${cfg.minimumGhVersion}; supply a newer ghPackage or lower minimumGhVersion after review.";
      }
      {
        assertion = lib.versionAtLeast cfg.nodejsPackage.version "22";
        message = "nixcfg.joedeskDriver: Node 22 or newer is required.";
      }
      {
        assertion = cfg.reviewGate != "codex" || cfg.codexPackage != null;
        message = "nixcfg.joedeskDriver: reviewGate = codex needs codexPackage (>= 0.177).";
      }
      {
        assertion = !(lib.hasPrefix "/nix/store" (toString cfg.environmentFile));
        message = "nixcfg.joedeskDriver: environmentFile must be a runtime secret path, not a store path.";
      }
    ];

    environment.systemPackages = [ package ];

    # The user manager of the service account must run without a login session.
    users.users.${cfg.user}.linger = true;

    systemd.user.services.jd-driver = {
      description = "JoeDesk continuous delivery driver";
      unitConfig.ConditionUser = cfg.user;
      wantedBy = lib.optional cfg.autoStart "default.target";
      inherit environment;
      serviceConfig = {
        Type = "simple";
        EnvironmentFile = cfg.environmentFile;
        ExecStartPre = "${pkgs.coreutils}/bin/mkdir -p ${dataDir}/tmp ${dataDir}/done ${dataDir}/state";
        ExecStart = "${package}/bin/jd-driver";
        Restart = "on-abnormal";
        RestartSec = 120;
        UMask = "0077";
        KillMode = "control-group";
        NoNewPrivileges = true;
        LockPersonality = true;
      };
    };
  };
}
