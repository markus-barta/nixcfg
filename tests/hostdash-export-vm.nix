# NIX-613: first activation of the HostDash exporter on a throwaway VM, with real systemd, tmpfiles
# and Docker, and synthetic board data. Public nixpkgs only. Run it with tests/hostdash-export-vm.sh.
{
  pkgs ? import <nixpkgs> { system = builtins.currentSystem; },
}:
let
  # Same call and output as the HostDash package: board, status file, host; JSON on stdout.
  exporter = pkgs.writeShellScriptBin "hostdash-export-services" ''
    exec ${pkgs.jq}/bin/jq -c --arg host "$3" \
      '{ schema: "inspr.hostdash.services.v1", host: $host, generated, services: [{ name: "Synthetic" }] }' "$2"
  '';
  # What went wrong on 2026-12-16, but every time: the status run falls between the load of the
  # new units and the tmpfiles run of the same switch.
  early =
    { config, ... }:
    {
      services.hostdash.status.pharosExporter = exporter;
      systemd.services.early-status = {
        requiredBy = [ "sysinit-reactivation.target" ];
        before = [
          "systemd-tmpfiles-resetup.service"
          "sysinit-reactivation.target"
        ];
        unitConfig.DefaultDependencies = false;
        serviceConfig.Type = "oneshot";
        path = [ config.systemd.package ];
        script = ''
          exec >/run/first-start
          [ -e /var/lib/hostdash-pharos ] || echo absent
          # The status run triggers the export; the second line only waits for it.
          systemctl start hostdash-status.service
          systemctl start hostdash-export.service || true
          systemctl show -P ExecMainStatus hostdash-export.service
        '';
      };
    };
in
pkgs.testers.runNixOSTest {
  name = "hostdash-export";
  globalTimeout = 900;
  nodes.machine =
    { lib, ... }:
    {
      imports = [ ../modules/hostdash-status.nix ];
      virtualisation.restrictNetwork = true;
      virtualisation.docker.enable = true;
      services.hostdash.status = {
        enable = true;
        host = "lab";
        units = [
          "docker.service"
          "systemd-tmpfiles-clean.service"
        ];
      };
      # Only the test starts a status run.
      systemd.timers.hostdash-status.wantedBy = lib.mkForce [ ];
      specialisation = {
        enabled.configuration.services.hostdash.status.pharosExporter = exporter;
        early.configuration = early;
        early-before-fix.configuration = {
          imports = [ early ];
          systemd.services.hostdash-export.serviceConfig = {
            StateDirectory = lib.mkForce [ ];
            StateDirectoryMode = lib.mkForce [ ];
          };
        };
      };
      system.stateVersion = "26.05";
    };
  testScript = builtins.readFile ./hostdash-export-vm.py;
}
