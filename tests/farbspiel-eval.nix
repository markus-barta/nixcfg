# OPS-805/OPS-814/OPS-890: scoped unit/pin assertions, or production artifacts.
{
  nixpkgs ? (builtins.getFlake (toString ../.)).inputs.nixpkgs.outPath,
  sceneOnly ? false,
  sourceOnly ? false,
  producerOnly ? false,
  pageOnly ? false,
  v3ConfigOnly ? false,
  v3Enabled ? false,
  # Synthetic membership only; null covers the unchanged pre-panel config.
  canvasPanels ? null,
  # Synthetic reviewed entertainment binding; null preserves bridge-only bytes.
  hueBinding ? null,
  # T134 supplies synthetic source trees for both presence states on Linux.
  skySecretsDir ? toString ./.,
}:
let
  pkgs = import nixpkgs { system = "x86_64-linux"; };
  skySecretPresent = builtins.pathExists "${skySecretsDir}/hsb1-lightycon-lametric-sky-key.age";
  productionModule = builtins.readFile ../hosts/hsb1/farbspiel.nix;
  v3BindingLines = builtins.filter (
    line: builtins.match "[[:blank:]]*v3Enabled = (true|false);" line != null
  ) (pkgs.lib.splitString "\n" productionModule);
  # Always select the requested variant, independently of production's switch.
  variantModule =
    assert builtins.length v3BindingLines == 1;
    builtins.toFile "farbspiel-v3-${if v3Enabled then "on" else "off"}.nix" (
      builtins.replaceStrings v3BindingLines [
        "  v3Enabled = ${pkgs.lib.boolToString v3Enabled};"
      ] productionModule
    );
  host = import ../hosts/hsb1/configuration.nix {
    inherit pkgs;
    inherit (pkgs) lib;
    config = { };
    inputs = { };
    secretsDir = skySecretsDir;
    secretPath =
      rel:
      # Prove the absent branch never forces the missing secret's copy.
      assert rel != "hsb1-lightycon-lametric-sky-key.age" || skySecretPresent;
      "/private-secrets/${rel}";
  };
  # Synthetic MAC identities come from the pinned upstream example; pendant IEEE
  # refs are synthetic too. Production uses the private nixcfg-secrets file.
  testDevices =
    pkgs.runCommand "farbspiel-v3-test-devices" { nativeBuildInputs = [ pkgs.python3 ]; }
      ''
        mkdir -p "$out"
        python3 - ${source}/docs/v3-runtime.example.json "$out/lightycon-v3-devices.json" <<'PY'
        import json
        from pathlib import Path
        import sys
        # Example ordering changes independently of the host inventory.
        rows = {row["id"]: row for row in json.loads(Path(sys.argv[1]).read_text())["lights"]}
        panels, sky, strip = (rows[name] for name in ("panels", "sky", "strip"))
        devices = {
            "pendant": {"ieee": {"ensis-up": "0x00124b0000000001",
                                 "ensis-down": "0x00124b0000000002"}},
            "wz-hue-area": {"mac": "00:17:88:00:00:01",
                            "direct_endpoint": {"address": "192.0.2.10", "port": 443}},
            "wz-canvas": {"mac": panels["devices"][0]["mac"],
                          "direct_endpoint": panels["endpoint"], "ha_entities": ["light.synthetic_canvas"]},
            # The example's port 80 passes load_config but Sky's real transport
            # requires 4343 off-loopback. Keep the synthetic example address.
            "vr-sky": {"mac": sky["devices"][0]["mac"],
                       "direct_endpoint": dict(sky["endpoint"], port=4343)},
            "ez-wz-wled-column": {"mac": strip["devices"][0]["mac"]},
        }
        panels = json.loads(${builtins.toJSON (builtins.toJSON canvasPanels)})
        if panels is not None:
            devices["wz-canvas"]["panels"] = panels
        binding = json.loads(${builtins.toJSON (builtins.toJSON hueBinding)})
        if binding is not None:
            devices["wz-hue-area"]["binding"] = binding
        Path(sys.argv[2]).write_text(json.dumps(devices))
        PY
      '';
  system = import (nixpkgs + "/nixos/lib/eval-config.nix") {
    system = "x86_64-linux";
    specialArgs.secretPath = rel: "${testDevices}/${rel}";
    modules = [
      variantModule
      (
        { lib, ... }:
        {
          config.networking.firewall = host.networking.firewall;
          options.age.secrets = lib.mkOption {
            type = lib.types.attrs;
            default = {
              hsb1-mqtt-client-env.path = "/run/agenix/hsb1-mqtt-client-env";
              hsb1-lightycon-ha-token = host.age.secrets.hsb1-lightycon-ha-token;
            }
            // lib.optionalAttrs skySecretPresent {
              hsb1-lightycon-lametric-sky-key = host.age.secrets.hsb1-lightycon-lametric-sky-key;
            };
          };
        }
      )
    ];
  };
  service = system.config.systemd.services.farbspiel;
  readout = system.config.systemd.services.farbspiel-hue-binding-readout;
  haCheck = system.config.systemd.services.farbspiel-ha-route-check;
  streamCheck = system.config.systemd.services.farbspiel-hue-stream-check;
  orientationCheck = system.config.systemd.services.farbspiel-nanoleaf-orientation-check;
  panelReadout = system.config.systemd.services.farbspiel-nanoleaf-panel-readout;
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
    FARBSPIEL_V3_CONFIG_FILE = "/run/farbspiel-v3/runtime.json";
    LIGHTYCON_LIBSSL = "${pkgs.lib.getLib pkgs.openssl}/lib/libssl.so.3";
    LIGHTYCON_LIBCRYPTO = "${pkgs.lib.getLib pkgs.openssl}/lib/libcrypto.so.3";
  };
  expectedRuntimeFiles = [
    "service/farbspiel.py"
    "service/library.py"
    "service/house.py"
    "service/lights.py"
    "service/layout_overlay.py"
    "service/v3_runtime.py"
    "service/library_v3.py"
    "service/api_v3.py"
    "service/adapters/__init__.py"
    "service/adapters/base.py"
    "service/adapters/ha_profiles.py"
    "service/adapters/ha_recovery.py"
    "service/adapters/home_assistant.py"
    "service/adapters/hue.py"
    "service/adapters/hue_dtls.py"
    "service/adapters/hue_stream.py"
    "service/adapters/lametric_sky.py"
    "service/adapters/lametric_sky_ha.py"
    "service/adapters/nanoleaf.py"
    "service/adapters/pendant.py"
    "service/adapters/wled.py"
    "service/adapters/wled_io.py"
    "docs/ha-integration-profiles.json"
  ];
  expectedOperatorFiles = [
    "service/ha_route_check.py"
    "scripts/ha-route-check.py"
    "service/hue_binding_readout.py"
    "scripts/hue-binding-readout.py"
    "service/hue_stream_check.py"
    "scripts/hue-stream-commissioning-check.py"
    "service/nanoleaf_orientation_check.py"
    "scripts/nanoleaf-orientation-check.py"
    "service/nanoleaf_panel_readout.py"
    "scripts/nanoleaf-panel-readout.py"
  ];
  haSecret = host.age.secrets.hsb1-lightycon-ha-token;
  skySecret = host.age.secrets.hsb1-lightycon-lametric-sky-key or null;
  preStartCommands = pkgs.lib.toList service.serviceConfig.ExecStartPre;
  v3ConfigCommand = system.config.system.build.farbspielV3Config.buildCommand;
in
assert source.rev == "dd52865345318893819ae37e29063895ab2862d4";
assert source.outputHash == "sha256-fINUrgQ7Tsb4+SgvBGR6O2F6XA1yNYoqk37w0EhdzHs=";
assert builtins.length v3BindingLines == 1;
# Config rows are generated at build time from private inputs, without IFD.
# Bind evaluation to the direct default and the real parsed/runtime proofs;
# T134 executes these proofs and checks all five generated variants offline.
assert pkgs.lib.hasInfix
  ''row("wz-canvas", "nanoleaf", listed_only=False, route="direct", routes=[''
  v3ConfigCommand;
assert pkgs.lib.hasInfix ''[route.route for route in canvas_row.routes] == ["direct", "ha"]''
  v3ConfigCommand;
assert pkgs.lib.hasInfix ''canvas_row.routes[1].endpoint.origin() == "http://127.0.0.1:8123"''
  v3ConfigCommand;
assert pkgs.lib.hasInfix "canvas_row.credential is None and canvas_row.routes[0].credential is None"
  v3ConfigCommand;
assert pkgs.lib.hasInfix ''canvas_config["options"] = {"panels": panels, "verified_canvas": True}''
  v3ConfigCommand;
assert pkgs.lib.hasInfix ''set(canvas_config["options"]) == {"panels", "verified_canvas"}''
  v3ConfigCommand;
assert pkgs.lib.hasInfix "factory._binding(unverified) == canvas_binding" v3ConfigCommand;
assert pkgs.lib.hasInfix ''hue_row["options"]["binding"] = binding'' v3ConfigCommand;
assert pkgs.lib.hasInfix "Hue binding changed another row field" v3ConfigCommand;
assert pkgs.lib.hasInfix "HueBinding(binding[" v3ConfigCommand;
assert pkgs.lib.hasInfix
  ''canvas_binding == dict(no_panels_binding, panels=canvas.get("panels", []))''
  v3ConfigCommand;
assert pkgs.lib.hasInfix
  ''type(rt.registry.get("wz-canvas").adapter).__name__ == "NanoleafAdapter"''
  v3ConfigCommand;
assert
  builtins.attrNames system.config.system.build.farbspielOneShotConfigs == [
    "farbspiel-ha-route-check"
    "farbspiel-hue-binding-readout"
    "farbspiel-hue-stream-check"
    "farbspiel-nanoleaf-orientation-check"
    "farbspiel-nanoleaf-panel-readout"
  ];
assert (service.environment.FARBSPIEL_V3_ENABLED or null) == (if v3Enabled then "1" else null);
assert !(service.environment ? LIGHTYCON_HUE_STREAM_COMMISSIONED);
assert !(service.environment ? FARBSPIEL_MQTT_HOST);
assert builtins.all (name: service.environment.${name} == expectedEnvironment.${name}) (
  builtins.attrNames expectedEnvironment
);
assert service.serviceConfig.StateDirectory == "farbspiel";
assert service.serviceConfig.StateDirectoryMode == "0700";
assert
  service.serviceConfig.LoadCredential == [ "mqtt:/run/agenix/hsb1-mqtt-client-env" ]
  ++ pkgs.lib.optionals v3Enabled [ "hsb1-lightycon-ha-token" ]
  ++ pkgs.lib.optionals (v3Enabled && skySecretPresent) [
    "sky-key:hsb1-lightycon-lametric-sky-key"
  ];
assert haSecret.owner == "root" && haSecret.mode == "0400";
assert haSecret.path == "/run/credstore/hsb1-lightycon-ha-token" && haSecret.symlink;
assert haSecret.file == "/private-secrets/hsb1-lightycon-ha-token.age";
assert (skySecret != null) == skySecretPresent;
assert
  !skySecretPresent
  || (
    skySecret.owner == "root"
    && skySecret.mode == "0400"
    && skySecret.symlink
    && skySecret.path == "/run/credstore/hsb1-lightycon-lametric-sky-key"
    && skySecret.file == "/private-secrets/hsb1-lightycon-lametric-sky-key.age"
  );
assert service.serviceConfig.RuntimeDirectory == "farbspiel-v3";
assert service.serviceConfig.RuntimeDirectoryMode == "0700";
assert (service.serviceConfig.RuntimeDirectoryPreserve or "no") == "no";
assert service.serviceConfig.DynamicUser;
assert readout.wantedBy == [ ] && readout.requiredBy == [ ];
assert readout.wants == [ ] && readout.requires == [ ] && readout.conflicts == [ ];
assert !(system.config.systemd.timers ? farbspiel-hue-binding-readout);
assert readout.serviceConfig.Type == "oneshot";
assert readout.serviceConfig.User == "farbspiel";
assert readout.serviceConfig.TimeoutStopSec == 480;
assert readout.serviceConfig.RuntimeDirectory == "farbspiel-hue-readout";
assert readout.serviceConfig.RuntimeDirectoryMode == "0700";
assert !(readout.serviceConfig ? RuntimeDirectoryPreserve);
assert builtins.all (name: readout.serviceConfig.${name} == service.serviceConfig.${name}) [
  "DynamicUser"
  "StateDirectory"
  "StateDirectoryMode"
  "RuntimeDirectoryMode"
  "UMask"
  "PrivateTmp"
  "PrivateDevices"
  "ProtectHome"
  "ProtectSystem"
  "ProtectKernelTunables"
  "ProtectKernelModules"
  "ProtectKernelLogs"
  "ProtectControlGroups"
  "NoNewPrivileges"
  "LockPersonality"
  "RestrictRealtime"
  "RestrictSUIDSGID"
  "RestrictAddressFamilies"
  "SystemCallArchitectures"
  "IPAddressDeny"
  "IPAddressAllow"
];
assert pkgs.lib.hasInfix
  (builtins.unsafeDiscardStringContext ''install -m 0600 ${system.config.system.build.farbspielOneShotConfigs.farbspiel-hue-binding-readout} "$RUNTIME_DIRECTORY/hue-readout.json"'')
  readout.script;
assert pkgs.lib.hasInfix "--light wz-hue-area" readout.script;
assert pkgs.lib.hasInfix ''--output "$v3StateDirectory/hue-recovery/binding-candidates.json"''
  readout.script;
assert haCheck.after == [ "farbspiel.service" ];
assert haCheck.wantedBy == [ ] && haCheck.requiredBy == [ ];
assert haCheck.wants == [ ] && haCheck.requires == [ ] && haCheck.conflicts == [ ];
assert !(system.config.systemd.timers ? farbspiel-ha-route-check);
assert haCheck.serviceConfig.Type == "oneshot";
assert haCheck.serviceConfig.User == "farbspiel";
assert haCheck.serviceConfig.LoadCredential == [ "hsb1-lightycon-ha-token" ];
assert haCheck.serviceConfig.TimeoutStartSec == 480 && haCheck.serviceConfig.TimeoutStopSec == 480;
assert haCheck.serviceConfig.RuntimeDirectory == "farbspiel-ha-route-check";
assert !(haCheck.serviceConfig ? RuntimeDirectoryPreserve);
assert !(haCheck.serviceConfig ? Restart) && !(haCheck.serviceConfig ? RemainAfterExit);
# Exact readout hardening, plus this tool's own credential and staging.
assert builtins.all (name: haCheck.serviceConfig.${name} == readout.serviceConfig.${name}) (
  builtins.attrNames (
    builtins.removeAttrs readout.serviceConfig [
      "ExecStart"
      "TimeoutStartSec"
      "RuntimeDirectory"
    ]
  )
);
assert pkgs.lib.hasInfix
  (builtins.unsafeDiscardStringContext ''install -m 0600 ${system.config.system.build.farbspielOneShotConfigs.farbspiel-ha-route-check} "$RUNTIME_DIRECTORY/ha-route-check.json"'')
  haCheck.script;
assert pkgs.lib.hasInfix
  ''install -m 0600 "$CREDENTIALS_DIRECTORY/hsb1-lightycon-ha-token" "$RUNTIME_DIRECTORY/ha-authority"''
  haCheck.script;
assert pkgs.lib.hasInfix "--light wz-canvas" haCheck.script;
assert pkgs.lib.hasInfix ''--state-directory "$v3StateDirectory" --hold 3'' haCheck.script;
# Direct authority survives the producer stop in private state; stage no HA token.
assert streamCheck.after == [ "farbspiel.service" ];
assert streamCheck.wantedBy == [ ] && streamCheck.requiredBy == [ ];
assert streamCheck.wants == [ ] && streamCheck.requires == [ ] && streamCheck.conflicts == [ ];
assert !(system.config.systemd.timers ? farbspiel-hue-stream-check);
assert streamCheck.serviceConfig.RuntimeDirectory == "farbspiel-hue-stream-check";
assert streamCheck.serviceConfig.RuntimeDirectoryMode == "0700";
assert !(streamCheck.serviceConfig ? RuntimeDirectoryPreserve);
assert !(streamCheck.serviceConfig ? LoadCredential);
assert !(streamCheck.serviceConfig ? Restart) && !(streamCheck.serviceConfig ? RemainAfterExit);
assert !(streamCheck.environment ? FARBSPIEL_HUE_STREAM_PHASE);
assert streamCheck.serviceConfig.TimeoutStartSec == 1800;
assert streamCheck.serviceConfig.TimeoutStopSec == 480;
assert
  builtins.removeAttrs streamCheck.serviceConfig [
    "ExecStart"
    "RuntimeDirectory"
    "TimeoutStartSec"
  ] == builtins.removeAttrs orientationCheck.serviceConfig [
    "ExecStart"
    "RuntimeDirectory"
    "TimeoutStartSec"
  ];
assert pkgs.lib.hasInfix ''phase not in ("foreign-active", "own-release", "identify")''
  streamCheck.script;
assert pkgs.lib.hasInfix "seconds not in tuple(str(n) for n in range(1, 11))" streamCheck.script;
assert pkgs.lib.hasInfix ''sync != "1"'' streamCheck.script;
assert pkgs.lib.hasInfix ''Path("/run/farbspiel-hue-stream-check/candidates")'' streamCheck.script;
assert pkgs.lib.hasInfix "hue-stream-check-refused" streamCheck.script;
assert pkgs.lib.hasInfix "wz-hue-area" streamCheck.script;
assert pkgs.lib.hasInfix
  (builtins.unsafeDiscardStringContext ''open("${system.config.system.build.farbspielOneShotConfigs.farbspiel-hue-stream-check}", "rb")'')
  streamCheck.script;
assert !(pkgs.lib.hasInfix "CREDENTIALS_DIRECTORY" streamCheck.script);
assert orientationCheck.after == [ "farbspiel.service" ];
assert orientationCheck.wantedBy == [ ] && orientationCheck.requiredBy == [ ];
assert
  orientationCheck.wants == [ ]
  && orientationCheck.requires == [ ]
  && orientationCheck.conflicts == [ ];
assert !(system.config.systemd.timers ? farbspiel-nanoleaf-orientation-check);
assert orientationCheck.serviceConfig.RuntimeDirectory == "farbspiel-orientation-check";
assert !(orientationCheck.serviceConfig ? LoadCredential);
assert
  !(orientationCheck.serviceConfig ? Restart) && !(orientationCheck.serviceConfig ? RemainAfterExit);
assert
  builtins.removeAttrs orientationCheck.serviceConfig [
    "ExecStart"
    "RuntimeDirectory"
  ] == builtins.removeAttrs haCheck.serviceConfig [
    "ExecStart"
    "LoadCredential"
    "RuntimeDirectory"
  ];
assert pkgs.lib.hasInfix
  (builtins.unsafeDiscardStringContext ''install -m 0600 ${system.config.system.build.farbspielOneShotConfigs.farbspiel-nanoleaf-orientation-check} "$RUNTIME_DIRECTORY/nanoleaf-orientation-check.json"'')
  orientationCheck.script;
assert pkgs.lib.hasInfix "FARBSPIEL_NANOLEAF_ORIENTATION_CONFIG+x" orientationCheck.script;
assert pkgs.lib.hasInfix ''Path("/run/farbspiel-orientation-check/orientation-candidates")''
  orientationCheck.script;
assert pkgs.lib.hasInfix "orientation-candidate-refused" orientationCheck.script;
assert pkgs.lib.hasInfix "--light wz-canvas" orientationCheck.script;
assert pkgs.lib.hasInfix ''--state-directory "$v3StateDirectory" --hold 20''
  orientationCheck.script;
assert !(pkgs.lib.hasInfix "CREDENTIALS_DIRECTORY" orientationCheck.script);
assert panelReadout.after == [ "farbspiel.service" ];
assert panelReadout.wantedBy == [ ] && panelReadout.requiredBy == [ ];
assert panelReadout.wants == [ ] && panelReadout.requires == [ ] && panelReadout.conflicts == [ ];
assert !(system.config.systemd.timers ? farbspiel-nanoleaf-panel-readout);
assert panelReadout.serviceConfig.RuntimeDirectory == "farbspiel-panel-readout";
assert panelReadout.serviceConfig.RuntimeDirectoryMode == "0700";
assert !(panelReadout.serviceConfig ? RuntimeDirectoryPreserve);
assert !(panelReadout.serviceConfig ? LoadCredential);
assert !(panelReadout.serviceConfig ? Restart) && !(panelReadout.serviceConfig ? RemainAfterExit);
assert
  builtins.removeAttrs panelReadout.serviceConfig [
    "ExecStart"
    "RuntimeDirectory"
  ] == builtins.removeAttrs orientationCheck.serviceConfig [
    "ExecStart"
    "RuntimeDirectory"
  ];
assert pkgs.lib.hasInfix
  (builtins.unsafeDiscardStringContext ''install -m 0600 ${system.config.system.build.farbspielOneShotConfigs.farbspiel-nanoleaf-panel-readout} "$RUNTIME_DIRECTORY/nanoleaf-panel-readout.json"'')
  panelReadout.script;
assert pkgs.lib.hasInfix ''if [ ! -e "$v3StateDirectory/canvas-review" ]; then''
  panelReadout.script;
assert pkgs.lib.hasInfix ''mkdir -m 0700 "$v3StateDirectory/canvas-review"'' panelReadout.script;
assert pkgs.lib.hasInfix
  ''--config "$RUNTIME_DIRECTORY/nanoleaf-panel-readout.json" --light wz-canvas''
  panelReadout.script;
assert pkgs.lib.hasInfix ''--state-directory "$v3StateDirectory"'' panelReadout.script;
assert pkgs.lib.hasInfix ''--output "$v3StateDirectory/canvas-review/wz-canvas-panels.json"''
  panelReadout.script;
assert !(pkgs.lib.hasInfix "CREDENTIALS_DIRECTORY" panelReadout.script);
assert !(pkgs.lib.hasInfix "FARBSPIEL_NANOLEAF_ORIENTATION_CONFIG" panelReadout.script);
# The layout guard is a module assertion (an assert inside v3Config recursed
# through serviceConfig, gen-480 follow-up; T134 checks it statically). Check
# its four conditions directly (StateDirectory, RuntimeDirectory, Preserve and
# DynamicUser are asserted above): filtering config.assertions by message would
# force every module's message, including ones only valid when they fail.
# Verify the journal spelling independently of the selected v2/v3 variant. The
# old path belongs only in the proof's explicit negative case, never in a row.
assert pkgs.lib.hasInfix
  ''"pendant_recovery_file": "/var/lib/private/farbspiel/v3/pendant-recovery/recovery.json"''
  system.config.system.build.farbspielV3Config.buildCommand;
assert
  !(pkgs.lib.hasInfix ''"pendant_recovery_file": "/var/lib/farbspiel/v3/pendant-recovery/recovery.json"'' system.config.system.build.farbspielV3Config.buildCommand);
assert builtins.length preStartCommands == 1;
assert builtins.all (
  command: pkgs.lib.hasPrefix "/nix/store/" command && !(pkgs.lib.hasPrefix "+" command)
) preStartCommands;
assert pkgs.lib.hasInfix "set -eu" service.preStart;
assert pkgs.lib.hasInfix
  ''install -m 0600 "$CREDENTIALS_DIRECTORY/hsb1-lightycon-ha-token" "$RUNTIME_DIRECTORY/ha-authority"''
  service.preStart;
assert pkgs.lib.hasInfix ''if [ -f "$CREDENTIALS_DIRECTORY/hsb1-lightycon-ha-token" ]; then''
  service.preStart;
assert pkgs.lib.hasInfix ''install -m 0600 "$CREDENTIALS_DIRECTORY/mqtt" "$RUNTIME_DIRECTORY/mqtt"''
  service.preStart;
assert pkgs.lib.hasInfix ''if [ -f "$CREDENTIALS_DIRECTORY/sky-key" ]; then'' service.preStart;
assert pkgs.lib.hasInfix
  ''install -m 0600 "$CREDENTIALS_DIRECTORY/sky-key" "$RUNTIME_DIRECTORY/sky-key"''
  service.preStart;
assert pkgs.lib.hasInfix ''if [ ! -e "$v3StateDirectory/pendant-recovery" ]; then''
  service.preStart;
assert pkgs.lib.hasInfix ''mkdir -m 0700 "$v3StateDirectory/pendant-recovery"'' service.preStart;
assert pkgs.lib.hasInfix ''if [ ! -e "$v3StateDirectory/hue-recovery" ]; then'' service.preStart;
assert pkgs.lib.hasInfix ''mkdir -m 0700 "$v3StateDirectory/hue-recovery"'' service.preStart;
assert pkgs.lib.hasInfix ''if [ ! -e "$v3StateDirectory/pendant-recovery/recovery.json" ]; then''
  service.preStart;
assert pkgs.lib.hasInfix
  ''( umask 077; set -C; printf '{}' > "$v3StateDirectory/pendant-recovery/recovery.json" )''
  service.preStart;
assert pkgs.lib.hasInfix ''"$RUNTIME_DIRECTORY/runtime.json"'' service.preStart;
assert pkgs.lib.hasInfix
  ''if [ ! -e "$v3StateDirectory/settings.json" ] && [ -f "$FARBSPIEL_STATE_DIRECTORY/settings.json" ]; then''
  service.preStart;
assert pkgs.lib.hasInfix
  ''install -m 0600 "$FARBSPIEL_STATE_DIRECTORY/settings.json" "$v3StateDirectory/settings.json"''
  service.preStart;
assert system.config.system.build.farbspielProducer.runtimeFiles == expectedRuntimeFiles;
assert system.config.system.build.farbspielProducer.operatorFiles == expectedOperatorFiles;
assert system.config.system.build.farbspielV3Config.src.rev == source.rev;
if sceneOnly then
  system.config.system.build.farbspielScene
else if sourceOnly then
  source
else if producerOnly then
  system.config.system.build.farbspielProducer
else if pageOnly then
  system.config.system.build.farbspielPage
else if v3ConfigOnly then
  system.config.system.build.farbspielV3Config
else
  {
    source = { inherit (source) rev outputHash; };
    readout = {
      inherit (readout)
        serviceConfig
        script
        wantedBy
        requiredBy
        wants
        requires
        conflicts
        ;
      unit = system.config.systemd.units."farbspiel-hue-binding-readout.service".text;
      timer = system.config.systemd.timers ? farbspiel-hue-binding-readout;
    };
    haCheck = {
      inherit (haCheck)
        serviceConfig
        script
        after
        wantedBy
        requiredBy
        wants
        requires
        conflicts
        ;
      unit = system.config.systemd.units."farbspiel-ha-route-check.service".text;
      timer = system.config.systemd.timers ? farbspiel-ha-route-check;
    };
    streamCheck = {
      inherit (streamCheck)
        serviceConfig
        script
        environment
        after
        wantedBy
        requiredBy
        wants
        requires
        conflicts
        ;
      unit = system.config.systemd.units."farbspiel-hue-stream-check.service".text;
      timer = system.config.systemd.timers ? farbspiel-hue-stream-check;
    };
    orientationCheck = {
      inherit (orientationCheck)
        serviceConfig
        script
        after
        wantedBy
        requiredBy
        wants
        requires
        conflicts
        ;
      unit = system.config.systemd.units."farbspiel-nanoleaf-orientation-check.service".text;
      timer = system.config.systemd.timers ? farbspiel-nanoleaf-orientation-check;
    };
    panelReadout = {
      inherit (panelReadout)
        serviceConfig
        script
        after
        wantedBy
        requiredBy
        wants
        requires
        conflicts
        ;
      unit = system.config.systemd.units."farbspiel-nanoleaf-panel-readout.service".text;
      timer = system.config.systemd.timers ? farbspiel-nanoleaf-panel-readout;
    };
    service = {
      inherit (system.config.systemd.services.farbspiel)
        serviceConfig
        environment
        wants
        after
        wantedBy
        preStart
        ;
    };
    producerFiles = system.config.system.build.farbspielProducer.runtimeFiles;
    operatorFiles = system.config.system.build.farbspielProducer.operatorFiles;
    v3Config = "${system.config.system.build.farbspielV3Config}";
    oneShotConfigs = pkgs.lib.mapAttrs (
      _: value: "${value}"
    ) system.config.system.build.farbspielOneShotConfigs;
    haSecret = {
      inherit (haSecret)
        path
        owner
        mode
        symlink
        ;
      fileName = builtins.baseNameOf haSecret.file;
    };
    skySecret =
      if skySecretPresent then
        {
          inherit (skySecret)
            path
            owner
            mode
            symlink
            ;
          fileName = builtins.baseNameOf skySecret.file;
        }
      else
        null;
    unit = system.config.systemd.units."farbspiel.service".text;
    unitName = system.config.systemd.units."farbspiel.service".name;
    firewall = { inherit (system.config.networking.firewall) enable allowedTCPPorts; };
    pahoVersion = pkgs.python3Packages.paho-mqtt.version;
    imported = builtins.elem ../hosts/hsb1/farbspiel.nix host.imports;
    http = host.services.hostdash.status.httpProbes.farbspiel;
    monitored = builtins.elem "farbspiel.service" host.services.hostdash.status.units;
  }
