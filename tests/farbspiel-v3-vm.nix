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
  production = import ../hosts/hsb1/farbspiel.nix {
    inherit pkgs lib;
    config = { };
    secretPath = rel: "${fixtures}/${rel}";
  };
  producer = production.system.build.farbspielProducer;
  source = producer.src;
  # Same generator, with only the fake's reviewed binding added privately.
  boundProduction = import ../hosts/hsb1/farbspiel.nix {
    inherit pkgs lib;
    config = { };
    secretPath = rel: "${fixtures}/hue-bound/${rel}";
  };
  # OPS-958: use the module's interpreter, never a parallel test dependency set.
  # The launcher selects root nixpkgs, also used by flake.nix's hsb1 nixosSystem;
  # its overlays do not replace Python/Paho. No private flake input is resolved.
  python = producer.pythonEnv;
  # Instrument only units actually declared by this base. Keep their scripts,
  # identities, credentials, managed directories and sandbox settings intact.
  oneShotFiles = lib.filterAttrs (name: _: builtins.hasAttr name production.systemd.services) {
    farbspiel-ha-route-check = "ha-route-check.json";
    farbspiel-nanoleaf-orientation-check = "nanoleaf-orientation-check.json";
    farbspiel-hue-binding-readout = "hue-readout.json";
    farbspiel-hue-stream-check = "hue-stream-check.json";
    farbspiel-nanoleaf-panel-readout = "nanoleaf-panel-readout.json";
  };
  oneShots = lib.mapAttrs (name: configFile: {
    inherit configFile;
    runtimeDirectory = production.systemd.services.${name}.serviceConfig.RuntimeDirectory;
  }) oneShotFiles;
  diagnostics = {
    systemd.services = lib.mapAttrs (_: unit: {
      environment.OPS971_CONFIG_FILE = "/run/${unit.runtimeDirectory}/${unit.configFile}";
      serviceConfig = {
        # No privileged '+' prefix: id/stat and load_config see this unit's
        # actual UID, idmapped mounts and sandbox. The post probe observes the
        # config staged by the real script, including after a refusal.
        ExecStartPre = lib.mkAfter [
          "${python}/bin/python3 /etc/ops890/support.py oneshot-before"
        ];
        ExecStopPost = lib.mkAfter [
          "${python}/bin/python3 /etc/ops890/support.py oneshot-after"
        ];
      };
    }) oneShots;
  };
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
        imports = [
          variantModule
          diagnostics
        ];
        options.age.secrets.hsb1-mqtt-client-env.path = lib.mkOption {
          type = lib.types.str;
          default = "/run/agenix/hsb1-mqtt-client-env";
        };
        # Model the future declaration in both runtime cases: named lookup must
        # also tolerate a missing on-host file after the secret has been added.
        options.age.secrets.hsb1-lightycon-lametric-sky-key.path = lib.mkOption {
          type = lib.types.str;
          default = "/run/credstore/hsb1-lightycon-lametric-sky-key";
        };
        config = {
          _module.args.secretPath = rel: "${fixtures}/${rel}";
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
          environment.etc."ops890/hue-bound-config.json".source =
            boundProduction.system.build.farbspielV3Config;
          environment.etc."ops890/python-executable".text = "${python}/bin/python3";
          environment.etc."ops890/producer".text = "${producer}";
          environment.etc."ops890/lightycon-source".source = source;
          environment.etc."ops890/oneshots.json".text = builtins.toJSON oneShots;
          environment.systemPackages = [
            pkgs.python3
            pkgs.util-linux
          ];
          services.mosquitto = {
            enable = true;
            logDest = [ "stderr" ];
            logType = [ "all" ];
            settings.connection_messages = true;
            listeners = [
              {
                address = "127.0.0.1";
                port = 1883;
                settings.allow_anonymous = false;
                users.synthetic = {
                  passwordFile = "${fixtures}/mqtt-password";
                  # Only passive subscriptions: no Z2M responder or publishers.
                  # The real runtime supplies its topic names; do not copy them.
                  acl = [ "read z2m/#" ];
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
          systemd.services.ops971-ha = {
            after = [ "ops890-fixture.service" ];
            requires = [ "ops890-fixture.service" ];
            serviceConfig = {
              ExecStart = "${python}/bin/python3 /etc/ops890/support.py synthetic-ha";
              ExecStartPost = "${pkgs.runtimeShell} -c 'while [ ! -e /run/ops971-ha-ready ]; do ${pkgs.coreutils}/bin/sleep 0.1; done'";
              TimeoutStartSec = 10;
            };
          };
          systemd.services.farbspiel = {
            # Start explicitly for each seed so guest boot time cannot consume
            # the 60 s MQTT guard. Keep the real launcher and credential staging.
            wantedBy = lib.mkForce [ ];
            # Fixed upstream scheduler codes omit light IDs. Make only the
            # pendant schedulable in this VM, after the real preStart custody
            # copy; missing HA authority would otherwise log unrelated refusals.
            preStart = lib.mkAfter ''
              ${python}/bin/python3 /etc/ops890/support.py inert-adapters
              ${python}/bin/python3 /etc/ops890/support.py producer-identity
            '';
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
