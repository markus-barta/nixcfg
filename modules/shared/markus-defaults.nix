# ╔══════════════════════════════════════════════════════════════════════════════╗
# ║         INSPR-context defaults: Markus's personal nixcfg                    ║
# ╚══════════════════════════════════════════════════════════════════════════════╝
#
# Studio-side defaults (per the atelier pattern; "Pattern β" in older docs).
# The shared atelier — public inspr-modules library at
# github.com/inspr-at/inspr-modules — provides only mechanics. This
# module provides the values that make those mechanics specific to Markus's
# personal studio (his context).
#
# Imported by every macOS host home.nix in this nixcfg. Future studios
# (family, paid-product context flakes) will define their own
# equivalent defaults file with their own identities / instances /
# patterns — each studio consumes the same atelier and provides its own
# private values.
#
# What this provides:
#   - inspr.git-identity.{identities, default, contexts}
#       Personal (Markus Barta <markus@barta.com>) as default.
#       (former work context retired post-exit — INSPR-241.)
#
#   - inspr.git.atelier.personal (INSPR-170)
#       Strategy B SSH auth (per-host user keys) for fleet-wide federated
#       git push/pull. Each host gets a personal keypair,
#       materialized via inspr.secrets.agents from the host's age/host/<h>/
#       directory. github.com pubkeys are registered on the matching
#       account (markus-barta). The `hostKeys` lookup
#       below maps `hostname` (extraSpecialArg) to the host-specific
#       key filenames + pubkeys.
#
#   - inspr.cli.fleet
#       The six public service and routing values used by the inspr CLI. The
#       generated XDG file contains no credential; authentication remains in
#       the OS keyring or the service-specific secret stores.
#
# Note: this module DOESN'T enable anything by itself — it just declares
# values. The host's home.nix still needs `inspr.git-identity.enable = true`
# / `inspr.git.atelier.personal.enable = true` etc. to actually
# apply.
#
{
  config,
  options,
  lib,
  inputs,
  hostname ? null,
  # OPS-846: always passed by the module system (flake commonArgs, private nixcfg-secrets
  # input). A direct import (tests) must pass stubs; these defaults only explain that.
  secretPath ? (
    rel:
    throw "OPS-846: secretPath comes from flake commonArgs; pass a stub when importing this file directly (${rel})"
  ),
  secretsDir ? throw "OPS-846: secretsDir comes from flake commonArgs; pass a stub when importing this file directly",
  ...
}:

let
  # Agent secrets of THIS host in one of the two rule files of nixcfg-secrets:
  # everything under agents/shared/, and agents/host/<hostname>/.
  agentFilesIn =
    ruleFile:
    builtins.filter (
      k:
      lib.hasPrefix "agents/shared/" k || (hostname != null && lib.hasPrefix "agents/host/${hostname}/" k)
    ) (builtins.attrNames (import "${secretsDir}/${ruleFile}"));
  # OPS-905: hybrid files are declared in secrets-pq.nix, like the servers' files.
  hybridAgentFiles = agentFilesIn "secrets-pq.nix";
  nativeIdentitiesSupported = options.inspr.secrets.agents ? nativeIdentityFiles;

  # ── Per-host SSH key data for INSPR-170 (atelier Strategy B) ───────────
  # Keyed by the extraSpecialArg hostname (matches the agent-secrets
  # host directory and the .age basename). Pubkeys are PUBLIC — registered
  # on github.com on the matching account, committed here for audit.
  # To add a new host: generate a keypair, paste pubkey here, encrypt
  # privkey to agents/host/<hostname>/<keyName>.age in nixcfg-secrets.
  hostKeys = {
    "mbp0" = {
      personal = {
        keyName = "m5-personal-userkey";
        pubKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIM4sg88Rp+eGESk20Wo+1KNbKkluZFsGiZ+u6vnd9Whb m5-personal-userkey 2026-05-12";
      };
    };
    # mbp2607: personal only. (mbp0's former work push key removed post-exit — INSPR-241.)
    "mbp2607" = {
      personal = {
        keyName = "mbp2607-personal-userkey";
        pubKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDSreCb3wozn5fCvBkwDD9XHcwz0+ktpFhEQJixOA3zw mbp2607-personal-userkey 2026-07-03";
      };
    };
  };

  # Lookup or null. Hosts not in the table get atelier-disabled-by-default
  # (no keys, options exist but `.enable = false` means nothing renders).
  thisHostKeys = if hostname == null then null else hostKeys.${hostname} or null;

  # Helper: build a userKey option set pointing at the materialized .env
  # file under ~/.inspr/secrets/agents/ (where inspr.secrets.agents
  # places them at HM activation). `.env` extension is an agent-secrets
  # filename quirk; SSH does not care — file content is an ed25519 key.
  mkUserKey = entry: {
    privateKeyPath = "${config.home.homeDirectory}/.inspr/secrets/agents/${entry.keyName}.env";
    pubKey = entry.pubKey;
  };
in

{
  # ── Bundle: import all three INSPR public modules so Markus's hosts
  # need to import only `markus-defaults.nix` (this file) plus call
  # `inspr.X.enable = true` for whichever they want active. Importing
  # an HM module without enabling it costs nothing at runtime — the
  # module's `config` is wrapped in `lib.mkIf cfg.enable`, so unused
  # modules are inert. This keeps host home.nix files compact and
  # consistent across the fleet.
  imports = [
    inputs.inspr-modules.homeManagerModules.agent-secrets
    inputs.inspr-modules.homeManagerModules.devenv-direnv-fix
    inputs.inspr-modules.homeManagerModules.git-identity
    inputs.inspr-modules.homeManagerModules.git-atelier-credentials
    inputs.inspr-modules.homeManagerModules.inspr-cli
    ./pq-age-identity-home.nix # OPS-905: hybrid age identity next to the SSH key
  ];

  # NIX-375: private-studio composition of the public parameterized module.
  # These are public endpoints and stable local aliases only. Keep credentials
  # out of this world-readable XDG file.
  inspr.cli.fleet = {
    headscaleUrl = "https://hs.barta.cm";
    tailnetName = "hs.barta.cm";
    paimosUrl = "https://aeon.barta.cm";
    paimosInstance = "ppm";
    pharosUrl = "https://pharos.barta.cm";
    pharosHost = "csb1";
    # INSPR-548: the public CLI no longer assumes a workspace layout.
    nixcfgDir = "${config.home.homeDirectory}/Code/nixcfg";
    insprDir = "${config.home.homeDirectory}/Code/inspr";
    nixcfgRepoUrl = "https://github.com/markus-barta/nixcfg.git";
  };

  # OPS-905: fail at evaluation, with the names, if a file of this host is already
  # hybrid but the pinned inspr-modules cannot open it yet.
  assertions = [
    {
      assertion = nativeIdentitiesSupported || hybridAgentFiles == [ ];
      message = "OPS-905: the pinned inspr-modules cannot open hybrid agent secrets yet (${lib.concatStringsSep ", " hybridAgentFiles})";
    }
  ];

  inspr.secrets.agents = {
    # Where the encrypted agent .age files live: the agents/ directory of the
    # private nixcfg-secrets input (OPS-846), copied to its own store path by
    # secretPath.
    encryptedRoot = secretPath "agents";

    # Eval-time validation: derive the expected secret list directly from the
    # rule files so the recipient declarations are the single source of truth.
    # If a declared .age is untracked-in-git (invisible to the flake source
    # closure), agent-secrets throws with a clear remediation hint instead of
    # silently skipping (NIX-1861, 2026-05-25 root cause).
    # "agents/shared/HOMEWIFI.age" → "HOMEWIFI"
    requireFiles = map (k: lib.removeSuffix ".age" (lib.last (lib.splitString "/" k))) (
      agentFilesIn "secrets.nix" ++ hybridAgentFiles
    );
  }
  # OPS-905: the Mac's hybrid identity, used next to the SSH key.
  // lib.optionalAttrs nativeIdentitiesSupported {
    nativeIdentityFiles = lib.optional config.nixcfg.homePqAgeIdentity.enable config.nixcfg.homePqAgeIdentity.identityPath;
  };

  inspr.git-identity = {
    default = lib.mkDefault "personal";

    identities = {
      personal = {
        name = "Markus Barta";
        email = "markus@barta.com";
      };
    };
  };

  # ── INSPR-170: fleet-wide federated git auth via atelier Strategy B ───
  # One personal atelier per host, carrying ONE user-level SSH key registered
  # on the markus-barta GitHub account. Owner-prefix URL rewrites pull every
  # repo under markus-barta/* through the personal alias. Per-atelier author
  # identity stays owned by inspr.git-identity (path-/URL-includeIf already
  # in place) — atelier.git.{userName,userEmail} intentionally left unset to
  # avoid duplicate includeIf entries. (former work atelier retired post-exit,
  # INSPR-241.)
  #
  # Enable flag here is `mkDefault false` so a host that doesn't want the
  # atelier can opt out. Hosts in `hostKeys` set `.enable = true` from
  # their home.nix.
  inspr.git.atelier = lib.mkIf (thisHostKeys != null) {
    personal = {
      enable = lib.mkDefault false;
      forge = {
        kind = "github";
        url = "https://github.com";
        owner = "markus-barta";
      };
      credentials.userKey = mkUserKey thisHostKeys.personal;
    };
  };
}
