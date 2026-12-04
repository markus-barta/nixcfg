# OPS-846: the private nixcfg-secrets checkout as a store path, resolved from flake.lock.
#
# Every agenix ciphertext and both recipient rule files live in the private repo
# markus-barta/nixcfg-secrets, pinned as the flake input `nixcfg-secrets`. This file
# turns that locked node into a path without needing `inputs` in scope, so plain
# attrset files (docker/compose-spec.nix), NixOS and Home Manager modules and tests
# can all write "${import ../../lib/secrets-dir.nix}/<name>.age".
# fetchTree of a locked node (rev + narHash) is allowed in pure evaluation and yields
# the same store path as the flake input; a pre-copied source is reused offline.
let
  lock = builtins.fromJSON (builtins.readFile ../flake.lock);
in
(builtins.fetchTree lock.nodes.nixcfg-secrets.locked).outPath
