# OPS-678: evaluate the complete csb1 config, including upstream runner defaults.
{ config, lib }:
assert lib.assertMsg (config.networking.hostName == "csb1") "OPS-678: expected csb1";
{
  runnerRetired = lib.assertMsg (
    !(config.services.github-runners ? csb1-hausv)
  ) "OPS-678: retired runner must be absent";
  unitRetired = lib.assertMsg (
    !(config.systemd.services ? github-runner-csb1-hausv)
  ) "OPS-678: retired runner unit must be absent";
  pullTokenRetired = lib.assertMsg (
    !(config.age.secrets ? "${config.networking.hostName}-hausv-ghcr-pull")
  ) "OPS-911: retired HAUSV pull credential must be absent";
}
