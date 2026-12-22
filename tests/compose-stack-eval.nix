# Test-only view. NIX-348 requires a revision even to select a host. For local
# edits evaluate the working sources with HEAD as a fixture, exposing only
# Compose data, what a container needs from its host (addresses, firewall,
# tmpfiles, sysctl, services) and assertions, never a system closure or
# deployment evidence.
let
  flake = builtins.getFlake ("git+file://" + toString ../.);
  lib = flake.inputs.nixpkgs.lib;
  evaluated =
    if flake ? rev then
      flake
    else
      (import ../flake.nix).outputs (
        flake.inputs
        // {
          self = flake // {
            rev = lib.removeSuffix "-dirty" flake.dirtyRev;
          };
        }
      );
in
builtins.mapAttrs (
  name: host:
  let
    inherit (host.config) assertions;
    failures = builtins.filter (a: !a.assertion) assertions;
  in
  {
    inherit (host.config.nixcfg.composeStack) spec renderedSpec;
    inherit (host.config.networking) firewall interfaces;
    tmpfiles = host.config.systemd.tmpfiles.rules;
    inherit (host.config.boot.kernel) sysctl;
    inherit (host.config.systemd) services;
    checkResticBinds = import ./restic-bind-label.nix {
      inherit name host lib;
      inherit (flake) inputs;
    };
    checkAssertions =
      if failures == [ ] then
        "${name}: ${toString (builtins.length assertions)} merged assertions passed\n"
      else
        throw (lib.concatMapStringsSep "\n" (a: a.message) failures);
  }
) evaluated.nixosConfigurations
