"""Run the shared Uzumaki function with real Fish and just, in a scratch home."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class JustFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        config = json.loads(subprocess.check_output([
            "nix", "eval", "--impure", "--json", "--expr",
            "let f = import ./modules/uzumaki/fish; in { inherit (f.functions) just; "
            "inherit (f.aliases) j; inherit (f) justAliasCompletion; }",
        ], cwd=Path(__file__).resolve().parents[1]))
        func = config["just"]
        cls.alias_completion = config["justAliasCompletion"]
        cls.shell = (f'function just --wraps {func["wraps"]}\n{func["body"]}\nend\n'
                     f'alias j {config["j"]}\n$argv')
        subprocess.run(["fish", "--no-config", "-n", "-c", cls.shell], check=True)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        self.env = {"PATH": os.environ["PATH"], "HOME": str(home)}
        self.repo = home / "Code/nixcfg"
        self.repo.mkdir(parents=True)
        self.cwd = home / "work/sub"
        self.cwd.mkdir(parents=True)

    def run_just(self, *args):
        return subprocess.run(["fish", "--no-config", "-c", self.shell, *args],
                              env=self.env, cwd=self.cwd, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=10)

    def test_fallback_and_local_precedence(self):
        missing = self.run_just("just", "demo")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("no justfile found", missing.stderr)
        self.assertNotIn("nixcfg", missing.stderr)
        (self.repo / "justfile").write_text("demo arg:\n    @pwd\n    @echo '{{arg}}'\n")
        for cmd in ("just", "j"):
            result = self.run_just(cmd, "demo", "two words")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), [str(self.repo), "two words"])
            self.assertEqual(len(result.stderr.splitlines()), 1)
            self.assertIn("~/Code/nixcfg/justfile", result.stderr)
        local = self.cwd.parent / ".justfile"
        local.write_text("demo:\n    @echo local\n")
        self.assertEqual(self.run_just("just", "demo").stdout, "local\n")
        local.write_text("invalid:\n broken\nno colon\n")
        result = self.run_just("just", "demo", "test")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("nixcfg", result.stderr)

    def test_completions_follow_the_same_search_without_a_notice(self):
        (self.repo / "justfile").write_text("demo-fallback:\n    @echo fallback\n")
        (self.cwd / "other").write_text("demo-explicit:\n    @echo explicit\n")

        (self.cwd / "j.fish").write_text(self.alias_completion)

        def complete(line):
            shell = self.shell.removesuffix("$argv") + """
                set -g fish_complete_path "$PWD"
                JUST_COMPLETE=fish just | source
                complete -C "$argv[1]"
            """
            result = subprocess.run(["fish", "--no-config", "-c", shell, line],
                                    env=self.env, cwd=self.cwd, capture_output=True,
                                    text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            return result.stdout.strip()

        for cmd in ("just", "j"):
            self.assertEqual(complete(f"{cmd} demo-"), "demo-fallback")
            self.assertEqual(complete(f"{cmd} -f other demo-"), "demo-explicit")
        (self.cwd / "justfile").write_text("demo-local:\n    @echo local\n")
        self.assertEqual(complete("just demo-"), "demo-local")
        (self.cwd / "justfile").write_text("not a recipe\n")
        self.assertNotIn("demo-fallback", complete("just demo-"))

    def test_explicit_intent_bypasses_fallback(self):
        (self.repo / "justfile").write_text("demo:\n    @echo fallback\n")
        (self.cwd / "other").write_text("demo:\n    @echo explicit\n")
        for flags in (("-f", "other"), ("-fother",), ("--justfile=other",),
                      ("--color", "never", "--justfile", "other", "-d", ".")):
            result = self.run_just("just", *flags, "demo")
            self.assertEqual(result.stdout, "explicit\n", result.stderr)
            self.assertNotIn("nixcfg", result.stderr)
        for flags in (("-g",), ("--global-justfile",), ("--working-directory=.",),
                      ("--help",), ("--version",), ("--indentation", "  ", "--fmt"),
                      ("--init",)):
            self.assertNotIn("nixcfg", self.run_just("just", *flags).stderr)
        self.assertTrue((self.cwd / "justfile").exists())


if __name__ == "__main__":
    unittest.main()
