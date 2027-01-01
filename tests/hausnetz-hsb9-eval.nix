# HNET-842: check the merged hsb9 host, using hsb8's tested guard as a reference.
system: hsb8:
let
  inherit (system) config lib;
  inherit (system._module.specialArgs) inputs;
  cfg = config.services.hausnetz;
  units = config.systemd.services;
  unit = units.hausnetz.serviceConfig;
  guard = units.hausnetz-tailnet-guard.serviceConfig;
  sharedGuard = hsb8.config.systemd.services.hausnetz-tailnet-guard.serviceConfig;
  fw = config.networking.firewall;
  stack = config.nixcfg.composeStack;
  ref =
    (system.extendModules {
      modules = [
        {
          disabledModules = [
            ../hosts/hsb9/hausnetz.nix
            "${inputs.self}/hosts/hsb9/hausnetz.nix"
          ];
        }
      ];
    }).config;
  home = stack.renderedSpec.services.hsb9-home;
  oldHome = ref.nixcfg.composeStack.renderedSpec.services.hsb9-home;
  snippet = config.environment.etc."hsb9-home-hausnetz.conf".source;
  extraMount = "/etc/hsb9-home-hausnetz.conf:/etc/nginx/conf.d/hausnetz.conf:ro";
  version = config.nixcfg.hausnetzVersion;
  command = lib.findFirst (
    p: lib.getName p == "hausnetz-version"
  ) null config.environment.systemPackages;
  has = builtins.elem;
  # A pattern must not carry a store path as its context.
  names = program: text: lib.hasInfix (bare (lib.getExe program)) (bare (toString text));
  bare = builtins.unsafeDiscardStringContext;
  flag = lib.flip lib.hasInfix unit.ExecStart;
  opens =
    proto: port: rules:
    has port (rules."allowed${proto}Ports" or [ ])
    || lib.any (r: r.from <= port && port <= r.to) (rules."allowed${proto}PortRanges" or [ ]);
  openOn =
    proto: port:
    lib.optional (opens proto port fw) "*"
    ++ builtins.attrNames (lib.filterAttrs (_: opens proto port) fw.interfaces);
in
{
  ownInstance = cfg.enable && cfg.seed == null && unit.StateDirectory == "hausnetz";
  sharedPin =
    version.source.outPath == inputs.hausnetz-hsb8.outPath
    && has inputs.hausnetz-hsb8.outPath (map toString config.system.extraDependencies);
  restrictedBackend =
    cfg.listen == "0.0.0.0:8377"
    && flag ''"--allow-from" "127.0.0.1/32,::1/128,172.18.0.0/16"''
    && flag ''"--allowed-hosts" "hsb9.lan" "--host-check" "enforce"''
    && fw.enable
    && !config.networking.nftables.enable
    && openOn "TCP" 8377 == [ "br-+" ]
    && openOn "TCP" 8378 == [ ];
  discovery =
    cfg.probe
    && cfg.discovery.webCheck
    && openOn "UDP" 5353 == [ "enp0s10" ]
    && openOn "UDP" 1901 == [ "enp0s10" ]
    && flag ''"--mdns-interfaces" "enp0s10"''
    && flag ''"--ssdp-interfaces" "enp0s10"''
    && flag ''"--ssdp-port" "1901"'';
  guardFirst =
    has "hausnetz-tailnet-guard.service" units.hausnetz.requires
    && has "hausnetz-tailnet-guard.service" units.hausnetz.after
    && has "hausnetz.service" units.hausnetz-tailnet-guard.before
    && guard.Type == "oneshot"
    && guard.RemainAfterExit
    && guard.ExecStart == sharedGuard.ExecStart
    && guard.ExecStop == sharedGuard.ExecStop;
  limits = unit.MemoryMax == "512M" && unit.CPUQuota == "50%" && unit.Nice == 10;
  publishedAddresses =
    home.ports == [
      "80:80"
      "192.168.1.200:8378:8378"
      "100.64.0.12:8378:8378"
    ];
  proxy =
    home.extra_hosts == [ "host.docker.internal:host-gateway" ]
    && lib.hasSuffix "/hsb9-home-hausnetz.conf" (toString snippet)
    && has (toString snippet) (map toString stack.extraRestartTriggers)
    && home.volumes == oldHome.volumes ++ [ extraMount ];
  bootOrder =
    config.boot.kernel.sysctl."net.ipv4.ip_nonlocal_bind" == 1
    && has "systemd-sysctl.service" units.compose-hsb9.after
    && has "systemd-sysctl.service" units.compose-hsb9.wants;
  onlyHomeChanges =
    !(ref.services ? hausnetz)
    && stack.postRecreate == [ "hsb9-home" ]
    &&
      builtins.removeAttrs stack.renderedSpec.services [ "hsb9-home" ]
      == builtins.removeAttrs ref.nixcfg.composeStack.renderedSpec.services [ "hsb9-home" ]
    &&
      builtins.removeAttrs home [
        "extra_hosts"
        "ports"
        "volumes"
      ] == builtins.removeAttrs oldHome [
        "ports"
        "volumes"
      ]
    && config.environment.etc."hsb9-home.conf".source == ref.environment.etc."hsb9-home.conf".source;
  energy =
    cfg.energy.enable
    && flag ''"--energy"''
    && config.systemd.sockets.hausnetz-invoice-reader.enable
    &&
      names version.source.packages.${system.pkgs.stdenv.hostPlatform.system}.default
        units."hausnetz-invoice-reader@".serviceConfig.ExecStart;
  otherFeaturesOff =
    cfg.discovery.leasesFile == null
    && !cfg.discovery.passive
    && !cfg.starlink
    && cfg.shellyHeal.mode == "off"
    && !cfg.shellyHeal.mqttPresence
    && cfg.hostdashSources == { }
    && cfg.sheetsDir == null
    && cfg.shareOrigin == null
    && !cfg.pictures.enable
    && cfg.smarthomeFile == null
    && cfg.lights.farbspiel == null
    && cfg.extraArgs == [ ]
    && !config.services.adguardhome.enable
    && !(units ? hausnetz-leases)
    && !(units ? hausnetz-shelly-radio);
  # HNET-1013: the car is a picture beside the wall box. It reads no entity of a car and has no way to send a command.
  carOnlyShown =
    cfg.car.name == "Model Y"
    && cfg.car.entities == null
    && cfg.car.ids == null
    && cfg.car.price == null
    && cfg.car.controlTokenFile == null
    && (cfg.energy.live.car or null) == null
    && cfg.energy.live.charger.power != null;
  # Reads the Home Assistant on this host and can send nothing to it.
  homeAssistantReadOnly =
    cfg.homeAssistant.url == "http://127.0.0.1:8123"
    && cfg.homeAssistant.localNetworks == [ ]
    && cfg.homeAssistant.tokenFile == config.age.secrets.hsb9-hausnetz-ha-token.path
    && config.age.secrets.hsb9-hausnetz-ha-token.mode == "400"
    && unit.LoadCredential == [ "hausnetz-ha-token:${cfg.homeAssistant.tokenFile}" ]
    && cfg.car.controlTokenFile == null
    && !(flag "--car-control-token-file");
  versionCommand =
    version.enable
    && version.repository == "/home/mba/hausnetz-version/hausnetz.bundle"
    && version.deployLock == "/run/hausnetz-deploy.lock"
    && command != null
    && units.hausnetz-version-check.serviceConfig.ExecStart == "${lib.getExe command} check"
    && lib.hasInfix "build --offline" command.text
    && !(lib.hasInfix "hausnetz-leases.service" command.text)
    && !(lib.hasInfix "hausnetz-shelly-radio.service" command.text)
    # The unit starts the link that the command moves, not the pinned program.
    && cfg.package.name == "hausnetz-link"
    && names cfg.package unit.ExecStart
    && lib.hasPrefix "!/run/hausnetz-version/" units.hausnetz.unitConfig.ConditionPathExists;
}
