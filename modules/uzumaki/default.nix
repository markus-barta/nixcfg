# ╔══════════════════════════════════════════════════════════════════════════════╗
# ║                   Uzumaki Module - Entry Point                               ║
# ╚══════════════════════════════════════════════════════════════════════════════╝
#
# The "son of hokage" - builds on hokage's infrastructure to add personalized
# tooling and theming. Hokage handles heavy lifting (user management, system
# setup); Uzumaki adds the personal touch (fish functions, per-host themes).
#
# Usage (NixOS):
#   imports = [ ../../modules/uzumaki ];
#   uzumaki = {
#     enable = true;
#     role = "server";  # or "desktop"
#   };
#
# Usage (macOS Home Manager):
#   imports = [ ../../modules/uzumaki ];
#   uzumaki = {
#     enable = true;
#     role = "workstation";
#   };
#
# Features:
#   - Fish functions: pingt, stress, helpfish, hostcolors, hostsecrets, sourcefish
#   - Zellij terminal multiplexer
#   - StaSysMo system monitoring (default on; opt out via uzumaki.stasysmo.enable)
#   - Role-based defaults (server/desktop/workstation)
#
{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.uzumaki;

  # Import fish configuration (consolidated into uzumaki)
  fishModule = import ./fish;
  fishFunctions = fishModule.functions;

  # Import theme palettes (used for starship + host identity colors)

  # ════════════════════════════════════════════════════════════════════════════
  # Generate function list for helpfish from functions.nix
  # ════════════════════════════════════════════════════════════════════════════
  # Extract function data (name + description) from all functions
  # This is used to auto-populate helpfish - no manual updates needed!
  helpfishFunctionList = lib.concatStringsSep "\n" (
    lib.mapAttrsToList (
      name: def: ''printf " $color_func%-12s$color_reset %-58s\n" "${name}" "${def.description}"''
    ) fishFunctions
  );

  # ════════════════════════════════════════════════════════════════════════════
  # Convert function definitions to inline Fish functions for interactiveShellInit
  # ════════════════════════════════════════════════════════════════════════════
  mkFishFunction = name: def: ''
    function ${name} --description '${def.description}'${
      lib.optionalString (def ? wraps) " --wraps ${lib.escapeShellArg def.wraps}"
    }
      ${def.body}
    end
  '';

  # Build the fish init string based on enabled functions
  fishInitFunctions = lib.concatStrings (
    lib.optional cfg.fish.functions.just (mkFishFunction "just" fishFunctions.just)
    ++ lib.optional cfg.fish.functions.pingt (mkFishFunction "pingt" fishFunctions.pingt)
    ++ lib.optional cfg.fish.functions.sourcefish (mkFishFunction "sourcefish" fishFunctions.sourcefish)
    ++ lib.optional cfg.fish.functions.stress (mkFishFunction "stress" fishFunctions.stress)
    ++ lib.optional cfg.fish.functions.stasysmod (mkFishFunction "stasysmod" fishFunctions.stasysmod)
    ++ lib.optional cfg.fish.functions.hostcolors (mkFishFunction "hostcolors" fishFunctions.hostcolors)
    ++ lib.optional cfg.fish.functions.hostsecrets (
      mkFishFunction "hostsecrets" fishFunctions.hostsecrets
    )
    ++ lib.optional cfg.fish.functions.helpfish (
      # Generate helpfish with dynamic function list
      let
        helpfishBody = fishFunctions.helpfish.body;
        # Replace the function list placeholder with actual generated list
        helpfishBodyWithFunctions =
          lib.replaceStrings [ "@FUNCTION_LIST@" ] [ helpfishFunctionList ]
            helpfishBody;
      in
      mkFishFunction "helpfish" (fishFunctions.helpfish // { body = helpfishBodyWithFunctions; })
    )
    ++ lib.optional cfg.fish.functions.ccc (mkFishFunction "ccc" fishFunctions.ccc)
  );

in
{
  # ══════════════════════════════════════════════════════════════════════════════
  # IMPORTS
  # ══════════════════════════════════════════════════════════════════════════════

  imports = [
    ./options.nix
    ./stasysmo/nixos.nix # StaSysMo options (enabled via uzumaki.stasysmo.enable)
  ];

  # ══════════════════════════════════════════════════════════════════════════════
  # CONFIGURATION (NixOS only)
  # ══════════════════════════════════════════════════════════════════════════════
  # NOTE: This module is for NixOS system-level configuration only.
  # Darwin/macOS uses a separate Home Manager pattern - see hosts/mbp0/home.nix

  config = lib.mkIf cfg.enable {
    # Platform marker
    uzumaki.platform = "nixos";

    environment.etc = lib.mkIf (cfg.fish.enable && cfg.fish.functions.just) {
      "fish/completions/j.fish".text = fishModule.justAliasCompletion;
    };

    # Fish functions via interactiveShellInit
    programs.fish.interactiveShellInit = lib.mkIf cfg.fish.enable (
      lib.mkAfter ''
        # ══════════════════════════════════════════════════════════════════
        # Uzumaki Fish Functions
        # ══════════════════════════════════════════════════════════════════
        ${fishInitFunctions}

        # Editor
        set -gx EDITOR ${cfg.fish.editor}
      ''
    );

    # Packages
    environment.systemPackages = [
      pkgs.pingt # Timestamped ping with color-coded output
      pkgs.age # Modern encryption tool (reference implementation)
    ]
    ++ lib.optionals cfg.zellij.enable [ pkgs.zellij ];

    # StaSysMo - System monitoring in Starship prompt
    services.stasysmo.enable = cfg.stasysmo.enable;

    # ══════════════════════════════════════════════════════════════════════════
    # Nix Configuration (NCPS Binary Cache Proxy)
    # ══════════════════════════════════════════════════════════════════════════
    # hsb0.lan provides a local cache for the home network.
    # We always manage the settings, but only add the local cache
    # entries if uzumaki.ncps.enable is true.
    nix.settings = {
      substituters = lib.mkOverride 0 (
        [
          "https://cache.nixos.org"
          "https://nix-community.cachix.org"
        ]
        ++ lib.optionals cfg.ncps.enable [ "http://hsb0.lan:8501" ]
      );
      # OPS-927 (PQC R19): no key for the hsb0 cache. ncps accepts PUT uploads, so trusting
      # its signing key would let any LAN client publish trusted paths. ncps keeps the
      # upstream signatures (cache.nixos.org-1) on every narinfo it serves, so these keys
      # are enough. The former entry hsb0.lan-1 matched no live signer anyway.
      trusted-public-keys = lib.mkOverride 0 [
        "cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY="
        "nix-community.cachix.org-1:mB9FSh9qf2dCimDSUo8Zy7bkq5CX+/rkCWyvRCYg3Fs="
      ];
    };
  };
}
