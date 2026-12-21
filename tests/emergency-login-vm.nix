# OPS-1090: the emergency login module on two throwaway VMs, with real sshd, PAM, fail2ban,
# console and reboot. Public nixpkgs only. Run it with tests/emergency-login-vm.sh.
{
  pkgs ? import <nixpkgs> { system = builtins.currentSystem; },
  # Where the VMs run; another system only on a workstation that has the Linux parts already.
  hostPkgs ? pkgs,
}:
let
  # Lab values, used nowhere else.
  mbaPassword = "lab-mba-password";
  throwaway = "motor.novel.ocean.paper.quilt.river.saddle";
  addresses = map (address: {
    inherit address;
    prefixLength = 24;
  });
in
pkgs.testers.runNixOSTest {
  hostPkgs = pkgs.lib.mkForce hostPkgs;
  name = "emergency-login";
  globalTimeout = 1500;
  defaults = {
    imports = [ ../modules/shared/emergency-login ];
    virtualisation.restrictNetwork = true;
    # Noon, so that no 09:00 passes before the test wants one.
    virtualisation.qemu.options = [ "-rtc base=2027-01-09T12:00:00" ];
    virtualisation.vlans = [ 1 ];
    networking.useDHCP = false;
    security.sudo.enable = false;
    security.sudo-rs.enable = true;
    security.sudo-rs.wheelNeedsPassword = false;
    services.openssh = {
      enable = true;
      settings.PermitRootLogin = "no";
      settings.LogLevel = "VERBOSE";
    };
    system.stateVersion = "26.05";
  };

  # Like a home server: tailnet, LAN and one address that plays the open internet.
  nodes.server =
    { lib, ... }:
    {
      networking.interfaces.eth1.ipv4.addresses = lib.mkForce (addresses [
        "100.64.0.7"
        "192.168.1.101"
        "203.0.113.1"
      ]);
      networking.firewall.interfaces.eth1.allowedTCPPorts = [
        2200
        9108
      ];
      console.keyMap = "de-latin1-nodeadkeys";
      programs.fish.enable = true;
      services.fail2ban = {
        enable = true;
        maxretry = 3;
      };
      nixcfg.emergencyLogin = {
        enable = lib.mkDefault true;
        tailnetAddress = "100.64.0.7";
        lanNetworks = [ "192.168.1.0/24" ];
        passwordUsers = [
          "sos"
          "mba"
        ];
        retrySeconds = 2;
      };
      users.users.mba = {
        isNormalUser = true;
        password = mbaPassword;
        shell = pkgs.fish;
        extraGroups = [ "wheel" ];
      };
      users.users.other = {
        isNormalUser = true;
        password = mbaPassword;
      };
      specialisation = {
        # The two other host variants of the fleet.
        public-server.configuration.nixcfg.emergencyLogin.lanNetworks = lib.mkForce [ ];
        mba-key-only.configuration.nixcfg.emergencyLogin.passwordUsers = lib.mkForce [ "sos" ];
        # Rollback target.
        # Keys only, like the home servers before their turn.
        without.configuration = {
          nixcfg.emergencyLogin.enable = false;
          services.openssh.settings.PasswordAuthentication = false;
        };
        # Each guard of the module removed on its own must break something visible.
        no-pam.configuration.security.pam.services.emergency-login-sshd.unixAuth = lib.mkOverride 40 false;
        keyboard-interactive.configuration = {
          services.openssh.settings.KbdInteractiveAuthentication = lib.mkOverride 40 true;
          security.pam.services.sshd.unixAuth = lib.mkOverride 40 true;
        };
        no-exemption.configuration = {
          services.openssh.settings.PerSourcePenaltyExemptList = lib.mkOverride 40 "198.51.100.1";
          services.fail2ban.enable = lib.mkForce false;
        };
      };
    };

  # The other end; a server of its own, so that two passwords can be compared.
  nodes.client =
    { lib, pkgs, ... }:
    {
      networking.interfaces.eth1.ipv4.addresses = lib.mkForce (addresses [
        "100.64.0.5"
        "192.168.1.50"
        "203.0.113.5"
      ]);
      environment.systemPackages = [
        pkgs.sshpass
        pkgs.netcat-openbsd
      ];
      nixcfg.emergencyLogin = {
        enable = true;
        tailnetAddress = "100.64.0.5";
      };
    };

  testScript =
    builtins.replaceStrings
      [ "@mba@" "@throwaway@" ]
      [
        mbaPassword
        throwaway
      ]
      (builtins.readFile ./emergency-login-vm.py);
}
