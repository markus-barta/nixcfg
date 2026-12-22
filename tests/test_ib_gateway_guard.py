"""OPS-1127: the log guard kills ib-gateway before IBC submits a refused password again.

The real guard process talks to a fake Docker daemon on a Unix socket, in real time.
The fake follows Moby 29.9: `attach` connects to the live output first, then replays
the log, and packs both into stdcopy frames. No broker, no Docker, no credentials.
"""

from __future__ import annotations

import json
import os
import queue
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

GUARD = Path(__file__).resolve().parents[1] / "modules" / "ib-gateway-session" / "guard.py"
REJECTED = "IBC: detected dialog entitled: Unrecognized Username or Password; event=Opened"
# IBC starts Java again and submits the password about seven seconds after a rejection.
RESUBMIT_SEC = 7.0
MEASURED: list[tuple[str, float]] = []


def frame(text: str, source: int = 1) -> bytes:
    data = text.encode()
    return bytes([source, 0, 0, 0]) + len(data).to_bytes(4, "big") + data


class FakeDocker:
    """One container name, its output, and a broker that counts password submissions."""

    def __init__(self, test: unittest.TestCase) -> None:
        directory = tempfile.TemporaryDirectory()
        test.addCleanup(directory.cleanup)
        self.test, self.root = test, Path(directory.name)
        self.socket = str(self.root / "d.sock")
        self.heartbeat = self.root / "alive"
        self.markers = [self.root / "run.json", self.root / "disk" / "halt.json"]
        self.markers[1].parent.mkdir()
        self.lock = threading.RLock()
        self.number = 0
        self.running = False
        self.log: list[bytes] = []
        self.streams: list[queue.Queue] = []
        self.latency = 0.0
        self.kill_failures = 0
        self.halted_at: float | None = None
        self.killed_at: float | None = None
        self.killed = threading.Event()
        self.server: socketserver.ThreadingUnixStreamServer | None = None
        self.guard: subprocess.Popen | None = None
        self.up()
        test.addCleanup(self.down)
        test.addCleanup(self.end_guard)

    # Daemon ----------------------------------------------------------------
    def up(self) -> None:
        fake = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                try:
                    fake.serve(self.rfile.readline().decode(), self)
                except OSError:
                    pass

        class Server(socketserver.ThreadingUnixStreamServer):
            daemon_threads = True
            block_on_close = False

        Path(self.socket).unlink(missing_ok=True)
        self.server = Server(self.socket, Handler)
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def down(self) -> None:
        """The daemon goes away; the container keeps running and logging."""
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            Path(self.socket).unlink(missing_ok=True)
            self.server = None
        self.lose_streams()

    def lose_streams(self) -> None:
        with self.lock:
            for stream in self.streams:
                stream.put(None)
            self.streams.clear()

    def serve(self, request: str, handler: socketserver.StreamRequestHandler) -> None:
        while handler.rfile.readline().strip():
            pass
        method, path, _ = request.split()
        time.sleep(self.latency)
        reply = lambda status, body=b"": handler.wfile.write(  # noqa: E731
            f"HTTP/1.0 {status} X\r\nContent-Type: x\r\n\r\n".encode() + body
        )
        if path.startswith("/containers/json?"):
            self.test.assertEqual(method, "GET")
            with self.lock:
                reply(200, json.dumps([{"Id": f"c{self.number}"}] if self.running else []).encode())
        elif path == f"/containers/c{self.number}/kill":
            if self.kill_failures:
                self.kill_failures -= 1
                reply(500)
            else:
                self.end(killed=True)
                reply(204)
        elif path == f"/containers/c{self.number}/attach?logs=1&stream=1&stdout=1&stderr=1":
            stream: queue.Queue = queue.Queue()
            with self.lock:
                history = list(self.log)
                if self.running:
                    self.streams.append(stream)
                else:
                    stream.put(None)
            handler.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/vnd.docker.raw-stream\r\n\r\n")
            handler.wfile.write(b"".join(history))
            while (data := stream.get()) is not None:
                handler.wfile.write(data)
        else:
            reply(404)

    # Container -------------------------------------------------------------
    def start(self) -> None:
        with self.lock:
            self.end()
            self.number += 1
            self.running, self.log = True, []
            self.killed.clear()

    def end(self, killed: bool = False) -> None:
        with self.lock:
            if killed and self.running:
                self.killed_at = time.monotonic()
                self.killed.set()
            self.running = False
            self.lose_streams()

    def emit(self, *lines: str, source: int = 1) -> None:
        self.output(b"".join(frame(line + "\n", source) for line in lines))

    def output(self, data: bytes) -> None:
        with self.lock:
            self.log.append(data)
            for stream in self.streams:
                stream.put(data)

    def reject(self) -> None:
        self.halted_at = time.monotonic()
        self.emit(REJECTED)

    # Guard -----------------------------------------------------------------
    def start_guard(self) -> None:
        self.guard = subprocess.Popen(
            [sys.executable, str(GUARD)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            env={
                "PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1",
                "IBGSS_DOCKER_SOCKET": self.socket, "IBGSS_GUARD_HEARTBEAT": str(self.heartbeat),
                "IBGSS_GUARD_MARKERS": ":".join(map(str, self.markers)),
            },
        )

    def end_guard(self, how: int = signal.SIGTERM) -> None:
        if self.guard:
            self.guard.send_signal(how)
            self.guard.wait(10)
            self.guard.stdout.close()
            self.guard = None

    def wait(self, condition, seconds: float = 15.0) -> None:
        end = time.monotonic() + seconds
        while not condition():
            self.test.assertLess(time.monotonic(), end, "timed out")
            time.sleep(0.01)

    def attached(self) -> bool:
        return bool(self.streams)

    def assert_killed(self, scenario: str, limit: float = RESUBMIT_SEC) -> None:
        """Killed before IBC could submit again: no submission after the first halt line."""
        self.test.assertTrue(self.killed.wait(30), "never killed")
        delay = self.killed_at - self.halted_at
        MEASURED.append((scenario, delay))
        self.test.assertEqual(int(delay // RESUBMIT_SEC), 0, f"{scenario}: IBC submitted again after {delay:.1f} s")
        self.test.assertLess(delay, limit, scenario)


class GuardTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        for scenario, delay in sorted(MEASURED, key=lambda item: item[1]):
            print(f"halt line to kill: {delay * 1000:7.0f} ms  {scenario}")

    def followed(self) -> FakeDocker:
        docker = FakeDocker(self)
        docker.start_guard()
        docker.start()
        docker.emit("autorestart file not found: full authentication will be required", "IBC: Login attempt: 1")
        docker.wait(docker.attached)
        return docker

    def test_rejection_during_login_and_marker(self) -> None:
        docker = self.followed()
        docker.reject()
        docker.assert_killed("during login")
        docker.wait(lambda: all(path.exists() for path in docker.markers))
        for path in docker.markers:
            marker = json.loads(path.read_text())
            self.assertEqual(marker["reason"], "the login was rejected")
            self.assertLess(abs(marker["at"] - time.time()), 30)

    def test_rejection_in_a_running_session_on_stderr(self) -> None:
        docker = self.followed()
        docker.emit("IBC: Login has completed", *["socat[7] N opening connection"] * 50)
        time.sleep(2.5)  # silence: the guard asks for the container in between
        self.assertFalse(docker.killed.is_set())
        docker.halted_at = time.monotonic()
        docker.emit(REJECTED, source=2)
        docker.assert_killed("running session, after silence")

    def test_every_later_container_is_followed(self) -> None:
        docker = self.followed()
        docker.start()
        time.sleep(0.2)
        docker.end()
        docker.start()
        docker.reject()
        docker.assert_killed("container just recreated")

    def test_line_split_across_frames(self) -> None:
        docker = self.followed()
        docker.halted_at = time.monotonic()
        docker.output(frame("IBC: Unrecognized User") + frame("other stream\n", 2) + frame("name or Password"))
        docker.assert_killed("line split across frames")

    def test_lost_stream_leaves_no_gap(self) -> None:
        docker = self.followed()
        with docker.lock:
            docker.lose_streams()
            docker.reject()
        docker.assert_killed("stream lost, rejection in the gap")

    def test_old_stream_that_never_ends(self) -> None:
        docker = self.followed()
        with docker.lock:
            docker.streams.clear()
        docker.start()
        docker.reject()
        docker.assert_killed("old stream never ends, new container")

    def test_docker_away_for_a_while(self) -> None:
        docker = self.followed()
        docker.down()
        docker.reject()
        time.sleep(1.5)
        docker.up()
        docker.assert_killed("Docker away for 1.5 s")

    def test_guard_killed_and_restarted(self) -> None:
        docker = self.followed()
        docker.end_guard(signal.SIGKILL)
        docker.reject()
        time.sleep(1)  # RestartSec
        docker.start_guard()
        docker.assert_killed("guard killed, restarted after 1 s")

    def test_flood_before_and_after_the_halt_line(self) -> None:
        docker = self.followed()
        noise = b"".join(frame(f"socat[{n}] N opening connection from 127.0.0.1 {'x' * 60}\n") for n in range(100_000))
        docker.halted_at = time.monotonic()
        docker.output(noise + frame(REJECTED + "\n") + noise)
        docker.assert_killed("100,000 lines right before it")

    def test_reconnect_behind_a_long_log(self) -> None:
        docker = FakeDocker(self)
        docker.start()
        docker.emit(*[f"socat[{n}] N opening connection from 127.0.0.1" for n in range(100_000)])
        docker.reject()
        docker.start_guard()
        docker.assert_killed("guard started late, 100,000 lines of history")

    def test_full_disk_does_not_delay_the_kill_and_the_marker_follows(self) -> None:
        docker = self.followed()
        docker.markers[1].parent.rmdir()
        docker.reject()
        docker.assert_killed("disk full")
        docker.wait(docker.markers[0].exists)
        self.assertFalse(docker.markers[1].exists())
        docker.markers[1].parent.mkdir()
        docker.wait(docker.markers[1].exists)

    def test_slow_docker_and_failing_kill(self) -> None:
        docker = self.followed()
        docker.latency, docker.kill_failures = 1.0, 2
        docker.reject()
        docker.assert_killed("every call takes 1 s, two kills fail")

    def test_harmless_output_and_old_logs_kill_nothing(self) -> None:
        docker = FakeDocker(self)
        docker.start()
        docker.emit(REJECTED)
        docker.end()  # a stopped container is no reason to act
        docker.start_guard()
        docker.wait(docker.heartbeat.exists)
        docker.start()
        docker.emit("IBC: Login has completed", "IBC: Re-login is required", ".>\t\ton2fatimeout: exit")
        docker.wait(docker.attached)
        time.sleep(1.5)
        self.assertFalse(docker.killed.is_set())
        self.assertFalse(any(path.exists() for path in docker.markers))

    def test_sign_of_life_only_while_docker_answers(self) -> None:
        docker = self.followed()
        age = lambda: time.time() - docker.heartbeat.stat().st_mtime  # noqa: E731
        time.sleep(3)
        self.assertLess(age(), 2.5)
        docker.down()
        time.sleep(3)
        self.assertGreater(age(), 2.5)
        docker.up()
        docker.wait(lambda: age() < 1)


if __name__ == "__main__":
    unittest.main()
