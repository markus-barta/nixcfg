"""OPS-1061/1062. Run both entry points with an isolated PATH and no real homes."""

from contextlib import suppress
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest


TESTS = Path(__file__).resolve().parent
SOURCE = TESTS.parent / "hosts/mbp2607/files/codex-accounts.py"
READS = ["initialize", "initialized", "account/read", "account/rateLimits/read"]


class CodexAccounts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "python3").symlink_to(sys.executable)
        fake = self.root / "codex"
        fake.write_bytes((TESTS / "fixtures/codex-app-server.py").read_bytes())
        fake.chmod(0o700)
        for name in ("codex-accounts", "codex-pick"):
            (self.root / name).write_bytes(SOURCE.read_bytes())

    def invoke(self, command, states, code=0, interrupt=None, *,
               process_group=False, broken_fd=None, close_fd=None):
        with subprocess.Popen(
            ["python3", "-I", *command], cwd=self.root,
            env={"PATH": str(self.root), "HOME": str(self.root), "TZ": "UTC-1",
                 "FIXTURE_STATES": json.dumps(states)},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            preexec_fn=(lambda: os.close(close_fd)) if close_fd is not None else None,
            start_new_session=True,  # Only this invocation can receive killpg.
        ) as proc:
            try:
                if broken_fd == 1:
                    proc.stdout.close()
                if broken_fd == 2:
                    proc.stderr.close()
                if interrupt is not None:
                    deadline = time.monotonic() + 5
                    while len(list(self.root.glob("pid-*"))) < len(states):
                        self.assertIsNone(proc.poll())
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.01)
                    if process_group:
                        self.assertIsNone(proc.poll())
                        os.killpg(proc.pid, interrupt)
                    else:
                        proc.send_signal(interrupt)
                # Shorter than the real RPC timeout and the fixture's sleep.
                stdout, stderr = proc.communicate(timeout=10)
                for name in states:
                    pid = int((self.root / ("pid-" + name)).read_text())
                    with self.assertRaises(ProcessLookupError, msg=f"{name} child survived"):
                        os.kill(pid, 0)
            except BaseException:
                # Never signal a group by a PID already reaped by communicate.
                if proc.poll() is None:
                    with suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                raise
            result = subprocess.CompletedProcess(command, proc.returncode, stdout or "", stderr or "")
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn("OMIT_ME", result.stdout + result.stderr)
        self.assertNotIn("x" * 41, result.stdout)
        self.assertNotIn("p" * 41, result.stdout)
        if code == 0:
            self.assertEqual(result.stderr, "")
        self.assertEqual({p.name for p in self.root.glob("calls-*")},
                         {"calls-" + name for name in states})
        for name in states:
            self.assertEqual((self.root / ("calls-" + name)).read_text().splitlines(), READS)
        return result

    def test_status_reaps_timeout_and_stubborn_error(self):
        source = SOURCE.read_text()
        self.assertIn("TIMEOUT = 45", source)
        (self.root / "codex-accounts").write_text(source.replace("TIMEOUT = 45", "TIMEOUT = 2"))
        states = dict(agentone=False, markus=True, admin="timeout", default="stubborn")
        rows = json.loads(self.invoke(["codex-accounts", "--json"], states).stdout)
        self.assertEqual([row["name"] for row in rows], list(states))
        self.assertIsNone(rows[0]["email"])
        self.assertIsNone(rows[0]["plan"])
        self.assertIs(rows[0]["ordinaryUsageAllowed"], False)
        self.assertIs(rows[0]["hasCredits"], True)
        self.assertNotIn("secondary", rows[0])
        self.assertEqual(rows[1], {
            "name": "markus", "email": "fixture" + chr(64) + "example.invalid",
            "plan": "plus", "usedPercent": 25, "resetsAt": "2023-11-14 23:13",
            "secondary": {"usedPercent": 100, "resetsAt": "2023-11-15 23:13"},
            "ordinaryUsageAllowed": True, "hasCredits": False,
        })
        self.assertEqual(rows[2]["error"], "timed out")
        self.assertEqual(rows[3]["error"], "read failed")
        self.assertTrue((self.root / "term-default").exists())

    def test_table(self):
        states = dict(agentone=False, markus=True, admin="error", default=True)
        lines = self.invoke(["codex-accounts"], states).stdout.splitlines()
        self.assertEqual([line.split()[0] for line in lines[1:]], list(states))
        self.assertIn("100%", lines[1])
        self.assertIn("2023-11-14 23:13", lines[2])
        self.assertIn("secondary", lines[0])
        self.assertIn("100%", lines[2])
        self.assertIn("2023-11-15 23:13", lines[2])
        self.assertIn("error", lines[3])

    def test_pick_first_reaps_two_pending_reads(self):
        states = dict(agentone=True, markus="timeout", admin="timeout")
        self.assertEqual(self.invoke(["codex-pick"], states).stdout, "codex-agentone\n")

    def test_pick_second_reaps_pending_read(self):
        states = dict(agentone=False, markus=True, admin="timeout")
        self.assertEqual(self.invoke(["codex-pick"], states).stdout, "codex-markus\n")

    def test_sigint_to_parent_reaps_all_children(self):
        states = dict(agentone="timeout", markus="timeout", admin="timeout")
        result = self.invoke(["codex-pick"], states, code=130, interrupt=signal.SIGINT)
        self.assertEqual(result.stdout + result.stderr, "")

    def test_sigint_to_group_kills_stubborn_child(self):
        states = dict(agentone="timeout", markus="stubborn-timeout",
                      admin="timeout", default="timeout")
        result = self.invoke(["codex-accounts"], states, code=130,
                             interrupt=signal.SIGINT, process_group=True)
        self.assertEqual(result.stdout + result.stderr, "")
        self.assertTrue((self.root / "term-markus").exists())

    def test_pick_broken_pipe_reaps_pending_reads(self):
        states = dict(agentone=True, markus="timeout", admin="timeout")
        result = self.invoke(["codex-pick"], states, code=1, broken_fd=1)
        self.assertEqual(result.stderr, "")

    def test_closed_stdout_exits_quietly(self):
        result = self.invoke(["codex-pick"], {}, code=1, close_fd=1)
        self.assertEqual(result.stdout + result.stderr, "")

    def test_closed_stderr_drops_diagnostic(self):
        states = dict(agentone=False, markus=False, admin=False)
        result = self.invoke(["codex-pick"], states, code=1, close_fd=2)
        self.assertEqual(result.stdout + result.stderr, "")

    def test_broken_stderr_drops_diagnostic_after_reaping(self):
        states = dict(agentone=False, markus=False, admin=False)
        result = self.invoke(["codex-pick"], states, code=1, broken_fd=2)
        self.assertEqual(result.stdout, "")

    def test_bad_argument_never_writes_to_stdout(self):
        command = ["codex-accounts", "--bad"]
        result = self.invoke(command, {}, code=2)
        self.assertEqual(result.stdout, "")
        self.assertIn("usage:", result.stderr)
        self.assertIn("--bad", result.stderr)
        for failure in ({"close_fd": 2}, {"broken_fd": 2}):
            with self.subTest(failure=failure):
                result = self.invoke(command, {}, code=2, **failure)
                self.assertEqual(result.stdout + result.stderr, "")

    def test_help_requires_writable_stdout(self):
        command = ["codex-pick", "--help"]
        self.assertIn("--home", self.invoke(command, {}).stdout)
        for failure in ({"close_fd": 1}, {"broken_fd": 1}):
            with self.subTest(failure=failure):
                result = self.invoke(command, {}, code=1, **failure)
                self.assertEqual(result.stdout + result.stderr, "")

    def test_status_broken_pipe_reaps_all_children(self):
        states = dict(agentone=False, markus=True, admin=False, default=True)
        result = self.invoke(["codex-accounts", "--json"], states, code=1, broken_fd=1)
        self.assertEqual(result.stderr, "")

    def test_sigint_during_import(self):
        # Deliver a real signal at import time without racing a sleep.
        (self.root / "codex-pick").write_text(
            "import signal, sys\n"
            "def interrupt(event, args):\n"
            "    if event == 'import' and args[0] == 'asyncio':\n"
            "        signal.raise_signal(signal.SIGINT)\n"
            "sys.addaudithook(interrupt)\n" + SOURCE.read_text()
        )
        result = self.invoke(["codex-pick"], {}, code=130)
        self.assertEqual(result.stdout + result.stderr, "")

    def test_sigint_in_import_finalizer(self):
        # CPython reports exceptions escaping __del__ as unraisable, even SystemExit.
        (self.root / "codex-pick").write_text(
            "import signal, sys\n"
            "class Interrupt:\n"
            "    def __del__(self):\n"
            "        signal.raise_signal(signal.SIGINT)\n"
            "def on_import(event, args):\n"
            "    if event == 'import' and args[0] == 'asyncio':\n"
            "        Interrupt()\n"
            "sys.addaudithook(on_import)\n" + SOURCE.read_text()
        )
        result = self.invoke(["codex-pick", "--help"], {}, code=130)
        self.assertEqual(result.stdout + result.stderr, "")

    def test_sigint_immediately_after_loop_close(self):
        (self.root / "codex-pick").write_text(
            "import asyncio, signal\n"
            "original_close = asyncio.SelectorEventLoop.close\n"
            "def close(loop):\n"
            "    original_close(loop)\n"
            "    signal.raise_signal(signal.SIGINT)\n"
            "asyncio.SelectorEventLoop.close = close\n" + SOURCE.read_text()
        )
        states = dict(agentone=True, markus="timeout", admin="timeout")
        result = self.invoke(["codex-pick"], states, code=130)
        self.assertEqual(result.stdout + result.stderr, "")

    def test_sigterm_reaps_all_children(self):
        states = dict(agentone="timeout", markus="timeout", admin="timeout", default="timeout")
        result = self.invoke(["codex-accounts"], states, code=143, interrupt=signal.SIGTERM)
        self.assertEqual(result.stdout + result.stderr, "")

    def test_sighup_reaps_all_children(self):
        states = dict(agentone="timeout", markus="timeout", admin="timeout")
        result = self.invoke(["codex-pick"], states, code=129, interrupt=signal.SIGHUP)
        self.assertEqual(result.stdout + result.stderr, "")

    def test_home_in_priority_order(self):
        states = dict(agentone="slow-allowed", markus=True, admin=True)
        result = self.invoke(["codex-pick", "--home"], states)
        self.assertEqual(result.stdout, f"{self.root}/.local/share/inspr/codex/agentone\n")

    def test_skip_error_and_exhaustion(self):
        states = dict(agentone="error", markus=False, admin=True)
        self.assertEqual(self.invoke(["codex-pick"], states).stdout, "codex-admin\n")

    def test_no_credit_or_truthy_fallback(self):
        states = dict(agentone=False, markus=1, admin="true")
        result = self.invoke(["codex-pick"], states, code=1)
        self.assertEqual(result.stdout, "")
        self.assertIn("ordinary usage", result.stderr)


if __name__ == "__main__":
    unittest.main()
