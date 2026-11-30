# OPS-796: real pinned nixpkgs derivations; no fetch, build or activation.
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
        grok-native-agentd = final.callPackage (root + "/pkgs/grok-native-agentd") { };
        cursor-agent = final.callPackage (root + "/pkgs/cursor-agent") { };
        # Unrelated private flake inputs are deliberately absent from this test.
        aeon-paimos = final.hello;
        paimos-cli = final.hello;
      })
    ];
  };
  inherit (pkgs) lib;
  package = pkgs.grok-native-agentd;
  changedStdenvPackage = pkgs.callPackage (root + "/pkgs/grok-native-agentd") {
    stdenvNoCC = pkgs.stdenvNoCC // {
      mkDerivation =
        attrs:
        pkgs.stdenvNoCC.mkDerivation (
          attrs
          // {
            # Change a derivation input without building or fetching another nixpkgs.
            stdenvVersionMarker = "different-nixpkgs-stdenv";
          }
        );
    };
  };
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
  evaluateGuard =
    packages:
    lib.evalModules {
      specialArgs = { inherit pkgs; };
      modules = [
        (root + "/modules/uzumaki/agent-browser-guard.nix")
        {
          options.home.packages = lib.mkOption { type = lib.types.listOf lib.types.package; };
          options.home.homeDirectory = lib.mkOption { type = lib.types.str; };
          options.programs.fish.shellInit = lib.mkOption { type = lib.types.lines; };
          config = {
            _module.check = false;
            home = {
              homeDirectory = "/fixture/home";
              inherit packages;
            };
            uzumaki.agentBrowserGuard = host.uzumaki.agentBrowserGuard;
          };
        }
      ];
    };
  guard = evaluateGuard host.home.packages;
  withoutHarness = evaluateGuard (lib.filter (p: p != package) host.home.packages);
  shadowContexts = config: builtins.attrNames (builtins.getContext config.programs.fish.shellInit);
  # Contexts include the actual generated shadow derivation and all other guard
  # outputs. No recorded baseline: adding the harness must not feed this graph.
  guardOutputs =
    builtins.toJSON (
      builtins.removeAttrs guard.config [
        "_module"
        "home"
      ]
    )
    + builtins.toJSON (map (p: p.drvPath) (lib.filter (p: p != package) guard.config.home.packages));
in
{
  inherit (package)
    pname
    version
    name
    buildPhase
    checkPhase
    installPhase
    doCheck
    dontFixup
    dontStrip
    dontPatchShebangs
    sourceRoot
    ;
  outputHashMode = package.outputHashMode or null;
  outputHash = package.outputHash or null;
  outputPath = package.outPath;
  changedStdenvOutputPath = changedStdenvPackage.outPath;
  changedStdenvDrv = changedStdenvPackage.drvPath;
  url = package.src.url;
  hash = package.src.outputHash;
  nativeBuildInputs = map lib.getName package.nativeBuildInputs;
  meta = {
    inherit (package.meta) platforms mainProgram;
    license = package.meta.license.spdxId;
  };
  homeCount = builtins.length (lib.filter (p: p == package) host.home.packages);
  homeCounts = lib.genAttrs homes (
    source: builtins.length (lib.filter (p: p == package) ((loadHome source).home.packages or [ ]))
  );
  guardReferences = builtins.attrNames (builtins.getContext guardOutputs);
  packageDrv = package.drvPath;
  guardText = guardOutputs;
  shadowReferences = shadowContexts guard.config;
  shadowUnchanged = shadowContexts guard.config == shadowContexts withoutHarness.config;
}
