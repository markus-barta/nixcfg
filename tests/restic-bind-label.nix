# OPS-1064: re-evaluate the host's Compose spec and the real renderer with
# one file changed at a time. Never modify a working tree or build a system.
{
  name,
  host,
  lib,
  inputs,
}:
let
  dir = ../hosts + "/${name}";
  # T37's CI job does not evaluate hsb0's private Hausnetz input.
  publicOnly = name == "hsb0" && builtins.getEnv "GITHUB_ACTIONS" == "true";
  render =
    load:
    let
      spec =
        if publicOnly then
          load (dir + "/docker/compose-spec.nix")
        else
          (load (dir + "/configuration.nix") {
            inherit lib inputs;
            inherit (host) config pkgs;
          }).nixcfg.composeStack.spec;
      module = import ../modules/shared/compose-stack {
        inherit lib;
        pkgs = if publicOnly then { } else host.pkgs;
        config = {
          nixcfg.composeStack = {
            inherit spec;
            before = if publicOnly then { enabled = false; } else host.config.nixcfg.composeStack.before;
            # OPS-430: the host's list, so that the result is the host's own.
            hostRootCertificates =
              if publicOnly then
                {
                  services = [ ];
                  nodeServices = [ ];
                }
              else
                host.config.nixcfg.composeStack.hostRootCertificates;
          };
          environment = lib.optionalAttrs (!publicOnly) { inherit (host.config.environment) etc; };
          networking =
            if publicOnly then
              {
                nameservers = [ ];
                search = [ ];
              }
            else
              host.config.networking;
        };
      };
    in
    module.options.nixcfg.composeStack.renderedSpec.default;
  baseline = render import;
  restic = baseline.services.restic-cron-hetzner;
  label = service: lib.findSingle (lib.hasPrefix "ops.restic-binds-sha256=") null null service.labels;
  before = label restic;
  bindLabel = import ../lib/restic-bind-label.nix (dir + "/docker");
  # Exercise both Compose syntaxes outside restic-cron, including a sibling
  # file. The digest must include their bytes and no runtime or volume data.
  extraBinds = [
    "./compose-spec.nix:/spec:ro"
    {
      type = "bind";
      source = "../configuration.nix";
      target = "/config";
    }
    "./restic-cron:/directory:ro"
    "/run/agenix/fixture:/credential:ro"
    "/var/lib:/data:ro"
    "backup:/volume"
    "/anonymous"
    {
      type = "volume";
      source = "backup";
      target = "/named";
    }
  ];
  expectedInputs = [
    {
      source = "../configuration.nix";
      target = "/config";
      sha256 = builtins.hashFile "sha256" (dir + "/configuration.nix");
    }
    {
      source = "./compose-spec.nix";
      target = "/spec";
      sha256 = builtins.hashFile "sha256" (dir + "/docker/compose-spec.nix");
    }
  ];
  # Include any relative file bind, even outside restic-cron. The hsb9
  # ./mounts sources are runtime directories and may be absent here.
  sources = map (
    v: if builtins.isString v then builtins.head (lib.splitString ":" v) else v.source or ""
  ) restic.volumes;
  files = builtins.filter (
    src:
    (lib.hasPrefix "./" src || lib.hasPrefix "../" src)
    && builtins.pathExists (dir + "/docker/${src}")
    && builtins.readFileType (dir + "/docker/${src}") != "directory"
  ) sources;
  check =
    src:
    let
      file = dir + "/docker/${src}";
      # Only redirect this input to a copy with one extra byte. The real
      # hashFile, paths, volume selection, sort and aggregate stay in use.
      scope = {
        import = builtins.scopedImport scope;
        builtins = builtins // {
          hashFile =
            algo: path:
            builtins.hashFile algo (
              if path == file then builtins.toFile "restic-mutated" (builtins.readFile file + "\n") else path
            );
        };
      };
      changed = render scope.import;
      after = label changed.services.restic-cron-hetzner;
      expected = lib.recursiveUpdate baseline {
        services.restic-cron-hetzner.labels = map (l: if l == before then after else l) restic.labels;
      };
    in
    if after != null && after != before && changed == expected then
      true
    else
      throw "${name}: changing ${src} must change exactly the Restic bind label";
in
assert publicOnly || baseline == host.config.nixcfg.composeStack.renderedSpec;
assert before != null && builtins.match "ops[.]restic-binds-sha256=[0-9a-f]{64}" before != null;
assert before == bindLabel (lib.reverseList restic.volumes);
assert
  bindLabel extraBinds
  == "ops.restic-binds-sha256=${builtins.hashString "sha256" (builtins.toJSON expectedInputs)}";
assert !(builtins.tryEval (bindLabel [ "../../../../outside:/escape" ])).success;
assert builtins.length files >= 5;
assert builtins.all check files;
"${name}: ${toString (builtins.length files)} Restic file mutations changed only the bind label\n"
