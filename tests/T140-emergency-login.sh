#!/usr/bin/env bash
# T140 (OPS-1090): the emergency login on the configuration of every server. Behaviour is proven in
# tests/emergency-login-vm.nix; this test proves that each host gets the rule it should have and that
# nothing reads the password.
# 1. sshd -T on the host's own settings, as the host is and with the login switched on: who may use a
#    password, from where. A host whose turn is still to come behaves as before.
# 2. PAM checks passwords for sshd only under our rule; `sos` and its twin for console tests, `sostest`, have no SSH key,
#    no writable home and the plain shell. `sostest` gets in nowhere over SSH.
# 3. No container, unit, file share, ZFS snapshot or replication covers /var/emergency-login.
# 4. German console layout; csb0's built alert script asks nobody before its own turn, then exactly
#    these servers at exactly their addresses.
set -euo pipefail
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
flake="${T140_FLAKE:-$repo}"
command -v sshd >/dev/null || {
  echo "T140: sshd is needed (nix-shell -p openssh)" >&2
  exit 2
}
work=$(mktemp -d)
trap 'trash "$work" >/dev/null 2>&1 || true' EXIT
ssh-keygen -q -t ed25519 -N "" -f "$work/hostkey"

facts=$(<"$repo/tests/emergency-login-host.nix")
for host in hsb0 hsb1 hsb8 hsb9 csb0 csb1; do
  nix eval --json "$flake#nixosConfigurations.$host" --apply "$facts" >"$work/$host.json"
done

PYTHONDONTWRITEBYTECODE=1 python3 - "$repo" "$work" <<'PY'
import json
import re
import subprocess
import sys
from pathlib import Path

repo, work = Path(sys.argv[1]), Path(sys.argv[2])
PUBLIC = {"csb0", "csb1"}
MBA = {"csb0", "csb1", "hsb0"}
TAILNET = ["100.64.0.0/10", "fd7a:115c:a1e0::/48"]
LAN = "192.168.1.0/24"
DIR = "/var/emergency-login"
sources = {  # address -> kind
    "100.64.0.5": "tailnet", "fd7a:115c:a1e0::5": "tailnet", "192.168.1.50": "lan",
    "192.168.33.9": "other", "172.17.0.2": "other", "10.255.5.2": "other", "127.0.0.1": "other",
    "100.63.255.1": "other", "203.0.113.5": "other", "2001:db8::5": "other", "fe80::1": "other",
}
addresses = {}
sshd = subprocess.check_output(["bash", "-c", "command -v sshd"], text=True).strip()


def covers(path):
    """True if reading `path` recursively would reach the password, or path lies inside the directory."""
    path = path.strip().lstrip("-+!").rstrip("/") or "/"
    return path == "/" or DIR == path or DIR.startswith(path + "/") or path.startswith(DIR + "/")


def source_of(volume):
    if isinstance(volume, dict):
        return volume.get("source") or ""
    return volume.split(":", 1)[0]


for host in ("hsb0", "hsb1", "hsb8", "hsb9", "csb0", "csb1"):
    d = json.loads((work / f"{host}.json").read_text())

    def need(ok, message):
        if not ok:
            sys.exit(f"T140 {host}: {message}")

    addresses[host] = d["address"]
    networks = TAILNET + ([] if host in PUBLIC else [LAN])

    # 1. the rule as sshd reads it
    def check_rule(side, label, may):
        lines = []
        for key, value in side["settings"].items():
            if value is None or str(value).startswith("/nix/store/"):
                continue
            value = " ".join(value) if isinstance(value, list) else {True: "yes", False: "no"}.get(value, value)
            lines.append(f"{key} {value}")
        # paths of the target system are left out
        lines += [l for l in side["extra"].splitlines()
                  if not re.match(r"\s*(PAMServiceName|HostKey|Subsystem|XAuthLocation|AuthorizedKeys\w*|ListenAddress|Port)\b", l)]
        need(side["settings"].get("UsePAM") is True, f"{label}: sshd must use PAM")
        lines = [l for l in lines if not l.startswith("UsePAM ")]  # unknown to sshd on macOS
        config = work / f"{host}.conf"
        config.write_text(f"HostKey {work}/hostkey\n" + "\n".join(lines) + "\n")
        for user in ("sos", "sostest", "mba", "markus", "gb", "kiosk", "root"):
            for address, kind in sources.items():
                out = subprocess.run([sshd, "-T", "-f", str(config), "-C",
                                      f"user={user},addr={address},laddr={d['address']},lport={side['ports'][0]}"],
                                     capture_output=True, text=True)
                need(out.returncode == 0, f"{label}: sshd -T: {out.stderr}")
                seen = dict(line.lower().split(" ", 1) for line in out.stdout.splitlines() if " " in line)
                allowed = may(user, kind)
                need(seen["passwordauthentication"] == ("yes" if allowed else "no"), f"{label}: {user} from {address}: password should be {allowed}")
                # With PAM checking passwords, this is a second way to use them.
                keyboard = seen["kbdinteractiveauthentication"] == "yes"
                need(label == "before" or not keyboard, f"{label}: {user} from {address}: keyboard-interactive must be off")
                second = keyboard and side["unixAuth"]
                need(second == (allowed and label == "before"), f"{label}: {user} from {address}: keyboard-interactive takes the password: {second}")
                need(seen["pubkeyauthentication"] == "yes", f"{label}: {user} from {address}: keys must keep working")
                need(seen["authenticationmethods"] == "any", f"{label}: one method must be enough")
                need(seen["permitrootlogin"] == "no", f"{label}: root login must stay off")

    on, real = d["on"], d["real"]
    rule = lambda user, kind: (user == "sos" or (user == "mba" and host in MBA)) and (
        kind == "tailnet" or (kind == "lan" and host not in PUBLIC))
    need([l.strip() for l in on["extra"].splitlines() if l.strip()][-1] == "Match all", "our Match block must be closed and last")
    check_rule(on, "on", rule)
    if real["enabled"]:
        check_rule(real, "now", rule)
    else:
        check_rule(real, "before", lambda user, kind: host in MBA)
        need(not {"sos", "sostest"} & set(real["users"]), "sos exists before its turn")
        need(real["keyMap"] == ("us" if host == "hsb9" else "de-latin1-nodeadkeys"), "console layout changed before its turn")
    need(on["settings"]["PerSourcePenaltyExemptList"] == ",".join(networks), "sshd penalties must spare exactly our networks")
    need(d["fail2ban"] is None or set(networks) <= set(d["fail2ban"]), "fail2ban must spare our networks")

    # 2. PAM and the user
    need(on["ourAuth"] is True and re.search(r"^\s*Match User .*\n\s*PasswordAuthentication yes\n\s*PAMServiceName emergency-login-sshd\n\s*Match all$", on["extra"].strip(), re.M),
         "our block must bring its own PAM service that checks passwords")
    need(on["unixAuth"] is False, "PAM must go on refusing passwords for everybody else, also in the moment of a switch")
    for name, account in d["accounts"].items():  # sostest, for the console test, is a twin of sos
        need(account["home"] == "/var/empty" and not account["createHome"], f"{name} must not have a writable home")
        need(account["keys"] == [] and account["keyFiles"] == [], f"{name} must have no SSH key")
        need(account["extraGroups"] == ["wheel"], f"groups of {name}: {account['extraGroups']}")
        shell = {"sos": "emergency-shell", "sostest": "emergency-test-shell"}[name]
        need(account["shell"].endswith(f"-{shell}/bin/{shell}"), f"shell of {name}: {account['shell']}")
        need(account["hashedPassword"] == "!", "no password may be in the configuration")
    need(9108 in d["firewall"] and 9108 not in d["firewallEverywhere"], "the status port belongs on tailscale0 only")
    need(d["socket"]["ListenStream"] == f"{d['address']}:9108" and d["socket"]["IPAddressAllow"] == TAILNET
         and d["socket"]["IPAddressDeny"] == "any", "the status port must refuse everybody outside the tailnet by itself")

    # 3. nothing reads the password
    need(covers("/var") and covers("/") and covers(DIR) and not covers("/var/lib") and not covers("/var/empty"), "self-check of covers()")
    readers = {f"container {n}": [source_of(v) for v in vs] for n, vs in {**d["containers"], **d["oci"]}.items()}
    readers |= {f"volume {n}": [device] for n, device in d["volumes"].items() if device}
    for name, entries in d["units"].items():
        for kind, value in entries:
            # LoadCredential=name:path, BindPaths=source:destination
            path = value.split(":", 1)[-1] if kind == "LoadCredential" else value.split(":", 1)[0]
            # These two only narrow what a unit sees anyway; a bind mount or a file hands something over.
            if kind == "ReadOnlyPaths" and path.lstrip("-+") in ("/", "/var"):
                continue
            readers.setdefault(f"unit {name} {kind}", []).append(path)
    readers |= {f"share {n}": [p] for n, p in d["shares"].items() if p}
    need(any(n.startswith("container ") for n in readers), "no containers found, the check would be empty")
    for name, paths in readers.items():
        for path in paths:
            if not path.lstrip("-+").startswith("/"):
                continue
            need(not covers(path), f"{name} reads {path}, which contains {DIR}")
    mount = max((m for m in d["mounts"] if DIR == m or DIR.startswith(m.rstrip("/") + "/")), key=len)
    dataset = d["mounts"][mount]
    need(not d["auto"], "zfs auto-snapshot would keep old passwords")
    for name, recursive in d["sanoid"].items():
        need(name != dataset and not (recursive and dataset.startswith(name + "/")),
             f"sanoid snapshots {name}, which holds {DIR}")
    need(d["syncoid"] == [], f"replication needs a look: {d['syncoid']}")

    # 4. console
    need(on["keyMap"] == "de-latin1-nodeadkeys", f"console layout is {on['keyMap']}")
    print(f"ok {host} ({'on' if real['enabled'] else 'its turn is still to come'}): password from {', '.join(networks)}; {len(readers)} possible readers checked; {DIR} on {dataset}")

# What the built alert script of csb0 asks: nobody before csb0's own turn, then all six.
csb0 = json.loads((work / "csb0.json").read_text())
expected = [{"name": h, "address": a, "port": 9108, "console": h in PUBLIC} for h, a in addresses.items()]
for label, unit, hosts in (("on", csb0["alertsOn"], expected),
                           ("now", csb0["alerts"], expected if csb0["real"]["enabled"] else [])):
    parts = subprocess.check_output(["nix-store", "-qR", unit], text=True).split()
    script = next(p for p in parts if p.endswith("-ops-alerts-checks.py.drv"))
    shown = json.loads(subprocess.check_output(["nix", "derivation", "show", f"{script}^*"], text=True))
    built = next(iter(shown.get("derivations", shown).values()))
    # Nix versions show the attributes in different places.
    source = (built.get("structuredAttrs") or json.loads(built["env"].get("__json", "null")) or built["env"])["text"]
    asked = json.loads(re.search(r'^EMERGENCY_LOGINS = json\.loads\(r"""(.*)"""\)$', source, re.M)[1])
    if sorted(asked, key=lambda h: h["name"]) != sorted(hosts, key=lambda h: h["name"]):
        sys.exit(f"T140 csb0 {label}: ops-alerts asks {asked}, it should be {hosts}")

# The directory is named only where it is meant to be.
named = subprocess.check_output(["git", "-C", str(repo), "grep", "-lF", DIR], text=True).split()
unexpected = [n for n in named if not re.match(
    r"modules/shared/emergency-login/|tests/(T140-emergency-login\.sh|emergency-login-vm\.\w+)$|hosts/\w+/(docs/RUNBOOK|README)\.md$", n)]
if unexpected:
    sys.exit(f"T140: {DIR} is used in {unexpected}")
print("T140 ok")
PY
