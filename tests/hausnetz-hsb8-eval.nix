# OPS-506: applied to the complete hsb8 system in CI, including upstream defaults.
# tests/hausnetz-hsb8-mutants.nix proves that each check can fail.
#
# usage: import ./hausnetz-hsb8-eval.nix <unchanged host> <host to check>; CI passes the same host twice.
unchanged:
let
  inherit (unchanged) lib;
  inherit (unchanged._module.specialArgs) inputs;
  # The same host without hausnetz. What exists there must stay as it is, and nothing private is copied here.
  reference =
    (unchanged.extendModules {
      modules = [
        {
          # The host is imported from the flake source, or from this checkout while it has local edits.
          disabledModules = [
            ../hosts/hsb8/hausnetz.nix
            "${inputs.self}/hosts/hsb8/hausnetz.nix"
          ];
        }
      ];
    }).config;
in
assert lib.assertMsg (!(reference.services ? hausnetz)) "the reference host still has hausnetz";
system:
let
  inherit (system) config;
  cfg = config.services.hausnetz;
  fw = config.networking.firewall;
  units = config.systemd.services;
  unit = units.hausnetz.serviceConfig;
  exec = unit.ExecStart;
  stack = config.nixcfg.composeStack;
  home = stack.renderedSpec.services.hsb8-home;
  triggers = map toString stack.extraRestartTriggers;
  etcSource = name: toString (config.environment.etc.${name}.source or "absent");
  has = builtins.elem;
  sorted = builtins.sort builtins.lessThan;
  flag = name: lib.hasInfix ''"${name}'' exec;
  # Which interfaces ("*" = all of them) does the NixOS firewall open for a port?
  opens =
    proto: port: rules:
    has port (rules."allowed${proto}Ports" or [ ])
    || builtins.any (r: r.from <= port && port <= r.to) (rules."allowed${proto}PortRanges" or [ ]);
  openOn =
    proto: port:
    lib.optional (opens proto port fw) "*"
    ++ builtins.filter (name: opens proto port fw.interfaces.${name}) (
      builtins.attrNames fw.interfaces
    );
  unitNames = builtins.attrNames config.systemd.units;
  noUnit = prefix: !(builtins.any (lib.hasPrefix prefix) unitNames);
  # Names whose value differs from the reference, or is gone. The expected ones are not even evaluated.
  changed =
    expected: value: old: new:
    builtins.filter (name: !(new ? ${name}) || value new.${name} != value old.${name}) (
      lib.subtractLists expected (builtins.attrNames old)
    );
  secretFacts = secret: {
    inherit (secret)
      path
      mode
      owner
      group
      ;
    file = toString secret.file;
  };
in
{
  # --- own instance -------------------------------------------------------
  enabled = cfg.enable;
  emptySite = cfg.seed == null && unit.StateDirectory == "hausnetz";
  # hsb8 cannot fetch the source again, so garbage collection must not take it.
  sourceKept = has inputs.hausnetz-hsb8.outPath (map toString config.system.extraDependencies);
  limits = unit.MemoryMax == "512M" && unit.CPUQuota == "50%" && unit.Nice == 10;

  # --- on -----------------------------------------------------------------
  sweepOn = cfg.probe && flag "--probe=true";
  webCheckOn = cfg.discovery.webCheck && !(flag "--web-check=false");
  leasesCopied =
    toString cfg.discovery.leasesFile == "/var/lib/AdGuardHome/data/leases.json"
    && lib.hasInfix ''"--leases-file" "/run/hausnetz-leases/leases.json"'' exec
    && unit.SupplementaryGroups == [ "hausnetz-leases" ];
  listenersOnLanOnly =
    openOn "UDP" 5353 == [ "enp2s0f0" ]
    && openOn "UDP" 1901 == [ "enp2s0f0" ]
    && lib.hasInfix ''"--mdns-interfaces" "enp2s0f0"'' exec
    && lib.hasInfix ''"--ssdp-interfaces" "enp2s0f0"'' exec
    && lib.hasInfix ''"--ssdp-port" "1901"'' exec;

  # --- 8378 through hsb8-home, front page untouched -----------------------
  publishedAddresses =
    home.ports == [
      "80:80"
      "192.168.1.100:8378:8378"
      "100.64.0.3:8378:8378"
    ];
  onlyHomePublishes = builtins.all (
    name:
    name == "hsb8-home"
    || !(lib.hasInfix "837" (builtins.toJSON (stack.renderedSpec.services.${name}.ports or [ ])))
  ) (builtins.attrNames stack.renderedSpec.services);
  # A tailnet address that is still missing must not stop hsb8-home, at boot or during a switch.
  bindsBeforeTailnet =
    config.boot.kernel.sysctl."net.ipv4.ip_nonlocal_bind" or 0 == 1
    && has "systemd-sysctl.service" units.compose-hsb8.after
    && has "systemd-sysctl.service" units.compose-hsb8.wants;
  proxyReachesHost = has "host.docker.internal:host-gateway" (home.extra_hosts or [ ]);
  ownServerFile =
    has "/etc/hsb8-home-hausnetz.conf:/etc/nginx/conf.d/hausnetz.conf:ro" home.volumes
    && lib.hasSuffix "/hosts/hsb8/docker/hsb8-home-hausnetz.conf" (etcSource "hsb8-home-hausnetz.conf")
    && builtins.any (lib.hasSuffix "/hosts/hsb8/docker/hsb8-home-hausnetz.conf") triggers;
  frontPageUntouched =
    has "/etc/hostdash-nginx.conf:/etc/nginx/conf.d/default.conf:ro" home.volumes
    && lib.hasSuffix "/modules/files/hostdash-nginx.conf" (etcSource "hostdash-nginx.conf")
    &&
      builtins.filter (lib.hasInfix ":/etc/nginx/hostdash-extra/") home.volumes == [
        "/etc/hsb8-home-strom.conf:/etc/nginx/hostdash-extra/strom.conf:ro"
      ];
  # hsb8-home as it is on main plus the hausnetz mount; publishedAddresses pins its ports.
  homeUnchanged =
    home.container_name == "hsb8-home"
    &&
      home.volumes == [
        "/etc/hostdash/hsb8/share/hostdash-hsb8:/usr/share/nginx/html:ro"
        "/var/lib/hostdash-status:/srv/hostdash-status:ro"
        "/etc/hostdash-nginx.conf:/etc/nginx/conf.d/default.conf:ro"
        "/var/lib/strom:/srv/strom:ro"
        "/etc/hsb8-home-strom.conf:/etc/nginx/hostdash-extra/strom.conf:ro"
        "/etc/hsb8-home-hausnetz.conf:/etc/nginx/conf.d/hausnetz.conf:ro"
      ]
    &&
      home.labels == [
        "com.centurylinklabs.watchtower.enable=true"
        "com.centurylinklabs.watchtower.scope=weekly"
      ];
  # The sources of those mounts, including the writer of /status/.
  frontPageFiles =
    builtins.all
      (name: etcSource name == toString (reference.environment.etc.${name}.source or "missing"))
      [
        "hostdash/hsb8"
        "hostdash-nginx.conf"
        "hsb8-home-strom.conf"
      ]
    && has "hostdash-status.timer" unitNames
    && has "timers.target" config.systemd.timers.hostdash-status.wantedBy
    && has "d /var/lib/strom 0755 mba users - -" config.systemd.tmpfiles.rules;
  containersUnchanged =
    changed [ ] (
      service: service
    ) reference.nixcfg.composeStack.renderedSpec.services stack.renderedSpec.services == [ ];

  # --- the parents' DNS and DHCP, and everything else on this host --------
  dnsAndDhcp =
    let
      inherit (config.services.adguardhome) enable settings;
      inherit (settings) dns dhcp;
    in
    enable
    && dns.port == 53
    && dns.bind_hosts == [ "0.0.0.0" ]
    && dhcp.enabled
    && dhcp.interface_name == "enp2s0f0"
    && dhcp.dhcpv4.range_start == "192.168.1.225"
    && dhcp.dhcpv4.range_end == "192.168.1.254"
    && dhcp.dhcpv4.options == [ "15 text local" ];
  adguardUnchanged =
    let
      secret = "static-leases-hsb8";
    in
    config.services.adguardhome.settings == reference.services.adguardhome.settings
    &&
      config.systemd.units."adguardhome.service".text
      == reference.systemd.units."adguardhome.service".text
    && lib.hasInfix config.age.secrets.${secret}.path units.adguardhome.preStart
    && secretFacts config.age.secrets.${secret} == secretFacts reference.age.secrets.${secret};
  openPortsUnchanged = builtins.all (name: fw.${name} == reference.networking.firewall.${name}) [
    "allowedTCPPorts"
    "allowedUDPPorts"
    "allowedTCPPortRanges"
    "allowedUDPPortRanges"
  ];
  unitsUnchanged =
    changed [
      "compose-hsb8.service"
      "firewall.service"
      "systemd-sysctl.service"
      "systemd-tmpfiles-resetup.service"
    ] (unit: unit.text) reference.systemd.units config.systemd.units == [ ];
  filesUnchanged =
    changed
      [
        "sysctl.d/60-nixos.conf"
        "systemd/system"
        "tmpfiles.d"
      ]
      (file: if file.enable then toString file.source else null)
      reference.environment.etc
      config.environment.etc == [ ];
  noNewName =
    !(lib.hasInfix "hausnetz" (builtins.toJSON config.services.adguardhome.settings))
    && !(lib.hasInfix "hausnetz" (builtins.toJSON config.networking.hosts));

  # --- 8377 only for the container bridge ---------------------------------
  firewallOn = fw.enable && !config.networking.nftables.enable && config.networking.enableIPv6;
  bridgeOnly = openOn "TCP" 8377 == [ "br-+" ];
  proxyPortNotOpened = openOn "TCP" 8378 == [ ];
  onlyLoopbackTrusted = fw.trustedInterfaces == [ "lo" ];
  peersAllowed =
    cfg.listen == "0.0.0.0:8377"
    && lib.hasInfix ''"--allow-from" "127.0.0.1/32,::1/128,172.18.0.0/16"'' exec;
  hostEnforced = lib.hasInfix ''"--allowed-hosts" "hsb8.lan" "--host-check" "enforce"'' exec;
  tailnetClosedFirst =
    has "hausnetz-tailnet-guard.service" units.hausnetz.requires
    && has "hausnetz-tailnet-guard.service" units.hausnetz.after
    && has "multi-user.target" units.hausnetz-tailnet-guard.wantedBy
    && units.hausnetz-tailnet-guard.serviceConfig.Type == "oneshot"
    && units.hausnetz-tailnet-guard.serviceConfig.RemainAfterExit
    && lib.hasSuffix "/bin/hausnetz-tailnet-guard start" units.hausnetz-tailnet-guard.serviceConfig.ExecStart
    && lib.hasSuffix "/bin/hausnetz-tailnet-guard stop" units.hausnetz-tailnet-guard.serviceConfig.ExecStop;

  # --- off ----------------------------------------------------------------
  offShellyHealing =
    cfg.shellyHeal.mode == "off"
    && cfg.shellyHeal.interface == null
    && lib.hasInfix ''"--shelly-heal-mode" "off"'' exec
    && noUnit "hausnetz-shelly";
  offMqttPresence =
    !cfg.shellyHeal.mqttPresence
    && cfg.shellyHeal.mqttServer == ""
    && !(flag "--shelly-heal-mqtt-presence=true");
  offStarlink = !cfg.starlink && flag "--starlink=false";
  offPassiveCapture =
    !cfg.discovery.passive
    && !(flag "--passive")
    && !(has "AF_PACKET" unit.RestrictAddressFamilies)
    && unit.CapabilityBoundingSet == [ "" ]
    && !(unit ? AmbientCapabilities);
  offEnergy = !cfg.energy.enable && !(flag "--energy");
  offInvoiceReader = noUnit "hausnetz-invoice-reader" && !(config.users.groups ? hausnetz-invoice);
  offSheets = cfg.sheetsDir == null && !(flag "--sheets-dir");
  offShareOrigin = cfg.shareOrigin == null && !(flag "--share-origin");
  offFarbspiel =
    cfg.lights.farbspiel == null && cfg.lights.farbspielLabel == "" && !(flag "--lights-farbspiel");
  offOtherSources =
    cfg.homeAssistant.url == null
    && cfg.smarthomeFile == null
    && !cfg.pictures.enable
    && cfg.extraArgs == [ ]
    && !(flag "--ha-url")
    && !(flag "--smarthome-file");
  noSecrets =
    unit.LoadCredential == [ ]
    && !(unit ? EnvironmentFile)
    && !(builtins.any (lib.hasInfix "hausnetz") (builtins.attrNames config.age.secrets));
  # hsb0, hsb1 and hsb0's host name, in the command line and in the proxy file.
  noHsb0Address =
    let
      proxy = builtins.readFile config.environment.etc."hsb8-home-hausnetz.conf".source;
    in
    builtins.all (text: !(lib.hasInfix text exec) && !(lib.hasInfix text proxy)) [
      "192.168.1.99"
      "192.168.1.101"
      "100.64.0.6"
      "hausnetz.lan"
    ];
  offAutomaticDeployment =
    !(config.inspr ? hausnetzCd) && noUnit "hausnetz-cd" && units.hausnetz.onFailure == [ ];
  noOtherUnits =
    sorted (builtins.filter (lib.hasPrefix "hausnetz") unitNames) == [
      "hausnetz-export.service"
      "hausnetz-export.timer"
      "hausnetz-leases.path"
      "hausnetz-leases.service"
      "hausnetz-leases.timer"
      "hausnetz-tailnet-guard.service"
      "hausnetz.service"
    ];

  # --- backup -------------------------------------------------------------
  # Restic starts at 02:30; the export has 3 minutes from 01:50.
  exportBeforeBackup =
    stack.renderedSpec.services.restic-cron-hetzner.environment.CRON_BACKUP_EXPRESSION == "30 2 * * *"
    && config.systemd.timers.hausnetz-export.timerConfig.OnCalendar == "*-*-* 01:50:00"
    && config.systemd.timers.hausnetz-export.wantedBy == [ "timers.target" ]
    && units.hausnetz-export.serviceConfig.TimeoutStartSec == "3min";
  exportInBackup =
    units.hausnetz-export.serviceConfig.WorkingDirectory == "/var/lib/hausnetz-export"
    && has "d /var/lib/hausnetz-export 0700 root root - -" config.systemd.tmpfiles.rules
    && has "/var/lib:/backup/var/lib:ro" stack.renderedSpec.services.restic-cron-hetzner.volumes;
}
