# Free space of every server, for the alerts on csb0 — OPS-284.
#
# On 2026-10-09 a Mac filled up to 100 % and nobody noticed until CI broke; no server had a warning
# either. A tailnet-only port answers with the free space of every ZFS pool and every other local
# disk. `ops-alerts` on csb0 reads it every 15 minutes and sends each problem once to Telegram,
# after two reads. The limits are there (hosts/csb0/ops-alerts.nix), this side only measures.
# Pharos sends no alerts, so it is not the right place.
#
# By hand, from any server: `nc 100.64.0.7 9110 </dev/null`
{
  config,
  lib,
  pkgs,
  ...
}:
let
  address = config.nixcfg.emergencyLogin.tailnetAddress; # declared for every server
  port = 9110; # read by hosts/csb0/ops-alerts.nix
  mounts = lib.attrNames (
    lib.filterAttrs (
      _: fs:
      lib.elem fs.fsType [
        "ext4"
        "xfs"
        "btrfs"
        "vfat"
      ]
    ) config.fileSystems
  );
  report = pkgs.writeShellApplication {
    name = "free-space";
    runtimeInputs = [
      pkgs.coreutils
      pkgs.util-linux # flock
    ]
    ++ lib.optional config.boot.zfs.enabled config.boot.zfs.package;
    text = builtins.readFile ./free-space.sh;
  };
in
{
  # A switch does not restart a socket whose settings changed. After a new address or port:
  # `sudo systemctl restart free-space.socket`. Until then csb0 reports "not readable".
  systemd.sockets.free-space = {
    description = "Free space of this server, tailnet only (OPS-284)";
    wantedBy = [ "sockets.target" ];
    socketConfig = {
      ListenStream = "${address}:${toString port}";
      # tailscale0 may not exist yet when sockets.target is reached.
      FreeBind = true;
      Accept = true;
      # A pool that hangs also hangs `zfs list`; the poller then gets no answer and says so.
      MaxConnections = 4;
      # hsb1 has no host firewall, so the port refuses everybody else by itself.
      IPAddressAllow = [
        "100.64.0.0/10"
        "fd7a:115c:a1e0::/48"
      ];
      IPAddressDeny = "any";
    };
  };
  systemd.services."free-space@" = {
    description = "Report the free space of this server (OPS-284)";
    # One instance per question: a failed one must not stay in the list of failed units.
    unitConfig.CollectMode = "inactive-or-failed";
    serviceConfig = {
      StandardOutput = "socket";
      ExecStart = lib.escapeShellArgs ([ "${report}/bin/free-space" ] ++ mounts);
      RuntimeMaxSec = 10;
      DynamicUser = true;
      # `zfs list` needs its device, so no PrivateDevices.
      DevicePolicy = "closed";
      DeviceAllow = lib.optional config.boot.zfs.enabled "/dev/zfs rw";
      ProtectSystem = "strict";
      ProtectHome = "read-only";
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
