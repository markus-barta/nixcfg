# csb1 Janus Flow host wiring (NIX-481 / JANUS-458).
#
# This is the shared, value-free source for module and Compose wiring. It does
# not create or contain the API key. Activation requires a separately reviewed
# real Paimos project and exact authenticated Janus session subjects.
{
  # NIX-574: reviewed human reviewer, sandbox33 scope and encrypted key.
  # This binding grants only the dedicated UX test subject read-only Flow access.
  # NIX-584: Janus Flow is a classic-v1 reader (csb1-janus-flow-api-key.age).
  # Stay off until it reads Aeon (a JANUS ticket follows).
  active = false;

  # NIX-584: production PPM origin is Aeon. Kept for when Flow is re-enabled.
  paimosOrigin = "https://aeon.barta.cm";
  # Chosen only with the common-origin deployment. Null makes Janus use the
  # server origin for browser navigation without inventing a route here.
  paimosBrowserUrl = null;
  hostId = "janus-csb1";
  instanceLabel = "Janus csb1";

  # Config and API key share the private uid-100 parent Janus validates. The
  # API key is mounted as a separate inode over the directory bind.
  configFile = "/run/janus/flow-host/config.json";
  apiKeyFile = "/run/janus/flow-host/api-key";
  hostApiKeyFile = "/run/janus-flow-credential/api-key";
  # Only ciphertext is fingerprinted. Both consumers reject activation while
  # this is null; the real artifact and active=true receive one exact review.
  # OPS-846: the ciphertext moved to the private nixcfg-secrets input, which this
  # argument-free file (also imported by compose-spec.nix) cannot read. Janus is
  # retired (2026-10-31), so the revision stays null and activation fails closed;
  # a reactivation passes the fingerprint in from configuration.nix (secretPath).
  credentialRevision = null;

  # NIX-574: exact human test subject and dedicated throwaway project only.
  bindings = [
    {
      projectId = 33;
      projectRef = null;
      label = "UXQA sandbox";
      principalRefs = [ "391779593318563851" ];
    }
  ];
}
