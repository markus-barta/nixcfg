# OPS-859: Tailscale 1.106.4 on every NixOS server, for post-quantum WireGuard handshakes.
#
# Tailscale 1.106.3 adds ML-KEM-768 (Noise IKhfs) to WireGuard handshakes between peers that
# both run 1.106 or later ("store now, decrypt later" protection). 1.106.4 adds the proof:
# `tailscale status --verbose` shows `hybrid-pq`, and `tailscale status --json` reports
# "Protocol": "wg-v1-ts-pqh-v1" for such a connection.
#
# The main nixpkgs pin (nixos-unstable, 2026-11-21) carries tailscale 1.104.6 and Go 1.27.3,
# while 1.106.x needs Go >= 1.27.4. So the package comes from the `nixpkgs-tailscale` input
# (nixpkgs master 39ed3f56: tailscale 1.106.3 and Go 1.27.4, both in cache.nixos.org), bumped
# here to 1.106.4. Source and vendor hashes were verified by a build on hsb1 (go1.27.4).
# Only this package comes from that input; everything else stays on the main pin.
#
# Requires Headscale >= 0.29.8 on csb0 (#1481). Older Headscale sent every peer the receiving
# node's capability version, so 1.106 nodes chose the post-quantum handshake for older peers too
# and mixed pairs carried no data: the 2026-12-05 00:00-00:25 tailnet split (#1477, reverted by
# #1479). A rollout canary must prove real TCP to an OLDER peer, never only `tailscale ping`.
#
# Remove this module, its import in flake.nix and the `nixpkgs-tailscale` input once the main
# nixpkgs pin carries tailscale >= 1.106.4 (the assertion below then still holds).
{
  config,
  lib,
  pkgs,
  inputs,
  ...
}:
let
  pkgsTailscale = inputs.nixpkgs-tailscale.legacyPackages.${pkgs.stdenv.hostPlatform.system};
  tailscale = pkgsTailscale.tailscale.overrideAttrs (
    _finalAttrs: _old: {
      version = "1.106.4";
      src = pkgsTailscale.fetchFromGitHub {
        owner = "tailscale";
        repo = "tailscale";
        tag = "v1.106.4";
        hash = "sha256-Mgi9NeM+U/Abkz1HCHg0vTrEOS4FJpASmJBGIvIVnPE=";
      };
      vendorHash = "sha256-NCb6McDN52eo4QAeLyMTg7U7pNPeX91yy85LGv9sNJA=";
    }
  );
in
{
  config = lib.mkIf config.services.tailscale.enable {
    services.tailscale.package = tailscale;
    assertions = [
      {
        assertion = lib.versionAtLeast config.services.tailscale.package.version "1.106.4";
        message = "OPS-859: services.tailscale.package must be >= 1.106.4 (post-quantum WireGuard handshakes).";
      }
    ];
  };
}
