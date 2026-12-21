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
        }
      ];
    };
  disabled = (evaluate { }).config;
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
    githubTokenFile:
    let
      system = evaluate {
        enable = true;
        inherit githubTokenFile;
      };
      cfg = system.config;
      user = cfg.users.users.joedesk-chain;
      service = cfg.systemd.services."jd-chain@";
      unit = cfg.systemd.units."jd-chain@.service".text;
      lib = import <nixpkgs/lib>;
      lines = lib.splitString "\n" unit;
      credentials = builtins.filter (lib.hasPrefix "LoadCredential=") lines;
    in
    assert user.isSystemUser && !user.createHome && user.extraGroups == [ ];
    assert user.group == "joedesk-chain" && user.home == "/var/lib/joedesk-chain";
    assert user.shell == "${system.pkgs.shadow}/bin/nologin";
    assert cfg.users.groups ? joedesk-chain;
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
      "ConditionPathExists=!/var/lib/joedesk-chain/jobs/r%i-chain.status"
      "Environment=\"JD_OPS_MAILBOX_URL=\""
    ];
    assert lib.hasInfix "/bin/jd-chain-run %i" unit;
    assert lib.hasInfix "/bin/flock --nonblock --no-fork /var/lib/joedesk-chain/state/chain.lock " unit;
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
assert !(disabled.systemd.services ? "jd-chain@" || disabled.users.users ? joedesk-chain);
assert !(mailboxRejected null);
assert !(mailboxRejected "https://ops.barta.cm/messages");
assert !(mailboxRejected "http://ops:8080/v1/paper-desk");
assert builtins.all mailboxRejected [
  "https://user@ops.barta.cm/messages"
  "https://ops.barta.cm/messages@extra"
  "https://ops.barta.cm/messages?token=example"
  "https://ops.barta.cm/messages#fragment"
  "https://ops.barta.cm/messages with spaces"
  "https://ops.barta.cm/messages\n"
  "https://ops.barta.cm/\t"
  "file:///messages"
];
{
  withoutCredential = render null;
  withCredential = render /run/agenix/example-token;
}
