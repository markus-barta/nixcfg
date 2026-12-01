# OPS-805: real NixOS unit evaluation without a build or private flake inputs.
{
  nixpkgs ? (builtins.getFlake (toString ../.)).inputs.nixpkgs.outPath,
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
    # The page is owned by a separate worker; exercise unit packaging with a
    # tiny fixture until it lands, without creating the production page file.
    specialArgs.farbspielPage =
      if builtins.pathExists ../hosts/hsb1/farbspiel-page.html then
        ../hosts/hsb1/farbspiel-page.html
      else
        builtins.toFile "farbspiel-fixture.html" "<title>Farbspiel</title><script>void 0;</script>";
    specialArgs.farbspielScene = builtins.toFile "farbspiel-fixture.js" (
      "import { Scene } from 'three'; export function createLampScene() { return new Scene(); }"
    );
  };
in
{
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
