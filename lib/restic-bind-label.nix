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
  # Resolve .. within the checkout only. Check parents first so a symlink
  # cannot turn a relative bind into a read from the host.
  checkoutType =
    file:
    let
      parent = builtins.dirOf file;
      parentType = checkoutType parent;
    in
    if file == ../. then
      "directory"
    else if file == /. then
      throw "Restic bind source must stay inside the checkout"
    else if parentType == "missing" then
      "missing"
    else if parentType == "directory" then
      (builtins.readDir parent).${builtins.baseNameOf file} or "missing"
    else
      throw "Expected a checkout directory for Restic bind parent";
  files = builtins.filter (
    bind:
    (bind.type or "bind") == "bind"
    && builtins.match "[.][.]?/.*" (bind.source or "") != null
    && (
      let
        kind = checkoutType (path bind);
      in
      # hsb9's runtime directories can be absent in a clean checkout.
      if
        kind == "missing"
        && builtins.elem bind.source [
          "./mounts/homeassistant"
          "./mounts/mosquitto"
        ]
      then
        false
      else if kind == "directory" then
        false
      else if kind == "regular" then
        true
      else
        throw "Expected a regular checkout file for Restic bind ${bind.source}"
    )
  ) (map mount volumes);
  inputs = map (bind: {
    inherit (bind) source target;
    sha256 = builtins.hashFile "sha256" (path bind);
  }) (builtins.sort (a: b: a.target < b.target) files);
in
"ops.restic-binds-sha256=${builtins.hashString "sha256" (builtins.toJSON inputs)}"
