# Free space of a Mac, for the alerts on csb0 — OPS-284.
#
# On 2026-10-09 mbp2606 filled up to 100 % and nobody noticed until CI broke. The servers answer the
# same question in modules/shared/free-space.nix; csb0 asks every 15 minutes, compares with the limit
# in hosts/csb0/ops-alerts.nix and sends one message to Telegram. A Mac that sleeps gives no answer,
# and that is no problem; one that is awake and refuses is.
#
# launchd listens itself and starts the script only for a question. The tailnet address does not exist
# yet at login, so it listens on every network, and the script answers nobody but csb0. In a foreign
# Wi-Fi a stranger can at most start this short script and gets nothing.
#
# By hand, from csb0: `nc 100.64.0.14 9110 </dev/null`
{
  config,
  lib,
  pkgs,
  ...
}:
{
  options.uzumaki.freeSpace.enable = lib.mkEnableOption ''
    the answer to csb0's question for the free space of this Mac (OPS-284). Enable it for exactly
    ONE user per Mac, the one that owns the console session'';

  config = lib.mkIf config.uzumaki.freeSpace.enable {
    assertions = [
      {
        assertion = pkgs.stdenv.hostPlatform.isDarwin;
        message = "uzumaki.freeSpace is for Macs; the servers have modules/shared/free-space.nix.";
      }
    ];
    launchd.agents.free-space = {
      enable = true;
      config = {
        # The system's own Perl: the only language on every Mac that can ask who is calling.
        ProgramArguments = [
          "/usr/bin/perl"
          "${./free-space.pl}"
          "/System/Volumes/Data" # shares its free space with every other volume of the disk
          "100.64.0.8" # csb0
        ];
        inetdCompatibility.Wait = false;
        Sockets.Listeners = {
          SockServiceName = "9110"; # read by hosts/csb0/ops-alerts.nix
          SockType = "stream";
          SockFamily = "IPv4";
        };
        ProcessType = "Background";
      };
    };
  };
}
