# OPS-1184: Pharos sets its version on the host, not here. Every stack with a pharos-beacon gets this, the stack with the
# dashboard changes both together. scripts/pharos-put.sh checks the signature of a release and brings it to all hosts.
# The image lines in the specs (pharos-release.json) are the base for a host that has no record yet.
{ config, lib, ... }:
let
  cfg = config.nixcfg.composeStack;
  services = cfg.spec.services or { };
  # Its latest word since it was started counts, not an earlier one. The log also holds what it said before a restart.
  reported = ''
    since=$(docker inspect -f '{{.State.StartedAt}}' pharos-beacon)
    docker logs --since "$since" pharos-beacon 2>&1 | grep '^pharos-beacon: ' | tail -n 1 | grep -F "(HTTP 204;" >/dev/null
  '';
in
{
  config = lib.mkIf cfg.enable {
    nixcfg.composeStack.versions =
      if services ? pharosd then
        {
          pharosd = {
            "with" = [ "pharos-beacon" ];
            data = [ "/var/lib/docker/volumes/${cfg.project}_pharos_data/_data" ];
            check = ''
              curl -fsS -m 5 http://127.0.0.1:8088/healthz | grep -x ok >/dev/null
            ''
            + reported;
            # A reporter that comes up before the dashboard tries again after 60 seconds.
            wait = 180;
          };
        }
      else if services ? pharos-beacon then
        {
          pharos-beacon = {
            check = reported;
            wait = 180;
          };
        }
      else
        { };
  };
}
