# OPS-905 — post-quantum hybrid age identity for a standalone Home Manager user (the Macs).
#
# The Home Manager twin of pq-age-identity.nix (OPS-841). The Macs decrypt their agent
# secrets at activation with ~/.ssh/id_ed25519, which is X25519 inside age. This module gives
# the user a hybrid (ML-KEM-768 + X25519) identity next to that key, made on the Mac itself:
#
#   ~/.inspr/age/pq-identity.txt    0400, private, never leaves the Mac
#   ~/.inspr/age/pq-recipient.txt   0444, the public age1pq1… line for secrets-pq.nix
#
# Safety:
# - an existing identity is never replaced, moved or deleted by this step, whatever age-keygen says
#   about it: from here a broken key and a failing tool look the same, and a new key would not open
#   the files of the old one anyway. The step only warns; docs/SECRETS.md says what to do;
# - a failure here only warns: files sealed to the SSH key keep working;
# - the consumers (inspr.secrets.agents, uzumaki.aeon) check the file with age-keygen before
#   they use it, because age refuses every secret when one identity file is malformed.
#
# The folder is left out of Time Machine: a backup must not carry the key that opens the
# secrets (OPS-1100). Without that exclusion no key is made. A Mac restored from a backup makes a
# new identity; its files are then opened with the spare key mac-recovery from 1Password and
# sealed again (docs/SECRETS.md). No server can open them.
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
              if [ -e "$identity" ]; then
                ${bin}/chmod 0400 "$identity" || exit 1
              else
                # A new key must not get into a backup (OPS-1100): no exclusion, no key.
                [ "$excluded" = yes ] || exit 1
                # Stage under a name of its own, check, then publish with a hard link: it is
                # there completely or not at all, and never replaces a key that another
                # activation published in the meantime.
                next="$(${bin}/mktemp -d "$dir/.next-XXXXXX")" || exit 1
                trap '${bin}/rm -f "$next/key"; ${bin}/rmdir "$next"' EXIT
                "$keygen" -pq -o "$next/key" 2>/dev/null || exit 1
                valid "$next/key" || exit 1
                ${bin}/chmod 0400 "$next/key" || exit 1
                if ${bin}/ln "$next/key" "$identity" 2>/dev/null; then
                  echo "pq-age: made a hybrid identity at $identity"
                fi
              fi
              if ! valid "$identity"; then
                echo "pq-age: WARNING — $identity cannot be used, or age-keygen failed; it was left as it is (OPS-905, docs/SECRETS.md)" >&2
                exit 1
              fi
              public="$(${bin}/mktemp "$dir/.recipient-XXXXXX")" || exit 1
              "$keygen" -y "$identity" > "$public" && ${bin}/chmod 0444 "$public" && ${bin}/mv -f "$public" "$dir/pq-recipient.txt" ||
                { ${bin}/rm -f "$public"; exit 1; }
            ) || echo "pq-age: WARNING — hybrid identity step failed; files sealed to the SSH key keep working" >&2
          fi
        '';
  };
}
