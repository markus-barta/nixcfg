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
  evaluate = evaluateWith { };
  evaluateWith =
    overrides: enabled: codex: extra: settings:
    lib.evalModules {
      specialArgs.pkgs =
        pkgs
        // overrides
        // {
          inherit codex;
        };
      modules = [
        (root + "/modules/uzumaki/agent-browser-guard.nix")
        {
          options.assertions = lib.mkOption {
            type = lib.types.listOf lib.types.anything;
            default = [ ];
          };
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
            uzumaki.agentBrowserGuard = lib.recursiveUpdate (lib.recursiveUpdate host.uzumaki.agentBrowserGuard
              {
                agentdCodex.enable = enabled;
                extraDenyPaths = host.uzumaki.agentBrowserGuard.extraDenyPaths ++ extra;
              }
            ) settings;
          };
        }
      ];
    };
  on = (evaluate true pkgs.codex [ ] { }).config;
  off = (evaluate false pkgs.codex [ ] { }).config;
  unrelated =
    (evaluate true pkgs.codex [ ] {
      codexPermissions.profileName = "fixture-unrelated-profile";
    }).config;
  parentDisabled = (evaluate true pkgs.codex [ ] { enable = false; }).config;
  fakeCodex = pkgs.writeShellScriptBin "codex" "exit 0" // {
    version = pkgs.codex.version;
  };
  changed = (evaluate true fakeCodex [ ] { }).config;
  changedEnv = (evaluate true pkgs.codex [ "/fixture/extra-deny" ] { }).config;
  package = on.uzumaki.agentBrowserGuard.agentdCodex.package;
  # Observe the actual symlinkJoin arguments without building or reading a drv.
  # Only the probe's shadow path is replaced with JSON in the rendered shellInit.
  shadowProbe =
    (evaluateWith {
      symlinkJoin =
        args:
        if args.name == "inspr-agent-guard-shadow-bin" then
          "__SHADOW__"
          + builtins.toJSON {
            names = lib.sort builtins.lessThan (map lib.getName args.paths);
            hasAgentd = lib.any (p: p.outPath == package.outPath) args.paths;
          }
          + "__END_SHADOW__"
        else
          pkgs.symlinkJoin args;
    } true pkgs.codex [ ] { }).config;
  shadowInputs = builtins.fromJSON (
    builtins.head (
      builtins.match ".*__SHADOW__(.*)__END_SHADOW__.*" shadowProbe.programs.fish.shellInit
    )
  );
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
  stdenvShell = pkgs.stdenv.shell;
  shellDryRun = pkgs.stdenv.shellDryRun;
  unrelatedOutput = unrelated.uzumaki.agentBrowserGuard.agentdCodex.package.outPath;
  parentDisabledFailures = map (a: a.message) (
    lib.filter (a: !a.assertion) parentDisabled.assertions
  );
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
  shadowNames = shadowInputs.names;
  shadowHasAgentd = shadowInputs.hasAgentd;
  launcherNames = lib.sort builtins.lessThan (
    lib.attrNames on.uzumaki.agentBrowserGuard.shadowedPrograms
    ++ lib.attrNames on.uzumaki.agentBrowserGuard.nativePrograms
    ++ lib.attrNames on.uzumaki.agentBrowserGuard.envOnlyPrograms
  );
  source = toString on.home.file.".local/share/inspr/agentd-codex/current".source;
  offHasSource = off.home.file ? ".local/share/inspr/agentd-codex/current";
  defaultEnabled =
    (evaluate true pkgs.codex [ ] { }).options.uzumaki.agentBrowserGuard.agentdCodex.enable.default;
  homeEnabled = lib.genAttrs homes (
    source: (loadHome source).uzumaki.agentBrowserGuard.agentdCodex.enable or false
  );
  profilePrograms = map (p: (p.meta or { }).mainProgram or (lib.getName p)) on.home.packages;
  packageOnPath = lib.elem package on.home.packages;
}
