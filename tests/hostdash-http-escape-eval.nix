let
  lib = import <nixpkgs/lib>;
in
lib.concatStringsSep " " (
  lib.mapAttrsToList (key: url: "${lib.escapeShellArg key} ${lib.escapeShellArg url}") {
    "key'$(printf injected); *" = "http://127.0.0.1:8123/it's?arg=$(printf injected)";
    second-key = "http://127.0.0.1:8002/?a=1&b=2";
  }
)
