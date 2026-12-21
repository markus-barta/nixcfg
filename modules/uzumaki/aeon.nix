# OPS-231 / NIX-584 — Aeon (PAIMOS successor) workstation surface.
#
# The isolated opt-in daemon lives in aeon-agentd.nix (NIX-583).
#
#   cli.enable           installs the Aeon client. By default that includes
#                        bin/paimos (argv0 compat), so `paimos` keeps working.
#   cli.paimosAlias      default true. Set false to install `aeon` only.
#   consumerKeys.enable  materialises declared Aeon consumer keys from
#                        secrets/aeon/<name>.age to ~/.inspr/secrets/aeon/<name>.key
#                        (0400, raw token). Unlike inspr.secrets.agents this does
#                        NOT own the directory: undeclared files (keys placed by
#                        hand before they are sealed) are reported, never removed.
{
  config,
  lib,
  pkgs,
  # OPS-846: always passed by the module system (flake commonArgs, private nixcfg-secrets
  # input). A direct import (tests) must pass stubs; these defaults only explain that.
  secretPath ? (
    rel:
    throw "OPS-846: secretPath comes from flake commonArgs; pass a stub when importing this file directly (${rel})"
  ),
  ...
}:

let
  cfg = config.uzumaki.aeon;
  keys = cfg.consumerKeys;
  src = name: keys.encryptedDir + "/${name}.age";
  missing = builtins.filter (name: !builtins.pathExists (src name)) keys.names;
in
{
  options.uzumaki.aeon = {
    cli.enable = lib.mkEnableOption "the Aeon client (`aeon`, and `paimos` when paimosAlias)";

    cli.paimosAlias = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Install `paimos` as the Aeon client in paimos mode (NIX-584). Default
        on so existing `paimos` muscle memory keeps working. Classic CLI stays
        on PATH only as `paimos-classic` for pma (paimos.agm.ng) until that
        instance moves to Aeon. Set false to expose only `aeon`.
      '';
    };

    cli.instanceKeys = lib.mkOption {
      type = lib.types.attrsOf (lib.types.strMatching "[a-z0-9][a-z0-9-]*");
      default = { };
      example = {
        ppm = "workstation-agents";
      };
      description = ''
        Aeon CLI instance → consumer key name. Links ~/.paimos/keys/<instance>
        (where the Aeon client reads a stored key) to the materialised
        consumer key. An existing file there that is not our link is left
        untouched and reported.
      '';
    };

    consumerKeys = {
      enable = lib.mkEnableOption "Aeon consumer key materialisation";

      names = lib.mkOption {
        type = lib.types.listOf (lib.types.strMatching "[a-z0-9][a-z0-9-]*");
        default = [ ];
        example = [
          "pharos-reporter"
          "janus"
        ];
        description = "Consumer key basenames; each needs aeon/<name>.age declared in secrets.nix (private nixcfg-secrets input).";
      };

      encryptedDir = lib.mkOption {
        type = lib.types.path;
        default = secretPath "aeon";
        description = "Directory holding the sealed <name>.age files.";
      };

      decryptedDir = lib.mkOption {
        type = lib.types.str;
        default = "${config.home.homeDirectory}/.inspr/secrets/aeon";
        description = "Where <name>.key files are written.";
      };

      identityFiles = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [
          "$HOME/.ssh/id_ed25519"
          "$HOME/.ssh/id_rsa"
        ];
        description = "SSH identities tried in order for decryption (expanded at activation).";
      };

      nativeIdentityFiles = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = lib.optional (config.nixcfg.homePqAgeIdentity.enable or false
        ) config.nixcfg.homePqAgeIdentity.identityPath;
        defaultText = lib.literalMD "the identity of `nixcfg.homePqAgeIdentity`, when enabled";
        description = ''
          age identity files (age-keygen, for example the hybrid one of
          nixcfg.homePqAgeIdentity) used in addition to the SSH key, so keys sealed
          either way work side by side (OPS-905). Missing ones are skipped, unusable
          ones are skipped with a warning.
        '';
      };
    };
  };

  config = lib.mkMerge [
    (lib.mkIf (cfg.cli.instanceKeys != { }) {
      assertions = [
        {
          assertion = keys.enable && lib.all (k: lib.elem k keys.names) (lib.attrValues cfg.cli.instanceKeys);
          message = "uzumaki.aeon.cli.instanceKeys: every referenced key must be in consumerKeys.names (with consumerKeys.enable)";
        }
      ];
      home.activation.linkAeonInstanceKeys = lib.hm.dag.entryAfter [ "materializeAeonConsumerKeys" ] ''
        KEYS_DIR="$HOME/.paimos/keys"
        mkdir -p "$KEYS_DIR"
        chmod 0700 "$KEYS_DIR"
        ${lib.concatStringsSep "\n" (
          lib.mapAttrsToList (instance: key: ''
            target=${lib.escapeShellArg "${keys.decryptedDir}/${key}.key"}
            link="$KEYS_DIR/${instance}"
            if [[ -e "$link" && ! -L "$link" ]]; then
              echo "aeon-cli: note — $link exists and is not managed; left untouched" >&2
            else
              ln -sfn "$target" "$link"
            fi
          '') cfg.cli.instanceKeys
        )}
      '';
    })

    (lib.mkIf (cfg.cli.enable && !cfg.cli.paimosAlias) {
      home.packages = [ pkgs.aeon-cli ];
    })

    (lib.mkIf (cfg.cli.enable && cfg.cli.paimosAlias) {
      home.packages = [
        pkgs.aeon-paimos
        # NIX-584: kept only for pma until it moves to Aeon (evening 2026-09-28); remove in the follow-up
        (pkgs.writeShellScriptBin "paimos-classic" ''
          exec ${pkgs.paimos-cli}/bin/paimos "$@"
        '')
      ];
    })

    (lib.mkIf (keys.enable && keys.names != [ ]) {
      assertions = [
        {
          assertion = missing == [ ];
          message = "uzumaki.aeon.consumerKeys: missing (or untracked in git) sealed key(s): ${lib.concatStringsSep ", " missing}";
        }
      ];

      home.activation.materializeAeonConsumerKeys = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
        set -e
        DIR=${lib.escapeShellArg keys.decryptedDir}
        IDENTITY=""
        ${lib.concatMapStringsSep "\n" (path: ''
          if [[ -z "$IDENTITY" && -f "${path}" ]]; then IDENTITY="${path}"; fi
        '') keys.identityFiles}
        IDENTITIES=()
        if [[ -n "$IDENTITY" ]]; then IDENTITIES+=(--identity "$IDENTITY"); fi
        # age refuses every file when one identity is malformed, so check each first.
        ${lib.concatMapStringsSep "\n" (path: ''
          if [[ -f "${path}" ]]; then
            if ${pkgs.age}/bin/age-keygen -y "${path}" >/dev/null 2>&1; then
              IDENTITIES+=(--identity "${path}")
            else
              echo "aeon-consumer-keys: WARNING — not a usable age identity, skipped: ${path}" >&2
            fi
          fi
        '') keys.nativeIdentityFiles}
        if [[ ''${#IDENTITIES[@]} -eq 0 ]]; then
          echo "aeon-consumer-keys: ERROR — no usable identity found" >&2
          exit 1
        fi
        mkdir -p "$DIR"
        chmod 0700 "$DIR"
        ${lib.concatMapStringsSep "\n" (name: ''
          echo "aeon-consumer-keys: decrypting ${name}"
          next="$DIR/.${name}.key.next"
          # A failed decrypt must not strand a 0400 temp that blocks the next run.
          rm -f "$next"
          if ! ( umask 0277; ${pkgs.age}/bin/age --decrypt "''${IDENTITIES[@]}" ${lib.escapeShellArg (src name)} > "$next" ); then
            rm -f "$next"
            echo "aeon-consumer-keys: ERROR — cannot decrypt ${name}" >&2
            exit 1
          fi
          chmod 0400 "$next"
          mv -f "$next" "$DIR/${name}.key"
        '') keys.names}
        for f in "$DIR"/*.key; do
          [ -e "$f" ] || continue
          case "$(basename "$f" .key)" in
            ${lib.concatStringsSep "|" keys.names}) ;;
            *) echo "aeon-consumer-keys: note — $(basename "$f") is not declared (hand-placed?); left untouched" >&2 ;;
          esac
        done
      '';
    })
  ];
}
