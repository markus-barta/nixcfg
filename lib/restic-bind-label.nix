# Git replaces single-file binds by inode. Give Compose a new service
# definition on switch (including a source revert) without hashing runtime
# data, agenix paths or the absolute path of the checkout.
dockerDir: volumes:
let
  mount =
    volume:
    if builtins.isAttrs volume then
      volume
    else
      let
        parts = builtins.match "([^:]+):([^:]+)(:.*)?" volume;
      in
      if parts == null then
        { }
      else
        {
          source = builtins.elemAt parts 0;
          target = builtins.elemAt parts 1;
        };
  path = bind: dockerDir + "/${bind.source}";
  files = builtins.filter (
    bind:
    builtins.match "[.]/restic-cron/.+" (bind.source or "") != null
    && builtins.readFileType (path bind) != "directory"
  ) (map mount volumes);
  inputs = map (bind: {
    inherit (bind) source target;
    sha256 = builtins.hashFile "sha256" (path bind);
  }) (builtins.sort (a: b: a.target < b.target) files);
in
"ops.restic-binds-sha256=${builtins.hashString "sha256" (builtins.toJSON inputs)}"
