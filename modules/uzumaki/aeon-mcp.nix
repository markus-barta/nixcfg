# OPS-794: client CLIs own their config formats; never write their files here.
# Manual undo: claude mcp remove -s user aeon; codex mcp remove aeon.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.inspr.aeonMcp;
  manifest = pkgs.writeText "inspr-aeon-mcp.json" (
    builtins.toJSON {
      inherit (cfg)
        enable
        instance
        audience
        codexHomes
        ;
      command = config.home.profileDirectory + "/bin/aeon";
      path = "${pkgs.nodejs}/bin:${pkgs.coreutils}/bin";
    }
  );
  installer = pkgs.writeText "inspr-aeon-mcp.py" (builtins.readFile ./aeon-mcp.py);
in
{
  options.inspr.aeonMcp = {
    enable = lib.mkEnableOption "Aeon MCP registration in personal Claude and existing Codex homes";
    instance = lib.mkOption {
      type = lib.types.str;
      default = "ppm";
      description = "Aeon instance passed to the MCP server.";
    };
    audience = lib.mkOption {
      type = lib.types.str;
      default = "operator";
      description = "Aeon MCP audience.";
    };
    codexHomes = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ".codex" ];
      description = "Existing home-relative Codex homes to register.";
    };
  };

  # Keep the activation present when disabled so previous owned entries retire.
  config.home.activation.insprAeonMcp =
    lib.hm.dag.entryAfter
      [
        "linkGeneration"
        "installPackages"
        "updateAiClis"
      ]
      ''
        if [[ -v DRY_RUN ]]; then
          printf '%s\n' 'Would reconcile Aeon MCP registrations.'
        else
          if ! (
            umask 022
            ${pkgs.python3}/bin/python3 ${installer} "$HOME" ${manifest}
          ); then
            printf '%s\n' 'WARNING: Aeon MCP registration failed; continuing activation.' >&2
          fi
        fi
      '';
}
