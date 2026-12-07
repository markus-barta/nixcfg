# OPS-890: the real hsb1 unit, including its DynamicUser sandbox and launcher.
# Linux/KVM only: bash tests/farbspiel-v3-vm.sh. Never evaluate on macOS.
{
  # Native hosted x86_64-linux in CI; never fix this to an ARM runner's system.
  pkgs ? import <nixpkgs> { system = builtins.currentSystem; },
}:
let
  inherit (pkgs) lib;
  productionModule = builtins.readFile ../hosts/hsb1/farbspiel.nix;
  v3BindingLines = builtins.filter (
    line: builtins.match "[[:blank:]]*v3Enabled = (true|false);" line != null
  ) (lib.splitString "\n" productionModule);
  # Same single-binding override as farbspiel-eval.nix; no runtime replacement.
  variantModule =
    assert builtins.length v3BindingLines == 1;
    builtins.toFile "farbspiel-v3-vm-on.nix" (
      builtins.replaceStrings v3BindingLines [ "  v3Enabled = true;" ] productionModule
    );
  # Read the production derivation's source lazily, without any host evaluation,
  # flake input resolution, private input, or separately maintained source pin.
  source =
    (import ../hosts/hsb1/farbspiel.nix {
      inherit pkgs lib;
      config = { };
      inputs.nixcfg-secrets = fixtures;
    }).system.build.farbspielProducer.src;
  python = pkgs.python3.withPackages (ps: [ ps.paho-mqtt ]);
  fixtures = pkgs.runCommand "farbspiel-v3-vm-fixtures" { } ''
    # Fixed builder-local names: the helper accepts actions, never path arguments.
    ln -s ${source} lightycon-source
    PYTHONDONTWRITEBYTECODE=1 ${python}/bin/python3 \
      ${./farbspiel-v3-vm-support.py} make-fixtures
    mv fixtures "$out"
  '';
in
pkgs.testers.runNixOSTest {
  name = "farbspiel-v3-real-hsb1";
  globalTimeout = 900;
  defaults = {
    # QEMU's management network cannot reach the runner or the Internet.
    virtualisation.restrictNetwork = true;
    virtualisation.memorySize = 1024;
    networking.firewall.enable = false;
    environment.systemPackages = [ pkgs.curl ];
    system.stateVersion = "26.05";
  };
  nodes = {
    hsb1like =
      { lib, ... }:
      {
        imports = [ variantModule ];
        options.age.secrets.hsb1-mqtt-client-env.path = lib.mkOption {
          type = lib.types.str;
          default = "/run/agenix/hsb1-mqtt-client-env";
        };
        config = {
          _module.args.inputs.nixcfg-secrets = fixtures;
          # VLAN 1 is already 192.168.1.0/24. Add production's listener IP as
          # a VM-only alias: ALL production host/network/BPF lists stay intact.
          networking.interfaces.eth1.ipv4.addresses = lib.mkAfter [
            {
              address = "192.168.1.101";
              prefixLength = 24;
            }
          ];
          environment.etc."ops890/vm-only".text = "OPS-890 disposable VM\n";
          environment.etc."ops890/support.py".source = ./farbspiel-v3-vm-support.py;
          environment.etc."ops890/fixtures".source = fixtures;
          environment.systemPackages = [
            pkgs.python3
            pkgs.util-linux
          ];
          services.mosquitto = {
            enable = true;
            listeners = [
              {
                address = "127.0.0.1";
                port = 1883;
                settings.allow_anonymous = false;
                users.synthetic = {
                  passwordFile = pkgs.writeText "ops890-synthetic-mqtt-password" "synthetic\n";
                  # No device topics are available to this synthetic user.
                  acl = [ "read ops890/unused" ];
                };
              }
            ];
          };
          systemd.services.ops890-fixture = {
            before = [ "farbspiel.service" ];
            serviceConfig = {
              Type = "oneshot";
              RemainAfterExit = true;
              ExecStart = "${pkgs.python3}/bin/python3 /etc/ops890/support.py provision";
            };
          };
          systemd.services.ops890-endpoint-guard = {
            after = [ "ops890-fixture.service" ];
            requires = [ "ops890-fixture.service" ];
            serviceConfig = {
              ExecStart = "${pkgs.python3}/bin/python3 /etc/ops890/support.py guard-endpoints";
              ExecStartPost = "${pkgs.runtimeShell} -c 'while [ ! -e /run/ops890-endpoint-guard-ready ]; do ${pkgs.coreutils}/bin/sleep 0.1; done'";
              TimeoutStartSec = 10;
            };
          };
          systemd.services.farbspiel = {
            after = [
              "ops890-fixture.service"
              "ops890-endpoint-guard.service"
              "mosquitto.service"
            ];
            requires = [
              "ops890-fixture.service"
              "ops890-endpoint-guard.service"
              "mosquitto.service"
            ];
          };
        };
      };
    client = { };
  };
  testScript = builtins.readFile ./farbspiel-v3-vm.py;
}
