"""Offline Git fixtures and workflow contracts for the JoeDesk pin exception."""

from contextlib import chdir
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("joedesk_pin", ROOT / "scripts/joedesk-pin.py")
pin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pin)


class PinDiff(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / "tests/.tmp"
        scratch.mkdir(exist_ok=True)
        author, email = subprocess.check_output(
            ["git", "log", "-1", "--format=%an%n%ae"], cwd=ROOT, text=True
        ).splitlines()
        self.git_env = dict(os.environ, GIT_AUTHOR_NAME=author, GIT_COMMITTER_NAME=author,
                            GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_EMAIL=email)
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory(dir=scratch))))
        self.git("init", "-q")
        self.base = self.revision("a")
        self.head = self.revision("b")

    def git(self, *args):
        return subprocess.check_output(["git", *args], env=self.git_env, text=True).strip()

    def snapshot(self):
        self.git("add", "-A")
        return self.git("commit-tree", self.git("write-tree"), "-m", "fixture",
                        *(["-p", self.base] if hasattr(self, "base") else []))

    def revision(self, char):
        rev = char * 40
        for path in ("hosts/csb0/docker/joe-board/README.md", "hosts/csb0/docs/RUNBOOK.md",
                     "hosts/csb0/joedesk-release.json", "scripts/rehearse-joedesk.mjs",
                     "tests/T100-joedesk-release.py"):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(rev)
        Path("flake.nix").write_text(f'url = "github:markus-barta/joedesk/{rev}";\n')
        board = {"original": {"rev": rev},
                 "locked": {"rev": rev, "narHash": char, "lastModified": ord(char)}}
        Path("flake.lock").write_text(json.dumps({"nodes": {"joedesk": board}}))
        return self.snapshot()

    def check(self, head, merge=None):
        return pin.classify("pull_request", self.base, head, head if merge is None else merge)

    def test_exact_pin_pr_only(self):
        self.assertTrue(self.check(self.head))
        for event in ("push", "schedule", "workflow_dispatch", "merge_group", "pull_request_target", ""):
            self.assertFalse(pin.classify(event, self.base, self.head, self.head))
        for bad in ("", "0" * 40, "f" * 40, "--stat"):
            self.assertFalse(pin.classify("pull_request", bad, self.head, self.head))
            self.assertFalse(self.check(bad))
            self.assertFalse(self.check(self.head, bad))
        self.assertFalse(self.check(self.base))

    def test_extra_file_in_either_diff(self):
        Path("extra\nfile").write_text("extra")
        mixed = self.snapshot()
        self.assertFalse(self.check(mixed, self.head))
        self.assertFalse(self.check(self.head, mixed))

    def test_missing_renamed_deleted_or_executable_file(self):
        path = Path("scripts/rehearse-joedesk.mjs")
        path.write_text("a" * 40)
        self.assertFalse(self.check(self.snapshot()))
        path.write_text("b" * 40)
        path.chmod(0o755)
        self.assertFalse(self.check(self.snapshot()))
        path.chmod(0o644)
        renamed = path.rename("scripts/renamed.mjs")
        self.assertFalse(self.check(self.snapshot()))
        renamed.unlink()
        self.assertFalse(self.check(self.snapshot()))

    def test_shared_flake_edits(self):
        lock = Path("flake.lock")
        original = lock.read_text()
        mixed = json.loads(original)
        mixed["nodes"]["nixpkgs"] = {}
        for data in (json.dumps(mixed), "invalid", "{}"):
            lock.write_text(data)
            self.assertFalse(self.check(self.snapshot()))
        lock.write_text(original)
        with Path("flake.nix").open("a") as source:
            source.write("other = true;\n")
        self.assertFalse(self.check(self.snapshot()))


class Workflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.jobs = json.loads(subprocess.check_output([
            "ruby", "-rjson", "-rpsych", "-e", "puts JSON.generate(Psych.load_file(ARGV[0]))",
            str(ROOT / ".github/workflows/check.yml"),
        ]))["jobs"]

    def test_scope_and_contract_ownership(self):
        fleet = [name for name in self.jobs if name.startswith(("pharos-contracts-", "pharos-hausnetz-"))]
        self.assertEqual(len(fleet), 10)
        for name in fleet + ["janus-flow-mounts", "farbspiel-v3-vm", "aeon-pin-gate"]:
            job = self.jobs[name]
            self.assertEqual(job["needs"], ["changes"])
            self.assertEqual(job["if"], "${{ !cancelled() && needs.changes.outputs.joedesk_only != 'true' }}")
        check = self.jobs["check"]
        self.assertEqual(check["needs"], ["changes"])
        self.assertEqual(check["strategy"]["matrix"]["host"],
                         """${{ fromJSON(needs.changes.outputs.joedesk_only == 'true' && '["csb0"]' || '["hsb0","hsb1","hsb8","hsb9","csb0","csb1"]') }}""")
        self.assertEqual(self.jobs["eval-gate"]["needs"], ["check"])
        contracts = self.jobs["joedesk-contracts"]
        self.assertNotIn("if", contracts)
        commands = "\n".join(step.get("run", "") for step in contracts["steps"])
        for test in ("T100-joedesk-release.py", "T100-joe-results-producer.sh",
                     "T101-joedesk-operations.mjs", "T102-joedesk-host-gate.mjs",
                     "T76-joe-slash-routing.py", "test-joe-results-contracts-pin.py", "cpu.test.mjs"):
            self.assertEqual(commands.count(test), 1, test)

    def gate(self, job, **values):
        script = self.jobs[job]["steps"][0]["run"]
        return subprocess.run(["bash", "-e", "-c", script], env=values, capture_output=True).returncode == 0

    def test_only_deliberate_fleet_skips_pass(self):
        results = ["skipped"] * 10 + ["success"] * 2
        for key in ("CHANGES_RESULT", "JOEDESK_RESULT"):
            for status in ("success", "failure", "skipped", "cancelled"):
                values = dict(JOEDESK_ONLY="true", CHANGES_RESULT="success", JOEDESK_RESULT="success",
                              CONTRACT_RESULTS=" ".join(results))
                values[key] = status
                self.assertEqual(self.gate("pharos-rollout", **values), status == "success")
        for status in ("success", "failure", "skipped", "cancelled"):
            results[0] = status
            self.assertEqual(self.gate("pharos-rollout", JOEDESK_ONLY="true", CHANGES_RESULT="success",
                                       JOEDESK_RESULT="success", CONTRACT_RESULTS=" ".join(results)),
                             status == "skipped")
        for event in ("pull_request", "push"):
            for pin_only in ("true", "false", ""):
                for status in ("success", "failure", "skipped", "cancelled"):
                    self.assertEqual(self.gate("farbspiel-v3-vm-gate", EVENT_NAME=event, JOEDESK_ONLY=pin_only,
                                               CHANGES_RESULT="success", VM_RESULT=status),
                                     status == "success" or (status == "skipped" and pin_only == "true"
                                                             and event == "pull_request"))
