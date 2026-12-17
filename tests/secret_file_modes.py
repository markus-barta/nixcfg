"""Rule behind T141: which agenix secrets may be readable by everyone (OPS-1106).

Usage: secret_file_modes.py HOST < {"name": {"mode": "0400", "owner": "0"}, ...}
"""

import copy
import json
import re
import sys

# The only files every account on the host may read. An entry that is no longer
# needed fails too, so this list cannot outlive its reason.
WORLD_READABLE = {
    ("hsb0", "static-leases-hsb0"): "DHCP device list, not a credential",
    ("hsb8", "static-leases-hsb8"): "DHCP device list, not a credential",
    ("hsb0", "restic-hetzner-env"): "temporary: OPS-1100 replaces this file",
}
# Files that a container or a person other than root reads. Docker keeps the numeric
# owner of a bind mount, so a wrong owner here means the consumer cannot start.
READERS = {
    ("hsb0", "hsb0-ib-gateway-password"): "1000",
    ("hsb0", "joe-board-push-token"): "1000",
    ("hsb0", "hsb0-openclaw-hass-token"): "mba",
    ("csb0", "joe-board-push-token"): "1000",
}


def problems(host, secrets):
    found = []
    if not secrets:
        return [f"{host}: no secrets evaluated"]
    for name, secret in sorted(secrets.items()):
        mode = secret["mode"]
        if not re.fullmatch(r"0?[0-7]{3}", mode):
            found.append(f"{host}: {name} has mode {mode!r}; write it as three octal digits")
            continue
        others = int(mode, 8) & 0o007
        if (host, name) in WORLD_READABLE:
            if int(mode, 8) != 0o444:
                found.append(f"{host}: {name} has mode {mode}, its exception in WORLD_READABLE is only for 0444; remove it")
        elif others:
            found.append(f"{host}: {name} has mode {mode}, every account on the host can use it")
    for (entry_host, name) in WORLD_READABLE:
        if entry_host == host and name not in secrets:
            found.append(f"{host}: {name} is gone; remove its exception from WORLD_READABLE")
    for (entry_host, name), owner in READERS.items():
        if entry_host == host and name in secrets and secrets[name]["owner"] != owner:
            found.append(f"{host}: {name} belongs to {secrets[name]['owner']}, but its reader is {owner}")
    return found


def check_the_rule(host, secrets):
    """Every mutant of the real host must be noticed, so the rule cannot rot."""
    plain = next(name for name in sorted(secrets) if (host, name) not in WORLD_READABLE)
    mutants = {f"mode {mode}": (plain, {"mode": mode}) for mode in ("0444", "444", "0404", "0644", "0402", "0401", "u=r,go=r", "04444", "")}
    for (entry_host, name), owner in READERS.items():
        if entry_host == host and name in secrets:
            mutants[f"owner of {name}"] = (name, {"owner": "0"})
    for (entry_host, name) in WORLD_READABLE:
        if entry_host == host and name in secrets:
            mutants[f"writable {name}"] = (name, {"mode": "0666"})
            mutants[f"stale exception {name}"] = (name, {"mode": "0400"})
            mutants[f"removed {name}"] = (name, None)
    for label, (name, change) in mutants.items():
        mutant = copy.deepcopy(secrets)
        if change is None:
            del mutant[name]
        else:
            mutant[name].update(change)
        assert problems(host, mutant), f"{host}: mutant not noticed: {label}"
    return len(mutants)


if __name__ == "__main__":
    target = sys.argv[1]
    declared = json.load(sys.stdin)
    failures = problems(target, declared)
    if failures:
        sys.exit("\n".join(failures))
    count = check_the_rule(target, declared)
    open_files = [name for (entry_host, name) in WORLD_READABLE if entry_host == target]
    print(f"{target}: {len(declared)} secrets, readable by everyone: {', '.join(open_files) or 'none'}; {count} mutants noticed")
