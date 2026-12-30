# OPS-1184: applied to the complete hsb0 configuration in CI. The units that start hausnetz follow the link, and apart from
# the path of the program they are word for word what hausnetz's own module makes, the invoice reader included.
system:
let
  inherit (system) lib;
  plain =
    (system.extendModules { modules = [ { nixcfg.hausnetzVersion.enable = lib.mkForce false; } ]; })
    .config;
  inherit (system) config;
  text = value: builtins.unsafeDiscardStringContext (toString value);
  units = config.systemd.services;
  own = plain.systemd.services;
  pinned = text (lib.getExe plain.services.hausnetz.package);
  followed = text (lib.getExe config.services.hausnetz.package);
  follows =
    ours: theirs:
    lib.hasInfix followed (text ours)
    && !(lib.hasInfix pinned (text ours))
    && builtins.replaceStrings [ followed ] [ pinned ] (text ours) == text theirs;
  reader = "hausnetz-invoice-reader@";
in
{
  enabled = config.nixcfg.hausnetzVersion.enable;
  service = follows units.hausnetz.serviceConfig.ExecStart own.hausnetz.serviceConfig.ExecStart;
  atTheStop = follows units.hausnetz.serviceConfig.ExecStopPost own.hausnetz.serviceConfig.ExecStopPost;
  leases = follows units.hausnetz-leases.serviceConfig.ExecStart own.hausnetz-leases.serviceConfig.ExecStart;
  readerIsTheModulesOwn =
    units.${reader}.serviceConfig.ExecStart == own.${reader}.serviceConfig.ExecStart
    && lib.hasInfix pinned (text units.${reader}.serviceConfig.ExecStart);
  # Another unit that starts the program would need a look: does it follow, may it follow?
  noOtherUnit =
    builtins.filter (
      name:
      lib.any (value: lib.hasInfix pinned (text value) || lib.hasInfix followed (text value)) (
        lib.attrValues (
          lib.filterAttrs (key: _: lib.hasPrefix "Exec" key) (units.${name}.serviceConfig or { })
        )
      )
    ) (builtins.attrNames units) == [
      "hausnetz"
      reader
      "hausnetz-leases"
    ];
  # Another pinned release means another link, made before any unit starts.
  linkOfThisPin = lib.hasInfix "/run/hausnetz-version/hausnetz-${builtins.substring 0 12 config.nixcfg.hausnetzVersion.source.rev}" (
    text config.system.activationScripts.script
  );
  heldWhileCopied =
    let
      hold = "!/run/hausnetz-version/hausnetz-${
        builtins.substring 0 12 config.nixcfg.hausnetzVersion.source.rev
      }.hold";
    in
    units.hausnetz.unitConfig.ConditionPathExists == hold
    && units.hausnetz-leases.unitConfig.ConditionPathExists == hold;
  deployLock = config.nixcfg.hausnetzVersion.deployLock == "/run/hsb0-deploy.lock";
}
