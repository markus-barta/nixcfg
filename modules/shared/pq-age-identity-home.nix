# OPS-905 — post-quantum hybrid age identity for a standalone Home Manager user (the Macs).
#
# The Home Manager twin of pq-age-identity.nix (OPS-841). The Macs decrypt their agent
# secrets at activation with ~/.ssh/id_ed25519, which is X25519 inside age. This module gives
# the user a hybrid (ML-KEM-768 + X25519) identity next to that key, made on the Mac itself:
#
#   ~/.inspr/age/pq-identity.txt    0400, private, never leaves the Mac
#   ~/.inspr/age/pq-recipient.txt   0444, the public age1pq1… line for secrets-pq.nix
#
# Safety, as on the servers:
# - a valid identity is never overwritten or moved, also not when age-keygen itself fails;
#   a broken one is renamed aside, never deleted;
# - a failure here only warns: files sealed to the SSH key keep working;
# - the consumers (inspr.secrets.agents, uzumaki.aeon) check the file with age-keygen before
#   they use it, because age refuses every secret when one identity file is malformed.
#
# The folder is left out of Time Machine: a backup must not carry the key that opens the
# secrets (OPS-1100). Without that exclusion no key is made. A Mac restored from a backup makes a new identity; its files are then
# re-encrypted from the recovery host csb1 (scripts/mac-pq-rewrap.py in the ops repository).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixcfg.homePqAgeIdentity;
  bin = "${pkgs.coreutils}/bin";
in
{
  options.nixcfg.homePqAgeIdentity = {
    enable = lib.mkEnableOption "a user-local post-quantum hybrid age identity (ML-KEM-768 + X25519)";

    directory = lib.mkOption {
      type = lib.types.str;
      default = "${config.home.homeDirectory}/.inspr/age";
      description = "Folder (0700) of the identity and its public recipient.";
    };

    identityPath = lib.mkOption {
      type = lib.types.str;
      default = "${cfg.directory}/pq-identity.txt";
      readOnly = true;
      description = "Private hybrid identity (0400). Made on this machine; never copied off it.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = lib.versionAtLeast pkgs.age.version "1.3.0";
        message = "nixcfg.homePqAgeIdentity needs age >= 1.3.0 for ML-KEM-768 + X25519 keys (have ${pkgs.age.version}).";
      }
    ];

    home.activation.homePqAgeIdentity =
      lib.hm.dag.entryBetween
        [
          "materializeAgentSecrets"
          "materializeAeonConsumerKeys"
        ]
        [ "writeBoundary" ]
        ''
          if [[ -v DRY_RUN ]]; then
            echo "pq-age: dry run, nothing is made"
          else
            # One subshell whose failure only warns. errexit is off inside a "( … ) ||"
            # list, so every step that matters says "|| exit 1" itself.
            (
              umask 077
              dir=${lib.escapeShellArg cfg.directory}
              identity=${lib.escapeShellArg cfg.identityPath}
              keygen=${pkgs.age}/bin/age-keygen
              valid() { [ -s "$1" ] && "$keygen" -y "$1" 2>/dev/null | ${pkgs.gnugrep}/bin/grep -q '^age1pq1'; }
              ${bin}/mkdir -p "$dir" && ${bin}/chmod 0700 "$dir" || exit 1
              excluded=yes
              ${lib.optionalString pkgs.stdenv.hostPlatform.isDarwin ''
                /usr/bin/tmutil addexclusion "$dir" || excluded=no
                [ "$excluded" = yes ] || echo "pq-age: WARNING — could not leave $dir out of Time Machine" >&2
              ''}
              if [ -e "$identity" ] && ! valid "$identity"; then
                # Maybe age-keygen failed (no memory, damaged store path), not the key: prove
                # the tool on a throwaway key and look a second time before moving anything.
                "$keygen" -pq 2>/dev/null | "$keygen" -y 2>/dev/null | ${pkgs.gnugrep}/bin/grep -q '^age1pq1' || exit 1
              fi
              if [ -e "$identity" ] && ! valid "$identity"; then
                aside="$(${bin}/mktemp "$identity.invalid-XXXXXX")" || exit 1
                ${bin}/mv -f "$identity" "$aside" || exit 1
                echo "pq-age: WARNING — set aside an unusable identity as $aside; files sealed only to it must be re-encrypted (OPS-905)" >&2
              fi
              if [ ! -e "$identity" ]; then
                # A new key must not get into a backup (OPS-1100): no exclusion, no key.
                [ "$excluded" = yes ] || exit 1
                # Stage, check, then publish with one rename.
                next="$dir/.pq-identity.next"
                ${bin}/rm -f "$next" || exit 1
                "$keygen" -pq -o "$next" 2>/dev/null || exit 1
                valid "$next" || exit 1
                ${bin}/chmod 0400 "$next" && ${bin}/mv -n "$next" "$identity" || exit 1
                echo "pq-age: made a hybrid identity at $identity"
              fi
              ${bin}/chmod 0400 "$identity" || exit 1
              ${bin}/rm -f "$dir/.pq-recipient.next" || exit 1
              "$keygen" -y "$identity" > "$dir/.pq-recipient.next" || exit 1
              ${bin}/chmod 0444 "$dir/.pq-recipient.next" && ${bin}/mv -f "$dir/.pq-recipient.next" "$dir/pq-recipient.txt" || exit 1
            ) || echo "pq-age: WARNING — hybrid identity step failed; files sealed to the SSH key keep working" >&2
          fi
        '';
  };
}
