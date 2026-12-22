"""OPS-1137: grok-gate sends the brief and a clean export, or nothing. Uses a fake grok; no network."""
import base64
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

SPEC = importlib.util.spec_from_file_location("grok_gate", Path(__file__).resolve().parents[1] / "scripts/grok-gate.py")
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)
MAC = sys.platform == "darwin"
EMPTY = ('{"grokVersion":"9","projectInstructions":[],"hooks":[],"plugins":[],"mcpServers":[],"lspServers":[],'
         '"permissions":{"sources":[]},"skills":[],"agents":[{"name":"plan","source":{"type":"builtin"}}]}')
ANSWER = '{"text":"%s","subtype":"success","stopReason":"end_turn","modelUsage":{"grok-4.7-build":{}}}'
# Everything the review call can see: arguments, environment, prompt, working folder, homes, and the real files.
REPORT = r'''echo "ARGS $*"; env; cat "$GROK_HOME/../../brief.txt"; echo "== work"; find . -type f | sort; find . -type f -exec cat {} +
echo "== homes"; find "$HOME/.." -type f; cat "$HOME/.claude/CLAUDE.md" "$GROK_HOME/AGENTS.md" REAL_HOME/.claude/CLAUDE.md REAL_HOME/.grok/AGENTS.md; ls REAL_HOME'''


class GrokGate(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="t149.", dir="/tmp")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home, self.repo = self.root / "home", self.root / "repo"
        for path, text in {".grok/AGENTS.md": "MARKER-GROK", ".claude/CLAUDE.md": "MARKER-CLAUDE", ".grok/auth.json": "MARKER-TOKEN"}.items():
            self.write(self.home / path, text)
        self.brief, self.out = self.root / "brief.md", self.root / "out.txt"
        self.brief.write_text("BRIEF-TEXT: review it\n")
        self.out.write_text("VERDICT: ok (old answer)\n")
        self.grok = self.home / ".npm-global/bin/grok"
        self.fake()
        # Linux CI has no sandbox-exec: a stand-in that hides files from the self-check and runs grok unconfined.
        self.stub = self.root / "sandbox"
        self.script(self.stub, 'while [ "$1" != -p ]; do shift; done; shift 2; [ "$1" = /bin/cat ] && exit 1; exec "$@"')
        # The caller's own choice of a program or a sign-in file must change nothing.
        environment = {"HOME": str(self.home), "XAI_API_KEY": "MARKER-KEY", "GROK_GATE_BIN": "/bin/echo", "GROK_AUTH_PATH": str(self.brief)}
        for change in (patch.dict(os.environ, environment), patch.object(gate, "LOCK", self.root / "lock"),
                       patch.object(gate, "SANDBOX", gate.SANDBOX if MAC else str(self.stub))):
            change.start()
            self.addCleanup(change.stop)

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n")

    def script(self, path, body):
        self.write(path, "#!/bin/sh\n" + body)
        path.chmod(0o755)

    def fake(self, inspect=EMPTY, review=None):
        review = review or f"text=$({{ {REPORT}; }} 2>&1 | base64 | tr -d '\\n'); printf '{ANSWER}' \"$text\""
        self.script(self.grok, f"if [ \"$1\" = inspect ]; then printf '%s' '{inspect}'; exit; fi\n"
                    + review.replace("REAL_HOME", str(self.home)))

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "core.hooksPath=/dev/null", *args], check=True, capture_output=True, text=True).stdout.strip()

    def make_repo(self):
        for path in ("AGENTS.md", "sub/Claude.md", "sub/CLAUDE.local.md", ".claude/skills/x/SKILL.md", ".cursorrules", ".mcp.json"):
            self.write(self.repo / path, "MARKER-PROJECT one")
        self.write(self.repo / ".gitattributes", "secret-note.txt export-ignore\napp.py -diff")
        self.write(self.repo / "secret-note.txt", "NOTE")
        self.write(self.repo / "app.py", "old = 1")
        self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-qm", "MARKER-HISTORY")
        self.write(self.repo / "AGENTS.md", "MARKER-PROJECT two")
        self.write(self.repo / "app.py", "new = 2")
        self.git("commit", "-qam", "MARKER-HISTORY")

    def run_gate(self, *args, lock="dropped"):
        with patch.object(sys, "argv", ["grok-gate", str(self.brief), str(self.out), *map(str, args)]), redirect_stderr(io.StringIO()):
            try:
                code = gate.main()
            except SystemExit as stop:
                code = stop.code
        self.assertEqual(gate.LOCK.exists(), lock == "kept", "lock left behind or removed")
        head, _, text = self.out.read_text().partition("\n")
        return code, head, text

    def report(self, *args):
        code, head, text = self.run_gate(*args)
        self.assertEqual(code, 0, head + text)
        return head, base64.b64decode(text).decode()

    def test_only_brief_and_clean_export_reach_grok(self):
        self.make_repo()
        head, seen = self.report("--cwd", self.repo)
        self.assertNotIn("MARKER", seen if MAC else seen.split("== homes")[0])
        self.assertNotIn(str(self.home) + "\n", seen)
        for text in ("BRIEF-TEXT", "+new = 2", "-old = 1", "./code/app.py", "./code/secret-note.txt", "./change/GROK-GATE.diff", "--permission-mode plan", "--no-memory",
                     "--tools read_file,grep,list_dir", "--model grok-4.7", "--reasoning-effort xhigh", "GROK_CLAUDE_AGENTS_ENABLED=false"):
            self.assertIn(text, seen)
        self.assertNotIn("/.git/", seen.split("== work")[1])
        for text in ("grok-gate: model grok-4.7, effort xhigh, plan mode", "answered by: grok-4.7-build", "AGENTS.md", "sub/Claude.md",
                     "sub/CLAUDE.local.md", ".claude/skills/x/SKILL.md", ".cursorrules", ".mcp.json"):
            self.assertIn(text, head)
        self.assertNotIn("WARNING", head)

    def commit(self, message="more"):
        self.git("add", "-A")
        self.git("commit", "-qm", message)

    def test_instruction_sources_of_nixcfg_are_left_out_and_named(self):
        self.make_repo()
        for name in ("agent-kernel-private.md", "personal-agreements.md"):
            self.write(self.repo / "modules/uzumaki" / name, "MARKER-SOURCE")
        self.commit()
        head, seen = self.report("--cwd", self.repo)
        self.assertNotIn("MARKER-SOURCE", seen)
        for name in ("modules/uzumaki/agent-kernel-private.md", "modules/uzumaki/personal-agreements.md"):
            self.assertIn(name, head.split("left out: ")[1])

    def test_the_diff_is_never_written_through_a_tracked_link(self):
        self.make_repo()
        victim = self.home / ".grok/auth.json"
        for name in ("GROK-GATE.diff", "change"):
            (self.repo / name).symlink_to(victim if name != "change" else victim.parent)
        self.commit()
        code, _, text = self.run_gate("--cwd", self.repo)
        self.assertEqual(victim.read_text(), "MARKER-TOKEN\n")
        self.assertFalse((victim.parent / "GROK-GATE.diff").exists())
        self.assertEqual((code, "leads out of the export" in text), (3, True), text)

    def test_links_inside_the_export_are_fine(self):
        self.make_repo()
        (self.repo / "alias.py").symlink_to("app.py")
        (self.repo / "rules").symlink_to("AGENTS.md")  # its target is left out
        (self.repo / "self").symlink_to(".")
        self.commit()
        self.assertIn("alias.py", self.report("--cwd", self.repo)[1])
        (self.repo / "up").symlink_to("sub/../../outside")
        self.commit()
        self.assertEqual(self.run_gate("--cwd", self.repo)[0], 3)

    def test_git_settings_add_nothing(self):
        self.make_repo()
        private = self.root / "private"
        for text in ("one", "two"):
            self.write(private / "rules.md", f"MARKER-SUBMODULE {text}")
            for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", text]):
                subprocess.run(["git", "-C", str(private), "-c", "core.hooksPath=/dev/null", *args], check=True, capture_output=True)
            if text == "one":
                self.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(private), "doctrine")
            else:
                self.git("-C", "doctrine", "-c", "protocol.file.allow=always", "pull", "-q")
            self.commit()
        self.script(self.root / "external", "echo MARKER-EXTERNAL")
        self.write(self.home / ".gitconfig", "[diff]\n submodule = diff")
        for key, value in {"diff.submodule": "diff", "diff.external": str(self.root / "external")}.items():
            self.git("config", key, value)
        with patch.dict(os.environ, {"GIT_EXTERNAL_DIFF": str(self.root / "external")}):
            _, seen = self.report("--cwd", self.repo)
        self.assertIn("+Subproject commit", seen)
        self.assertNotIn("MARKER", seen.split("== homes")[0])

    def test_refuses_a_failed_inspection_with_valid_output(self):
        self.script(self.grok, f"if [ \"$1\" = inspect ]; then printf '%s' '{EMPTY}'; exit 1; fi\nprintf '{ANSWER % 'x'}'")
        code, _, text = self.run_gate()
        self.assertEqual((code, "exit 1" in text), (3, True), text)

    def test_unknown_files_in_a_stale_lock_are_kept_and_end_the_wait(self):
        gate.LOCK.mkdir()
        for name in ("owner", "notes"):
            self.write(gate.LOCK / name, "someone")
        os.utime(gate.LOCK, (0, 0))
        with patch.object(gate, "WAIT", 60), patch.object(gate.time, "sleep") as sleep, \
                patch.object(gate.time, "monotonic", side_effect=[0, 30, 60, *[90] * 9]):
            code, _, text = self.run_gate(lock="kept")
        self.assertEqual((code, sleep.call_count), (3, 1))
        self.assertIn("unknown files, look at them: notes", text)
        self.assertEqual(sorted(p.name for p in gate.LOCK.iterdir()), ["notes", "owner"])

    def test_a_lock_taken_over_by_someone_else_is_left_alone(self):
        def other(*_):
            (gate.LOCK / "owner").write_text("someone else")
            return "ok", ["grok-4.7-build"]

        with patch.object(gate, "review", side_effect=other):
            self.assertEqual(self.run_gate(lock="kept")[0], 0)
        self.assertEqual((gate.LOCK / "owner").read_text(), "someone else")

    def test_without_cwd_the_folder_is_empty_and_the_brief_unchanged(self):
        _, seen = self.report()
        self.assertEqual(seen.split("== work\n")[1].split("== homes")[0], "")
        self.assertNotIn("Working folder", seen)

    def test_sign_in_is_referenced_not_copied(self):
        _, seen = self.report()
        self.assertIn(f"GROK_AUTH_PATH={self.home}/.grok/auth.json", seen)
        self.assertNotRegex(seen.split("== homes")[1], r"grok-gate\.[^\n]*auth\.json")

    @unittest.skipUnless(MAC, "needs the macOS sandbox")
    def test_sandbox_allows_the_sign_in_file_and_hides_every_neighbour(self):
        self.fake(review=f"text=$({{ cat REAL_HOME/.grok/auth.json; cat REAL_HOME/.grok/AGENTS.md REAL_HOME/.claude/CLAUDE.md {self.brief}; ls /Users; "
                         f"echo x > REAL_HOME/.claude/new; echo y > REAL_HOME/.grok/auth.json.tmp; }} 2>&1 | base64 | tr -d '\\n'); printf '{ANSWER}' \"$text\"")
        _, seen = self.report()
        self.assertIn("MARKER-TOKEN", seen)
        self.assertEqual(seen.count("MARKER"), 1, seen)
        self.assertNotIn("BRIEF-TEXT", seen)
        self.assertNotIn("\nShared\n", seen, "/Users is readable")
        self.assertFalse((self.home / ".claude/new").exists())
        self.assertTrue((self.home / ".grok/auth.json.tmp").exists(), "a token refresh could not be saved")

    def test_refuses_when_grok_finds_or_hides_something(self):
        for inspect in (EMPTY.replace('"projectInstructions":[]', '"projectInstructions":[{"path":"x"}]'),
                        EMPTY.replace('"hooks":[]', '"hooks":[{}]'), EMPTY.replace('"mcpServers":[]', '"mcpServers":[{}]'),
                        EMPTY.replace('"skills":[]', '"skills":[{"name":"mine","source":{"type":"user"}}]'),
                        EMPTY.replace('"projectInstructions":[],', ""), "not json"):
            with self.subTest(inspect=inspect):
                self.fake(inspect=inspect)
                code, _, text = self.run_gate()
                self.assertEqual(code, 3)
                self.assertTrue(text.startswith("REFUSED, nothing was sent"), text)

    def test_refuses_when_the_sandbox_hides_nothing_or_is_missing(self):
        self.script(self.stub, 'while [ "$1" != -p ]; do shift; done; shift 2; exec "$@"')
        for sandbox in (str(self.stub), "/nonexistent"):
            with patch.object(gate, "SANDBOX", sandbox):
                code, _, text = self.run_gate()
            self.assertEqual(code, 3)
            self.assertIn("sandbox", text)

    def test_refuses_a_folder_without_git(self):
        self.assertEqual(self.run_gate("--cwd", self.home)[0], 3)

    def test_grok_failures_are_no_answer(self):
        good = ANSWER % "VERDICT: ok"
        for review, expected in (("echo 'API error (status 402)' >&2; exit 1", "status 402"),
                                 (f"printf '%s' '{good}'; exit 1", "exit 1"),
                                 (f"printf '%s' '{good.replace('end_turn', 'max_tokens')}'", "max_tokens"),
                                 (f"printf '%s' '{good.replace('grok-4.7', 'grok-4.6')}'", "grok-4.6"),
                                 (f"printf '%s' '{ANSWER % ''}'", "GROK FAILED")):
            with self.subTest(review=review):
                self.fake(review=review)
                code, _, text = self.run_gate()
                self.assertEqual(code, 4)
                self.assertTrue(text.startswith("GROK FAILED"), text)
                self.assertIn(expected, text)

    def test_time_limit_stops_grok_and_its_children(self):
        call = f"sleep 47.{os.getpid()}"  # tells two test runs apart
        self.fake(review=f"{call} & {call}")
        with patch.object(gate, "LIMIT", 1):
            code, _, text = self.run_gate()
        self.assertEqual((code, "no answer within 1 s" in text), (4, True))
        time.sleep(0.2)
        running = subprocess.run(["ps", "axo", "command"], capture_output=True, text=True).stdout.splitlines()
        self.assertEqual(sum(line.strip() == call for line in running), 0)  # never print the process list

    def test_usage_errors(self):
        for args in (["--cwd", self.root / "none"], ["--base", "HEAD"], ["--unknown"]):
            self.assertEqual(self.run_gate(*args)[0], 2)
        self.brief.write_text(" \n")
        self.assertEqual(self.run_gate()[0], 2)
        self.assertNotIn("old answer", self.out.read_text())

    def test_base_and_uncommitted_work(self):
        self.make_repo()
        first = self.git("rev-parse", "HEAD^")
        self.write(self.repo / "app.py", "third = 3")
        self.git("commit", "-qam", "third")
        self.assertNotIn("-old = 1", self.report("--cwd", self.repo)[1])  # no origin: the parent commit
        self.assertIn("-old = 1", self.report("--cwd", self.repo, "--base", first)[1])
        self.git("update-ref", "refs/remotes/origin/main", first)
        self.write(self.repo / "app.py", "fourth = 4")
        head, seen = self.report("--cwd", self.repo)
        self.assertIn("-old = 1", seen)
        self.assertNotIn("fourth", seen)
        self.assertIn("WARNING: uncommitted", head)
        self.assertEqual(self.run_gate("--cwd", self.repo, "--base", "HEAD")[0], 3)

    def test_lock_is_waited_for_and_taken_when_stale(self):
        gate.LOCK.mkdir()
        self.write(gate.LOCK / "owner", "someone")

        def release(_):
            (gate.LOCK / "owner").unlink()
            gate.LOCK.rmdir()

        def own_sleep(effect):  # only the gate's: subprocess sleeps as well until a process is gone
            clock = SimpleNamespace(time=time.time, monotonic=time.monotonic, sleep=Mock(side_effect=effect))
            return patch.object(gate, "time", clock)

        with own_sleep(release) as clock:
            self.assertEqual(self.run_gate()[0], 0)
        clock.sleep.assert_called_once()
        gate.LOCK.mkdir()
        self.write(gate.LOCK / "owner", "someone")
        os.utime(gate.LOCK, (0, 0))
        with own_sleep(AssertionError("stale lock not taken")):
            self.assertEqual(self.run_gate()[0], 0)


if __name__ == "__main__":
    unittest.main()
