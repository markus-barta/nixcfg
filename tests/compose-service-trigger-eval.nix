# OPS-1039: which units a switch restarts when only a service's secret, or only the spec, changed.
# Synthetic stack on public nixpkgs; a switch restarts a unit exactly when its file differs.
let
  evaluate =
    image: composeStack:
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
            postRecreate = [ "home" ];
          };
        }
        {
          nixcfg.composeStack = composeStack // {
            # In one place, because spec does not merge.
            spec.services = {
              home.image = "home";
              smtp.image = image;
              restic-cron-hetzner.build = ".";
            };
          };
        }
      ];
    }).config;
  stack = secret: image: evaluate image { serviceRestartTriggers.smtp = [ secret ]; };
  base = stack "/secret/one" "relay:1";
  changed =
    other:
    builtins.filter (
      name:
      builtins.unsafeDiscardStringContext (toString base.systemd.units.${name}.unit)
      != builtins.unsafeDiscardStringContext (toString other.systemd.units.${name}.unit)
    ) (builtins.attrNames base.systemd.units);
  unit = base.systemd.services.compose-lab-smtp;
  typo = evaluate "relay:1" { serviceRestartTriggers.smpt = [ "/secret/one" ]; };
  prepared = evaluate "relay:1" {
    reconcile = false;
    serviceRestartTriggers.smtp = [ "/secret/one" ];
  };
  updater = evaluate "relay:1" { autoUpdate.enable = true; };
  disabled = evaluate "relay:1" {
    autoUpdate = {
      enable = true;
      backup.enable = false;
    };
  };
  enabled = evaluate "relay:1" {
    autoUpdate = {
      enable = true;
      backup.enable = true;
    };
  };
  before = enabled.systemd.services.compose-lab-update;
in
assert
  updater.systemd.units."compose-lab-update.service".unit
  == disabled.systemd.units."compose-lab-update.service".unit;
assert builtins.match ".*compose-before-update.*" before.script != null;
assert builtins.match ".*/bin/container-before recover" before.postStop != null;
assert
  enabled.systemd.timers.compose-lab-update.timerConfig
  == updater.systemd.timers.compose-lab-update.timerConfig;
assert
  enabled.nixcfg.composeStack.renderedSpec.services.restic-cron-hetzner.environment.RESTIC_BIN
  == "/usr/local/bin/compose-before-restic";
assert enabled.nixcfg.composeStack.autoUpdate.backup.timeout == 600;
assert changed (stack "/secret/two" "relay:1") == [ "compose-lab-smtp.service" ];
assert changed (stack "/secret/one" "relay:2") == [ "compose-lab.service" ];
assert
  builtins.match ".*/flock -w 570 /run/lock/compose-lab.lock .*/docker-compose -p docker -f /etc/compose/lab/docker-compose.yml +up -d --no-deps smtp\n" unit.script
  != null;
# Inactive units are never restarted, and the network comes from the reconcile.
assert unit.wantedBy == [ "multi-user.target" ] && unit.serviceConfig.RemainAfterExit;
assert builtins.elem "compose-lab.service" unit.after;
assert !(prepared.systemd.services ? compose-lab-smtp);
assert builtins.any (
  a: !a.assertion && builtins.match "composeStack: serviceRestartTriggers.*" a.message != null
) typo.assertions;
true
