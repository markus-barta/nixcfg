#!/usr/bin/env python3
"""Execute the rendered guest helpers in an unprivileged filesystem fixture.

Systemd, user switching and device discovery are mocked here; the real unit,
KVM sandbox and nftables rules also require the documented live guest proof.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


root, work, module_file = map(Path, sys.argv[1:])
provision = json.loads(module_file.read_text())["colima"]["provision"][0]["script"]
control = (root / "modules/ci-vm/files/control.sh").read_text()
unit_template = re.search(r'cat >"/etc/systemd/system/ci-runner-\$id.service" <<UNIT\n(.*?)\nUNIT', provision, re.S)[1]
# This is a unit-policy check, not a live systemd namespace proof. /var/lib is
# readable under ProtectSystem=strict; ProtectHome hides only the home trees.
# Refuse new namespace overrides until host-load visibility is reviewed again.
namespace_keys = {
    "ProtectHome", "ProtectSystem", "ReadWritePaths", "ReadOnlyPaths",
    "InaccessiblePaths", "TemporaryFileSystem", "RootDirectory", "RootImage",
    "BindPaths", "BindReadOnlyPaths",
}
namespace_policy = [line for line in unit_template.splitlines()
                    if line.split("=", 1)[0] in namespace_keys]
assert namespace_policy == ["ProtectSystem=strict", "ReadWritePaths=$dir", "ProtectHome=true"], \
    "review host-load mount visibility under the changed runner namespace policy"
print("ok guest unit text: runner namespace directives match the reviewed policy")
# OPS-677: these two keep setuid helpers and subordinate UIDs out of reach. The
# relaxed user namespaces and the UID-based firewall rule both rely on them.
privileges = [line for line in unit_template.splitlines()
              if line.split("=", 1)[0] in {"NoNewPrivileges", "CapabilityBoundingSet", "AmbientCapabilities"}]
assert privileges == ["NoNewPrivileges=true", "CapabilityBoundingSet="], \
    "review the user-namespace relaxation and guest firewall under the changed runner privileges"
print("ok guest unit text: runner keeps NoNewPrivileges and an empty capability bounding set")
register = (root / "modules/ci-vm/files/register.sh").read_text()
bash = shutil.which("bash")
fixture_count = 0


def write(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


def fixture():
    global fixture_count
    fixture_count += 1
    base = work / f"guest-{fixture_count}"
    base.mkdir()
    bindir = base / "bin"
    bindir.mkdir()
    write(base / "etc/ci-vm-repositories.json", '[{"id":"hausnetz"}]')
    write(base / "etc/resolv.conf", 'nameserver 127.0.0.54\n')
    write(base / "var/lib/ci-vm/ready", "fixture-boot\n")
    write(base / "proc/sys/kernel/random/boot_id", "fixture-boot\n")
    write(base / "proc/sys/kernel/apparmor_restrict_unprivileged_userns", "0\n")
    (base / "var/lib/ci-runners/hausnetz").mkdir(parents=True)
    (base / "run").mkdir()
    write(base / "runner-unit", unit_template)
    stub = f"#!{sys.executable}\n" + r'''
import os, pathlib, subprocess, sys
base = pathlib.Path(os.environ["GUEST_FIXTURE"])
command = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
with (base / "calls").open("a") as stream:
    # No token/environment data is logged by any stub.
    stream.write(command + " " + " ".join(args) + "\n")
if command == "systemctl":
    if args[0] == "is-active":
        name = ("FIREWALL_ACTIVE" if "ci-vm-firewall.service" in args else
                "DNS_ACTIVE" if "ci-vm-dns.service" in args else "RUNNER_ACTIVE")
        sys.exit(0 if os.environ.get(name, "1") == "1" else 3)
    if args[0] == "show":
        assert args[1] == "lima-guestagent.service"
        assert args[2:] == ["--property=MainPID", "--value"]
        print(os.environ.get("CONTROL_MAINPID", "2346"))
    if args[0] == "freeze":
        (base / "frozen").write_text("yes")
        if os.environ.get("RACE_WORKER") == "1": (base / "worker").touch()
    if args[0] == "thaw":
        (base / "frozen").write_text("")
        if os.environ.get("WORKER_RC") == "0" or (base / "worker").exists():
            (base / "worker-progress").touch()
            (base / "lease-renewal-progress").touch()
            unit = (base / "runner-unit").read_text()
            once = "Environment=ACTIONS_RUNNER_INPUT_ONCE=true\n" in unit
            blocked = "ConditionPathExists=!/run/ci-vm-draining\n" in unit and (base / "run/ci-vm-draining").exists()
            if not once or not blocked: (base / "new-job").touch()
    if args[0] == "stop":
        if os.environ.get("RUNNER_ACTIVE", "1") == "1":
            assert (base / "frozen").read_text() == "yes", "listeners were not frozen before stop"
elif command == "dns-python":
    import socket, struct
    from unittest import mock
    attempts = 0
    class Client:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def settimeout(self, value): assert value == 2
        def connect(self, address): assert address == ('127.0.0.54', 53)
        def send(self, query):
            assert query == struct.pack('!6H', 0x792, 0x100, 1, 0, 0, 0) + b'\x04host\x04lima\x08internal\x00\x00\x01\x00\x01'
            self.query = query
        def recv(self, size):
            global attempts
            attempts += 1
            (base / 'dns-attempts').write_text(str(attempts))
            mode = os.environ.get('DNS_REPLY', 'ok')
            if mode == 'retry' and attempts < 3: raise TimeoutError('fixture startup delay')
            if mode == 'timeout': raise TimeoutError('fixture resolver timeout')
            return struct.pack('!6H', 0x792, 0x8183 if mode == 'nxdomain' else 0x8180,
                               1, 0 if mode == 'empty' else 1, 0, 0) + self.query[12:] + b'\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x00\x00\x04\xc0\xa8\x05\x02'
    with mock.patch.object(socket, 'socket', return_value=Client()):
        exec(compile(sys.stdin.read(), 'DNS_READY', 'exec'))
elif command == "useradd":
    assert args == ['--system', '--gid', 'vm-resolver', '--no-create-home', '--shell', '/usr/sbin/nologin', 'vm-resolver']
    assert (base / 'resolver-group').exists()
    (base / 'resolver-user').touch()
elif command == "id":
    if args == ['vm-resolver']:
        sys.exit(0 if (base / 'resolver-user').exists() else 1)
    assert args in [["-u", "ci-hausnetz"], ["-u", "ci-extra"]]
    print("1234" if args[1] == "ci-hausnetz" else "1235")
elif command == "pgrep":
    assert args[0] == "-u" and args[1] in {"1234", "1235"} and "Runner[.]Worker" in args[-1]
    if args[1] == "1235" and os.environ.get("EXTRA_IDLE") == "1": sys.exit(1)
    sys.exit(0 if (base / "worker").exists() else int(os.environ.get("WORKER_RC", "1")))
elif command == "pkill":
    raise AssertionError("drain must preserve the listener's job lease-renewal loop")
elif command == "journalctl":
    raise AssertionError("readiness must use service state and host inventory, not immediate journal timing")
elif command == "stat":
    assert args[:2] == ["-c", "%a"]
    print(oct(pathlib.Path(args[-1]).stat().st_mode & 0o777)[2:])
elif command == "runuser":
    if args[-3:-1] == ["test", "-r"]:
        sys.exit(0 if os.environ.get("TOKEN_READABLE") == "1" else 1)
    assert args == ["--preserve-environment", "-u", "ci-hausnetz", "--", "./config.sh"]
    assert os.environ["ACTIONS_RUNNER_INPUT_TOKEN"] == "fixture-registration-value"
    assert os.environ["ACTIONS_RUNNER_INPUT_NAME"] == "mbp2607-hausnetz"
    sys.exit(subprocess.call([os.environ["FIXTURE_BASH"], "./config.sh"]))
elif command == "tar":
    (base / "extracted").touch()
elif command == "dpkg":
    assert args == ["--configure", "-a"]
    if os.environ.get("DPKG_FAIL") == "1": sys.exit(1)
    (base / "dpkg-configured").touch()
elif command == "apt-get":
    if "install" in args:
        assert (base / "dpkg-configured").exists(), "interrupted dpkg was not repaired before install"
elif command == "groupadd":
    assert args in [["-f", "--system", "vm-resolver"], ["-f", "kvm"]]
    if args[-1] == "vm-resolver": (base / "resolver-group").touch()
elif command == "getent":
    assert args == ["ahostsv4", "ports.ubuntu.com"]
elif command == "sysctl":
    key = "kernel.apparmor_restrict_unprivileged_userns"
    value = base / "proc/sys/kernel/apparmor_restrict_unprivileged_userns"
    config = base / "etc/sysctl.d/99-ci-vm-userns.conf"
    if args == ["-q", "-p", str(config)]:
        if os.environ.get("USERNS_APPLY_FAIL") == "1": sys.exit(1)
        if config.exists() and os.environ.get("USERNS_APPLY_IGNORED") != "1":
            setting, configured = config.read_text().strip().split("=")
            assert setting.strip() == key
            value.write_text(configured.strip() + "\n")
    else:
        assert args == ["-n", key]
        print(value.read_text().strip())
elif command not in {"modprobe", "groupadd", "chgrp"}:
    raise AssertionError(command)
'''
    for name in ["systemctl", "id", "pgrep", "pkill", "journalctl", "stat", "runuser", "tar", "modprobe", "groupadd", "chgrp", "dpkg", "apt-get", "getent", "sysctl", "dns-python", "useradd"]:
        write(bindir / name, stub, 0o755)
    return base


def adapt(source, base):
    for prefix in ["/etc/ci-vm", "/etc/resolv.conf", "/etc/systemd/system", "/etc/sysctl.d", "/var/lib/ci-runners", "/var/lib/ci-vm", "/proc/", "/run/ci-vm", "/etc/udev", "/dev/kvm", "/nix/", "/usr/sbin/dnsmasq"]:
        source = source.replace(prefix, str(base) + prefix)
    return source.replace("/usr/sbin/runuser", str(base / "bin/runuser")).replace('/usr/bin/python3', str(base / 'bin/dns-python')).replace('mv -fT ', 'mv -f ')


def run(source, base, *args, **settings):
    script = base / "script.sh"
    write(script, adapt(source, base))
    environ = dict(os.environ, PATH=str(base / "bin") + os.pathsep + os.environ["PATH"],
                   GUEST_FIXTURE=str(base), FIXTURE_BASH=bash)
    environ.update(settings)
    # Each mocked CLI starts Python; allow for a loaded workstation. Production
    # transport/process-group deadlines have separate dispatcher contracts.
    return subprocess.run([bash, str(script), *args], env=environ, text=True, capture_output=True, timeout=30)


# A condition-skipped systemctl start returns success: readiness must still fail.
base = fixture()
assert run(control, base, "ready", "--provision-only").returncode == 0
assert not (base / "run/ci-vm-host-qos-ready").exists(), "inspection opened the activation gate"
write(base / "proc/sys/kernel/apparmor_restrict_unprivileged_userns", "1\n")
for args in [("ready",), ("ready", "--provision-only")]:
    assert run(control, base, *args).returncode != 0, "restricted user namespaces were called ready"
assert not (base / "run/ci-vm-host-qos-ready").exists(), "failed userns readiness opened the activation gate"
assert "systemctl start" not in (base / "calls").read_text(), "failed userns readiness started a runner"
write(base / "proc/sys/kernel/apparmor_restrict_unprivileged_userns", "0\n")
assert run(control, base, "ready", RUNNER_ACTIVE="0").returncode != 0, "skipped unit was called ready"
assert run(control, base, "ready", FIREWALL_ACTIVE="0").returncode != 0, "failed firewall was called ready"
assert run(control, base, "ready").returncode == 0
write(base / "var/lib/ci-runners/hausnetz/.runner", "{}")
assert run(control, base, "ready", OLD_STALE_RUNNER="1").returncode == 0, "old invocation rejected a fresh enrollment"
assert "journalctl" not in (base / "calls").read_text()
assert run(control, base, "enrolled").stdout == "CI_VM_STATUS=enrolled:hausnetz\n"
print("ok guest readiness: skipped/failed units rejected; host inventory owns stale-registration detection without journal timing")

for settings in [{"DNS_ACTIVE": "0"}, {"DNS_REPLY": "timeout"}, {"DNS_REPLY": "empty"}, {"DNS_REPLY": "nxdomain"}]:
    for args in [("ready",), ("ready", "--provision-only")]:
        base = fixture()
        result = run(control, base, *args, **settings)
        assert result.returncode != 0, (settings, result.stderr)
        assert not (base / "run/ci-vm-host-qos-ready").exists()
        assert "systemctl start" not in (base / "calls").read_text()
# Keep the two atomic writers identical without adding another deployed helper.
writer = provision[provision.index('resolver_tmp=$(mktemp'):provision.index('\n\n# Ubuntu repositories')]
assert '\n'.join('  ' + line for line in writer.splitlines()) in control


def ready_repairs(source):
    for args in [('ready',), ('ready', '--provision-only')]:
        for symlink in (False, True):
            base = fixture()
            resolver = base / 'etc/resolv.conf'
            target = base / 'etc/colima-resolv'
            overwrite = 'nameserver 192.168.5.1\n'
            if symlink:
                resolver.unlink()
                write(target, overwrite)
                resolver.symlink_to(target)
            else:
                write(resolver, overwrite)
            result = run(source, base, *args)
            assert result.returncode == 0, result.stderr
            assert not resolver.is_symlink(), 'ready retained resolver symlink'
            assert resolver.read_text() == 'nameserver 127.0.0.54\n'
            assert resolver.stat().st_mode & 0o777 == 0o644
            if symlink:
                assert target.read_text() == overwrite, 'ready overwrote symlink target'


ready_repairs(control)
mutant = control.replace('\n'.join('  ' + line for line in writer.splitlines()), '')
assert mutant != control
try:
    ready_repairs(mutant)
except AssertionError:
    pass
else:
    raise AssertionError('missing readiness resolver repair mutant survived')
base = fixture()
assert run(control, base, 'ready', '--provision-only', DNS_REPLY='retry').returncode == 0
assert (base / 'dns-attempts').read_text() == '3', 'transient DNS did not get three attempts'
base = fixture()
assert run(control, base, 'ready', '--provision-only', DNS_REPLY='timeout').returncode != 0
assert (base / 'dns-attempts').read_text() == '3', 'DNS failure not bounded at three attempts'
for mutant in [control.replace('  systemctl is-active --quiet ci-vm-dns.service\n', ''),
               re.sub(r"  /usr/bin/python3 - <<'DNS_READY'\n.*?\nDNS_READY\n", '', control, flags=re.S)]:
    assert mutant != control
    base = fixture()
    assert run(mutant, base, 'ready', '--provision-only', DNS_ACTIVE='0', DNS_REPLY='timeout').returncode != 0
    # Test the removed guard's own failure, independently of the other guard.
    settings = {'DNS_ACTIVE': '0'} if 'systemctl is-active --quiet ci-vm-dns.service' not in mutant else {'DNS_REPLY': 'timeout'}
    assert run(mutant, fixture(), 'ready', '--provision-only', **settings).returncode == 0, 'invalid DNS readiness mutant'
print('ok guest DNS readiness: repairs post-start files/symlinks, preserves targets, three bounded probes, failed service refuses; repair and guard mutants killed')

dns = provision[provision.index('test -x /usr/sbin/dnsmasq'):provision.index('\nif [ ! -f "$cache/ubuntu-dependencies-v2" ]')]


def dns_contract(source, symlink=False, existing_group=False):
    base = fixture()
    (base / 'etc/systemd/system').mkdir(parents=True)
    if existing_group:
        (base / 'resolver-group').touch()
    write(base / 'usr/sbin/dnsmasq', '#!/bin/sh\nexit 0\n', 0o755)
    target = base / 'etc/colima-resolv'
    if symlink:
        (base / 'etc/resolv.conf').unlink()
        write(target, 'nameserver 192.168.5.1\n')
        (base / 'etc/resolv.conf').symlink_to(target)
    result = run('set -euo pipefail\n' + source, base)
    assert result.returncode == 0, result.stderr
    assert not (base / 'etc/resolv.conf').is_symlink()
    assert (base / 'etc/resolv.conf').read_text() == 'nameserver 127.0.0.54\n'
    if symlink:
        assert target.read_text() == 'nameserver 192.168.5.1\n', 'symlink target overwritten'
    config = (base / 'etc/ci-vm-dns.conf').read_text().splitlines()
    assert config == ['port=53', 'listen-address=127.0.0.54', 'bind-interfaces', 'no-resolv',
                      'no-poll', 'no-hosts', 'server=192.168.5.2', 'host-record=host.docker.internal,192.168.5.2',
                      'host-record=host.lima.internal,192.168.5.2', 'host-record=colima-ci,127.0.0.1', 'cache-size=0']
    unit = (base / 'etc/systemd/system/ci-vm-dns.service').read_text()
    for line in ['User=vm-resolver', 'Group=vm-resolver', 'Restart=on-failure', 'NoNewPrivileges=true',
                 'ProtectSystem=strict', 'CapabilityBoundingSet=CAP_NET_BIND_SERVICE',
                 'AmbientCapabilities=CAP_NET_BIND_SERVICE']:
        assert line in unit.splitlines(), line
    assert f'ExecStart={base}/usr/sbin/dnsmasq --keep-in-foreground --conf-file={base}/etc/ci-vm-dns.conf --pid-file=' in unit
    assert 'dnsmasq.d' not in unit and '192.168.5.1' not in '\n'.join(config)
    assert run('set -euo pipefail\n' + source, base).returncode == 0, 'reboot provision failed'
    return (base / 'etc/ci-vm-dns.conf').read_text()


dns_contract(dns)
dns_contract(dns, symlink=True, existing_group=True)
for old, new in [('listen-address=127.0.0.54', 'listen-address=192.168.5.1'),
                 ('no-resolv\n', ''), ('no-hosts\n', ''), ('server=192.168.5.2', 'server=192.168.5.1'),
                 ('CapabilityBoundingSet=CAP_NET_BIND_SERVICE', 'CapabilityBoundingSet=CAP_NET_ADMIN'),
                 ("'nameserver 127.0.0.54'", "'nameserver 192.168.5.1'")]:
    assert old in dns
    try:
        dns_contract(dns.replace(old, new), symlink=True)
    except AssertionError:
        continue
    raise AssertionError('DNS provision mutant survived: ' + old)
assert '$1 ~ /^ci-/ || $1 ~ /^nixbld[0-9]+$/ {print $3}' in provision
assert 'meta skuid { $uids } ip daddr 192.168.5.2 counter reject' in provision
print('ok guest DNS provision: existing group, symlink replacement/target preservation, every-boot idempotence, isolated hardened unit, unchanged firewall; six mutants killed')

userns = provision[provision.index("# Chromium/Playwright"):provision.index("\nprintf 'ci-vm provisioning complete")]


def userns_case(source, **settings):
    base = fixture()
    write(base / "var/lib/ci-vm/ready", "")
    write(base / "proc/sys/kernel/apparmor_restrict_unprivileged_userns", "1\n")
    result = run("set -euo pipefail\n" + source, base, **settings)
    return result, base


result, base = userns_case(userns)
assert result.returncode == 0, result.stderr
assert (base / "etc/sysctl.d/99-ci-vm-userns.conf").read_text() == "kernel.apparmor_restrict_unprivileged_userns = 0\n"
assert (base / "proc/sys/kernel/apparmor_restrict_unprivileged_userns").read_text() == "0\n"
assert (base / "var/lib/ci-vm/ready").read_text() == "fixture-boot\n"
# A subsequent boot must repair both stale persistent policy and runtime state.
write(base / "etc/sysctl.d/99-ci-vm-userns.conf", "kernel.apparmor_restrict_unprivileged_userns = 1\n")
write(base / "proc/sys/kernel/apparmor_restrict_unprivileged_userns", "1\n")
assert run("set -euo pipefail\n" + userns, base).returncode == 0
assert (base / "etc/sysctl.d/99-ci-vm-userns.conf").read_text() == "kernel.apparmor_restrict_unprivileged_userns = 0\n"
assert (base / "proc/sys/kernel/apparmor_restrict_unprivileged_userns").read_text() == "0\n"
missing_dropin = re.sub(r"cat >/etc/sysctl.d/99-ci-vm-userns.conf <<'USERNS_SYSCTL'\n.*?\nUSERNS_SYSCTL\n", "", userns, flags=re.S)
restricted_dropin = userns.replace("kernel.apparmor_restrict_unprivileged_userns = 0", "kernel.apparmor_restrict_unprivileged_userns = 1")
missing_apply = userns.replace("sysctl -q -p /etc/sysctl.d/99-ci-vm-userns.conf", ":")
for mutant in [missing_dropin, restricted_dropin, missing_apply]:
    assert mutant != userns
    result, base = userns_case(mutant)
    assert result.returncode != 0, "missing/restricted/unapplied userns drop-in mutant survived"
    assert not (base / "var/lib/ci-vm/ready").read_text(), "failed userns provision wrote a ready marker"
for settings in [{"USERNS_APPLY_FAIL": "1"}, {"USERNS_APPLY_IGNORED": "1"}]:
    result, base = userns_case(userns, **settings)
    assert result.returncode != 0 and not (base / "var/lib/ci-vm/ready").read_text(), "ineffective sysctl apply was called ready"
print("ok guest userns: persistent and idempotent policy, immediate apply, fail-closed boot/readiness; missing/restricted/unapplied drop-in mutants killed")

# OPS-1185: the store is cleared on a full disk only, the disk is always trimmed, and neither can stop the start.
clearing = provision[provision.index("# The Nix store only ever grew"):provision.index("# Chromium/Playwright")]


hang = '[ -z "${HANG:-}" ] || { trap "" TERM; for _ in 1 2 3 4 5 6 7 8 9 10; do sleep 1; done; }\n'


def clearing_case(source, used, **fails):
    base = fixture()
    for path, code in [("bin/df", f"printf ' Used\\n  {used}\\n'"), ("bin/fstrim", hang.replace("HANG", "TRIM_HANG") + "exit ${TRIM_RC:-0}"),
                       (adapt("/nix/var/nix/profiles/default/bin/nix-collect-garbage", base), hang.replace("HANG", "CLEAR_HANG") + "exit ${CLEAR_RC:-0}")]:
        write(base / path, f'#!{bash}\necho "{Path(path).name} $*" >>"$GUEST_FIXTURE/calls"\n{code}\n', 0o755)
    result = run("set -euo pipefail\n" + source + "echo started\n", base, **fails)
    return result.returncode == 0 and "started" in result.stdout, (base / "calls").read_text().splitlines()


clear, look, trim = "nix-collect-garbage ", "df --output=used -B1 /", "fstrim /"
limit = 22 * 1024 ** 3
for used, fails, expected in [("8", {}, [look, trim]), (str(limit - 1), {}, [look, trim]), (str(limit), {}, [look, clear, trim]), (str(limit * 6), {}, [look, clear, trim]),
                              ("", {}, [look, trim]), (str(limit * 2), {"CLEAR_RC": "1", "TRIM_RC": "1"}, [look, clear, trim])]:
    assert clearing_case(clearing, used, **fails) == (True, expected), (used, fails, clearing_case(clearing, used, **fails))
# A tool that ignores the first signal is ended too, so that the host's limit for the whole start is never reached.
assert re.findall(r"timeout (?!-k 10 (?:240|60) )", clearing) == [] and clearing.count("timeout -k 10 ") == 2, "clear and trim need a hard end"
stubborn = clearing.replace("timeout -k 10 240", "timeout -k 0.2 0.2").replace("timeout -k 10 60", "timeout -k 0.2 0.2")
began = time.monotonic()
assert clearing_case(stubborn, str(limit), CLEAR_HANG="1", TRIM_HANG="1") == (True, [look, clear, trim]), "a tool that ignores SIGTERM stops the start"
assert time.monotonic() - began < 8, "a tool that ignores SIGTERM was not ended (each of the two would hang for ten seconds)"
for old, new, used, fails in [("-ge 23622320128", "-ge 236223201280", str(limit), {}), ("-ge 23622320128", "-ge 0", "8", {}),
                              ("  if timeout -k 10 240 /nix/var/nix/profiles/default/bin/nix-collect-garbage >/dev/null 2>&1; then\n",
                               "  timeout -k 10 240 /nix/var/nix/profiles/default/bin/nix-collect-garbage >/dev/null 2>&1\n  if true; then\n", str(limit), {"CLEAR_RC": "1"}),
                              ("fstrim / ||", "fstrim / #", "8", {"TRIM_RC": "1"})]:
    mutant = clearing.replace(old, new)
    assert mutant != clearing and subprocess.run([bash, "-n"], input=mutant, text=True).returncode == 0
    assert clearing_case(mutant, used, **fails) != (True, [look, trim] if used == "8" else [look, clear, trim]), "store clearing mutant survived: " + new
assert provision.index("systemctl enable \"ci-runner-$id.service\"") < provision.index("# The Nix store only ever grew") < provision.index(">/var/lib/ci-vm/ready\nprintf"), \
    "clear the store before this boot is marked ready"
print("ok guest store: cleared from 22 GiB, trimmed at every start, failures don't stop the start; four mutants killed")

for settings, expected in [({}, "drained"), ({"WORKER_RC": "0"}, "worker-busy"), ({"RACE_WORKER": "1"}, "worker-busy"), ({"WORKER_RC": "2"}, "unknown")]:
    base = fixture()
    result = run(control, base, "drain", **settings)
    assert result.returncode == 0 and result.stdout == f"CI_VM_STATUS={expected}\n", result.stderr
    calls = (base / "calls").read_text()
    assert calls.index("systemctl freeze") < calls.index("pgrep"), "final worker check raced the listener"
    assert ("systemctl stop" in calls) == (expected == "drained"), "drain stopped a busy/unknown runner"
    assert (base / "frozen").read_text() == "", "drain left a listener frozen"
    assert (base / "run/ci-vm-draining").exists(), "drain did not close the restart gate"
    if expected == "worker-busy":
        assert (base / "worker-progress").exists() and (base / "lease-renewal-progress").exists() and not (base / "new-job").exists(), "drain must retain the job and lease renewal without taking new work"
        result = run(control, base, "ready", "--provision-only")
        assert result.returncode == 0 and (base / "run/ci-vm-draining").exists(), result.stderr
        result = run(control, base, "ready")
        assert result.returncode == 0 and not (base / "run/ci-vm-draining").exists(), result.stderr
for old in ('Environment=ACTIONS_RUNNER_INPUT_ONCE=true\n', 'ConditionPathExists=!/run/ci-vm-draining\n'):
    base = fixture()
    write(base / "runner-unit", unit_template.replace(old, ''))
    result = run(control, base, "drain", WORKER_RC="0")
    assert result.stdout == "CI_VM_STATUS=worker-busy\n" and (base / "new-job").exists(), "drain gate/one-job mutant survived"
base = fixture()
write(base / "etc/ci-vm-repositories.json", '[{"id":"hausnetz"},{"id":"extra"}]')
result = run(control, base, "drain", WORKER_RC="0", EXTRA_IDLE="1")
assert result.stdout == "CI_VM_STATUS=worker-busy\n", result.stderr
calls = (base / "calls").read_text()
assert 'systemctl stop ci-runner-extra.service' in calls and 'systemctl stop ci-runner-hausnetz.service' not in calls
assert not (base / "new-job").exists()
print("ok guest drain: one-job sessions keep worker/lease renewal live, block restarts and stop idle peers under freeze; provision-only retains gate, ready reopens; missing once/gate mutants rejected")

for worker_rc, expected in [("0", "worker-busy"), ("1", "no-worker"), ("2", "unknown"), ("255", "unknown")]:
    base = fixture()
    result = run(control, base, "worker-active", WORKER_RC=worker_rc)
    assert result.returncode == 0 and result.stdout == f"CI_VM_STATUS={expected}\n", result.stderr
base = fixture()
assert run(control, base, "enrolled").stdout == "CI_VM_STATUS=enrolled:\n"
write(base / "etc/ci-vm-repositories.json", "malformed fixture")
for action in ["worker-active", "enrolled", "drain"]:
    result = run(control, base, action)
    assert result.returncode == 0 and result.stdout == "CI_VM_STATUS=unknown\n", (action, result.stderr)
print("ok guest protocol: busy/absent/unknown workers, empty enrollment and malformed inventory emit a single zero-exit status record")

protection = provision.split("# Protect the control path", 1)[1].split("systemctl enable --now nix-daemon.socket", 1)[0]
base = fixture()
write(base / "proc/2346/oom_score_adj", "0\n")
result = run("set -euo pipefail\n# Protect the control path" + protection, base)
assert result.returncode == 0, result.stderr
for unit in ["ssh.service", "lima-guestagent.service"]:
    assert (base / f"etc/systemd/system/{unit}.d/ci-vm.conf").read_text() == "[Service]\nOOMScoreAdjust=-900\n"
assert (base / "proc/2346/oom_score_adj").read_text() == "-900\n"
assert "systemctl show ssh.service" not in (base / "calls").read_text(), "provisioning depends on a running sshd main process"
assert "systemctl restart" not in (base / "calls").read_text(), "control protection restarted its own transport"
assert run("set -euo pipefail\n# Protect the control path" + protection, base, CONTROL_MAINPID="0").returncode != 0
print("ok guest OOM: persistent sshd/guest-agent protection; applied to the running guest agent without restart, whose missing PID refuses readiness; no sshd PID needed")

def start_path_contract(template):
    base = fixture()
    directory = base / "var/lib/ci-runners/hausnetz"
    write(directory / "bin/runsvc.sh", f'#!/bin/sh\nprintf "%s" "$ACTIONS_RUNNER_INPUT_ONCE" >"{base}/reached"\n', 0o755)
    unit = template.replace("$dir", str(directory)).replace("$user", "ci-hausnetz").replace("$id", "hausnetz")
    executable = re.search(r'^ExecStart=(.*)$', unit, re.M)[1]
    try:
        environ = dict(os.environ)
        for key, value in re.findall(r'^Environment=(\w+)=(.*)$', unit, re.M): environ[key] = value
        result = subprocess.run([executable], cwd=directory, env=environ, capture_output=True, timeout=5)
    except FileNotFoundError:
        return False
    return result.returncode == 0 and (base / "reached").read_text() == "true" and 'Restart=always\n' in unit


assert start_path_contract(unit_template), "unit does not execute the shipped bin/runsvc.sh path"
assert not start_path_contract(unit_template.replace("ExecStart=$dir/bin/runsvc.sh", "ExecStart=$dir/runsvc.sh")), "start-path mutant survived"
assert not start_path_contract(unit_template.replace("Environment=ACTIONS_RUNNER_INPUT_ONCE=true", "Environment=ACTIONS_RUNNER_INPUT_ONCE=false")), "multi-job session mutant survived"
assert not start_path_contract(unit_template.replace("Restart=always", "Restart=on-failure")), "missing clean-exit restart mutant survived"
print("ok guest start: rendered ExecStart executes; root-runsvc path mutant killed")

kvm = provision.split("modprobe kvm\n", 1)[1].split("\ncat >/etc/ci-vm-repositories.json", 1)[0]


def kvm_contract(source):
    base = fixture()
    write(base / "dev/kvm", "fixture device", 0o660)
    (base / "etc/udev/rules.d").mkdir(parents=True)
    # Device availability is checked live. Here execute the actual chmod/udev
    # writes against a regular file, without changing any workstation device.
    result = run("set -e\n" + source.replace("test -c /dev/kvm", "test -f /dev/kvm"), base)
    assert result.returncode == 0, result.stderr
    return (base / "dev/kvm").stat().st_mode & 0o006 == 0o006


assert kvm_contract(kvm), "independent nixbld UIDs cannot read/write KVM"
assert not kvm_contract(kvm.replace("0666", "0660")), "nixbld KVM mutant survived"
print("ok guest KVM: execute device permissions and udev rule; supplementary-group-only mutant killed")

parent_guard = provision.split(": >/var/lib/ci-vm/ready\n", 1)[1].split("\n# Colima installs", 1)[0]


def private_parent_contract(source):
    base = fixture()
    # The fixture is unprivileged; root ownership is verified in the live guest.
    result = run("set -e\n" + source.replace("-o root -g root ", ""), base)
    assert result.returncode == 0, result.stderr
    return (base / "etc/ci-vm-private").stat().st_mode & 0o777 == 0o700


assert private_parent_contract(parent_guard), "guest mount parent permits job-user traversal"
assert not private_parent_contract(parent_guard.replace("0700", "0755")), "public mount-parent mutant survived"
print("ok guest mount: execute private parent permissions; public-parent mutant killed")


def registration_case(source, readable=False):
    base = fixture()
    write(base / "etc/ci-vm-repositories.json", json.dumps([{
        "id": "hausnetz", "repository": "inspr-at/hausnetz", "runnerName": "mbp2607-hausnetz", "labels": ["kvm"]}]))
    write(base / "etc/ci-vm-private/secrets/hausnetz.token", "fixture-registration-value\n", 0o600)
    write(base / "var/lib/ci-runners/hausnetz/config.sh", "#!/bin/bash\nset -eu\n[ \"$ACTIONS_RUNNER_INPUT_URL\" = https://github.com/inspr-at/hausnetz ]\n[ \"$ACTIONS_RUNNER_INPUT_DISABLEUPDATE\" = true ]\nprintf '{}' >.runner\n")
    result = run(source, base, "hausnetz", TOKEN_READABLE="1" if readable else "0")
    return result, base


result, base = registration_case(register)
assert result.returncode == 0, result.stderr
assert (base / "var/lib/ci-runners/hausnetz/.runner").exists()
(base / "etc/ci-vm-private/secrets/hausnetz.token").rename(base / "retired-token")
assert run(register, base, "hausnetz").returncode == 0, "configured runner reread a retired token"
result, base = registration_case(register, readable=True)
assert result.returncode != 0 and not (base / "var/lib/ci-runners/hausnetz/.runner").exists(), "readable token reached config.sh"
mutant = register.replace('if /usr/sbin/runuser -u "ci-$id" -- test -r "$secret"; then', 'if false; then')
assert mutant != register
result, _ = registration_case(mutant, readable=True)
assert result.returncode == 0, "token-isolation mutant did not exercise enrollment"
print("ok guest token lifecycle: negative user read, environment-only config, persistent enrollment; readable-token mutant killed")

result, base = registration_case(register)
assert result.returncode == 0
directory = base / "var/lib/ci-runners/hausnetz"
(base / "etc/ci-vm-private/secrets/hausnetz.token").rename(base / "consumed-token")
for name in [".credentials", ".credentials_rsaparams", "_work/keep"]:
    write(directory / name, "nonsecret fixture\n")
for settings, expected in [({"WORKER_RC": "0"}, 3), ({"WORKER_RC": "2"}, 2)]:
    result = run(control, base, "reset-enrollment", "hausnetz", **settings)
    assert result.returncode == expected and (directory / ".runner").exists(), "reset interrupted active/unknown work"
result = run(control, base, "reset-enrollment", "unknown")
assert result.returncode != 0 and (directory / ".runner").exists(), "reset accepted an unconfigured repository"
(directory / ".credentials-unexpected").mkdir()
result = run(control, base, "reset-enrollment", "hausnetz")
assert result.returncode != 0 and (directory / ".runner").exists(), "reset accepted a non-file enrollment path"
(directory / ".credentials-unexpected").rename(base / "unexpected-directory")
result = run(control, base, "reset-enrollment", "hausnetz", RUNNER_ACTIVE="0")
assert result.returncode == 0, result.stderr
assert not any((directory / name).exists() for name in [".runner", ".credentials", ".credentials_rsaparams"])
assert (directory / "_work/keep").exists(), "reset touched the workspace"
backup, = (base / "var/lib/ci-vm").glob("retired-enrollment.*")
assert backup.stat().st_mode & 0o777 == 0o700
assert {path.name for path in backup.iterdir()} == {".runner", ".credentials", ".credentials_rsaparams"}
# A fresh one-shot token now reaches config.sh rather than being skipped.
write(base / "etc/ci-vm-private/secrets/hausnetz.token", "fixture-registration-value\n", 0o600)
assert run(register, base, "hausnetz").returncode == 0
assert (directory / ".runner").exists(), "reset prevented re-enrollment"
assert run(control, base, "ready", OLD_STALE_RUNNER="1").returncode == 0, "re-enrollment lost a cycle to old journal diagnostics"
print("ok guest re-enrollment: refuses active/unknown work, privately retires only registration files, and accepts a fresh enrollment immediately")

dependencies = provision[provision.index('if [ ! -f "$cache/ubuntu-dependencies-v2" ]; then'):provision.index("\ndownload_verified()")]


def dependencies_contract(source, **settings):
    base = fixture()
    cache = base / "cache"
    cache.mkdir()
    result = run(f'set -euo pipefail\ncache="{cache}"\n' + source, base, **settings)
    return result, base


result, base = dependencies_contract(dependencies)
assert result.returncode == 0 and (base / "cache/ubuntu-dependencies-v2").exists(), result.stderr
calls = (base / "calls").read_text()
assert calls.index("dpkg --configure -a") < calls.index(" install ")
assert " git jq sudo " in calls, "required guest tools missing"
mutant = dependencies.replace("timeout 300 dpkg --configure -a", ":")
assert mutant != dependencies and dependencies_contract(mutant)[0].returncode != 0, "interrupted-dpkg mutant survived"
result, base = dependencies_contract(dependencies, DPKG_FAIL="1")
assert result.returncode != 0 and not (base / "cache/ubuntu-dependencies-v2").exists()
assert " install " not in (base / "calls").read_text(), "failed dpkg repair reached install"
print("ok guest apt: repairs interrupted dpkg before install, aborts on repair failure; omitted-repair mutant killed")

# Execute the real verification/extraction sequence with a corrupt cached Nix
# archive. A hash failure must prevent tar and the installer from running.
prefix = provision.split("download_verified() {", 1)[1].split("cat >/etc/nix/nix.conf", 1)[0]
prefix = "download_verified() {" + prefix


def extraction_contract(source):
    base = fixture()
    cache = base / "cache"
    cache.mkdir()
    write(cache / "nix-2.31.2-aarch64-linux.tar.xz", "corrupt fixture archive")
    result = run(f'set -euo pipefail\ncache="{cache}"\n' + source, base)
    return result.returncode != 0 and not (base / "extracted").exists()


assert extraction_contract(prefix), "unverified archive reached tar"
mutant = prefix.replace('  printf \'%s  %s\\n\' "$digest" "$path" | sha256sum --check --status', "  : # deliberately skip cached verification")
assert mutant != prefix and not extraction_contract(mutant), "verify-after-extract mutant survived"
print("ok guest archive: corrupt cache never reaches extraction; missing-verification mutant killed")

# A known-good cached payload also exercises the complete hash-check function.
base = fixture()
payload = base / "payload"
payload.write_bytes(b"fixture verified bytes\n")
function = prefix.split("\nnix_version=", 1)[0]
digest = hashlib.sha256(payload.read_bytes()).hexdigest()
assert run(f'set -e\n{function}\ndownload_verified https://invalid.local "{payload}" {digest}\n', base).returncode == 0
print("ci-vm guest execution test: PASS")
