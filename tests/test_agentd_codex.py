"""OPS-778: locked offline evaluation and harmless executable fixtures only."""
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
MODULE = "modules/uzumaki/agent-browser-guard.nix"
HOST = "hosts/mbp2607/home.nix"


def evaluate(root=REPO):
    lock = json.loads((REPO / "flake.lock").read_text())
    cached = subprocess.check_output([
        "nix-store", "--print-fixed-path", "--recursive", "sha256",
        lock["nodes"]["nixpkgs"]["locked"]["narHash"], "source",
    ], text=True).strip()
    assert Path(cached).is_dir(), "locked nixpkgs not cached"
    args = {"nixpkgs": cached, "root": str(root),
            "homes": sorted(str(p.relative_to(REPO)) for p in (REPO / "hosts").rglob("home*.nix"))}
    expression = "import ./tests/agentd-codex-eval.nix (builtins.fromJSON " + json.dumps(json.dumps(args)) + ")"
    result = subprocess.run(["nix-instantiate", "--store", "dummy://", "--eval", "--strict", "--json", "--expr", expression],
                            cwd=REPO, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def contract(cfg):
    assert cfg["name"] == "aeon-agentd-codex-" + cfg["version"]
    assert cfg["prefix"] in cfg["text"], "guard prefix missing"
    execs = re.findall(r"^\s*exec .*$", cfg["text"], re.M)
    assert len(execs) == 1 and shlex.split(execs[0]) == ["exec", cfg["codex"], "$@"], "Codex exec missing or changed"
    assert cfg["codex"].startswith("/nix/store/")
    assert cfg["destination"] == "/bin/codex" and cfg["executable"]
    assert cfg["output"] == cfg["unrelatedOutput"], "unrelated setting changed agentd package"
    assert cfg["parentDisabledFailures"] == [
        "uzumaki.agentBrowserGuard.agentdCodex.enable requires uzumaki.agentBrowserGuard.enable"
    ], "missing parent guard assertion"
    assert cfg["output"] != cfg["changedOutput"]
    assert cfg["output"] != cfg["changedEnvOutput"]
    assert not cfg["shadowHasAgentd"], "agentd package included in shadow paths"
    assert cfg["shadowNames"] == cfg["launcherNames"], "shadow launcher names changed"
    assert len(cfg["shadowOn"]) == 1 and cfg["shadowOn"] == cfg["shadowOff"]
    assert cfg["source"] == cfg["output"] and not cfg["offHasSource"]
    assert not cfg["defaultEnabled"]
    assert {p for p, enabled in cfg["homeEnabled"].items() if enabled} == {HOST}, "host enablement changed"
    assert not cfg["packageOnPath"] and "codex" not in cfg["profilePrograms"], "Codex installed on PATH"


def launcher_note_contract(text):
    root_commands = re.findall(r"^\s*#\s+(?:/usr/bin/)?sudo\b.*$", text, re.M)
    assert root_commands, "root command missing"
    for command in root_commands:
        assert not re.search(r"(?<![\w/.-])(?:mkdir|ln|nix-env)\b", command), "bare program in root command"
        assert "/nix/var/nix/profiles" not in command, "profile path in root command"
    assert "umask 022 && /bin/mkdir" in text, "launcher umask missing"
    assert (
        "/usr/bin/sudo /bin/sh -c 'umask 022 && /bin/mkdir -p /usr/local/libexec/aeon && "
        "/bin/ln -sfn <store path>/bin/codex /usr/local/libexec/aeon/codex'"
    ) in text, "absolute launcher command missing"


class AgentdCodexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = evaluate()

    def test_contract(self):
        contract(self.cfg)

    def test_launcher_note_absolute_programs(self):
        text = (REPO / MODULE).read_text()
        launcher_note_contract(text)
        self.assertIn("/bin/ln -sfn", text)
        with self.assertRaisesRegex(AssertionError, "launcher umask missing"):
            launcher_note_contract(text.replace("umask 022 && ", "", 1))
        with self.assertRaisesRegex(AssertionError, "bare program in root command"):
            launcher_note_contract(text.replace("/bin/ln -sfn", "ln -sfn", 1))

    def build(self, cfg, work):
        # Keep the evaluated syntax check mandatory, but use the runner's bash
        # rather than requiring the evaluated Darwin shell to exist locally.
        self.assertEqual(cfg["checkPhase"].strip(), cfg["shellDryRun"] + ' "$target"')
        check_phase = cfg["checkPhase"].replace(cfg["stdenvShell"], "bash")
        return subprocess.run(["bash", "-euc", cfg["buildCommand"]],
                              env={**os.environ, "out": str(work / "out"), "destination": cfg["destination"],
                                   "textPath": str(work / "absent"), "text": cfg["text"],
                                   "executable": "1", "checkPhase": check_phase},
                              capture_output=True, text=True)

    def test_builder_and_runtime(self):
        cfg = self.cfg
        with tempfile.TemporaryDirectory(prefix="ops778-wrapper-") as tmp:
            work = Path(tmp)
            out = work / "out"
            # Execute the actual evaluated writeTextFile builder, without a Nix build.
            result = self.build(cfg, work)
            self.assertEqual(result.returncode, 0, result.stderr)
            wrapper = out / "bin/codex"
            self.assertTrue(wrapper.is_file() and not wrapper.is_symlink())
            self.assertTrue(wrapper.stat().st_mode & stat.S_IXUSR)
            self.assertEqual(wrapper.read_text(), cfg["text"])
            self.assertEqual([str(p.relative_to(out)) for p in out.rglob("*")], ["bin", "bin/codex"])
            # Nix canonicalises executable files to 0555 on store ingestion.
            wrapper.chmod(0o555)
            self.assertEqual(stat.S_IMODE(wrapper.stat().st_mode), 0o555)
            fake = work / "fake-codex"
            keys = cfg["browserVariables"] + ["INSPR_AGENT_BROWSER_GUARD", "NODE_OPTIONS"]
            fake.write_text("#!" + sys.executable + "\nimport json,os,sys\n"
                            + "print(json.dumps({'args':sys.argv[1:],'guard':{k:os.environ.get(k) for k in "
                            + repr(keys) + "}}))\n")
            fake.chmod(0o555)
            # Only substitute the Codex target; all rendered guard exports remain exact.
            fixture = work / "wrapper"
            fixture.write_text(cfg["text"].replace(cfg["codex"], str(fake)))
            args = ["exec", "two words", "", "*", "quote'\"", "line\nbreak", "--flag"]
            fixture_env = {**os.environ, "NODE_OPTIONS": "--trace-warnings"}
            result = subprocess.run(["bash", str(fixture), *args], env=fixture_env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(data["args"], args)
            self.assertEqual(data["guard"], {
                **{k: cfg["refusal"] for k in cfg["browserVariables"]},
                "INSPR_AGENT_BROWSER_GUARD": "env-only",
                "NODE_OPTIONS": "--trace-warnings --require " + cfg["preload"],
            })
            # A second launch preserves an existing preload without duplication.
            result = subprocess.run(["bash", str(fixture)], env={**fixture_env, "NODE_OPTIONS": data["guard"]["NODE_OPTIONS"]},
                                    capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(result.stdout)["guard"], data["guard"])
            refusal = subprocess.run(["bash", "-c", cfg["refusalText"]], capture_output=True, text=True)
            self.assertNotEqual(refusal.returncode, 0)
            self.assertIn("native browser launch refused", refusal.stderr)

    def test_mutant_wrapper_shell_syntax(self):
        with tempfile.TemporaryDirectory(prefix="ops778-syntax-mutant-") as tmp:
            cfg = {**self.cfg, "text": self.cfg["text"] + "\nif then\n"}
            result = self.build(cfg, Path(tmp))
            self.assertNotEqual(result.returncode, 0, "invalid wrapper shell syntax accepted")
            self.assertIn("syntax error", result.stderr)

    def mutant(self, path, old, new, message):
        with tempfile.TemporaryDirectory(prefix="ops778-mutant-") as tmp:
            root = Path(tmp)
            # Copy only the mutated subtree's directories; symlink unrelated inputs.
            def populate(relative):
                source = REPO / relative
                target = root / relative
                target.mkdir(parents=True, exist_ok=True)
                for child in source.iterdir():
                    rel = child.relative_to(REPO)
                    if rel == Path(path):
                        text = child.read_text()
                        self.assertIn(old, text)
                        (root / rel).write_text(text.replace(old, new, 1))
                    elif Path(path).is_relative_to(rel):
                        populate(rel)
                    else:
                        (root / rel).symlink_to(child)
            for name in ("modules", "hosts", "lib"):
                if Path(path).is_relative_to(name):
                    populate(Path(name))
                else:
                    (root / name).symlink_to(REPO / name)
            (root / "pkgs").mkdir()
            for name in ("cursor-agent", "grok-native-agentd"):
                (root / "pkgs" / name).symlink_to(REPO / "pkgs" / name)
            with self.assertRaisesRegex(AssertionError, message):
                contract(evaluate(root))

    def test_mutant_exec_removed(self):
        self.mutant(MODULE, 'exec ${lib.escapeShellArg (lib.getExe pkgs.codex)} "$@"',
                    ': ${lib.escapeShellArg (lib.getExe pkgs.codex)} "$@"', "Codex exec missing")

    def test_mutant_prefix_removed(self):
        self.mutant(MODULE, '+ envOnlyPrefix', '+ ""', "guard prefix missing")

    def test_mutant_package_on_path(self):
        self.mutant(MODULE, '        guard\n        refusal', '        agentdCodex\n        guard\n        refusal', "Codex installed on PATH")

    def test_mutant_agentd_in_shadow_paths(self):
        self.mutant(MODULE, 'lib.mapAttrsToList mkWrapper cfg.shadowedPrograms',
                    '[ agentdCodex ] ++ lib.mapAttrsToList mkWrapper cfg.shadowedPrograms',
                    "agentd package included in shadow paths")

    def test_mutant_other_host(self):
        self.mutant("hosts/mbp2606/home.nix", 'uzumaki = {',
                    'uzumaki = { agentBrowserGuard.agentdCodex.enable = true;', "host enablement changed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
