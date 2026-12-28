"""Unit tests for the OPS-1090 emergency login check in csb0's alert poller.

A real TCP server stands in for the host, because the check's job is to read one
line from a socket. Each case below decides whether somebody gets paged.
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HOUR = 3600
DAY = 24 * HOUR
os.environ["TZ"] = "Europe/Vienna"
time.tzset()


def load_checks():
    source = (REPO / "hosts/csb0/ops-alerts-checks.py").read_text()
    for name in ("TARGETS", "PEERS", "SMARTHOME_LINKS", "EMERGENCY_LOGINS", "DISK_HOSTS", "SPACE_HOSTS"):
        source = source.replace(f"@{name}_JSON@", json.dumps([]))
    sys.path.insert(0, str(REPO / "modules/shared/fleet-alerts"))
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "checks.py"
        path.write_text(source)
        spec = importlib.util.spec_from_file_location("emergency_checks", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    module.TIMEOUT = 2
    return module


checks = load_checks()


class EmergencyLogin(unittest.TestCase):
    def ask(self, *chunks: bytes, console: bool = False) -> list[str]:
        """Problem keys for a host that answers with these chunks."""
        with socket.create_server(("127.0.0.1", 0)) as server:

            def answer():
                connection, _ = server.accept()
                with connection:
                    for chunk in chunks:
                        connection.sendall(chunk)
                        time.sleep(0.05)

            thread = threading.Thread(target=answer, daemon=True)
            thread.start()
            host = {"name": "h", "address": "127.0.0.1", "port": server.getsockname()[1], "console": console}
            found = checks.check_emergency_login(host)
            thread.join(5)
        self.found = found
        self.texts = [problem.text for problem in found]
        return [problem.key for problem in found]

    @staticmethod
    def line(passed: bool = True, console: float = 0, copy: float = 1) -> bytes:
        """The last due self-test passed, or the one before it; the ages of the two other stamps."""
        now = time.time()
        login = checks.emergency_login_due(now) - (0 if passed else DAY)
        return f"{int(login)} {int(now - console) if console else 0} {int(now - copy) if copy else 0}\n".encode()

    def test_healthy_host_is_quiet(self):
        self.assertEqual(self.ask(self.line()), [])
        self.assertEqual(self.ask(self.line(console=99 * DAY), console=True), [])

    def test_missed_run_is_reported_the_same_morning(self):
        self.assertEqual(self.ask(self.line(passed=False)), ["emergency:h:login"])

    def test_which_run_is_due(self):
        at = lambda text: datetime.datetime.fromisoformat(text).timestamp()  # noqa: E731
        for now, due in (
            ("2027-01-10 10:59", "2027-01-09 09:00"),
            ("2027-01-10 11:00", "2027-01-10 09:00"),
            ("2027-01-11 00:30", "2027-01-10 09:00"),
            ("2027-03-28 11:00", "2027-03-28 09:00"),  # 23-hour day
            ("2027-03-28 10:59", "2027-03-27 09:00"),
            ("2027-10-31 11:00", "2027-10-31 09:00"),  # 25-hour day
            ("2027-10-31 10:59", "2027-10-30 09:00"),
        ):
            self.assertEqual(checks.emergency_login_due(at(now)), at(due), now)

    def test_never_passed(self):
        self.assertEqual(self.ask(b"0 0 1\n"), ["emergency:h:login"])
        self.assertIn("has never passed", self.texts[0])

    def test_console_test_only_where_there_is_a_console(self):
        self.assertEqual(self.ask(self.line(console=101 * DAY)), [])
        self.assertEqual(self.ask(self.line(console=101 * DAY), console=True), ["emergency:h:console"])
        self.assertEqual(self.ask(self.line(), console=True), ["emergency:h:console"])

    def test_copy_in_1password_not_confirmed(self):
        self.assertEqual(self.ask(self.line(copy=0)), ["emergency:h:copy"])

    def test_answer_in_two_packets(self):
        whole = self.line()
        self.assertEqual(self.ask(whole[:7], whole[7:]), [])

    def test_anything_unreadable_is_a_problem(self):
        for answer in ((b"",), (b"\n",), (b"12 13\n",), (b"a b c\n",), (b"9" * 200,), (b"9999999999 0 1\n",), (b"-99999999999999 0 1\n",)):
            self.assertEqual(self.ask(*answer), ["emergency:h:unread"], answer)
        host = {"name": "h", "address": "127.0.0.1", "port": 1, "console": False}
        self.assertEqual([p.key for p in checks.check_emergency_login(host)], ["emergency:h:unread"])

    def test_no_answer_is_no_recovery(self):
        """Through the real engine: failing, announced, host gone, host back and well."""
        sent: list[str] = []
        answers = [self.line(passed=False)] * 2 + [b"\n"] * 3 + [self.line()]
        with tempfile.TemporaryDirectory() as directory:
            previous, checks.STATE_PATH = checks.STATE_PATH, f"{directory}/state.json"
            try:
                for answer in answers:
                    def check(answer=answer):
                        self.ask(answer)
                        return self.found

                    checks.engine.run_cycle(
                        checks.STATE_PATH, time.time(), check, checks.render, lambda text, _: sent.append(text) or True
                    )
            finally:
                checks.STATE_PATH = previous
        self.assertEqual(len(sent), 3, sent)
        self.assertIn("last passed on", sent[0])
        self.assertIn("not readable", sent[1])
        self.assertNotIn("Cleared", sent[1])
        self.assertIn("Cleared", sent[2])
        self.assertIn("last passed on", sent[2])

    def test_the_cycle_includes_every_host(self):
        checks.EMERGENCY_LOGINS = [{"name": n, "address": "127.0.0.1", "port": 1, "console": False} for n in "ab"]
        try:
            self.assertEqual([p.key for p in checks.collect()], ["emergency:a:unread", "emergency:b:unread"])
        finally:
            checks.EMERGENCY_LOGINS = []


if __name__ == "__main__":
    unittest.main()
