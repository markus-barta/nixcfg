# NIX-613: the exporter's directory is declared twice, for Compose (tmpfiles) and for the unit's
# first start (StateDirectory). Both must say the same, and hosts without an exporter get neither.
let
  evaluate =
    pharosExporter:
    (import <nixpkgs/nixos/lib/eval-config.nix> {
      system = "x86_64-linux";
      modules = [
        ../modules/hostdash-status.nix
        {
          services.hostdash.status = {
            enable = true;
            host = "lab";
            inherit pharosExporter;
          };
        }
      ];
    }).config;
  mentions =
    config:
    builtins.filter (rule: builtins.match ".*hostdash.*" rule != null) config.systemd.tmpfiles.rules;
  disabled = evaluate null;
  enabled = evaluate (derivation {
    name = "exporter";
    system = "x86_64-linux";
    builder = "never-built";
  });
  unit = enabled.systemd.services.hostdash-export.serviceConfig;
in
assert
  mentions enabled == [
    "d /var/lib/${unit.StateDirectory} ${unit.StateDirectoryMode} ${unit.User} ${unit.Group} -"
  ];
assert unit.ReadWritePaths == [ "/var/lib/${unit.StateDirectory}" ];
assert unit.StateDirectoryMode == "0755" && unit.UMask == "0077" && unit.ProtectSystem == "strict";
assert mentions disabled == [ ];
assert !(disabled.systemd.services ? hostdash-export);
assert !(disabled.users.users ? hostdash-export) && !(disabled.users.groups ? hostdash-export);
true
