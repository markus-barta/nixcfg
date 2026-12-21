# JOED-149 — manual, paper-only. Decision Desk 3e2013c6-1509-4e8f-834f-e67e866e0edd.
# OPS provisioning on hsb0, before the first manual start
# 1. hsb0 enables nixcfg.joedeskChain for the dedicated joedesk-chain user and group.
#    flake.lock's nixpkgs node (gh 2.101.0) and root input nixpkgs_7 (gh 2.105.0)
#    both support gh api (including --paginate --slurp), gh pr list, gh pr view,
#    gh pr create and gh run download. Only the synchronous REST merge endpoint
#    is used, with the verified head SHA. It cannot put a PR in a merge queue.
#    These cover all chain operations. ghPackage remains overridable.
# 2. Final fine-grained PAT for markus-barta/joedesk and markus-barta/nixcfg ONLY
#    Contents R/W, Pull requests R/W, Actions R, Administration R, Metadata R
#    Contents covers Git fetch/push, refs, branches, files, tarballs and the
#    merge PUT. Pull requests covers PR discovery, commit associations, views,
#    queue state and creation. Actions reads runs, attempt jobs and artifacts.
#    Administration reads classic protection. Metadata reads repository settings,
#    active branch rules and rulesets. GET /user needs no account permissions.
#    Set githubTokenFile to the root-only runtime agenix path as a string.
#    Nix store paths are rejected. LoadCredential makes github-token readable
#    by orchestration, including the gh wrapper and HTTPS Git helper.
#    Sandboxed build/test processes cannot read it.
# 3. Repository settings on BOTH repos: protect main with at least one required
#    status check and strict up-to-date branches. Enforce for admins, with no
#    bypass for the service identity. Use classic protection with no bypass
#    allowances or an active strict ruleset with visible, empty bypass_actors.
#    If GitHub hides that list, configure classic protection. Never grant write
#    access to rulesets. Disable merge queues, allow merge commits and leave
#    auto-merge off on the chain PRs. Both merges are synchronous REST PUTs.
# 4. Disko declares zroot/joedesk-chain with noauto,nofail. Boot and switch
#    can precede provisioning. A manual start requests the mount through
#    RequiresMountsFor and requires a real mountpoint. On a live host,
#    stop all instances, check that the dataset is absent and the mountpoint
#    is empty. Preserve any existing state offline first. Do not rerun disko.
#    zfs create -o quota=20G -o mountpoint=legacy -o com.sun:auto-snapshot=false zroot/joedesk-chain
#    mkdir -p /var/lib/joedesk-chain
#    mount -t zfs zroot/joedesk-chain /var/lib/joedesk-chain
#    Verify the mount and quota before restoring state. Rerun
#    systemd-tmpfiles --create --prefix=/var/lib/joedesk-chain after mounting.
#    A separate filesystem of at most 20 GiB with at least 4 GiB available
#    after scratch cleanup is required. Keep jobs, logs and clones on it.
#    At startup the pool's root dataset must have at least the chain's
#    remaining quota (quota minus used) plus poolReserveBytes (20 GiB by
#    default) available. This check does not reserve space during the run.
# 5. As joedesk-chain, provision full (non-shallow, unfiltered) HTTPS clones
#    under /var/lib/joedesk-chain/repos/{joedesk,nixcfg}. Each origin must be
#    https://github.com/markus-barta/<repo> (optional .git suffix), identical
#    for fetch and push. Set
#    git config --local user.name and git config --local user.email to the
#    approved identity in each clone. No gh login, saved credentials or hooks.
# 6. In /var/lib/joedesk-chain/jobs seed r<prevRelease>-chain.status with a
#    verified final line "STATE LIVE YYMMDDhhmmss.0.0 YYYY-MM-DD HH:MM:SS CET"
#    (or CEST, Europe/Vienna). The service must be able to read it.
#    Install r<N>.json as root:joedesk-chain 0640 under /etc/joedesk-chain
#    (manifestDir, root:joedesk-chain 0750), for example
#    {"release":70,"prevRelease":69,"mergeSha":"<40 hex digits>","summary":"Paper trades"}
# 7. Start with systemctl start --no-block jd-chain@<N>. Follow jobs/r<N>-chain.status
#    and journalctl -u jd-chain@<N>. A status file blocks replay. When OPS frees
#    main for this pin, install r<N>-nixcfg-main-free.flag alongside the
#    manifest (root:joedesk-chain 0640). The flag must be empty. Any content
#    invalidates approval. Remove it to revoke or after use.
#    With opsMailboxUrl unset, handle OPS_SWITCH_MANUAL separately, verify
#    /joe/healthz and append the verified STATE LIVE line.
# 8. The oneshot has a 24h start timeout, CPUQuota=100%, CPUWeight=20,
#    MemoryHigh=1536M, MemoryMax=2G, TasksMax=256, Nice=10, idle I/O and
#    LimitCORE=0. The default OPS approval wait is 1800 seconds.
# 9. After failure, confirm the unit is stopped, withdraw the flag, inspect the
#    journal, status and builder logs, and reconcile both PRs, main SHAs and
#    any OPS request before retrying. Never replay a completed merge. Only
#    when safe to restart from the manifest, archive the logs and move the
#    failed jobs/r<N>-chain.status aside, fix the cause and start manually.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixcfg.joedeskChain;
  home = "/var/lib/joedesk-chain";
  mailbox = "http://100.64.0.6:8471/v1/messages";
  locked = "${pkgs.util-linux}/bin/flock --nonblock --no-fork ${home}/state/chain.lock";
  storage = "${locked} ${pkgs.python3}/bin/python3 -I ${scripts}/bin/lib/storage.py";
  # Match JoeDesk test/package-lock.json. Only Nix fetches this dependency.
  yamlTarball = pkgs.fetchurl {
    url = "https://registry.npmjs.org/yaml/-/yaml-2.9.1.tgz";
    hash = "sha512-3NxN8+78OdzbT7C/WjGsyfPAtJaN3FNDsWxv7Y7mcDsT/oOmgW8BpyQQFFBnvZE3j9Y2Sdz1ULFLezL7Eb2yFw==";
  };
  # Vendored from the 1221 JoeDesk builders. Only this package supplies code
  # to the service. In particular there is no per-release shell template.
  scripts = pkgs.runCommand "joedesk-chain" { } ''
    mkdir -p "$out/bin"
    cp -R ${./bin}/. "$out/bin/"
    chmod -R u+w "$out/bin"
    substituteInPlace "$out/bin/lib/manifest.py" \
      --replace-fail '@manifestDir@' ${lib.escapeShellArg cfg.manifestDir}
    substituteInPlace "$out/bin/lib/storage.py" \
      --replace-fail '@zfs@' ${config.boot.zfs.package}/sbin/zfs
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
      type = lib.types.nullOr lib.types.externalPath;
      default = null;
      description = ''
        Absolute runtime path string outside the Nix store for a fine-grained
        PAT restricted to markus-barta/joedesk and markus-barta/nixcfg only.
        Grant Contents R/W, Pull requests R/W, Actions R, Administration R,
        Metadata R. No other permissions.
        With null the unit is installed but every fresh start fails closed.
      '';
    };
    poolReserveBytes = lib.mkOption {
      type = lib.types.ints.unsigned;
      default = 20 * 1024 * 1024 * 1024;
      description = "Bytes the ZFS pool must have available at startup beyond the chain's remaining dataset quota.";
    };
    ghPackage = lib.mkOption {
      type = lib.types.package;
      default = pkgs.gh;
      defaultText = lib.literalExpression "pkgs.gh";
      description = "GitHub CLI for the chain. The pinned pkgs.gh supports all required commands.";
    };
    manifestDir = lib.mkOption {
      type = lib.types.str;
      default = "/etc/joedesk-chain";
      description = "Dedicated root-owned directory for data-only r<N>.json manifests, outside service-writable state.";
    };
    opsHoldTimeout = lib.mkOption {
      type = lib.types.ints.positive;
      default = 1800;
      description = "Seconds to wait for the release-specific OPS approval before pin CI.";
    };
    opsMailboxUrl = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = ''
        Only the unauthenticated tailnet endpoint ${mailbox} is allowed.
        Null records OPS_SWITCH_MANUAL without a request. Future authentication
        must use a separate runtime LoadCredential.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = cfg.opsMailboxUrl == null || cfg.opsMailboxUrl == mailbox;
        message = "nixcfg.joedeskChain.opsMailboxUrl must be null or exactly ${mailbox}.";
      }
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
      shell = "${pkgs.shadow}/bin/nologin";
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
      unitConfig = {
        ConditionPathExists = "!${home}/jobs/r%i-chain.status";
        RequiresMountsFor = home;
        # Check in the manager before ReadWritePaths creates a bind mount.
        AssertPathIsMountPoint = home;
      };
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
        JD_YAML_TARBALL = yamlTarball;
        JD_OPS_HOLD_TIMEOUT = toString cfg.opsHoldTimeout;
        JD_STATE_DIR = "${home}/state";
        JD_TMP_ROOT = "${home}/tmp";
        JD_OPS_MAILBOX_URL = if cfg.opsMailboxUrl == null then "" else mailbox;
        GIT_CONFIG_GLOBAL = "/dev/null";
        GIT_CONFIG_NOSYSTEM = "1";
        GIT_ALLOW_PROTOCOL = "https";
        GH_CONFIG_DIR = pkgs.emptyDirectory;
        GH_NO_UPDATE_NOTIFIER = "1";
        GH_PROMPT_DISABLED = "1";
      };
      serviceConfig = {
        Type = "oneshot";
        TimeoutStartSec = "24h";
        User = "joedesk-chain";
        Group = "joedesk-chain";
        WorkingDirectory = "${home}/jobs";
        # A competing instance can reach ExecStopPost even if its start
        # failed to acquire the lock. Never sweep a running builder's files.
        ExecStartPre = "${storage} prepare ${toString cfg.poolReserveBytes}";
        ExecStart = "${locked} ${scripts}/bin/jd-chain-run %i";
        ExecStopPost = "${storage} cleanup";
        Restart = "no";
        CPUQuota = "100%";
        CPUWeight = 20;
        MemoryHigh = "1536M";
        MemoryMax = "2G";
        TasksMax = 256;
        Nice = 10;
        IOSchedulingClass = "idle";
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
        ReadOnlyPaths = [
          cfg.manifestDir
          "/sys"
        ];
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
        # libzfs opens the control device read/write even for 'zfs list'.
        BindPaths = [ "-/dev/zfs" ];
        DeviceAllow = [ "/dev/zfs rw" ];
        LockPersonality = true;
        CapabilityBoundingSet = "";
        NoNewPrivileges = true;
        # ProtectKernelTunables masks /proc/sys, /proc/irq, etc. On Linux
        # 6.12 that makes a nested user namespace's procfs mount fail with
        # EPERM. Keep /sys read-only and the service unprivileged. bwrap
        # mounts a private PID namespace's /proc so same-UID host processes
        # and their /proc/<pid>/root/run/credentials remain unreachable.
        ProtectKernelTunables = false;
        ProtectKernelModules = true;
        ProtectControlGroups = true;
        RestrictSUIDSGID = true;
        LimitCORE = 0;
      };
    };
  };
}
