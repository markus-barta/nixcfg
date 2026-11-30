"""OPS-794: real evaluated activation with client-owned JSON/TOML fixtures."""
import importlib.util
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
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
SOURCE = REPO / "modules/uzumaki/aeon-mcp.py"
ASSET = re.compile(r"OPS794_ASSET_([^\n]+?)_BEGIN\n(.*?)OPS794_ASSET_\1_END", re.S)
STATE = ".local/state/inspr/aeon-mcp.json"
CLAUDE_OTHER = '"pixellab": {"command": "keep", "args": ["one"]}'
CODEX_OTHER = '[mcp_servers.playwright]\ncommand = "keep"\nargs = ["two"]\n'


def load_module(source=SOURCE):
    spec = importlib.util.spec_from_file_location("aeon_mcp", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def evaluate(enabled=None, host=False):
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


# Fake clients preserve unrelated fixture bytes, just as client-owned writers
# must preserve unrelated entries. They also model Claude's stdio defaults.
FAKE = r'''
import json, os
from pathlib import Path
import sys
import time
import tomllib
client = Path(sys.argv[0]).name
home = Path(os.environ["HOME"])
with (home / "calls").open("a") as log:
    log.write(json.dumps({"client": client, "argv": sys.argv[1:],
        "session_names": sorted(k for k in os.environ if k == "CLAUDECODE" or k.startswith(("CLAUDE_CODE_", "CODEX_"))),
        "codex_home": os.environ.get("CODEX_HOME"), "path": os.environ["PATH"],
        "stdin": sys.stdin.read()}) + "\n")
mode = (home / "mode").read_text() if (home / "mode").exists() else ""
if mode == "fail":
    sys.exit(8)
if mode == "timeout":
    time.sleep(5)
args = sys.argv[1:]
assert args[:1] == ["mcp"]
action = args[1]
if client == "claude":
    assert args[2:5] == ["--scope", "user", "aeon"]
    rest = args[5:]
    dest = home / ".claude.json"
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
        (self.home / ".codex/config.toml").write_text('theme = "keep"\n' + CODEX_OTHER)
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

    def run_activation(self, enabled=True, dry=False, source=None):
        cfg = self.cfg if enabled else self.disabled
        def materialize(match):
            path = self.assets / match[1]
            path.write_text(source if source is not None and path.suffix == ".py" else match[2])
            return shlex.quote(str(path))
        data = ASSET.sub(materialize, cfg["activation"]["data"])
        data = data.replace("/fixture/python3/bin/python3", shlex.quote(sys.executable))
        child_env = {**os.environ, "HOME": str(self.home), "CLAUDECODE": "fixture",
                     "CLAUDE_CODE_SESSION_ID": "fixture", "CODEX_THREAD_ID": "fixture", "CODEX_HOME": "/foreign"}
        child_env.pop("DRY_RUN", None)
        if dry:
            child_env["DRY_RUN"] = ""
        # Bash 3 cannot implement HM's DRY_RUN presence check; pinned HM uses Bash 5.
        bash = next((str(p) for p in Path("/nix/store").glob("*-bash-*/bin/bash") if p.is_file()), "bash")
        result = subprocess.run([bash, "-eu", "-c", data], env=child_env, capture_output=True, text=True)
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
        host = evaluate(host=True)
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
            self.assertEqual(call["session_names"], ["CODEX_HOME"] if call["client"] == "codex" else [])
            self.assertEqual(call["stdin"], "")
            self.assertEqual(call["path"], "/fixture/node/bin:/fixture/coreutils/bin")
            self.assertEqual(call["codex_home"], str(self.home / ".codex") if call["client"] == "codex" else None)
        self.assertEqual(stat.S_IMODE((self.home / STATE).stat().st_mode), 0o600)
        before = {p: p.read_bytes() for p in [self.home / ".claude.json", self.home / ".codex/config.toml", self.home / STATE]}
        self.run_activation()
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assert_other()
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
        with patch.object(m, "TIMEOUT", 0.5):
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

    def test_mutant_ownership_guard(self):
        self.foreign()
        mutant = SOURCE.read_text().replace('if present is not None and present != recorded:', 'if False:')
        self.run_activation(source=mutant)
        # The preservation assertion must reject this mutant.
        with self.assertRaises(AssertionError):
            self.assertEqual(self.aeon("claude")["command"], "foreign")

    def test_mutant_other_entries_guard(self):
        mutant = SOURCE.read_text().replace('others(current) != others(before)', 'False').replace('others(after) == others(before)', 'True')
        (self.home / "mode").write_text("other")
        self.run_activation(source=mutant)
        with self.assertRaises(AssertionError):
            self.assertFalse((self.home / STATE).exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
