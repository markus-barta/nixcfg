# Text of the status generator (modules/hostdash-status.nix) for test_hostdash_status.py. Only the
# module and <nixpkgs/lib>: writeShellApplication hands its text through, so nothing is built.
{
  envFile,
  lab ? "/nowhere",
}:
let
  lib = import <nixpkgs/lib>;
  evaluated = lib.evalModules {
    specialArgs.pkgs.writeShellApplication = args: {
      type = "derivation";
      outPath = args.text;
      meta.mainProgram = "end-of-text";
    };
    modules = [
      ../modules/hostdash-status.nix
      {
        options = lib.genAttrs [ "assertions" "environment" "systemd" "users" ] (
          _: lib.mkOption { type = lib.types.anything; }
        );
        config.services.hostdash.status = {
          enable = true;
          host = "lab";
          units = [
            "daemon.service"
            "finished.service"
            "failed.service"
            "never.service"
            "starting.service"
            "stopping.service"
            "watch.timer"
          ];
          # The names say what the supervisor's file holds, see test_hostdash_status.py.
          plannedPauses = lib.genAttrs [
            "off"
            "ready"
            "incident"
            "silent"
            "halted"
            "words"
            "broken"
            "missing"
          ] (name: "${lab}/${name}.json");
          mqttEnvFile = envFile;
          mqttExtras.babycam = "home/lab/babycam/health";
        };
      }
    ];
  };
in
lib.removeSuffix "/bin/end-of-text" evaluated.config.systemd.services.hostdash-status.serviceConfig.ExecStart
