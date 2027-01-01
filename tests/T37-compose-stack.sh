#!/usr/bin/env bash
# OPS-116/117 composeStack contract.
#
# The equivalence gate is the safety property the whole epic rests on: it proves
# each host's Nix spec parses to exactly the same structure as the compose YAML
# it replaces, so a migration is a reviewable no-op rather than a rewrite.
# After retiring that YAML, it checks rendering against the authored Nix spec.
#
# Everything asserted below has already failed at least once in a controlled
# test, so none of it is theoretical:
#   * a dropped service           -> caught by the gate's service-set check
#   * a silently changed bind path -> caught by deep equality
#   * dns on a bridge service      -> caught by the gate (breaks 127.0.0.11)
#   * dns on a host-network service -> invisible to the gate, caught by the
#                                      module assertion, which is why both exist
set -euo pipefail

# Match T59: macOS bash 3.2 can falsely pass failed bare [[ ]] checks.
if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf '%s: bash %s is too old -- run under bash 5: nix shell nixpkgs#yq-go nixpkgs#bash -c bash %s\n' \
    "${0##*/}" "$BASH_VERSION" "$0" >&2
  exit 2
fi

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
module="${repo}/modules/shared/compose-stack/default.nix"
gate="${repo}/tests/compose_stack_gate.py"

python3 -B -m unittest discover -s "${repo}/tests" -p test_compose_stack_gate.py

nix-instantiate --parse "${module}" >/dev/null

# --- module contract -------------------------------------------------------
# Each of these encodes a decision that is easy to undo by accident and does not
# fail loudly at build time.

# DNS must be derived, never literal — that is the whole of OPS-114.
grep -Fq 'config.networking.nameservers' "${module}"
grep -Fq 'config.networking.search' "${module}"

# Injection is scoped to host-network services. Bridge services must keep
# Docker's embedded resolver at 127.0.0.11 or container-name resolution breaks.
grep -Fq 'isHostNetwork' "${module}"

# The reconcile is what makes switch converge containers. Without the trigger
# the module is just a fancy way of writing a file.
grep -Fq 'restartTriggers' "${module}"

# Guards that protect live data and catch the duplication coming back.
grep -Fq 'orphans named volumes' "${module}"

# NIX-384: private registries. The login must be scoped to a per-unit runtime
# docker config (never root's ~/.docker), fed by --password-stdin, and removed
# again after the unit's work.
grep -Fq 'registryLogins' "${module}"
# shellcheck disable=SC2016 # literal Nix interpolation, matched verbatim in the module source
grep -Fq 'environment.DOCKER_CONFIG = "/run/${dir}"' "${module}"
grep -Fq -- '--password-stdin' "${module}"
# shellcheck disable=SC2016 # literal Nix interpolation, matched verbatim in the module source
grep -Fq 'rm -f /run/${dir}/config.json' "${module}"
grep -Fq 'duplication returning' "${module}"

# --- per-host wiring -------------------------------------------------------
# The compose project name is NOT the hostname on the home hosts: those compose
# files carry no `name:` key, so compose derived the project from the containing
# directory. hsb1's docker_opus-stream-app volume rides on it. Verified against
# the live hosts 2026-08-01.
for host in hsb0 hsb1 hsb8 hsb9 csb0; do
  grep -Fq 'autoUpdate.backup.enable = true;' "${repo}/hosts/${host}/configuration.nix"
done
if grep -Fq 'autoUpdate.backup.enable = true;' "${repo}/hosts/csb1/configuration.nix"; then exit 1; fi
for host in hsb0 hsb8; do
  grep -Fq 'image prune -f"' "${repo}/hosts/${host}/configuration.nix"
done

for host in hsb0 hsb1 hsb8 hsb9; do
  spec="${repo}/hosts/${host}/configuration.nix"
  grep -Fq 'modules/shared/compose-stack' "${spec}"
  grep -Fq 'project = "docker"' "${spec}" ||
    {
      echo "FAIL: ${host} compose project must stay \"docker\" — see OPS-116"
      exit 1
    }
done
for host in csb0 csb1; do
  spec="${repo}/hosts/${host}/configuration.nix"
  grep -Fq 'modules/shared/compose-stack' "${spec}"
  grep -Fq "project = \"${host}\"" "${spec}" ||
    {
      echo "FAIL: ${host} compose project must stay \"${host}\""
      exit 1
    }
done

# Relative paths only resolve if projectDirectory is set. Every host in this
# list has a relative build context or bind path in its compose specification.
for host in hsb0 hsb1 hsb8 hsb9 csb0 csb1; do
  grep -Fq 'projectDirectory' "${repo}/hosts/${host}/configuration.nix" ||
    {
      echo "FAIL: ${host} has relative paths and needs projectDirectory"
      exit 1
    }
done

# NIX-134: hsb1 documentation must match the post-OPS-116 operating model.
# The old home-directory compose file and hsb1-stack unit are gone; retaining
# those instructions would send an operator to an absent file and unit.
hsb1_runbook="${repo}/hosts/hsb1/docs/RUNBOOK.md"
grep -Fq 'hosts/hsb1/docker/compose-spec.nix' "${hsb1_runbook}"
grep -Fq '/etc/compose/hsb1/docker-compose.yml' "${hsb1_runbook}"
grep -Fq 'compose-hsb1.service' "${hsb1_runbook}"
grep -Fq 'is a live nix-store symlink used by' "${hsb1_runbook}"
grep -Fq 'remains the runtime-data root' "${hsb1_runbook}"
grep -Fq 'is retained as unclassified legacy material' "${hsb1_runbook}"
grep -Fq 'The Makefile invokes Compose from the wrong directory' "${hsb1_runbook}"
grep -Fq 'NIX-407 owns the file-by-file inventory' "${hsb1_runbook}"
grep -Fq 'without restarting healthy unchanged containers' "${hsb1_runbook}"
grep -Fq 'docker compose -p docker -f /etc/compose/hsb1/docker-compose.yml' "${hsb1_runbook}"
if grep -Eq '^[~]/docker/docker-compose[.]yml$' "${hsb1_runbook}"; then
  echo 'FAIL: hsb1 runbook presents the absent home-directory compose file as an operating path (NIX-134)'
  exit 1
fi
if grep -Fq 'systemctl restart hsb1-stack' "${hsb1_runbook}"; then
  echo 'FAIL: hsb1 runbook revived the retired stack unit (NIX-134)'
  exit 1
fi
if grep -RFn --include='*.md' \
  'docker compose -f /home/mba/docker/docker-compose.yml' "${repo}/hosts"; then
  echo 'FAIL: a host doc still invokes the absent hsb1 home-directory compose file (NIX-134)'
  exit 1
fi

# --- NIX-352: locally built images can be excluded from weekly pull ----------
# The module retains the explicit exclusion mechanism for other local images.
# HAUSV now belongs to its private instance project and must not remain in the
# host's monolithic compose specification or updater.
grep -Fq 'excludeFromPull' "${module}"
if grep -Fq 'hausv-org = {' "${repo}/hosts/csb1/docker/compose-spec.nix"; then
  echo "FAIL: HAUSV must be owned by the private hausv-jhw22 compose project"
  exit 1
fi

# The rendered updater must retain all eligible image services while omitting
# MinIO and inactive profiles. T59 verifies whole-stack no-pull convergence.
# Skipped on a dirty tree: the NIX-348 deployment-evidence guard requires
# self.rev, so csb1 only evaluates from a committed state (same skip-not-fail
# stance as the yq gate below).
if [ -z "$(git -C "${repo}" status --porcelain 2>/dev/null)" ]; then
  update_script="$(nix eval --raw "${repo}#nixosConfigurations.csb1.config.systemd.services.\"compose-csb1-update\".script")"
  if grep -q 'pull.*hausv-org' <<<"${update_script}"; then
    echo "FAIL: csb1 weekly updater still pulls hausv-org (NIX-352)"
    exit 1
  fi
  grep -q 'compose-update-transaction' <<<"${update_script}" ||
    {
      echo "FAIL: csb1 weekly updater lost its guarded transaction (NIX-496)"
      exit 1
    }
  grep -q '/etc/compose/csb1/docker-compose.yml' <<<"${update_script}" ||
    {
      echo "FAIL: csb1 weekly updater is not bound to its active compose generation (NIX-496)"
      exit 1
    }
  csb1_contract="$(nix eval --json "${repo}#nixosConfigurations.csb1" --apply '
    host: let
      cfg = host.config;
      invalid = host.extendModules {
        modules = [{ nixcfg.composeStack.autoUpdate.excludeFromPull = [ "ops297-unknown-service" ]; }];
      };
      twoLogins = host.extendModules {
        modules = [{
          nixcfg.composeStack.registryLogins = host.pkgs.lib.mkForce (map (registry: {
            inherit registry;
            username = "ops789";
            passwordFile = "/ops789-password";
          }) [ "first.example" "second.example" ]);
        }];
      };
    in {
      script = cfg.systemd.services."compose-csb1-update".script;
      locks = cfg.systemd.services."compose-csb1-update".environment.COMPOSE_UPDATE_DEPLOY_LOCKS;
      state = cfg.systemd.services."compose-csb1-update".serviceConfig.StateDirectory;
      twoLogins = twoLogins.config.systemd.services."compose-csb1-update".preStart;
      services = builtins.mapAttrs (_: service: {
        hasImage = service ? image;
        profiles = service.profiles or [];
      }) cfg.nixcfg.composeStack.renderedSpec.services;
      exclusions = cfg.nixcfg.composeStack.autoUpdate.excludeFromPull;
      versions = builtins.concatLists (builtins.attrValues (builtins.mapAttrs (name: version: [ name ] ++ version."with")
        cfg.nixcfg.composeStack.versions));
      composeProfiles = cfg.systemd.services."compose-csb1-update".environment.COMPOSE_PROFILES or "";
      rejected = builtins.filter (a:
        !a.assertion && builtins.match "composeStack: autoUpdate.excludeFromPull.*" a.message != null
      ) invalid.config.assertions;
    }
  ')"
  python3 -c '
import json, shlex, sys

contract = json.load(sys.stdin)
words = shlex.split(contract["script"].replace("\\\n", ""))
command = words[next(i for i, word in enumerate(words)
                     if word.endswith("/bin/compose-update-transaction")):]
assert command[8] == "targets", "csb1 must use targeted pulls"
assert contract["locks"] == "/run/nixos/switch-to-configuration.lock", "a switch must hold off the updater (OPS-789)"
assert contract["state"] == "compose-csb1-update", "the updater must remember an unreachable registry (OPS-789)"
targets = command[9:]
services = contract["services"]
assert contract["composeProfiles"] == "", "enabled Compose profiles need pull-set coverage"
assert "minio" in services and "minio" in contract["exclusions"]
assert not [name for name in services if "janus" in name], "Janus is removed from csb1 (OPS-907)"
assert not {"minio", "hausv-org"}.intersection(targets), "inactive/excluded service pulled"
expected = sorted(name for name, service in services.items()
                  if service["hasImage"] and not service["profiles"]
                  and name not in contract["exclusions"] + contract["versions"])
assert sorted(contract["versions"]) == ["pharos-beacon", "pharosd"], "container-version owns Pharos on csb1 (OPS-1184)"
assert expected and sorted(targets) == expected, "eligible image pull set changed"
assert len(contract["rejected"]) == 1, "unknown exclusion did not fail its assertion"
assert "ops297-unknown-service" in contract["rejected"][0]["message"]
print("OPS-297 evaluated csb1 pull selection and unknown-exclusion assertion OK")
' <<<"${csb1_contract}"
  # OPS-789: run the generated login step for two registries with a stub docker.
  python3 "${repo}/tests/compose-registry-login.py" <<<"${csb1_contract}"
  # NIX-384: once the pull token exists, both root-run units must log in to
  # ghcr.io before compose touches the private inspr-auth image.
  # OPS-846: the ciphertext lives in the private nixcfg-secrets input. Resolve it in a
  # checked assignment so a resolver failure stops the test instead of skipping the branch.
  secrets_dir=$(bash "${repo}/tests/lib/secrets-dir.sh" "${repo}")
  [ -f "$secrets_dir/secrets.nix" ] || {
    echo "T37: nixcfg-secrets input not resolved" >&2
    exit 1
  }
  if [ -f "$secrets_dir/csb1-inspr-site-ghcr-pull.age" ]; then
    for unit in compose-csb1 compose-csb1-update; do
      pre_start="$(nix eval --raw "${repo}#nixosConfigurations.csb1.config.systemd.services.\"${unit}\".preStart")"
      grep -q 'docker login ghcr.io' <<<"${pre_start}" ||
        {
          echo "FAIL: ${unit} does not log in to ghcr.io before compose (NIX-384)"
          exit 1
        }
      # OPS-789: only the weekly update may skip an unreachable registry at login.
      case "${unit}:${pre_start}" in
      compose-csb1-update:*/bin/registry-attempt*registry-unreachable*) ;;
      compose-csb1-update:* | compose-csb1:*registry-attempt*)
        echo "FAIL: ${unit} handles an unreachable registry at login wrongly (OPS-789)"
        exit 1
        ;;
      esac
    done
  fi
else
  echo "SKIP: dirty tree — NIX-348 evidence guard blocks csb1 eval; commit first"
fi

# OPS-1039: a rotated mail relay key converges the smtp service alone, on every host with a relay.
[[ "$(nix-instantiate --eval --strict "${repo}/tests/compose-service-trigger-eval.nix")" == true ]]
while read -r config; do
  host="$(basename "$(dirname "$config")")"
  grep -Fq "serviceRestartTriggers.smtp = [ config.age.secrets.${host}-mailrelay-env.file ];" "$config" ||
    {
      echo "FAIL: ${host} keeps the old relay key after a rotation (OPS-1039)"
      exit 1
    }
done < <(grep -l 'age.secrets.[a-z0-9]*-mailrelay-env = ' "${repo}"/hosts/*/configuration.nix)

# OPS-1064: every checkout file bind must independently change only Restic's label.
nix eval --impure --raw --file "${repo}/tests/compose-stack-eval.nix" --apply '
  hosts: builtins.concatStringsSep "" (map (name: (builtins.getAttr name hosts).checkResticBinds)
    [ "hsb0" "hsb1" "hsb8" "hsb9" "csb0" "csb1" ])
'

# OPS-1056: exercise the generated csb1 services and the actual Restic wrapper
# even in a dirty worktree. The merged evaluation also checks module assertions.
if [[ ${GITHUB_ACTIONS:-} != true ]]; then
  nix eval --impure --raw --file "${repo}/tests/compose-stack-eval.nix" csb1.checkAssertions
fi
python3 -B "${repo}/tests/csb1-postgres-backup.py"
python3 -B "${repo}/hosts/csb1/scripts/test-aeon-backup.py"

# OPS-1051: keep the hsb0 backup roots and read-only mounts in sync. A separate
# AdGuardHome bind would dereference the symlink and duplicate private/ data.
(
  cd "$repo"
  # CI evaluates hsb0 in its dedicated flake job, not here. Locally check the
  # merged assertions too.
  if [[ ${GITHUB_ACTIONS:-} != true ]]; then
    nix eval --impure --raw --file tests/compose-stack-eval.nix hsb0.checkAssertions
  fi
  # shellcheck disable=SC2016 # Nix interpolates the service name.
  export_script=$(nix eval --impure --raw --expr '
    let
      spec = import ./hosts/hsb0/docker/compose-spec.nix;
      withSpec = compose: import ./hosts/hsb0/configuration.nix {
        config.nixcfg.composeStack.spec = compose;
        config.nixcfg.composeStack.projectDirectory = host.nixcfg.composeStack.projectDirectory;
        inputs = {};
        lib = (builtins.getFlake ("git+file://" + toString ./.)).inputs.nixpkgs.lib;
        pkgs = { coreutils = "coreutils"; curl = "curl"; unzip = "unzip"; };
      };
      host = withSpec spec;
      allows = name: mount: builtins.all (a: a.assertion) (withSpec {
        services.${name}.volumes = (spec.services.${name}.volumes or []) ++ [ mount ];
      }).assertions;
      job = host.systemd.services.hausnetz-export;
      timer = host.systemd.timers.hausnetz-export;
      service = spec.services.restic-cron-hetzner;
      mounts = builtins.filter (v: builtins.match ".+:/backup/.*" v != null) service.volumes;
      roots = [ "/etc" "/var/lib" "/home" "/root" ];
    in
    assert builtins.all (a: a.assertion) host.assertions;
    assert !(allows "other" "/var/lib:/backup/var/lib:ro");
    assert !(allows "restic-cron-hetzner" "/var/lib:/backup/var/lib:rw");
    assert !(allows "restic-cron-hetzner" "/var/lib:/other:ro");
    assert builtins.length mounts == builtins.length roots;
    assert builtins.all (p: builtins.elem (p + ":/backup" + p + ":ro") mounts) roots;
    assert service.environment.CRON_BACKUP_EXPRESSION == "0 2 * * *";
    assert timer.wantedBy == [ "timers.target" ];
    assert timer.timerConfig.OnCalendar == "*-*-* 01:50:00";
    assert timer.timerConfig.Unit == "hausnetz-export.service";
    assert job.serviceConfig.Type == "oneshot" && job.serviceConfig.User == "root";
    assert job.serviceConfig.UMask == "0077";
    assert job.serviceConfig.WorkingDirectory == "/var/lib/hausnetz-export";
    assert builtins.elem "d /var/lib/hausnetz-export 0700 root root - -" host.systemd.tmpfiles.rules;
    assert builtins.all (p: builtins.elem p job.path) [ "curl" "unzip" ];
    assert host.services.hausnetz.listen == "0.0.0.0:8377";
    assert builtins.elem "127.0.0.1/32" host.services.hausnetz.allowFrom;
    # OPS-789: the lock hausnetz-cd and every manual hsb0 switch hold.
    assert host.nixcfg.composeStack.autoUpdate.deployLocks == [ "/run/hsb0-deploy.lock" ];
    job.script
  ')
  # Keep the evaluated shell script out of Python's command-line arguments.
  python3 - 3<<<"$export_script" <<'PY'
from pathlib import Path
import configparser, json, os, subprocess, tempfile, zipfile

with os.fdopen(3) as export_script:
    script = export_script.read()
assert "--fail --max-time 120" in script and "Host: hausnetz.lan" in script
assert "http://127.0.0.1:8377/api/export" in script
with tempfile.TemporaryDirectory() as directory:
    work = Path(directory)
    # Exercise the evaluated script with no network or access to host data.
    stub = 'curl() { while [ "$1" != --output ]; do shift; done; cp response "$2"; }\n'

    def run_export():
        return subprocess.run(["bash", "-s"], input=stub + script, cwd=work, text=True, capture_output=True)

    old = [work / f"hausnetz-export-2000010{i}T000000Z.zip" for i in range(1, 8)]
    for path in old:
        path.touch()
    # Missing response simulates a failed download.
    assert run_export().returncode and sorted(work.glob("*.zip")) == old
    response = work / "response"
    response.write_bytes(b"invalid")
    for member in [None, "nested/ai-assist.json.bak", "fritzbox-source.json.tmp",
                   ".fritzbox-source-123", "nested/.ai-assist-456.tmp", "data.json"]:
        if member:
            with zipfile.ZipFile(response, "w") as archive:
                archive.writestr(member, "{}")
        result = run_export()
        assert not list(work.glob(".partial.*"))
        if member != "data.json":
            assert result.returncode and sorted(work.glob("*.zip")) == old
        else:
            assert result.returncode == 0, result.stderr
            saved = sorted(work.glob("*.zip"))
            assert saved[:-1] == old[1:] and saved[-1].read_bytes() == response.read_bytes()

# OPS-1051/1057: exercise the same wrapper contract for each host.
def verify_backup(host, apps):
    restic_dir = Path(f"hosts/{host}/docker/restic-cron/hetzner")
    backup = (restic_dir / "run_backup.sh").read_text()
    supervisor = configparser.ConfigParser()
    supervisor.read(restic_dir / "supervisor_restic.ini")
    for job in ("restic_backup", "restic_cleanup", "restic_check"):
        assert supervisor[f"program:{job}"]["autorestart"] == "false"
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        check_backup(work, host, apps, backup, (restic_dir / "run_check.sh").read_text())


def check_backup(work, host, apps, backup, check):
    backup = backup.replace("/backup/", "./backup/")
    roots = [f"./backup/{apps}/{app}" for app in ("homeassistant", "mosquitto")] if apps else []
    roots += ["./backup/etc", "./backup/var/lib", "./backup/home", "./backup/root"]
    docker = work / "backup/var/lib/docker"
    for entry in ("volumes", "overlay2", "future-driver"):
        (docker / entry).mkdir(parents=True)
    if host == "hsb9":
        mounts = work / "backup/home/user/Code/nixcfg/hosts/hsb9/docker/mounts"
        mounts.mkdir(parents=True)
        for app in ["homeassistant", "mosquitto"]:
            original = work / "backup/mounts" / app
            original.mkdir(parents=True)
            (mounts / app).symlink_to(original, target_is_directory=True)
    # Capture actual Restic arguments for both import states without a repository.
    # python3 tests/hsb0-restic.py also checks saved snapshots and a real exit 3.
    stub = 'capture() { printf "%s\\n" "$@" > args; }\n'
    root = "./backup/var/lib"
    data = root + "/private/hausnetz"
    (work / data).mkdir(parents=True)
    for interrupted in [False, True]:
        if interrupted:
            (work / data / ".import-commit").touch()
            exports = work / root / "hausnetz-export"
            exports.mkdir()
            (exports / "hausnetz-export-test.zip").touch()
        result = subprocess.run(["sh", "-c", stub + backup],
                                cwd=work, env={"PATH": os.environ["PATH"], "RESTIC_BIN": "capture"},
                                check=True, text=True, stdout=subprocess.PIPE)
        assert ("No recent Hausnetz export" in result.stdout) == (host == "hsb0" and not interrupted)
        args = (work / "args").read_text().splitlines()
        assert args[:3] == ["backup", "--host", host]
        assert args[-len(roots):] == roots
        options = args[3:-len(roots)]
        assert len(options) % 2 == 0 and all(flag == "--exclude" for flag in options[::2])
        excludes = set(options[1::2])
        if not interrupted:
            capture = work / "capture"
            capture.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > before-args\ncat > before-paths\n')
            capture.chmod(0o700)
            paths = b"/backup/fixture/data with spaces\0"
            result = subprocess.run(
                ["sh", "-c", backup, "run_backup.sh", "fixture"], cwd=work,
                env={"PATH": os.environ["PATH"], "RESTIC_BIN": str(capture)},
                input=paths, check=True, capture_output=True,
            )
            assert result.stdout == b"", result.stdout
            assert (work / "before-paths").read_bytes() == paths
            before = (work / "before-args").read_text().splitlines()
            assert before == args[:-len(roots)] + [
                "--json", "--tag", "before-update", "--tag", "fixture",
                "--exclude", "*.env", "--exclude", "*.age", "--files-from-raw", "/dev/stdin",
            ]
        for base in [data, root + "/hausnetz"]:
            for pattern in ["fritzbox-source.json*", "ai-assist.json*", ".fritzbox-source-*",
                            ".ai-assist-*", "*.lock", "*.tmp", ".mesh-follow-*", ".leases-*"]:
                assert base + "/**/" + pattern in excludes
        for name in [".import-stage", ".import-prev"]:
            assert (data + "/**/" + name in excludes) == (not interrupted)
        assert {root + "/" + p for p in ["docker/.*", "docker/overlay2", "docker/future-driver",
                                         "systemd/coredump", "containerd"]} <= excludes
        assert root + "/docker/volumes" not in excludes
        if apps:
            # See tests/hsb8-hsb9-restic.py for the saved snapshot contents.
            assert {root + "/" + p for p in [
                "nixcfg-secrets-access", "tailscale", "systemd/credential.secret", "systemd/random-seed",
                "samba/private", "NetworkManager/secret_key", "janus/secrets",
                "plex/**/Preferences.xml*", "**/Plex Media Server/Preferences.xml*",
            ]} <= excludes
            for adguard in (root + "/private/AdGuardHome", root + "/AdGuardHome"):
                assert {adguard + "/AdGuardHome.yaml*", adguard + "/data/sessions.db*"} <= excludes
                assert not {adguard, adguard + "/data"} & excludes
            for home in ("./backup/home/*", "./backup/root"):
                ssh = home + "/.ssh/"
                for public in ("*.pub", "known_hosts", "config", "authorized_keys"):
                    assert options.index(ssh + "*") < options.index("!" + ssh + public)
                assert {home + "/" + p for p in [
                    ".secrets", "secrets", ".gnupg/private-keys-v1.d", ".config/age/keys.txt",
                    ".codex/auth.json", ".config/codexbar/config.json", ".config/gh/hosts.yml",
                    ".git-credentials", ".netrc", ".docker/config.json", ".docker/.token_seed",
                    ".local/share/atuin/key", ".local/share/atuin/session", "docker/smtp/variables.env",
                    "docker/docker-compose.yml*", "backups/*-compose-pre-pharos-token-*",
                    "backups/pharos*/**/docker-compose.yml*", "**/Plex Media Server/Preferences.xml*",
                ]} <= excludes
            # Preserve main's live Home Assistant, Mosquitto and /etc coverage.
            # Only the existing cache and log filters may reach those roots.
            shared = {"./backup/**/cache/*", "./backup/**/*.log", "./backup/**/*.log.[0-9]*",
                      "./backup/**/*.log.gz"}
            for pattern in excludes - shared:
                assert pattern.lstrip("!").startswith(("./backup/home/", "./backup/root/", root + "/")), pattern
            for base in ("./backup/home/*/**/mounts", "./backup/root/**/mounts"):
                assert base + "/mosquitto/config/mosquitto_passwd*" in excludes
                assert not any(pattern.startswith(base + "/homeassistant/") for pattern in excludes)
        if host == "hsb0":
            assert root + "/hausnetz-sheets-backup/strom-elternhaus-*" in excludes
            assert root + "/hausnetz-export/.partial.*" in excludes
        if host == "hsb9":
            for app in ["homeassistant", "mosquitto"]:
                assert "./" + str((mounts / app).relative_to(work)) in excludes

    # A saved partial snapshot takes precedence over any diagnostic text.
    status = work / "status.json"
    warning = "snapshot saved; some files changed or were unreadable during backup"
    diagnostics = "error: open /backup/home/block.lock: permission denied\nWarning: /backup/home/file changed"
    simulate = 'simulate() { echo "progress: error: unrelated output"; echo "$MSG" >&2; return "$CODE"; }\n'
    for code, message, state, summary in [
        (0, "", "healthy", "last backup succeeded"),
        (3, "Fatal: repository is already locked\n" + diagnostics, "warning", warning),
        (1, "Fatal: unable to create lock in backend: repository is already locked by PID 7",
         "warning", "restic repository locked"),
        (1, "repository is already locked exclusively by PID 7", "warning", "restic repository locked"),
        (1, "Fatal: unable to create lock in backend: no space left on device", "failed", "restic backup failed"),
        (1, "Fatal: wrong password or no key found", "failed", "restic authentication failed"),
        (1, "Fatal: unable to open config file: missing", "missing", "restic repository missing"),
        (1, "error: open /backup/home/block/password.lock: permission denied", "failed", "restic backup failed"),
        (1, "Warning: retrying", "failed", "restic backup failed"),
        (12, "ERROR: backend unavailable\nFatal: upload failed", "failed", "restic backup failed"),
        (3, diagnostics, "warning", warning + "; no recent Hausnetz export"),
    ]:
        if "no recent Hausnetz export" in summary:
            if host != "hsb0":
                continue
            os.utime(exports / "hausnetz-export-test.zip", (1, 1))
        status.write_text('{"last_success_at":1}')
        result = subprocess.run(["sh", "-c", simulate + backup], cwd=work,
                                env={"PATH": os.environ["PATH"], "RESTIC_BIN": "simulate",
                                     "MSG": message, "CODE": str(code), "PHAROS_BACKUP_STATUS_FILE": str(status)},
                                text=True, capture_output=True)
        assert result.returncode == code, result.stderr
        assert "unrelated output" not in result.stdout
        record = json.loads(status.read_text())
        assert (record["state"], record["summary"]) == (state, summary), record
        assert record["last_attempt_state"] == ("succeeded" if code in (0, 3) else "failed")
        assert record["last_success_at"] == (record["last_attempt_at"] if code in (0, 3) else 1)
        if code == 3:
            assert diagnostics in result.stdout and "repository is already locked" not in result.stdout
            assert warning in result.stdout and "failed" not in result.stdout
            subprocess.run(["sh", "-c", check], cwd=work, capture_output=True, check=True,
                           env={"PATH": os.environ["PATH"], "RESTIC_BIN": "true",
                                "PHAROS_BACKUP_STATUS_FILE": str(status)})
            checked = json.loads(status.read_text())
            assert checked["last_check_state"] == "passed" and checked["state"] == "warning"
            assert checked["summary"] == summary
        elif code == 0:
            assert "Backup completed successfully." in result.stdout
        elif message.startswith(("Fatal:", "error:", "ERROR:")):
            assert message in result.stdout, (host, code)
        else:
            assert message not in result.stdout


verify_backup("hsb0", None)
verify_backup("hsb8", "srv/hsb8/mounts")
verify_backup("hsb9", "mounts")
print("OPS-1051 hsb0 export and hsb0/hsb8/hsb9 backup contracts OK")
PY
)

# OPS-1055: check the rendered hsb1 mounts and all merged host assertions.
(
  cd "$repo"
  nix eval --impure --raw --file tests/compose-stack-eval.nix hsb1 --apply '
    host:
    let
      service = host.renderedSpec.services.restic-cron-hetzner;
      mounts = builtins.filter (v: builtins.match ".+:/backup/.*" v != null) service.volumes;
      roots = [ "/etc" "/var/lib" "/home" "/root" ];
    in
    assert builtins.length mounts == builtins.length roots;
    assert builtins.all (p: builtins.elem (p + ":/backup" + p + ":ro") mounts) roots;
    assert service.environment.CRON_BACKUP_EXPRESSION == "30 1 * * *";
    assert service.environment.RESTIC_EXCLUDE_NIGHTLIGHT_KEYS == "*/aqara-nightlight/desk-keys";
    assert service.environment.PHAROS_BACKUP_STATUS_FILE == "/pharos-backup-status/restic-cron-hetzner.json";
    host.checkAssertions
  '
  python3 tests/hsb1-restic.py --contract-only
)

# OPS-1057: force merged assertions and pin the rendered backup mounts, schedule
# and Pharos-only reporting. T143 covers the hausnetz export timer on hsb8.
(
  cd "$repo"
  # shellcheck disable=SC2016 # Nix interpolation.
  nix eval --impure --raw --expr '
    let
      hosts = import ./tests/compose-stack-eval.nix;
      check = name: schedule: source: target:
        let
          host = hosts.${name};
          service = host.renderedSpec.services.restic-cron-hetzner;
          mounts = builtins.filter (v: builtins.match ".+:/backup/.*" v != null) service.volumes;
          expected = map (p: "${p}:/backup${p}:ro") [ "/etc" "/var/lib" "/home" "/root" ]
            ++ map (app: "${source}/${app}:/backup/${target}/${app}:ro") [ "homeassistant" "mosquitto" ];
        in
        assert builtins.sort builtins.lessThan mounts == builtins.sort builtins.lessThan expected;
        assert builtins.elem "/var/lib/${name}-docker/pharos-backup-status:/pharos-backup-status" service.volumes;
        assert service.environment.PHAROS_BACKUP_STATUS_FILE == "/pharos-backup-status/restic-cron-hetzner.json";
        assert service.environment.MAIL_TO == "";
        assert service.environment.CRON_BACKUP_EXPRESSION == schedule;
        host.checkAssertions;
    in
    check "hsb8" "30 2 * * *" "/srv/hsb8/mounts" "srv/hsb8/mounts"
    + check "hsb9" "0 3 * * *" "./mounts" "mounts"
  '
)

# OPS-1050: check the hsb8-home binds and recreate trigger even on a dirty tree.
(
  cd "$repo"
  nix-instantiate --eval --strict --expr '
    let
      host = import ./hosts/hsb8/configuration.nix {
        config = {}; inputs = {}; lib = {};
        pkgs.runCommand = _: _: _: null;
      };
      stack = host.nixcfg.composeStack;
      volumes = stack.spec.services.hsb8-home.volumes;
      snippet = host.environment.etc."hsb8-home-strom.conf".source;
    in
    assert builtins.elem "d /var/lib/strom 0755 mba users - -" host.systemd.tmpfiles.rules;
    assert builtins.elem "/var/lib/strom:/srv/strom:ro" volumes;
    assert builtins.elem "/etc/hsb8-home-strom.conf:/etc/nginx/hostdash-extra/strom.conf:ro" volumes;
    assert snippet == ./hosts/hsb8/docker/hsb8-home-strom.conf && builtins.pathExists snippet;
    assert builtins.elem snippet stack.extraRestartTriggers;
    assert builtins.elem "hsb8-home" stack.postRecreate;
    true
  ' >/dev/null
)

# OPS-1126: hsb8's picture page has no login. Merged host: it is published on the
# host's LAN and tailnet address only, a guard in front of the container drops every
# tailnet device that is not listed, 8080 stays closed in the NixOS firewall, only a
# PR changes the image, and /data is a directory of its own that Restic reads.
(
  cd "$repo"
  nix eval --impure --json --file tests/compose-stack-eval.nix hsb8 --apply '
    host: {
      service = host.renderedSpec.services.pixdcon;
      lan = map (ip: ip.address) host.interfaces.enp2s0f0.ipv4.addresses;
      restic = host.renderedSpec.services.restic-cron-hetzner.volumes;
      firewall = {
        inherit (host.firewall) allowedTCPPorts allowedTCPPortRanges interfaces;
      };
      inherit (host) tmpfiles;
      nonlocalBind = host.sysctl."net.ipv4.ip_nonlocal_bind" or 0;
      compose = { inherit (host.services.compose-hsb8) requires after; };
      guard = {
        inherit (host.services.pixdcon-tailnet-guard)
          before wantedBy reloadIfChanged preStop postStop serviceConfig;
      };
      # What the rule copies to config.json; the unit test compares the content.
      start = builtins.concatMap (
        rule:
        let
          source = builtins.match "C /var/lib/pixdcon/config.json .* (/nix/store/[^ ]+)" rule;
        in
        if source == null then [ ] else [ (builtins.readFile (builtins.head source)) ]
      ) host.tmpfiles;
    }
  ' | python3 -B "${repo}/tests/hsb8-pixdcon.py"
)

# NIX-385: hsb8 intentionally has no host notification transport. Keep the
# operational decision visible both on its dashboard and in the runbook until a
# reviewed fleet-wide transport exists; do not silently regress to an implied
# alert path that operators cannot rely on.
# The board shows either language (OPS-762), so both texts state it.
for foot in 'en|Sat 05:00 · intentionally silent; check journal' 'de|Sa 05:00 · absichtlich ohne Meldung; siehe Journal'; do
  grep -Fq "${foot%%|*} = \"${foot#*|}\";" "${repo}/hosts/hsb8/configuration.nix" ||
    {
      echo "FAIL: hsb8 HostDash no longer states the compose-update notification decision (NIX-385): ${foot}"
      exit 1
    }
done
grep -Fq '**Decision (NIX-385): keep this updater intentionally silent for now.**' \
  "${repo}/hosts/hsb8/docs/RUNBOOK.md" ||
  {
    echo "FAIL: hsb8 runbook no longer records the compose-update notification decision (NIX-385)"
    exit 1
  }

# --- NIX-351/NIX-353/NIX-356: no world-readable agenix secrets, fleet-wide --
# Every compose env_file is read client-side by the root-run units; the
# non-0400 exceptions (csb1-hausv-org-env 0440 root:users for the mba-run
# deploy path, csb1-watchtower-env 0440 owner-10001 for pharosd's
# in-container read) are justified in configuration.nix. World-readable means
# every local account can read the secret — csb1 was closed by NIX-353,
# csb0+hsb1 by NIX-356. Both spellings count: NIX-356 found four mosquitto
# files written as "644" that an exact "0644" grep missed. Today every match
# under hosts/ is an age.secrets block; if a legitimate non-secret 644 mode
# ever lands here, replace this with an evaluated octal check + allowlist
# instead of weakening the grep.
if grep -rnE 'mode = "0?644"' "${repo}/hosts/" --include='*.nix'; then
  echo "FAIL: world-readable agenix secret mode under hosts/ (NIX-353/NIX-356)"
  exit 1
fi

# --- NIX-383: paimos.com is redirect-only -------------------------------
# Both the production spec and the OPS-136 drill must keep the Caddyfile that
# implements the redirect, while never reviving the unused legacy site mount.
for spec in \
  "${repo}/hosts/csb1/docker/compose-spec.nix" \
  "${repo}/hosts/csb1/docker/ops136/drill-override.yml"; do
  grep -Fq '/home/mba/docker/paimos/Caddyfile:/etc/caddy/Caddyfile:ro' "${spec}" ||
    {
      echo "FAIL: ${spec#"${repo}/"} lost the paimos.com redirect Caddyfile (NIX-383)"
      exit 1
    }
  if grep -Fq '/home/mba/docker/paimos/site' "${spec}"; then
    echo "FAIL: ${spec#"${repo}/"} revived the unused paimos.com site bind (NIX-383)"
    exit 1
  fi
done

# --- equivalence gate ------------------------------------------------------
# Needs yq for the YAML side. OPS-188: this used to print SKIP and exit 0, so on
# any machine without yq the equivalence gate -- the entire safety property of
# this test -- silently did not run while the test still reported success.
# A missing dependency is now exit 2 (unrunnable), never a pass.
if ! command -v yq >/dev/null 2>&1; then
  echo "T37: yq is required for the equivalence gate — run: nix shell nixpkgs#yq-go -c ${0}" >&2
  exit 2
fi
# OPS-308: both Aeon service bindings must resolve to the mounted file transport.
bash "${repo}/tests/T97-aeon-upstream-transport.sh"

# CI leaves hsb0 out of this job. Run `python3 tests/compose_stack_gate.py hsb0`
# where its private hausnetz input is available (follow-up PIXD-107).
python3 "${gate}" csb0 csb1 hsb1 hsb8 hsb9

echo "T37 compose-stack contract OK"
