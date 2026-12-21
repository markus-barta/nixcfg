# OPS-905: offline evaluation of the Mac side of the agent secrets. The real modules, inert
# Home Manager surfaces, absolute fixture paths; no build and no real home.
{
  nixpkgs,
  publicSource, # locked inspr-modules
  secretsDir, # fixture with secrets.nix, secrets-pq.nix, agents/, aeon/
  home,
  tools, # one prefix whose bin/ holds age, age-keygen, coreutils and grep
  darwin ? true,
  hostname ? "mac",
}:
let
  lib = (import (nixpkgs + "/lib")).extend (
    _: _: {
      hm.dag = {
        entryAfter = after: data: {
          inherit after data;
          before = [ ];
        };
        entryBetween = before: after: data: { inherit before after data; };
      };
    }
  );
  tool = {
    outPath = tools;
    version = "1.3.2";
  };
  pkgs = {
    age = tool;
    coreutils = tool;
    findutils = tool;
    gnugrep = tool;
    stdenv.hostPlatform.isDarwin = darwin;
  };
  module = name: publicSource + "/modules/home-manager/${name}.nix";
  evaluated = lib.evalModules {
    specialArgs = {
      inherit pkgs hostname secretsDir;
      secretPath = rel: "${secretsDir}/${rel}";
      inputs.inspr-modules.homeManagerModules = lib.genAttrs [
        "agent-secrets"
        "devenv-direnv-fix"
        "git-identity"
        "git-atelier-credentials"
        "inspr-cli"
      ] module;
    };
    modules = [
      ../modules/shared/markus-defaults.nix
      ../modules/uzumaki/aeon.nix
      (
        { config, ... }:
        {
          options = {
            home = {
              homeDirectory = lib.mkOption { default = home; };
              activation = lib.mkOption { type = lib.types.attrsOf lib.types.attrs; };
            };
            assertions = lib.mkOption { type = lib.types.listOf lib.types.attrs; };
          };
          config = {
            _module.check = false;
            inspr.secrets.agents.enable = true;
            nixcfg.homePqAgeIdentity.enable = true;
            uzumaki.aeon.consumerKeys = {
              enable = true;
              names = [ "worker" ];
              nativeIdentityFiles = [ config.nixcfg.homePqAgeIdentity.identityPath ];
            };
          };
        }
      )
    ];
  };
  inherit (evaluated) config options;
in
{
  supported = options.inspr.secrets.agents ? nativeIdentityFiles;
  failed = map (a: a.message) (builtins.filter (a: !a.assertion) config.assertions);
  requireFiles = config.inspr.secrets.agents.requireFiles;
  agentIdentities = config.inspr.secrets.agents.nativeIdentityFiles or [ ];
  activation = lib.getAttrs [
    "homePqAgeIdentity"
    "materializeAgentSecrets"
    "materializeAeonConsumerKeys"
  ] config.home.activation;
}
