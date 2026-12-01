# OPS-778: evaluate locked Darwin packages only; never fetch or build a host.
{
  nixpkgs,
  root,
  homes,
}:
let
  pkgs = import nixpkgs {
    system = "aarch64-darwin";
    config.allowUnfree = true;
    overlays = [
      (final: _: {
        cursor-agent = final.callPackage (root + "/pkgs/cursor-agent") { };
        grok-native-agentd = final.callPackage (root + "/pkgs/grok-native-agentd") { };
        aeon-paimos = final.hello;
        paimos-cli = final.hello;
      })
    ];
  };
  inherit (pkgs) lib;
  loadHome =
    source:
    import (root + "/" + source) {
      inherit pkgs lib;
      config.home = {
        homeDirectory = "/fixture/home";
        profileDirectory = "/fixture/profile";
      };
      inputs = {
        agenix.packages.aarch64-darwin.default = pkgs.hello;
        agenix.packages.x86_64-darwin.default = pkgs.hello;
        inspr-modules.packages.aarch64-darwin.inspr = pkgs.hello;
      };
    };
  host = loadHome "hosts/mbp2607/home.nix";
  evaluate =
    enabled: codex: extra:
    lib.evalModules {
      specialArgs.pkgs = pkgs // {
        inherit codex;
      };
      modules = [
        (root + "/modules/uzumaki/agent-browser-guard.nix")
        {
          options.home.packages = lib.mkOption {
            type = lib.types.listOf lib.types.package;
            default = [ ];
          };
          options.home.homeDirectory = lib.mkOption { type = lib.types.str; };
          options.home.file = lib.mkOption {
            type = lib.types.attrsOf lib.types.anything;
            default = { };
          };
          options.programs.fish.shellInit = lib.mkOption { type = lib.types.lines; };
          config = {
            _module.check = false;
            home.homeDirectory = "/fixture/home";
            home.packages = host.home.packages;
            uzumaki.agentBrowserGuard = lib.recursiveUpdate host.uzumaki.agentBrowserGuard {
              agentdCodex.enable = enabled;
              extraDenyPaths = host.uzumaki.agentBrowserGuard.extraDenyPaths ++ extra;
            };
          };
        }
      ];
    };
  on = (evaluate true pkgs.codex [ ]).config;
  off = (evaluate false pkgs.codex [ ]).config;
  repeated = (evaluate true pkgs.codex [ ]).config;
  fakeCodex = pkgs.writeShellScriptBin "codex" "exit 0" // {
    version = pkgs.codex.version;
  };
  changed = (evaluate true fakeCodex [ ]).config;
  changedEnv = (evaluate true pkgs.codex [ "/fixture/extra-deny" ]).config;
  package = on.uzumaki.agentBrowserGuard.agentdCodex.package;
  shadow =
    c:
    lib.filter (p: lib.hasSuffix "-inspr-agent-guard-shadow-bin.drv" p) (
      builtins.attrNames (builtins.getContext c.programs.fish.shellInit)
    );
  guardLib = import (root + "/lib/agent-browser-guard.nix") { inherit lib; };
in
{
  inherit (package)
    name
    text
    destination
    executable
    buildCommand
    checkPhase
    ;
  output = package.outPath;
  sameOutput = repeated.uzumaki.agentBrowserGuard.agentdCodex.package.outPath;
  changedOutput = changed.uzumaki.agentBrowserGuard.agentdCodex.package.outPath;
  changedEnvOutput = changedEnv.uzumaki.agentBrowserGuard.agentdCodex.package.outPath;
  version = pkgs.codex.version;
  codex = lib.getExe pkgs.codex;
  prefix = on.uzumaki.agentBrowserGuard.envOnlyExports;
  refusal = on.uzumaki.agentBrowserGuard.refusalCommand;
  refusalText = guardLib.mkRefusalText { };
  preload = on.uzumaki.agentBrowserGuard.preloadPath;
  browserVariables = guardLib.harnessBrowserVariables;
  shadowOn = shadow on;
  shadowOff = shadow off;
  source = toString on.home.file.".local/share/inspr/agentd-codex/current".source;
  offHasSource = off.home.file ? ".local/share/inspr/agentd-codex/current";
  defaultEnabled =
    (evaluate true pkgs.codex [ ]).options.uzumaki.agentBrowserGuard.agentdCodex.enable.default;
  homeEnabled = lib.genAttrs homes (
    source: (loadHome source).uzumaki.agentBrowserGuard.agentdCodex.enable or false
  );
  profilePrograms = map (p: (p.meta or { }).mainProgram or (lib.getName p)) on.home.packages;
  packageOnPath = lib.elem package on.home.packages;
}
