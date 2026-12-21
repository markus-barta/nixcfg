#!/usr/bin/env bash
# T142 (OPS-1100): Every server has its own backup account, SSH key and password.
#
# Evaluates the restic job of each server and all its agenix files for restic. No account and
# no encrypted file may appear on two servers, whether a job uses it or not.
set -euo pipefail
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

jobs=()
for host in csb0 csb1 hsb0 hsb1 hsb8 hsb9; do
  # shellcheck disable=SC2016 # Nix interpolates.
  jobs+=("$(nix eval --json "$repo#nixosConfigurations.$host.config" --apply '
    c:
    let
      job = c.nixcfg.composeStack.spec.services.restic-cron-hetzner;
      restic = s: builtins.match ".*restic.*" "${s.name} ${s.path} ${toString s.file}" != null;
    in
    {
      host = c.networking.hostName;
      repository = job.environment.RESTIC_REPOSITORY;
      options = job.environment.RESTIC_BACKUP_OPTIONS or "";
      overrides = builtins.filter (n: builtins.match "RESTIC_PASSWORD.*" n != null) (builtins.attrNames job.environment);
      passwords = job.env_file;
      keys = builtins.filter (v: builtins.match "[^:]*:/root/[.]ssh/id_rsa:ro" v != null) job.volumes;
      secrets = map (s: { inherit (s) path mode; content = builtins.hashFile "sha256" s.file; }) (
        builtins.filter restic (builtins.attrValues c.age.secrets)
      );
    }')")
done

python3 -I - "${jobs[@]}" <<'PY'
import json, re, sys

jobs = [json.loads(job) for job in sys.argv[1:]]
if len({job["host"] for job in jobs}) != len(jobs):
    sys.exit("T142: two configurations have the same host name")
box = "387549"


def check(jobs):
    errors, used = [], {}
    for job in jobs:
        host = job["host"]
        account = re.fullmatch(rf"sftp:(u{box}-sub[0-9]+)@u{box}\.your-storagebox\.de:/", job["repository"])
        if not account or job["options"] not in ("", "-r " + job["repository"]):
            errors.append(f"{host}: needs one own account at its top folder")
        own = {s["path"] for s in job["secrets"] if re.fullmatch("0?[46]00", s["mode"])}
        pair = {v.split(":")[0] for v in job["keys"]} | set(job["passwords"])
        if (len(job["keys"]), len(job["passwords"]), len(pair)) != (1, 1, 2) or not pair <= own or job["overrides"]:
            errors.append(f"{host}: needs one key and one password from agenix, readable by the owner only")
        for value in {account and account[1], *(s["content"] for s in job["secrets"])}:
            if used.setdefault(value, host) != host:
                errors.append(f"{host} and {used[value]} share an account or an encrypted file")
    return errors


# The check itself must find each kind of sharing.
for change in (
    lambda a, b: a.update(repository=b["repository"], options=""),
    lambda a, b: a.update(options="-r " + b["repository"]),
    lambda a, b: a.update(keys=["/run/agenix/elsewhere:/root/.ssh/id_rsa:ro"]),
    lambda a, b: a.update(passwords=["/run/agenix/elsewhere"]),
    lambda a, b: a.update(overrides=["RESTIC_PASSWORD"]),
    lambda a, b: a["secrets"].append({**b["secrets"][0], "path": "/run/agenix/unused"}),
    lambda a, b: a["secrets"][0].update(content=b["secrets"][0]["content"]),
    lambda a, b: [s.update(mode="0444") for s in a["secrets"]],
):
    copy = json.loads(json.dumps(jobs))
    change(copy[2], copy[0])
    if not check(copy):
        sys.exit("T142: the check misses a broken example")

errors = check(jobs)
if errors:
    sys.exit("T142: " + "\nT142: ".join(errors))
print(f"T142 ok: {len(jobs)} servers, each with its own backup account, key and password")
PY
