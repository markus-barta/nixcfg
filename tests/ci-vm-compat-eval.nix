# Compare real derivation identities against an unpacked main checkout.
# See tests/README.md for the offline invocation. No builds or activation.
{
  root,
  baselineRoot,
  allowRuntimeChanges ? false,
  allowDrainChanges ? false,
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
      xdg.stateHome = lib.mkOption { type = lib.types.str; };
      home.packages = lib.mkOption { type = lib.types.listOf lib.types.package; };
      home.file = lib.mkOption { type = lib.types.attrs; };
      home.activation = lib.mkOption { type = lib.types.attrs; };
      launchd.agents = lib.mkOption { type = lib.types.attrs; };
      assertions = lib.mkOption { type = lib.types.listOf lib.types.attrs; };
    };
    config = {
      home.homeDirectory = "/Users/markus";
      xdg.configHome = "/Users/markus/.config";
      xdg.stateHome = "/Users/markus/.local/state";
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
          writeText = name: text: (pkgs.writeText name text) // { ciVmText = text; };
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
      wrapper = cli.ciVmText;
      colima = cfg.home.file.".config/ci-vm/colima.yaml".source.outPath;
      colimaText = builtins.fromJSON cfg.home.file.".config/ci-vm/colima.yaml".source.ciVmText;
      repositories = cfg.home.file.".config/ci-vm/repositories.json".source.outPath;
      inherit dependencies;
      launchd = cfg.launchd.agents;
      activation = cfg.home.activation;
    };
  main = snapshot before;
  branch = snapshot after;
  # OPS-871 round 2 intentionally changes dispatcher/host-helper bytes for the
  # runtime switch and host-pinned cancellation. Preserve the strict identity
  # gate by default; opt in only to those runtime dependency/path changes.
  runtimeLine =
    line:
    lib.hasPrefix "export CI_VM_HOST_HELPER=" line
    || lib.hasPrefix "exec /bin/bash " line
    || (allowDrainChanges && lib.hasPrefix "export CI_VM_CONFIG=" line);
  # Round 4 changes the control helper and the three runner drain directives.
  # Compare every other provisioning/configuration byte, retaining identities.
  normalizeColima =
    colima:
    colima
    // lib.optionalAttrs allowDrainChanges {
      provision = map (
        entry:
        entry
        // {
          script =
            lib.replaceStrings
              [
                (builtins.readFile (root + "/modules/ci-vm/files/control.sh"))
                "ConditionPathExists=!/run/ci-vm-draining\n"
                "Environment=ACTIONS_RUNNER_INPUT_ONCE=true\n"
                "Restart=always\n"
              ]
              [
                (builtins.readFile (baselineRoot + "/hosts/mbp2607/files/ci-vm/control.sh"))
                ""
                ""
                "Restart=on-failure\n"
              ]
              entry.script;
        }
      ) colima.provision;
    };
  stable =
    snapshot:
    let
      agent = snapshot.launchd.ci-vm-dispatcher;
      runtimeLines = builtins.filter runtimeLine (lib.splitString "\n" snapshot.wrapper);
    in
    snapshot
    // {
      package = "<runtime-package>";
      colima = if allowDrainChanges then "<drain-config>" else snapshot.colima;
      colimaText = normalizeColima snapshot.colimaText;
      wrapper = lib.replaceStrings runtimeLines (map (
        _: "<runtime-dependency>"
      ) runtimeLines) snapshot.wrapper;
      dependencies = builtins.filter (line: !runtimeLine line) snapshot.dependencies;
      launchd = snapshot.launchd // {
        ci-vm-dispatcher = agent // {
          config = agent.config // {
            ProgramArguments = [ "<runtime-package>/bin/ci-vm" ] ++ builtins.tail agent.config.ProgramArguments;
          };
        };
      };
    };
  equal = main == branch;
  configurationEqual = stable main == stable branch;
in
assert lib.assertMsg (lib.all (a: a.assertion) before.assertions) "Invalid baseline";
assert lib.assertMsg (lib.all (a: a.assertion) after.assertions) "Invalid shared module";
assert lib.assertMsg configurationEqual
  "mbp2607 configuration changed beyond approved runtime dependencies";
assert lib.assertMsg (equal || allowRuntimeChanges)
  "mbp2607 CI VM runtime identity changed; review and explicitly allowRuntimeChanges for OPS-871 round 2";
{
  inherit equal configurationEqual;
  inherit main branch;
}
