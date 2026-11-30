# OPS-794: pinned module-system evaluation; no builds or real home access.
{
  nixpkgs,
  enabled ? null,
  host ? null,
}:
let
  lib = (import (nixpkgs + "/lib")).extend (
    _: _: {
      hm.dag.entryAfter = after: data: { inherit after data; };
    }
  );
  pkgs = {
    python3 = "/fixture/python3";
    nodejs = "/fixture/node";
    coreutils = "/fixture/coreutils";
    writeText = name: text: "OPS794_ASSET_${name}_BEGIN\n${text}OPS794_ASSET_${name}_END";
  };
  evaluated = lib.evalModules {
    specialArgs = { inherit pkgs; };
    modules = [
      ../modules/uzumaki/aeon-mcp.nix
      {
        options.home = {
          activation = lib.mkOption { type = lib.types.attrsOf lib.types.attrs; };
          homeDirectory = lib.mkOption { default = "/fixture/home"; };
          profileDirectory = lib.mkOption { default = "/fixture/profile"; };
        };
      }
    ]
    ++ lib.optional (enabled != null) { inspr.aeonMcp.enable = enabled; }
    ++ lib.optional (host != null) (
      { config, ... }:
      {
        config = {
          _module.check = false;
        }
        // builtins.removeAttrs (import (../hosts + "/${host}/home.nix") {
          inherit config pkgs lib;
          inputs = { };
        }) [ "imports" ];
      }
    );
  };
in
{
  inherit (evaluated.config.inspr) aeonMcp;
  activation = evaluated.config.home.activation.insprAeonMcp;
}
