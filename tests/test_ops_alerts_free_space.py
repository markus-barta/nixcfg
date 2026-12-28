"""OPS-284: a disk gets full, from the server's answer to the message csb0 sends.

What the server answers is tested in test_free_space.py. Stand-ins here: systemd's socket and Telegram.
"""

from __future__ import annotations

import contextlib
import errno
import importlib.util
import json
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GIB = 1 << 30


def load_checks():
    source = (REPO / "hosts/csb0/ops-alerts-checks.py").read_text()
    for name in ("TARGETS", "PEERS", "SMARTHOME_LINKS", "EMERGENCY_LOGINS", "DISK_HOSTS", "SPACE_HOSTS"):
        source = source.replace(f"@{name}_JSON@", json.dumps([]))
    sys.path.insert(0, str(REPO / "modules/shared/fleet-alerts"))
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "checks.py"
        path.write_text(source)
        spec = importlib.util.spec_from_file_location("space_checks", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    module.TIMEOUT = 5
    return module


checks = load_checks()
CONNECT = checks.socket.create_connection


class Alerts(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.answer = b""
        self.drop = 0.0  # seconds between two bytes

        class Handler(socketserver.BaseRequestHandler):
            def handle(handler):  # noqa: N805
                if not self.drop:
                    return handler.request.sendall(self.answer)
                with contextlib.suppress(OSError):  # the poller has hung up
                    for byte in self.answer:
                        handler.request.sendall(bytes([byte]))
                        time.sleep(self.drop)

        server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self.host = {
            "name": "hsb1",
            "address": "127.0.0.1",
            "port": server.server_address[1],
            "floors": {"zroot": 15, "tm": 3},
        }
        checks.SPACE_HOSTS = [self.host]
        checks.STATE_PATH = f"{temporary.name}/state.json"
        self.sent: list[str] = []

    def free(self, **percent: float) -> None:
        """What the server answers: per disk of 200 GiB the free part in percent."""
        disks = {"zroot": 60, "tm": 25, **percent}
        self.answer = b"".join(
            f"{name}\t{int(value * 2 * GIB)}\t{200 * GIB}\n".encode() for name, value in disks.items() if value is not None
        ) + b"ok\n"

    def poll(self, runs: int = 1) -> list[str]:
        """Runs of ops-alerts on csb0; returns what they sent to Telegram."""
        before = len(self.sent)
        for _ in range(runs):
            checks.engine.run_cycle(
                checks.STATE_PATH, time.time(), checks.collect, checks.render, lambda text, _: self.sent.append(text) or True
            )
        return self.sent[before:]

    def one(self, sent: list[str]) -> str:
        self.assertEqual(len(sent), 1, sent)
        return sent[0]

    def test_one_message_when_a_disk_gets_full_and_one_when_it_has_room_again(self):
        self.free()
        self.assertEqual(self.poll(3), [])
        self.free(zroot=14.9)
        text = self.one(self.poll(5))
        self.assertIn("hsb1: zroot is getting full, 14 % free (29 of 200 GiB, limit 15 %).", text)
        self.free(zroot=8)
        self.assertEqual(self.poll(3), [])
        self.free(zroot=40)
        text = self.one(self.poll(3))
        self.assertIn("Cleared", text)
        self.assertIn("zroot", text)

    def test_the_limit_itself_is_enough(self):
        self.free(zroot=15, tm=3)
        self.assertEqual(self.poll(3), [])

    def test_each_disk_has_its_own_limit(self):
        self.free(tm=3.5)
        self.assertEqual(self.poll(3), [])
        self.free(tm=2.5)
        self.assertIn("hsb1: tm is getting full, 2 % free (5 of 200 GiB, limit 3 %).", self.one(self.poll(3)))

    def test_a_disk_nobody_named_has_the_usual_limit(self):
        self.free(**{"/boot": 14})
        self.assertIn("hsb1: /boot is getting full, 14 % free", self.one(self.poll(3)))

    def test_a_small_disk_in_mib(self):
        self.free()
        self.answer = self.answer[:-3] + f"/boot\t{50 << 20}\t{500 << 20}\nok\n".encode()
        self.assertIn("/boot is getting full, 10 % free (50 of 500 MiB, limit 15 %).", self.one(self.poll(3)))

    def test_no_message_every_hour_at_the_limit(self):
        self.free(zroot=14.9)
        self.assertEqual(len(self.poll(2)), 1)
        for percent in (15.1, 14.9, 15.9, 14.8):
            self.free(zroot=percent)
            self.assertEqual(self.poll(2), [], percent)
        self.free(zroot=16)
        self.assertIn("Cleared", self.one(self.poll(2)))
        # Seen once and not yet reported: the limit counts, not the margin.
        self.free(zroot=14.9)
        self.assertEqual(self.poll(1), [])
        self.free(zroot=15.5)
        self.assertEqual(self.poll(3), [])
        # The Time Machine budgets on hsb1 leave 4.6 %: back there, the alarm ends.
        self.free(tm=2)
        self.assertEqual(len(self.poll(2)), 1)
        self.free(tm=4.6)
        self.assertIn("Cleared", self.one(self.poll(2)))

    def test_a_missing_disk_is_reported_and_is_not_emptied(self):
        self.free(tm=2)
        self.poll(2)
        self.free(tm=None)
        text = self.one(self.poll(3))
        self.assertIn("hsb1: tm is not there", text)
        self.assertNotIn("Cleared", text)
        self.free(tm=2)
        text = self.one(self.poll(3))
        self.assertIn("Cleared", text)
        self.assertNotIn("getting full", text)
        self.free()
        self.assertIn("tm is getting full", self.one(self.poll(3)))

    def test_a_full_disk_nobody_named_that_goes_away_is_not_emptied(self):
        self.free(zroot=60, tm=25, usb=5)
        self.assertIn("usb is getting full", self.one(self.poll(2)))
        self.free(zroot=60, tm=25)
        self.assertIn("usb is not there", self.one(self.poll(3)))
        self.free(zroot=60, tm=25, usb=60)
        self.assertIn("Cleared", self.one(self.poll(2)))

    def test_no_answer_is_no_recovery(self):
        self.free(zroot=5)
        self.poll(2)
        self.answer = b""
        text = self.one(self.poll(3))
        self.assertIn("hsb1: free space not readable", text)
        self.assertNotIn("Cleared", text)
        self.free(zroot=5)
        text = self.one(self.poll(3))
        self.assertIn("Cleared", text)
        self.assertNotIn("getting full", text)

    def test_the_host_is_down(self):
        self.host["port"] = 1
        self.assertIn("hsb1: free space not readable (ConnectionRefusedError)", self.one(self.poll(3)))

    def test_a_strange_answer_is_not_healthy(self):
        good = f"zroot\t{GIB}\t{GIB}\ntm\t{GIB}\t{GIB}\n".encode()
        self.answer = good + b"ok\n"
        self.assertEqual(checks.collect(), [])
        for answer in (b"", b"\n", good, good + b"x\nok\n", good + b"x\t1\nok\n", good + b"x\ta\t1\nok\n",
                       good + b"x\t2\t1\nok\n", good + b"x\t-1\t1\nok\n", good + b"x\t0\t0\nok\n", b"\xff\nok\n"):
            self.answer = answer
            self.assertEqual([p.key for p in checks.collect()], ["space:hsb1:unread"], answer)

    def test_one_reading_and_then_no_answer_is_not_a_full_disk(self):
        good = {"zroot": 60, "tm": 25}
        for name, first, second in (
            ("full, then no answer", {**good, "zroot": 5}, None),
            ("full, then gone", {**good, "zroot": 5}, {**good, "zroot": None}),
            ("gone, then no answer", {**good, "zroot": None}, None),
        ):
            with self.subTest(name):
                self.free(**first)
                self.assertEqual(self.poll(), [])
                self.free(**second) if second else setattr(self, "answer", b"")
                self.assertEqual(self.poll(), [])
                self.free()
                self.assertEqual(self.poll(2), [])

    def test_slow_drops_do_not_use_up_the_time_of_a_run(self):
        self.free()
        self.drop = 0.1
        checks.TIMEOUT = 0.5
        self.addCleanup(setattr, checks, "TIMEOUT", 5)
        start = time.monotonic()
        self.assertEqual([p.key for p in checks.collect()], ["space:hsb1:unread"])
        self.assertLess(time.monotonic() - start, 1.5)

    def connecting(self, error: OSError | None) -> None:
        """What the next connections end with; None: they work."""

        def fail(*_, **__):
            raise error

        checks.socket.create_connection = fail if error else CONNECT
        self.addCleanup(setattr, checks.socket, "create_connection", CONNECT)

    def test_a_sleeping_mac_is_no_problem_and_no_recovery(self):
        self.host["sleeps"] = True
        asleep = (
            TimeoutError("timed out"),
            OSError(errno.EHOSTUNREACH, "No route to host"),
            OSError(errno.ENETUNREACH, "Network is unreachable"),
        )

        def sleep():
            for error in asleep:
                self.connecting(error)
                self.assertEqual(self.poll(3), [], error)
            self.connecting(None)

        sleep()
        self.free(zroot=5)
        self.assertIn("zroot is getting full", self.one(self.poll(2)))
        sleep()
        self.free()
        self.assertIn("Cleared", self.one(self.poll(2)))
        # Awake, but the service is not there. That it sleeps then is no recovery either.
        self.connecting(ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"))
        self.assertIn("free space not readable (ConnectionRefusedError)", self.one(self.poll(3)))
        sleep()
        self.assertIn("Cleared", self.one(self.poll(2)))

    def test_a_mac_that_is_awake_for_one_run_at_a_time(self):
        self.host["sleeps"] = True
        gone = TimeoutError("timed out")
        for name, answer, message in (
            ("full", {"zroot": 5, "tm": 25}, "zroot is getting full"),
            ("a disk is not there", {"zroot": None, "tm": 25}, None),
            ("no answer", None, None),
        ):
            with self.subTest(name):
                self.free(**answer) if answer else setattr(self, "answer", b"")
                self.assertEqual(self.poll(), [])
                self.connecting(gone)
                sent = self.poll(2)
                self.assertIn(message, self.one(sent)) if message else self.assertEqual(sent, [])
                self.connecting(None)
                self.free()
                sent = self.poll(2)
                self.assertIn("Cleared", self.one(sent)) if message else self.assertEqual(sent, [])

    def test_an_awake_mac_that_does_not_answer_is_a_problem(self):
        self.host["sleeps"] = True
        checks.TIMEOUT = 0.3
        self.addCleanup(setattr, checks, "TIMEOUT", 5)
        self.free()
        for answer, drop, error in ((b"", 0, "ValueError"), (b"zroot\t1", 0, "ValueError"), (self.answer, 0.1, "TimeoutError")):
            with self.subTest(error, drop=drop):
                self.answer, self.drop = answer, drop
                self.assertIn(f"free space not readable ({error})", self.one(self.poll(3)))
                self.free()
                self.drop = 0
                self.assertIn("Cleared", self.one(self.poll(2)))
        self.connecting(PermissionError(errno.EACCES, "Permission denied"))
        self.assertIn("free space not readable (PermissionError)", self.one(self.poll(2)))

    def test_a_server_does_not_sleep(self):
        self.connecting(TimeoutError("timed out"))
        self.assertIn("free space not readable (TimeoutError)", self.one(self.poll(2)))

    def test_wiring(self):
        """What the built poller asks: every server, at its address, on the module's port, for every disk."""
        built = json.loads(
            subprocess.check_output(
                [
                    "nix-instantiate", "--eval", "--strict", "--json", "--expr",
                    """
(import ./hosts/csb0/ops-alerts.nix {
  # The rendered script itself in place of its store path.
  pkgs = { python3.withPackages = _: ""; writeText = _: text: text; runCommand = _: _: text: text; };
  lib = {
    optionals = yes: list: if yes then list else [ ];
    assertMsg = yes: _: yes;
    hasInfix = part: text: builtins.length (builtins.split part text) > 1;
  };
  config = {
    nixcfg.emergencyLogin.enable = true;
    age.secrets = { csb0-ops-alerts-env.path = ""; mqtt-csb0.path = ""; };
  };
}).systemd.services.ops-alerts.serviceConfig.ExecStart
""",
                ],
                cwd=REPO,
                text=True,
            )
        )
        hosts = json.loads(re.search(r'^SPACE_HOSTS = json\.loads\(r"""(.*)"""\)$', built, re.M)[1])
        self.assertIn("def check_free_space", built)
        port = int(re.search(r"^  port = (\d+);", (REPO / "modules/shared/free-space.nix").read_text(), re.M)[1])
        self.assertEqual({host["port"] for host in hosts}, {port})
        self.assertIn("./shared/free-space.nix", (REPO / "modules/common.nix").read_text())
        having = {
            path.parent.name: address[1]
            for path in (REPO / "hosts").glob("*/configuration.nix")
            if (address := re.search(r'tailnetAddress = "([\d.]+)";', path.read_text()))
        }
        macs = {"mbp2606": "100.64.0.13", "mbp2607": "100.64.0.14"}
        self.assertEqual({host["name"]: host["address"] for host in hosts}, {**having, **macs})
        self.assertEqual({host["name"] for host in hosts if host.get("sleeps")}, set(macs))
        usual = {"zroot": 15, "/boot": 15}
        self.assertEqual(
            {host["name"]: host["floors"] for host in hosts},
            {
                "hsb0": usual,
                "hsb1": {**usual, "media": 5, "tm": 3},
                "hsb8": usual,
                "hsb9": {"/": 15},
                "csb0": usual,
                "csb1": usual,
                "mbp2606": {"Data": 5},
                "mbp2607": {"Data": 5},
            },
        )


if __name__ == "__main__":
    unittest.main()
