# JOED-149 — manual, paper-only. Decision Desk 3e2013c6-1509-4e8f-834f-e67e866e0edd.
# OPS provisions full clones in repos/{joedesk,nixcfg} with HTTPS origins, local
# Git identities and no stored credentials. Seed jobs/r<prevRelease>-chain.status
# with verified "STATE LIVE <version> YYYY-MM-DD HH:MM:SS CET" (or CEST) evidence.
# Install r<N>.json as root:joedesk-chain 0640 in manifestDir, for example
# {"release":70,"prevRelease":69,"mergeSha":"<40 hex digits>","summary":"Paper trades"}
# Start manually with systemctl start jd-chain@<N>. Async callers can use
# systemctl start --no-block jd-chain@<N> and check jobs/r<N>-chain.status
# and journalctl -u jd-chain@<N>. A status file blocks replay. OPS controls
# jobs/nixcfg-main-free.flag during the pin hold. For OPS_SWITCH_MANUAL, switch
# separately, verify /joe/healthz and append the verified STATE LIVE line.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixcfg.joedeskChain;
  home = "/var/lib/joedesk-chain";
  # Vendored from the 1221 JoeDesk builders. Only this package supplies code
  # to the service. In particular there is no per-release shell template.
  scripts = pkgs.runCommand "joedesk-chain" { } ''
    mkdir -p "$out/bin"
    cp -R ${./bin}/. "$out/bin/"
    chmod -R u+w "$out/bin"
    substituteInPlace "$out/bin/lib/manifest.py" \
      --replace-fail '@manifestDir@' ${lib.escapeShellArg cfg.manifestDir}
    patchShebangs "$out/bin"
  '';

  gh = pkgs.writeShellScript "jd-gh" ''
    set -eu
    token=$(<"''${CREDENTIALS_DIRECTORY:?}/github-token")
    [[ -n $token && $token != *[[:space:]]* ]] || exit 1
    GH_TOKEN="$token" exec ${lib.getExe cfg.ghPackage} "$@"
  '';

  # Git invokes helpers for get, store and erase. Never persist credentials
  # or rely on Git's URL matching alone to choose the recipient.
  gitCredential = pkgs.writeShellScript "jd-git-credential" ''
    set -eu
    [[ $1 == get ]] || exit 0
    protocol=""
    host=""
    while IFS= read -r line && [[ -n $line ]]; do
      case $line in
        protocol=*) protocol=''${line#*=} ;;
        host=*) host=''${line#*=} ;;
      esac
    done
    [[ $protocol == https && $host == github.com ]] || exit 0
    token=$(<"''${CREDENTIALS_DIRECTORY:?}/github-token")
    [[ -n $token && $token != *[[:space:]]* ]] || exit 1
    printf 'username=x-access-token\npassword=%s\n\n' "$token"
  '';
in
{
  options.nixcfg.joedeskChain = {
    enable = lib.mkEnableOption "manual JoeDesk paper release chain";
    githubTokenFile = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      description = ''
        Runtime path for a fine-grained PAT restricted to markus-barta/joedesk
        and markus-barta/nixcfg. Contents (read/write), Pull requests (read/write),
        Actions/Checks/Statuses (read-only). No Actions write, no Workflows write.
        With null the unit is installed but every fresh start fails closed.
      '';
    };
    ghPackage = lib.mkOption {
      type = lib.types.package;
      default = pkgs.gh;
      defaultText = lib.literalExpression "pkgs.gh";
      description = "GitHub CLI. Override for the builders' gh >= 2.107 requirement before use with older pins (2.101.0 or 2.105.0).";
    };
    manifestDir = lib.mkOption {
      type = lib.types.str;
      default = "/etc/joedesk-chain";
      description = "Dedicated root-owned directory for data-only r<N>.json manifests, outside service-writable state.";
    };
    opsMailboxUrl = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Approved OPS message endpoint. The local mailbox admits only external tailnet peers. Null records OPS_SWITCH_MANUAL without a request.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion =
          builtins.match "/(etc|var/lib)/[a-zA-Z0-9_-]+(/[a-zA-Z0-9_-]+)*" cfg.manifestDir != null
          && !lib.hasPrefix "${home}/" "${cfg.manifestDir}/";
        message = "Use a dedicated manifestDir under /etc or /var/lib outside the joedesk-chain state tree.";
      }
    ];

    users.groups.joedesk-chain = { };
    users.users.joedesk-chain = {
      isSystemUser = true;
      group = "joedesk-chain";
      inherit home;
      createHome = false;
    };

    systemd.tmpfiles.rules = [
      "d ${home} 0700 joedesk-chain joedesk-chain - -"
      "d ${home}/repos 0700 joedesk-chain joedesk-chain - -"
      "d ${home}/state 0700 joedesk-chain joedesk-chain - -"
      "d ${home}/tmp 0700 joedesk-chain joedesk-chain - -"
      "d ${home}/jobs 0700 joedesk-chain joedesk-chain - -"
      "d ${cfg.manifestDir} 0750 root joedesk-chain - -"
      "z ${cfg.manifestDir}/r[0-9]*.json 0640 root joedesk-chain - -"
    ];

    systemd.services."jd-chain@" = {
      description = "JoeDesk paper release chain r%i";
      restartIfChanged = false;
      unitConfig.ConditionPathExists = "!${home}/jobs/r%i-chain.status";
      path = lib.mkForce [
        pkgs.bash
        pkgs.bubblewrap
        pkgs.coreutils
        pkgs.curl
        pkgs.git
        pkgs.gnugrep
        pkgs.gnused
        pkgs.gnutar
        pkgs.jq
        config.nix.package
        pkgs.nodejs
        pkgs.python3
        pkgs.util-linux
      ];
      environment = {
        HOME = home;
        TZ = "Europe/Vienna";
        JD_GH = gh;
        JD_GIT_CREDENTIAL_HELPER = gitCredential;
        JD_JOEDESK_DIR = "${home}/repos/joedesk";
        JD_NIXCFG_DIR = "${home}/repos/nixcfg";
        JD_STATE_DIR = "${home}/state";
        JD_TMP_ROOT = "${home}/tmp";
        JD_OPS_MAILBOX_URL = if cfg.opsMailboxUrl == null then "" else cfg.opsMailboxUrl;
        NIX_PATH = "nixpkgs=${pkgs.path}";
        GIT_CONFIG_GLOBAL = "/dev/null";
        GIT_CONFIG_NOSYSTEM = "1";
        GIT_ALLOW_PROTOCOL = "https";
        GH_CONFIG_DIR = pkgs.emptyDirectory;
        GH_NO_UPDATE_NOTIFIER = "1";
        GH_PROMPT_DISABLED = "1";
      };
      serviceConfig = {
        Type = "oneshot";
        User = "joedesk-chain";
        Group = "joedesk-chain";
        WorkingDirectory = "${home}/jobs";
        ExecStart = "${pkgs.util-linux}/bin/flock --nonblock --no-fork ${home}/state/chain.lock ${scripts}/bin/jd-chain-run %i";
        Restart = "no";
        UnsetEnvironment = [
          "GH_TOKEN"
          "GITHUB_TOKEN"
          "BASH_ENV"
        ];
        LoadCredential = lib.optional (
          cfg.githubTokenFile != null
        ) "github-token:${toString cfg.githubTokenFile}";
        StateDirectory = "joedesk-chain";
        StateDirectoryMode = "0700";
        ReadWritePaths = [ home ];
        ReadOnlyPaths = [ cfg.manifestDir ];
        InaccessiblePaths = [
          "-/run/agenix"
          "-/run/secrets"
          "-/var/run/docker.sock"
        ];
        UMask = "0077";
        ProtectSystem = "strict";
        ProtectHome = true;
        PrivateTmp = true;
        PrivateDevices = true;
        LockPersonality = true;
        CapabilityBoundingSet = "";
        NoNewPrivileges = true;
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectControlGroups = true;
        RestrictSUIDSGID = true;
        LimitCORE = 0;
      };
    };
  };
}
