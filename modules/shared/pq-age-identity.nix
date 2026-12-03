# OPS-841 — host-local post-quantum hybrid age identity for agenix (pilot).
#
# agenix decrypts with the SSH host keys (ed25519 = X25519 inside age). Every
# .age file in this public repository is therefore only as strong as X25519.
# age >= 1.3 adds native ML-KEM-768 + X25519 hybrid recipients (`age1pq1…`);
# a file wrapped only to hybrid recipients needs both halves broken.
#
# This module gives a host its own hybrid identity, generated on the host at
# first activation (like the SSH host keys: the private half never leaves the
# host and is never in the Nix store), and adds it to `age.identityPaths` next
# to the SSH host keys. The public recipient is written beside it so it can be
# collected (ssh <host> cat /etc/age/pq-recipient.txt) and used for files that
# this host must decrypt. Nothing here encrypts or decrypts a secret by itself.
#
# Safety:
# - an existing identity is never overwritten (age-keygen refuses, and the
#   script only generates when the file is missing or empty);
# - a failure leaves the SSH host keys in place, so classic files still decrypt
#   (agenix skips unreadable identity paths).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.pqAgeIdentity;
  age = pkgs.age;
in
{
  options.services.pqAgeIdentity = {
    enable = lib.mkEnableOption "a host-local post-quantum hybrid (ML-KEM-768 + X25519) age identity for agenix";

    identityPath = lib.mkOption {
      type = lib.types.str;
      default = "/etc/age/pq-identity.txt";
      description = "Private hybrid identity, root-only (0400). Generated on the host; never copied off it.";
    };

    recipientPath = lib.mkOption {
      type = lib.types.str;
      default = "/etc/age/pq-recipient.txt";
      description = "Public `age1pq1…` recipient derived from the identity (0444).";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = lib.versionAtLeast age.version "1.3.0";
        message = "services.pqAgeIdentity needs age >= 1.3.0 for ML-KEM-768 + X25519 hybrid keys (have ${age.version}).";
      }
      {
        assertion = lib.hasSuffix "/bin/age" config.age.ageBin && lib.hasInfix "-age-" config.age.ageBin;
        message = "services.pqAgeIdentity expects agenix to decrypt with upstream age (age.ageBin = ${config.age.ageBin}).";
      }
    ];

    # Merge with agenix's default (the SSH host keys) instead of replacing it.
    age.identityPaths = lib.mkOptionDefault [ cfg.identityPath ];

    system.activationScripts.pqAgeIdentity = {
      deps = [ "specialfs" ];
      # Everything runs in one subshell whose failure only prints a warning:
      # this step must never fail the activation (NixOS' ERR trap) and must
      # never leave an unusable file at the identity path, because age refuses
      # to decrypt when any -i identity is malformed, even if another one fits.
      text = ''
        (
          _pq_id=${lib.escapeShellArg cfg.identityPath}
          _pq_rcpt=${lib.escapeShellArg cfg.recipientPath}
          _pq_keygen=${age}/bin/age-keygen
          _pq_dir="$(dirname "$_pq_id")"
          _pq_valid() { [ -s "$1" ] && "$_pq_keygen" -y "$1" 2>/dev/null | grep -q '^age1pq1'; }
          install -d -m 0755 -o root -g root "$_pq_dir" "$(dirname "$_pq_rcpt")" || exit 1
          if [ -e "$_pq_id" ] && ! _pq_valid "$_pq_id"; then
            # Keep it for inspection, but outside agenix's identity paths.
            mv -f "$_pq_id" "$_pq_id.invalid-$(date +%s)" || exit 1
            echo "[pq-age] WARNING: set aside an unusable $_pq_id" >&2
          fi
          if [ ! -e "$_pq_id" ]; then
            # Stage, validate, then publish with one rename (never a partial file).
            _pq_new="$_pq_dir/.pq-identity.new.$$"
            rm -f "$_pq_new" || exit 1
            ( umask 077 && "$_pq_keygen" -pq -o "$_pq_new" 2>/dev/null ) || { rm -f "$_pq_new"; exit 1; }
            _pq_valid "$_pq_new" || { rm -f "$_pq_new"; exit 1; }
            { chown root:root "$_pq_new" && chmod 0400 "$_pq_new" && mv -n "$_pq_new" "$_pq_id"; } || { rm -f "$_pq_new"; exit 1; }
            rm -f "$_pq_new"
            echo "[pq-age] generated a hybrid age identity at $_pq_id"
          fi
          _pq_valid "$_pq_id" || exit 1
          { chown root:root "$_pq_id" && chmod 0400 "$_pq_id"; } || exit 1
          if "$_pq_keygen" -y "$_pq_id" > "$_pq_rcpt.tmp" 2>/dev/null && grep -q '^age1pq1' "$_pq_rcpt.tmp" \
            && chmod 0444 "$_pq_rcpt.tmp" && mv -f "$_pq_rcpt.tmp" "$_pq_rcpt"; then
            :
          else
            rm -f "$_pq_rcpt.tmp"
            exit 1
          fi
        ) || echo "[pq-age] WARNING: hybrid identity step failed; agenix keeps using the SSH host keys" >&2
      '';
    };

    # agenix must see the identity on the activation that first creates it.
    system.activationScripts.agenixInstall.deps = [ "pqAgeIdentity" ];
  };
}
