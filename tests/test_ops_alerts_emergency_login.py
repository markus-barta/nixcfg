"""Unit tests for the OPS-1090 emergency login check in csb0's alert poller.

A real TCP server stands in for the host, because the check's job is to read one
line from a socket. Each case below decides whether somebody gets paged.
"""

from __future__ import annotations

import importlib.util
import json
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


def load_checks():
    source = (REPO / "hosts/csb0/ops-alerts-checks.py").read_text()
    for name in ("TARGETS", "PEERS", "SMARTHOME_LINKS", "EMERGENCY_LOGINS"):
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
        self.texts = [problem.text for problem in found]
        return [problem.key for problem in found]

    @staticmethod
    def line(login: float, console: float = 0, copy: float = 1) -> bytes:
        now = time.time()
        return " ".join(str(int(now - age) if age else 0) for age in (login, console, copy)).encode() + b"\n"

    def test_healthy_host_is_quiet(self):
        self.assertEqual(self.ask(self.line(3 * HOUR)), [])
        self.assertEqual(self.ask(self.line(3 * HOUR, 99 * DAY), console=True), [])

    def test_missed_run_is_reported_the_same_morning(self):
        # 09:00 yesterday is the last stamp. At 10:59 today that is 25 h 59 min, at 11:01 26 h 1 min.
        self.assertEqual(self.ask(self.line(26 * HOUR - 60)), [])
        self.assertEqual(self.ask(self.line(26 * HOUR + 60)), ["emergency:h:login"])

    def test_never_passed(self):
        self.assertEqual(self.ask(self.line(0)), ["emergency:h:login"])
        self.assertIn("has never passed", self.texts[0])

    def test_console_test_only_where_there_is_a_console(self):
        self.assertEqual(self.ask(self.line(HOUR, 101 * DAY)), [])
        self.assertEqual(self.ask(self.line(HOUR, 101 * DAY), console=True), ["emergency:h:console"])
        self.assertEqual(self.ask(self.line(HOUR, 0), console=True), ["emergency:h:console"])

    def test_copy_in_1password_not_confirmed(self):
        self.assertEqual(self.ask(self.line(HOUR, 0, 0)), ["emergency:h:copy"])

    def test_answer_in_two_packets(self):
        whole = self.line(HOUR)
        self.assertEqual(self.ask(whole[:7], whole[7:]), [])

    def test_anything_unreadable_is_a_problem(self):
        for answer in ((b"",), (b"\n",), (b"12 13\n",), (b"a b c\n",), (b"9" * 200,)):
            self.assertEqual(self.ask(*answer), ["emergency:h:unread"], answer)
        host = {"name": "h", "address": "127.0.0.1", "port": 1, "console": False}
        self.assertEqual([p.key for p in checks.check_emergency_login(host)], ["emergency:h:unread"])

    def test_the_cycle_includes_every_host(self):
        checks.EMERGENCY_LOGINS = [{"name": n, "address": "127.0.0.1", "port": 1, "console": False} for n in "ab"]
        try:
            self.assertEqual([p.key for p in checks.collect()], ["emergency:a:unread", "emergency:b:unread"])
        finally:
            checks.EMERGENCY_LOGINS = []


if __name__ == "__main__":
    unittest.main()
