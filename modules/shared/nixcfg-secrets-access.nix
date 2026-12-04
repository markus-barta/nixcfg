# OPS-846: read-only access to the private repository markus-barta/nixcfg-secrets for
# builds on this server. nixcfg reads every agenix file from it as the locked flake input
# `nixcfg-secrets`, so evaluating a host needs it once per pin (a locked flake input is then
# reused from the Nix store by every user, offline).
#
# - Activation generates a per-host ed25519 deploy key that never leaves the host. An operator
#   registers its public half (deploy_ed25519.pub) READ-ONLY on the repository.
# - /etc/gitconfig core.sshCommand is a wrapper that offers that key only when git fetches
#   markus-barta/nixcfg-secrets; any other repository runs plain ssh with the caller's own
#   configuration (for example root's hausnetz deploy key on hsb0). Nix fetches git inputs with
#   the git CLI, which honours core.sshCommand for root and mba alike.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  stateDir = "/var/lib/nixcfg-secrets-access";
  key = "${stateDir}/deploy_ed25519";
  # Pinned published host key; never trust an unauthenticated ssh-keyscan.
  # https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints
  knownHosts = pkgs.writeText "nixcfg-secrets-github-known-hosts" ''
    github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl
  '';
  # The .sh sources keep @placeholders@ so T136 can run them with stubs; here they become
  # writeShellScript (Nix's bash, syntax-checked at build time, no /usr/bin/env lookup).
  render =
    name: file: vars:
    pkgs.writeShellScript name (
      builtins.replaceStrings (map (n: "@${n}@") (builtins.attrNames vars)) (builtins.attrValues vars) (
        builtins.readFile file
      )
    );
  gitSsh = render "nixcfg-secrets-git-ssh" ./nixcfg-secrets-git-ssh.sh {
    ssh = "${pkgs.openssh}/bin/ssh";
    key = key;
    knownHosts = "${knownHosts}";
  };
  setup = render "nixcfg-secrets-access-setup" ./nixcfg-secrets-access-setup.sh {
    stateDir = stateDir;
    owner = "mba";
    sshKeygen = "${pkgs.openssh}/bin/ssh-keygen";
    comment = "nixcfg-secrets read-only ${config.networking.hostName}";
  };
in
{
  programs.git.enable = lib.mkDefault true;
  programs.git.config.core.sshCommand = "${gitSsh}";

  # Never fails activation: a missing key only blocks reading nixcfg-secrets, and the
  # build that needs it then fails with an SSH authentication error. The setup runs as
  # its own process so its errexit is not suspended by the `||` here.
  system.activationScripts.nixcfgSecretsAccess = {
    deps = [ "users" ];
    text = ''
      PATH=${lib.makeBinPath [ pkgs.coreutils ]}:$PATH ${setup} \
        || echo "WARNING: nixcfg-secrets-access: deploy key setup failed (OPS-846)" >&2
    '';
  };
}
