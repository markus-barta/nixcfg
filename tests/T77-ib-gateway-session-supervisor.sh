#!/usr/bin/env bash
# HOSTD-58 / OPS-1127 paper IB Gateway session supervisor contract.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
module="${repo}/modules/ib-gateway-session/default.nix"
helper="${repo}/modules/ib-gateway-session/supervisor.py"
guard="${repo}/modules/ib-gateway-session/guard.py"
host="${repo}/hosts/hsb0/configuration.nix"
compose="${repo}/hosts/hsb0/docker/compose-spec.nix"
docs="${repo}/hosts/hsb0/docs/IB-GATEWAY.md"

# Includes OPS-377 enrollment ordering, live-shape exits and retirement fixtures.
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest \
  discover -s "${repo}/tests" -p 'test_ib_gateway*.py' -v
nix-instantiate --parse "${module}" >/dev/null
# Only clean runs succeed; an uncaught Python crash (exit 1) must be red.
grep -Fq 'SuccessExitStatus = [ 0 ];' "${module}"

grep -Fq '../../modules/ib-gateway-session' "${host}"
grep -Fq 'nixcfg.ibGatewaySession' "${host}"
grep -Fq 'transport = "email-agent-bus"' "${host}"
grep -Fq 'ib-gateway-session' "${module}"
grep -Fq 'OnCalendar = "*:0/5"' "${module}"
# Match literal Nix interpolation, not a shell variable.
# shellcheck disable=SC2016
grep -Fq '/run/lock/compose-${stack.stackName}.lock' "${module}"
grep -Fq 'notificationEnvFile' "${module}"
grep -Fq 'IBGSS_NOTIFICATION_ENV' "${module}"
grep -Fq 'LoadCredential' "${module}"
grep -Fq 'hsb0-gateway-notify-config.age' "${host}"
grep -Fq 'ALLOWED_SERVICE = "ib-gateway"' "${helper}"
grep -Fq '"--no-deps"' "${helper}"
grep -Fq 'PORT_API = 4002' "${helper}"
grep -Fq 'PORT_RELAY = 4004' "${helper}"
grep -Fq 'construct_declared_sender' "${helper}"
grep -Fq 'observed_at' "${helper}"
grep -Fq 'LISTEN_STATE = "0A"' "${helper}"
grep -Fq 'fsync_directory' "${helper}"
grep -Fq '/proc/1/stat' "${helper}"
# The guard stays small, starts no process, and sees the live output without the log driver.
if [ "$(wc -l <"${guard}")" -gt 200 ] || grep -Fq 'subprocess' "${guard}" ||
  ! grep -Fq 'attach?logs=1&stream=1&stdout=1&stderr=1' "${guard}"; then
  printf 'the log guard must stay a small process on the Docker socket\n' >&2
  exit 1
fi
grep -Eq 'cp .*/guard\.py' "${module}"
grep -Eq 'cp .*/login_patterns\.py' "${module}"
grep -Fq 'ib-gateway-session/operator-clear' "${docs}"
grep -Fq 'ib-gateway-session/manual-start' "${docs}"
# Codex 11: before a rollback the gateway's own log counts, not the supervisor's last entry.
rollback="$(sed -n '/^### Rollback/,/^### /p' "${docs}")"
grep -Fq 'docker logs ib-gateway' <<<"${rollback}"
grep -Fq 'systemctl stop ib-gateway-session.timer ib-gateway-session.service ib-gateway-guard.service' <<<"${rollback}"
grep -Fq '100.64.0.6:4002' "${compose}"
grep -Fq 'TRADING_MODE=paper' "${compose}"
grep -Fq '0fa2' "${compose}"
# Match the literal awk field expression in the declared healthcheck.
# shellcheck disable=SC2016
grep -Fq 'toupper($4)' "${compose}"

if grep -Fq "grep -qi ':0fa2 '" "${compose}"; then
  printf 'ib-gateway healthcheck must not naive-grep :0fa2 (matches TIME_WAIT/remote)\n' >&2
  exit 1
fi
if grep -Fq '100.64.0.6:4001' "${compose}"; then
  printf 'ib-gateway must not publish live 4001\n' >&2
  exit 1
fi
# One start command, naming only the gateway; it lives in compose_start_argv.
if [ "$(grep -Fc '"up",' "${helper}")" != 1 ] || grep -Eq '"restart"|"--remove-orphans"|--profile"' "${helper}"; then
  printf 'supervisor must start only ib-gateway, by its one start command\n' >&2
  exit 1
fi
if grep -Fq '_parse_docker_up_since' "${helper}"; then
  printf 'must not derive generation from rounded docker ps Status age\n' >&2
  exit 1
fi
if grep -Eq 'docker inspect|/containers/[^"]*/json' "${helper}" "${guard}"; then
  printf 'neither supervisor nor guard may docker inspect a container\n' >&2
  exit 1
fi
if grep -Fq 'telegram://' "${module}" "${helper}" "${host}"; then
  printf 'must not invent a telegram endpoint\n' >&2
  exit 1
fi

# The spec that reaches hsb0, and proof that the module refuses every weaker one.
nix-instantiate --eval --strict --json --expr "
  let
    lib = import <nixpkgs/lib>;
    spec = import ${compose};
    gateway = spec.services.ib-gateway;
    accepted = services: postRecreate: lib.all (item: item.assertion) (import ${module} {
      inherit lib;
      pkgs = { };
      config.nixcfg.ibGatewaySession = { enable = true; alert.enable = false; };
      config.nixcfg.composeStack = {
        enable = true; stackName = \"hsb0\"; inherit postRecreate; spec = { inherit services; };
      };
    }).config.content.assertions;
    changed = change: accepted (spec.services // { ib-gateway = gateway // change; }) [ ];
    needing = value: accepted (spec.services // { other.depends_on = value; }) [ ];
  in {
    environment = gateway.environment;
    good = accepted spec.services [ \"hsb0-home\" ];
    refused = {
      noProfile = changed { profiles = [ ]; };
      dockerRestarts = changed { restart = \"unless-stopped\"; };
      otherSettings = changed { volumes = [ ]; };
      unframedLog = changed { tty = true; };
      recreated = accepted spec.services [ \"ib-gateway\" ];
      neededByList = needing [ \"ib-gateway\" ];
      neededByAttrs = needing { ib-gateway.condition = \"service_started\"; };
    };
  }
" | python3 -c '
import json, sys

spec = json.load(sys.stdin)
if not spec["good"] or any(spec["refused"].values()):
    sys.exit("ib-gateway start guards are wrong: " + json.dumps(spec["refused"]))
wanted = {
    "AUTO_RESTART_TIME=", "AUTO_LOGOFF_TIME=11:00 PM", "TWOFA_TIMEOUT_ACTION=exit",
    "RELOGIN_AFTER_TWOFA_TIMEOUT=no", "TIME_ZONE=Europe/Vienna",
}
if not wanted <= set(spec["environment"]):
    sys.exit("ib-gateway login environment misses " + repr(wanted - set(spec["environment"])))
'

# "system prune" deletes the stopped gateway container.
if grep -Eq '^[^#]*system prune' "${host}" || ! grep -Fq 'image prune -f"' "${host}" ||
  ! grep -Fq 'builder prune -f"' "${host}"; then
  printf 'hsb0 docker-prune must prune only images and build cache\n' >&2
  exit 1
fi

printf 'HOSTD-58 / OPS-1127 ib-gateway session supervisor contract: OK\n'
