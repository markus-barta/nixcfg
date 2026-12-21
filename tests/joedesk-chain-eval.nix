# nix eval --impure --json --file tests/joedesk-chain-eval.nix
# Render the real NixOS template without building hsb0 or opening credentials.
let
  evaluate =
    settings:
    import <nixpkgs/nixos/lib/eval-config.nix> {
      system = "x86_64-linux";
      modules = [
        ../modules/joedesk-chain
        {
          system.stateVersion = "24.05";
          nixcfg.joedeskChain = settings;
          # Mirror Disko's legacy zfs_fs mapping in this standalone NixOS test.
          fileSystems.${dataset.mountpoint} = {
            device = "zroot/joedesk-chain";
            fsType = "zfs";
            options = dataset.mountOptions;
          };
        }
      ];
    };
  disabled = (evaluate { }).config;
  mailbox = "http://100.64.0.6:8471/v1/messages";
  disk = import ../hosts/hsb0/disk-config.zfs.nix { lib = import <nixpkgs/lib>; };
  dataset = disk.disko.devices.zpool.zroot.datasets.joedesk-chain;
  mailboxRejected =
    opsMailboxUrl:
    let
      system = evaluate {
        enable = true;
        inherit opsMailboxUrl;
      };
    in
    system.lib.any (
      a: !a.assertion && system.lib.hasPrefix "nixcfg.joedeskChain.opsMailboxUrl" a.message
    ) system.config.assertions;
  render =
    githubTokenFile: opsMailboxUrl:
    let
      system = evaluate {
        enable = true;
        inherit githubTokenFile opsMailboxUrl;
      };
      cfg = system.config;
      user = cfg.users.users.joedesk-chain;
      tokenType = system.options.nixcfg.joedeskChain.githubTokenFile.type;
      service = cfg.systemd.services."jd-chain@";
      unit = cfg.systemd.units."jd-chain@.service".text;
      lib = import <nixpkgs/lib>;
      lines = lib.splitString "\n" unit;
      credentials = builtins.filter (lib.hasPrefix "LoadCredential=") lines;
      locked = "${system.pkgs.util-linux}/bin/flock --nonblock --no-fork /var/lib/joedesk-chain/state/chain.lock";
      storageHook =
        key: action:
        lib.any (
          line:
          lib.hasPrefix "${key}=${locked} ${system.pkgs.python3}/bin/python3 -I /nix/store/" line
          && lib.hasSuffix "/bin/lib/storage.py ${action}" line
        ) lines;
    in
    assert user.isSystemUser && !user.createHome && user.extraGroups == [ ];
    assert user.group == "joedesk-chain" && user.home == "/var/lib/joedesk-chain";
    assert user.shell == "${system.pkgs.shadow}/bin/nologin";
    assert cfg.users.groups ? joedesk-chain;
    # Coerce the derivation to a string so this exercises the store prefix check.
    assert !(tokenType.check (toString (system.pkgs.writeText "example-token" "")));
    assert lib.all (option: builtins.elem option cfg.fileSystems."/var/lib/joedesk-chain".options) [
      "noauto"
      "nofail"
    ];
    assert service.wantedBy == [ ] && service.requiredBy == [ ];
    assert !(service.environment ? GH_TOKEN || service.environment ? GITHUB_TOKEN);
    # T100 imports <nixpkgs> only for --prove-current, outside the chain.
    assert !(service.environment ? NIX_PATH);
    # A path interpolation would add a direct source reference to this set.
    assert lib.all (lib.hasSuffix ".drv") (builtins.attrNames (builtins.getContext unit));
    assert
      !(lib.any (s: lib.hasInfix s unit) [
        "NIX_PATH="
        "nixpkgs=/nix/store/"
        "GH_TOKEN="
        "GITHUB_TOKEN="
        "EnvironmentFile="
        "/home/"
      ]);
    assert lib.all (s: builtins.elem s lines) [
      "Type=oneshot"
      "TimeoutStartSec=24h"
      "X-RestartIfChanged=false"
      "User=joedesk-chain"
      "Group=joedesk-chain"
      "ProtectSystem=strict"
      "ProtectHome=true"
      "PrivateTmp=true"
      "PrivateDevices=true"
      "BindPaths=-/dev/zfs"
      "DeviceAllow=/dev/zfs rw"
      "LockPersonality=true"
      "CapabilityBoundingSet="
      "NoNewPrivileges=true"
      "ProtectKernelTunables=false"
      "ReadOnlyPaths=/sys"
      "CPUQuota=100%"
      "CPUWeight=20"
      "MemoryHigh=1536M"
      "MemoryMax=2G"
      "TasksMax=256"
      "Nice=10"
      "IOSchedulingClass=idle"
      "Environment=\"JD_OPS_HOLD_TIMEOUT=1800\""
      "ProtectKernelModules=true"
      "ProtectControlGroups=true"
      "RestrictSUIDSGID=true"
      "LimitCORE=0"
      "UMask=0077"
      "StateDirectory=joedesk-chain"
      "StateDirectoryMode=0700"
      "ReadWritePaths=/var/lib/joedesk-chain"
      "ReadOnlyPaths=/etc/joedesk-chain"
      "RequiresMountsFor=/var/lib/joedesk-chain"
      "AssertPathIsMountPoint=/var/lib/joedesk-chain"
      "ConditionPathExists=!/var/lib/joedesk-chain/jobs/r%i-chain.status"
      "Environment=\"JD_OPS_MAILBOX_URL=${if opsMailboxUrl == null then "" else mailbox}\""
    ];
    assert storageHook "ExecStartPre" "prepare 21474836480";
    assert storageHook "ExecStopPost" "cleanup";
    assert lib.any (
      line: lib.hasPrefix "ExecStart=${locked} " line && lib.hasSuffix "/bin/jd-chain-run %i" line
    ) lines;
    assert lib.hasInfix "JD_YAML_TARBALL=/nix/store/" unit;
    assert lib.hasInfix "JD_GH=/nix/store/" unit;
    assert lib.hasInfix "JD_GIT_CREDENTIAL_HELPER=/nix/store/" unit;
    assert
      credentials
      == lib.optional (githubTokenFile != null) "LoadCredential=github-token:/run/agenix/example-token";
    assert lib.all (rule: builtins.elem rule cfg.systemd.tmpfiles.rules) (
      [
        "d /etc/joedesk-chain 0750 root joedesk-chain - -"
        "z /etc/joedesk-chain/r[0-9]*.json 0640 root joedesk-chain - -"
      ]
      ++ map (dir: "d /var/lib/joedesk-chain/${dir} 0700 joedesk-chain joedesk-chain - -") [
        "repos"
        "state"
        "tmp"
        "jobs"
      ]
    );
    unit;
in
assert dataset.type == "zfs_fs" && dataset.mountpoint == "/var/lib/joedesk-chain";
assert dataset.options.mountpoint == "legacy" && dataset.options.quota == "20G";
assert dataset.options."com.sun:auto-snapshot" == "false";
assert !(disabled.systemd.services ? "jd-chain@" || disabled.users.users ? joedesk-chain);
assert !(mailboxRejected null);
assert !(mailboxRejected mailbox);
assert builtins.all mailboxRejected [
  "http://100.64.0.6:8471/v1/example-token/messages"
  "http://100.64.0.6:8471/example-token/v1/messages"
  "${mailbox}/example-token"
  "${mailbox}/"
  "${mailbox}?token=example"
  "${mailbox}#fragment"
  "${mailbox}\n"
  "http://user@100.64.0.6:8471/v1/messages"
  "http://100.64.0.6:8472/v1/messages"
  "http://100.64.0.7:8471/v1/messages"
  "https://100.64.0.6:8471/v1/messages"
  "https://ops.barta.cm/messages"
  ""
  "file:///messages"
];
{
  withoutCredential = render null null;
  withCredential = render "/run/agenix/example-token" mailbox;
}
