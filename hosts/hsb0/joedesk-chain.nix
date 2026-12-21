# JOED-149 — Decision Desk 3e2013c6-1509-4e8f-834f-e67e866e0edd
# Paper-only, manual start with systemctl start jd-chain@<N> after staging a fresh
# r<N>-chain.sh beside bin/ and the previous release's status file. A status
# file blocks replay and the shared lock excludes concurrent releases.
#
# OPS must supply /home/mba/.config/jd-driver.env (0600). Set JD_JOEDESK_DIR
# and JD_NIXCFG_DIR to absolute local clone paths and JD_TMP_ROOT to a writable
# scratch directory. Set JD_GH to the absolute path of gh >= 2.107 as required
# by the builders (the current nixpkgs pin supplies 2.105). Leave PATH intact.
# JD_STATE_DIR defaults to ~/.local/state/jd-driver. No new agenix secret.
#
# hsb0 currently has no active GitHub PAT for markus-barta/{joedesk,nixcfg}.
# Before starting, configure mba's Git identity, noninteractive Git and gh
# access (including PR merges and CI reruns) and Nix access to the JoeDesk input.
# agent-mailbox (100.64.0.6:8471) currently admits only external tailnet peers,
# so the local OPS switch request needs an approved delivery route.
{
  config,
  lib,
  pkgs,
  ...
}:
{
  systemd.services."jd-chain@" = {
    description = "JoeDesk release chain r%i";
    unitConfig.ConditionPathExists = "!/home/mba/joedesk-jobs/r%i-chain.status";

    # Keep one explicit toolset for the waiter, jd-release and jd-pin.
    path = lib.mkForce [
      pkgs.bash
      pkgs.coreutils
      pkgs.curl
      pkgs.gh
      pkgs.git
      pkgs.gnugrep
      pkgs.gnused
      pkgs.jq
      config.nix.package
      pkgs.nodejs
      pkgs.python3
      pkgs.util-linux
    ];

    serviceConfig = {
      Type = "exec";
      User = "mba";
      Group = config.users.users.mba.group;
      WorkingDirectory = "/home/mba/joedesk-jobs";
      EnvironmentFile = "/home/mba/.config/jd-driver.env";
      Environment = [ "TZ=Europe/Vienna" ];
      ExecStart = "${pkgs.util-linux}/bin/flock --nonblock --no-fork .jd-chain.lock ${pkgs.bash}/bin/bash ./r%i-chain.sh";
      Restart = "no";
      UMask = "0077";

      # Keep mba's checkouts, user config, caches and the Nix daemon accessible.
      CapabilityBoundingSet = "";
      NoNewPrivileges = true;
      ProtectSystem = "full";
      PrivateTmp = true;
      ProtectKernelTunables = true;
      ProtectKernelModules = true;
      ProtectControlGroups = true;
      RestrictSUIDSGID = true;
      LimitCORE = 0;
    };
  };
}
