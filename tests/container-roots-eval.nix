# OPS-430: services listed in hostRootCertificates get the host's certificate folder, no others do.
let
  stack =
    hostRootCertificates:
    (import <nixpkgs/nixos/lib/eval-config.nix> {
      system = "x86_64-linux";
      modules = [
        ../modules/shared/compose-stack
        {
          virtualisation.docker.enable = true;
          system.stateVersion = "26.05";
          nixcfg.composeStack = {
            enable = true;
            project = "docker";
            stackName = "lab";
            inherit hostRootCertificates;
            spec.services = {
              go.image = "go";
              list = {
                image = "node";
                volumes = [ "data:/data" ];
                environment = [ "TZ=Europe/Vienna" ];
              };
              set = {
                image = "node";
                environment.TZ = "Europe/Vienna";
              };
              own = {
                image = "node";
                environment = [ "NODE_OPTIONS=--max-old-space-size=256" ];
              };
              elsewhere = {
                image = "go";
                environment.SSL_CERT_FILE = "/own/roots.pem";
              };
              bound = {
                image = "go";
                volumes = [ "/own/roots.pem:/etc/ssl/certs/ca-certificates.crt:ro" ];
              };
              boundLoose = {
                image = "go";
                volumes = [ "/own:/etc/ssl//./certs/extra/" ];
              };
              beside = {
                image = "go";
                volumes = [
                  "/own:/etc/ssl/certs-own"
                  "/own:/etc/ssl/private:ro"
                  "data"
                ];
              };
              boundLong = {
                image = "go";
                volumes = [
                  {
                    type = "bind";
                    source = "/own";
                    target = "/etc/ssl/certs";
                  }
                ];
              };
              other.image = "other";
            };
          };
        }
      ];
    }).config;
  render = roots: (stack roots).nixcfg.composeStack.renderedSpec.services;
  plain = render { };
  covered = render {
    services = [
      "go"
      "list"
      "set"
    ];
    nodeServices = [
      "list"
      "set"
    ];
  };
  mount = builtins.elemAt covered.go.volumes 0;
  folder = builtins.head (builtins.split ":" mount);
  file = "SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt";
  refused =
    roots:
    builtins.any (
      a: !a.assertion && builtins.match "composeStack: .*hostRootCertificates.*" a.message != null
    ) (stack roots).assertions;
in
assert builtins.match "/nix/store/[^:]+-container-ca-certificates:/etc/ssl/certs:ro" mount != null;
assert
  covered.go == {
    image = "go";
    volumes = [ mount ];
  };
assert
  covered.list == {
    image = "node";
    volumes = [
      "data:/data"
      mount
    ];
    environment = [
      "TZ=Europe/Vienna"
      "NODE_OPTIONS=--use-openssl-ca"
      file
    ];
  };
assert
  covered.set.environment == {
    TZ = "Europe/Vienna";
    NODE_OPTIONS = "--use-openssl-ca";
    SSL_CERT_FILE = "/etc/ssl/certs/ca-certificates.crt";
  };
# Nothing changes for a service that is not listed, nor for a stack without a list.
assert covered.own == plain.own && covered.other == plain.other;
assert plain.go == { image = "go"; };
assert !(refused { });
assert refused { services = [ "typo" ]; };
assert refused {
  services = [ "go" ];
  nodeServices = [ "list" ];
};
assert refused {
  services = [ "own" ];
  nodeServices = [ "own" ];
};
# The service would read its own file next to the folder or instead of it.
assert refused { services = [ "elsewhere" ]; };
assert !(refused { services = [ "own" ]; });
# Its own mount would hide part of the folder.
assert refused { services = [ "bound" ]; };
assert refused { services = [ "boundLong" ]; };
assert refused { services = [ "boundLoose" ]; };
assert !(refused { services = [ "beside" ]; });
folder
