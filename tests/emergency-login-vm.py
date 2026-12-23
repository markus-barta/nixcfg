# Test script of tests/emergency-login-vm.nix (OPS-1090).
import datetime
import re

MBA, THROWAWAY = "@mba@", "@throwaway@"
TAILNET, LAN, INTERNET = "100.64.0.5", "192.168.1.50", "203.0.113.5"
DESTINATION = {TAILNET: "100.64.0.7", LAN: "192.168.1.101", INTERNET: "203.0.113.1"}
# -n everywhere: ssh must not read the commands of the test driver
SSH = (
    "-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR "
    "-o NumberOfPasswordPrompts=1 -o ConnectTimeout=10"
)
FILE = "/var/emergency-login/password"


def login(source, user, password, method="password", command="sudo -n id -u", port=22):
    code, out = client.execute(
        f"sshpass -p '{password}' ssh -n {SSH} -o PubkeyAuthentication=no "
        f"-o PreferredAuthentications={method} -p {port} -b {source} {user}@{DESTINATION[source]} '{command}' 2>&1",
        timeout=40,
    )
    return code, out.strip()


def expect_login(allowed, source, user, password, method="password"):
    code, out = login(source, user, password, method, "id -un")
    assert ((code, out) == (0, user)) == allowed, (allowed, source, user, method, code, out)


def wrong_passwords():
    # At the same time, so that sshd's penalties add up faster than they run out.
    client.succeed(
        f"for i in $(seq 8); do sshpass -p wrong ssh -n {SSH} -o PubkeyAuthentication=no -b {TAILNET} sos@100.64.0.7 true & done; wait"
    )


def works(password):
    return login(TAILNET, "sos", password) == (0, "0")


def secret():
    return server.succeed(f"cat {FILE}").strip()


def shadow():
    return server.succeed("getent shadow sos | cut -d: -f1,2").strip()


def stamps():
    return [int(field) for field in client.succeed("nc -w 3 100.64.0.7 9108 </dev/null").split()]


def start_drill():
    server.succeed(f"echo '{THROWAWAY}' | emergency-login drill")


def test_account_is_shut():
    """Locked, nobody logged in, nothing left of the throwaway password."""
    server.succeed("getent shadow sostest | grep -q '^sostest:!:'", "test ! -e /run/emergency-login-throwaway", "test ! -e /run/emergency-login-test-open")
    server.fail("pgrep -u sostest", "grep 'populated 1' /sys/fs/cgroup/user.slice/user-$(id -u sostest).slice/cgroup.events")
    server.fail("systemctl is-failed user@$(id -u sostest).service")  # nothing left that raises an alert


def test_is_over(seconds):
    server.wait_until_succeeds(
        "systemctl show -P ActiveState emergency-login-drill | grep -qE '^(inactive|failed)$'", timeout=seconds
    )
    test_account_is_shut()


def stay_logged_in(marker):
    """Leaves a real login of sos open in the background, recognisable by its sleep."""
    client.succeed(
        f"sshpass -p '{PASSWORD}' ssh -n {SSH} -o PubkeyAuthentication=no -b {TAILNET} sos@100.64.0.7 "
        f"'sleep {marker}' >/dev/null 2>&1 & disown"
    )
    server.wait_until_succeeds(f"pgrep -u sos -f 'sleep {marker}'", timeout=20)


def console_login(user, password):
    """Logs in on the second console, as a person would."""
    server.succeed("systemctl start getty@tty2")
    server.send_key("alt-f2")
    server.wait_until_tty_matches("2", "login: ")
    server.sleep(1)
    server.send_chars(f"{user}\n", delay=0.05)
    server.wait_until_tty_matches("2", "Password: ")
    type_line(password)


def no_shell():
    """The password may be right, but without an open test the account gets no shell."""
    server.sleep(3)
    server.fail("pgrep -u sostest bash")
    server.wait_until_fails("pgrep -u sostest", timeout=30)  # its user manager
    server.wait_until_tty_matches("2", "login: ")
    assert screen()[-1].endswith("login:"), screen()


def open_root_shell(marker):
    """A console test with a root shell and something running in it."""
    start_drill()
    console_login("sostest", THROWAWAY)
    type_line("sudo sh")
    type_line(f"sleep {marker}")
    server.succeed(f"pgrep -u root -f 'sleep {marker}'")
    server.succeed("systemctl is-active user@$(id -u sostest).service")  # so its end is really tested


def self_test(passes):
    """By hand: the exit code is the result, last-ok never moves."""
    before = stamps()[0]
    (server.succeed if passes else server.fail)("systemctl start emergency-login-test")
    server.execute("systemctl reset-failed emergency-login-test")
    assert stamps()[0] == before


def at_nine(day, result, last_ok):
    """Let the real timer fire at 09:00 of that day."""
    server.succeed(f"date -s '{day} 08:59:57' >&2")
    server.sleep(6)
    server.wait_until_fails("systemctl show -P ActiveState emergency-login-daily | grep activating", timeout=60)
    got = server.succeed("systemctl show -P Result emergency-login-daily").strip()
    assert got == result, got
    server.execute("systemctl reset-failed emergency-login-daily")
    stamp = server.succeed(f"date -d @{stamps()[0]} '+%F %T'").strip()
    assert stamp == last_ok, stamp


def logins_are_gone():
    # Let the user managers of finished logins end first, or the switch trips over them.
    server.wait_until_fails("loginctl list-users --no-legend | grep -E 'sos|mba'", timeout=60)


def switch(name):
    logins_are_gone()
    path = f"specialisation/{name}/" if name else ""
    server.succeed(f"/run/booted-system/{path}bin/switch-to-configuration test >&2")


def screen():
    return [line.strip() for line in server.get_tty_text("2").splitlines() if line.strip()]


def type_line(text):
    server.send_chars(text + "\n", delay=0.05)
    server.sleep(2)


start_all()
for machine in (server, client):
    machine.wait_for_unit("multi-user.target")
    machine.wait_for_unit("sshd.service")
    machine.wait_until_succeeds("getent shadow sos | grep -q 'sos:.y.'")
server.wait_for_unit("fail2ban.service")
# If the clock jumps to the noon of the test during boot, the timer catches up on a run. Start without one.
server.wait_until_fails("systemctl show -P ActiveState emergency-login-daily | grep activating", timeout=60)
server.succeed("rm -f /var/lib/private/emergency-login/last-ok")

with subtest("the server makes its own password"):
    PASSWORD = secret()
    assert re.fullmatch(r"[a-x]{1,7}(\.[a-x]{1,7}){6}", PASSWORD)
    server.succeed("systemctl restart emergency-login-password")
    assert secret() == PASSWORD and works(PASSWORD)

with subtest("only root can read it, and it is nowhere else"):
    modes = server.succeed(f"stat -c '%a %U:%G' /var/emergency-login {FILE}").split("\n")[:2]
    assert modes == ["700 root:root", "600 root:root"], modes
    for user in ("mba", "other", "nobody"):
        server.fail(f"setpriv --reuid={user} --clear-groups cat {FILE}")
        server.fail(f"setpriv --reuid={user} --clear-groups ls /var/emergency-login")
    self_test(True)
    # The journal, process arguments and every file (the store is fixed before the password exists).
    server.succeed(f"printf '%s' '{PASSWORD}' > /root/needle")
    server.fail("journalctl -o cat --no-pager | grep -qFf /root/needle")
    # Arguments and environments of all processes while the self-test runs, again and again.
    server.succeed(
        "(for i in 1 2 3 4; do systemctl start emergency-login-test; sleep 2; done) & "
        "while kill -0 $! 2>/dev/null; do cat /proc/[0-9]*/cmdline /proc/[0-9]*/environ >> /run/sample 2>/dev/null || true; "
        "setpriv --reuid=mba --clear-groups cat /run/credentials/emergency-login-*/password >> /run/stolen 2>/dev/null || true; done"
    )
    server.succeed("grep -aq SSH_ASKPASS_REQUIRE /run/sample")  # the sample did catch the test at work
    server.fail("grep -aqFf /root/needle /run/sample")
    server.succeed("test ! -s /run/stolen", "rm /run/sample /run/stolen")
    found = server.succeed(
        "grep -rlsFf /root/needle / --exclude-dir=proc --exclude-dir=sys --exclude-dir=dev --exclude-dir=nix || true"
    ).split()
    assert sorted(found) == ["/root/needle", FILE], found
    server.succeed("shred -u /root/needle")

with subtest("the status port answers the tailnet only"):
    assert client.succeed(f"nc -w 3 -s {TAILNET} 100.64.0.7 9108 </dev/null").strip() == "0 0 0"
    for source in (LAN, INTERNET):
        assert client.execute(f"nc -w 3 -s {source} 100.64.0.7 9108 </dev/null")[1].strip() == ""

with subtest("who may log in by password, from where"):
    for source, allowed in ((TAILNET, True), (LAN, True), (INTERNET, False)):
        expect_login(allowed, source, "sos", PASSWORD)
        expect_login(allowed, source, "mba", MBA)
        expect_login(False, source, "other", MBA)
        for user, password in (("sos", PASSWORD), ("mba", MBA), ("other", MBA)):
            expect_login(False, source, user, password, "keyboard-interactive")
    offered = client.execute(
        f"ssh -n {SSH} -o PreferredAuthentications=none -b {INTERNET} sos@{DESTINATION[INTERNET]} 2>&1"
    )[1]
    assert "Permission denied (publickey)." in offered, offered
    client.succeed("ssh-keygen -q -t ed25519 -N '' -f /root/key")
    key = client.succeed("cat /root/key.pub").strip()
    server.succeed(
        f"install -d -o mba /home/mba/.ssh && echo '{key}' > /home/mba/.ssh/authorized_keys "
        "&& chown mba /home/mba/.ssh/authorized_keys"
    )
    client.succeed(f"ssh -n {SSH} -i /root/key -b {INTERNET} mba@{DESTINATION[INTERNET]} true")

with subtest("the login does not depend on start files or /home"):
    server.succeed(
        "for f in profile bashrc; do mv /etc/$f /etc/$f.away; echo 'sleep 600' > /etc/$f; done; mv /home /home.away"
    )
    assert works(PASSWORD)
    code, out = client.execute(
        f"(sleep 3; echo 'sudo -n id -u'; sleep 3; echo exit) | sshpass -p '{PASSWORD}' "
        f"ssh {SSH} -o PubkeyAuthentication=no -tt -b {TAILNET} sos@100.64.0.7 2>&1",
        timeout=40,
    )
    assert code == 0 and "\r\n0\r\n" in out, (code, out)
    assert login(TAILNET, "sos", PASSWORD, command="echo id -u | sudo -s") == (0, "0")
    server.succeed("for f in profile bashrc; do mv /etc/$f.away /etc/$f; done; mv /home.away /home")

with subtest("scheduled self-test and its stamp"):
    assert stamps() == [0, 0, 0], stamps()
    self_test(True)
    server.fail("systemctl start emergency-login-daily")
    server.execute("systemctl stop systemd-timesyncd")
    at_nine("2027-01-10", "success", "2027-01-10 09:00:00")
    server.succeed(f"mv {FILE} /root/away")
    at_nine("2027-01-11", "exit-code", "2027-01-10 09:00:00")
    server.succeed(f"mv /root/away {FILE}")
    self_test(True)
    server.succeed("printf 'sos:%s\\n' wrong-on-purpose | chpasswd")  # three tries, all fail
    at_nine("2027-01-12", "exit-code", "2027-01-10 09:00:00")
    server.succeed(f"printf 'sos:%s\\n' '{PASSWORD}' | chpasswd")
    at_nine("2027-01-13", "success", "2027-01-13 09:00:00")

with subtest("a damaged or lost file never replaces the password"):
    before = shadow()
    server.succeed(f"cp -p {FILE} /root/away")
    for damage in (f"echo aaa.bbb.ccc.ddd.eee.fff.ggg > {FILE}", f"echo garbage > {FILE}", f"rm {FILE}"):
        server.succeed(damage, "systemctl restart emergency-login-password")
        assert shadow() == before and works(PASSWORD)
        self_test(False)
    server.fail(f"test -e {FILE}")
    server.succeed(f"cp -p /root/away {FILE}")
    self_test(True)

with subtest("copy in 1Password"):
    server.fail(f"echo '{THROWAWAY}' | emergency-login copy-ok")
    server.fail("emergency-login copy-ok < /dev/null")
    assert stamps()[2] == 0
    assert server.succeed(f"printf '%s' '{PASSWORD}' | emergency-login copy-ok").strip() == "identical"
    assert stamps()[2] > 0

    server.succeed(f"cp -p {FILE} /root/away", f"echo aaa.bbb.ccc.ddd.eee.fff.ggg > {FILE}", "touch -d @1800000000 /var/emergency-login/copy-ok")
    server.fail("echo aaa.bbb.ccc.ddd.eee.fff.ggg | emergency-login copy-ok")
    # The password and one more line: sshd would take it, a later start from the file would not.
    server.succeed(f"printf '%s\\nmore\\n' '{PASSWORD}' > {FILE}")
    server.fail(f"printf '%s\\nmore\\n' '{PASSWORD}' | emergency-login copy-ok")
    server.succeed(f"printf '%s\\n\\n' '{PASSWORD}' > {FILE}")  # only a newline more
    server.fail(f"printf '%s' '{PASSWORD}' | emergency-login copy-ok")
    assert stamps()[2] == 1800000000, "a damaged file is never confirmed"
    server.succeed(f"cp -p /root/away {FILE}")

with subtest("a new password on purpose; a lock by hand stays"):
    server.succeed("usermod -L sos")
    server.fail("systemctl restart emergency-login-password")
    server.succeed("usermod -U sos", "emergency-login new-password")
    assert not works(PASSWORD)
    PASSWORD = secret()
    self_test(True)
    assert stamps()[2] == 0, "the copy has to be confirmed again"

with subtest("the real login on the console, German layout"):
    server.succeed("systemctl start getty@tty2")
    server.send_key("alt-f2")
    server.wait_until_tty_matches("2", "login: ")
    server.send_chars("testwort.abc", delay=0.05)
    server.sleep(1)
    assert screen()[-1].endswith("login: testwort.abc"), screen()
    server.send_key("ctrl-u")
    server.sleep(1)
    assert screen()[-1].endswith("login:"), screen()
    server.send_chars("sos\n", delay=0.05)
    server.wait_until_tty_matches("2", "Password: ")
    server.send_chars("half.typed", delay=0.05)
    server.send_key("ctrl-u")
    type_line(PASSWORD)
    type_line("sudo id")
    assert "uid=0(root)" in screen()[-2], screen()
    type_line("exit")
    server.sleep(2)

with subtest("console test: aborted with an open root shell, it ends by itself"):
    before = shadow()
    test_account_is_shut()
    server.fail("echo wrong | emergency-login drill")
    test_account_is_shut()
    # The same unit, only shorter than 20 minutes.
    server.succeed(
        "mkdir -p /run/systemd/system/emergency-login-drill.service.d",
        "printf '[Service]\\nExecStart=\\nExecStart=/run/current-system/sw/bin/sleep 60\\n' "
        "> /run/systemd/system/emergency-login-drill.service.d/short.conf",
        "systemctl daemon-reload",
    )
    stay_logged_in(7001)  # a real emergency at the same time
    open_root_shell(7002)
    assert works(PASSWORD)  # the real login is never touched
    for source in DESTINATION:  # the throwaway password opens the console only
        for method in ("password", "keyboard-interactive"):
            expect_login(False, source, "sostest", THROWAWAY, method)
    code, _ = server.execute(f"echo '{THROWAWAY}' | emergency-login drill")
    assert code == 3, code
    test_is_over(90)
    server.fail("pgrep -f 'sleep 7002'")
    server.succeed("pgrep -f 'sleep 7001'", "pkill -f 'sleep 7001'")
    server.sleep(3)
    assert screen()[-1].endswith("login:"), screen()
    assert shadow() == before and works(PASSWORD)
    server.succeed("rm -r /run/systemd/system/emergency-login-drill.service.d", "systemctl daemon-reload")
    assert stamps()[1] == 0
    assert "console test recorded" in server.succeed("emergency-login drill-end complete")
    assert stamps()[1] > 0

with subtest("two console tests at the same time"):
    start = f"echo '{THROWAWAY}' | emergency-login drill"
    once = f"({start} && echo code=0 || echo code=$?)"
    codes = server.succeed(f"{once} & {once} & wait")
    assert sorted(re.findall(r"code=(\d)", codes)) == ["0", "3"], codes
    assert "sostest locked" in server.succeed("emergency-login drill-end")
    test_account_is_shut()
    # The caller of a starting test is gone: its end waits for the start and wins.
    for delay in ("0.1", "0.2", "0.4", "0.8"):
        server.succeed(f"(setsid sh -c \"{start}\" >/dev/null 2>&1 &); sleep {delay}; emergency-login drill-end")
        server.sleep(2)
        test_is_over(1)

with subtest("the end of a test does not need logind"):
    open_root_shell(7003)
    server.succeed("systemctl kill -s STOP systemd-logind")  # answers nobody
    server.succeed("emergency-login drill-end")
    test_is_over(1)
    server.fail("pgrep -f 'sleep 7003'")
    server.succeed("systemctl kill -s CONT systemd-logind")

with subtest("a login that logind holds up does not outlive the test"):
    start_drill()
    server.succeed("systemctl kill -s STOP systemd-logind")
    console_login("sostest", THROWAWAY)
    server.fail("pgrep -u sostest")  # still login(1), as root
    server.succeed("pgrep -x login", "emergency-login drill-end")
    cursor = server.succeed("journalctl -n 0 --show-cursor | sed -n 's/^-- cursor: //p'").strip()
    server.succeed("systemctl kill -s CONT systemd-logind")
    server.wait_until_succeeds(f"journalctl --after-cursor='{cursor}' -o cat | grep 'New session.*sostest.*tty'", timeout=60)
    server.wait_until_fails("pgrep -x login", timeout=60)
    no_shell()
    test_account_is_shut()

with subtest("the account cannot be locked: no shell all the same, and it keeps trying"):
    open_root_shell(7004)
    server.succeed("chattr +i /etc/shadow")  # like a full disk
    server.fail("emergency-login drill-end")
    server.fail("pgrep -f 'sleep 7004'", "getent shadow sostest | grep -q '^sostest:!:'")
    server.sleep(3)
    console_login("sostest", THROWAWAY)
    no_shell()
    assert works(PASSWORD)
    server.succeed("chattr -i /etc/shadow")
    server.wait_until_succeeds("getent shadow sostest | grep -q '^sostest:!:'", timeout=150)
    server.wait_until_succeeds("systemctl show -P ActiveState emergency-login-lock-test | grep inactive", timeout=60)
    server.succeed("emergency-login drill-end")
    test_account_is_shut()

with subtest("a start that dies half way leaves nothing open"):
    server.succeed(
        "mkdir -p /run/systemd/system/emergency-login-drill.service.d",
        "printf '[Service]\\nExecStartPre=/run/current-system/sw/bin/false\\n' "
        "> /run/systemd/system/emergency-login-drill.service.d/broken.conf",
        "systemctl daemon-reload",
    )
    server.fail(start)
    test_is_over(1)
    server.succeed("rm -r /run/systemd/system/emergency-login-drill.service.d", "systemctl daemon-reload")
    server.succeed("emergency-login drill-end")

with subtest("a switch leaves an open test alone, a clean shutdown ends it"):
    logins_are_gone()
    start_drill()
    server.succeed("/run/current-system/bin/switch-to-configuration test >&2")
    server.succeed("systemctl is-active emergency-login-drill", "getent shadow sostest | grep -q '^sostest:[$]'", "sync")
    server.shutdown()
    server.start()
    server.wait_for_unit("multi-user.target")
    last = server.succeed("journalctl -b -1 -u emergency-login-drill -o cat | tail -n 2")
    assert "Deactivated successfully" in last and "Stopped" in last, last
    test_account_is_shut()
    assert shadow() == before and works(PASSWORD)

with subtest("power cut in the middle of a console test"):
    start_drill()
    server.succeed("sync")
    server.crash()
    server.start()
    server.wait_for_unit("multi-user.target")
    server.wait_until_succeeds("getent shadow sostest | grep -q '^sostest:!:'", timeout=30)
    test_account_is_shut()
    # And before that moment: the password alone opens nothing.
    server.succeed(f"printf 'sostest:%s\\n' '{THROWAWAY}' | chpasswd")
    console_login("sostest", THROWAWAY)
    no_shell()
    server.succeed("systemctl start emergency-login-lock-test")
    test_account_is_shut()
    assert shadow() == before and works(PASSWORD)
    self_test(True)

with subtest("wrong passwords do not lock the person out"):
    wrong_passwords()
    assert works(PASSWORD)
    assert "Currently banned:\t0" in server.succeed("fail2ban-client status sshd")

with subtest("every server has its own password"):
    client.succeed("systemctl start emergency-login-test")
    other = client.succeed(f"cat {FILE}").strip()
    assert other != PASSWORD and not works(other)

with subtest("the other variants of the fleet"):
    switch("public-server")
    expect_login(True, TAILNET, "sos", PASSWORD)
    expect_login(True, TAILNET, "mba", MBA)
    expect_login(False, LAN, "sos", PASSWORD)
    switch("mba-key-only")
    expect_login(True, LAN, "sos", PASSWORD)
    expect_login(False, TAILNET, "mba", MBA)

with subtest("every guard is needed"):
    switch("no-pam")
    expect_login(False, TAILNET, "sos", PASSWORD)
    switch("keyboard-interactive")
    expect_login(True, INTERNET, "mba", MBA, "keyboard-interactive")
    self_test(False)
    switch("no-exemption")
    wrong_passwords()
    assert not works(PASSWORD)

with subtest("rollback removes the user, the next switch brings it back"):
    switch(None)
    self_test(True)
    switch("without")
    server.fail("getent passwd sos", "getent passwd sostest", "grep '^sos' /etc/shadow", "test -e /run/current-system/sw/bin/emergency-login")
    switch(None)
    assert secret() == PASSWORD and works(PASSWORD)
    self_test(True)

with subtest("the moment of the first switch: the old sshd accepts no password with the new PAM files"):
    old = "$(command -v sshd) -f /run/booted-system/specialisation/without/etc/ssh/sshd_config -p 2200 -o PidFile=/run/old-sshd.pid"
    for variant, allowed in ((None, False), ("keyboard-interactive", True)):  # the second: PAM opened for all of sshd
        switch(variant)
        server.succeed(f"PATH=$PATH:/run/current-system/sw/bin {old}")
        code, out = login(INTERNET, "mba", MBA, "keyboard-interactive", "id -un", port=2200)
        assert ((code, out) == (0, "mba")) == allowed, (variant, code, out)
        server.succeed("kill $(cat /run/old-sshd.pid)")
    switch(None)

with subtest("rollback in the middle of a console test, even with a hanging logind"):
    open_root_shell(7020)
    server.succeed("systemctl kill -s STOP systemd-logind")
    code, out = server.execute("timeout 300 /run/booted-system/specialisation/without/bin/switch-to-configuration test 2>&1")
    # 4: done, but something went wrong. Only the silent logind may be that something.
    assert code == 0 or (code == 4 and "Unable to list users with logind" in out), (code, out)
    assert "units failed" not in out and "Failed to" not in out, out
    server.fail("getent passwd sostest", "pgrep -f 'sleep 7020'", "grep '^sos' /etc/shadow")
    server.succeed("systemctl kill -s CONT systemd-logind")
    switch(None)
    test_account_is_shut()
    assert works(PASSWORD)

with subtest("rollback and a changed file: the password known to 1Password is not replaced"):
    server.succeed(f"printf '%s' '{PASSWORD}' | emergency-login copy-ok", f"cp -p {FILE} /root/away")
    server.fail(f"printf '%s\\nmore' '{PASSWORD}' | emergency-login copy-ok")
    assert stamps()[2] == 0  # unconfirmed, and still the known password below
    for damage in (f"echo aaa.bbb.ccc.ddd.eee.fff.ggg > {FILE}", f"rm {FILE}"):
        server.succeed(damage)
        switch("without")
        server.fail("/run/booted-system/bin/switch-to-configuration test >&2")  # says that a unit failed
        assert shadow().split(":")[1] == "!"
        self_test(False)
        server.succeed(f"cp -p /root/away {FILE}", "systemctl restart emergency-login-password")
        assert works(PASSWORD)
        self_test(True)

print("emergency login VM: OK", datetime.datetime.now().isoformat(timespec="seconds"))
