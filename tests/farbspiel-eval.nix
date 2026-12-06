# OPS-805/OPS-814/OPS-890: scoped unit/pin assertions, or production artifacts.
{
  nixpkgs ? (builtins.getFlake (toString ../.)).inputs.nixpkgs.outPath,
  sceneOnly ? false,
  producerOnly ? false,
  pageOnly ? false,
}:
let
  pkgs = import nixpkgs { system = "x86_64-linux"; };
  host = import ../hosts/hsb1/configuration.nix {
    inherit pkgs;
    inherit (pkgs) lib;
    config = { };
    inputs = { };
  };
  system = import (nixpkgs + "/nixos/lib/eval-config.nix") {
    system = "x86_64-linux";
    modules = [
      ../hosts/hsb1/farbspiel.nix
      (
        { lib, ... }:
        {
          config.networking.firewall = host.networking.firewall;
          options.age.secrets.hsb1-mqtt-client-env.path = lib.mkOption {
            type = lib.types.str;
            default = "/run/agenix/hsb1-mqtt-client-env";
          };
        }
      )
    ];
  };
  service = system.config.systemd.services.farbspiel;
  source = system.config.system.build.farbspielProducer.src;
  expectedEnvironment = {
    PYTHONUNBUFFERED = "1";
    FARBSPIEL_LISTEN_ADDRESSES = "127.0.0.1,192.168.1.101,100.64.0.7";
    FARBSPIEL_PORT = "8766";
    FARBSPIEL_ALLOWED_HOSTS = "127.0.0.1,192.168.1.101,100.64.0.7,localhost,hsb1,hsb1.lan";
    FARBSPIEL_ALLOWED_NETWORKS = "127.0.0.0/8,::1/128,192.168.1.0/24,100.64.0.0/10";
    FARBSPIEL_TOPIC_UP = "z2m/ez/light/ensis-up";
    FARBSPIEL_TOPIC_DOWN = "z2m/ez/light/ensis-down";
    FARBSPIEL_STATE_DIRECTORY = "/var/lib/farbspiel";
    FARBSPIEL_PAGE_FILE = "${system.config.system.build.farbspielPage}";
    FARBSPIEL_SCENE_FILE = "${system.config.system.build.farbspielScene}";
  };
in
assert source.rev == "3c4b79d07fc85dbba247c902ec3668d01d08bdf3";
assert source.outputHash == "sha256-JEVCI2WN2neVTXbM5sNfCaGL5VNFcEun18fe8LGPk8w=";
assert !(service.environment ? FARBSPIEL_V3_ENABLED);
assert !(service.environment ? FARBSPIEL_MQTT_HOST);
assert builtins.all (name: service.environment.${name} == expectedEnvironment.${name}) (
  builtins.attrNames expectedEnvironment
);
assert service.serviceConfig.StateDirectory == "farbspiel";
assert service.serviceConfig.StateDirectoryMode == "0700";
assert service.serviceConfig.LoadCredential == [ "mqtt:/run/agenix/hsb1-mqtt-client-env" ];
if sceneOnly then
  system.config.system.build.farbspielScene
else if producerOnly then
  system.config.system.build.farbspielProducer
else if pageOnly then
  system.config.system.build.farbspielPage
else
  {
    source = { inherit (source) rev outputHash; };
    service = {
      inherit (system.config.systemd.services.farbspiel)
        serviceConfig
        environment
        wants
        after
        wantedBy
        ;
    };
    unit = system.config.systemd.units."farbspiel.service".text;
    unitName = system.config.systemd.units."farbspiel.service".name;
    firewall = { inherit (system.config.networking.firewall) enable allowedTCPPorts; };
    pahoVersion = pkgs.python3Packages.paho-mqtt.version;
    imported = builtins.elem ../hosts/hsb1/farbspiel.nix host.imports;
    http = host.services.hostdash.status.httpProbes.farbspiel;
    monitored = builtins.elem "farbspiel.service" host.services.hostdash.status.units;
  }
