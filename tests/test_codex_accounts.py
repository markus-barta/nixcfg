"""OPS-1061. Run both entry points with an isolated PATH and no real homes."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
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
        source = SOURCE.read_text()
        self.assertIn("TIMEOUT = 45", source)
        for name in ("codex-accounts", "codex-pick"):
            (self.root / name).write_text(source.replace("TIMEOUT = 45", "TIMEOUT = 2"))

    def invoke(self, command, states, code=0):
        result = subprocess.run(
            ["python3", "-I", *command], cwd=self.root, timeout=10,
            env={"PATH": str(self.root), "HOME": str(self.root), "TZ": "UTC-1",
                 "FIXTURE_STATES": json.dumps(states)},
            capture_output=True, text=True,
        )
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

    def test_status(self):
        states = dict(agentone=False, markus=True, admin="timeout", default="error")
        rows = json.loads(self.invoke(["codex-accounts", "--json"], states).stdout)
        self.assertEqual([row["name"] for row in rows], list(states))
        self.assertIsNone(rows[0]["email"])
        self.assertIsNone(rows[0]["plan"])
        self.assertIs(rows[0]["ordinaryUsageAllowed"], False)
        self.assertIs(rows[0]["hasCredits"], True)
        self.assertEqual(rows[1], {
            "name": "markus", "email": "fixture" + chr(64) + "example.invalid",
            "plan": "plus", "usedPercent": 25, "resetsAt": "2023-11-14 23:13",
            "ordinaryUsageAllowed": True, "hasCredits": False,
        })
        self.assertEqual(rows[2]["error"], "timed out")
        self.assertEqual(rows[3]["error"], "read failed")

    def test_table(self):
        states = dict(agentone=False, markus=True, admin="error", default=True)
        lines = self.invoke(["codex-accounts"], states).stdout.splitlines()
        self.assertEqual([line.split()[0] for line in lines[1:]], list(states))
        self.assertIn("100%", lines[1])
        self.assertIn("2023-11-14 23:13", lines[2])
        self.assertIn("error", lines[3])

    def test_pick(self):
        states = dict(agentone=False, markus=True, admin="timeout")
        self.assertEqual(self.invoke(["codex-pick"], states).stdout, "codex-markus\n")

    def test_home_in_priority_order(self):
        states = dict(agentone=True, markus=True, admin=True)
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
