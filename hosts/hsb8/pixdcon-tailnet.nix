# OPS-1126: who may open the picture page (container pixdcon) at 100.64.0.3:8080. The page has no
# login, and the tailnet policy alone would let every user device and server in. RUNBOOK § pixdcon.
{ pkgs, ... }:
let
  # The list: one line per device with its tailnet IPv4 address (`tailscale status`). Never a range.
  # DEVICES in tests/hsb8-pixdcon.py names the approved ones and needs the same line.
  devices = [
    "100.64.0.14" # the owner's Mac
    "100.64.0.2" # the owner's phone
  ];

  guard = pkgs.writeShellApplication {
    name = "pixdcon-tailnet-guard";
    runtimeInputs = [ pkgs.iptables ];
    text = builtins.readFile ./pixdcon-tailnet-guard.sh;
  };
  command = "${guard}/bin/pixdcon-tailnet-guard ${toString devices}";
in
{
  systemd.services.pixdcon-tailnet-guard = {
    description = "Let only the listed devices reach the picture page over Tailscale (OPS-1126)";
    wantedBy = [ "multi-user.target" ];
    # At boot dockerd starts the container by itself, before compose-hsb8 runs.
    before = [ "docker.service" ];
    # A changed list replaces the rules in place. A restart would run compose-hsb8 again.
    reloadIfChanged = true;
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = command;
      ExecReload = command;
      # Exists only while this service is active. The container mounts it and cannot start without it
      # (docker/compose-spec.nix): no guard, no page, whoever starts the container.
      RuntimeDirectory = "pixdcon-tailnet-guard";
    };
  };

  # The same order in a switch: the guard first, then the container with its new port.
  systemd.services.compose-hsb8 = {
    requires = [ "pixdcon-tailnet-guard.service" ];
    after = [ "pixdcon-tailnet-guard.service" ];
  };
}
