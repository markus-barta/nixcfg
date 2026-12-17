# One server's configuration as facts for tests/T140-emergency-login.sh: `real` as it is, `on` with the
# emergency login switched on, also where its turn in the rollout is still to come.
host:
let
  on =
    (host.extendModules {
      modules = [
        (
          { lib, ... }:
          {
            nixcfg.emergencyLogin.enable = lib.mkForce true;
          }
        )
      ];
    }).config;
  strings =
    v:
    if builtins.isList v then
      map toString v
    else if v == null then
      [ ]
    else
      [ (toString v) ];
  ours = name: builtins.substring 0 15 name == "emergency-login";
  alerts = c: c.systemd.units."ops-alerts.service".unit.drvPath or null;
  login = c: {
    enabled = c.nixcfg.emergencyLogin.enable;
    ports = c.services.openssh.ports;
    # Everything sshd gets, except what only exists on the host (store paths, algorithm lists).
    settings = builtins.removeAttrs c.services.openssh.settings [
      "Ciphers"
      "KexAlgorithms"
      "Macs"
      "ModuliFile"
    ];
    extra = c.services.openssh.extraConfig;
    unixAuth = c.security.pam.services.sshd.unixAuth;
    ourAuth = c.security.pam.services.emergency-login-sshd.unixAuth or null;
    users = builtins.attrNames c.users.users;
    keyMap = c.console.keyMap;
  };
in
{
  real = login host.config;
  on = login on;
  alerts = alerts host.config;
  alertsOn = alerts on;
  address = on.nixcfg.emergencyLogin.tailnetAddress;
  fail2ban = if on.services.fail2ban.enable then on.services.fail2ban.ignoreIP else null;
  accounts = builtins.mapAttrs (_: u: {
    inherit (u)
      home
      createHome
      extraGroups
      hashedPassword
      ;
    shell = toString u.shell;
    keys = u.openssh.authorizedKeys.keys;
    keyFiles = map toString u.openssh.authorizedKeys.keyFiles;
  }) { inherit (on.users.users) sos sostest; };
  firewall = on.networking.firewall.interfaces.tailscale0.allowedTCPPorts or [ ];
  firewallEverywhere = on.networking.firewall.allowedTCPPorts;
  socket = on.systemd.sockets.emergency-login-status.socketConfig;
  containers = builtins.mapAttrs (_: s: s.volumes or [ ]) (
    on.nixcfg.composeStack.spec.services or { }
  );
  volumes = builtins.mapAttrs (_: v: if v == null then "" else v.driver_opts.device or "") (
    on.nixcfg.composeStack.spec.volumes or { }
  );
  oci = builtins.mapAttrs (_: s: s.volumes) on.virtualisation.oci-containers.containers;
  units =
    builtins.mapAttrs
      (
        _: s:
        builtins.concatMap
          (
            k:
            map (path: [
              k
              path
            ]) (strings (s.serviceConfig.${k} or null))
          )
          [
            "BindPaths"
            "BindReadOnlyPaths"
            "ReadOnlyPaths"
            "ReadWritePaths"
            "LoadCredential"
            "EnvironmentFile"
            "WorkingDirectory"
            "RootDirectory"
          ]
      )
      (
        builtins.removeAttrs on.systemd.services (
          builtins.filter ours (builtins.attrNames on.systemd.services)
        )
      );
  shares = builtins.mapAttrs (_: s: toString (s.path or "")) (
    if on.services.samba.enable then on.services.samba.settings else { }
  );
  mounts = builtins.mapAttrs (_: f: f.device) on.fileSystems;
  sanoid =
    if on.services.sanoid.enable then
      builtins.mapAttrs (_: d: toString d.recursive) on.services.sanoid.datasets
    else
      { };
  syncoid =
    if on.services.syncoid.enable then builtins.attrNames on.services.syncoid.commands else [ ];
  auto = on.services.zfs.autoSnapshot.enable;
}
