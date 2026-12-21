"""Rule behind T141: which agenix secrets may be readable by everyone (OPS-1106).

Usage: secret_file_modes.py HOST < {"name": {"mode": "0400", "owner": "0", "file": "name.age"}, ...}
"""

import copy
import json
import re
import sys

# The only files every account on the host may read: (file in nixcfg-secrets, reason).
# An entry also fails once its secret is gone, has another mode or another source
# file. A secret replaced under the same name and file is not noticed.
WORLD_READABLE = {
    ("hsb0", "static-leases-hsb0"): ("static-leases-hsb0.age", "DHCP device list, not a credential"),
    ("hsb8", "static-leases-hsb8"): ("static-leases-hsb8.age", "DHCP device list, not a credential"),
}
# Files that a container or a person other than root reads: exactly this owner and
# mode 0400. Docker keeps the numeric owner of a bind mount, so a wrong owner or a
# mode without its read bit means the consumer cannot start.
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
        # chmod also accepts forms such as u=r,go=; here only plain octal is allowed.
        if not re.fullmatch(r"0?[0-7]{3}", mode):
            found.append(f"{host}: {name} has mode {mode!r}; write it as three octal digits, such as 0400")
            continue
        others = int(mode, 8) & 0o007
        if (host, name) in WORLD_READABLE:
            if int(mode, 8) != 0o444:
                found.append(f"{host}: {name} has mode {mode}, its exception in WORLD_READABLE is only for 0444; remove it")
        elif others:
            found.append(f"{host}: {name} has mode {mode}, every account on the host can use it")
    for (entry_host, name), (source, _) in WORLD_READABLE.items():
        if entry_host != host:
            continue
        if name not in secrets:
            found.append(f"{host}: {name} is gone; remove its exception from WORLD_READABLE")
        elif secrets[name]["file"] != source:
            found.append(f"{host}: {name} now comes from {secrets[name]['file']}; its exception is only for {source}")
    for (entry_host, name), owner in READERS.items():
        if entry_host != host:
            continue
        if name not in secrets:
            found.append(f"{host}: {name} is gone, but {owner} reads it; update READERS with the change that retires it")
        elif secrets[name]["owner"] != owner or secrets[name]["mode"] not in ("0400", "400"):
            found.append(f"{host}: {name} must belong to {owner} with mode 0400, not "
                         f"{secrets[name]['owner']} with {secrets[name]['mode']}")
    return found


def check_the_rule(host, secrets):
    """Every mutant of the real host must be noticed, so the rule cannot rot."""
    mutants = {}
    for name in sorted(secrets):
        if (host, name) not in WORLD_READABLE:
            for mode in ("0444", "444", "0404", "0644", "0402", "0401", "u=r,go=r", "04444", ""):
                mutants[f"{name} with mode {mode!r}"] = (name, {"mode": mode})
    for (entry_host, name) in READERS:
        if entry_host == host:
            mutants[f"{name} owned by root"] = (name, {"owner": "0"})
            mutants[f"{name} removed"] = (name, None)
            for mode in ("0000", "0040", "0440", "0600", "0660"):
                mutants[f"{name} with mode {mode}"] = (name, {"mode": mode})
    for (entry_host, name) in WORLD_READABLE:
        if entry_host == host:
            mutants[f"{name} writable"] = (name, {"mode": "0666"})
            mutants[f"{name} with a stale exception"] = (name, {"mode": "0400"})
            mutants[f"{name} from another file"] = (name, {"file": "other.age"})
            mutants[f"{name} removed"] = (name, None)
    for label, (name, change) in mutants.items():
        mutant = copy.deepcopy(secrets)
        if change is None:
            del mutant[name]
        else:
            mutant[name].update(change)
        # No assert: python -O would skip it and the self-check would pass unchecked.
        if not problems(host, mutant):
            raise AssertionError(f"{host}: mutant not noticed: {label}")
    return len(mutants)


if __name__ == "__main__":
    target = sys.argv[1]
    declared = json.load(sys.stdin)
    for secret in declared.values():
        # Nix copies a source file to /nix/store/HASH-NAME.
        secret["file"] = re.sub(r"^[0-9a-z]{32}-", "", secret["file"])
    failures = problems(target, declared)
    if failures:
        sys.exit("\n".join(failures))
    count = check_the_rule(target, declared)
    open_files = [name for (entry_host, name) in WORLD_READABLE if entry_host == target]
    print(f"{target}: {len(declared)} secrets, readable by everyone: {', '.join(open_files) or 'none'}; {count} mutants noticed")
