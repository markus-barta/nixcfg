# One server's configuration with the emergency login switched on, as facts for tests/T140-emergency-login.sh.
host:
let
  c =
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
  spec = c.nixcfg.composeStack.spec or { };
  ours = name: builtins.substring 0 15 name == "emergency-login";
in
{
  address = c.nixcfg.emergencyLogin.tailnetAddress;
  file = c.nixcfg.emergencyLogin.passwordFile;
  ports = c.services.openssh.ports;
  settings = {
    inherit (c.services.openssh.settings)
      PasswordAuthentication
      KbdInteractiveAuthentication
      PermitRootLogin
      PerSourcePenaltyExemptList
      ;
  };
  extra = c.services.openssh.extraConfig;
  unixAuth = c.security.pam.services.sshd.unixAuth;
  fail2ban = if c.services.fail2ban.enable then c.services.fail2ban.ignoreIP else null;
  sos = {
    inherit (c.users.users.sos)
      home
      createHome
      extraGroups
      hashedPassword
      ;
    shell = toString c.users.users.sos.shell;
    keys = c.users.users.sos.openssh.authorizedKeys.keys;
    keyFiles = map toString c.users.users.sos.openssh.authorizedKeys.keyFiles;
  };
  keyMap = c.console.keyMap;
  firewall = c.networking.firewall.interfaces.tailscale0.allowedTCPPorts or [ ];
  firewallEverywhere = c.networking.firewall.allowedTCPPorts;
  containers = builtins.mapAttrs (_: s: s.volumes or [ ]) (spec.services or { });
  volumes = builtins.mapAttrs (_: v: if v == null then "" else v.driver_opts.device or "") (
    spec.volumes or { }
  );
  oci = builtins.mapAttrs (_: s: s.volumes) c.virtualisation.oci-containers.containers;
  units =
    builtins.mapAttrs
      (
        _: s:
        builtins.concatMap (k: strings (s.serviceConfig.${k} or null)) [
          "BindPaths"
          "BindReadOnlyPaths"
          "ReadOnlyPaths"
          "ReadWritePaths"
          "LoadCredential"
          "EnvironmentFile"
        ]
      )
      (
        builtins.removeAttrs c.systemd.services (
          builtins.filter ours (builtins.attrNames c.systemd.services)
        )
      );
  shares = builtins.mapAttrs (_: s: toString (s.path or "")) (
    if c.services.samba.enable then c.services.samba.settings else { }
  );
  mounts = builtins.mapAttrs (_: f: f.device) c.fileSystems;
  sanoid =
    if c.services.sanoid.enable then
      builtins.mapAttrs (_: d: toString d.recursive) c.services.sanoid.datasets
    else
      { };
  syncoid = if c.services.syncoid.enable then builtins.attrNames c.services.syncoid.commands else [ ];
  auto = c.services.zfs.autoSnapshot.enable;
}
