# Compare real derivation identities against an unpacked main checkout.
# See tests/README.md for the offline invocation. No builds or activation.
{
  root,
  baselineRoot,
  pkgs ? import <nixpkgs> { },
}:
let
  lib = pkgs.lib.extend (
    _: _: {
      hm.dag.entryBetween = before: after: data: { inherit before after data; };
    }
  );
  fixture = {
    options = {
      home.homeDirectory = lib.mkOption { type = lib.types.str; };
      xdg.configHome = lib.mkOption { type = lib.types.str; };
      home.packages = lib.mkOption { type = lib.types.listOf lib.types.package; };
      home.file = lib.mkOption { type = lib.types.attrs; };
      home.activation = lib.mkOption { type = lib.types.attrs; };
      launchd.agents = lib.mkOption { type = lib.types.attrs; };
      assertions = lib.mkOption { type = lib.types.listOf lib.types.attrs; };
    };
    config = {
      home.homeDirectory = "/Users/markus";
      xdg.configHome = "/Users/markus/.config";
      services.ciVm = {
        enable = true;
        repositories.hausnetz.repository = "inspr-at/hausnetz";
      };
    };
  };
  evaluate =
    modulePath: settings:
    (lib.evalModules {
      specialArgs = {
        inherit lib;
        # Preserve the actual derivations; retain text only to expose their
        # helper/source dependencies without building the CLI.
        pkgs = pkgs // {
          writeShellScriptBin = name: text: (pkgs.writeShellScriptBin name text) // { ciVmText = text; };
        };
      };
      modules = [
        modulePath
        fixture
        settings
      ];
    }).config;
  before = evaluate (baselineRoot + "/hosts/mbp2607/ci-vm.nix") { };
  after = evaluate (root + "/modules/ci-vm/default.nix") {
    services.ciVm.hostName = "mbp2607";
  };
  snapshot =
    cfg:
    let
      cli = cfg.services.ciVm.package;
      # Both helpers and the rendered dispatcher source feed the CLI identity.
      dependencies = builtins.filter (
        line: lib.hasPrefix "export CI_VM_" line || lib.hasPrefix "exec /bin/bash " line
      ) (lib.splitString "\n" cli.ciVmText);
    in
    {
      package = { inherit (cli) outPath drvPath; };
      colima = cfg.home.file.".config/ci-vm/colima.yaml".source.outPath;
      repositories = cfg.home.file.".config/ci-vm/repositories.json".source.outPath;
      inherit dependencies;
      launchd = cfg.launchd.agents;
      activation = cfg.home.activation;
    };
  main = snapshot before;
  branch = snapshot after;
in
assert lib.assertMsg (lib.all (a: a.assertion) before.assertions) "Invalid baseline";
assert lib.assertMsg (lib.all (a: a.assertion) after.assertions) "Invalid shared module";
assert lib.assertMsg (
  main == branch
) "mbp2607 CI VM derivation/launchd/activation identity changed";
{
  equal = true;
  inherit main branch;
}
