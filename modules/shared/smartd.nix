# SMART disk-health monitoring for physical fleet hosts — OPS-485.
#
# The 2026-10-28 fleet health check found no SMART signal on any Linux host:
# smartmontools was not installed anywhere, so a failing SSD would have shown up
# only as I/O errors or a failed monthly scrub. smartd watches every disk it
# can autodetect (DEVICESCAN) and logs attribute changes and failures to the
# journal; `smartctl -H /dev/sdX` gives an on-demand verdict.
#
# Import this only on bare-metal hosts. Cloud VMs (csb0, csb1) have virtual
# disks without SMART, and smartd fails to start when it finds no device at all.
# Disks behind USB bridges are monitored only where the bridge passes SMART
# through; smartd skips the others with a warning and keeps running.
#
# HOW A WARNING REACHES SOMEBODY
# ==============================
# hsb8 and hsb9 can send nothing themselves (OPS-137: no mail, no Telegram there), so all hosts
# take the same way: smartd's hook records the warning, a tailnet-only port answers with the
# record, and `ops-alerts` on csb0 reads it every 15 minutes and sends each problem once to
# Telegram, after two reads. A host that does not answer, or whose smartd is dead, is reported too.
# The records are in memory: a failing disk cannot lose them. They outlive smartd, but not a reboot.
# While a record stands, the same kind of problem on that disk sends nothing more. To clear one that
# is dealt with, move it away: `sudo mv /run/smartd-warnings/NAME /tmp/`.
#
# Test: smartd runs once more with its own configuration and sends a test warning per disk.
#   sed 's/-M exec/-M test &/' "$(grep -o '/nix/store/[^ ]*smartd.conf' /etc/systemd/system/smartd.service)" |
#     sudo smartd -q onecheck -c -
# After the Telegram message: `sudo mv /run/smartd-warnings/*.EmailTest /tmp/`; csb0 then reports it
# as cleared.
{
  config,
  pkgs,
  ...
}:
let
  address = config.nixcfg.emergencyLogin.tailnetAddress; # declared for every server
  port = 9109; # read by hosts/csb0/ops-alerts.nix
  warning = pkgs.writeShellApplication {
    name = "smartd-warning";
    runtimeInputs = [
      pkgs.coreutils
      config.systemd.package
    ];
    text = builtins.readFile ./smartd-warning.sh;
  };
in
{
  services.smartd = {
    enable = true;
    autodetect = true;
    # smartd's own hook. NixOS runs the "mailer" from it, with smartd's environment.
    notifications.mail = {
      enable = true;
      mailer = "${warning}/bin/smartd-warning";
    };
  };
  systemd.services.smartd.serviceConfig = {
    RuntimeDirectory = "smartd-warnings";
    # smartd does not repeat every warning after a restart, for example that of a risen error count.
    RuntimeDirectoryPreserve = "yes";
  };
  environment.systemPackages = [ pkgs.smartmontools ];

  systemd.sockets.smartd-warnings = {
    description = "Disk warnings, tailnet only (OPS-485)";
    wantedBy = [ "sockets.target" ];
    socketConfig = {
      ListenStream = "${address}:${toString port}";
      # tailscale0 may not exist yet when sockets.target is reached.
      FreeBind = true;
      Accept = true;
      # hsb1 has no host firewall, so the port refuses everybody else by itself.
      IPAddressAllow = [
        "100.64.0.0/10"
        "fd7a:115c:a1e0::/48"
      ];
      IPAddressDeny = "any";
    };
  };
  systemd.services."smartd-warnings@" = {
    description = "Report smartd's warnings (OPS-485)";
    serviceConfig = {
      StandardOutput = "socket";
      ExecStart = "${warning}/bin/smartd-warning report";
      ProtectSystem = "strict";
      ProtectHome = true;
      PrivateDevices = true;
      NoNewPrivileges = true;
      RestrictAddressFamilies = [
        "AF_UNIX"
        "AF_INET"
        "AF_INET6"
      ];
    };
  };
  networking.firewall.interfaces."tailscale0".allowedTCPPorts = [ port ];
}
