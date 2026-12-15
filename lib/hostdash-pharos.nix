# NIX-612. The deployed board is local to the host. Only its bounded service
# observations go to the beacon. Local links are owned by the operator here.
{
  host,
  baseSpec,
  exporter ? null,
  # Deliberately opt in separately from a HostDash or Pharos pin update.
  selected ? [ ],
}:
let
  links = {
    csb0 = "https://cs0.barta.cm/";
    csb1 = "https://cs1.barta.cm/";
    hsb0 = "http://hsb0.lan/";
    hsb1 = "http://hsb1.lan/";
    hsb8 = "http://hsb8.lan/";
    hsb9 = "http://hsb9.lan/";
  };
  enabled = builtins.elem host selected && exporter != null;
  beacon = baseSpec.services.pharos-beacon;
  server = baseSpec.services.pharosd;
in
assert builtins.all (name: builtins.hasAttr name links) selected;
{
  exporter = if enabled then exporter else null;
  spec =
    if !enabled then
      baseSpec
    else
      baseSpec
      // {
        services =
          baseSpec.services
          // {
            pharos-beacon = beacon // {
              environment = beacon.environment ++ [ "PHAROS_HOSTDASH_FILE=/hostdash/services.json" ];
              # Bind the directory so atomic replacement is visible on the next heartbeat.
              volumes = beacon.volumes ++ [ "/var/lib/hostdash-pharos:/hostdash:ro" ];
            };
          }
          // (
            if host == "csb1" then
              {
                pharosd = server // {
                  environment = server.environment ++ [ "PHAROS_HOSTDASH_LINKS=${builtins.toJSON links}" ];
                };
              }
            else
              { }
          );
      };
}
