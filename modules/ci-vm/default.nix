# OPS-669 / OPS-871: Linux CI, confined to Colima's `ci` profile.
# Activation prepares directories; launchd drives startup. See the host READMEs.
{
  config,
  options,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.ciVm;
  home = config.home.homeDirectory;
  app = cfg.githubApp;
  appOptions = options.services.ciVm.githubApp;
  appConfigured = appOptions.appId.isDefined && appOptions.installationId.isDefined;
  colimaHome = "${config.xdg.configHome}/colima";
  colimaEnvironment = ''
    export XDG_CONFIG_HOME=${lib.escapeShellArg config.xdg.configHome}
    export COLIMA_HOME=${lib.escapeShellArg colimaHome}
    export LIMA_HOME="$COLIMA_HOME/_lima"
  '';
  # Lexically normalise before comparing public/private paths (no filesystem I/O).
  stateDir = toString (/. + "${home}/.local/state/ci-vm");
  secretsDir = "${stateDir}/secrets";
  # Public numeric telemetry must remain outside the private 0700 ci-vm tree.
  hostLoadDir = toString (/. + "${config.xdg.stateHome}/ci-host-load");
  logDir = "${home}/.local/share/ops-qa/state";
  repos = lib.mapAttrsToList (id: repo: {
    inherit id;
    inherit (repo) repository runnerName labels;
  }) cfg.repositories;
  reposJson = builtins.toJSON repos;
  runtimeEnvironment =
    lib.optionalString (cfg.mode != "on-demand") "export CI_VM_MODE=${cfg.mode}\n"
    + lib.optionalString (
      cfg.aeonBuilderPackage != null
    ) "export CI_VM_AEON_BUILDER=${cfg.aeonBuilderPackage}/bin/aeon-builder\n"
    + lib.optionalString (
      cfg.pauseUntilInputIdleSeconds != null
    ) "export CI_VM_INPUT_IDLE_SECONDS=${toString cfg.pauseUntilInputIdleSeconds}\n";
  reposFile = pkgs.writeText "ci-vm-repositories.json" reposJson;
  # The entire upstream installer archive is authenticated before extraction.
  # Runner digest: GitHub release asset digest, actions/runner v2.338.2.
  provision =
    lib.replaceStrings
      [
        "@repositories@"
        "@register@"
        "@control@"
        "@nixVersion@"
        "@nixSha256@"
        "@runnerVersion@"
        "@runnerSha256@"
      ]
      [
        reposJson
        (builtins.readFile ./files/register.sh)
        (builtins.readFile ./files/control.sh)
        "2.31.2"
        "64db528412096d718b4bf8f78f85e5ac2b714b774e5005500dee37d23f560456"
        "2.338.2"
        "670adb2f268fe21dcbb58b3db0e0aa9d5b3bddfe2c651481336e561ff86de945"
      ]
      (builtins.readFile ./files/provision.sh);
  # JSON is valid YAML. Colima rewrites this file: the starter COPIES it.
  colimaConfig = pkgs.writeText "ci-colima.yaml" (
    builtins.toJSON {
      cpu = cfg.cpus;
      memory = cfg.memoryGiB;
      disk = cfg.diskGiB;
      rootDisk = cfg.diskGiB;
      arch = "aarch64";
      vmType = "vz";
      nestedVirtualization = true;
      runtime = "none"; # One 150 GiB root disk; no second container-data disk.
      autoActivate = false;
      forwardAgent = false;
      sshConfig = false;
      rosetta = false;
      binfmt = false;
      portForwarder = "none";
      mountType = "virtiofs";
      mounts = [
        {
          location = secretsDir;
          mountPoint = "/etc/ci-vm-private/secrets";
          writable = false;
        }
        {
          location = hostLoadDir;
          mountPoint = "/var/lib/ci-host-load";
          writable = false;
        }
      ];
      provision = [
        {
          mode = "system"; # Lima executes system provisions on every boot.
          script = provision;
        }
      ];
    }
  );
  # Render without reading a generated store file during read-only evaluation.
  # Keep the dispatcher.sh basename expected by consumers;
  # OPS-871's runtime changes already require new dependent store paths.
  dispatcherSource = pkgs.writeText "dispatcher.sh" (
    lib.replaceStrings [ "@hostName@" ] [ cfg.hostName ] (builtins.readFile ./files/dispatcher.sh)
  );
  hostHelper = pkgs.writeText "ci-vm-host.py" (
    lib.replaceStrings
      (map builtins.toJSON [
        "@stateDir@"
        "@pidfile@"
        "@dispatcher@"
      ])
      (map builtins.toJSON [
        stateDir
        "${colimaHome}/_lima/colima-ci/ha.pid"
        "${dispatcherSource}"
      ])
      (builtins.readFile ./files/host.py)
  );
  heavyLockHelper = pkgs.writeText "ci-vm-heavy-lock.py" (
    lib.replaceStrings
      [ "@hostName@" (builtins.toJSON "@heavyLockPath@") ]
      [ cfg.hostName (builtins.toJSON cfg.heavyLockPath) ]
      (builtins.readFile ./files/heavy-lock.py)
  );
  hostLoadHelper = pkgs.writeText "ci-host-load.py" (
    lib.replaceStrings
      (map builtins.toJSON [
        "@hostLoadDir@"
        "@hostLoadStatus@"
      ])
      (map builtins.toJSON [
        hostLoadDir
        "${stateDir}/host-load.status"
      ])
      (builtins.readFile ./files/host-load.py)
  );
  dispatcher = pkgs.writeShellScriptBin "ci-vm" ''
    ${colimaEnvironment}
    export PATH=${
      lib.makeBinPath [
        pkgs.colima
        pkgs.jq
        pkgs.python3
        pkgs.openssl
      ]
    }:/usr/bin:/bin:/usr/sbin:/sbin
    export CI_VM_CONFIG=${colimaConfig}
    export CI_VM_REPOSITORIES=${reposFile}
    export CI_VM_HEAVY_LOCK_HELPER=${heavyLockHelper}
    export CI_VM_HEAVY_LOCK=${lib.escapeShellArg cfg.heavyLockPath}
    export CI_VM_HOST_HELPER=${hostHelper}
    export CI_VM_HOST_LOAD_DIR=${lib.escapeShellArg hostLoadDir}
    unset CI_VM_APP_ID CI_VM_APP_INSTALLATION_ID CI_VM_APP_KEY_FILE
    ${lib.optionalString (app.enable && appConfigured) ''
      export CI_VM_APP_ID=${toString app.appId}
      export CI_VM_APP_INSTALLATION_ID=${toString app.installationId}
      export CI_VM_APP_KEY_FILE=${lib.escapeShellArg app.privateKeyFile}
    ''}
    ${runtimeEnvironment}exec /bin/bash ${dispatcherSource} "$@"
  '';
in
{
  options.services.ciVm = {
    package = lib.mkOption {
      type = lib.types.package;
      readOnly = true;
      default = dispatcher;
      description = "The lock-respecting ci-vm operator CLI.";
    };
    enable = lib.mkEnableOption "the memory-capped Colima CI VM";
    githubApp = {
      enable = lib.mkEnableOption "GitHub App authentication for on-demand dispatcher requests";
      appId = lib.mkOption {
        type = lib.types.ints.positive;
        description = "Numeric dispatcher GitHub App ID.";
      };
      installationId = lib.mkOption {
        type = lib.types.ints.positive;
        description = "Numeric installation ID for the runner repositories.";
      };
      privateKeyFile = lib.mkOption {
        type = lib.types.strMatching "/.+";
        default = "${home}/.inspr/secrets/agents/CI_DISPATCHER_APP_KEY.env";
        description = "Absolute runtime path to the host-only raw PEM key. Never source this file.";
      };
    };
    mode = lib.mkOption {
      type = lib.types.enum [
        "on-demand"
        "always-on"
      ];
      default = "on-demand";
      description = "On-demand polls GitHub; always-on keeps the runner listening without a host GitHub token.";
    };
    pauseUntilInputIdleSeconds = lib.mkOption {
      type = lib.types.nullOr (lib.types.ints.between 1 999999);
      default = null;
      example = 1200;
      description = ''
        Accept new jobs only after the host had no keyboard, mouse or trackpad
        input for this many seconds (always-on mode). Queued jobs wait; a job
        that is already running continues. Null disables the pause.
      '';
    };
    aeonBuilderPackage = lib.mkOption {
      type = lib.types.nullOr lib.types.package;
      default =
        if config.services.aeonBuilder.enable or false then config.services.aeonBuilder.package else null;
      description = "Same-user aeon-builder CLI for the runtime interlock; automatically set when that module is enabled.";
    };
    hostName = lib.mkOption {
      type = lib.types.strMatching "[A-Za-z0-9][A-Za-z0-9_-]*";
      description = "Host identity used in runner names, labels and the shared heavy-CI lock.";
    };
    cpus = lib.mkOption {
      type = lib.types.ints.positive;
      default = 4;
      description = "CI VM vCPU count.";
    };
    memoryGiB = lib.mkOption {
      type = lib.types.ints.positive;
      default = 16;
      description = "CI VM memory in GiB.";
    };
    diskGiB = lib.mkOption {
      type = lib.types.ints.positive;
      default = 150;
      description = "CI VM root disk size in GiB.";
    };
    heavyLockPath = lib.mkOption {
      type = lib.types.str;
      default = "/Users/Shared/ci-locks/${cfg.hostName}-heavy.lock.d";
      description = "OPS-669 detail spec v1 heavy-CI lock shared with PAPP.";
    };
    repositories = lib.mkOption {
      default = { };
      description = "Private repositories, each with its own Unix user and runner service.";
      type = lib.types.attrsOf (
        lib.types.submodule (
          { name, ... }:
          {
            options = {
              repository = lib.mkOption {
                type = lib.types.strMatching "[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+";
                description = "GitHub owner/repository.";
              };
              runnerName = lib.mkOption {
                type = lib.types.strMatching "[A-Za-z0-9_-]+";
                default = "${cfg.hostName}-${name}";
              };
              labels = lib.mkOption {
                type = lib.types.listOf (lib.types.strMatching "[A-Za-z0-9_-]+");
                default = [
                  cfg.hostName
                  name
                  "kvm"
                ];
                description = "Additional labels; self-hosted, Linux and ARM64 are automatic.";
              };
            };
          }
        )
      );
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = !app.enable || appConfigured;
        message = "services.ciVm.githubApp.enable requires both githubApp.appId and githubApp.installationId.";
      }
      {
        assertion = cfg.memoryGiB >= 16;
        message = "ciVm requires at least 16 GiB for its fixed 9G Nix and 6G runner caps.";
      }
      {
        assertion = hostLoadDir != stateDir && !lib.hasPrefix "${stateDir}/" hostLoadDir;
        message = "ciVm host-load samples must remain outside the private ci-vm state tree.";
      }
      {
        assertion =
          repos != [ ] && lib.all (repo: builtins.match "[a-z][a-z0-9-]{0,23}" repo.id != null) repos;
        message = "ciVm requires repositories with safe Unix-user suffixes (1–24 lowercase letters/digits/hyphens).";
      }
      {
        assertion = lib.length (lib.unique (map (repo: repo.runnerName) repos)) == lib.length repos;
        message = "ciVm runner names must be unique.";
      }
      {
        assertion = cfg.pauseUntilInputIdleSeconds == null || cfg.mode == "always-on";
        message = "services.ciVm.pauseUntilInputIdleSeconds requires mode = \"always-on\".";
      }
    ];
    home.packages = [ dispatcher ];
    home.file.".config/ci-vm/colima.yaml".source = colimaConfig;
    home.file.".config/ci-vm/repositories.json".source = reposFile;
    home.activation.ciVmDirectories =
      lib.hm.dag.entryBetween [ "setupLaunchAgents" ] [ "writeBoundary" ]
        ''
          if [ -L ${lib.escapeShellArg hostLoadDir} ] || {
            [ -e ${lib.escapeShellArg hostLoadDir} ] && {
              [ ! -d ${lib.escapeShellArg hostLoadDir} ] || [ ! -O ${lib.escapeShellArg hostLoadDir} ]
            }
          }; then
            echo 'ci-vm: refusing unsafe host-load directory' >&2
            exit 1
          fi
          run mkdir -p ${lib.escapeShellArg logDir}
          run mkdir -p ${lib.escapeShellArg secretsDir}
          run chmod 0700 ${lib.escapeShellArg stateDir} ${lib.escapeShellArg secretsDir}
          run mkdir -p ${lib.escapeShellArg hostLoadDir}
          run chmod 0755 ${lib.escapeShellArg hostLoadDir}
        '';
    launchd.agents.ci-host-load = {
      enable = true;
      config = {
        ProgramArguments = [
          "${pkgs.python3}/bin/python3"
          "-I"
          "${hostLoadHelper}"
        ];
        # A launchd job has at most one running instance. No KeepAlive/retry loop.
        StartInterval = 15;
        RunAtLoad = true;
        StandardOutPath = "${logDir}/ci-host-load.log";
        StandardErrorPath = "${logDir}/ci-host-load.log";
      };
    };
    launchd.agents.ci-vm-dispatcher = {
      enable = true;
      config = {
        ProgramArguments = [
          "${dispatcher}/bin/ci-vm"
          "tick"
        ];
        EnvironmentVariables.HOME = home;
        ProcessType = "Standard";
        # The hostagent must survive the end of a single dispatcher poll.
        AbandonProcessGroup = true;
        StartInterval = 60;
        RunAtLoad = true;
        StandardOutPath = "${logDir}/ci-vm-dispatcher.log";
        StandardErrorPath = "${logDir}/ci-vm-dispatcher.log";
      };
    };
  };
}
