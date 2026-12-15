# NIX-612. A pure Compose overlay check, no host evaluation or private inputs.
let
  overlay = import ../lib/hostdash-pharos.nix;
  beacon = {
    environment = [ "PHAROS_INTERVAL=60" ];
    volumes = [ "/source:/config:ro" ];
    user = "1000:1000";
  };
  server.environment = [ "PHAROS_FLEET_DATA_FILE=/fleet-data/fleet.json" ];
  hosts = [
    "csb0"
    "csb1"
    "hsb0"
    "hsb1"
    "hsb8"
    "hsb9"
  ];
  check =
    host:
    let
      spec = {
        name = "test";
        services = {
          pharos-beacon = beacon;
          other.image = "unchanged";
        }
        // (if host == "csb1" then { pharosd = server; } else { });
      };
      args = {
        inherit host;
        baseSpec = spec;
        exporter = "test-package";
      };
      disabled = overlay (args // { selected = [ ]; });
      canary = overlay (args // { selected = [ "csb1" ]; });
      oldPin = overlay (
        args
        // {
          selected = hosts;
          exporter = null;
        }
      );
      enabled = overlay (args // { selected = hosts; });
      expected = beacon // {
        environment = beacon.environment ++ [ "PHAROS_HOSTDASH_FILE=/hostdash/services.json" ];
        volumes = beacon.volumes ++ [ "/var/lib/hostdash-pharos:/hostdash:ro" ];
      };
      services = enabled.spec.services;
      prefix = "PHAROS_HOSTDASH_LINKS=";
      binding = builtins.elemAt services.pharosd.environment 1;
      links = builtins.fromJSON (builtins.substring (builtins.stringLength prefix) (-1) binding);
    in
    assert disabled.spec == spec && disabled.exporter == null;
    assert oldPin.spec == spec && oldPin.exporter == null;
    assert canary == (if host == "csb1" then enabled else disabled);
    assert enabled.exporter == "test-package";
    assert services.pharos-beacon == expected && services.other == spec.services.other;
    assert (services ? pharosd) == (host == "csb1");
    assert
      host != "csb1"
      || (
        services.pharosd.environment == server.environment ++ [ "${prefix}${builtins.toJSON links}" ]
        && builtins.attrNames links == hosts
        && links.csb0 == "https://cs0.barta.cm/"
        && links.csb1 == "https://cs1.barta.cm/"
        && builtins.all (h: links.${h} == "http://${h}.lan/") [
          "hsb0"
          "hsb1"
          "hsb8"
          "hsb9"
        ]
      );
    true;
in
assert
  !(builtins.tryEval (overlay {
    host = "other";
    selected = [ "other" ];
    baseSpec = { };
  })).success;
assert builtins.all check hosts;
true
