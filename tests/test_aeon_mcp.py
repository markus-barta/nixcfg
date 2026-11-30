"""OPS-794: real evaluated activation with client-owned JSON/TOML fixtures."""
import importlib.util
import json
import os
from pathlib import Path
import re
import select
import signal
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
SOURCE = REPO / "modules/uzumaki/aeon-mcp.py"
ASSET = re.compile(r"OPS794_ASSET_([^\n]+?)_BEGIN\n(.*?)OPS794_ASSET_\1_END", re.S)
STATE = ".local/state/inspr/aeon-mcp.json"
CLAUDE_OTHER = '"pixellab": {"command": "keep", "args": ["one"]}'
CODEX_OTHER = '[mcp_servers.playwright]\ncommand = "keep"\nargs = ["two"]\n'
CODEX_EMPTY = '[mcp_servers.node_repl]\ncommand = "node"\nargs = []\n'


def load_module(source=SOURCE):
    spec = importlib.util.spec_from_file_location("aeon_mcp", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def evaluate(enabled=None, host=None):
    lock = json.loads((REPO / "flake.lock").read_text())
    cached = subprocess.check_output([
        "nix-store", "--print-fixed-path", "--recursive", "sha256",
        lock["nodes"]["nixpkgs"]["locked"]["narHash"], "source",
    ], text=True).strip()
    assert Path(cached).is_dir(), "locked nixpkgs not cached; prefetch outside this offline test"
    args = {"nixpkgs": cached, "enabled": enabled, "host": host}
    expression = "import ./tests/aeon-mcp-eval.nix (builtins.fromJSON " + json.dumps(json.dumps(args)) + ")"
    result = subprocess.run(["nix-instantiate", "--eval", "--strict", "--json", "--expr", expression],
                            cwd=REPO, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


# Model Codex dropping empty lists on rewrites and Claude's stdio defaults.
FAKE = r'''
import json, os, re
from pathlib import Path
import sys
import time
import tomllib
client = Path(sys.argv[0]).name
home = Path(os.environ["HOME"])
with (home / "calls").open("a") as log:
    log.write(json.dumps({"client": client, "argv": sys.argv[1:],
        "environment_names": sorted(os.environ), "term": os.environ.get("TERM"),
        "codex_home": os.environ.get("CODEX_HOME"), "path": os.environ["PATH"],
        "cwd": str(Path.cwd()),
        "disable_autoupdater": os.environ.get("DISABLE_AUTOUPDATER"),
        "disable_updates": os.environ.get("DISABLE_UPDATES"),
        "stdin": sys.stdin.read()}) + "\n")
mode = (home / "mode").read_text() if (home / "mode").exists() else ""
if mode == "fail":
    sys.exit(8)
if mode == "timeout":
    time.sleep(30)
if mode == "spawn-child":
    import subprocess
    child = subprocess.Popen([sys.executable, "-c",
        "import os, pathlib, time; fd=os.open('child-events', os.O_WRONLY); pathlib.Path('child-ready').write_text(str(os.getpid())); os.write(fd, b'ready'); time.sleep(30)"], cwd=home)
    time.sleep(30)
args = sys.argv[1:]
assert args[:1] == ["mcp"]
action = args[1]
if client == "claude":
    assert args[2:5] == ["--scope", "user", "aeon"]
    rest = args[5:]
    dest = Path(os.environ.get("CLAUDE_CONFIG_DIR", home)) / ".claude.json"
    text = dest.read_text() if dest.exists() else '{"mcpServers":{}}'
    values = json.loads(text).get("mcpServers", {})
else:
    assert args[2] == "aeon"
    rest = args[3:]
    dest = Path(os.environ["CODEX_HOME"]) / "config.toml"
    text = dest.read_text() if dest.exists() else ""
    values = tomllib.loads(text).get("mcp_servers", {})
old = values.get("aeon")
if action == "add":
    assert rest[0] == "--"
    value = {"command": rest[1], "args": rest[2:]}
    if client == "claude":
        value = {"type": "stdio", **value, "env": {}}
else:
    assert action == "remove" and not rest
    value = None
if mode in ("rewrite-once", "rewrite-always") and client == "claude" and action == "add":
    if mode == "rewrite-always" or not (home / "rewritten").exists():
        (home / "rewritten").touch()
        value = old
if mode in ("remove-rewrite-once", "remove-rewrite-always") and client == "claude" and action == "remove":
    if mode == "remove-rewrite-always" or not (home / "rewritten").exists():
        (home / "rewritten").touch()
        value = old
if mode == "remove-foreign" and client == "claude" and action == "remove":
    value = {"command": "concurrent", "args": []}
if client == "claude":
    data = json.loads(text)
    data.setdefault("mcpServers", {})
    if value is None:
        data["mcpServers"].pop("aeon", None)
    else:
        data["mcpServers"]["aeon"] = value
    # Keep the fixture's unrelated entry literally intact.
    text = json.dumps(data)
else:
    text = text.split("[mcp_servers.aeon]")[0]
    text = re.sub(r'^\w+ = \[\]\n', '', text, flags=re.M)
    if mode == "removed-entry":
        text = text.replace('[mcp_servers.playwright]\ncommand = "keep"\nargs = ["two"]\n', '')
    if mode == "added-key":
        text = text.replace('command = "keep"', 'command = "keep"\nenabled = false')
    if value is not None:
        text += "[mcp_servers.aeon]\ncommand = " + json.dumps(value["command"]) + "\nargs = " + json.dumps(value["args"]) + "\n"
if mode == "other" and action == "add":
    text = text.replace('"keep"', '"changed"')
dest.write_text(text)
'''


class ActivationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = evaluate(True)
        cls.disabled = evaluate(False)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="ops794-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.home = self.root / "home"
        self.assets = self.root / "assets"
        self.assets.mkdir()
        (self.home / ".codex").mkdir(parents=True)
        (self.home / ".claude.json").write_text('{"theme": "keep", "mcpServers": {' + CLAUDE_OTHER + '}}')
        (self.home / ".codex/config.toml").write_text('theme = "keep"\n' + CODEX_OTHER + CODEX_EMPTY)
        launch = self.home / ".npm-global/bin"
        launch.mkdir(parents=True)
        for client in ("claude", "codex"):
            cli = launch / client
            cli.write_text("#!" + sys.executable + "\n" + FAKE)
            cli.chmod(0o755)

    def calls(self):
        path = self.home / "calls"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def state(self):
        return json.loads((self.home / STATE).read_text())

    def run_activation(self, enabled=True, dry=False, source=None, parent_env=None):
        cfg = self.cfg if enabled else self.disabled
        def materialize(match):
            path = self.assets / match[1]
            path.write_text(source if source is not None and path.suffix == ".py" else match[2])
            return shlex.quote(str(path))
        data = ASSET.sub(materialize, cfg["activation"]["data"])
        data = data.replace("/fixture/python3/bin/python3", shlex.quote(sys.executable))
        child_env = {**os.environ, "HOME": str(self.home), "CLAUDECODE": "fixture",
                     "CLAUDE_CODE_SESSION_ID": "fixture", "CODEX_THREAD_ID": "fixture", "CODEX_HOME": "/foreign"}
        child_env.update(parent_env or {})
        child_env.pop("DRY_RUN", None)
        if dry:
            child_env["DRY_RUN"] = ""
        # T131 resolves bash to its own interpreter, as T130 does.
        result = subprocess.run(["bash", "-eu", "-c", data], env=child_env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def aeon(self, client):
        m = load_module()
        return m.entries(self.home / (".claude.json" if client == "claude" else ".codex/config.toml"), client).get("aeon")

    def foreign(self):
        p = self.home / ".claude.json"
        data = json.loads(p.read_text())
        data["mcpServers"]["aeon"] = {"command": "foreign", "args": []}
        p.write_text(json.dumps(data))

    def assert_other(self):
        self.assertIn(CLAUDE_OTHER, (self.home / ".claude.json").read_text())
        self.assertIn(CODEX_OTHER, (self.home / ".codex/config.toml").read_text())

    def test_pinned_module_and_host(self):
        self.assertFalse(evaluate()["aeonMcp"]["enable"])
        # Discover every host importing this module; currently only mbp2607.
        hosts = [p for p in (REPO / "hosts").glob("*/home.nix")
                 if "../../modules/uzumaki/aeon-mcp.nix" in p.read_text()]
        self.assertTrue(hosts)
        for source in hosts:
            host = evaluate(host=source.parent.name)
            self.assertTrue(host["aeonMcp"]["enable"])
            self.assertEqual(host["aeonMcp"]["codexHomes"], [".codex"])
            self.assertEqual(host["aeonMcp"]["instance"], "ppm")
            self.assertEqual(host["aeonMcp"]["audience"], "operator")
        self.assertTrue({"linkGeneration", "installPackages", "updateAiClis"}.issubset(self.cfg["activation"]["after"]))
        host_source = (REPO / "hosts/mbp2607/home.nix").read_text()
        imports = host_source.split("imports = [", 1)[1].split("];", 1)[0]
        self.assertIn("../../modules/uzumaki/aeon-mcp.nix", imports)
        self.assertNotIn("aeon-mcp.nix", (REPO / "modules/uzumaki/home-manager.nix").read_text())

    def test_add_idempotence_exact_argv_and_disable(self):
        self.run_activation()
        self.assertEqual(len(self.calls()), 2)
        for call in self.calls():
            prefix = ["mcp", "add"] + (["--scope", "user"] if call["client"] == "claude" else [])
            self.assertEqual(call["argv"], prefix + ["aeon", "--", "/fixture/profile/bin/aeon", "--instance", "ppm", "mcp", "--audience", "operator"])
            allowed = {"HOME", "PATH", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TERM",
                       "DISABLE_AUTOUPDATER", "DISABLE_UPDATES"}
            if call["client"] == "codex":
                allowed.add("CODEX_HOME")
            # CoreFoundation can add this inside the macOS Python runtime.
            if sys.platform == "darwin":
                allowed.add("__CF_USER_TEXT_ENCODING")
            self.assertLessEqual(set(call["environment_names"]), allowed)
            self.assertEqual(call["term"], "dumb")
            self.assertEqual(call["disable_autoupdater"], "1")
            self.assertEqual(call["disable_updates"], "1")
            self.assertEqual(call["cwd"], str(self.home))
            self.assertEqual(call["stdin"], "")
            self.assertEqual(call["path"], "/fixture/node/bin:/fixture/coreutils/bin")
            self.assertEqual(call["codex_home"], str(self.home / ".codex") if call["client"] == "codex" else None)
        self.assertEqual(stat.S_IMODE((self.home / STATE).stat().st_mode), 0o600)
        self.assertEqual(set(self.state()), {"claude", "codex:.codex"})
        self.assertNotIn("args = []", (self.home / ".codex/config.toml").read_text())
        before = {p: p.read_bytes() for p in [self.home / ".claude.json", self.home / ".codex/config.toml", self.home / STATE]}
        self.run_activation()
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assert_other()
        # Exercise the same empty-list rewrite on removal, independently of add.
        p = self.home / ".codex/config.toml"
        p.write_text(p.read_text().replace('command = "node"\n', 'command = "node"\nargs = []\n'))
        self.run_activation(False)
        self.assertIsNone(self.aeon("claude"))
        self.assertIsNone(self.aeon("codex"))
        self.assertFalse((self.home / STATE).exists())
        self.assertEqual(self.calls()[2]["argv"], ["mcp", "remove", "--scope", "user", "aeon"])
        self.assertEqual(self.calls()[3]["argv"], ["mcp", "remove", "aeon"])
        self.assert_other()

    def test_foreign_entry(self):
        self.foreign()
        result = self.run_activation()
        self.assertIn("foreign aeon", result.stderr)
        self.assertEqual(self.aeon("claude")["command"], "foreign")
        self.assertEqual(len(self.calls()), 1)
        self.assertNotIn("claude", self.state())

    def test_equal_foreign_is_not_claimed(self):
        self.run_activation()
        (self.home / STATE).unlink()
        self.run_activation()
        self.assertFalse((self.home / STATE).exists())
        self.run_activation(False)
        self.assertIsNotNone(self.aeon("claude"))
        self.assertEqual(len(self.calls()), 2)

    def test_own_outdated_replaced(self):
        self.run_activation()
        records = self.state()
        for key in records:
            records[key]["command"] = "/old/bin/aeon"
        (self.home / STATE).write_text(json.dumps(records))
        p = self.home / ".claude.json"
        p.write_text(p.read_text().replace("/fixture/profile/bin/aeon", "/old/bin/aeon"))
        p = self.home / ".codex/config.toml"
        p.write_text(p.read_text().replace("/fixture/profile/bin/aeon", "/old/bin/aeon"))
        p.write_text(p.read_text().replace('command = "node"\n', 'command = "node"\nargs = []\n'))
        self.run_activation()
        self.assertEqual(len(self.calls()), 6)
        self.assertEqual(self.aeon("claude")["command"], "/fixture/profile/bin/aeon")
        self.assert_other()

    def test_disable_foreign_preserved(self):
        self.run_activation()
        self.foreign()
        self.assertIn("foreign aeon", self.run_activation(False).stderr)
        self.assertEqual(self.aeon("claude")["command"], "foreign")
        self.assertFalse((self.home / STATE).exists())
        self.assertEqual(len(self.calls()), 3)

    def test_missing_cli_and_home(self):
        (self.home / ".npm-global/bin/claude").unlink()
        (self.home / ".codex/config.toml").unlink()
        (self.home / ".codex").rmdir()
        result = self.run_activation()
        self.assertIn("CLI missing", result.stderr)
        self.assertIn("home missing", result.stderr)
        self.assertFalse((self.home / ".codex").exists())
        self.assertEqual(self.calls(), [])

    def test_cli_failure(self):
        (self.home / "mode").write_text("fail")
        result = self.run_activation()
        self.assertIn("CLI failed", result.stderr)
        self.assertFalse((self.home / STATE).exists())
        self.assertIsNone(self.aeon("claude"))

    def test_timeout(self):
        (self.home / "mode").write_text("timeout")
        m = load_module()
        with patch.object(m, "TIMEOUT", 3):
            self.assertFalse(m.invoke(self.home, "claude", None, None, "/fixture/node/bin"))
        self.assertEqual(len(self.calls()), 1)
        self.assertFalse((self.home / STATE).exists())

    def test_rewrite_retry(self):
        (self.home / "mode").write_text("rewrite-once")
        self.assertIn("retrying once", self.run_activation().stderr)
        self.assertIsNotNone(self.aeon("claude"))
        self.assertIn("claude", self.state())
        self.assertEqual(len(self.calls()), 3)

    def test_persistent_rewrite_warns(self):
        (self.home / "mode").write_text("rewrite-always")
        self.assertIn("failed after retry", self.run_activation().stderr)
        self.assertNotIn("claude", self.state())
        self.assertEqual(len(self.calls()), 3)

    def test_other_entries_change_not_claimed(self):
        (self.home / "mode").write_text("other")
        self.assertIn("other MCP entries changed", self.run_activation().stderr)
        self.assertFalse((self.home / STATE).exists())

    def assert_codex_change_refused(self, mode, source=None):
        (self.home / "mode").write_text(mode)
        result = self.run_activation(source=source)
        self.assertIn("other MCP entries changed", result.stderr)
        records = self.state() if (self.home / STATE).exists() else {}
        self.assertNotIn("codex:.codex", records)

    def test_codex_real_changes_refused(self):
        for mode in ("other", "removed-entry", "added-key"):
            with self.subTest(mode=mode):
                self.assert_codex_change_refused(mode)
                # Each case starts unowned and without an aeon entry.
                (self.home / ".codex/config.toml").write_text(CODEX_OTHER + CODEX_EMPTY)

    def test_normalization_is_recursive_and_preserves_values(self):
        m = load_module()
        values = {"aeon": {"args": []}, "other": {
            "nested": {"empty": {"list": []}, "keep": [[], {}, {"x": [], "y": 1}]},
            "zero": 0, "false": False, "text": "", "args": ["keep"],
        }}
        expected = {"other": {"nested": {"keep": [{"y": 1}]},
                              "zero": 0, "false": False, "text": "", "args": ["keep"]}}
        self.assertEqual(m.others(values, "codex"), expected)
        self.assertEqual(m.others(values, "claude"), {"other": values["other"]})
        self.assertEqual(values["aeon"], {"args": []})

    def test_codex_current_guard_normalizes_empty_containers(self):
        m = load_module()
        original_entries = m.entries
        reads = 0
        def rewritten_entries(path, client):
            nonlocal reads
            reads += 1
            if reads == 2:
                path.write_text(path.read_text().replace('args = []\n', ''))
            return original_entries(path, client)
        desired = {"command": "aeon", "args": []}
        with patch.object(m, "entries", side_effect=rewritten_entries):
            owned = m.reconcile(self.home, "codex", self.home / ".codex", desired, None, "/fixture/node/bin")
        self.assertEqual(owned, desired)
        self.assertEqual(self.aeon("codex"), desired)

    def test_codex_current_guard_refuses_real_changes(self):
        m = load_module()
        original_entries = m.entries
        for mode in ("value", "removed-entry", "added-key"):
            with self.subTest(mode=mode):
                reads = 0
                p = self.home / ".codex/config.toml"
                p.write_text(CODEX_OTHER + CODEX_EMPTY)
                def racing_entries(path, client):
                    nonlocal reads
                    reads += 1
                    if reads == 2:
                        text = path.read_text()
                        if mode == "value":
                            text = text.replace('"keep"', '"changed"')
                        elif mode == "removed-entry":
                            text = text.replace(CODEX_OTHER, '')
                        else:
                            text = text.replace('command = "keep"', 'command = "keep"\nenabled = false')
                        path.write_text(text)
                    return original_entries(path, client)
                with patch.object(m, "entries", side_effect=racing_entries):
                    self.assertIsNone(m.reconcile(self.home, "codex", self.home / ".codex",
                                                  {"command": "aeon", "args": []}, None, "/fixture/node/bin"))
                self.assertEqual(self.calls(), [])

    def test_aeon_empty_container_edit_remains_foreign(self):
        self.run_activation()
        p = self.home / ".codex/config.toml"
        p.write_text(p.read_text() + 'env = {}\n')
        result = self.run_activation(False)
        self.assertIn("foreign aeon", result.stderr)
        self.assertEqual(self.aeon("codex")["env"], {})
        self.assertEqual(len(self.calls()), 3)

    def test_claude_empty_container_change_is_refused(self):
        m = load_module()
        original_entries = m.entries
        reads = 0
        def racing_entries(path, client):
            nonlocal reads
            reads += 1
            if reads == 2:
                data = json.loads(path.read_text())
                data["mcpServers"]["pixellab"]["env"] = {}
                path.write_text(json.dumps(data))
            return original_entries(path, client)
        with patch.object(m, "entries", side_effect=racing_entries):
            self.assertIsNone(m.reconcile(self.home, "claude", None,
                                          {"command": "aeon", "args": []}, None, "/fixture/node/bin"))
        self.assertEqual(self.calls(), [])

    def test_mutant_without_normalization(self):
        original = SOURCE.read_text()
        mutant = original.replace('return without_empty_containers(unrelated) if client == "codex" else unrelated',
                                  'return unrelated')
        self.assertNotEqual(original, mutant)
        self.run_activation(source=mutant)
        with self.assertRaises(AssertionError):
            self.assertIn("codex:.codex", self.state())

    def test_mutant_over_normalizes(self):
        original = SOURCE.read_text()
        mutant = original.replace('return without_empty_containers(unrelated) if client == "codex" else unrelated',
                                  'return {} if client == "codex" else unrelated')
        self.assertNotEqual(original, mutant)
        with self.assertRaises(AssertionError):
            self.assert_codex_change_refused("other", mutant)

    def test_remove_rewrite_retry(self):
        self.run_activation()
        (self.home / "mode").write_text("remove-rewrite-once")
        self.assertIn("retrying once", self.run_activation(False).stderr)
        self.assertIsNone(self.aeon("claude"))
        self.assertFalse((self.home / STATE).exists())
        self.assertEqual(len(self.calls()), 5)

    def test_remove_persistent_rewrite_keeps_ownership(self):
        self.run_activation()
        (self.home / "mode").write_text("remove-rewrite-always")
        self.assertIn("failed after retry", self.run_activation(False).stderr)
        self.assertIsNotNone(self.aeon("claude"))
        self.assertEqual(set(self.state()), {"claude"})
        self.assertEqual(len(self.calls()), 5)

    def test_invalid_config_is_nonfatal(self):
        (self.home / ".claude.json").write_text("{invalid")
        self.assertIn("invalid config", self.run_activation().stderr)
        self.assertNotIn("claude", self.state())
        self.assertIsNotNone(self.aeon("codex"))

    def test_process_failure_is_nonfatal(self):
        result = self.run_activation(source="raise RuntimeError('fixture failure')")
        self.assertIn("continuing activation", result.stderr)
        self.assertFalse((self.home / STATE).exists())

    def test_worker_homes_untouched(self):
        worker_files = []
        for name in ("admin", "agentone", "markus"):
            config = self.home / ".local/share/inspr/codex" / name / "config.toml"
            config.parent.mkdir(parents=True)
            config.write_text(CODEX_OTHER)
            worker_files.append(config)
        self.run_activation()
        self.assertTrue(all(p.read_text() == CODEX_OTHER for p in worker_files))
        self.assertEqual(set(self.state()), {"claude", "codex:.codex"})

    def test_dry_run(self):
        before = {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob("*") if p.is_file()}
        self.run_activation(dry=True)
        self.assertEqual(before, {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob("*") if p.is_file()})
        self.assertEqual(self.calls(), [])

    def test_exact_environment_passed_to_process(self):
        m = load_module()
        inherited = {key: "fixture" for key in (
            "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE",
            "CLAUDE_CONFIG_DIR", "CLAUDE_SECURESTORAGE_CONFIG_DIR", "CLAUDECODE",
            "CLAUDE_EXTRA", "CODEX_HOME", "CODEX_EXTRA", "NODE_OPTIONS", "PYTHONPATH",
            "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "UNKNOWN_VARIABLE",
            "DISABLE_AUTOUPDATER", "DISABLE_UPDATES",
        )}
        # Inspect the exec boundary before the runtime can add platform variables.
        expected = {"HOME", "PATH", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TERM",
                    "DISABLE_AUTOUPDATER", "DISABLE_UPDATES"}
        for client in ("claude", "codex"):
            with patch.dict(os.environ, inherited, clear=True), patch.object(
                m.subprocess, "Popen", wraps=subprocess.Popen,
            ) as launch:
                self.assertTrue(m.invoke(self.home, client, self.home / ".codex", None, "/fixture/node/bin"))
            passed = launch.call_args.kwargs["env"]
            self.assertEqual(set(passed), expected | ({"CODEX_HOME"} if client == "codex" else set()))
            self.assertEqual(passed["HOME"], str(self.home))
            self.assertEqual(passed["PATH"], "/fixture/node/bin")
            self.assertEqual(passed["TERM"], "dumb")
            self.assertEqual(passed["DISABLE_AUTOUPDATER"], "1")
            self.assertEqual(passed["DISABLE_UPDATES"], "1")
            self.assertEqual(launch.call_args.kwargs["cwd"], self.home)
            self.assertTrue(launch.call_args.kwargs["start_new_session"])
            if client == "codex":
                self.assertEqual(passed["CODEX_HOME"], str(self.home / ".codex"))

    def assert_profile_isolation(self, source=None):
        foreign = self.root / "foreign"
        foreign.mkdir()
        claude = foreign / ".claude.json"
        codex = foreign / "config.toml"
        claude.write_text('{"mcpServers":{"aeon":{"command":"other-profile","args":[]}}}')
        codex.write_text('[mcp_servers.aeon]\ncommand = "other-profile"\nargs = []\n')
        before = {p: p.read_bytes() for p in (claude, codex)}
        overrides = {"CLAUDE_CONFIG_DIR": str(foreign), "CODEX_HOME": str(foreign),
                     "CLAUDE_SECURESTORAGE_CONFIG_DIR": str(foreign),
                     "CLAUDE_UNRECOGNIZED": "fixture", "CODEX_UNRECOGNIZED": "fixture",
                     "NODE_OPTIONS": "--fixture", "PYTHONPATH": str(foreign),
                     "ANTHROPIC_API_KEY": "fixture", "OPENAI_API_KEY": "fixture"}
        self.run_activation(source=source, parent_env=overrides)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assertIsNotNone(self.aeon("claude"))
        self.assertIsNotNone(self.aeon("codex"))
        self.run_activation(False, source=source, parent_env=overrides)
        self.assertIsNone(self.aeon("claude"))
        self.assertIsNone(self.aeon("codex"))
        self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_parent_profile_overrides_isolated(self):
        self.assert_profile_isolation()

    def test_mutant_allows_claude_config_dir(self):
        original = SOURCE.read_text()
        mutant = original.replace('    print(f"aeon-mcp: {client}: {action}")',
            '    child_env["CLAUDE_CONFIG_DIR"] = os.environ["CLAUDE_CONFIG_DIR"]\n'
            '    print(f"aeon-mcp: {client}: {action}")')
        self.assertNotEqual(original, mutant)
        with self.assertRaises(AssertionError):
            self.assert_profile_isolation(mutant)

    def assert_race_preserved(self, source=None):
        m = load_module()
        if source is not None:
            mutant_file = self.assets / "race-mutant.py"
            mutant_file.write_text(source)
            m = load_module(mutant_file)
        original_entries = m.entries
        reads = 0
        def racing_entries(path, client):
            nonlocal reads
            reads += 1
            if reads == 2:
                self.foreign()
            return original_entries(path, client)
        desired = {"command": "/fixture/profile/bin/aeon", "args": []}
        with patch.object(m, "entries", side_effect=racing_entries):
            m.reconcile(self.home, "claude", None, desired, None, "/fixture/node/bin")
        self.assertEqual(self.aeon("claude")["command"], "foreign")
        self.assertEqual(self.calls(), [])

    def test_concurrent_aeon_entry_preserved(self):
        self.assert_race_preserved()

    def test_mutant_race_guard(self):
        original = SOURCE.read_text()
        mutant = original.replace('if current.get("aeon") not in (present, desired, None):', 'if False:')
        self.assertNotEqual(original, mutant)
        with self.assertRaises(AssertionError):
            self.assert_race_preserved(mutant)

    def assert_post_remove_preserved(self, source=None):
        self.run_activation()
        # Force replacement of an owned entry, then race the CLI's remove.
        records = self.state()
        records["claude"]["command"] = "/old/bin/aeon"
        (self.home / STATE).write_text(json.dumps(records))
        p = self.home / ".claude.json"
        p.write_text(p.read_text().replace("/fixture/profile/bin/aeon", "/old/bin/aeon"))
        (self.home / "mode").write_text("remove-foreign")
        self.run_activation(source=source)
        self.assertEqual(self.aeon("claude")["command"], "concurrent")
        self.assertEqual(len(self.calls()), 3)
        self.assertEqual(self.state()["claude"], records["claude"])

    def test_post_remove_verification_preserves_concurrent_entry(self):
        self.assert_post_remove_preserved()

    def test_mutant_post_remove_check(self):
        original = SOURCE.read_text()
        mutant = original.replace('if others(removed, client) != others(before, client) or removed.get("aeon") is not None:', 'if False:')
        self.assertNotEqual(original, mutant)
        with self.assertRaises(AssertionError):
            self.assert_post_remove_preserved(mutant)

    def test_timeout_kills_spawned_child(self):
        (self.home / "mode").write_text("spawn-child")
        events = self.home / "child-events"
        os.mkfifo(events)
        fd = os.open(events, os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, fd)
        ready = self.home / "child-ready"
        def cleanup_child():
            if ready.exists():
                try:
                    os.kill(int(ready.read_text()), signal.SIGKILL)
                except ProcessLookupError:
                    pass
        self.addCleanup(cleanup_child)
        m = load_module()
        with patch.object(m, "TIMEOUT", 3):
            self.assertFalse(m.invoke(self.home, "claude", None, None, "/fixture/node/bin"))
        self.assertTrue(ready.exists(), "child must start before timeout to exercise group cleanup")
        self.assertEqual(os.read(fd, 5), b"ready")
        # EOF is an event proving the descendant closed its inherited write end.
        self.assertTrue(select.select([fd], [], [], 3)[0], "CLI child survived timeout")
        self.assertEqual(os.read(fd, 1), b"")

    def test_activation_umask_isolated(self):
        # Model a restrictive predecessor; CLI output still uses 022, state 0600.
        previous = os.umask(0o077)
        try:
            self.run_activation()
        finally:
            os.umask(previous)
        self.assertEqual(stat.S_IMODE((self.home / STATE).stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.home / "calls").stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE((self.home / STATE).parent.stat().st_mode), 0o755)

    def assert_wait_exception_kills_group(self, source=None):
        m = load_module()
        if source is not None:
            mutant_file = self.assets / "wait-mutant.py"
            mutant_file.write_text(source)
            m = load_module(mutant_file)
        for error in (KeyboardInterrupt(), SystemExit(7), OSError("fixture")):
            with patch.object(m.subprocess, "Popen") as launch, patch.object(m.os, "killpg") as kill:
                process = launch.return_value
                process.pid = 12345
                process.wait.side_effect = [error, 0]
                with self.assertRaises(type(error)) as raised:
                    m.invoke(self.home, "claude", None, None, "/fixture/node/bin")
                self.assertIs(raised.exception, error)
                kill.assert_called_once_with(process.pid, signal.SIGKILL)
                self.assertEqual(process.wait.call_count, 2)

    def test_wait_exception_kills_group_and_reraises(self):
        self.assert_wait_exception_kills_group()

    def test_mutant_without_group_kill(self):
        original = SOURCE.read_text()
        mutant = original.replace('os.killpg(process.pid, signal.SIGKILL)', 'pass')
        self.assertNotEqual(original, mutant)
        with self.assertRaises(AssertionError):
            self.assert_wait_exception_kills_group(mutant)

    def test_mutant_ownership_guard(self):
        self.foreign()
        mutant = SOURCE.read_text().replace('if present is not None and present != recorded:', 'if False:')
        self.run_activation(source=mutant)
        # The preservation assertion must reject this mutant.
        with self.assertRaises(AssertionError):
            self.assertEqual(self.aeon("claude")["command"], "foreign")

    def test_mutant_other_entries_guard(self):
        mutant = SOURCE.read_text().replace('others(current, client) != others(before, client)', 'False').replace('others(after, client) == others(before, client)', 'True')
        (self.home / "mode").write_text("other")
        self.run_activation(source=mutant)
        with self.assertRaises(AssertionError):
            self.assertFalse((self.home / STATE).exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
