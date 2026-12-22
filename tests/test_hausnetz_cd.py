"""Offline transactions and guard-removal mutants for OPS-705."""

import ast
import copy
import datetime
from contextlib import redirect_stdout, redirect_stderr
import io
import fcntl
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import re
import signal
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock


REPO = Path(__file__).resolve().parents[1]
TEMP_ROOT = os.path.realpath("/tmp")


def mutant_source(name):
    if not re.fullmatch(r"t125-mutant-[A-Za-z0-9_-]+", name):
        raise ValueError("invalid mutant source")
    resolved = os.path.realpath(Path("/tmp") / name)
    if not resolved.startswith(TEMP_ROOT + os.sep):
        raise ValueError("unsafe mutant source")
    return Path(resolved)


SOURCE = REPO / "modules/hausnetz-cd"
# Mutants are selected only by a strict basename below a fixed temporary root.
mutant = os.environ.get("HAUSNETZ_CD_SOURCE")
if mutant is not None:
    SOURCE = mutant_source(mutant)
sys.path.insert(0, str(SOURCE))
from common import (ACCEPTANCE_TIMEOUT, Manual, EXECUTOR_BUDGET, POLL_BUDGET, POLL_INTERVAL, SSH_RETRY_TIMEOUT,
                    UNIT_RUNTIME_MAX, coordinate, gate_closures, gate_g1, gate_g2, gate_g4, gate_units,
                    parse_export, prepare_result, strict_json)
from orchestrate import REMOTE, ledger, save_state, tick, validate_result
from execute import execute as execute_transaction, health
sys.path.insert(0, str(REPO / "tests/fixtures"))
import hausnetz_cd_http


def g1_refusal_reasons():
    """Collect literal Manual/require reasons through G1's local call graph.

    Include shared revision, ancestry/command, input-mask and JSON failures,
    rather than freezing only today's G1_* strings into the retry tests.
    """
    tree = ast.parse((SOURCE / "common.py").read_text())
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    pending, seen, reasons = ["gate_g1"], set(), set()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        for node in ast.walk(functions[name]):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            if node.func.id in functions:
                pending.append(node.func.id)
            index = {"require": 1, "Manual": 0}.get(node.func.id)
            if index is not None and len(node.args) > index:
                reason = node.args[index]
                if isinstance(reason, ast.Constant) and isinstance(reason.value, str):
                    reasons.add(reason.value)
    # The controller's G1 phase adds a lock agreement check and maps non-Manual
    # input exceptions, outside common.gate_g1's call graph.
    reasons.update({"expected_revision_disagrees_with_lock", "input_error"})
    return sorted(reasons)


class Fixture:
    def __init__(self, root, acceptance_recipe=True):
        root = root.resolve()
        self.root = root
        import common
        common.STATE_ROOT = str(root / "remote-state")
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        self.bin = root / "bin"
        self.bin.mkdir()
        self.env["PATH"] = str(self.bin) + os.pathsep + os.environ["PATH"]
        fake = SOURCE / "hausnetz-cd-command.py"
        if not fake.exists():
            fake = REPO / "tests/fixtures/hausnetz-cd-command.py"
        # Use this test interpreter rather than relying on an executable bit
        # or a Python selected by the developer's global PATH.
        for command in ("nix", "nix-store", "nix-env", "systemctl", "systemd-run", "curl", "ssh", "sudo",
                        "paimos", "acceptance", "bootctl", "alarm", "secondary-telegram", "switch-to-configuration", "readlink", "gh", "mbx"):
            target = self.bin / command
            target.write_text("#!" + sys.executable + "\n" + fake.read_text())
            target.chmod(0o700)
        self.auto_ack = True
        self.scenario = {}
        (root / "scenario.json").write_text("{}")
        self.hnet = root / "hausnetz"
        self.init(self.hnet)
        self.write(self.hnet / "capabilities.json", '{"connections":[],"secrets":[],"writes":[]}\n')
        self.write(self.hnet / "app", "old\n")
        self.write(self.hnet / "nix/module.nix", "{}\n")
        self.write(self.hnet / "flake.nix", "{}\n")
        self.write(self.hnet / "flake.lock", "{}\n")
        if acceptance_recipe:
            self.write(self.hnet / "justfile", "acceptance url version caps:\n    check\n")
        self.old_hnet = self.commit(self.hnet)
        self.write(self.hnet / "app", "new\n")
        self.write(self.hnet / "justfile", "acceptance url version caps:\n    check\n")
        self.new_hnet = self.commit(self.hnet)
        self.repo = root / "nixcfg"
        self.init(self.repo)
        self.pin(self.old_hnet, 1)
        self.write(self.repo / "extra.nix", "initial fixture content\n")
        self.old = self.commit(self.repo)
        self.pin(self.new_hnet, 2)
        self.new = self.commit(self.repo)
        self.old_system = root / "store/old-system"
        self.new_system = root / "store/new-system"
        self.old_version = "261123075451.0.0"
        self.new_version = "261126165633.0.0"  # hsb0 r67 readiness capture
        self.manifest_sha = hashlib.sha256((self.hnet / "capabilities.json").read_bytes()).hexdigest()
        self.executables = []
        for system, version in ((self.old_system, self.old_version), (self.new_system, self.new_version)):
            (system / "bin").mkdir(parents=True)
            (system / "bin/switch-to-configuration").symlink_to(self.bin / "switch-to-configuration")
            exe = root / "store" / ("a" * 32 + "-hausnetz-" + version) / "bin/hausnetz"
            self.write(exe, "fixture binary\n")
            self.executables.append(str(exe))
            self.write(system / "etc/systemd/system/hausnetz.service", '[Service]\nExecStart="' + str(exe) + '"\n')
        (root / "current-system").symlink_to(self.old_system)
        (root / "system-1-link").symlink_to(self.old_system)
        (root / "profile").symlink_to(root / "system-1-link")
        self.write(root / "evidence.json", json.dumps({
            "schema": "inspr.pharos.nix-deployment-evidence.v1", "source_revision": self.old}))
        self.write(root / "boot/grub/grub.cfg", 'set default="saved"\nmenuentry fixture {\n linux /kernel init=/system/init\n initrd /initrd\n}\n')
        self.write(root / "boot/grub/grubenv", "saved_entry=fixture\n")
        self.credential = root / "fixture-credential"
        self.credential.write_text("123:fixture_token\n123\n")
        self.credential.chmod(0o600)
        (root / "deploy.lock").touch(mode=0o644)
        self.executor = {
            "allow_live": True, "fixture_root": True, "state_dir": str(root / "remote-state"),
            "lock_file": str(root / "deploy.lock"), "evidence_file": str(root / "evidence.json"),
            "nixcfg_url": str(self.repo), "current_system": str(root / "current-system"),
            "system_profile": str(root / "profile"), "store_pattern": str(root / "store") + r"/[^/]+",
            "package_pattern": str(root / "store") + r"/[0-9a-z]{32}-hausnetz-([^/]+)/bin/hausnetz",
            # Health uses a logical clock in the fixture entrypoint below;
            # real_health_clock=True explicitly opts into wall time. Keep the ack
            # window generous so controller preflight can finish under load.
            "require_readyz": True, "health_timeout": 4, "boot_dir": str(root / "boot"),
            "backup_ack_timeout": 30, "telegram_file": str(self.credential),
        }
        self.orchestrator = {
            "enabled": True, "mode": "dry-run", "target": "mba@hsb0.lan",
            "release_ticket": "HNET-570", "alarm_ticket": "OPS-705",
            "nixcfg_url": str(self.repo), "hausnetz_url": str(self.hnet),
            "state_file": str(root / "local/state.json"), "fixture_root": True,
            "cache_dir": str(root / "cache"), "export_dir": str(root / "exports"),
            # OPS-705: passing runs return as soon as the executor finishes; 12 s no longer covered two 4 s health
            # timeouts (rollback-readiness cases) on loaded CI runners. Crash cases wait for this deadline, so it
            # must stay well below tick()'s subprocess timeout (36 s).
            "alarm_file": str(root / "local/alarm.json"), "poll_timeout": 24, "poll_interval": 0.02,
            "ssh_retry_timeout": 0.4, "backup_preflight_budget": 0.1, "backup_copy_budget": 0.1, "backup_ack_margin": 0.05,
            "acceptance_command": [str(self.bin / "acceptance"), "{trusted_rev}", "just", "acceptance",
                                   "{url}", "{version}", "{caps_sha256}"],
            # OPS-964: the checker gets the production budget, so a slow machine does not make it a red checker. The
            # clock stays real: a machine that stalls past poll_timeout, the backup ack window or tick()'s own limit
            # still fails a live tick. A test about the checker's deadline sets its own short one.
            "acceptance_url": "http://fixture.invalid", "acceptance_timeout": ACCEPTANCE_TIMEOUT,
            "alarm_command": [str(self.bin / "alarm")],
            "secondary_telegram_command": [str(self.bin / "ssh"), "-T", "-o", "BatchMode=yes",
                                           "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=yes",
                                           "mba@fixture-csb1", "sudo -n /run/current-system/sw/bin/hausnetz-cd-alert"],
            "mailbox_remote_file": str(root / "mbx-remote"),
            "local_mailbox_command": str(self.bin / "mbx"),
        }
        self.write(root / "mbx-remote", "host=fixture-agents\nport=2222\nuser=agents\n")
        self.executor_path = root / "execute"
        # A separate test entrypoint supplies fixture settings; production
        # entrypoints have no config override via argv or environment.
        for target, module, settings in ((self.executor_path, "execute", "execute.json"),
                                         (root / "orchestrate", "orchestrate", "orchestrate.json")):
            target.write_text("#!" + sys.executable + "\n"
                              + "import sys\n"
                              + "sys.path.insert(0, " + repr(str(SOURCE)) + ")\n"
                              + "import common\ncommon.STATE_ROOT = " + repr(str(root / "remote-state")) + "\n"
                              + "import " + module + "\n"
                              + ('''
from types import FunctionType, SimpleNamespace
real_health = execute.health
def logical_health(config, proof):
    # Wall-clock deadline tests must opt in independently of their budget.
    if config.get("real_health_clock", False):
        return real_health(config, proof)
    elapsed = 0
    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds
    clock = SimpleNamespace(monotonic=lambda: elapsed, sleep=sleep)
    health = FunctionType(real_health.__code__, dict(real_health.__globals__, time=clock))
    return health(config, proof)
execute.health = logical_health
''' if module == "execute" else "")
                              + ("sys.path.insert(0, " + repr(str(REPO / "tests/fixtures")) + ")\n"
                                 + "import hausnetz_cd_http\nhausnetz_cd_http.install(orchestrate, "
                                 + repr(str(root)) + ")\n" if module == "orchestrate" else "")
                              + module + ".CONFIG_FILE = " + repr(str(root / settings)) + "\n"
                              + module + ".main()\n")
            target.chmod(0o700)
        self.orchestrator_path = root / "orchestrate"
        self.live_state = {
            "schema": "inspr.hausnetz-cd-state.v1", "last_deployed": None,
            "failed": [], "attempted": {}, "pending": None, "reports": {}, "sequence": 0,
            "attended_remaining": 0}
        self.save()

    @staticmethod
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def git(self, repo, *args):
        result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                                text=True, timeout=10, check=False)
        if result.returncode:
            raise AssertionError(result.stderr)
        return result.stdout.strip()

    def init(self, repo):
        repo.mkdir()
        self.git(repo, "init", "--quiet", "--initial-branch=main")
        # These identities belong solely to synthetic, unshared fixture repos.
        self.git(repo, "config", "user.name", "test")
        self.git(repo, "config", "user.email", "")
        self.git(repo, "config", "commit.gpgsign", "false")
        self.git(repo, "config", "core.filemode", "true")

    def commit(self, repo):
        paths = self.git(repo, "ls-files", "--modified", "--others", "--exclude-standard").splitlines()
        self.git(repo, "add", "--", *paths)
        self.git(repo, "commit", "--quiet", "-m", "fixture")
        return self.git(repo, "rev-parse", "HEAD")

    def pin(self, rev, number):
        self.write(self.repo / "flake.nix", ' {\n  inputs = {\n    # HNET pin ' + str(number)
                   + '\n    hausnetz = {\n      url = "git+ssh://git@github.com/inspr-at/hausnetz?rev='
                   + rev + '";\n      inputs.nixpkgs.follows = "nixpkgs";\n    };\n  };\n}\n')
        node = {"inputs": {"nixpkgs": ["nixpkgs"]},
                "locked": {"type": "git", "url": "ssh://git@github.com/inspr-at/hausnetz",
                           "rev": rev, "narHash": "sha256-" + str(number) * 43 + "=",
                           "lastModified": number, "revCount": number},
                "original": {"type": "git", "url": "ssh://git@github.com/inspr-at/hausnetz", "rev": rev}}
        lock = {"nodes": {"hausnetz": node, "root": {"inputs": {"hausnetz": "hausnetz"}},
                          "nixpkgs": {"locked": {"rev": "0" * 40}}}, "root": "root", "version": 7}
        self.write(self.repo / "flake.lock", json.dumps(lock, indent=2) + "\n")
        self.write(self.repo / "hosts/hsb0/docs/RUNBOOK.md",
                   "Before\nThe private flake input is pinned to `" + rev + "`\n(`v1."
                   + str(number) + ".0`, HNET pin " + str(number) + ", release sequence " + str(number)
                   + "; OPS-705).\nAfter\n")
        self.write(self.repo / "tests/T99-hausnetz-hsb0.sh",
                   "pin = '" + rev + "'  # HNET pin " + str(number) + " (v1." + str(number)
                   + ".0); repo in inspr-at\nassert node['locked']['narHash'] == '" + node["locked"]["narHash"]
                   + "'\nassert node['locked']['lastModified'] == " + str(number)
                   + "\nassert node['locked']['revCount'] == " + str(number) + "  # release\n")

    def save(self):
        try:
            nar_hash = json.loads((self.repo / "flake.lock").read_text())["nodes"]["hausnetz"]["locked"]["narHash"]
        except (ValueError, KeyError, TypeError):
            nar_hash = "invalid"
        (self.root / "execute.json").write_text(json.dumps(self.executor))
        (self.root / "orchestrate.json").write_text(json.dumps(self.orchestrator))
        (self.root / "scenario.json").write_text(json.dumps(self.scenario))
        (self.root / "fixture.json").write_text(json.dumps({
            **self.executor, "old_system": str(self.old_system), "new_system": str(self.new_system),
            "old_rev": self.old, "new_rev": self.new, "old_hnet": self.old_hnet,
            "new_hnet": self.new_hnet, "executor": str(self.executor_path),
            "old_version": self.old_version, "new_version": self.new_version,
            "old_exe": self.executables[0], "new_exe": self.executables[1],
            "nar_hash": nar_hash, "manifest_sha": self.manifest_sha}))

    @property
    def key(self):
        return self.old_hnet + "-" + self.new_hnet

    def tick(self, mode=None, expect_ok=True, args=()):
        if mode:
            self.orchestrator["mode"] = mode
            if mode == "live" and not Path(self.orchestrator["state_file"]).exists():
                self.write(Path(self.orchestrator["state_file"]), json.dumps(self.live_state))
        self.save()
        result = subprocess.run([str(self.orchestrator_path), *args], env=self.env, capture_output=True,
                                text=True, timeout=36, check=False)
        if expect_ok and result.returncode:
            raise AssertionError(result.stderr)
        if self.auto_ack and self.orchestrator["mode"] == "live" and not args:
            state_path = Path(self.orchestrator["state_file"])
            pending = self.state().get("pending") if state_path.exists() else None
            if pending and pending.get("phase") == "awaiting_ack":
                self.write(state_path.parent / ("ack-live-" + pending["run_id"]), pending["run_id"])
                return self.tick(expect_ok=expect_ok)
        return result

    def execute(self, mode="dry-run", expect_ok=True, expected=None, version=None, manifest=None,
                running=None, token=None):
        self.save()
        self.run_id = token or "f" * 32
        result = subprocess.run([str(self.executor_path), self.new, expected or self.new_hnet, mode,
                                 version or self.new_version, manifest or self.manifest_sha,
                                 running or self.old, self.run_id],
                                env=self.env, capture_output=True, text=True, timeout=60, check=False)
        if expect_ok and result.returncode:
            raise AssertionError(result.stderr)
        return result

    def events(self, kind=None):
        path = self.root / "events"
        events = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [event for event in events if kind is None or event["kind"] == kind]

    def state(self):
        return json.loads(Path(self.orchestrator["state_file"]).read_text())

    def result(self):
        return json.loads((Path(self.executor["state_dir"]) / "results" / (self.run_id + ".json")).read_text())

    def terminal(self):
        state = self.state()
        if state["pending"]:
            details = (self.root / "executor.log").read_text()
            raise AssertionError("Executor did not finish: " + details)
        if not state["reports"]:
            raise AssertionError("No completed report for the requested deployment")
        return max(state["reports"].values(), key=lambda entry: entry["order"])["result"]

    def advance(self, path, text):
        self.write(self.repo / path, text)
        self.new = self.commit(self.repo)
        self.save()

    def stop(self):
        # Normally all children have completed. Contain a broken mutant that
        # leaves the detached fixture executor waiting for an acknowledgement.
        results = list((Path(self.executor["state_dir"]) / "results").glob("*.json"))
        if any(json.loads(path.read_text()).get("phase") == "complete" for path in results):
            return
        path = self.root / "executor.pid"
        if path.exists():
            pid = int(path.read_text())
            try:
                os.kill(pid, 15)
            except ProcessLookupError:
                pass
            for _ in range(100):
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.01)


class TestCD(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="t125-")
        self.f = Fixture(Path(self.temporary.name))
        self.http = mock.patch("orchestrate.urllib.request.build_opener",
                               side_effect=lambda *_: hausnetz_cd_http.opener(self.f.root))
        self.http.start()
        self.addCleanup(self.http.stop)

    def tearDown(self):
        self.f.stop()
        self.temporary.cleanup()

    def configure_executor(self, setup):
        entrypoint = self.f.executor_path.read_text()
        self.assertEqual(entrypoint.count("execute.main()"), 1)
        self.f.executor_path.write_text(entrypoint.replace("execute.main()", setup + "\nexecute.main()"))

    def expire_backup_wait_after_decision(self):
        # A real short timeout can finish before the controller's rejection,
        # leaving a reservation behind. Keep the wall-clock budget generous
        # for preflight; expire only the executor's ack wait after the decision.
        self.configure_executor('''
import json
import time
from pathlib import Path
from types import FunctionType, SimpleNamespace
decision = Path(common.STATE_ROOT) / ("acceptance-" + sys.argv[-1])
ack_timeout = json.loads(Path(execute.CONFIG_FILE).read_text())["backup_ack_timeout"]
wait_started = None
def ack_now():
    global wait_started
    if wait_started is None:
        wait_started = time.monotonic()
    if time.monotonic() - wait_started > ack_timeout + 1:
        message = f"fixture backup decision missing after {ack_timeout + 1}s (backup_ack_timeout={ack_timeout}s)"
        print(message, file=sys.stderr, flush=True)
        raise AssertionError(message)
    return ack_timeout + 1 if decision.is_file() else 0
ack_clock = SimpleNamespace(
    time=time.time, sleep=lambda _: time.sleep(0.01),
    monotonic=ack_now)
original = execute.execute
# Only execute()'s ack loop sees this clock. health(), await_acceptance(),
# and common helpers retain their own clocks.
execute.execute = FunctionType(original.__code__, dict(original.__globals__, time=ack_clock),
                               original.__name__, original.__defaults__, original.__closure__)
execute.execute.__kwdefaults__ = original.__kwdefaults__
''')

    def test_production_entrypoints_reject_config_override(self):
        positional = [self.f.new, self.f.new_hnet, "dry-run", self.f.new_version,
                      self.f.manifest_sha, self.f.old, "f" * 32]
        for module, args in (("execute.py", positional), ("orchestrate.py", [])):
            with self.subTest(module=module):
                result = subprocess.run(
                    [sys.executable, "-B", str(SOURCE / module), *args,
                     "--config", str(self.f.root / "execute.json")],
                    capture_output=True, text=True, timeout=10, check=False)
                self.assertEqual(result.returncode, 2)
                self.assertTrue("unrecognized arguments: --config" in result.stderr
                                or "invalid choice:" in result.stderr, result.stderr)
        self.assertFalse(self.f.events())
        self.assertFalse(Path(self.f.executor["state_dir"]).exists())

    def test_state_path_refuses_traversal_prefix_siblings_and_symlinks(self):
        from common import state_path
        state = Path(self.f.executor["state_dir"])
        state.mkdir()
        (state / "escape").symlink_to(self.f.root)
        for path in (state / "../outside", Path(str(state) + "-other/file"),
                     state / "escape/outside"):
            with self.subTest(path=path), self.assertRaises(Manual) as caught:
                state_path(path)
            self.assertEqual(str(caught.exception), "unsafe_state_path")
        self.assertEqual(state_path(state / "results" / ("f" * 32 + ".json")),
                         state / "results" / ("f" * 32 + ".json"))

    def manual(self, mode=None):
        self.f.tick(mode)
        self.assertEqual(self.f.terminal()["status"], "manual")
        self.assertFalse(self.f.events("switch"))

    def test_dry_run_success_and_limits(self):
        self.f.tick()
        result = self.f.terminal()
        self.assertEqual(result["status"], "dry-run")
        self.assertEqual(result["gates"], {"G1": "pass", "G2": "controller_evidence",
                                          "G3": "pass", "G4": "controller_evidence", "G5": "pass"})
        self.assertFalse(self.f.events("switch"))
        self.assertFalse(self.f.events("http"))
        self.assertFalse(self.f.events("telegram"))
        build = next(event for event in self.f.events("nix") if event["args"][0] == "build")["args"]
        self.assertEqual(build[build.index("--max-jobs") + 1], "1")
        self.assertEqual(build[build.index("--cores") + 1], "2")
        start = self.f.events("start")[0]["args"]
        for limit in ("--property=Nice=19", "--property=CPUQuota=200%", "--property=IOSchedulingClass=idle",
                      "--property=MemoryHigh=1G", "--property=MemoryMax=1500M",
                      "--property=RuntimeMaxSec=" + str(UNIT_RUNTIME_MAX),
                      "--property=KillMode=process", "--property=SendSIGKILL=no"):
            self.assertIn(limit, start)
        self.assertEqual(len(self.f.events("ticket")), 1)

    def test_live_success(self):
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(self.f.state()["last_deployed"], self.f.new)
        self.assertEqual(result["health"], "pass")
        self.assertEqual(result["backup"], "copied")
        self.assertEqual(Path(self.f.executor["current_system"]).resolve(), self.f.new_system)
        self.assertEqual(len(list(Path(self.f.orchestrator["export_dir"]).glob("export-*"))), 1)
        self.assertEqual(Path(self.f.executor["state_dir"]).stat().st_mode & 0o777, 0o700)
        for path in Path(self.f.executor["state_dir"]).glob("results/*.json"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        events = self.f.events()
        ack = next(i for i, event in enumerate(events) if event.get("action") == "ack")
        switch = next(i for i, event in enumerate(events) if event["kind"] == "switch")
        self.assertLess(ack, switch)

    def test_health_fail_rolls_back_recorded_system(self):
        self.f.scenario.update(health_fail=True, rollback_delay=0.2)
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["rollback"], "succeeded")
        self.assertEqual(result["rollback_health"], "pass")
        self.assertEqual(Path(self.f.executor["current_system"]).resolve(), self.f.old_system)
        self.assertEqual([event["target"] for event in self.f.events("switch")],
                         [str(self.f.new_system), str(self.f.old_system)])
        self.assertIn("auto-rollback", self.f.events("telegram")[0]["text"])
        # Only value-free messages cross the process/log boundary.
        self.assertNotIn("fixture_token", (self.f.root / "events").read_text())
        self.assertNotIn("fixture_token", (self.f.root / "executor.log").read_text())

    def test_rollback_failure_alarms_both_independent_paths(self):
        self.f.scenario.update(health_fail=True, rollback_fail=True, telegram_fail=True)
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "rollback_failed")
        self.assertTrue(Path(self.f.orchestrator["alarm_file"]).exists())
        self.assertIn("ROLLBACK FAILED", self.f.events("telegram")[0]["text"])
        self.assertIn("ROLLBACK FAILED", self.f.events("alarm")[0]["text"])
        self.assertIn("ROLLBACK FAILED", self.f.events("secondary-telegram")[0]["text"])
        self.assertEqual([e["recipient"] for e in self.f.events("mailbox")], ["mac-lead"])
        self.assertFalse(self.f.events("local-mailbox"))
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)

    def test_rollback_must_prove_old_revision(self):
        self.f.scenario.update(health_fail=True, rollback_health_fail=True)
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "rollback_failed")
        self.assertEqual(self.f.terminal()["rollback_health"], "fail")
        self.assertTrue(self.f.events("secondary-telegram"))

    def test_lock_busy_is_skip_and_can_retry(self):
        with open(self.f.executor["lock_file"], "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.f.tick()
            self.assertIsNone(self.f.state()["pending"])
            self.assertNotIn(self.f.new, self.f.state()["attempted"])
            self.assertFalse(self.f.events("nix"))
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "dry-run")

    def test_lock_busy_preserves_completed_revision(self):
        self.f.tick()
        before = self.f.terminal()
        with open(self.f.executor["lock_file"], "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertNotEqual(self.f.execute(expect_ok=False).returncode, 0)
        self.assertEqual(self.f.terminal(), before)

    def test_idempotency_same_revision_and_failed_revision(self):
        self.f.scenario["build_fail"] = True
        self.f.tick()
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])
        self.f.scenario["build_fail"] = False
        self.f.tick()
        self.assertEqual(len(self.f.events("start")), 1)
        self.assertEqual(len(self.f.events("ticket")), 1)

    def test_idempotency_success_and_executor_duplicate(self):
        self.f.tick()
        self.f.tick()
        self.assertEqual(len(self.f.events("start")), 1)
        result = self.f.execute(expect_ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len([e for e in self.f.events("nix") if e["args"][0] == "build"]), 1)

    def test_g1_compares_running_not_merge_parent(self):
        # The last commit is an eligible pin bump; an intervening unrelated
        # commit since RUNNING must nevertheless keep this deployment manual.
        self.f.git(self.f.repo, "branch", "pin", self.f.new)
        self.f.git(self.f.repo, "switch", "--quiet", "-c", "with-unrelated", self.f.old)
        self.f.write(self.f.repo / "other.nix", "{}\n")
        self.f.commit(self.f.repo)
        self.f.git(self.f.repo, "cherry-pick", "pin")
        # Point the synthetic origin's main at this new history.
        self.f.git(self.f.repo, "update-ref", "refs/heads/main", "HEAD")
        self.f.new = self.f.git(self.f.repo, "rev-parse", "HEAD")
        self.manual("live")
        self.assertFalse(self.f.events("start"))

    def test_g1_extra_file(self):
        self.f.advance("extra.nix", "{}\n")
        self.manual("live")

    def test_g1_pause_fetches_checker_and_target(self):
        import orchestrate
        self.f.advance("extra.nix", "{}\n")
        self.f.orchestrator["mode"] = "live"
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(self.f.live_state))
        self.f.save()
        clone = Path(self.f.orchestrator["cache_dir"]) / "hausnetz"
        original = orchestrate.cache_repo
        for failure, reason in ((Manual("command_unavailable_or_timeout"), "command_unavailable_or_timeout"),
                                (OSError("fixture path text"), "input_error"), (None, None)):
            def fetch(*args, **kwargs):
                if kwargs.get("worktree"):
                    self.assertEqual(args[2:], (self.f.old_hnet, self.f.new_hnet))  # checker, then target
                    # The pause is recorded and sent before this slower step.
                    self.assert_g1_retryable("G1_extra_change")
                    self.assertEqual(len(self.f.events("alarm")), 1)
                    if failure:
                        raise failure
                return original(*args, **kwargs)
            with self.subTest(reason=reason), mock.patch.dict(os.environ, self.f.env), \
                    mock.patch("orchestrate.cache_repo", side_effect=fetch), \
                    redirect_stdout(io.StringIO()) as output:
                tick(self.f.orchestrator)
                logged = [line for line in output.getvalue().splitlines() if "commits not fetched" in line]
                self.assertEqual([line.split(" reason=")[1] for line in logged], [reason] if failure else [])
                self.assertEqual(clone.exists(), failure is None)
                self.assert_g1_retryable("G1_extra_change")
                self.assert_g1_notifications("G1_extra_change", 1)
                self.assertFalse(self.f.events("prepare"))
                self.expire_g1_cache()
        for rev in (self.f.old_hnet, self.f.new_hnet):
            self.f.git(clone, "cat-file", "-e", rev + "^{commit}")

    def g1_behind(self, *, pin_extra=False, merge=True, routine=False):
        self.f.git(self.f.repo, "switch", "--quiet", "-c", "catchup", self.f.old)
        self.f.write(self.f.repo / "unrelated.nix", "{}\n")
        caught_up = self.f.commit(self.f.repo)
        if routine:
            for path in ("flake.nix", "hosts/hsb0/docs/RUNBOOK.md"):
                self.f.write(self.f.repo / path, (self.f.repo / path).read_text() + "# routine operator note\n")
            caught_up = self.f.commit(self.f.repo)
        self.f.git(self.f.repo, "switch", "--quiet", "-c", "release-pin")
        self.f.pin(self.f.new_hnet, 2)
        if routine:
            for path in ("flake.nix", "hosts/hsb0/docs/RUNBOOK.md"):
                self.f.write(self.f.repo / path, (self.f.repo / path).read_text() + "# routine operator note\n")
        if pin_extra:
            self.f.write(self.f.repo / "pin-extra.nix", "{}\n")
        self.f.new = self.f.commit(self.f.repo)
        if merge:
            self.f.git(self.f.repo, "switch", "--quiet", "catchup")
            self.f.git(self.f.repo, "merge", "--no-ff", "release-pin", "-m", "fixture pin merge")
            self.f.new = self.f.git(self.f.repo, "rev-parse", "HEAD")
        self.f.git(self.f.repo, "update-ref", "refs/heads/main", self.f.new)
        return caught_up

    def g1_refusal_tick(self, reason, mode="live"):
        self.f.orchestrator["mode"] = mode
        if mode == "live" and not Path(self.f.orchestrator["state_file"]).exists():
            self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(self.f.live_state))
        self.f.save()
        refusal = ({"return_value": (self.f.old_hnet, "0" * 40)}
                   if reason == "expected_revision_disagrees_with_lock" else
                   {"side_effect": ValueError("fixture input failure") if reason == "input_error" else Manual(reason)})
        with mock.patch.dict(os.environ, self.f.env), \
                mock.patch("orchestrate.gate_g1", **refusal) as gate:
            tick(self.f.orchestrator)
        return gate

    def expire_g1_cache(self):
        state = self.f.state()
        state["evaluated"]["at"] -= 1801
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))

    def set_running_nixcfg(self, rev):
        self.f.write(self.f.root / "evidence.json", json.dumps({
            "schema": "inspr.pharos.nix-deployment-evidence.v1", "source_revision": rev}))

    def assert_g1_retryable(self, reason):
        result = self.f.terminal()
        self.assertEqual((result["status"], result["reason"]), ("manual", reason))
        self.assertTrue(result.get("g1_retryable"))
        self.assertFalse(self.f.state()["attempted"])
        self.assertFalse(self.f.state()["failed"])
        for kind in ("attempted", "failed"):
            self.assertFalse(list(ledger(self.f.orchestrator, kind, "unused").parent.glob("*.json")))
        self.assertFalse(self.f.events("start"))

    def assert_g1_notifications(self, reason, count, running=None):
        message = ("hausnetz-cd paused: G1 " + reason + ", running " + (running or self.f.old)[:9]
                   + ", main " + self.f.new[:9] + ", expected pin " + self.f.new_hnet[:9]
                   + "; operator: RUNBOOK §catch-up")
        for route in ("alarm", "secondary-telegram", "ticket"):
            events = self.f.events(route)
            self.assertEqual(len(events), count, route)
            self.assertEqual(events[-1]["text"], message, route)
        self.assertEqual(len(self.f.events("mailbox")), count)
        self.assertEqual(len(self.f.state()["g1_paused_alarmed"]), count)
        self.assertNotIn("catchup_target", self.f.terminal())
        self.assertNotIn("release_commit", self.f.terminal())

    def test_g1_refusals_retryable_table(self):
        # Exercise the real tick/finish/report/queued-alarm path for EVERY
        # source-derived reason. The only substitution is G1's refusal itself.
        for count, reason in enumerate(g1_refusal_reasons(), 1):
            with self.subTest(reason=reason):
                if count > 1:
                    self.expire_g1_cache()
                self.g1_refusal_tick(reason).assert_called_once()
                self.assert_g1_retryable(reason)
                self.assert_g1_notifications(reason, count)
                generation_reads = len([e for e in self.f.events("ssh") if e["action"] == "generation"])
                for _ in range(3):
                    self.g1_refusal_tick(reason).assert_not_called()
                # Restart in a new process: unchanged pairs stay quiet before G1.
                self.f.tick()
                self.assert_g1_notifications(reason, count)
                self.assertEqual(len([e for e in self.f.events("ssh") if e["action"] == "generation"]),
                                 generation_reads)
                # Re-evaluation after cache expiry must still deduplicate.
                self.expire_g1_cache()
                self.g1_refusal_tick(reason).assert_called_once()
                self.assert_g1_retryable(reason)
                self.assert_g1_notifications(reason, count)

    def test_g1_alarm_key_parts_table(self):
        start = time.time()
        reason, running = "G1_extra_change", self.f.old
        since = datetime.datetime.fromtimestamp(start, datetime.timezone.utc).isoformat(timespec="seconds")
        # Counts include first alarms and reminders. Each row reloads state;
        # a separate controller process restarts immediately after every row.
        rows = (
            ("first", 0, 1), ("same", 1, 1), ("main", 2, 1),
            ("early", 86399, 1), ("reminder", 86400, 2),
            ("same reminder", 86401, 2), ("reason", 86402, 3),
            ("pin", 86403, 4), ("running", 86404, 5),
        )
        for action, seconds, count in rows:
            with self.subTest(action=action):
                if action == "main":
                    # A merge adds one first-parent commit, even though its PR
                    # branch has two commits. Count only main's first parents.
                    self.f.git(self.f.repo, "switch", "--quiet", "-c", "reminder-pr")
                    for number in range(2):
                        self.f.git(self.f.repo, "commit", "--quiet", "--allow-empty", "-m", str(number))
                    self.f.git(self.f.repo, "switch", "--quiet", "main")
                    self.f.git(self.f.repo, "merge", "--no-ff", "reminder-pr", "-m", "main merge")
                    self.f.new = self.f.git(self.f.repo, "rev-parse", "HEAD")
                elif action == "reason":
                    reason = "G1_flake_scope"
                    self.expire_g1_cache()
                elif action == "pin":
                    self.f.new_hnet = "e" * 40
                    self.f.pin(self.f.new_hnet, 3)
                    self.f.new = self.f.commit(self.f.repo)
                elif action == "running":
                    running = self.f.git(self.f.repo, "commit-tree", self.f.old + "^{tree}",
                                         "-p", self.f.old, "-m", "new running")
                    self.set_running_nixcfg(running)
                with mock.patch("orchestrate.time.time", return_value=start + seconds):
                    self.g1_refusal_tick(reason)
                for route in ("alarm", "secondary-telegram", "ticket"):
                    self.assertEqual(len(self.f.events(route)), count, route)
                if action in {"reminder", "same reminder"}:
                    message = ("hausnetz-cd still paused since " + since + ": G1 " + reason
                               + ", main moved 1 commits since; running " + running[:9]
                               + ", expected pin " + self.f.new_hnet[:9] + "; operator: RUNBOOK §catch-up")
                    for route in ("alarm", "secondary-telegram", "ticket"):
                        self.assertEqual(self.f.events(route)[-1]["text"], message)
                elif action in {"first", "reason", "pin", "running"}:
                    message = ("hausnetz-cd paused: G1 " + reason + ", running " + running[:9]
                               + ", main " + self.f.new[:9] + ", expected pin " + self.f.new_hnet[:9]
                               + "; operator: RUNBOOK §catch-up")
                    self.assertEqual(self.f.events("alarm")[-1]["text"], message)
                self.f.tick()
                self.assertEqual(len(self.f.events("alarm")), count)
                self.assertEqual(len(self.f.events("ticket")), count)
        self.assertEqual(len(self.f.state()["g1_paused_alarmed"]), 4)

    def test_g1_reminders_repeat_only_after_24h_table(self):
        start = time.time()
        for seconds, count in ((0, 1), (86400, 2), (86401, 2), (172799, 2),
                               (172800, 3), (259199, 3), (259200, 4)):
            with self.subTest(seconds=seconds), mock.patch("orchestrate.time.time", return_value=start + seconds):
                self.g1_refusal_tick("G1_extra_change")
                self.assertEqual(len(self.f.events("alarm")), count)
                self.assertEqual(len(self.f.events("ticket")), count)
                if count > 1:
                    self.assertIn("main moved 0 commits since", self.f.events("alarm")[-1]["text"])

    def test_g1_dry_run_refusal_output_only_table(self):
        start = time.time()
        for trial in (False, True):
            for seconds in (0, 86400, 172800):
                with self.subTest(trial=trial, seconds=seconds), \
                        mock.patch("orchestrate.time.time", return_value=start + seconds):
                    self.f.orchestrator["manual_dry_run"] = trial
                    self.g1_refusal_tick("G1_extra_change", mode="dry-run")
                    for route in ("alarm", "secondary-telegram", "ticket", "mailbox"):
                        self.assertFalse(self.f.events(route))
                    state_path = Path(self.f.orchestrator["state_file"])
                    state = self.f.state() if state_path.exists() else {}
                    for name in ("g1_paused_alarmed", "pending_alarms", "reports", "attempted", "failed"):
                        self.assertFalse(state.get(name), name)
                    for kind in ("alarms", "outbox", "attempted", "failed"):
                        self.assertFalse(list(ledger(self.f.orchestrator, kind, "unused").parent.glob("*.json")))
        self.f.orchestrator.pop("manual_dry_run", None)
        self.g1_refusal_tick("G1_extra_change")
        self.assert_g1_notifications("G1_extra_change", 1)

    def test_g1_dry_run_refusal_saves_recovery_and_cache(self):
        start = time.time()
        state = copy.deepcopy(self.f.live_state)
        state["pre_pair_failure"] = {"since": start - 6 * 3600, "alarmed": False}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        with mock.patch("orchestrate.time.time", return_value=start):
            self.g1_refusal_tick("G1_extra_change", mode="dry-run").assert_called_once()
            self.assertNotIn("pre_pair_failure", self.f.state())
            self.assertEqual(self.f.state()["evaluated"]["main"], self.f.new)
            self.assertEqual(self.f.state()["evaluated"]["running"], self.f.old)
            for _ in range(3):
                self.g1_refusal_tick("G1_extra_change", mode="dry-run").assert_not_called()
        self.assertEqual(len([e for e in self.f.events("ssh") if e["action"] == "generation"]), 1)
        # A later source outage starts a fresh six-hour window.
        with mock.patch.dict(os.environ, self.f.env), \
                mock.patch("orchestrate.time.time", return_value=start + 1), \
                mock.patch("orchestrate.cache_repo", side_effect=Manual("command_failed")):
            tick(self.f.orchestrator)
        self.assertEqual(self.f.state()["pre_pair_failure"]["since"], start + 1)
        self.assertFalse(self.f.state()["pre_pair_failure"]["alarmed"])
        for route in ("alarm", "secondary-telegram", "ticket", "mailbox"):
            self.assertFalse(self.f.events(route), route)
        for name in ("g1_paused_alarmed", "pending_alarms", "reports", "attempted", "failed"):
            self.assertFalse(self.f.state().get(name), name)

    def test_g1_reminder_count_bounded_and_failure_table(self):
        import orchestrate
        for output, failure, expected in (("a\n" * 1000, None, "1000"),
                                          ("a\n" * 1001, None, "1000+"),
                                          ("", Manual("command_failed"), "?"),
                                          ("", Manual("command_unavailable_or_timeout"), "?"),
                                          ("", OSError("fixture git unavailable"), "?")):
            with self.subTest(expected=expected), mock.patch("orchestrate.run", return_value=output,
                                                            side_effect=failure) as command:
                self.assertEqual(orchestrate.g1_main_moved(self.f.orchestrator, self.f.old, self.f.new), expected)
                args = command.call_args.args[1]
                self.assertIn("--first-parent", args)
                self.assertIn("--max-count=1001", args)
                self.assertEqual(command.call_args.kwargs["timeout"], 2)
        start = time.time()
        with mock.patch("orchestrate.time.time", return_value=start):
            self.g1_refusal_tick("G1_extra_change")
        with mock.patch("orchestrate.time.time", return_value=start + 86400), \
                mock.patch("orchestrate.g1_main_moved", return_value="?"):
            self.g1_refusal_tick("G1_extra_change")
        self.assertIn("main moved ? commits since", self.f.events("alarm")[-1]["text"])
        self.assertEqual(len(self.f.events("ticket")), 2)

    def test_g1_queued_notifications_suppressed_table(self):
        import orchestrate
        start = time.time()
        with mock.patch("orchestrate.time.time", return_value=start):
            self.g1_refusal_tick("G1_extra_change")
        # Reserve a reminder and its ticket line, then crash before either send.
        real_report = orchestrate.report
        def crash_on_reminder(config, state, key):
            if state["reports"][key]["result"].get("g1_reminder"):
                raise RuntimeError("fixture restart")
            return real_report(config, state, key)
        with mock.patch("orchestrate.time.time", return_value=start + 86400), \
                mock.patch("orchestrate.report", side_effect=crash_on_reminder):
            with self.assertRaisesRegex(RuntimeError, "fixture restart"):
                self.g1_refusal_tick("G1_extra_change")
        saved = self.f.state()
        self.assertEqual(len(saved["pending_alarms"]), 1)
        for path in ("operator_stop", "unknown", "off", "dry-run", "trial"):
            with self.subTest(path=path):
                state, config = copy.deepcopy(saved), dict(self.f.orchestrator)
                if path == "operator_stop":
                    state["operator_stop"] = {"operator": True}
                elif path == "unknown":
                    state["disabled"] = {"reason": "remote_result_unknown"}
                elif path == "dry-run":
                    config["mode"] = "dry-run"
                elif path == "trial":
                    config["manual_dry_run"] = True
                marker = {"operator": True} if path == "off" else None
                with mock.patch("orchestrate.read_disable", return_value=marker), \
                        mock.patch("orchestrate.alarm") as alarm, mock.patch("orchestrate.comment") as comment:
                    orchestrate.deliver_alarms(config, state)
                    for key in state["reports"]:
                        orchestrate.report(config, state, key)
                    alarm.assert_not_called()
                    comment.assert_not_called()
                    self.assertEqual(state["pending_alarms"], saved["pending_alarms"])
        # Reload the reserved state in a separate process. The reminder keeps
        # its first timestamp and stable ID; only one ticket and alarm go out.
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(saved))
        self.f.tick()
        self.f.tick()
        for route in ("alarm", "secondary-telegram", "ticket"):
            self.assertEqual(len(self.f.events(route)), 2, route)
        reminder = next(e for e in self.f.state()["reports"].values() if e["result"].get("g1_reminder"))
        result = reminder["result"]
        self.assertEqual(result["g1_episode"]["first_main"], self.f.new)
        self.assertEqual(result["g1_episode"]["last_reminder_at"], start + 86400)
        receipt = ledger(self.f.orchestrator, "alarms", result["g1_alarm_key"])
        self.assertEqual(json.loads(receipt.read_text())["g1_episode"], result["g1_episode"])
        alarm_result = json.loads(Path(self.f.orchestrator["alarm_file"]).read_text())["result"]
        reminder_id = alarm_result["alarm_id"]
        self.assertTrue(reminder_id.startswith(result["g1_alarm_key"] + "-reminder-"))
        receipt_data = json.loads(ledger(self.f.orchestrator, "alarms", reminder_id).read_text())
        self.assertEqual(receipt_data["alarm_id"], reminder_id)

    def test_g1_reminder_receipt_survives_marker_pruning(self):
        start = time.time()
        for seconds in (0, 86400):
            with mock.patch("orchestrate.time.time", return_value=start + seconds):
                self.g1_refusal_tick("G1_extra_change")
        state = self.f.state()
        # A pruned marker must recover both the first timestamp/main and the
        # most recent reminder time from the durable receipt.
        state["g1_paused_alarmed"] = {}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        for seconds, count in ((86401, 2), (172799, 2), (172800, 3)):
            with self.subTest(seconds=seconds), mock.patch("orchestrate.time.time", return_value=start + seconds):
                self.g1_refusal_tick("G1_extra_change")
                self.assertEqual(len(self.f.events("alarm")), count)
                self.assertEqual(len(self.f.events("ticket")), count)

    def test_g1_unreadable_receipt_defers_reminder(self):
        start = time.time()
        with mock.patch("orchestrate.time.time", return_value=start):
            self.g1_refusal_tick("G1_extra_change")
        state = self.f.state()
        key = next(iter(state["g1_paused_alarmed"]))
        receipt = ledger(self.f.orchestrator, "alarms", key)
        state["g1_paused_alarmed"] = {}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        read_bytes = Path.read_bytes
        def unreadable(path):
            if path == receipt:
                raise PermissionError("fixture receipt unavailable")
            return read_bytes(path)
        with mock.patch("orchestrate.time.time", return_value=start + 86400), \
                mock.patch.object(Path, "read_bytes", unreadable):
            self.g1_refusal_tick("G1_extra_change").assert_called_once()
            self.g1_refusal_tick("G1_extra_change").assert_not_called()
        for route in ("alarm", "secondary-telegram", "ticket"):
            self.assertEqual(len(self.f.events(route)), 1, route)
        self.assertFalse(self.f.state().get("pending_alarms"))
        self.assertFalse(self.f.state()["g1_paused_alarmed"])
        with mock.patch("orchestrate.time.time", return_value=start + 86400 + 1801):
            self.g1_refusal_tick("G1_extra_change").assert_called_once()
        self.assertEqual(len(self.f.events("alarm")), 2)

    def test_g1_same_release_resumes_table(self):
        for reason in g1_refusal_reasons():
            with self.subTest(reason=reason), tempfile.TemporaryDirectory(prefix="t125-g1-resume-") as temporary:
                fixture = Fixture(Path(temporary))
                with mock.patch.object(self, "f", fixture):
                    try:
                        target = self.g1_behind(routine=True)
                        self.f.orchestrator["mode"] = "live"
                        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(self.f.live_state))
                        self.g1_refusal_tick(reason)
                        self.assert_g1_retryable(reason)
                        self.assert_g1_notifications(reason, 1)
                        # The HUMAN supplies new running evidence. Ordinary G1
                        # must pass from there; no catch-up plan executes code.
                        self.assertEqual(gate_g1(self.f.repo, target, self.f.new),
                                         (self.f.old_hnet, self.f.new_hnet))
                        self.set_running_nixcfg(target)
                        self.f.old = target
                        self.f.tick("live")
                        self.assertEqual(self.f.terminal()["gates"]["G1"], "pass")
                        self.assertEqual(self.f.terminal()["status"], "succeeded")
                        self.assertEqual(len(self.f.events("start")), 1)
                        self.assertEqual(len(self.f.events("alarm")), 1)
                        self.assertEqual(len(self.f.events("ticket")), 2)
                    finally:
                        fixture.stop()

    def test_g1_real_refusals_remain_strict_and_retryable(self):
        # Real history shapes, with no mocked G1: before/after-pin changes and
        # extras bundled into either merge or squash releases all stay paused.
        for variant in ("before", "after", "squash_extra", "merge_extra", "pin_files_only"):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory(prefix="t125-g1-real-") as temporary:
                fixture = Fixture(Path(temporary))
                with mock.patch.object(self, "f", fixture):
                    try:
                        if variant == "pin_files_only":
                            path = "flake.nix"
                            self.f.advance(path, (self.f.repo / path).read_text() + "# unrelated note\n")
                        else:
                            self.g1_behind(pin_extra=variant.endswith("extra"), merge=variant != "squash_extra")
                            if variant == "after":
                                self.f.advance("post-pin.nix", "{}\n")
                        self.f.git(self.f.repo, "update-ref", "refs/heads/main", self.f.new)
                        with self.assertRaises(Manual) as refusal:
                            gate_g1(self.f.repo, self.f.old, self.f.new)
                        reason = str(refusal.exception)
                        self.f.tick("live")
                        self.assert_g1_retryable(reason)
                        self.assert_g1_notifications(reason, 1)
                        self.expire_g1_cache()
                        self.f.tick()
                        self.assert_g1_notifications(reason, 1)
                    finally:
                        fixture.stop()

    def test_g1_marker_saved_before_delivery_and_restart(self):
        self.g1_behind()
        self.f.orchestrator["mode"] = "live"
        import orchestrate
        real_report, real_deliver = orchestrate.report, orchestrate.deliver_alarms
        observed = []
        def inspect_saved(config, state, *args):
            if not state.get("g1_paused_alarmed"):
                return
            disk = json.loads(Path(config["state_file"]).read_text())
            self.assertEqual(disk["g1_paused_alarmed"], state["g1_paused_alarmed"])
            self.assertTrue(disk["pending_alarms"])
            self.assertTrue(disk["reports"])
            observed.append(True)
        def report_saved(config, state, key):
            inspect_saved(config, state)
            return real_report(config, state, key)
        def crash_before_alarm(config, state):
            inspect_saved(config, state)
            if state.get("g1_paused_alarmed"):
                raise RuntimeError("simulated restart before delivery")
            return real_deliver(config, state)
        self.f.save()
        with mock.patch.dict(os.environ, self.f.env), \
                mock.patch("orchestrate.report", side_effect=report_saved), \
                mock.patch("orchestrate.deliver_alarms", side_effect=crash_before_alarm):
            with self.assertRaisesRegex(RuntimeError, "simulated restart"):
                tick(self.f.orchestrator)
        self.assertGreaterEqual(len(observed), 2)
        self.assertEqual(len(self.f.events("ticket")), 1)
        self.assertFalse(self.f.events("alarm"))
        self.f.tick()
        self.assert_g1_retryable("G1_extra_change")
        self.assert_g1_notifications("G1_extra_change", 1)
        self.expire_g1_cache()
        self.f.tick()
        self.assert_g1_notifications("G1_extra_change", 1)

    def test_g1_markers_prune_oldest_keys(self):
        self.g1_refusal_tick("G1_extra_change")
        state = self.f.state()
        original = next(iter(state["g1_paused_alarmed"]))
        state["sequence"] = 251
        state["g1_paused_alarmed"].update({"old-" + str(n): n for n in range(2, 252)})
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.expire_g1_cache()
        self.g1_refusal_tick("G1_flake_scope")
        markers = self.f.state()["g1_paused_alarmed"]
        self.assertEqual(len(markers), 200)
        self.assertNotIn(original, markers)
        self.assertNotIn("old-52", markers)
        self.assertIn("old-53", markers)
        self.assertIn(252, [v["order"] if isinstance(v, dict) else v for v in markers.values()])
        # The existing durable alarm receipt still owns an evicted key. A
        # return to it must not create a ticket without a corresponding alarm.
        self.expire_g1_cache()
        self.g1_refusal_tick("G1_extra_change")
        self.assertEqual(len(self.f.events("alarm")), 2)
        self.assertEqual(len(self.f.events("ticket")), 2)
        self.assertEqual(len(self.f.state()["g1_paused_alarmed"]), 200)

    def test_g1_same_file_extra_line(self):
        path = self.f.repo / "flake.nix"
        self.f.advance("flake.nix", path.read_text().replace('follows = "nixpkgs"', 'follows = "evil"'))
        self.manual("live")

    def test_g1_lock_other_node(self):
        text = (self.f.repo / "flake.lock").read_text().replace('"0' + "0" * 39 + '"', '"1' + "0" * 39 + '"')
        self.f.advance("flake.lock", text)
        self.manual("live")

    def test_g1_docs_and_tests_not_whole_file_allowlisted(self):
        for path in ("hosts/hsb0/docs/RUNBOOK.md", "tests/T99-hausnetz-hsb0.sh"):
            with self.subTest(path=path):
                original = (self.f.repo / path).read_text()
                self.f.advance(path, original + "extra operation\n")
                with self.assertRaises(Manual):
                    gate_g1(self.f.repo, self.f.old, self.f.new)

    def test_g1_mode_change_rejected(self):
        (self.f.repo / "flake.nix").chmod(0o755)
        self.f.new = self.f.commit(self.f.repo)
        self.manual("live")

    def test_g2_app_unavailable(self):
        self.f.scenario["prepare_missing"] = True
        self.manual()
        self.assertFalse(self.f.events("start"))

    def test_g2_manifest_missing(self):
        self.f.scenario["prepare"] = {"problems": ["manifest_missing"]}
        self.manual()

    def test_g2_changed_manifest(self):
        self.f.write(self.f.hnet / "capabilities.json", '{"writes":["new"]}\n')
        self.f.new_hnet = self.f.commit(self.f.hnet)
        self.f.pin(self.f.new_hnet, 3)
        self.f.new = self.f.commit(self.f.repo)
        self.manual()

    def test_g2_manifest_must_be_byte_identical(self):
        path = self.f.hnet / "capabilities.json"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        self.f.new_hnet = self.f.commit(self.f.hnet)
        self.f.pin(self.f.new_hnet, 3)
        self.f.new = self.f.commit(self.f.repo)
        self.manual()

    def test_executor_rechecks_gates(self):
        self.f.advance("extra.nix", "{}\n")
        self.f.execute()
        self.assertEqual(self.f.result()["status"], "manual")
        self.assertFalse(self.f.events("nix"))

    def test_g3_extra_unit_on_stderr(self):
        self.f.scenario["extra_unit"] = True
        self.manual()
        self.assertEqual(self.f.terminal()["gates"]["G3"], "manual")

    def test_g3_extra_closure(self):
        self.f.scenario["extra_closure"] = True
        self.manual()

    def test_g3_unknown_output_and_hausnetz_required(self):
        self.f.scenario["activation"] = "activation succeeded; unknown semantics"
        self.manual()

    def test_readyz_flag_false_prevents_live(self):
        self.f.executor["require_readyz"] = False
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "manual")
        self.assertFalse(self.f.events("switch"))

    def test_unit_unreadable_prevents_live(self):
        (self.f.old_system / "etc/systemd/system/hausnetz.service").write_text("[Service]\n")
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "manual")
        self.assertFalse(self.f.events("switch"))

    def test_bare_200_is_not_revision_health(self):
        self.f.scenario["bare_200"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")
        self.assertEqual(Path(self.f.executor["current_system"]).resolve(), self.f.old_system)

    def test_http_redirect_is_manual(self):
        self.f.scenario["http_status"] = 302
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "manual")
        self.assertFalse(self.f.events("switch"))

    def test_missing_runtime_credential_is_manual(self):
        self.f.executor["telegram_file"] = str(self.f.root / "not-provisioned")
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "manual")
        self.assertFalse(self.f.events("switch"))

    def test_bad_backup_prevents_switch(self):
        self.f.scenario["bad_export"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "manual")
        self.assertFalse(self.f.events("switch"))

    def test_zip_backup_live_success_and_retention(self):
        directory = Path(self.f.orchestrator["export_dir"])
        directory.mkdir()
        for index in range(23):
            path = directory / ("export-" + format(index, "040x") + ".json")
            path.write_text("{}")
            os.utime(path, (index, index))
        (directory / "unowned").write_text("retain")
        self.f.scenario["zip_export"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertEqual(len(list(directory.glob("export-*"))), 20)
        self.assertTrue((directory / "unowned").exists())
        self.assertEqual(len(list(directory.glob("*.zip"))), 1)

    def test_export_copy_ack_required(self):
        self.f.executor["backup_ack_timeout"] = 0.01
        state = Path(self.f.executor["state_dir"])
        self.f.write(state / ("ack-live-" + "f" * 32), "f" * 32)
        self.f.write(state / ("acceptance-" + "f" * 32), "pass")
        self.f.execute("live")
        self.assertEqual(self.f.result()["status"], "manual")
        self.assertFalse(self.f.events("switch"))
        self.assertEqual(self.f.result()["reason"], "backup_copy_not_acknowledged")

    def test_live_disabled_on_host(self):
        self.f.executor["allow_live"] = False
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "manual")
        self.assertFalse(self.f.events("nix"))
        self.assertFalse(self.f.events("switch"))

    def test_live_disabled_is_retryable_with_one_alarm(self):
        self.f.executor["allow_live"] = False
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["reason"], "live_disabled")
        self.assertFalse(self.f.state()["failed"])
        self.assertFalse(self.f.state()["attempted"])
        self.assertNotIn("disabled", self.f.state())
        state = self.f.state()
        state["evaluated"]["at"] -= 1801
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.tick()
        self.assertFalse(self.f.state()["failed"])
        self.assertEqual(len([e for e in self.f.events("mailbox") if "EXECUTOR LIVE DISABLED" in e["text"]]), 1)
        self.f.executor["allow_live"] = True
        state = self.f.state()
        state["evaluated"]["at"] -= 1801
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")

    def test_missing_independent_alert_refuses_live(self):
        self.f.orchestrator["secondary_telegram_command"] = []
        self.assertNotEqual(self.f.tick("live", expect_ok=False).returncode, 0)
        self.assertFalse(self.f.events("ssh"))

    def test_disabled_agent_has_no_effect(self):
        self.f.orchestrator["enabled"] = False
        self.f.tick()
        self.assertFalse(self.f.events())
        self.assertFalse(Path(self.f.orchestrator["state_file"]).exists())

    def test_ticket_outbox_does_not_repeat_executor(self):
        self.f.scenario["ticket_fail"] = True
        self.f.tick()
        self.assertFalse(self.f.state()["reports"][self.f.key]["ticket"])
        self.f.scenario["ticket_fail"] = False
        self.f.tick()
        self.assertTrue(self.f.state()["reports"][self.f.key]["ticket"])
        self.assertEqual(len(self.f.events("start")), 1)

    def test_uncertain_start_is_never_restarted(self):
        self.f.scenario["ssh_fail"] = "start"
        self.f.tick()
        self.assertIsNone(self.f.state()["pending"])
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])
        self.assertFalse(Path(self.f.orchestrator["alarm_file"]).exists())
        self.f.scenario["ssh_fail"] = None
        self.f.tick()
        self.assertEqual(len([e for e in self.f.events("ssh") if e["action"] == "start"]), 1)
        self.assertFalse(self.f.events("switch"))

    def test_lost_live_status_uses_independent_alarm(self):
        self.f.scenario["ssh_fail"] = "start"
        self.f.tick("live")
        self.assertIsNone(self.f.state()["pending"])
        self.assertTrue(self.f.events("alarm"))
        self.assertIn("ROLLBACK STATUS UNKNOWN", self.f.events("secondary-telegram")[0]["text"])
        self.assertFalse(self.f.events("switch"))
        self.f.tick("live")
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)

    def test_missing_running_evidence_retries_silently(self):
        Path(self.f.executor["evidence_file"]).write_text('{}')
        self.f.tick()
        self.assertFalse(self.f.events("ticket"))
        self.assertFalse(self.f.events("start"))
        self.assertIn("pre_pair_failure", self.f.state())
        self.assert_no_delivery()

    def test_partial_switch_failure_recovers(self):
        self.f.scenario["partial_switch_fail"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")
        self.assertEqual(Path(self.f.executor["current_system"]).resolve(), self.f.old_system)

    def test_stale_system_evidence_recovers(self):
        self.f.scenario["stale_evidence"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")

    def test_invalid_json_and_archive_fail_closed(self):
        for data in (b"", b"null", b"{}", b"{broken", b"PKbroken"):
            with self.subTest(data=data), self.assertRaises(Manual):
                parse_export(data)
        with self.assertRaises(Manual):
            strict_json('{"a":1,"a":2}')

    def test_g1_real_worktree_shape_executable_test(self):
        # Copy the real four inputs AND their modes, rather than reducing the
        # executable T99 to a non-executable synthetic file again.
        paths = ("flake.nix", "flake.lock", "hosts/hsb0/docs/RUNBOOK.md", "tests/T99-hausnetz-hsb0.sh")
        for path in paths:
            shutil.copy2(REPO / path, self.f.repo / path)
        old = self.f.commit(self.f.repo)
        lock = json.loads((self.f.repo / "flake.lock").read_text())
        node = lock["nodes"]["hausnetz"]["locked"]
        replacements = [(node["rev"], "a" * 40), (node["narHash"], "sha256-" + "B" * 43 + "=")]
        replacements += [(str(node[k]), str(node[k] + 1)) for k in ("lastModified", "revCount")]
        for path in paths:
            text = (self.f.repo / path).read_text()
            if path == "flake.lock":
                # OPS-710: short values such as revCount 1789 also occur inside other
                # nodes' timestamps, so bump them only inside the hausnetz node.
                start = text.index('"hausnetz": {', text.index('"nodes": {'))
                depth, end = 0, start
                for end in range(text.index("{", start), len(text)):
                    depth += {"{": 1, "}": -1}.get(text[end], 0)
                    if depth == 0:
                        break
                block = text[start:end + 1]
                for before, after in replacements:
                    block = block.replace(before, after)
                text = text[:start] + block + text[end + 1:]
            else:
                # OPS-711: never replace a bare number across a whole document
                # (revCount 1800 also occurs in an unrelated RUNBOOK image tag).
                # The 40-hex rev and the narHash are unique, except in flake.nix: hsb8
                # may have the same release pinned (OPS-1139), so only the hausnetz
                # input changes there. The integers only change on T99's own
                # assertion lines.
                start = text.index("\n    hausnetz = {\n") if path == "flake.nix" else 0
                for before, after in replacements[:2]:
                    limit = 1 if path == "flake.nix" else -1
                    text = text[:start] + text[start:].replace(before, after, limit)
                for key, (before, after) in zip(("lastModified", "revCount"), replacements[2:]):
                    text = re.sub(r"(\['" + key + r"'\] == )" + before + r"\b", r"\g<1>" + after, text)
            (self.f.repo / path).write_text(text)
        new = self.f.commit(self.f.repo)
        self.assertEqual(self.f.git(self.f.repo, "ls-tree", new, "--", paths[-1]).split()[0], "100755")
        self.assertEqual(gate_g1(self.f.repo, old, new), (node["rev"], "a" * 40))

    def test_g1_real_pin66_merge(self):
        merge = self.f.git(REPO, "rev-parse", "5332600d1")
        parent = self.f.git(REPO, "rev-parse", merge + "^1")
        before, after = gate_g1(REPO, parent, merge)
        self.assertNotEqual(before, after)

    def test_unchanged_running_pin_is_silent(self):
        self.f.pin(self.f.old_hnet, 3)
        self.f.advance("unrelated.nix", "{}\n")
        self.f.tick("live")
        self.f.tick()
        for route in ("alarm", "secondary-telegram", "mailbox", "ticket"):
            self.assertFalse(self.f.events(route), route)
        self.assertFalse(self.f.state().get("g1_paused_alarmed"))
        self.assertFalse(self.f.events("start"))
        self.assertIn("evaluated", self.f.state())
        self.assert_no_delivery()

    def test_attempted_pair_not_nixcfg_revision(self):
        self.f.tick()
        self.f.pin(self.f.new_hnet, 3)
        self.f.new = self.f.commit(self.f.repo)
        self.f.tick()
        self.assertEqual(len(self.f.events("start")), 1)
        self.assertEqual(len(self.f.events("ticket")), 1)

    def assert_corrupt_attempt_blocks_tick(self):
        diagnostic = "hausnetz-cd: attempt history malformed or unreadable; pair blocked; use --clear-failed after inspection\n"
        for later_main in (False, True):
            if later_main:
                pin = json.loads((self.f.repo / "flake.lock").read_text())["nodes"]["hausnetz"]["locked"]
                self.f.pin(self.f.new_hnet, 4 if pin["lastModified"] == 3 else 3)
                self.f.new = self.f.commit(self.f.repo)
            output = self.f.tick("live")
            self.assertEqual(output.stdout, diagnostic)
            self.assertEqual(output.stderr, "")
            state = self.f.state()
            self.assertEqual(state["evaluated"]["main"], self.f.new)
            self.assertIsNone(state["pending"])
            self.assertEqual(state["reports"], {})
            events = self.f.events()
            self.assertEqual([e["action"] for e in events if e["kind"] == "ssh"][-2:],
                             ["evidence", "generation"])
            for _ in range(2):
                output = self.f.tick()
                self.assertEqual(output.stdout, "")
                self.assertEqual(output.stderr, "")
                self.assertEqual(self.f.events(), events)
            # Normal cache expiry must also remain pair-wide and alarm-free.
            state = self.f.state()
            state["evaluated"]["at"] = 0
            self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
            self.assertEqual(self.f.tick().stdout, diagnostic)
            self.assertEqual(len(self.f.events("ssh")), len([e for e in events if e["kind"] == "ssh"]) + 2)
        self.assertFalse(self.f.events("start"))
        self.assertFalse(self.f.events("switch"))
        self.assertFalse(self.f.events("mailbox"))
        self.assertFalse(self.f.events("secondary-telegram"))

    def test_malformed_attempt_blocks_cached_tick(self):
        state = copy.deepcopy(self.f.live_state)
        state["attempted"][self.f.key] = {"order": 1, "nixcfg_rev": None}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.assert_corrupt_attempt_blocks_tick()

    def test_malformed_attempt_history_blocks_cached_tick_and_clear_recovers(self):
        malformed = ["", '{"nixcfg_rev":', [], None, {},
                     {"nixcfg_rev": ""}, {"nixcfg_rev": "private-invalid-revision"},
                     {"nixcfg_rev": None}, {"nixcfg_rev": 7}, {"nixcfg_rev": []},
                     {"nixcfg_rev": self.f.old, "order": None}]
        path = ledger(self.f.orchestrator, "attempted", self.f.key)
        for location in ("state", "ledger"):
            for entry in malformed:
                with self.subTest(location=location, entry=entry):
                    state = copy.deepcopy(self.f.live_state)
                    state["attended_remaining"] = 3
                    if location == "state":
                        state["attempted"][self.f.key] = entry
                    else:
                        self.f.write(path, json.dumps(entry))
                    self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
                    self.assert_corrupt_attempt_blocks_tick()
                    self.f.tick(args=("--clear-failed", self.f.new_hnet, "--reason", "inspected corrupt attempt"))
                    self.assertNotIn(self.f.key, self.f.state()["attempted"])
                    self.assertFalse(path.exists())
                    self.assertNotIn("evaluated", self.f.state())
        # A ledger may also be empty, truncated, or not UTF-8 on disk.
        for data in (b"", b'{"nixcfg_rev":', b"\xff"):
            with self.subTest(raw=data):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                self.assert_corrupt_attempt_blocks_tick()
                self.f.tick(args=("--clear-failed", self.f.new_hnet, "--reason", "inspected unreadable ledger"))
        self.f.auto_ack = False
        self.f.tick()
        pending = self.f.state()["pending"]
        self.assertEqual(pending["phase"], "awaiting_ack")
        self.assertFalse(self.f.events("start"))
        self.f.write(Path(self.f.orchestrator["state_file"]).parent / ("ack-live-" + pending["run_id"]),
                     pending["run_id"])
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertEqual(len(self.f.events("start")), 1)

    def test_unreadable_attempt_ledger_blocks_cached_tick_and_clear_recovers(self):
        path = ledger(self.f.orchestrator, "attempted", self.f.key)
        self.f.write(path, json.dumps({"nixcfg_rev": self.f.old}))
        read_bytes = Path.read_bytes
        def unreadable(candidate):
            if candidate == path:
                raise PermissionError("private error details")
            return read_bytes(candidate)
        self.f.orchestrator["mode"] = "live"
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(self.f.live_state))
        self.f.save()
        output = io.StringIO()
        with mock.patch.dict(os.environ, self.f.env), mock.patch.object(Path, "read_bytes", unreadable), \
                redirect_stdout(output):
            tick(self.f.orchestrator)
            before = self.f.events()
            tick(self.f.orchestrator)
            self.assertEqual(self.f.events(), before)
        self.assertEqual(output.getvalue(), "hausnetz-cd: attempt history malformed or unreadable; pair blocked; use --clear-failed after inspection\n")
        self.assertEqual(self.f.state()["evaluated"]["main"], self.f.new)
        self.assertFalse(self.f.events("start"))
        self.assertFalse(self.f.events("mailbox"))
        self.f.tick(args=("--clear-failed", self.f.new_hnet, "--reason", "inspected ledger permissions"))
        self.assertFalse(path.exists())
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")

    def test_attempt_history_disagreement_uses_stricter_entry(self):
        path = ledger(self.f.orchestrator, "attempted", self.f.key)
        scoped_old = {"nixcfg_rev": self.f.old, "status": "ack_timeout", "order": 1}
        for blocked in ({"status": "reserved", "order": 1},
                        {"nixcfg_rev": self.f.new, "status": "ack_timeout", "order": 1}):
            for state_entry, ledger_entry in ((scoped_old, blocked), (blocked, scoped_old)):
                with self.subTest(state=state_entry, ledger=ledger_entry):
                    state = copy.deepcopy(self.f.live_state)
                    state["attempted"][self.f.key] = state_entry
                    self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
                    self.f.write(path, json.dumps(ledger_entry))
                    self.f.tick("live")
                    self.assertEqual(self.f.state()["evaluated"]["main"], self.f.new)
                    self.assertIsNone(self.f.state()["pending"])
                    self.assertFalse(self.f.state()["reports"])
                    self.assertFalse(self.f.events("start"))
                    self.assertFalse(self.f.events("mailbox"))

    def test_failed_target_survives_bounded_history(self):
        self.f.scenario["build_fail"] = True
        self.f.tick()
        state = self.f.state()
        state["attempted"] = {}
        state["reports"] = {}
        state["failed"] = []
        Path(self.f.orchestrator["state_file"]).write_text(json.dumps(state))
        self.f.scenario["build_fail"] = False
        self.f.pin(self.f.new_hnet, 3)
        self.f.new = self.f.commit(self.f.repo)
        self.f.tick()
        self.assertEqual(len(self.f.events("start")), 1)
        self.assertEqual(len(self.f.events("ticket")), 1)

    def test_attempt_pruning_keeps_malformed_entry_and_newest_good_entries(self):
        for malformed in (None, "invalid", {}, {"order": None}):
            with self.subTest(malformed=malformed):
                good = {str(i): {"order": i, "nixcfg_rev": self.f.old}
                        for i in range(210)}
                state = {"failed": [], "reports": {},
                         "attempted": {**good, "malformed": malformed}}
                save_state(self.f.orchestrator, state)
                expected = {**{str(i): good[str(i)] for i in range(11, 210)},
                            "malformed": malformed}
                saved = self.f.state()
                self.assertEqual(len(saved["attempted"]), 200)
                self.assertIn("malformed", saved["attempted"])
                self.assertEqual(saved["attempted"], expected)
                save_state(self.f.orchestrator, saved)
                self.assertEqual(self.f.state()["attempted"], expected)

    def test_state_lists_keep_newest_200_across_reload(self):
        state = {"failed": [str(i) for i in range(210)],
                 "attempted": {str(210 - i): {"order": i} for i in range(210)},
                 "reports": {str(210 - i): {"order": i} for i in range(210)}}
        save_state(self.f.orchestrator, state)
        saved = self.f.state()
        for name in ("failed", "attempted", "reports"):
            self.assertEqual(len(saved[name]), 200)
        self.assertEqual(saved["failed"], [str(i) for i in range(10, 210)])
        self.assertNotIn("210", saved["attempted"])
        self.assertIn("1", saved["reports"])
        save_state(self.f.orchestrator, saved)
        self.assertEqual(self.f.state(), saved)

    def test_crashed_running_unit_is_failed_once_dry_run(self):
        self.f.scenario["crash"] = True
        self.f.tick()
        result = self.f.terminal()
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "executor_crashed_or_missing")
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])
        self.assertIsNone(self.f.state()["pending"])
        self.assertFalse(Path(self.f.orchestrator["alarm_file"]).exists())
        self.assertFalse(self.f.events("alarm"))
        self.f.tick()
        self.assertEqual(len(self.f.events("ticket")), 1)
        self.assertEqual(len(self.f.events("start")), 1)

    def test_crashed_running_unit_live_alarms_once(self):
        self.f.scenario.update(crash=True, unit_state="unknown")
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "unknown")
        self.assertIn("ROLLBACK STATUS UNKNOWN", self.f.events("secondary-telegram")[0]["text"])
        self.f.tick("live")
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)

    def test_stale_skipped_status_is_ignored(self):
        self.f.scenario["stale_status"] = True
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "dry-run")
        self.assertEqual(len(self.f.events("start")), 1)

    def test_starting_status_precedes_lock(self):
        self.f.run_id = "f" * 32
        path = Path(self.f.executor["state_dir"]) / "results" / (self.f.run_id + ".json")
        def busy(*_args):
            self.assertTrue(path.is_file(), "starting status must precede flock")
            self.assertEqual(json.loads(path.read_text())["phase"], "starting")
            raise BlockingIOError
        with mock.patch("execute.fcntl.flock", side_effect=busy):
            execute_transaction(self.f.executor, self.f.new, self.f.new_hnet, "dry-run",
                                self.f.new_version, self.f.manifest_sha, self.f.old, self.f.run_id)
        result = self.f.result()
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["run_id"], self.f.run_id)
        self.assertIsNotNone(result["started_at"])

    def test_short_ssh_drop_does_not_alarm(self):
        self.f.scenario["ssh_status_failures"] = 2
        self.f.orchestrator["ssh_retry_timeout"] = 2
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertFalse(self.f.events("alarm"))
        self.assertFalse(Path(self.f.orchestrator["alarm_file"]).exists())

    def test_start_response_loss_reconciles_without_alarm(self):
        self.f.scenario["drop_start_response"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertFalse(self.f.events("alarm"))
        self.assertFalse(Path(self.f.orchestrator["alarm_file"]).exists())

    def test_persistent_status_loss_fails_once(self):
        self.f.scenario["ssh_fail"] = "status"
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "unknown")
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])
        self.assertIsNone(self.f.state()["pending"])
        self.f.tick("live")
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)

    def test_poll_and_runtime_budgets(self):
        self.assertEqual(POLL_INTERVAL, 15)
        self.assertEqual(SSH_RETRY_TIMEOUT, 300)
        self.assertGreater(POLL_BUDGET, EXECUTOR_BUDGET + SSH_RETRY_TIMEOUT)
        self.assertGreater(UNIT_RUNTIME_MAX, POLL_BUDGET)
        text = (SOURCE / "execute.py").read_text()
        self.assertEqual(text.count('"switch"], timeout=None)'), 2)

    def test_running_system_changed_at_g3(self):
        self.f.scenario["change_during_g3"] = True
        self.manual()
        self.assertEqual(self.f.terminal()["reason"], "running_system_changed")

    def test_running_system_changed_after_ack(self):
        self.f.scenario["change_at_ack"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "manual")
        self.assertEqual(self.f.terminal()["reason"], "running_system_changed_before_switch")
        self.assertFalse(self.f.events("switch"))

    def test_expected_rev_must_match_lock(self):
        self.f.execute(expected=self.f.old_hnet)
        self.assertEqual(self.f.result()["status"], "manual")
        self.assertEqual(self.f.result()["reason"], "expected_revision_disagrees_with_lock")
        self.assertFalse(self.f.events("nix"))

    def test_profile_must_match_running_system(self):
        Path(self.f.executor["system_profile"]).unlink()
        Path(self.f.executor["system_profile"]).symlink_to(self.f.new_system)
        self.f.execute()
        self.assertEqual(self.f.result()["status"], "manual")
        self.assertEqual(self.f.result()["reason"], "profile_disagrees_with_running_system")
        self.assertFalse(self.f.events("nix"))

    def test_meta_version_mismatch_rolls_back(self):
        self.f.scenario["health_fail"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")

    def test_exe_mismatch_rolls_back(self):
        self.f.scenario["exe_mismatch"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")

    def test_exe_unreadable_rolls_back(self):
        self.f.scenario["exe_unreadable"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")

    def test_meta_manifest_mismatch_rolls_back(self):
        self.f.scenario["meta_manifest_mismatch"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")

    def test_meta_manifest_missing_rolls_back(self):
        self.f.scenario["meta_manifest_missing"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")

    def test_capabilities_body_mismatch_rolls_back(self):
        self.f.scenario["capabilities_mismatch"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")

    def test_capabilities_endpoint_missing_rolls_back(self):
        self.f.scenario["capabilities_missing"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")

    def test_rollback_capabilities_body_must_match_old_proof(self):
        self.f.scenario.update(health_fail=True, rollback_capabilities_mismatch=True)
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "rollback_failed")

    def test_captured_readyz_and_synthetic_capabilities_proof(self):
        # Readiness is captured; the capabilities body is synthetic fixture data.
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["expected_version"], "261126165633.0.0")
        self.assertTrue(self.f.events("http"))
        urls = [event["url"] for event in self.f.events("http")]
        self.assertIn("http://127.0.0.1:8377/api/host-capabilities", urls)
        self.assertIn("http://127.0.0.1:8377/readyz", urls)
        self.assertEqual(result["changed_paths"], [])
        self.assertEqual(result["problems"], [])
        self.assertIn("changed_paths=[] problems=[]", self.f.events("ticket")[0]["text"])

    def test_rollback_manifest_must_match_old_proof(self):
        self.f.scenario.update(health_fail=True, rollback_manifest_mismatch=True)
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "rollback_failed")

    def test_readyz_version_mismatch_rolls_back(self):
        self.f.scenario["readyz"] = {"version": self.f.old_version}
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")

    def test_readyz_check_false_rolls_back(self):
        self.f.scenario["readyz"] = {"checks": {"instance": True, "engine": True, "site": False, "ui": True}}
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")

    def test_readyz_checks_fail_closed(self):
        # Exercise each required check plus missing, malformed, empty and extra checks.
        good = {"instance": True, "engine": True, "site": True, "ui": True}
        invalid = [{**good, key: False} for key in good]
        invalid += [{key: True for key in good if key != missing} for missing in good]
        invalid += [{}, [], None, {**good, "other": True}]
        for checks in invalid:
            with self.subTest(checks=checks), tempfile.TemporaryDirectory(prefix="t125-readyz-") as tmp:
                fixture = Fixture(Path(tmp))
                try:
                    fixture.scenario["readyz"] = {"checks": checks}
                    fixture.tick("live")
                    self.assertEqual(fixture.terminal()["rollback"], "succeeded")
                finally:
                    fixture.stop()

    def test_three_check_readyz_rolls_back(self):
        self.f.scenario["readyz"] = {"checks": {"engine": True, "site": True, "ui": True}}
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")

    def test_readyz_missing_rolls_back(self):
        self.f.scenario["readyz_missing"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")

    def test_readyz_503_rolls_back(self):
        self.f.scenario["readyz_503"] = True
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["rollback"], "succeeded", result)

    def test_readyz_false_rolls_back(self):
        self.f.scenario["readyz_false"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")

    def test_rollback_requires_old_executable(self):
        self.f.scenario.update(health_fail=True, rollback_exe_mismatch=True)
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "rollback_failed")

    def test_telegram_token_never_in_argv(self):
        self.f.scenario["health_fail"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["telegram"], "sent")
        self.assertTrue(self.f.events("curl-argv"))
        self.assertFalse(self.f.events("credential-in-argv"))
        for event in self.f.events("curl-argv"):
            self.assertNotIn("fixture_token", " ".join(event["args"]))

    def test_prepare_nonzero_is_manual(self):
        self.f.scenario["prepare_exit"] = 1
        self.manual()

    def test_prepare_usage_exit_is_manual(self):
        self.f.scenario["prepare_exit"] = 2
        self.manual()

    def test_prepare_other_exit_is_manual(self):
        self.f.scenario["prepare_exit"] = 17
        self.manual()

    def test_prepare_nonzero_records_problems(self):
        self.f.scenario.update(prepare_exit=2, prepare={"problems": ["bad_usage"], "version": "",
                                                      "changed_paths": ["state.json"]})
        self.manual()
        self.assertEqual(self.f.terminal()["problems"], ["bad_usage"])
        self.assertEqual(self.f.terminal()["reason"], "G2_prepare_exit_2")
        self.assertEqual(self.f.terminal()["changed_paths"], ["state.json"])
        self.assertIn('changed_paths=["state.json"] problems=["bad_usage"]', self.f.events("ticket")[0]["text"])

    def test_prepare_exact_command(self):
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "dry-run")
        clone = str(Path(self.f.orchestrator["cache_dir"]) / "hausnetz")
        self.assertEqual(self.f.events("prepare")[0]["args"],
                         ["run", "--offline", "--no-write-lock-file", "git+file://" + clone + "?rev=" + self.f.old_hnet + "#cd-prepare", "--", "--repo", clone,
                          "--rev", self.f.new_hnet, "--running", self.f.old_hnet])
        self.assertEqual(self.f.events("prepare")[0]["checker_rev"], self.f.old_hnet)

    def test_executor_preserves_readable_lock_mode(self):
        lock = Path(self.f.executor["lock_file"])
        lock.chmod(0o444)
        self.f.execute()
        self.assertEqual(self.f.result()["status"], "dry-run")
        self.assertEqual(lock.stat().st_mode & 0o777, 0o444)
        self.assertEqual(lock.read_bytes(), b"")

    def test_prepare_manifest_changed_is_manual(self):
        self.f.scenario["prepare"] = {"manifest_changed": True}
        self.manual()

    def test_prepare_persisted_false_is_manual(self):
        self.f.scenario["prepare"] = {"persisted_ok": False}
        self.manual()

    def test_prepare_narhash_mismatch_is_manual(self):
        self.f.scenario["prepare"] = {"narHash": "sha256-" + "A" * 43 + "="}
        self.manual()

    def test_prepare_rev_mismatch_is_manual(self):
        self.f.scenario["prepare"] = {"rev": "0" * 40}
        self.manual()

    def test_prepare_bad_json_is_manual(self):
        self.f.scenario["prepare_json"] = "{broken"
        self.manual()

    def test_prepare_extra_stdout_is_manual(self):
        self.f.scenario["prepare_extra_output"] = True
        self.manual()

    def test_prepare_missing_checker_rev_is_manual(self):
        self.f.scenario["prepare_omit"] = ["checker_rev"]
        self.manual()
        self.assertEqual(self.f.terminal()["reason"], "G2_prepare_schema")

    def test_prepare_unknown_field_is_manual(self):
        self.f.scenario["prepare"] = {"extra": True}
        self.manual()
        self.assertEqual(self.f.terminal()["reason"], "G2_prepare_schema")

    def test_prepare_no_diff_is_manual(self):
        self.f.scenario["prepare"] = {"changed_paths_total": -1}
        self.manual()

    def test_prepare_changed_paths_total_is_manual(self):
        self.f.scenario["prepare"] = {"changed_paths_total": 1}
        self.manual()

    def test_prepare_checker_rev_mismatch_is_manual(self):
        self.f.scenario["prepare"] = {"checker_rev": self.f.new_hnet}
        self.manual()

    def test_prepare_unsafe_diagnostics_are_retained(self):
        self.f.scenario["prepare"] = {"changed_paths": ["devices.json"], "changed_paths_total": 1,
                                      "problems": ["persisted_changed"]}
        self.manual()
        result = self.f.terminal()
        self.assertEqual(result["changed_paths"], ["devices.json"])
        self.assertEqual(result["problems"], ["persisted_changed"])
        self.assertIn('changed_paths=["devices.json"] problems=["persisted_changed"]', self.f.events("ticket")[0]["text"])

    def test_prepare_schema_and_coordinates_fail_closed(self):
        value = {"rev": self.f.new_hnet, "narHash": "hash", "version": self.f.new_version,
                 "persisted_ok": True, "manifest_changed": False,
                 "manifest_sha256": "a" * 64, "running_manifest_sha256": "a" * 64, "problems": [],
                 "checker_rev": self.f.old_hnet, "changed_paths": [], "changed_paths_total": 0}
        def check(candidate):
            return prepare_result(json.dumps(candidate), 0, self.f.new_hnet, "hash", self.f.old_hnet)
        self.assertEqual(check(value), value)
        for field, bad in (("version", "26.13.99"), ("manifest_sha256", "z" * 64),
                           ("running_manifest_sha256", "b" * 64), ("persisted_ok", 1),
                           ("manifest_changed", 0), ("problems", ""),
                           ("changed_paths_total", False), ("changed_paths_total", 0.0),
                           ("changed_paths_total", -2), ("changed_paths_total", "0"),
                           ("changed_paths", ""), ("changed_paths", [1]),
                           ("changed_paths", ["z", "a"]), ("changed_paths", ["a"] * 101)):
            with self.subTest(field=field), self.assertRaises(Manual):
                check({**value, field: bad})
        for field in value:
            with self.subTest(missing=field), self.assertRaises(Manual):
                check({key: item for key, item in value.items() if key != field})
        with self.assertRaises(Manual):
            check({**value, "extra": True})
        with self.assertRaises(Manual):
            check({**value, "manifest_sha256": "z" * 64, "running_manifest_sha256": "z" * 64})
        # The brief supplies only this captured prefix, not a complete digest.
        with self.assertRaises(Manual):
            check({**value, "manifest_sha256": "782631fc5c0bb9e9"})
        for version in ("260229000000.0.0", "261131000000.0.0", "261126240000.0.0", "261126120508.0.0x"):
            with self.subTest(version=version), self.assertRaises(Manual):
                coordinate(version)

    def test_prepare_timeout_is_manual(self):
        with mock.patch("common.git", return_value=""), mock.patch("common.subprocess.run", side_effect=subprocess.TimeoutExpired("nix", 600)) as call:
            with self.assertRaises(Manual):
                gate_g2(self.f.hnet, self.f.old_hnet, self.f.new_hnet, "hash")
            self.assertEqual(call.call_args.kwargs["timeout"], 600)

    def test_full_history_clone_is_maintained(self):
        clone = Path(self.f.orchestrator["cache_dir"]) / "hausnetz"
        clone.parent.mkdir()
        self.f.git(self.f.hnet, "clone", "--quiet", "--depth=1", self.f.hnet.as_uri(), str(clone))
        self.f.git(clone, "config", "remote.origin.url", str(self.f.hnet))
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "dry-run")
        self.assertEqual(self.f.git(clone, "rev-parse", "--is-shallow-repository"), "false")

    def test_g4_nix_directory_change_is_manual(self):
        self.f.write(self.f.hnet / "nix/module.nix", '{ newCapability = true; }\n')
        self.f.new_hnet = self.f.commit(self.f.hnet)
        self.f.pin(self.f.new_hnet, 3)
        self.f.new = self.f.commit(self.f.repo)
        self.manual()
        self.assertEqual(self.f.terminal()["gates"]["G4"], "manual")
        self.assertEqual(self.f.terminal()["reason"], "G4_nix_changed")
        self.assertFalse(self.f.events("prepare"))
        self.assertIn("G4:manual (nix files changed),", self.f.events("ticket")[0]["text"])

    def test_g4_git_error_reads_differently_in_the_ticket(self):
        # The exception text stays out, whatever it says.
        for failure in (Manual("command_failed"), Manual("command_unavailable_or_timeout"), OSError("fixture path text")):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory(prefix="t125-g4-") as temporary:
                fixture = Fixture(Path(temporary))
                with mock.patch.dict(os.environ, fixture.env), mock.patch("orchestrate.gate_g4", side_effect=failure):
                    tick(fixture.orchestrator)
                self.assertEqual(fixture.terminal()["gates"]["G4"], "manual")
                text = fixture.events("ticket")[0]["text"]
                self.assertIn("G4:manual (git command failed),", text)
                self.assertNotIn("fixture path text", text)
                self.assertFalse(fixture.events("prepare"))

    def test_g4_flake_and_lock_changes_are_manual(self):
        before = self.f.old_hnet
        for path in ("flake.nix", "flake.lock"):
            self.f.write(self.f.hnet / path, "changed\n")
            new = self.f.commit(self.f.hnet)
            # Each commit against the one before it: only this path differs.
            with self.subTest(path=path):
                with self.assertRaises(Manual) as caught:
                    gate_g4(self.f.hnet, before, new)
                self.assertEqual(str(caught.exception), "G4_nix_changed")
            before = new
        # A git error is no nix change, and never a pass.
        with self.assertRaises(Manual) as caught:
            gate_g4(self.f.hnet, self.f.old_hnet, "f" * 40)
        self.assertEqual(str(caught.exception), "command_failed")

    def test_lock_parse_errors_retry_silently(self):
        for text in ("{broken", "{}", '{"nodes":[],"root":"root"}'):
            self.f.advance("flake.lock", text)
            self.f.tick()
            self.f.tick()
            self.assertFalse(self.f.events("ticket"))
            self.assertFalse(self.f.events("start"))
            self.assertIn("pre_pair_failure", self.f.state())
            self.assert_no_delivery()

    def test_remote_rev_and_digest_regexes(self):
        Path(self.f.executor["state_dir"]).mkdir()
        def remote_script(action, rev, digest, *, expected=None, token=None, version=None, manifest=None, running=None):
            self.f.save()
            script = REMOTE.replace("/var/lib/hausnetz-cd", self.f.executor["state_dir"])
            script = script.replace("/run/current-system/sw/bin/hausnetz-cd-execute", str(self.f.executor_path))
            args = ["bash", "-s", "--", action, rev,
                    self.f.new_hnet if expected is None else expected, "dry-run", digest,
                    "a" * 32 if token is None else token,
                    self.f.new_version if version is None else version,
                    self.f.manifest_sha if manifest is None else manifest,
                    self.f.old if running is None else running]
            return subprocess.run(args, input=script, env=self.f.env, capture_output=True, text=True, check=False)
        for bad in ("a" * 39, "A" * 40, "a" * 40 + ";true", "../bad"):
            self.assertNotEqual(remote_script("start", bad, "").returncode, 0)
            self.assertNotEqual(remote_script("start", self.f.new, "", expected=bad).returncode, 0)
            self.assertNotEqual(remote_script("start", self.f.new, "", running=bad).returncode, 0)
        for bad in ("a" * 31, "A" * 32, "a" * 32 + ";true", "../bad"):
            self.assertNotEqual(remote_script("start", self.f.new, "", token=bad).returncode, 0)
        for bad in ("", "261126120508.0.0x", "../bad", "261126120508.0.0\n"):
            self.assertNotEqual(remote_script("start", self.f.new, "", version=bad).returncode, 0)
        for bad in ("a" * 63, "A" * 64, "a" * 64 + "\n", "../bad"):
            self.assertNotEqual(remote_script("ack", self.f.new, bad).returncode, 0)
            self.assertNotEqual(remote_script("start", self.f.new, "", manifest=bad).returncode, 0)
        self.assertFalse(self.f.events("start"))
        self.assertFalse((Path(self.f.executor["state_dir"]) / ("ack-" + "a" * 32)).exists())

    def test_result_identity_requires_run_id(self):
        result = {"schema": "inspr.pharos.guarded-deploy-result.v1", "nixcfg_rev": self.f.new,
                  "hausnetz_rev": self.f.new_hnet, "mode": "dry-run", "status": "running", "run_id": "a" * 32}
        pending = {**result, "run_id": "b" * 32}
        with self.assertRaises(Manual):
            validate_result(result, pending)

    def test_executor_rejects_invalid_version(self):
        self.f.execute(version="261131120508.0.0")
        self.assertEqual(self.f.result()["reason"], "invalid_calendar_version")
        self.assertFalse(self.f.events("nix"))

    def test_executor_rejects_invalid_manifest_digest(self):
        self.f.execute(manifest="z" * 64)
        self.assertEqual(self.f.result()["reason"], "invalid_manifest_digest")
        self.assertFalse(self.f.events("nix"))

    def test_built_version_must_match_prepare(self):
        self.f.scenario["prepare"] = {"version": self.f.old_version}
        self.manual()
        self.assertEqual(self.f.terminal()["reason"], "built_version_disagrees_with_prepare")

    def test_missing_mainpid_rolls_back(self):
        self.f.scenario["pid_missing"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")

    def test_rollback_requires_old_readiness(self):
        self.f.scenario.update(health_fail=True, rollback_readyz_false=True)
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "rollback_failed")

    def test_g3_captured_pin_only_and_sgr_pass(self):
        fixtures = REPO / "tests/fixtures"
        raw = (fixtures / "hausnetz-diffclosures-r65-r66.bin").read_bytes()
        self.assertEqual(raw, "hausnetz: 261126120508.0.0 → 261126125422.0.0, 11.4 KiB\n".encode())
        colored = (fixtures / "hausnetz-diffclosures-r65-r66-sgr.bin").read_bytes()
        self.assertEqual(colored, raw.replace(b"11.4 KiB", b"\x1b[31;1m11.4 KiB\x1b[0m"))
        for data in (raw, colored):
            with self.subTest(data=data):
                try:
                    gate_closures(data.decode(), "old", "new")
                except Manual as exc:
                    self.fail("Captured pin-only output must pass: " + str(exc))
        # Empty/reset and multi-parameter SGR are permitted, too.
        gate_closures("\x1b[m\x1b[1;31m" + raw.decode() + "\x1b[0m", "old", "new")

    def test_g3_real_activation_chatter_and_allowed_units_pass(self):
        try:
            gate_units("Not checking switch inhibitors (action = dry-activate)\n"
                       "would activate the configuration...\n"
                       "would stop the following units: hausnetz.service\n"
                       "would start the following units: hausnetz.service, polkit.service\n"
                       "would reload the following units: dbus-broker.service\n")
        except Manual as exc:
            self.fail("Captured chatter and allowed G3 units must pass: " + str(exc))

    def test_g3_real_activation_chatter_extra_unit_fails(self):
        with self.assertRaisesRegex(Manual, "^G3_extra_unit$"):
            gate_units("Not checking switch inhibitors (action = dry-activate)\n"
                       "would activate the configuration...\n"
                       "would stop the following units: hausnetz.service\n"
                       "would start the following units: hausnetz.service, polkit.service\n"
                       "would reload the following units: dbus-broker.service\n"
                       "would restart the following units: sshd.service\n")

    def test_g3_real_activation_chatter_unknown_line_fails(self):
        with self.assertRaisesRegex(Manual, "^G3_unrecognized_activation_output$"):
            gate_units("Not checking switch inhibitors (action = dry-activate)\n"
                       "would activate the configuration...\n"
                       "would start the following units: hausnetz.service\n"
                       "unknown dry-activate output\n")

    def test_g3_real_activation_chatter_without_hausnetz_fails(self):
        for units in ("", "would start the following units: polkit.service\n"
                          "would reload the following units: dbus-broker.service\n"):
            with self.subTest(units=units), self.assertRaisesRegex(Manual, "^G3_no_hausnetz_activation$"):
                gate_units("Not checking switch inhibitors (action = dry-activate)\n"
                           "would activate the configuration...\n" + units)

    def test_g3_captured_secret_addition_fails(self):
        raw = (REPO / "tests/fixtures/hausnetz-diffclosures-r64-r65.bin").read_bytes()
        self.assertEqual(raw, ("hausnetz: 261123075451.0.0 → 261126120508.0.0, 453.0 KiB\n"
                               "hsb0-hausnetz-ha-token.age: ∅ → ε\n").encode())
        with self.assertRaises(Manual):
            gate_closures(raw.decode(), "old", "new")

    def test_g3_other_escapes_and_controls_fail(self):
        raw = (REPO / "tests/fixtures/hausnetz-diffclosures-r65-r66.bin").read_text()
        for control in ("\x1b[2K", "\x1b[1G", "\x1b[?25m", "\x1b]0;title\x07", "\x1b7",
                        "\x00", "\x07", "\t", "\r", "\x7f", "\x85", "\x9b31m"):
            with self.subTest(control=control), self.assertRaises(Manual):
                gate_closures(raw + control, "old", "new")

    def test_g3_control_bytes_are_not_normalized_away(self):
        raw = (REPO / "tests/fixtures/hausnetz-diffclosures-r65-r66.bin").read_bytes()
        self.f.scenario["closures"] = raw.decode() + "\r"
        self.manual()
        self.assertEqual(self.f.terminal()["reason"], "G3_escaped_closure_output")

    def assert_no_delivery(self, *, alarm_receipts=False):
        self.assertFalse(self.f.events("ticket"))
        self.assertFalse(self.f.events("start"))
        path = Path(self.f.orchestrator["state_file"])
        if path.exists():
            state = self.f.state()
            self.assertEqual(state["failed"], [])
            self.assertEqual(state["attempted"], {})
            self.assertEqual(state["reports"], {})
            self.assertIsNone(state["pending"])
        entries = list((path.parent / "hausnetz-cd-ledger").rglob("*.json"))
        if alarm_receipts:
            self.assertTrue(all(entry.parent.name == "alarms" for entry in entries))
        else:
            self.assertFalse(entries)

    def test_unchanged_pin_and_evidence_ssh_failure_across_two_commits(self):
        self.f.pin(self.f.old_hnet, 3)
        self.f.scenario["ssh_fail"] = "evidence"
        for index in range(2):
            self.f.advance("unrelated.nix", str(index) + "\n")
            output = self.f.tick()
            self.assertIn("tick skipped", output.stdout)
            self.assert_no_delivery()
        self.f.scenario.pop("ssh_fail")
        self.f.tick()
        self.assert_no_delivery()

    def test_missing_old_source_retries_without_tombstone(self):
        path = Path(self.f.executor["evidence_file"])
        path.write_text(json.dumps({"schema": "inspr.pharos.nix-deployment-evidence.v1",
                                    "source_revision": "f" * 40}))
        for number in (3, 4):
            self.f.pin(self.f.new_hnet, number)
            self.f.new = self.f.commit(self.f.repo)
            self.f.tick()
            self.assert_no_delivery()
        path.write_text(json.dumps({"schema": "inspr.pharos.nix-deployment-evidence.v1",
                                    "source_revision": self.f.old}))
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "dry-run")

    def test_source_cache_failure_is_local_only(self):
        with mock.patch("orchestrate.cache_repo", side_effect=Manual("command_failed")), \
                mock.patch("builtins.print") as log:
            tick(self.f.orchestrator)
            tick(self.f.orchestrator)
        self.assertEqual(log.call_count, 2)
        self.assert_no_delivery()

    def test_skipped_tick_line_names_time_phase_and_reason(self):
        evidence_file = Path(self.f.executor["evidence_file"])
        good = evidence_file.read_text()
        unknown = json.dumps({"schema": "inspr.pharos.nix-deployment-evidence.v1", "source_revision": "f" * 40})
        line = re.compile(r"hausnetz-cd: tick skipped; source or running evidence unavailable "
                          r"at=(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00) phase=(\w+) reason=(\w+)\n")
        secret = "https://fixture-user:fixture-secret@fixture.invalid/x.git"
        for phase, reason, scenario, stored, failure in (
            # A real git failure on an unreachable origin.
            ("fetch", "command_failed", {}, good, "origin"),
            ("fetch", "command_unavailable_or_timeout", {}, good, Manual("command_unavailable_or_timeout")),
            # An exception text outside Manual may hold a URL: closed word only.
            ("fetch", "input_error", {}, good, OSError(secret)),
            ("evidence", "command_failed", {"ssh_fail": "evidence"}, good, None),
            ("evidence", "running_evidence_schema", {}, "{}", None),
            # The running revision is not in the source any more.
            ("fetch", "command_failed", {}, unknown, None),
            ("generation", "command_failed", {"ssh_fail": "generation"}, good, None),
        ):
            with self.subTest(phase=phase, reason=reason), \
                    mock.patch.dict(os.environ, self.f.env), redirect_stdout(io.StringIO()) as output:
                evidence_file.write_text(stored)
                self.f.scenario = scenario
                self.f.save()
                config = {**self.f.orchestrator, **({"nixcfg_url": str(self.f.root / "fixture-secret")}
                                                    if failure == "origin" else {})}
                before = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
                if isinstance(failure, Exception):
                    with mock.patch("orchestrate.cache_repo", side_effect=failure):
                        tick(config)
                else:
                    tick(config)
                found = line.fullmatch(output.getvalue())
                self.assertIsNotNone(found, output.getvalue())
                self.assertEqual(found.groups()[1:], (phase, reason))
                self.assertLessEqual(before, datetime.datetime.fromisoformat(found[1]))
                self.assert_no_delivery()

    def test_executor_rejects_changed_gated_baseline(self):
        # Both revs exist and G1 would pass against the actual old revision;
        # accepting it would change the baseline approved by the controller.
        self.f.execute(running=self.f.new)
        result = self.f.result()
        self.assertEqual(result["status"], "manual")
        self.assertEqual(result["reason"], "running_baseline_changed")
        self.assertFalse(self.f.events("nix"))

    def test_prepare_rejects_non_descendant_before_app(self):
        with mock.patch.dict(os.environ, self.f.env), self.assertRaises(Manual) as caught:
            gate_g2(self.f.hnet, self.f.new_hnet, self.f.old_hnet, "hash")
        self.assertEqual(str(caught.exception), "G2_non_descendant")
        self.assertFalse(self.f.events("prepare"))

    def test_duplicate_run_has_terminal_refusal_without_overwriting_original(self):
        self.f.run_id = "f" * 32
        path = Path(self.f.executor["state_dir"]) / "results" / (self.f.run_id + ".json")
        self.f.write(path, '{"status":"running","phase":"switch"}\n')
        original = path.read_bytes()
        self.assertNotEqual(self.f.execute(expect_ok=False).returncode, 0)
        refusal = json.loads((path.parent.parent / "refusals" / path.name).read_text())
        self.assertEqual(refusal["status"], "manual")
        self.assertEqual(refusal["reason"], "run_already_started")
        self.assertEqual(refusal["phase"], "complete")
        self.assertIsNotNone(refusal["completed_at"])
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(self.f.events("nix"))

    def test_revision_refusal_is_terminal_before_lock(self):
        attempt = Path(self.f.executor["state_dir"]) / "attempted" / (self.f.new + ".json")
        self.f.write(attempt, "{}\n")
        self.assertNotEqual(self.f.execute(expect_ok=False).returncode, 0)
        result = self.f.result()
        self.assertEqual((result["status"], result["phase"], result["reason"]),
                         ("manual", "complete", "revision_already_attempted"))
        self.assertIsNotNone(result["completed_at"])
        self.assertFalse(self.f.events("nix"))

    def test_revision_refusal_under_lock_is_terminal(self):
        self.f.run_id = "f" * 32
        attempt = Path(self.f.executor["state_dir"]) / "attempted" / (self.f.new + ".json")
        def raced(*_args):
            self.f.write(attempt, "{}\n")
        with mock.patch("execute.fcntl.flock", side_effect=raced), self.assertRaises(Manual):
            execute_transaction(self.f.executor, self.f.new, self.f.new_hnet, "dry-run",
                                self.f.new_version, self.f.manifest_sha, self.f.old, self.f.run_id)
        self.assertEqual(self.f.result()["status"], "manual")
        self.assertEqual(self.f.result()["reason"], "revision_already_attempted")
        self.assertIsNotNone(self.f.result()["completed_at"])

    def test_missing_deploy_lock_is_terminal_manual(self):
        Path(self.f.executor["lock_file"]).unlink()
        self.assertNotEqual(self.f.execute(expect_ok=False).returncode, 0)
        result = self.f.result()
        self.assertEqual((result["status"], result["phase"], result["reason"]),
                         ("manual", "complete", "deploy_lock_missing_or_unreadable"))
        self.assertIsNotNone(result["completed_at"])
        self.assertFalse(self.f.events("nix"))

    def test_gc_roots_protect_both_systems_through_g3_and_completion(self):
        self.f.execute()
        self.assertEqual(self.f.result()["status"], "dry-run")
        expected = {"old-system": str(self.f.old_system), "new-system": str(self.f.new_system)}
        self.assertEqual(self.f.events("dry-activate")[0]["roots"], expected)
        for name, target in expected.items():
            path = Path(self.f.executor["state_dir"]) / name
            self.assertTrue(path.is_symlink())
            self.assertEqual(str(path.resolve()), target)
        self.assertEqual(self.f.events("gc-root")[0]["target"], str(self.f.old_system))

    def test_ticket_attempts_cap_and_durable_local_outbox(self):
        self.f.scenario["ticket_fail"] = True
        outputs = [self.f.tick().stdout for _ in range(8)]
        entry = self.f.state()["reports"][self.f.key]
        self.assertEqual(entry["ticket_attempts"], 5)
        self.assertFalse(entry["ticket"])
        self.assertEqual(len(self.f.events("ticket")), 5)
        self.assertEqual(sum(text.count("ticket retries exhausted") for text in outputs), 1)
        outbox = ledger(self.f.orchestrator, "outbox", self.f.key)
        self.assertEqual(json.loads(outbox.read_text()), entry)
        self.f.scenario["ticket_fail"] = False
        self.f.tick()
        self.assertEqual(len(self.f.events("ticket")), 5)
        self.assertEqual(len(self.f.events("start")), 1)
        # Bounded summaries must not discard the exhausted local report.
        state = self.f.state()
        state["reports"].update({str(i): {"order": i + 10} for i in range(210)})
        save_state(self.f.orchestrator, state)
        self.assertNotIn(self.f.key, self.f.state()["reports"])
        self.assertEqual(json.loads(outbox.read_text()), entry)

    def test_readyz_truthy_nonbooleans_are_rejected(self):
        proof = {"exe": "/fixture/hausnetz", "version": self.f.new_version,
                 "manifest_sha256": self.f.manifest_sha}
        def process(executable, _args, **_kwargs):
            return proof["exe"] if executable == "readlink" else "123"
        for key in ("instance", "engine", "site", "ui"):
            for value in (1, "true", [True], {"ok": True}):
                checks = {"instance": True, "engine": True, "site": True, "ui": True, key: value}
                ready = {"ok": True, "version": proof["version"], "checks": checks}
                def response(url, _timeout):
                    if url.endswith("/api/host-capabilities"):
                        return (self.f.hnet / "capabilities.json").read_bytes()
                    return json.dumps(ready if url.endswith("/readyz") else {
                        "version": proof["version"], "capabilities_sha256": proof["manifest_sha256"]})
                with self.subTest(key=key, value=value), \
                        mock.patch("execute.run", side_effect=process), \
                        mock.patch("execute.http_get", side_effect=response):
                    self.assertFalse(health({"health_timeout": 0.05}, proof))

    def test_executor_labels_controller_evidence_and_preserves_values(self):
        self.f.tick()
        result = self.f.terminal()
        self.assertEqual(result["status"], "dry-run")
        self.assertEqual(result["gates"]["G2"], "controller_evidence")
        self.assertEqual(result["gates"]["G4"], "controller_evidence")
        expected = {"running_nixcfg_rev": self.f.old, "hausnetz_rev": self.f.new_hnet,
                    "version": self.f.new_version, "manifest_sha256": self.f.manifest_sha}
        self.assertEqual(result["controller_evidence"], expected)
        self.assertEqual(self.f.events("start")[0]["args"][-2], self.f.old)
        pending = {**result, "running_nixcfg_rev": self.f.old}
        # G5 belongs to the controller's merged report, not executor status.
        result = {**result, "gates": {key: value for key, value in result["gates"].items() if key != "G5"}}
        self.assertIs(validate_result(result, pending), result)
        for key in expected:
            changed = {**result, "controller_evidence": {**expected, key: "wrong"}}
            with self.subTest(key=key), self.assertRaises(Manual):
                validate_result(changed, pending)
        with self.assertRaises(Manual):
            validate_result({**result, "gates": {**result["gates"], "G2": "pass"}}, pending)


    def prepare_value(self):
        return {"rev": self.f.new_hnet, "narHash": "fixture", "version": self.f.new_version,
                "persisted_ok": True, "manifest_changed": False,
                "manifest_sha256": self.f.manifest_sha, "running_manifest_sha256": self.f.manifest_sha,
                "changed_paths": [], "changed_paths_total": 0, "checker_rev": self.f.old_hnet, "problems": []}

    def test_prepare_nonempty_paths_with_zero_total_is_manual(self):
        self.f.scenario["prepare"] = {"changed_paths": ["state.json"], "changed_paths_total": 0}
        self.manual()
        self.assertEqual(self.f.terminal()["reason"], "G2_prepare_unsafe")

    def test_schema_failure_diagnostics_are_bounded_at_all_boundaries(self):
        from orchestrate import alarm, log_line
        items = ["x" * 800 for _ in range(80)]
        self.f.scenario["prepare"] = {"changed_paths": items, "problems": items, "extra": True}
        self.manual()
        result = self.f.terminal()
        for name in ("changed_paths", "problems"):
            self.assertEqual(len(result[name]), 20)
            self.assertTrue(all(len(item) <= 200 for item in result[name]))
            self.assertEqual(result[name][-1], "+61 more")
        self.assertLess(len(self.f.events("ticket")[0]["text"]), 9000)
        raw = {**result, "mode": "live", "changed_paths": items, "problems": items}
        self.assertLess(len(log_line(raw)), 9000)
        with mock.patch.dict(os.environ, self.f.env):
            alarm(self.f.orchestrator, raw)
        saved = json.loads(Path(self.f.orchestrator["alarm_file"]).read_text())
        self.assertEqual(saved["result"]["changed_paths"], result["changed_paths"])
        self.assertLess(len(saved["message"]), 600)

    def test_checker_url_encodes_path_and_refuses_controls(self):
        from urllib.parse import parse_qs, unquote, urlsplit
        path = self.f.root / "cache ?#% ü" / "hausnetz"
        completed = subprocess.CompletedProcess([], 0, json.dumps(self.prepare_value()).encode(), b"")
        with mock.patch("common.git", return_value=""), mock.patch("common.subprocess.run", return_value=completed) as call:
            gate_g2(path, self.f.old_hnet, self.f.new_hnet, "fixture")
            url = next(a for a in call.call_args.args[0] if a.startswith("git+file://"))
            parsed = urlsplit(url)
            self.assertEqual(unquote(parsed.path), str(path))
            self.assertEqual(parse_qs(parsed.query), {"rev": [self.f.old_hnet]})
            self.assertEqual(parsed.fragment, "cd-prepare")
            self.assertNotIn(" ", url)
            for invalid in (Path("relative"), self.f.root / "bad\npath"):
                with self.subTest(path=invalid), self.assertRaises(Manual) as caught:
                    gate_g2(invalid, self.f.old_hnet, self.f.new_hnet, "fixture")
                self.assertEqual(str(caught.exception), "G2_checker_path")

    def test_hausnetz_fetch_failure_is_distinct_and_retryable(self):
        from common import cache_repo
        self.f.orchestrator["mode"] = "live"
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(self.f.live_state))
        self.f.save()
        def fetch(*args, **kwargs):
            if kwargs.get("worktree"):
                raise Manual("command_failed")
            return cache_repo(*args, **kwargs)
        with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.cache_repo", side_effect=fetch):
            tick(self.f.orchestrator)
            tick(self.f.orchestrator)
        result = self.f.terminal()
        self.assertEqual(result["status"], "fetch_failed")
        self.assertEqual(result["reason"], "hausnetz_fetch_failed")
        self.assertEqual(result["gates"]["G1"], "pass")
        self.assertEqual(self.f.state()["failed"], [])
        self.assertEqual(self.f.state()["attempted"], {})
        self.assertFalse(list((Path(self.f.orchestrator["state_file"]).parent / "hausnetz-cd-ledger/failed").glob("*")))
        self.assertEqual(len(self.f.events("ticket")), 1)
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertEqual(len(self.f.events("start")), 1)

    def test_pre_pair_failure_alarms_once_after_six_hours_even_dry_run(self):
        with mock.patch.dict(os.environ, self.f.env), \
                mock.patch("orchestrate.cache_repo", side_effect=Manual("command_failed")), \
                mock.patch("orchestrate.time.time") as stamp:
            stamp.return_value = 1000
            tick(self.f.orchestrator)
            stamp.return_value = 1000 + 6 * 3600 - 1
            tick(self.f.orchestrator)
            self.assertFalse(Path(self.f.orchestrator["alarm_file"]).exists())
            self.assertFalse(self.f.events("mailbox"))
            stamp.return_value += 1
            tick(self.f.orchestrator)
            tick(self.f.orchestrator)
        self.assertEqual([e["recipient"] for e in self.f.events("mailbox")], ["mac-lead"])
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)
        self.assertFalse(self.f.events("ticket"))
        self.assert_no_delivery(alarm_receipts=True)
        self.assertEqual(len(list(ledger(self.f.orchestrator, "alarms", "unused").parent.glob("*.json"))), 1)
        self.assertFalse(self.f.state()["pending_alarms"])
        self.assertTrue(self.f.state()["pre_pair_failure"]["alarmed"])
        self.f.tick()
        self.assertNotIn("pre_pair_failure", self.f.state())

    def test_unchanged_tick_caches_evidence_until_thirty_minutes_or_main_moves(self):
        self.f.pin(self.f.old_hnet, 3)
        self.f.new = self.f.commit(self.f.repo)
        self.f.tick()
        self.f.tick()
        self.assertEqual(len([e for e in self.f.events("ssh") if e["action"] == "evidence"]), 1)
        state = self.f.state()
        self.assertEqual(state["evaluated"]["main"], self.f.new)
        self.assertEqual(state["evaluated"]["running"], self.f.old)
        state["evaluated"]["at"] -= 1801
        Path(self.f.orchestrator["state_file"]).write_text(json.dumps(state))
        self.f.tick()
        self.assertEqual(len([e for e in self.f.events("ssh") if e["action"] == "evidence"]), 2)
        self.f.advance("unrelated.nix", "a change\n")
        self.f.tick()
        self.assertEqual(len([e for e in self.f.events("ssh") if e["action"] == "evidence"]), 3)
        self.assert_no_delivery()

    def test_persistent_unpushed_running_main_rewrite_and_sudo_failures_alarm(self):
        from common import cache_repo
        for cause in ("unpushed", "main-rewrite", "sudo"):
            with self.subTest(cause=cause), tempfile.TemporaryDirectory(prefix="t125-preflight-") as tmp:
                fixture = Fixture(Path(tmp))
                try:
                    if cause == "unpushed":
                        Path(fixture.executor["evidence_file"]).write_text(json.dumps({
                            "schema": "inspr.pharos.nix-deployment-evidence.v1", "source_revision": "f" * 40}))
                    elif cause == "main-rewrite":
                        cache = Path(fixture.orchestrator["cache_dir"]) / "nixcfg.git"
                        cache.parent.mkdir(parents=True)
                        cache_repo(cache, fixture.orchestrator["nixcfg_url"])
                        fixture.git(fixture.repo, "update-ref", "refs/heads/main", fixture.old)
                    else:
                        fixture.scenario["sudo_fail"] = True
                    fixture.tick()
                    state = fixture.state()
                    self.assertFalse(fixture.events("mailbox"))
                    state["pre_pair_failure"]["since"] -= 6 * 3600 + 1
                    Path(fixture.orchestrator["state_file"]).write_text(json.dumps(state))
                    fixture.tick()
                    fixture.tick()
                    self.assertEqual(len(fixture.events("mailbox")), 1)
                    self.assertEqual(len(fixture.events("secondary-telegram")), 1)
                    self.assertFalse(fixture.events("start"))
                    self.assertEqual(fixture.state()["failed"], [])
                finally:
                    fixture.stop()

    def test_unsubstituted_entrypoints_refuse_existing_placeholder_file(self):
        import execute as executor
        import orchestrate as controller
        for module, args in (("orchestrate.py", []), ("execute.py", [self.f.new, self.f.new_hnet, "dry-run",
                             self.f.new_version, self.f.manifest_sha, self.f.old, "f" * 32])):
            with self.subTest(module=module):
                settings = self.f.orchestrator if module == "orchestrate.py" else self.f.executor
                self.f.write(self.f.root / "@CONFIG@", json.dumps(settings))
                result = subprocess.run([sys.executable, "-B", str(SOURCE / module), *args],
                                        cwd=self.f.root, env=self.f.env, capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                entrypoint = controller if module == "orchestrate.py" else executor
                action = "tick" if module == "orchestrate.py" else "execute"
                with mock.patch.object(entrypoint, "CONFIG_FILE", "@CONFIG@"), \
                        mock.patch.object(sys, "argv", [module, *args]), \
                        mock.patch.object(Path, "read_bytes", return_value=json.dumps(settings).encode()) as read, \
                        mock.patch.object(entrypoint, action) as transaction:
                    with self.assertRaises(SystemExit):
                        entrypoint.main()
                    read.assert_not_called()
                    transaction.assert_not_called()
        self.assertFalse(self.f.events())

    def test_sudo_fixture_resolves_utilities_from_path(self):
        utility = self.f.bin / "cat"
        utility.write_text("#!" + sys.executable + "\nprint('PATH-resolved-cat')\n")
        utility.chmod(0o700)
        result = subprocess.run([str(self.f.bin / "sudo"), "-n", "cat", str(self.f.root / "evidence.json")],
                                env=self.f.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "PATH-resolved-cat\n")

    def test_vm_test_requires_latest_exact_revision_success(self):
        from orchestrate import vm_test
        good = {"id": 1, "head_sha": self.f.new_hnet, "status": "completed", "conclusion": "success"}
        bad = [{"workflow_runs": []}, {"workflow_runs": [{**good, "head_sha": self.f.old_hnet}]},
               {"workflow_runs": [{**good, "conclusion": None}]},
               {"workflow_runs": [{**good, "status": "in_progress", "conclusion": None}]},
               {"workflow_runs": [good, {**good, "id": 2, "status": "queued"}]}, {}, {"workflow_runs": None}]
        for response in bad:
            with self.subTest(response=response), mock.patch("orchestrate.run", return_value=json.dumps(response)):
                self.assertEqual(vm_test(self.f.new_hnet)[0], "manual")
        for conclusion in ("failure", "cancelled", "timed_out", "action_required", "neutral", "skipped", "stale", "startup_failure"):
            with self.subTest(conclusion=conclusion), mock.patch("orchestrate.run", return_value=json.dumps(
                    {"workflow_runs": [{**good, "conclusion": conclusion}]})):
                self.assertEqual(vm_test(self.f.new_hnet), ("failed", "vm_test_completed_" + conclusion))
        with mock.patch("orchestrate.run", side_effect=Manual("command_failed")):
            self.assertEqual(vm_test(self.f.new_hnet)[0], "manual")
        with mock.patch("orchestrate.run", return_value=json.dumps({"workflow_runs": [good]})) as call:
            self.assertEqual(vm_test(self.f.new_hnet)[0], "pass")
            self.assertIn("vm-test.yml/runs?head_sha=" + self.f.new_hnet, call.call_args.args[1][-1])

    def test_vm_test_error_blocks_live_before_executor(self):
        self.f.scenario["vm_test_error"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["gates"]["G5"], "manual")
        self.assertFalse(self.f.events("start"))
        self.assertFalse(self.f.events("switch"))

    def test_vm_test_error_is_recorded_but_dry_run_completes(self):
        self.f.scenario["vm_test_error"] = True
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "dry-run")
        self.assertEqual(self.f.terminal()["gates"]["G5"], "manual")
        self.assertIn("G5:manual", self.f.events("ticket")[0]["text"])

    def test_alarm_recipients_exclude_lead_on_both_routes(self):
        import shlex
        from orchestrate import alarm
        for remote_fail in (False, True):
            with self.subTest(remote_fail=remote_fail):
                def send(command, args, **kwargs):
                    if remote_fail and command == "ssh" and "mbx send " in args[-1]:
                        raise Manual("command_failed")
                    return ""

                with mock.patch("orchestrate.run", side_effect=send) as calls:
                    alarm(self.f.orchestrator, {"mode": "live", "nixcfg_rev": self.f.new,
                          "hausnetz_rev": self.f.new_hnet, "reason": "rollback_failed"})
                remote = [shlex.split(call.args[1][-1])[3] for call in calls.call_args_list
                          if call.args[0] == "ssh" and "mbx send " in call.args[1][-1]]
                local = [call.args[1][1] for call in calls.call_args_list
                         if call.args[0] == self.f.orchestrator["local_mailbox_command"]]
                for recipients in (remote, local):
                    self.assertNotIn("lead", recipients)
                self.assertEqual(remote, ["mac-lead"])
                self.assertEqual(local, ["mac-lead"] if remote_fail else [])

    def test_mailbox_failure_does_not_suppress_other_alarm_paths(self):
        from orchestrate import alarm
        self.f.scenario["mailbox_fail"] = "mac-lead"
        self.f.save()
        with mock.patch.dict(os.environ, self.f.env):
            alarm(self.f.orchestrator, {"mode": "live", "nixcfg_rev": self.f.new,
                  "hausnetz_rev": self.f.new_hnet, "reason": "rollback_failed"})
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.assertEqual([e["recipient"] for e in self.f.events("local-mailbox")], ["mac-lead"])
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)

    def alarm_cli(self):
        # No live switch or production command is reachable: all commands are PATH fakes.
        self.f.orchestrator.update(enabled=False, mode="dry-run")
        return self.f.tick(args=("--test-alarm",))

    def assert_alarm_tickets(self, ticket="OPS-705"):
        deliveries = [e for e in self.f.events() if e["kind"] in {"mailbox", "local-mailbox"}]
        self.assertTrue(deliveries)
        self.assertTrue(all(e["ticket"] == ticket for e in deliveries), deliveries)

    def assert_alarm_identity(self, nixcfg_rev, hausnetz_rev):
        generation = os.readlink(self.f.executor["system_profile"])
        self.assertNotIn(generation, ("", "unknown"))
        messages = [e["text"] for e in self.f.events()
                    if e["kind"] in {"mailbox", "local-mailbox", "secondary-telegram", "alarm", "telegram"}]
        self.assertTrue(messages)
        for message in messages:
            with self.subTest(message=message):
                self.assertIn("nixcfg=" + nixcfg_rev + " ", message)
                self.assertIn("hausnetz=" + hausnetz_rev + " ", message)
                self.assertIn("generation=" + generation + " ", message)
                self.assertNotIn("unknown", message)

    def test_alarm_ticket_is_separate_from_release_ticket_on_all_routes(self):
        self.f.scenario.update(health_fail=True, rollback_fail=True, mailbox_fail="mac-lead")
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["status"], "rollback_failed", result)
        self.assertEqual(result["mode"], "live")
        self.assertEqual([e["recipient"] for e in self.f.events("mailbox")], ["mac-lead"])
        self.assertEqual([e["recipient"] for e in self.f.events("local-mailbox")], ["mac-lead"])
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)
        self.assert_alarm_tickets()
        self.assertTrue(all(e["ticket"] == "HNET-570" for e in self.f.events("ticket")))
        self.assertTrue(self.f.events("ticket"))
        self.assert_alarm_identity(self.f.new, self.f.new_hnet)
        self.assertTrue(all(e["text"].startswith("ROLLBACK FAILED ") for e in self.f.events("mailbox")))

    def test_alarm_ticket_strict_validation(self):
        from orchestrate import alarm_ticket_args
        for ticket in ("OPS-705", "HN3-0", "AB-123"):
            self.assertEqual(alarm_ticket_args({"alarm_ticket": ticket}), ["-t", ticket])
        for ticket in ("", "A-1", "ops-705", "-OPS-705", "OPS-", "OPS-1\n", " OPS-1",
                       "OPS-1 ", "OPS_1", "OPS-+1", "OPS-1;id", "OPS-１", 705, [], False):
            with self.subTest(ticket=ticket):
                with self.assertRaises(Manual):
                    alarm_ticket_args({"alarm_ticket": ticket})
        self.f.orchestrator["alarm_ticket"] = "OPS-1\n"
        self.assertNotEqual(self.f.tick(expect_ok=False).returncode, 0)
        self.assertNotEqual(self.f.tick(args=("--test-alarm",), expect_ok=False).returncode, 0)
        self.assertFalse(self.f.events())

    def test_unset_alarm_ticket_still_sends_on_all_routes(self):
        for missing in (False, True):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory(prefix="t125-no-ticket-") as tmp:
                fixture = Fixture(Path(tmp))
                if missing:
                    fixture.orchestrator.pop("alarm_ticket")
                else:
                    fixture.orchestrator["alarm_ticket"] = None
                # Test alarms do not require a release ticket either.
                fixture.orchestrator["release_ticket"] = None
                fixture.scenario["mailbox_fail"] = "mac-lead"
                fixture.tick(args=("--test-alarm",))
                for kind in ("mailbox", "local-mailbox"):
                    deliveries = fixture.events(kind)
                    self.assertEqual([e["recipient"] for e in deliveries], ["mac-lead"])
                    self.assertTrue(all(e["ticket"] is None for e in deliveries))
                self.assertEqual(len(fixture.events("secondary-telegram")), 1)

    def test_real_rollback_alarm_without_ticket_still_sends(self):
        self.f.orchestrator["alarm_ticket"] = None
        self.f.scenario.update(health_fail=True, rollback_fail=True, mailbox_fail="mac-lead")
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "rollback_failed")
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.assertEqual(len(self.f.events("local-mailbox")), 1)
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)
        self.assert_alarm_tickets(None)
        self.assert_alarm_identity(self.f.new, self.f.new_hnet)

    def assert_alarm_chain(self, *, remote=True, fallback=False):
        expected = ["mac-lead"]
        self.assertEqual([e["recipient"] for e in self.f.events("mailbox")], expected if remote else [])
        self.assertEqual([e["recipient"] for e in self.f.events("local-mailbox")], expected if fallback else [])
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)
        messages = [e["text"] for e in self.f.events()
                    if e["kind"] in {"mailbox", "local-mailbox", "secondary-telegram", "alarm"}]
        self.assertTrue(messages)
        self.assertEqual(len(set(messages)), 1)
        self.assertTrue(messages[0].startswith("TEST (no action): "))  # LEAD 2026-11-27: Markus must not be alarmed
        self.assert_alarm_tickets()

    def test_test_alarm_remote_success_without_fallback(self):
        self.alarm_cli()
        self.assert_alarm_chain()
        self.assertFalse(self.f.events("ssh"))
        self.assertFalse(self.f.events("ticket"))
        self.assertFalse(Path(self.f.orchestrator["alarm_file"]).exists())

    def test_test_alarm_missing_file_falls_back_to_local_mailbox(self):
        self.f.orchestrator["mailbox_remote_file"] = str(self.f.root / "absent")
        result = self.alarm_cli()
        self.assert_alarm_chain(remote=False, fallback=True)
        self.assertIn("remote mailbox file missing/invalid", result.stderr)

    def test_test_alarm_invalid_file_falls_back_to_local_mailbox(self):
        Path(self.f.orchestrator["mailbox_remote_file"]).write_text(
            "host=fixture-agents\nport=2222\nuser=agents\njunk=true\n")
        result = self.alarm_cli()
        self.assert_alarm_chain(remote=False, fallback=True)
        self.assertIn("remote mailbox file missing/invalid", result.stderr)

    def test_remote_mac_lead_failure_falls_back_without_duplicate_csb1(self):
        with tempfile.TemporaryDirectory(prefix="t125-alarm-") as root:
            fixture = Fixture(Path(root))
            fixture.scenario["mailbox_fail"] = "mac-lead"
            fixture.orchestrator["enabled"] = False
            result = fixture.tick(args=("--test-alarm",))
            self.assertEqual([e["recipient"] for e in fixture.events("mailbox")], ["mac-lead"])
            self.assertEqual([e["recipient"] for e in fixture.events("local-mailbox")], ["mac-lead"])
            self.assertEqual(len(fixture.events("secondary-telegram")), 1)
            self.assertIn("remote mailbox mac-lead", result.stderr)

    def test_csb1_failure_is_logged_after_mailbox_fallback(self):
        self.f.orchestrator["mailbox_remote_file"] = str(self.f.root / "absent")
        self.f.scenario["secondary_telegram_fail"] = True
        result = self.alarm_cli()
        self.assert_alarm_chain(remote=False, fallback=True)
        self.assertIn("alarm route failed: csb1 Telegram", result.stderr)

    def test_local_mailbox_failure_does_not_suppress_csb1(self):
        self.f.orchestrator["mailbox_remote_file"] = str(self.f.root / "absent")
        self.f.scenario["local_mailbox_fail"] = "mac-lead"
        result = self.alarm_cli()
        self.assert_alarm_chain(remote=False, fallback=True)
        self.assertIn("local mailbox mac-lead", result.stderr)

    def test_mailbox_target_strictly_rejects_junk(self):
        from orchestrate import mailbox_target
        path = self.f.root / "mbx-remote"
        valid = "host=fixture-agents\nport=2222\nuser=agents\n"
        junk = [valid + "extra=yes\n", valid + "\n", valid.replace("host=", " host="),
                valid.replace("user=", "host="), valid.replace("user=", "username="),
                valid.replace("2222", "0"), valid.replace("2222", "65536"),
                valid.replace("2222", "+22"), valid.replace("2222", "22 "),
                valid.replace("2222", "2_2"), valid.replace("agents\n", "Agents\n"),
                valid.replace("user=agents", "user=agents;id"), valid.replace("user=agents", "user="),
                valid.replace("fixture-agents", "-option"), valid.replace("fixture-agents", "a/b"),
                valid.replace("fixture-agents", "a b"), valid.replace("fixture-agents", "a;id"),
                valid.replace("fixture-agents", "$(id)"), valid.replace("fixture-agents", "a_underscore"),
                valid.replace("fixture-agents", "fe80::1%scope"), valid.replace("\n", "\r\n"),
                "host=a\nport=22\n", "\xff", "x" * 4097]
        for value in junk:
            with self.subTest(value=value):
                path.write_bytes(value.encode("latin1"))
                with self.assertRaises((Manual, UnicodeError)):
                    mailbox_target(path)

    def test_mailbox_target_accepts_hostnames_ipv4_ipv6_and_port_boundaries(self):
        from orchestrate import mailbox_target
        path = self.f.root / "mbx-remote"
        for host in ("fixture-agents", "mbx.example.test", "192.0.2.1", "2001:db8::1", "::1"):
            for port in (1, 65535):
                with self.subTest(host=host, port=port):
                    path.write_text(f"user=_agents-1\nhost={host}\nport={port}")
                    self.assertEqual(mailbox_target(path), (host, port, "_agents-1"))

    def test_test_alarm_leaves_existing_state_and_deploy_paths_untouched(self):
        state = Path(self.f.orchestrator["state_file"])
        alarm_file = Path(self.f.orchestrator["alarm_file"])
        self.f.write(state, 'existing state: do not parse or change\n')
        self.f.write(alarm_file, 'previous alarm\n')
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_mode)
                  for path in (state, alarm_file, self.f.root / "evidence.json", self.f.root / "deploy.lock")}
        self.alarm_cli()
        self.assert_alarm_chain()
        for path, snapshot in before.items():
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_mode), snapshot)
        self.assertEqual(Path(self.f.executor["current_system"]).resolve(), self.f.old_system)
        self.assertFalse((self.f.root / "remote-state").exists())
        self.assertFalse((self.f.root / "cache").exists())
        self.assertFalse((self.f.root / "exports").exists())
        self.assertEqual({e["kind"] for e in self.f.events()}, {"mailbox", "alarm", "secondary-telegram"})

    def test_test_alarm_does_not_create_state_or_deploy_directories(self):
        self.alarm_cli()
        self.assertFalse(Path(self.f.orchestrator["state_file"]).parent.exists())
        self.assertFalse((self.f.root / "cache").exists())
        self.assertFalse((self.f.root / "remote-state").exists())

    def test_test_alarm_is_explicit_and_rejects_deployment_flags(self):
        self.f.orchestrator["enabled"] = False
        self.f.tick()
        self.assertFalse(self.f.events())
        for args in (("--test-alarm", "--once", "--dry-run"), ("--test-alarm", "--dry-run"),
                     ("--test-alarm", "--once"), ("--test-alarm", "--live"), ("--test",)):
            self.assertNotEqual(self.f.tick(args=args, expect_ok=False).returncode, 0)
        self.assertFalse(self.f.events())

    def test_preflight_missing_mailbox_file_uses_full_fallback_once(self):
        self.f.orchestrator["mailbox_remote_file"] = str(self.f.root / "absent")
        with mock.patch.dict(os.environ, self.f.env), \
                mock.patch("orchestrate.cache_repo", side_effect=Manual("command_failed")), \
                mock.patch("orchestrate.time.time", return_value=1000) as stamp, \
                mock.patch("sys.stderr") as log:
            tick(self.f.orchestrator)
            stamp.return_value += 6 * 3600
            tick(self.f.orchestrator)
            tick(self.f.orchestrator)
        self.assertFalse(self.f.events("mailbox"))
        self.assertEqual([e["recipient"] for e in self.f.events("local-mailbox")], ["mac-lead"])
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)
        self.assertIn("CD PREFLIGHT UNAVAILABLE", self.f.events("secondary-telegram")[0]["text"])
        self.assertIn("remote mailbox file missing/invalid", str(log.write.call_args_list))

    def test_rollback_failure_missing_mailbox_file_falls_back_once(self):
        self.f.orchestrator["mailbox_remote_file"] = str(self.f.root / "absent")
        self.f.scenario.update(health_fail=True, rollback_fail=True)
        output = self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "rollback_failed")
        self.assertFalse(self.f.events("mailbox"))
        self.assertEqual([e["recipient"] for e in self.f.events("local-mailbox")], ["mac-lead"])
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)
        self.assert_alarm_tickets()
        self.assert_alarm_identity(self.f.new, self.f.new_hnet)
        self.assertIn("remote mailbox file missing/invalid", output.stderr)
        self.f.tick("live")
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)
        self.assertEqual(len(self.f.events("local-mailbox")), 1)

    def test_dry_run_never_alarms_on_executor_failure(self):
        from orchestrate import alarm
        self.f.scenario["crash"] = True
        self.f.tick()
        # Exercise the transport boundary too: reports suppress dry-run alarms
        # before calling it, but direct callers must remain quiet as well.
        with mock.patch("orchestrate.run") as route:
            self.assertFalse(alarm(self.f.orchestrator, {"mode": "dry-run", "nixcfg_rev": self.f.new,
                                                       "hausnetz_rev": self.f.new_hnet}))
            route.assert_not_called()
        self.assertFalse(Path(self.f.orchestrator["alarm_file"]).exists())
        self.assertFalse(self.f.events("mailbox"))
        self.assertFalse(self.f.events("secondary-telegram"))

    def test_dry_run_measures_memory_peak_into_status_and_ticket(self):
        self.f.tick()
        self.assertEqual(self.f.terminal()["memory_peak_bytes"], 536870912)
        token = self.f.terminal()["run_id"]
        self.assertEqual(self.f.events("memory-peak")[0]["unit"], "hausnetz-cd-" + token + ".service")
        self.assertIn("memory_peak_bytes=536870912", self.f.events("ticket")[0]["text"])
        self.assertIn("--property=MemoryAccounting=yes", self.f.events("start")[0]["args"])
        events = self.f.events()
        self.assertLess(next(i for i, e in enumerate(events) if e["kind"] == "dry-activate"),
                        next(i for i, e in enumerate(events) if e["kind"] == "memory-peak"))

    def test_memory_peak_unavailable_is_explicit_without_blocking_dry_run(self):
        self.f.scenario["memory_peak"] = "[not set]"
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "dry-run")
        self.assertIsNone(self.f.terminal()["memory_peak_bytes"])
        self.assertEqual(self.f.terminal()["memory_peak_reason"], "systemd_memory_peak_unavailable")

    def test_disabled_once_dry_run_runs_full_chain_and_forces_mode(self):
        self.f.orchestrator.update(enabled=False, mode="live")
        self.f.tick(args=("--once", "--dry-run"))
        self.assertIsNone(self.f.state()["pending"], "manual dry-run must not await live acknowledgement")
        result = self.f.terminal()
        self.assertEqual(result["status"], "dry-run")
        self.assertEqual(result["mode"], "dry-run")
        self.assertEqual(result["gates"]["G1"], "pass")
        self.assertEqual(result["gates"]["G3"], "pass")
        self.assertTrue(self.f.events("prepare"))
        self.assertTrue(self.f.events("start"))
        self.assertTrue(self.f.events("ticket"))
        self.assertFalse(self.f.events("http"))
        self.assertFalse(self.f.events("switch"))
        self.assertFalse(self.f.events("telegram"))
        self.assertFalse(self.f.events("mailbox"))

    def test_once_requires_both_flags_and_refuses_live_pending(self):
        for args in (("--once",), ("--dry-run",), ("--once", "--live")):
            with self.subTest(args=args):
                self.assertNotEqual(self.f.tick(args=args, expect_ok=False).returncode, 0)
        state = {"schema": "inspr.hausnetz-cd-state.v1", "attempted": {}, "failed": [], "reports": {},
                 "pending": {"mode": "live", "nixcfg_rev": self.f.new, "hausnetz_rev": self.f.new_hnet,
                             "run_id": "f" * 32, "run_key": self.f.key, "deadline": time.time() + 0.2}, "sequence": 0}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.assertNotEqual(self.f.tick(args=("--once", "--dry-run"), expect_ok=False).returncode, 0)
        self.assertFalse(self.f.events())


    def rehearsal(self, variant="A"):
        self.f.orchestrator["enabled"] = False
        self.f.scenario["activation"] = ("Not checking switch inhibitors (action = dry-activate)\n"
                                         "would activate the configuration...")
        self.f.scenario["activation_stderr"] = True
        self.f.tick(args=("rehearse", "--variant", variant, "--reason", "  operator rehearsal check  "))
        return self.f.terminal()

    def test_rehearsal_chatter_accepts_real_capture_and_empty_only(self):
        from execute import rehearsal_units
        capture = ("Not checking switch inhibitors (action = dry-activate)\n"
                   "would activate the configuration...\n")
        rehearsal_units(capture)
        rehearsal_units("")
        for line in ("would start the following units: polkit.service",
                     "would stop the following units: polkit.service",
                     "would reload the following units: dbus-broker.service",
                     "would restart the following units: hausnetz.service",
                     "unknown dry-activate output", capture.splitlines()[0] + " "):
            with self.subTest(line=line), self.assertRaisesRegex(Manual, "rehearsal_activation_not_empty"):
                rehearsal_units(capture + line + "\n")

    def test_rehearsal_requires_reason_before_any_work(self):
        arguments = ("rehearse", "--variant", "A")
        result = self.f.tick(args=arguments, expect_ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("rehearse requires --reason <text>", result.stderr)
        self.assertFalse(self.f.events())
        self.assertFalse(Path(self.f.orchestrator["state_file"]).parent.exists())
        self.assertFalse(Path(self.f.orchestrator["cache_dir"]).exists())
        self.assertFalse(Path(self.f.executor["state_dir"]).exists())

    def test_rehearsal_forward_fixture_rejects_unit_or_unknown_lines(self):
        capture = ("Not checking switch inhibitors (action = dry-activate)\n"
                   "would activate the configuration...\n")
        self.f.scenario["activation_stderr"] = True
        for line in ("would start the following units: polkit.service",
                     "would reload the following units: dbus-broker.service",
                     "would restart the following units: hausnetz.service", "unknown dry-activate output"):
            with self.subTest(line=line):
                self.f.scenario["activation"] = capture + line
                self.f.tick(args=("rehearse", "--variant", "A", "--reason", "activation guard check"))
                self.assertEqual(self.f.terminal()["reason"], "rehearsal_activation_not_empty")
                self.assertEqual(self.f.terminal()["status"], "rehearsal_aborted")
                self.assertFalse(self.f.events("switch"))
        self.f.scenario["activation"] = ""
        self.f.tick(args=("rehearse", "--variant", "A", "--reason", "empty activation check"))
        self.assertEqual(self.f.terminal()["status"], "rolled_back")
        self.assertEqual(len(self.f.events("switch")), 2)

    def test_rehearsal_rollback_fixture_rejects_unit_or_unknown_lines(self):
        capture = ("Not checking switch inhibitors (action = dry-activate)\n"
                   "would activate the configuration...\n")
        for line in ("would start the following units: polkit.service",
                     "would reload the following units: dbus-broker.service",
                     "would restart the following units: hausnetz.service", "unknown dry-activate output"):
            with self.subTest(line=line), tempfile.TemporaryDirectory(prefix="t125-rollback-gate-") as tmp:
                fixture = Fixture(Path(tmp))
                try:
                    fixture.scenario.update(activation=capture, activation_stderr=True,
                                            rehearsal_rollback_output=capture + line)
                    fixture.tick(args=("rehearse", "--variant", "A", "--reason", "rollback gate check"))
                    self.assertEqual(fixture.terminal()["status"], "rehearsal_aborted")
                    self.assertEqual(fixture.terminal()["reason"], "rehearsal_activation_not_empty")
                    self.assertEqual(len(fixture.events("switch")), 1)
                finally:
                    fixture.stop()

    def test_rehearsal_reason_validation_and_shell_quoting(self):
        arguments = ("rehearse", "--variant", "A", "--reason")
        for value in ("", "  ", "x" * 501, "leading\n", "tab\tinside", "control\x7f", "control\x85",
                      "format\u202e", "line\u2028separator"):
            with self.subTest(value=repr(value)):
                result = self.f.tick(args=(*arguments, value), expect_ok=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("rehearse", result.stderr)
        for extra in ((), ("--once",), ("operator", "rehearsal")):
            with self.subTest(extra=extra):
                self.assertNotEqual(self.f.tick(args=(*arguments, *extra), expect_ok=False).returncode, 0)
        from orchestrate import rehearsal_reason
        self.assertEqual(rehearsal_reason("x" * 500), "x" * 500)
        self.assertEqual(rehearsal_reason("  inspect $(true); `true` 'quoted'  "),
                         "inspect $(true); `true` 'quoted'")
        with self.assertRaises(Manual):
            rehearsal_reason("nul\x00inside")
        self.assertFalse(self.f.events())
        self.assertFalse(Path(self.f.orchestrator["state_file"]).parent.exists())
        self.assertFalse(Path(self.f.executor["state_dir"]).exists())

    def test_rehearsal_probe_commands_send_no_message(self):
        from orchestrate import rehearsal_preflight, rehearsal_probe_command
        config = self.f.orchestrator
        original = copy.deepcopy(config)
        csb1 = rehearsal_probe_command(config, "csb1")
        mailbox = rehearsal_probe_command(config, "remote mailbox")
        self.assertEqual(csb1, [*config["secondary_telegram_command"][:-1], "true"])
        self.assertEqual(mailbox, ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                                   "-o", "StrictHostKeyChecking=yes", "-p", "2222",
                                   "agents@fixture-agents", "true"])
        self.assertEqual(config, original)
        with mock.patch("orchestrate.run", return_value="") as probe:
            rehearsal_preflight(config)
        self.assertEqual(probe.call_args_list, [mock.call(csb1[0], csb1[1:], data="", timeout=45),
                                               mock.call(mailbox[0], mailbox[1:], data="", timeout=45)])
        self.assertFalse(self.f.events())

    def test_rehearsal_route_failure_refuses_before_state_or_token(self):
        for route in ("csb1", "remote mailbox"):
            with self.subTest(route=route):
                self.f.scenario["probe_fail"] = route
                result = self.f.tick(args=("rehearse", "--variant", "A", "--reason", "route check"),
                                     expect_ok=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("alarm route unavailable: " + route, result.stderr)
                self.assertTrue(self.f.events("alarm-route-probe"))
                self.assertTrue(all(e["kind"] == "alarm-route-probe" and e["text"] == ""
                                    and e["args"][-1] == "true" for e in self.f.events()))
                # Lock/child ownership directories may exist, but a refused
                # probe must not create deployment state or leave a child.
                self.assertFalse(Path(self.f.orchestrator["state_file"]).exists())
                self.assertFalse((Path(self.f.orchestrator["state_file"]).parent / "controller-children.json").exists())
                self.assertFalse(Path(self.f.executor["state_dir"]).exists())

    def test_rehearsal_route_failure_preserves_existing_state_without_reporting(self):
        state_path = Path(self.f.orchestrator["state_file"])
        self.f.write(state_path, json.dumps(self.f.live_state))
        before = state_path.read_bytes()
        self.f.scenario["probe_fail"] = "remote mailbox"
        result = self.f.tick(args=("rehearse", "--variant", "B", "--reason", "route check"), expect_ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(state_path.read_bytes(), before)
        self.assertTrue(all(e["kind"] == "alarm-route-probe" for e in self.f.events()))

    def test_rehearsal_invalid_routes_refuse_without_sending(self):
        from orchestrate import AlarmRouteUnavailable, rehearsal_preflight
        for command in ([], ["sender"], ["sender", "target", "message"], ["ssh", None, "command"]):
            with self.subTest(command=command), mock.patch("orchestrate.run") as probe:
                with self.assertRaisesRegex(AlarmRouteUnavailable, "alarm route unavailable: csb1"):
                    rehearsal_preflight({**self.f.orchestrator, "secondary_telegram_command": command})
                probe.assert_not_called()
        Path(self.f.orchestrator["mailbox_remote_file"]).write_text("invalid endpoint\n")
        with mock.patch("orchestrate.run", return_value="") as probe:
            with self.assertRaisesRegex(AlarmRouteUnavailable, "alarm route unavailable: remote mailbox"):
                rehearsal_preflight(self.f.orchestrator)
            self.assertEqual(probe.call_count, 1)

    def test_rehearsal_a_real_switch_and_rollback_without_changes(self):
        result = self.rehearsal()
        self.assertEqual(result["status"], "rolled_back", result)
        self.assertEqual(result["rollback_health"], "pass")
        self.assertEqual(result["rehearsal_reason"], "operator rehearsal check")
        self.assertTrue(self.f.events("ticket")[0]["text"].endswith(
            ' mode=rehearse status=rolled_back rehearsal_reason="operator rehearsal check"'))
        self.assertEqual(result["new_proof"]["revision"], self.f.old_hnet)
        self.assertNotEqual(result["new_proof"]["expected_revision"], self.f.old_hnet)
        self.assertEqual(result["old_proof"]["expected_revision"], self.f.old_hnet)
        self.assertEqual(result["readback_before"], result["readback_after_switch"])
        self.assertEqual(result["readback_before"], result["readback_after"])
        self.assertEqual([e["target"] for e in self.f.events("switch")], [str(self.f.old_system)] * 2)
        self.assertFalse(self.f.events("profile"))
        self.assertFalse(self.f.events("nix"))
        self.assertFalse(self.f.events("acceptance"))
        self.assertEqual(len(self.f.events("telegram")), 1)
        self.assertTrue(self.f.events("telegram")[0]["text"].startswith("TEST (no action): "))
        self.assertFalse(self.f.events("mailbox"))
        self.assertFalse(self.f.events("secondary-telegram"))
        self.assertEqual([e["route"] for e in self.f.events("alarm-route-probe")], ["csb1", "remote mailbox"])
        self.assertEqual([e["kind"] for e in self.f.events()[:2]], ["alarm-route-probe"] * 2)
        self.assertNotIn("disabled", self.f.state())
        self.assertFalse(list(Path(self.f.executor["state_dir"]).glob("rehearsal-token-*")))

    def test_rehearsal_b_exact_alarm_counts_and_latch(self):
        result = self.rehearsal("B")
        self.assertEqual(result["status"], "rollback_failed", result)
        self.assertNotEqual(result["old_proof"]["expected_revision"], self.f.old_hnet)
        self.assertEqual(result["readback_before"], result["readback_after"])
        self.assertEqual(len(self.f.events("switch")), 2)
        for kind, count in (("telegram", 1), ("secondary-telegram", 1), ("mailbox", 1)):
            self.assertEqual(len(self.f.events(kind)), count)
            self.assertTrue(all(e["text"].startswith("TEST (no action): ") for e in self.f.events(kind)))
        self.assertTrue(self.f.state()["disabled"])
        self.assertTrue(Path(self.f.orchestrator["alarm_file"]).exists())
        self.assert_alarm_tickets()
        self.assert_alarm_identity(self.f.old, self.f.old_hnet)
        ticket = self.f.events("ticket")[0]["text"]
        self.assertTrue(ticket.startswith("TEST (no action): "))
        self.assertIn("nixcfg=" + self.f.old + " hausnetz=" + self.f.old_hnet + " ", ticket)
        self.assertTrue(ticket.endswith(
            ' mode=rehearse status=rollback_failed rehearsal_reason="operator rehearsal check"'))
        self.assertEqual(result["rehearsal_reason"], "operator rehearsal check")
        events = self.f.events()
        self.f.tick(args=("--once", "--dry-run"))
        self.assertEqual(self.f.events(), events)
        self.assertTrue(self.f.state()["disabled"])

    def test_rehearsal_b_fallback_uses_normal_chain_once(self):
        Path(self.f.orchestrator["mailbox_remote_file"]).unlink()
        self.assertEqual(self.rehearsal("B")["status"], "rollback_failed")
        self.assertEqual(len(self.f.events("telegram")), 1)
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)
        self.assertEqual(len(self.f.events("local-mailbox")), 1)
        self.assertTrue(all(e["text"].startswith("TEST (no action): ") for e in self.f.events("local-mailbox")))
        self.assert_alarm_tickets()
        self.assert_alarm_identity(self.f.old, self.f.old_hnet)

    def test_rehearsal_refuses_missing_token_and_real_target(self):
        self.f.scenario["activation"] = ""
        self.f.save()
        args = ("rehearse", "--variant", "A", "--token", "a" * 32, "--run-id", "b" * 32)
        subprocess.run([str(self.f.executor_path), *args], env=self.f.env, capture_output=True, timeout=10)
        path = Path(self.f.executor["state_dir"]) / "results" / ("b" * 32 + ".json")
        self.assertEqual(json.loads(path.read_text())["status"], "rehearsal_aborted")
        self.assertEqual(json.loads(path.read_text())["reason"], "rehearsal_token_missing_or_mismatch")
        self.assertFalse(self.f.events("switch"))
        for extra in ((self.f.new,), ("--nixcfg-rev", self.f.new)):
            result = subprocess.run([str(self.f.executor_path), *args, *extra], env=self.f.env,
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 2)
        self.assertFalse(self.f.events("switch"))

    def test_rehearsal_refuses_nonempty_activation(self):
        self.f.tick(args=("rehearse", "--variant", "A", "--reason", "unit guard check"))
        self.assertEqual(self.f.terminal()["status"], "rehearsal_aborted")
        self.assertFalse(self.f.events("switch"))
        self.assertTrue(all(e["text"].startswith("TEST (no action): ") for e in self.f.events("mailbox")))

    def test_rehearsal_aborts_on_service_generation_or_boot_change(self):
        for scenario in ("rehearsal_restart", "rehearsal_generation", "rehearsal_boot_change"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory(prefix="t125-rehearsal-") as tmp:
                fixture = Fixture(Path(tmp))
                try:
                    fixture.scenario.update(activation="would activate the configuration...")
                    fixture.scenario[scenario] = True
                    fixture.tick(args=("rehearse", "--variant", "A", "--reason", "readback guard check"))
                    self.assertEqual(fixture.terminal()["status"], "rehearsal_aborted")
                    self.assertEqual(len(fixture.events("switch")), 1)
                    self.assertIn("disabled", fixture.state())
                    self.assertEqual(len(fixture.events("secondary-telegram")), 1)
                finally:
                    fixture.stop()

    def test_rehearsal_rechecks_empty_activation_before_rollback(self):
        self.f.scenario["rehearsal_rollback_units"] = True
        result = self.rehearsal()
        self.assertEqual(result["status"], "rehearsal_aborted")
        self.assertEqual(result["reason"], "rehearsal_activation_not_empty")
        self.assertEqual(len(self.f.events("switch")), 1)

    def test_rehearsal_boot_readback_requires_default_and_entries(self):
        from execute import rehearsal_readback
        def response(_command, args):
            if "--list-generations" in args:
                return "1 fixture generation"
            return "a" * 32 if "--property=InvocationID" in args else "123"
        config = self.f.executor
        with mock.patch("execute.run", side_effect=response):
            before = rehearsal_readback(config)
            self.assertEqual(before["boot_default"]["assignments"], ['"saved"'])
            self.assertEqual(before["boot_default"]["environment"], ["saved_entry=fixture"])
            for text in ("", "set default=0\n", "menuentry fixture {}\n",
                         "set default=0\nmenuentry fixture {\n}\n"):
                self.f.write(self.f.root / "boot/grub/grub.cfg", text)
                with self.subTest(text=text), self.assertRaises(Manual):
                    rehearsal_readback(config)

    def test_rehearsal_holds_shared_lock(self):
        with open(self.f.executor["lock_file"]) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.f.tick(args=("rehearse", "--variant", "A", "--reason", "shared lock check"))
        self.assertFalse(self.f.events("switch"))
        self.assertIsNone(self.f.state()["pending"])

    def test_latch_blocks_timer_and_once_and_never_clears_itself(self):
        state = {**self.f.live_state, "disabled": {"at": "fixture", "alarmed": False}}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        for args in ((), (), ("--once", "--dry-run")):
            self.f.tick(args=args)
            self.assertIn("disabled", self.f.state())
            self.assertTrue(self.f.state()["disabled"])
        self.assertFalse(self.f.events("ssh"))
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)

    def test_latch_written_on_first_real_rollback_failure(self):
        self.f.scenario.update(health_fail=True, rollback_fail=True)
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "rollback_failed")
        self.assertIn("disabled", self.f.state())
        self.assertTrue(self.f.state()["disabled"])
        # Detached release belongs to the completed transaction. Settle it
        # before checking that a subsequent disabled tick performs no work.
        deadline = time.monotonic() + 2
        while not self.f.events("acceptance-release") and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(self.f.events("acceptance-release"))
        before = self.f.events()
        self.f.tick()
        self.assertEqual(self.f.events(), before)

    def test_latch_recovers_unsent_failure_alarm_after_controller_crash(self):
        from orchestrate import finish
        result = {"schema": "inspr.pharos.guarded-deploy-result.v1", "status": "rollback_failed",
                  "mode": "live", "nixcfg_rev": self.f.new, "hausnetz_rev": self.f.new_hnet,
                  "run_key": self.f.key, "run_id": "c" * 32}
        with mock.patch("orchestrate.report", side_effect=RuntimeError("crash")), self.assertRaises(RuntimeError):
            finish(self.f.orchestrator, self.f.live_state, result)
        self.assertIn("disabled", self.f.state())
        self.assertFalse(self.f.state()["disabled"]["alarmed"])
        self.f.tick()
        self.assertTrue(self.f.state()["disabled"]["alarmed"])
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)
        self.assertIn("ROLLBACK FAILED", self.f.events("mailbox")[0]["text"])
        before = self.f.events()
        self.f.tick()
        self.assertEqual(self.f.events(), before)
        self.assertFalse(self.f.events("start"))

    def test_clear_disable_requires_reason_and_preserves_history(self):
        state = {**self.f.live_state, "disabled": {"alarmed": True}, "failed": [self.f.new_hnet]}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        for args in (("--clear-disable",), ("--clear-disable", "--reason", " "),
                     ("--clear-disable", "--reason", "reviewed", "--once", "--dry-run")):
            self.assertEqual(self.f.tick(args=args, expect_ok=False).returncode, 2)
        self.f.tick(args=("--clear-disable", "--latch", "--reason", "operator inspected recovery"))
        self.assertNotIn("disabled", self.f.state())
        self.assertEqual(self.f.state()["failed"], [self.f.new_hnet])
        self.assertEqual(self.f.state()["disable_cleared"]["reason"], "operator inspected recovery")
        self.assertFalse(self.f.events())

    def attended_setup(self):
        self.f.live_state.pop("attended_remaining", None)
        self.f.auto_ack = False

    def test_attended_counter_initializes_three_and_no_ack_no_switch(self):
        self.attended_setup()
        self.f.tick("live")
        pending = self.f.state()["pending"]
        self.assertEqual(self.f.state()["attended_remaining"], 3)
        self.assertEqual(pending["phase"], "awaiting_ack")
        self.f.tick()
        self.assertFalse(self.f.events("start"))
        self.assertFalse(self.f.events("switch"))
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.assertIn("awaiting attended ack", self.f.events("mailbox")[0]["text"])

    def test_attended_ack_timeout_pauses_same_main_later_main_needs_fresh_ack(self):
        self.attended_setup()
        self.f.tick("live")
        state = self.f.state()
        state["pending"]["ack_deadline"] = 0
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "ack_timeout")
        self.assertEqual(self.f.state()["attended_remaining"], 3)
        self.f.tick()
        self.assertFalse(self.f.events("start"))
        self.assertFalse(self.f.events("switch"))
        self.assertEqual(len(self.f.events("mailbox")), 2)
        self.assertIn("ack timeout, nixcfg main paused; later main needs fresh ack; use --disable to stop CD",
                      self.f.events("mailbox")[-1]["text"])
        self.assertIn("generation=" + os.readlink(self.f.executor["system_profile"]), self.f.events("mailbox")[-1]["text"])
        self.assertIn("reason=attended_ack_timeout", self.f.events("mailbox")[-1]["text"])
        self.assertEqual(self.f.state()["attempted"][self.f.key].get("nixcfg_rev"), self.f.new)
        self.assert_main_refusal_quiet()
        self.f.pin(self.f.new_hnet, 3)
        self.f.new = self.f.commit(self.f.repo)
        self.f.tick()
        pending = self.f.state()["pending"]
        self.assertEqual(pending["phase"], "awaiting_ack")
        self.assertEqual(pending["nixcfg_rev"], self.f.new)
        self.f.write(Path(self.f.orchestrator["state_file"]).parent / ("ack-live-" + pending["run_id"]),
                     pending["run_id"])
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertEqual(len(self.f.events("switch")), 1)

    def test_attended_ack_is_run_scoped_and_counter_decrements_on_success(self):
        self.attended_setup()
        self.f.tick("live")
        pending = self.f.state()["pending"]
        root = Path(self.f.orchestrator["state_file"]).parent
        self.f.write(root / ("ack-live-" + pending["run_id"]), "wrong token")
        self.f.tick()
        self.assertFalse(self.f.events("switch"))
        self.f.write(root / ("ack-live-" + pending["run_id"]), pending["run_id"])
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertEqual(self.f.state()["attended_remaining"], 2)
        self.assertEqual(len(self.f.events("switch")), 1)

    def test_attended_timely_file_survives_next_tick_after_deadline(self):
        self.attended_setup()
        self.f.tick("live")
        state = self.f.state()
        pending = state["pending"]
        ack = Path(self.f.orchestrator["state_file"]).parent / ("ack-live-" + pending["run_id"])
        self.f.write(ack, pending["run_id"])
        written = ack.stat().st_mtime
        pending["ack_deadline"] = written + 0.01
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        time.sleep(0.02)
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertEqual(self.f.state()["attended_remaining"], 2)

    def test_stop_past_deadline_while_awaiting_ack_is_no_unknown(self):
        self.attended_setup()
        self.f.tick("live")
        state = self.f.state()
        first = state["pending"]
        self.assertEqual(first["phase"], "awaiting_ack")
        # The workstation slept past the whole poll budget; then the stop came.
        first["deadline"] = time.time() - 1
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.operator_stop()
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "operator_disabled")
        self.assertNotIn("disabled", self.f.state())
        self.assertIn("operator_stop", self.f.state())
        self.assertFalse(self.f.state()["attempted"])
        self.assertFalse(self.f.state()["failed"])
        self.assertFalse([e for e in self.f.events("alarm") if "awaiting attended ack" not in e["text"]])
        # The stop holds until it is cleared; then a new run needs a new ack.
        self.f.tick()
        self.assertIsNone(self.f.state()["pending"])
        self.f.tick(args=("--clear-disable", "--reason", "inspected stop"))
        self.f.write(Path(self.f.orchestrator["state_file"]).parent / ("ack-live-" + first["run_id"]), first["run_id"])
        self.f.tick()
        self.f.tick()
        second = self.f.state()["pending"]
        self.assertEqual(second["phase"], "awaiting_ack")
        self.assertNotEqual(second["run_id"], first["run_id"])
        self.assertFalse(self.f.events("start"))
        self.assertFalse(self.f.events("switch"))

    def test_attended_failure_does_not_decrement(self):
        self.attended_setup()
        self.f.auto_ack = True
        self.f.scenario["health_fail"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")
        self.assertEqual(self.f.state()["attended_remaining"], 3)

    def test_executor_live_without_ack_refuses(self):
        self.f.executor["backup_ack_timeout"] = 0.05
        self.f.execute(mode="live")
        self.assertEqual(self.f.result()["status"], "manual")
        self.assertEqual(self.f.result()["reason"], "attended_ack_missing")
        self.assertFalse(self.f.events("switch"))

    def test_infra_preflight_busy_withholds_ack_and_retries(self):
        self.attended_setup()
        self.f.scenario["acceptance_preflight_busy"] = True
        self.f.tick("live")
        self.assertIsNone(self.f.state()["pending"])
        result = self.f.terminal()
        self.assertEqual(result["status"], "acceptance_infra_unavailable")
        self.assertEqual(result["reason"], "acceptance_infra_unavailable")
        self.assertEqual(result["rollback"], "not_required")
        self.assertIs(result["switched"], False)
        self.assertFalse(self.f.events("switch"))
        self.assertFalse(list(Path(self.f.executor["state_dir"]).glob("ack-[0-9a-f]*")))
        self.assertFalse(list((Path(self.f.executor["state_dir"]) / "attempted").glob("*.json")))
        state = self.f.state()
        self.assertFalse(state["failed"])
        self.assertFalse(state["attempted"])
        self.assertNotIn("disabled", state)
        self.assertFalse(list(ledger(self.f.orchestrator, "failed", "unused").parent.glob("*.json")))
        self.assertFalse(self.f.events("start"))
        self.assertFalse(any("awaiting attended ack" in e["text"] for e in self.f.events("mailbox")))
        self.f.auto_ack = True
        starts = len(self.f.events("start"))
        self.f.tick()
        self.assertEqual(len(self.f.events("start")), starts)
        # A second eligible attempt in the same outage emits no duplicate alarm.
        for ready in (False, False, False, True):
            state = self.f.state()
            state["evaluated"]["at"] -= 1801
            self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
            self.f.scenario["acceptance_preflight_busy"] = not ready
            self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertEqual(len(self.f.events("switch")), 1)
        alarms = [e for e in self.f.events("mailbox") if "ACCEPTANCE INFRA UNAVAILABLE" in e["text"]]
        self.assertEqual(len(alarms), 1)  # one per outage, mac-lead only

    def test_infra_after_switch_rolls_back_retryable(self):
        self.f.scenario.update(acceptance_exit=75, acceptance_output=json.dumps({
            "schema":"hausnetz-cd.acceptance-adapter.v1", "ok":False,
            "infra":"unavailable", "reason":"guest_unavailable"}))
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["status"], "acceptance_infra_unavailable")
        self.assertEqual(result["checker_verdict"], "infra_unavailable")
        self.assertEqual(result["rollback"], "succeeded")
        self.assertEqual(len(self.f.events("switch")), 2)
        self.assertFalse(self.f.state()["failed"])
        self.assertFalse(self.f.state()["attempted"])
        self.assertNotIn("disabled", self.f.state())
        self.assertFalse(list((Path(self.f.executor["state_dir"]) / "attempted").glob("*.json")))
        self.assertIn("rollback succeeded", self.f.events("mailbox")[0]["text"])
        state = self.f.state()
        state["evaluated"]["at"] -= 1801
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.scenario.clear()
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")

    def test_two_post_switch_infra_failures_tombstone(self):
        self.f.scenario.update(acceptance_exit=75, acceptance_output=json.dumps({
            "schema":"hausnetz-cd.acceptance-adapter.v1", "ok":False,
            "infra":"unavailable", "reason":"guest_unavailable"}))
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["checker_verdict"], "infra_unavailable")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")
        self.assertEqual(self.f.state()["post_switch_infra"]["count"], 1)
        state = self.f.state()
        state["evaluated"]["at"] -= 1801
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.tick()
        result = self.f.terminal()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "acceptance_infrastructure_failed_after_switch_twice")
        self.assertEqual(result["checker_verdict"], "infra_unavailable")
        self.assertEqual(result["rollback"], "succeeded")
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])
        self.assertTrue(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())
        self.assertEqual(self.f.state()["post_switch_infra"]["count"], 2)
        self.assertNotIn("disabled", self.f.state())
        self.f.tick()
        self.assertEqual(len(self.f.events("switch")), 4)
        self.assertEqual(len(self.f.events("acceptance")), 2)
        alarms = [e for e in self.f.events("mailbox") if
                  "acceptance infrastructure failed after switch twice; manual" in e["text"]]
        self.assertEqual(len(alarms), 1)  # one alarm, mac-lead only

    def test_post_switch_infra_new_pair_has_its_own_counter(self):
        from orchestrate import finish, infra_counts
        state = copy.deepcopy(self.f.live_state)
        # The form of the controller before OPS-811: one pair, no "earlier".
        other = {"run_key":self.f.old_hnet + "-" + "c"*40, "count":1}
        state["post_switch_infra"] = dict(other)
        result = {**self.pending_record(), "status":"failed", "reason":"acceptance_failed_or_timeout",
                  "switched":True, "rollback":"succeeded", "acceptance_infra_unavailable":True,
                  "checker_verdict":"infra_unavailable"}
        with mock.patch("orchestrate.report"), mock.patch("orchestrate.deliver_alarms"), \
                mock.patch("orchestrate.acceptance_release"):
            finish(self.f.orchestrator, state, result)
        self.assertEqual(state["post_switch_infra"]["run_key"], self.f.key)
        self.assertEqual(state["post_switch_infra"]["count"], 1)
        self.assertFalse(state["failed"])
        self.assertEqual(infra_counts(state), [other, {"run_key":self.f.key, "count":1}])

    def test_post_switch_infra_counters_are_bounded_and_cleared_by_target(self):
        from orchestrate import infra_counts, keep_infra_counts
        state = copy.deepcopy(self.f.live_state)
        pairs = [{"run_key":f"{n:040x}-" + "c"*40, "count":1} for n in range(250)]
        for n in range(len(pairs)):
            keep_infra_counts(state, [*infra_counts(state), pairs[n]])
        self.assertEqual(infra_counts(state), pairs[-200:])
        # An operator clears a target: its count goes for every running revision.
        kept = pairs[-2:]
        target = self.f.new_hnet
        keep_infra_counts(state, [{"run_key":"d"*40 + "-" + target, "count":1}, *kept,
                                  {"run_key":self.f.key, "count":2}])
        save_state(self.f.orchestrator, state)
        self.f.tick(args=("--clear-failed", target, "--reason", "inspected infrastructure"))
        self.assertEqual(infra_counts(self.f.state()), kept)

    def test_post_switch_infra_cap_survives_another_candidate(self):
        infra = {"acceptance_exit":75, "acceptance_output":json.dumps({
            "schema":"hausnetz-cd.acceptance-adapter.v1", "ok":False,
            "infra":"unavailable", "reason":"instance_not_reached"})}
        self.f.scenario.update(infra)
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "acceptance_infra_unavailable")
        first = self.f.new_hnet
        # Another candidate is pinned and refused before its executor starts.
        self.f.write(self.f.hnet / "other.txt", "another candidate\n")
        self.f.new_hnet = self.f.commit(self.f.hnet)
        self.f.pin(self.f.new_hnet, 3)
        self.f.new = self.f.commit(self.f.repo)
        self.f.scenario["acceptance_preflight_busy"] = True
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "acceptance_infra_unavailable")
        self.assertEqual(self.f.terminal()["hausnetz_rev"], self.f.new_hnet)
        self.assertEqual(len(self.f.events("start")), 1)
        # The first candidate comes back: one more try, not two.
        self.f.new_hnet = first
        self.f.pin(first, 4)
        self.f.new = self.f.commit(self.f.repo)
        self.f.scenario["acceptance_preflight_busy"] = False
        self.f.tick()
        self.assertEqual(self.f.terminal()["reason"], "acceptance_infrastructure_failed_after_switch_twice")
        self.assertIn(first, self.f.state()["failed"])
        self.f.pin(first, 5)
        self.f.new = self.f.commit(self.f.repo)
        self.f.tick()
        self.assertEqual(len(self.f.events("start")), 2)
        self.assertEqual(len(self.f.events("switch")), 4)

    def test_post_switch_infra_cap_survives_moving_main(self):
        self.f.scenario.update(acceptance_exit=75, acceptance_output=json.dumps({
            "schema":"hausnetz-cd.acceptance-adapter.v1", "ok":False,
            "infra":"unavailable", "reason":"guest_unavailable"}))
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["checker_verdict"], "infra_unavailable")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")
        self.assertEqual(self.f.state()["post_switch_infra"]["count"], 1)
        previous_main = self.f.new
        self.f.pin(self.f.new_hnet, 3)
        self.f.new = self.f.commit(self.f.repo)
        self.assertNotEqual(self.f.new, previous_main)
        self.f.tick()
        self.assertEqual(self.f.state()["post_switch_infra"]["count"], 2)
        self.assertEqual(self.f.terminal()["status"], "failed")
        self.assertEqual(self.f.terminal()["nixcfg_rev"], self.f.new)
        self.assertEqual(self.f.terminal()["checker_verdict"], "infra_unavailable")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")
        self.assertTrue(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())
        self.assertNotIn("disabled", self.f.state())
        self.f.tick()
        self.assertEqual(len(self.f.events("switch")), 4)
        self.assertEqual(len(self.f.events("acceptance")), 2)
        alarms = [e for e in self.f.events("mailbox") if
                  "acceptance infrastructure failed after switch twice; manual" in e["text"]]
        self.assertEqual(len(alarms), 1)  # one manual alarm, mac-lead only

    def test_clear_failed_resets_post_switch_infra_cap(self):
        from orchestrate import finish
        # Exercise cap/clear/alarm receipts with completed executor results,
        # like test_post_switch_infra_new_pair_has_its_own_counter. Four full
        # transactions add nothing here: switch/rollback and classification
        # remain covered by test_infra_after_switch_rolls_back_retryable; the
        # real two-failure tombstone stays covered end to end by
        # test_two_post_switch_infra_failures_tombstone.
        self.f.orchestrator["mode"] = "live"
        self.f.save()
        save_state(self.f.orchestrator, copy.deepcopy(self.f.live_state))

        def infra_failure(token):
            state = self.f.state()
            result = {**self.pending_record(), "run_id": token * 32,
                      "status": "failed", "phase": "complete", "completed_at": "fixture",
                      "reason": "acceptance_failed_or_timeout", "switched": True,
                      "rollback": "succeeded", "acceptance_infra_unavailable": True,
                      "checker_verdict": "infra_unavailable"}
            # Keep finish, report, delivery and the durable alarm receipts real;
            # only external commands resolve to the fixture's offline PATH.
            with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.acceptance_release"):
                finish(self.f.orchestrator, state, result)

        infra_failure("a")
        self.assertEqual(self.f.terminal()["status"], "acceptance_infra_unavailable")
        self.assertEqual(self.f.state()["post_switch_infra"]["count"], 1)
        self.assertFalse(self.f.state()["failed"])
        infra_failure("b")
        self.assertEqual(self.f.terminal()["reason"], "acceptance_infrastructure_failed_after_switch_twice")
        self.assertEqual(self.f.state()["post_switch_infra"]["count"], 2)
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])
        self.assertTrue(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())
        alarms = [e for e in self.f.events("mailbox") if
                  "acceptance infrastructure failed after switch twice; manual" in e["text"]]
        self.assertEqual(len(alarms), 1)
        receipts = {path.name: path.read_bytes() for path in
                    ledger(self.f.orchestrator, "alarms", "unused").parent.glob("*.json")}
        self.f.tick(args=("--clear-failed", self.f.new_hnet, "--reason", "inspected infrastructure"))
        self.assertNotIn("post_switch_infra", self.f.state())
        self.assertEqual({path.name: path.read_bytes() for path in
                          ledger(self.f.orchestrator, "alarms", "unused").parent.glob("*.json")}, receipts)
        infra_failure("c")
        self.assertEqual(self.f.terminal()["status"], "acceptance_infra_unavailable")
        self.assertEqual(self.f.state()["post_switch_infra"]["count"], 1)
        self.assertFalse(self.f.state()["failed"])
        self.assertFalse(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())
        infra_failure("d")
        self.assertEqual(self.f.terminal()["status"], "failed")
        self.assertEqual(self.f.state()["post_switch_infra"]["count"], 2)
        alarms = [e for e in self.f.events("mailbox") if
                  "acceptance infrastructure failed after switch twice; manual" in e["text"]]
        self.assertEqual(len(alarms), 2)  # a fresh manual alarm after operator clear

    def test_checker_fail_is_not_infra_even_with_infra_marker(self):
        from orchestrate import finish
        state = copy.deepcopy(self.f.live_state)
        result = {**self.pending_record(), "status":"failed", "reason":"acceptance_failed_or_timeout",
                  "switched":True, "rollback":"succeeded", "acceptance_infra_unavailable":True,
                  "checker_verdict":"fail"}
        with mock.patch("orchestrate.report"), mock.patch("orchestrate.deliver_alarms"), \
                mock.patch("orchestrate.acceptance_release"):
            finish(self.f.orchestrator, state, result)
        self.assertEqual(result["status"], "failed")
        self.assertIn(self.f.new_hnet, state["failed"])
        self.assertTrue(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())

    def test_infra_marker_does_not_retire_unrelated_executor_failure(self):
        token = "f" * 32
        state = Path(self.f.executor["state_dir"])
        self.f.write(state / ("acceptance-" + token), "infra_unavailable")
        self.f.write(state / ("ack-live-" + token), token)
        self.f.write(state / ("ack-" + token), hashlib.sha256(b'{"devices":[]}').hexdigest())
        self.f.scenario["health_fail"] = True  # failure before checker, rollback succeeds
        self.f.execute("live")
        self.assertEqual(self.f.result()["rollback"], "succeeded")
        self.assertNotEqual(self.f.result()["reason"], "acceptance_failed_or_timeout")
        self.assertTrue((state / "attempted" / (self.f.new + ".json")).exists())

    def test_infra_marker_no_attended_ack_keeps_reservation(self):
        token = "f" * 32
        state = Path(self.f.executor["state_dir"])
        self.f.write(state / ("acceptance-" + token), "infra_unavailable")
        self.f.execute("live")
        self.assertEqual(self.f.result()["reason"], "attended_ack_missing")
        self.assertTrue((state / "attempted" / (self.f.new + ".json")).exists())

    def test_failed_verdict_keeps_executor_reservation(self):
        self.acceptance_bad(acceptance_output='{"schema":"hausnetz.acceptance.v1","ok":false}', acceptance_exit=1)
        self.assertTrue((Path(self.f.executor["state_dir"]) / "attempted" / (self.f.new + ".json")).exists())

    def test_infra_rollback_failure_still_latches(self):
        self.f.scenario.update(acceptance_exit=75, acceptance_output=json.dumps({
            "schema":"hausnetz-cd.acceptance-adapter.v1", "ok":False,
            "infra":"unavailable", "reason":"guest_unavailable"}), rollback_fail=True)
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["rollback"], "failed")
        self.assertIn("disabled", self.f.state())
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])

        self.assertTrue((Path(self.f.executor["state_dir"]) / "attempted" / (self.f.new + ".json")).exists())

    def test_acceptance_green_runs_trusted_pre_switch_revision(self):
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertEqual(self.f.terminal()["acceptance"], "pass")
        event = self.f.events("acceptance")[0]
        self.assertEqual(event["args"], [self.f.old_hnet, "just", "acceptance", "http://fixture.invalid",
                                         self.f.new_version, self.f.manifest_sha])
        self.assertEqual(len(self.f.events("acceptance")), 1)

    def acceptance_bad(self, **scenario):
        self.f.scenario.update(scenario)
        if scenario.get("acceptance_hang"):
            self.f.orchestrator["acceptance_timeout"] = 0.2
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "failed")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")
        self.assertEqual(self.f.terminal()["acceptance"], "fail")
        self.assertEqual(Path(self.f.executor["current_system"]).resolve(), self.f.old_system)
        self.assertEqual(len(self.f.events("switch")), 2)
        self.assertIn("ACCEPTANCE FAILED", self.f.events("mailbox")[0]["text"])
        self.assertIn("generation=" + str(self.f.root / "system-2-link"), self.f.events("mailbox")[0]["text"])
        self.assertIn("reason=acceptance_failed_or_timeout", self.f.events("mailbox")[0]["text"])

    def test_slow_checker_is_no_red_checker(self):
        # Longer than the 2 s that the fixture once allowed the checker (OPS-964).
        self.f.scenario["acceptance_delay"] = 2.5
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "succeeded")

    def test_acceptance_red_rolls_back(self):
        self.acceptance_bad(acceptance_output='{"schema":"hausnetz.acceptance.v1","ok":false}')
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])
        self.assertTrue(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())

    def check_acceptance_evidence(self, value, code, verdict):
        self.f.scenario.update(acceptance_output=json.dumps(value), acceptance_exit=code)
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["checker_verdict"], verdict)
        path = Path(self.f.orchestrator["cache_dir"]) / "acceptance-evidence" / (result["run_id"] + ".json")
        self.assertEqual(result.get("acceptance_evidence"), str(path))
        self.assertEqual(json.loads(path.read_text()), value)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        record = json.loads(ledger(self.f.orchestrator, "acceptance-evidence", result["run_id"]).read_text())
        self.assertEqual(record, {"run_id": result["run_id"], "acceptance_evidence": str(path)})

    def test_acceptance_evidence_red_transaction(self):
        self.check_acceptance_evidence({"schema": "hausnetz.acceptance.v1", "ok": False,
            "server": {"devices": 7, "floors": 2, "scan": "finished"},
            "version": {"expected": self.f.new_version, "actual": self.f.new_version, "ok": True},
            "views": {"plan": {"ok": False, "reason": "settle:timeout", "consoleErrors": 0,
                                  "csp": [{"directive": "connect-src", "blocked": "blob:"}]}}}, 1, "fail")

    def test_acceptance_evidence_pass_transaction(self):
        self.check_acceptance_evidence({"schema": "hausnetz.acceptance.v1", "ok": True}, 0, "pass")

    def test_acceptance_evidence_infra_transaction(self):
        self.check_acceptance_evidence({"schema": "hausnetz-cd.acceptance-adapter.v1", "ok": False,
                                       "infra": "unavailable", "reason": "guest_unavailable"}, 75, "infra_unavailable")

    def test_acceptance_evidence_symlink_warning_transaction(self):
        cache = Path(self.f.orchestrator["cache_dir"])
        cache.mkdir()
        outside = self.f.root / "evidence-outside"
        outside.mkdir()
        (cache / "acceptance-evidence").symlink_to(outside, target_is_directory=True)
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["checker_verdict"], "pass")
        self.assertEqual(result["status"], "succeeded")
        self.assertTrue(result["acceptance_evidence"].startswith("not_stored: "))
        self.assertIn("evidence_not_stored", result)
        record = json.loads(ledger(self.f.orchestrator, "acceptance-evidence", result["run_id"]).read_text())
        self.assertEqual(record["evidence_not_stored"], result["evidence_not_stored"])
        self.assertEqual(record["acceptance_evidence"], result["acceptance_evidence"])
        self.assertFalse(list(outside.iterdir()))

    def test_checker_timeout_exit_one_tombstones(self):
        self.acceptance_bad(acceptance_output=json.dumps({"schema":"hausnetz-cd.acceptance-adapter.v1",
                            "ok":False, "reason":"checker_timeout"}), acceptance_exit=1)
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])
        self.assertTrue(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())

    def test_real_acceptance_fail_exit_one_tombstones(self):
        self.acceptance_bad(acceptance_output='{"schema":"hausnetz.acceptance.v1","ok":false}', acceptance_exit=1)
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])
        self.assertTrue(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())

    def test_acceptance_nonzero_rolls_back(self):
        self.acceptance_bad(acceptance_exit=1)

    def test_acceptance_timeout_rolls_back(self):
        self.acceptance_bad(acceptance_hang=True)
        result = self.f.terminal()
        self.assertEqual(result.get("acceptance_evidence"), "not_stored: no_stdout")
        self.assertEqual(result.get("evidence_not_stored"), "no_stdout")
        record = json.loads(ledger(self.f.orchestrator, "acceptance-evidence", result["run_id"]).read_text())
        self.assertEqual(record["evidence_not_stored"], "no_stdout")

    def test_schemaless_green_rolls_back(self):
        self.acceptance_bad(acceptance_output='{"ok":true}')
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])

    def test_acceptance_garbage_rolls_back(self):
        self.acceptance_bad(acceptance_output="garbage")

    def test_acceptance_nonstandard_json_rolls_back(self):
        self.acceptance_bad(acceptance_output='{"schema":"hausnetz.acceptance.v1","ok":true,"invalid":NaN}')

    def test_acceptance_missing_rolls_back(self):
        self.acceptance_bad(acceptance_missing=True)
        self.assertEqual(self.f.terminal()["reason"], "acceptance_failed_or_timeout")
        self.assertEqual(len(self.f.events("acceptance")), 1)

    def test_acceptance_unset_refuses_before_switch(self):
        self.f.orchestrator["acceptance_command"] = []
        self.assertNotEqual(self.f.tick("live", expect_ok=False).returncode, 0)
        self.assertFalse(self.f.events("start"))
        self.assertFalse(self.f.events("switch"))

    def test_dry_run_acceptance_not_run(self):
        self.f.tick()
        self.assertEqual(self.f.terminal()["acceptance"], "not_run")
        self.assertFalse(self.f.events("acceptance"))

    def test_vm_test_retryable_outage_alarm_once_and_recovery(self):
        self.f.scenario["vm_test_error"] = True
        self.f.orchestrator["vm_test_wait_timeout"] = 0.01
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "vm_test_wait")
        self.assertEqual(self.f.state()["failed"], [])
        self.assertEqual(self.f.state()["attempted"], {})
        self.f.tick()
        self.f.tick()
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.assertFalse(self.f.events("start"))
        self.f.scenario["vm_test_error"] = False
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertNotIn("vm_test_wait", self.f.state())

    def test_repeated_fetch_failure_persists_pre_pair_reset(self):
        self.f.orchestrator["hausnetz_url"] = str(self.f.root / "absent")
        self.f.tick()
        state = self.f.state()
        state["pre_pair_failure"] = {"since": 0, "alarmed": False}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.tick()
        self.assertNotIn("pre_pair_failure", self.f.state())
        self.assertEqual(len(self.f.events("ticket")), 1)

    def test_executor_result_refuses_controller_only_status(self):
        result = {"schema": "inspr.pharos.guarded-deploy-result.v1", "nixcfg_rev": self.f.new,
                  "hausnetz_rev": self.f.new_hnet, "run_id": "a" * 32, "mode": "dry-run", "status": "fetch_failed"}
        with self.assertRaises(Manual):
            validate_result(result, result)

    def test_once_trial_does_not_reserve_pair_or_executor_revision(self):
        self.f.tick(args=("--once", "--dry-run"))
        self.assertEqual(self.f.state()["attempted"], {})
        self.assertFalse(ledger(self.f.orchestrator, "attempted", self.f.key).exists())
        self.assertFalse(list((Path(self.f.executor["state_dir"]) / "attempted").glob("*.json")))
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertEqual(len(self.f.events("start")), 2)

    def test_reconcile_pending_rehearsal_without_reason(self):
        from orchestrate import reconcile
        state = copy.deepcopy(self.f.live_state)
        pending = {"nixcfg_rev": self.f.old, "hausnetz_rev": self.f.old_hnet, "mode": "rehearse",
                   "rehearsal": "A", "run_id": "a" * 32, "run_key": self.f.key,
                   "deadline": time.time() + 2}
        state["pending"] = pending
        response = {"unit_state": "inactive", "result": {
            **pending, "schema": "inspr.pharos.guarded-deploy-result.v1",
            "status": "rolled_back", "phase": "complete", "completed_at": "fixture"}}
        self.f.orchestrator["ssh_retry_timeout"] = 0
        with mock.patch("orchestrate.remote", return_value=json.dumps(response)), \
                mock.patch("orchestrate.finish") as finish:
            reconcile(self.f.orchestrator, state)
        finish.assert_called_once()
        result = finish.call_args.args[2]
        self.assertEqual(result["status"], "rolled_back")
        self.assertIsNone(result["rehearsal_reason"])
        self.assertNotIn("unavailable_since", pending)

    def test_unknown_latches_all_controller_outcomes(self):
        from orchestrate import reconcile
        for cause in ("switch_status_unknown", "executor_crashed_or_missing",
                      "executor_status_unavailable", "executor_pending_timeout"):
            state = copy.deepcopy(self.f.live_state)
            pending = {"nixcfg_rev": self.f.new, "hausnetz_rev": self.f.new_hnet, "mode": "live",
                       "run_id": "a" * 32, "run_key": self.f.key, "generation": "system-1-link",
                       "deadline": time.time() + (0 if cause == "executor_pending_timeout" else 2)}
            state["pending"] = pending
            response = {"unit_state": "active" if cause == "switch_status_unknown" else "inactive",
                        "result": {**pending, "schema": "inspr.pharos.guarded-deploy-result.v1",
                                   "status": "running", "phase": "switch_unknown" if cause == "switch_status_unknown" else "build"}}
            self.f.orchestrator["ssh_retry_timeout"] = 0
            with self.subTest(cause=cause), mock.patch("orchestrate.remote", return_value=json.dumps(response)) as remote, \
                    mock.patch("orchestrate.alarm"), mock.patch("orchestrate.comment"):
                if cause == "executor_status_unavailable":
                    remote.side_effect = Manual("command_failed")
                reconcile(self.f.orchestrator, state)
                self.assertIn("disabled", state)
                self.assertEqual(state["disabled"]["reason"], cause)
                self.assertEqual(state["reports"][self.f.key]["result"]["status"], "unknown")
                self.assertIsNone(state["pending"])

    def test_rehearsal_executor_real_target_guard(self):
        token = "a" * 32
        state = Path(self.f.executor["state_dir"])
        self.f.write(state / ("rehearsal-token-" + token), token)
        self.f.run_id = token
        self.f.scenario["activation"] = ""
        self.f.save()
        with mock.patch.dict(os.environ, self.f.env):
            execute_transaction(self.f.executor, self.f.old, self.f.new_hnet, "rehearse",
                                self.f.old_version, self.f.manifest_sha, self.f.old, token,
                                rehearsal="A", one_shot=token)
        self.assertEqual(self.f.result()["reason"], "rehearsal_real_target_forbidden")
        self.assertEqual(self.f.result()["status"], "rehearsal_aborted")
        self.assertFalse(self.f.events("switch"))

    def test_dry_run_unknown_does_not_latch_or_alarm(self):
        from orchestrate import finish
        for trial in (False, True):
            state = copy.deepcopy(self.f.live_state)
            result = {"mode": "dry-run", "status": "unknown", "phase": "complete",
                      "run_id": ("a" if trial else "b") * 32, "run_key": self.f.key,
                      "nixcfg_rev": self.f.new, "hausnetz_rev": self.f.new_hnet,
                      "rollback": "not_required", "reason": "executor_status_unavailable", "trial": trial}
            with self.subTest(trial=trial), mock.patch("orchestrate.alarm") as alarm, mock.patch("orchestrate.comment"):
                finish(self.f.orchestrator, state, result)
                self.assertNotIn("disabled", state)
                self.assertFalse(state.get("pending_alarms"))
                alarm.assert_not_called()

    def test_generation_failure_uses_six_hour_preflight_alarm(self):
        self.f.scenario["ssh_fail"] = "generation"
        self.f.tick("live")
        state = self.f.state()
        self.assertIn("pre_pair_failure", state)
        self.assertFalse(state["reports"])
        state["pre_pair_failure"]["since"] = 0
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.tick()
        self.f.tick()
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.assertIn("CD PREFLIGHT UNAVAILABLE", self.f.events("mailbox")[0]["text"])
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)
        self.assertFalse(self.f.events("prepare"))
        self.assertFalse(self.f.events("start"))

    def test_rehearsal_alarm_without_resolved_pin_is_unknown(self):
        from orchestrate import alarm
        result = {"mode": "rehearse", "rehearsal": "A", "old_hausnetz_rev": None,
                  "nixcfg_rev": self.f.old, "hausnetz_rev": self.f.old, "reason": "running_pin_unavailable"}
        with mock.patch.dict(os.environ, self.f.env):
            self.assertTrue(alarm(self.f.orchestrator, result, "TEST (no action): REHEARSAL ABORTED"))
        for event in self.f.events("mailbox") + self.f.events("secondary-telegram"):
            self.assertIn("nixcfg=" + self.f.old + " hausnetz=unknown", event["text"])

    def test_alarm_all_routes_failed_remains_pending_and_retries(self):
        from orchestrate import queue_alarm, deliver_alarms
        state = copy.deepcopy(self.f.live_state)
        result = {"mode": "live", "nixcfg_rev": self.f.new, "hausnetz_rev": self.f.new_hnet, "reason": "test_failure"}
        queue_alarm(self.f.orchestrator, state, "delivery-outage", result, "ROLLBACK FAILED")
        with mock.patch("orchestrate.run", side_effect=Manual("command_failed")):
            deliver_alarms(self.f.orchestrator, state)
        self.assertIn("delivery-outage", state["pending_alarms"])
        self.assertFalse(ledger(self.f.orchestrator, "alarms", "delivery-outage").exists())
        with mock.patch.dict(os.environ, self.f.env):
            deliver_alarms(self.f.orchestrator, state)
            deliver_alarms(self.f.orchestrator, state)
        self.assertFalse(state["pending_alarms"])
        self.assertTrue(ledger(self.f.orchestrator, "alarms", "delivery-outage").exists())
        self.assertEqual(len(self.f.events("mailbox")), 1)

    def test_alarm_one_delivered_route_gets_receipt(self):
        from orchestrate import queue_alarm, deliver_alarms
        state = copy.deepcopy(self.f.live_state)
        result = {"mode": "live", "nixcfg_rev": self.f.new, "hausnetz_rev": self.f.new_hnet, "reason": "test_failure"}
        queue_alarm(self.f.orchestrator, state, "partial-delivery", result, "ROLLBACK FAILED")
        with mock.patch("orchestrate.mailbox_target", side_effect=Manual("missing")), \
                mock.patch("orchestrate.run", side_effect=[Manual("failed"), Manual("failed"), ""]):
            deliver_alarms(self.f.orchestrator, state)
        self.assertFalse(state["pending_alarms"])
        self.assertTrue(ledger(self.f.orchestrator, "alarms", "partial-delivery").exists())

    def test_disabled_alarm_recovers_save_send_crash(self):
        import orchestrate
        state = {**copy.deepcopy(self.f.live_state), "disabled": {"at": "fixture", "alarmed": False}}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        original = orchestrate.save_state
        def crash_after_queue(config, state):
            original(config, state)
            if state.get("pending_alarms"):
                raise RuntimeError("crash after disabled alarm queued")
        with mock.patch("orchestrate.save_state", side_effect=crash_after_queue):
            with self.assertRaises(RuntimeError):
                tick(self.f.orchestrator)
        self.assertFalse(self.f.events("mailbox"))
        self.assertTrue(self.f.state()["pending_alarms"])
        self.f.tick()
        self.f.tick()
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.assertEqual(len(self.f.events("secondary-telegram")), 1)
        self.assertIn("CD DISABLED", self.f.events("mailbox")[0]["text"])

    def test_disabled_alarm_delivery_outage_retries(self):
        state = {**copy.deepcopy(self.f.live_state), "disabled": {"at": "fixture", "alarmed": False}}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        with mock.patch("orchestrate.run", side_effect=Manual("command_failed")):
            tick(self.f.orchestrator)
        self.assertTrue(self.f.state()["pending_alarms"])
        self.f.tick()
        self.f.tick()
        self.assertFalse(self.f.state()["pending_alarms"])
        self.assertEqual(len(self.f.events("mailbox")), 1)

    def test_unannounced_legacy_dry_run_latch_alarms_once(self):
        result = {"mode": "dry-run", "status": "unknown", "run_id": "a" * 32,
                  "nixcfg_rev": self.f.new, "hausnetz_rev": self.f.new_hnet}
        state = copy.deepcopy(self.f.live_state)
        state.update(disabled={"alarmed": False, "run_id": result["run_id"]},
                     reports={self.f.key: {"result": result, "ticket": True, "alarm": False, "order": 1}})
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.tick()
        self.f.tick()
        self.assertIn("disabled", self.f.state())
        self.assertTrue(self.f.state()["disabled"]["alarmed"])
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.assertIn("CD DISABLED", self.f.events("mailbox")[0]["text"])

    def test_failed_units_live_preflight_is_retryable(self):
        self.f.scenario["failed_units"] = "broken.service loaded failed failed Broken unit"
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["status"], "preflight_refused", result)
        self.assertEqual(result["reason"], "preexisting_failed_units:broken.service")
        self.assertFalse(self.f.events("switch"))
        self.assertFalse(any(e["args"][0] == "build" for e in self.f.events("nix")))
        self.assertFalse(any(e.get("url", "").endswith("/api/export") for e in self.f.events("http")))
        self.assertFalse(any(e["action"] == "export" for e in self.f.events("ssh")))
        self.assertEqual(self.f.state()["attempted"], {})
        self.assertEqual(self.f.state()["failed"], [])
        self.assertFalse(list((Path(self.f.executor["state_dir"]) / "attempted").glob("*.json")))
        self.f.tick()
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.f.scenario["failed_units"] = ""
        state = self.f.state()
        state["evaluated"]["at"] -= 1801
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")

    def test_failed_units_abort_rehearsal_before_switch(self):
        self.f.scenario["failed_units"] = "broken.service loaded failed failed Broken unit"
        result = self.rehearsal()
        self.assertEqual(result["status"], "rehearsal_aborted")
        self.assertEqual(result["reason"], "preexisting_failed_units:broken.service")
        self.assertFalse(self.f.events("switch"))
        self.assertNotIn("disabled", self.f.state())

    def test_failed_units_are_rechecked_after_backup(self):
        self.f.scenario["failed_units_on_recheck"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "preflight_refused")
        self.assertTrue(any(e["args"][0] == "build" for e in self.f.events("nix")))
        self.assertTrue(any(e["action"] == "export" for e in self.f.events("ssh")))
        self.assertFalse(self.f.events("switch"))

    def test_new_failed_units_do_not_block_rehearsal_rollback(self):
        self.f.scenario["failed_units_after_switch"] = True
        result = self.rehearsal()
        self.assertEqual(result["status"], "rolled_back")
        self.assertEqual(result["failed_units_after_activation"], ["broken.service"])
        self.assertEqual(len(self.f.events("switch")), 2)
        self.assertNotIn("disabled", self.f.state())
        self.assertEqual(len(self.f.events("telegram")), 1)
        self.assertIn('failed_units_after_activation=["broken.service"]', self.f.events("telegram")[0]["text"])
        self.assertFalse(self.f.events("mailbox"))
        self.assertFalse(self.f.events("secondary-telegram"))

    def test_new_failed_units_do_not_block_live_rollback(self):
        self.f.scenario.update(failed_units_after_switch=True, health_fail=True)
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["status"], "rolled_back")
        self.assertEqual(result["failed_units_after_activation"], ["broken.service"])
        self.assertEqual(len(self.f.events("switch")), 2)
        self.assertNotIn("disabled", self.f.state())
        self.assertEqual(Path(self.f.executor["current_system"]).resolve(), self.f.old_system)
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])

    def test_new_failed_units_and_nonzero_rollback_switch(self):
        self.f.scenario.update(failed_units_after_switch=True, health_fail=True, rollback_exit4=True)
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["status"], "rollback_failed")
        self.assertEqual(result["rollback_reason"], "command_failed")
        self.assertEqual(result["failed_units_after_activation"], ["broken.service"])
        self.assertEqual(len(self.f.events("switch")), 2)
        self.assertEqual(Path(self.f.executor["current_system"]).resolve(), self.f.old_system)
        self.assertIn("disabled", self.f.state())
        self.assertIn('failed_units_after_activation=["broken.service"]', self.f.events("mailbox")[0]["text"])

    def boot_entry(self, number, extra=""):
        return ("menuentry 'NixOS generation " + str(number) + "' --id nixos-generation-" + str(number)
                + " {\n linux /kernel" + str(number) + " init=/system" + str(number) + "/init " + extra
                + "\n initrd /initrd" + str(number) + "\n}\n")

    def test_boot_stale_entry_removal_passes_and_reports(self):
        path = self.f.root / "boot/grub/grub.cfg"
        default = path.read_text()
        path.write_text(default + self.boot_entry(9))
        self.f.scenario["boot_after_switch"] = default
        result = self.rehearsal()
        self.assertEqual(result["status"], "rolled_back", result)
        self.assertEqual(result["removed_stale_boot_entries"], ["nixos-generation-9"])
        self.assertIn('removed_stale_boot_entries=["nixos-generation-9"]', self.f.events("ticket")[0]["text"])
        self.assertNotIn("disabled", self.f.state())

    def test_grub_configuration_titles_and_nested_stale_removal(self):
        from execute import rehearsal_readback, rehearsal_unchanged
        path = self.f.root / "boot/grub/grub.cfg"
        default = 'set default=0\nmenuentry "NixOS" --class nixos {\n linux /kernel init=/nix/store/system/init\n initrd /initrd\n}\n\n'
        profile = 'submenu "NixOS - All configurations" --class submenu {\n'
        generation = ('submenu "NixOS - Configuration 9" --class submenu {\n'
                      'menuentry "NixOS - Configuration 9 - Default (fixture)" --class nixos {\n'
                      'linux /kernel9 init=/nix/store/system9/init\ninitrd /initrd9\n}\n\n}\n')
        path.write_text(default + profile + generation + '}\n')
        with mock.patch.dict(os.environ, self.f.env):
            before = rehearsal_readback(self.f.executor)
            path.write_text(default + profile + '}\n')
            after = rehearsal_readback(self.f.executor)
            result = {}
            self.assertTrue(rehearsal_unchanged(before, after, result))
            self.assertEqual(len(result["removed_stale_boot_entries"]), 2)
            for old, new in (("/kernel", "/changed-kernel"), ("/initrd", "/changed-initrd"),
                             ("/nix/store/system/init", "/nix/store/changed/init")):
                path.write_text((default + profile + '}\n').replace(old, new))
                refused = False
                try:
                    rehearsal_unchanged(after, rehearsal_readback(self.f.executor), {})
                except Manual:
                    refused = True
                self.assertTrue(refused)

    def test_boot_default_change_latches(self):
        path = self.f.root / "boot/grub/grub.cfg"
        self.f.scenario["boot_after_switch"] = path.read_text().replace("/kernel", "/different-kernel")
        result = self.rehearsal()
        self.assertEqual(result["status"], "rehearsal_aborted", result)
        self.assertIn("disabled", self.f.state())
        self.assertEqual(len(self.f.events("switch")), 1)

    def test_boot_nondefault_changes_are_drift(self):
        from execute import rehearsal_readback, rehearsal_unchanged
        path = self.f.root / "boot/grub/grub.cfg"
        default = path.read_text()
        with mock.patch.dict(os.environ, self.f.env):
            for kind in ("added", "changed", "extant_removed"):
                path.write_text(default + self.boot_entry(1))
                before = rehearsal_readback(self.f.executor)
                updated = {"added": default + self.boot_entry(1) + self.boot_entry(9),
                           "changed": default + self.boot_entry(1, "changed"), "extant_removed": default}[kind]
                path.write_text(updated)
                after = rehearsal_readback(self.f.executor)
                with self.subTest(kind=kind):
                    refused = False
                    try:
                        rehearsal_unchanged(before, after, {})
                    except Manual:
                        refused = True
                    self.assertTrue(refused)

    def test_boot_nondefault_reorder_or_move_is_drift(self):
        from execute import rehearsal_readback, rehearsal_unchanged
        path = self.f.root / "boot/grub/grub.cfg"
        default = path.read_text()
        original = default + self.boot_entry(1) + self.boot_entry(9)
        with mock.patch.dict(os.environ, self.f.env):
            path.write_text(original)
            before = rehearsal_readback(self.f.executor)
            for updated in (default + self.boot_entry(9) + self.boot_entry(1),
                            default + 'submenu other {\n' + self.boot_entry(1) + '}\n' + self.boot_entry(9)):
                path.write_text(updated)
                refused = False
                try:
                    rehearsal_unchanged(before, rehearsal_readback(self.f.executor), {})
                except Manual:
                    refused = True
                self.assertTrue(refused)

    def test_systemd_boot_stale_removal_and_default_proof(self):
        from execute import rehearsal_readback, rehearsal_unchanged
        (self.f.root / "boot/grub/grub.cfg").unlink()
        self.f.write(self.f.root / "boot/loader/loader.conf", "default nixos-generation-1.conf\n")
        entries = self.f.root / "boot/loader/entries"
        self.f.write(entries / "nixos-generation-1.conf", "linux /kernel1\ninitrd /initrd1\noptions init=/system1/init\n")
        self.f.write(entries / "nixos-generation-9.conf", "linux /kernel9\ninitrd /initrd9\noptions init=/system9/init\n")
        with mock.patch.dict(os.environ, self.f.env):
            before = rehearsal_readback(self.f.executor)
            (entries / "nixos-generation-9.conf").unlink()
            after = rehearsal_readback(self.f.executor)
            result = {}
            self.assertTrue(rehearsal_unchanged(before, after, result))
            self.assertEqual(result["removed_stale_boot_entries"], ["nixos-generation-9.conf"])
            self.f.write(entries / "nixos-generation-1.conf", "linux /wrong\n")
            refused = False
            try:
                rehearsal_unchanged(before, rehearsal_readback(self.f.executor), {})
            except Manual:
                refused = True
            self.assertTrue(refused)

    def assert_rehearsal_readback_guard(self, change_at, switches):
        from execute import rehearsal_readback
        token = "d" * 32
        self.f.run_id = token
        self.f.scenario["activation"] = ""
        self.f.save()
        self.f.write(Path(self.f.executor["state_dir"]) / ("rehearsal-token-" + token), token)
        with mock.patch.dict(os.environ, self.f.env):
            before = rehearsal_readback(self.f.executor)
            calls = 0
            def readback(_config):
                nonlocal calls
                calls += 1
                value = copy.deepcopy(before)
                if calls == change_at:
                    value["InvocationID"] = "e" * 32
                return value
            with mock.patch("execute.rehearsal_readback", side_effect=readback), \
                    mock.patch("execute.health", side_effect=[True, False, True]):
                execute_transaction(self.f.executor, self.f.old, self.f.old, "rehearse",
                                    self.f.old_version, self.f.manifest_sha, self.f.old, token,
                                    rehearsal="A", one_shot=token)
        self.assertEqual(self.f.result()["status"], "rehearsal_aborted", self.f.result())
        self.assertEqual(len(self.f.events("switch")), switches)
        if change_at > 2:
            self.assertTrue(self.f.result().get("disable_reason"))

    def test_readback_pre_switch_guard(self):
        self.assert_rehearsal_readback_guard(2, 0)

    def test_readback_post_switch_guard(self):
        self.assert_rehearsal_readback_guard(3, 1)

    def test_readback_pre_rollback_guard(self):
        self.assert_rehearsal_readback_guard(4, 1)

    def test_readback_final_guard(self):
        self.assert_rehearsal_readback_guard(5, 2)

    def test_acceptance_entrypoint_missing_is_retryable_before_switch(self):
        # A new candidate may provide the recipe; only the running tree counts.
        from orchestrate import acceptance_entrypoint
        with mock.patch("orchestrate.blob", side_effect=Manual("missing")):
            self.assertFalse(acceptance_entrypoint(self.f.hnet, self.f.old_hnet))
        with mock.patch("orchestrate.blob", return_value="other:\n    command\n"):
            self.assertFalse(acceptance_entrypoint(self.f.hnet, self.f.old_hnet))
        with mock.patch("orchestrate.acceptance_entrypoint", return_value=False), \
                mock.patch.dict(os.environ, self.f.env):
            self.f.orchestrator["mode"] = "live"
            tick(self.f.orchestrator)
            tick(self.f.orchestrator)
        self.assertEqual(len(self.f.events("prepare")), 1)
        state = self.f.state()
        self.assertIn("evaluated", state, "missing acceptance must persist the refusal backoff")
        state["evaluated"]["at"] -= 1801
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        with mock.patch("orchestrate.acceptance_entrypoint", return_value=False), mock.patch.dict(os.environ, self.f.env):
            tick(self.f.orchestrator)
        self.assertEqual(len(self.f.events("prepare")), 2)
        self.assertIsNone(self.f.state()["pending"])
        result = self.f.terminal()
        self.assertEqual(result["status"], "preflight_refused")
        self.assertEqual(result["reason"], "trusted_acceptance_entrypoint_missing")
        self.assertEqual(self.f.state()["failed"], [])
        self.assertEqual(self.f.state()["attempted"], {})
        self.assertFalse(self.f.events("switch"))
        self.assertFalse(self.f.events("start"))
        self.assertEqual(len(self.f.events("mailbox")), 1)

    def test_acceptance_recipe_in_candidate_cannot_bootstrap_live(self):
        with tempfile.TemporaryDirectory(prefix="t125-bootstrap-") as tmp:
            fixture = Fixture(Path(tmp), acceptance_recipe=False)
            try:
                fixture.tick("live")
                fixture.tick()
                self.assertEqual(fixture.terminal()["status"], "preflight_refused")
                self.assertEqual(fixture.terminal()["reason"], "trusted_acceptance_entrypoint_missing")
                self.assertEqual(fixture.state()["attempted"], {})
                self.assertEqual(fixture.state()["failed"], [])
                self.assertEqual(len(fixture.events("mailbox")), 1)
                self.assertFalse(fixture.events("start"))
                self.assertFalse(fixture.events("switch"))
            finally:
                fixture.stop()

    def test_acceptance_failure_alarm_recovers_exact_save_send_crash(self):
        import orchestrate
        self.f.orchestrator["mode"] = "live"
        self.f.scenario["acceptance_output"] = '{"ok":false}'
        self.f.save()
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(self.f.live_state))
        original_save = orchestrate.save_state
        crashed = False
        def save_then_crash(config, state):
            nonlocal crashed
            original_save(config, state)
            if not crashed and any(key.endswith("-acceptance") for key in state.get("pending_alarms", {})):
                crashed = True
                raise RuntimeError("crash after acceptance alarm persisted")
        with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.save_state", side_effect=save_then_crash):
            try:
                tick(self.f.orchestrator)
            except RuntimeError:
                pass
        self.assertTrue(crashed)
        self.assertEqual(self.f.state()["pending"]["acceptance"], "fail")
        self.assertFalse(self.f.events("mailbox"))
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "failed")
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.assertIn("ACCEPTANCE FAILED", self.f.events("mailbox")[0]["text"])
        self.f.tick()
        self.assertEqual(len(self.f.events("mailbox")), 1)

    def test_acceptance_timeout_terms_adapter_before_kill(self):
        from common import run
        adapter = self.f.root / "term-adapter.py"
        marker = self.f.root / "term-received"
        adapter.write_text("import signal, time\nfrom pathlib import Path\n"
                           + "signal.signal(signal.SIGTERM, lambda *_: (Path(" + repr(str(marker))
                           + ").touch(), exit(0)))\nprint('ready', flush=True)\ntime.sleep(10)\n")
        refused = False
        try:
            run(sys.executable, [str(adapter)], timeout=0.5)
        except Manual:
            refused = True
        self.assertTrue(refused)
        self.assertTrue(marker.exists(), "adapter must receive TERM before KILL")
        with mock.patch("common.subprocess.Popen") as popen, mock.patch("common.os.killpg") as killpg:
            process = popen.return_value
            process.pid = 2147483647
            process.communicate.side_effect = [subprocess.TimeoutExpired("adapter", 1),
                                               subprocess.TimeoutExpired("adapter", 3), ("", "")]
            try:
                run("adapter", [], timeout=1)
            except Manual:
                pass
            import signal
            self.assertTrue(popen.call_args.kwargs["start_new_session"])
            self.assertEqual(killpg.call_args_list, [mock.call(process.pid, signal.SIGTERM), mock.call(process.pid, signal.SIGKILL)])
            process.wait.assert_called_once_with(timeout=1)
            self.assertEqual(process.communicate.call_args_list[1].kwargs, {"timeout": 3})
            self.assertEqual(process.communicate.call_args_list[2].kwargs, {"timeout": 1})

    def test_acceptance_orphan_pipe_timeout_rolls_back(self):
        import orchestrate
        self.f.orchestrator["acceptance_timeout"] = 0.3
        self.f.orchestrator["mode"] = "live"
        self.f.scenario["acceptance_orphan"] = True
        self.f.save()
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(self.f.live_state))
        original_run = orchestrate.run
        durations = []
        def timed_run(executable, args, **kwargs):
            if (executable != str(self.f.bin / "acceptance")
                    or (args and args[0] in {"--preflight", "--release"})):
                return original_run(executable, args, **kwargs)
            started = time.monotonic()
            try:
                return original_run(executable, args, **kwargs)
            finally:
                durations.append(time.monotonic() - started)
        with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.run", side_effect=timed_run):
            tick(self.f.orchestrator)
        # Bound cancellation itself, independently of build/backup/rollback.
        self.assertEqual(len(durations), 1)
        self.assertLess(durations[0], 6)
        self.assertEqual(self.f.terminal()["acceptance"], "fail")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")
        self.assertEqual(len(self.f.events("switch")), 2)

    def test_timeout_pipe_from_escaped_descendant_is_bounded(self):
        from common import run
        import signal
        adapter = self.f.root / "escaped-adapter.py"
        pidfile = self.f.root / "escaped-pid"
        adapter.write_text("import subprocess,sys,time\nfrom pathlib import Path\n"
                           "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)'], start_new_session=True)\n"
                           + "Path(" + repr(str(pidfile)) + ").write_text(str(child.pid))\ntime.sleep(12)\n")
        started = time.monotonic()
        try:
            with self.assertRaises(Manual):
                run(sys.executable, [str(adapter)], timeout=0.3)
            self.assertLess(time.monotonic() - started, 6)
        finally:
            if pidfile.exists():
                try:
                    os.kill(int(pidfile.read_text()), signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_timeout_kills_group_after_adapter_exits(self):
        from common import run
        import signal
        with mock.patch("common.subprocess.Popen") as popen, mock.patch("common.os.killpg") as killpg:
            process = popen.return_value
            process.pid = 2147483647
            process.returncode = 0
            process.communicate.side_effect = [subprocess.TimeoutExpired("adapter", 1), ("", ""), ("", "")]
            with self.assertRaises(Manual):
                run("adapter", [], timeout=1)
            self.assertEqual(killpg.call_args_list, [mock.call(process.pid, signal.SIGTERM), mock.call(process.pid, signal.SIGKILL)])
            process.wait.assert_called_once_with(timeout=1)

    def test_timeout_signal_error_still_reaps_adapter(self):
        from common import run
        import signal
        with mock.patch("common.subprocess.Popen") as popen, \
                mock.patch("common.os.killpg", side_effect=PermissionError):
            process = popen.return_value
            process.pid = 2147483647
            process.communicate.side_effect = [subprocess.TimeoutExpired("adapter", 1),
                                               subprocess.TimeoutExpired("adapter", 3), ("", "")]
            with self.assertRaises(Manual):
                run("adapter", [], timeout=1)
            self.assertEqual(process.send_signal.call_args_list,
                             [mock.call(signal.SIGTERM), mock.call(signal.SIGKILL)])
            process.wait.assert_called_once_with(timeout=1)

    def test_acceptance_decision_rename_is_atomic(self):
        from orchestrate import remote
        token = "b" * 32
        path = Path(self.f.executor["state_dir"]) / ("acceptance-" + token)
        path.parent.mkdir(parents=True)
        path.write_text("pass\n")
        opened, proceed = self.f.root / "tee-opened", self.f.root / "tee-continue"
        # Pause the writer after truncating its destination, before writing any
        # bytes. The executor's decision must remain complete during this window.
        writer = self.f.bin / "tee"
        writer.write_text("#!" + sys.executable + "\nimport sys, time\nfrom pathlib import Path\n"
                          + "with open(sys.argv[1], 'w') as output:\n"
                          + "    Path(" + repr(str(opened)) + ").touch()\n"
                          + "    while not Path(" + repr(str(proceed)) + ").exists(): time.sleep(0.01)\n"
                          + "    output.write(sys.stdin.read())\n")
        writer.chmod(0o700)
        self.f.save()
        with mock.patch.dict(os.environ, self.f.env), ThreadPoolExecutor(max_workers=1) as workers:
            future = workers.submit(remote, self.f.orchestrator, "acceptance", self.f.new,
                                    run_id=token, digest="fail")
            try:
                deadline = time.monotonic() + 5
                while not opened.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(opened.exists(), "decision writer must reach the observed window")
                self.assertEqual(path.read_text(), "pass\n", "executor must never see the partial write")
            finally:
                proceed.touch()
            future.result(timeout=5)
        self.assertEqual(path.read_text(), "fail\n")
        self.assertFalse(list(path.parent.glob(".acceptance-*")))

    def test_backup_ack_is_never_visible_before_its_digest(self):
        # OPS-1073: tee creates its destination before it writes. An executor
        # poll in that window read an empty ack and refused a healthy release.
        # Hold the ack writer there until the executor has polled again.
        held, polled = self.f.root / "ack-held", self.f.root / "executor-polled"
        self.configure_executor("import time\nfrom pathlib import Path\nfrom types import SimpleNamespace\n"
                                + "def poll(_seconds):\n"
                                + "    Path(" + repr(str(polled)) + ").touch()\n"
                                + "    time.sleep(0.01)\n"
                                + "execute.time = SimpleNamespace(time=time.time, monotonic=time.monotonic, sleep=poll)")
        writer = self.f.bin / "tee"
        writer.write_text("#!" + sys.executable + "\nimport json, re, sys, time\nfrom pathlib import Path\n"
                          + "held, polled = Path(" + repr(str(held)) + "), Path(" + repr(str(polled)) + ")\n"
                          + "results = Path(" + repr(self.f.executor["state_dir"]) + ") / 'results'\n"
                          + "ack = re.search(r'/\\.?ack-([0-9a-f]{32})', sys.argv[1])\n"
                          + "def finished(): return json.loads((results / (ack[1] + '.json')).read_text())['phase'] == 'complete'\n"
                          + "with open(sys.argv[1], 'w') as output:\n"
                          # The first sleep may follow a check from before this
                          # open; only the second proves a poll in the window.
                          + "    for _ in range(2 if ack else 0):\n"
                          + "        polled.unlink(missing_ok=True)\n"
                          + "        while not polled.exists() and not finished(): time.sleep(0.01)\n"
                          + "        held.touch()\n"
                          + "    output.write(sys.stdin.read())\n")
        writer.chmod(0o700)
        self.f.tick("live")
        self.assertTrue(held.exists(), "ack writer must reach the observed window")
        result = self.f.terminal()
        self.assertEqual((result["status"], result["reason"]), ("succeeded", None))
        state = Path(self.f.executor["state_dir"])
        ack = state / ("ack-" + result["run_id"])
        self.assertEqual(ack.read_text(), result["export_sha256"] + "\n")
        self.assertEqual(ack.stat().st_mode & 0o777, 0o600)
        self.assertFalse(list(state.glob(".ack-*")))

    def test_pending_alarm_survives_crash_and_delivers_once(self):
        from orchestrate import queue_alarm, deliver_alarms
        state = copy.deepcopy(self.f.live_state)
        result = {"mode": "live", "nixcfg_rev": self.f.new, "hausnetz_rev": self.f.new_hnet,
                  "run_id": "e" * 32, "generation": "system-1-link", "reason": "acceptance_failed_or_timeout"}
        queue_alarm(self.f.orchestrator, state, "acceptance-crash", result, "ACCEPTANCE FAILED")
        # Simulate exit after the durable queue write, before its first send.
        self.f.tick("live")
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.assertIn("generation=system-1-link reason=acceptance_failed_or_timeout", self.f.events("mailbox")[0]["text"])
        state = self.f.state()
        self.assertEqual(state["pending_alarms"], {})
        with mock.patch("orchestrate.alarm") as alarm:
            deliver_alarms(self.f.orchestrator, state)
            alarm.assert_not_called()

    def test_queued_alarm_receipt_prevents_requeue_after_crash(self):
        from orchestrate import queue_alarm, deliver_alarms
        state = copy.deepcopy(self.f.live_state)
        result = {"mode": "live", "nixcfg_rev": self.f.new, "hausnetz_rev": self.f.new_hnet,
                  "run_id": "e" * 32, "generation": "system-1-link", "reason": "test_failure"}
        queue_alarm(self.f.orchestrator, state, "receipt-test", result, "ACCEPTANCE FAILED")
        with mock.patch("orchestrate.alarm") as alarm:
            deliver_alarms(self.f.orchestrator, state)
            # A report flag lost in a crash may try to queue the same event again.
            queue_alarm(self.f.orchestrator, state, "receipt-test", result, "ACCEPTANCE FAILED")
            deliver_alarms(self.f.orchestrator, state)
            alarm.assert_called_once()
        self.assertEqual(state["pending_alarms"], {})

    def test_awaiting_ack_alarm_fields_and_recovery(self):
        self.attended_setup()
        self.f.tick("live")
        pending = self.f.state()["pending"]
        message = self.f.events("mailbox")[0]["text"]
        self.assertIn("generation=" + os.readlink(self.f.executor["system_profile"]), message)
        self.assertIn("reason=attended_ack_required", message)
        self.assertIn("run_token=" + pending["run_id"], message)
        self.assertIn("ack_command=" + pending["ack_command"], message)
        command = pending["ack_command"]
        completed = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=5)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual((Path(self.f.orchestrator["state_file"]).parent / ("ack-live-" + pending["run_id"])).read_text().strip(), pending["run_id"])

    def crash_after_queued_alarm(self, suffix):
        import orchestrate
        original_save = orchestrate.save_state
        crashed = False
        def save_then_crash(config, state):
            nonlocal crashed
            original_save(config, state)
            if not crashed and any(key.endswith(suffix) for key in state.get("pending_alarms", {})):
                crashed = True
                raise RuntimeError("crash after queued alarm")
        self.f.save()
        with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.save_state", side_effect=save_then_crash):
            try:
                tick(self.f.orchestrator)
            except RuntimeError:
                pass
        self.assertTrue(crashed)

    def test_awaiting_ack_alarm_recovers_save_send_crash(self):
        self.attended_setup()
        self.f.orchestrator["mode"] = "live"
        self.crash_after_queued_alarm("-awaiting-ack")
        self.assertFalse(self.f.events("mailbox"))
        self.f.tick()
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.assertIn("awaiting attended ack", self.f.events("mailbox")[0]["text"])
        self.f.tick()
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.assertFalse(self.f.events("switch"))

    def test_ack_timeout_alarm_recovers_save_send_crash(self):
        self.attended_setup()
        self.f.tick("live")
        state = self.f.state()
        state["pending"]["ack_deadline"] = 0
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.crash_after_queued_alarm("-ack-timeout")
        self.assertEqual(len(self.f.events("mailbox")), 1)
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "ack_timeout")
        self.assertEqual(len(self.f.events("mailbox")), 2)
        self.assertIn("reason=attended_ack_timeout", self.f.events("mailbox")[-1]["text"])
        self.f.tick()
        self.assertEqual(len(self.f.events("mailbox")), 2)
        self.assertFalse(self.f.events("switch"))

    def test_completed_vm_test_failure_marks_pair_failed(self):
        self.f.scenario["vm_test_response"] = {"workflow_runs": [
            {"id": 2, "head_sha": self.f.new_hnet, "status": "completed", "conclusion": "failure"}]}
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "failed")
        self.assertEqual(self.f.terminal()["reason"], "vm_test_completed_failure")
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])
        self.f.tick()
        self.assertEqual(len(self.f.events("prepare")), 1)
        self.assertFalse(self.f.events("switch"))
        self.assertFalse(any("WAIT EXCEEDED" in e["text"] for e in self.f.events("mailbox")))

    def test_clear_failed_requires_reason_and_allows_vm_test_retry(self):
        self.f.scenario["vm_test_response"] = {"workflow_runs": [
            {"id": 2, "head_sha": self.f.new_hnet, "status": "completed", "conclusion": "cancelled"}]}
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["reason"], "vm_test_completed_cancelled")
        before = self.f.state()
        result = self.f.tick(args=("--clear-failed", self.f.new_hnet), expect_ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(before, self.f.state())
        self.f.tick(args=("--clear-failed", "invalid", "--reason", "inspected"), expect_ok=False)
        self.assertEqual(before, self.f.state())
        for arguments in (("--clear-failed", ""), ("--clear-failed", "", "--reason", "inspected"),
                          ("--clear-failed", self.f.new_hnet, "--reason", "inspected", "--test-alarm")):
            self.assertNotEqual(self.f.tick(args=arguments, expect_ok=False).returncode, 0)
            self.assertEqual(before, self.f.state())
        self.f.scenario.pop("vm_test_response")
        self.f.tick()
        self.assertEqual(len(self.f.events("prepare")), 1)
        self.f.tick(args=("--clear-failed", self.f.new_hnet, "--reason", "operator verified successful workflow rerun"))
        state = self.f.state()
        self.assertNotIn(self.f.new_hnet, state["failed"])
        self.assertNotIn(self.f.key, state["attempted"])
        self.assertFalse(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())
        self.assertFalse(ledger(self.f.orchestrator, "attempted", self.f.key).exists())
        self.assertEqual(state["failed_cleared"][-1]["rev"], self.f.new_hnet)
        self.assertIn("successful workflow rerun", state["failed_cleared"][-1]["reason"])
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertEqual(len(self.f.events("prepare")), 2)

    def test_clear_failed_preserves_other_history_and_disable_latch(self):
        state = copy.deepcopy(self.f.live_state)
        state.update(failed=[self.f.new_hnet, self.f.old_hnet], disabled={"alarmed": True},
                     attempted={self.f.key: {"status": "failed", "order": 1},
                                "other": {"status": "failed", "order": 2}})
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        from common import atomic_json
        atomic_json(ledger(self.f.orchestrator, "failed", self.f.new_hnet), {"status": "failed"})
        atomic_json(ledger(self.f.orchestrator, "attempted", self.f.key), {"status": "failed"})
        self.f.tick(args=("--clear-failed", self.f.new_hnet, "--reason", "operator inspected workflow"))
        state = self.f.state()
        self.assertEqual(state["failed"], [self.f.old_hnet])
        self.assertEqual(list(state["attempted"]), ["other"])
        self.assertIn("disabled", state)
        self.assertFalse(self.f.events("start"))
        state["pending"] = {"run_id": "a" * 32}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        result = self.f.tick(args=("--clear-failed", self.f.old_hnet, "--reason", "inspected"), expect_ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.f.state(), state)

    def test_clear_failed_matches_exact_attempt_keys_and_ledger_stems(self):
        from common import atomic_json
        target = self.f.new_hnet
        matching = [self.f.key, "trial-" + self.f.key, "a" * 40 + "-" + target]
        preserved = ["other", target, "g" * 40 + "-" + target,
                     "a" * 39 + "-" + target, "a" * 41 + "-" + target,
                     "trial-trial-" + self.f.key, self.f.key + "-extra",
                     self.f.key + "0", self.f.key[:-1],
                     self.f.old_hnet + "-" + self.f.old_hnet]
        state = copy.deepcopy(self.f.live_state)
        state["failed"] = [target, self.f.old_hnet]
        state["attempted"] = {key: {"status": "failed", "order": order}
                              for order, key in enumerate(matching + preserved)}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        for key in matching + preserved:
            atomic_json(ledger(self.f.orchestrator, "attempted", key), {"status": "failed"})
        for key in (target, self.f.old_hnet, target + "0"):
            atomic_json(ledger(self.f.orchestrator, "failed", key), {"status": "failed"})
        self.f.tick(args=("--clear-failed", target, "--reason", "inspected"))
        self.assertEqual(set(self.f.state()["attempted"]), set(preserved))
        self.assertEqual(self.f.state()["failed"], [self.f.old_hnet])
        for key in matching + preserved:
            self.assertEqual(ledger(self.f.orchestrator, "attempted", key).exists(), key in preserved, key)
        for key in (target, self.f.old_hnet, target + "0"):
            self.assertEqual(ledger(self.f.orchestrator, "failed", key).exists(), key != target, key)

    def test_clear_failed_covers_evicted_tombstones_and_persists_reason_first(self):
        import orchestrate
        from common import atomic_json
        target = self.f.new_hnet
        state = copy.deepcopy(self.f.live_state)  # revision evicted from summaries
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        failed = ledger(self.f.orchestrator, "failed", target)
        attempted = ledger(self.f.orchestrator, "attempted", self.f.key)
        atomic_json(failed, {"status": "failed"})
        atomic_json(attempted, {"status": "failed"})
        original = orchestrate.save_state
        def check_audit_before_clear(config, state):
            self.assertTrue(failed.exists())
            self.assertTrue(attempted.exists())
            self.assertEqual(state["failed_cleared"][-1]["reason"], "inspected")
            original(config, state)
        with mock.patch("orchestrate.save_state", side_effect=check_audit_before_clear):
            tick({**self.f.orchestrator, "clear_failed": target, "clear_reason": "inspected"})
        self.assertFalse(failed.exists())
        self.assertFalse(attempted.exists())

    def test_trial_report_and_outbox_survive_real_run(self):
        self.f.scenario["ticket_fail"] = True
        self.f.tick(args=("--once", "--dry-run"))
        trial_key = self.f.terminal()["run_key"]
        self.assertTrue(trial_key.startswith("trial-"))
        trial_id = self.f.terminal()["run_id"]
        self.f.tick("live")
        self.assertEqual(self.f.state()["reports"][trial_key]["result"]["run_id"], trial_id)
        self.assertTrue(ledger(self.f.orchestrator, "outbox", trial_key).exists())
        self.assertIn(self.f.key, self.f.state()["reports"])

    def test_trial_executor_skips_both_attempt_checks_and_write(self):
        token = "c" * 32
        attempt = Path(self.f.executor["state_dir"]) / "attempted" / (self.f.new + ".json")
        self.f.write(attempt, '{"original":true}')
        self.f.run_id = token
        self.f.save()
        refused = False
        with mock.patch.dict(os.environ, self.f.env):
            try:
                execute_transaction(self.f.executor, self.f.new, self.f.new_hnet, "dry-run",
                                    self.f.new_version, self.f.manifest_sha, self.f.old, token, trial=True)
            except Manual:
                refused = True
        self.assertFalse(refused)
        self.assertEqual(self.f.result()["status"], "dry-run")
        self.assertEqual(attempt.read_text(), '{"original":true}')


    def pending_record(self, mode="live"):
        return {"nixcfg_rev": self.f.new, "hausnetz_rev": self.f.new_hnet, "mode": mode,
                "run_id": "a" * 32, "run_key": self.f.key, "phase": "executor",
                "running_nixcfg_rev": self.f.old, "trusted_hausnetz_rev": self.f.old_hnet,
                "expected_version": self.f.new_version, "manifest_sha256": self.f.manifest_sha,
                "data_guard_before": {"site": {"rev": 8, "devices": 1, "floors": 1, "rooms": 1},
                                      "layout": {"rev": 3, "entities": 0}},
                "deadline": time.time() + 5}

    def test_failed_units_captured_before_and_after_rollback(self):
        for unavailable in (False, True):
            with self.subTest(unavailable=unavailable), tempfile.TemporaryDirectory(prefix="t125-diag-") as tmp:
                fixture = Fixture(Path(tmp))
                token = "f" * 32
                state = Path(fixture.executor["state_dir"])
                fixture.write(state / ("ack-live-" + token), token)
                fixture.write(state / ("ack-" + token), hashlib.sha256(b'{"devices":[]}').hexdigest())
                fixture.run_id = token
                observations = []
                def failed(*, diagnostic=False):
                    if not diagnostic:
                        return []
                    system = Path(fixture.executor["current_system"]).resolve()
                    observations.append(system)
                    if system == fixture.new_system:
                        if unavailable:
                            raise Manual("diagnostic_unavailable")
                        return ["candidate.service"]
                    return ["rollback.service"]
                fixture.save()
                try:
                    with mock.patch.dict(os.environ, fixture.env), mock.patch("execute.failed_units", side_effect=failed), \
                            mock.patch("execute.health", side_effect=[True, False, True]):
                        error = None
                        try:
                            execute_transaction(fixture.executor, fixture.new, fixture.new_hnet, "live",
                                                fixture.new_version, fixture.manifest_sha, fixture.old, token)
                        except Exception as exc:
                            error = exc
                    self.assertIsNone(error, "diagnostic read failure must not interrupt rollback")
                    result = fixture.result()
                    self.assertEqual(observations, [fixture.new_system, fixture.old_system])
                    self.assertEqual(result.get("failed_units_before_rollback"),
                                     ["unavailable"] if unavailable else ["candidate.service"])
                    self.assertEqual(result["failed_units_after_activation"], ["rollback.service"])
                    self.assertEqual(result["rollback"], "succeeded")
                    self.assertEqual(len(fixture.events("switch")), 2)
                finally:
                    fixture.stop()

    def test_acceptance_decision_precedes_slow_alarm_retry(self):
        pending = self.pending_record()
        clock = [time.time()]
        pending["deadline"] = clock[0] + 5
        state = {**copy.deepcopy(self.f.live_state), "pending": pending,
                 "pending_alarms": {"old": {"label": "OLD", "result": {}}}}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.orchestrator["mode"] = "live"
        decisions = []
        def remote(_config, action, *_args, **kwargs):
            if action == "acceptance":
                decisions.append((kwargs["digest"], clock[0]))
                return ""
            self.assertEqual(action, "status")
            return json.dumps({"unit_state": "active", "result": {
                **pending, "schema": "inspr.pharos.guarded-deploy-result.v1",
                "status": "running", "phase": "acceptance_ready"}})
        def slow_retry(*_args):
            clock[0] += 100  # failed routes can consume the entire window
        with mock.patch("orchestrate.remote", side_effect=remote), \
                mock.patch("orchestrate.acceptance", return_value="fail"), \
                mock.patch("orchestrate.deliver_alarms", side_effect=slow_retry), \
                mock.patch("orchestrate.time.time", side_effect=lambda: clock[0]), \
                mock.patch("orchestrate.finish"):
            tick(self.f.orchestrator)
        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0][0], "fail")
        self.assertLess(decisions[0][1], pending["deadline"])

    def test_pre_pair_alarm_is_durable_on_delivery_failure(self):
        from orchestrate import pre_pair_failure, deliver_alarms
        state = {**copy.deepcopy(self.f.live_state), "pre_pair_failure": {"since": 0, "alarmed": False}}
        with mock.patch("orchestrate.alarm", return_value=False):
            pre_pair_failure(self.f.orchestrator, state)
        saved = self.f.state()
        self.assertTrue(saved["pre_pair_failure"]["alarmed"])
        self.assertEqual([e["label"] for e in saved.get("pending_alarms", {}).values()], ["CD PREFLIGHT UNAVAILABLE"])
        with mock.patch("orchestrate.alarm", return_value=True) as alarm:
            deliver_alarms(self.f.orchestrator, saved)
        alarm.assert_called_once()
        self.assertFalse(self.f.state()["pending_alarms"])

    def test_vm_wait_alarm_is_durable_on_delivery_failure(self):
        from orchestrate import deliver_alarms
        state = {**copy.deepcopy(self.f.live_state),
                 "vm_test_wait": {"rev": self.f.new_hnet, "since": 0, "alarmed": False}}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.orchestrator["mode"] = "live"
        self.f.save()
        with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.alarm", return_value=False), \
                mock.patch("orchestrate.comment"), mock.patch("orchestrate.vm_test", return_value=("manual", "vm_test_missing")):
            tick(self.f.orchestrator)
        saved = self.f.state()
        self.assertTrue(saved["vm_test_wait"]["alarmed"])
        self.assertEqual([e["label"] for e in saved.get("pending_alarms", {}).values()], ["VM-TEST WAIT EXCEEDED"])
        with mock.patch("orchestrate.alarm", return_value=True) as alarm:
            deliver_alarms(self.f.orchestrator, saved)
            deliver_alarms(self.f.orchestrator, saved)
        alarm.assert_called_once()
        self.assertFalse(self.f.state()["pending_alarms"])

    def test_executor_preflight_backoff_tracks_main_and_running(self):
        self.f.scenario["failed_units"] = "broken.service loaded failed failed Broken unit"
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "preflight_refused")
        count = len(self.f.events("prepare"))
        self.f.tick()
        self.assertEqual(len(self.f.events("prepare")), count)
        self.assertEqual(len(self.f.events("start")), 1)
        state = self.f.state()
        self.assertEqual(state.get("evaluated", {}).get("running"), self.f.old)
        tree = self.f.git(self.f.repo, "rev-parse", self.f.old + "^{tree}")
        changed_running = self.f.git(self.f.repo, "commit-tree", tree, "-p", self.f.old, "-m", "alternate running baseline")
        self.f.write(Path(self.f.executor["evidence_file"]), json.dumps({
            "schema": "inspr.pharos.nix-deployment-evidence.v1", "source_revision": changed_running}))
        import orchestrate
        with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.finish"), \
                mock.patch("orchestrate.gate_g1", wraps=orchestrate.gate_g1) as gate:
            tick(self.f.orchestrator)
        self.assertEqual(gate.call_count, 1, "a changed running revision must bypass the refusal backoff")
        self.assertEqual(gate.call_args.args[1], changed_running)
        self.f.write(Path(self.f.executor["evidence_file"]), json.dumps({
            "schema": "inspr.pharos.nix-deployment-evidence.v1", "source_revision": self.f.old}))
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.orchestrator["mode"] = "live"
        self.f.advance("extra.nix", "main moved\n")
        with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.gate_g1", wraps=orchestrate.gate_g1) as gate:
            tick(self.f.orchestrator)
        self.assertEqual(gate.call_count, 1, "a new main must bypass the refusal backoff")

    def test_pending_rehearsal_skips_route_probes(self):
        pending = {**self.pending_record("rehearse"), "rehearsal": "A"}
        state = {**copy.deepcopy(self.f.live_state), "pending": pending}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.orchestrator.update(mode="rehearse", rehearsal="A", rehearsal_reason="inspect recovery")
        with mock.patch("orchestrate.rehearsal_preflight") as probe, mock.patch("orchestrate.reconcile") as reconcile:
            tick(self.f.orchestrator)
        probe.assert_not_called()
        reconcile.assert_called_once()

    def test_operator_reasons_reject_with_exact_messages(self):
        from orchestrate import operator_reason
        cases = [("", " requires --reason <text>"), (" \t ", " requires --reason <text>"),
                 ("x" * 501, " --reason must be at most 500 characters"),
                 ("line\n", " --reason must contain no control characters"),
                 ("tab\tinside", " --reason must contain no control characters"),
                 ("nul\x00inside", " --reason must contain no control characters"),
                 ("format\u202e", " --reason must contain no control characters")]
        for command, argv in (("rehearse", ("rehearse", "--variant", "A")),
                              ("--clear-disable", ("--clear-disable",)),
                              ("--clear-failed", ("--clear-failed", self.f.new_hnet)),
                              ("--disable", ("--disable",))):
            for value, suffix in cases:
                with self.subTest(command=command, value=repr(value)):
                    message = command + suffix
                    rejected = None
                    try:
                        operator_reason(value, command)
                    except Manual as exc:
                        rejected = str(exc)
                    self.assertEqual(rejected, message)
                    if "\x00" not in value:
                        result = self.f.tick(args=(*argv, "--reason", value), expect_ok=False)
                        self.assertEqual(result.returncode, 2)
                        self.assertEqual(result.stderr.splitlines()[-1], "orchestrate: error: " + message)
        self.assertFalse(self.f.events())
        self.assertFalse(Path(self.f.orchestrator["state_file"]).exists())

    def test_sysinit_reactivation_refuses_g3_and_rehearsal(self):
        from execute import rehearsal_units
        for function, text, reason in (
                (gate_units, "would run sysinit-reactivation\nwould restart the following units: hausnetz.service", "G3_unrecognized_activation_output"),
                (rehearsal_units, "would run sysinit-reactivation", "rehearsal_activation_not_empty")):
            with self.subTest(function=function.__name__):
                rejected = None
                try:
                    function(text)
                except Manual as exc:
                    rejected = str(exc)
                self.assertEqual(rejected, reason)

    def test_execute_dry_run_accepts_switch_inhibitor_stderr(self):
        self.f.scenario.update(activation_stderr=True, activation=(
            "Not checking switch inhibitors (action = dry-activate)\n"
            "would stop the following units: hausnetz.service, polkit.service\n"
            "would activate the configuration...\n"
            "would reload the following units: dbus-broker.service\n"
            "would start the following units: hausnetz.service, polkit.service"))
        self.f.execute()
        self.assertEqual(self.f.result()["status"], "dry-run")
        self.assertEqual(self.f.result()["gates"]["G3"], "pass")
        self.assertFalse(self.f.events("switch"))

    def test_old_rehearsal_ticket_reason_is_last_and_null(self):
        from orchestrate import log_line, reconcile
        for missing in (True, False):
            pending = {**self.pending_record("rehearse"), "rehearsal": "A"}
            if not missing:
                pending["rehearsal_reason"] = None
            state = {**copy.deepcopy(self.f.live_state), "pending": pending}
            response = {"unit_state": "inactive", "result": {**pending,
                "schema": "inspr.pharos.guarded-deploy-result.v1", "status": "rolled_back",
                "phase": "complete", "completed_at": "fixture"}}
            with mock.patch("orchestrate.remote", return_value=json.dumps(response)), \
                    mock.patch("orchestrate.comment") as comment:
                reconcile(self.f.orchestrator, state)
            line = comment.call_args.args[1]
            self.assertTrue(line.startswith("TEST (no action): hausnetz-cd "))
            self.assertTrue(line.endswith(" rehearsal_reason=null"), line)
            self.assertEqual(line.count("rehearsal_reason="), 1)
            self.assertTrue(log_line({**pending, "status": "rolled_back"}).endswith(" rehearsal_reason=null"))

    def test_disable_works_while_tick_locked_and_survives_restart(self):
        from orchestrate import disable_marker
        directory = Path(self.f.orchestrator["cache_dir"])
        directory.mkdir()
        with (directory / "orchestrator.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.f.tick(args=("--disable", "--reason", "operator stop"))
        self.assertIn("durable stop marker written", result.stdout)
        marker = disable_marker(self.f.orchestrator)
        self.assertEqual(marker.stat().st_mode & 0o777, 0o600)
        value = json.loads(marker.read_text())
        self.assertEqual(value["reason"], "operator stop")
        self.assertIs(value["operator"], True)
        import datetime
        self.assertIsNotNone(datetime.datetime.fromisoformat(value["at"]).tzinfo)
        for _ in range(2):
            result = self.f.tick()  # each call launches a new controller
            self.assertIn("operator stop set", result.stdout)
            self.assertEqual(self.f.state()["operator_stop"]["reason"], "operator stop")
            self.assertTrue(self.f.state().get("operator_stop", {}).get("operator"))
        self.assertFalse(self.f.events(), "a stopped tick must do no external work or alarm")

    def test_clear_disable_removes_marker_and_latch(self):
        from orchestrate import disable_marker
        self.f.tick(args=("--disable", "--reason", "operator stop"))
        self.f.tick()
        self.f.tick(args=("--clear-disable", "--reason", "OPS inspected recovery"))
        self.assertFalse(disable_marker(self.f.orchestrator).exists())
        self.assertNotIn("operator_stop", self.f.state())
        self.assertNotIn("disabled", self.f.state())
        self.assertEqual(self.f.state()["disable_cleared"]["reason"], "OPS inspected recovery")
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "dry-run")

    def test_clear_disable_busy_is_explicit_after_five_seconds(self):
        directory = Path(self.f.orchestrator["cache_dir"])
        directory.mkdir()
        with (directory / "orchestrator.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            started = time.monotonic()
            result = self.f.tick(args=("--clear-disable", "--reason", "OPS inspected recovery"), expect_ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("busy: a tick holds the lock; retry", result.stderr)
        self.assertGreaterEqual(time.monotonic() - started, 5)
        self.assertLess(time.monotonic() - started, 7)

    def test_disable_write_failure_is_explicit(self):
        path = Path(self.f.orchestrator["state_file"]).parent
        path.write_text("not a directory")
        result = self.f.tick(args=("--disable", "--reason", "operator stop"), expect_ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not write durable disable marker", result.stderr)
        self.assertFalse(self.f.events())

    def test_malformed_disable_marker_fails_closed(self):
        from orchestrate import disable_marker
        self.f.write(disable_marker(self.f.orchestrator), "{broken json")
        result = self.f.tick()
        self.assertIn("malformed or unreadable operator disable marker; disabled (fail-closed)", result.stdout)
        self.assertTrue(self.f.state().get("operator_stop", {}).get("operator"))
        self.assertFalse(self.f.events())

    def test_reconcile_operator_stop_refuses_live_and_dry_pass(self):
        from orchestrate import reconcile, disable_marker
        for mode in ("live", "dry-run"):
            with self.subTest(mode=mode):
                disable_marker(self.f.orchestrator).unlink(missing_ok=True)
                pending = self.pending_record(mode)
                pending["trial"] = mode == "dry-run"
                state = {**copy.deepcopy(self.f.live_state), "pending": pending}
                decisions, statuses = [], []
                def stop():
                    self.f.write(disable_marker(self.f.orchestrator), json.dumps({
                        "operator": True, "at": "2026-11-27T17:30:34+00:00", "reason": "operator stop"}))
                def remote(_config, action, *_args, **kwargs):
                    if action == "acceptance":
                        decisions.append(kwargs["digest"])
                        return ""
                    statuses.append(action)
                    if mode == "dry-run":
                        stop()  # the next poll must observe a newly written marker
                    result = {**pending, "schema": "inspr.pharos.guarded-deploy-result.v1",
                              "status": "running", "phase": "acceptance_ready" if mode == "live" else "build"}
                    if len(statuses) > 1:
                        result.update(status="failed", phase="complete", completed_at="fixture", rollback="succeeded")
                    return json.dumps({"unit_state": "active", "result": result})
                def accept(*_args):
                    stop()  # stop arrived while the adapter was running
                    return "pass"
                with mock.patch("orchestrate.remote", side_effect=remote), \
                        mock.patch("orchestrate.acceptance", side_effect=accept), mock.patch("orchestrate.comment"):
                    reconcile(self.f.orchestrator, state)
                self.assertNotIn("pass", decisions)
                result = state["reports"][self.f.key]["result"]
                self.assertTrue(result.get("operator_disabled"))
                if mode == "live":
                    self.assertIn("fail", decisions)
                    self.assertEqual(result["rollback"], "succeeded")
                else:
                    self.assertEqual(result["status"], "operator_disabled")
                    self.assertEqual(len(statuses), 1)
                self.assertIsNone(state["pending"])

    def test_live_child_blocks_tick_and_queues_one_persistent_alarm(self):
        from orchestrate import deliver_alarms
        record = Path(self.f.orchestrator["state_file"]).parent / "controller-children.json"
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        try:
            self.f.write(record, json.dumps([{"pid": child.pid, "pgid": child.pid}]))
            result = self.f.tick()
            self.assertEqual(result.stdout.strip(), "hausnetz-cd: tick skipped; earlier controller child still alive")
            self.assertFalse(self.f.events())
            state = self.f.state()
            state["child_blocked"]["since"] -= 1801
            self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
            from orchestrate import queue_alarm
            with mock.patch("orchestrate.alarm", return_value=False), \
                    mock.patch("orchestrate.queue_alarm", wraps=queue_alarm) as queue:
                tick(self.f.orchestrator)
                tick(self.f.orchestrator)
            self.assertEqual(queue.call_count, 1, "one queued alarm per continuous child-block episode")
            state = self.f.state()
            self.assertTrue(state["child_blocked"]["alarmed"])
            self.assertEqual(len(state["pending_alarms"]), 1)
            self.assertEqual(next(iter(state["pending_alarms"].values()))["label"], "CD CHILD STILL ALIVE")
            with mock.patch.dict(os.environ, self.f.env):
                deliver_alarms(self.f.orchestrator, state)
            self.assertEqual(json.loads(record.read_text()), [{"pid": child.pid, "pgid": child.pid}])
            self.f.tick()
            self.assertEqual(len(self.f.events("mailbox")), 1)
            self.assertFalse(self.f.events("start"))
        finally:
            child.terminate()
            child.wait(timeout=3)

    def test_stale_child_record_clears_and_tick_proceeds(self):
        record = Path(self.f.orchestrator["state_file"]).parent / "controller-children.json"
        child = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
        child.wait(timeout=3)
        self.f.write(record, json.dumps([{"pid": child.pid, "pgid": child.pid}]))
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "dry-run")
        self.assertFalse(record.exists())
        from common import child_group_alive
        if os.getpgid(os.getpid()) != os.getpid():
            self.assertFalse(child_group_alive({"pid": os.getpid(), "pgid": os.getpid()}),
                             "a live PID in the wrong group is a stale record")

    def test_controller_term_and_int_kill_descendant_group(self):
        from common import child_group_alive
        from process_groups import kill_group
        script = self.f.root / "child-controller.py"
        adapter = self.f.root / "child-adapter.py"
        pidfile = self.f.root / "adapter-pids"
        record = self.f.root / "child-record.json"
        adapter.write_text("import os,signal,subprocess,sys,time\nfrom pathlib import Path\n"
                           "signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
                           "child=subprocess.Popen([sys.executable,'-c','import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(60)'])\n"
                           + "Path(" + repr(str(pidfile)) + ").write_text(str(os.getpid())+' '+str(child.pid))\n"
                           "time.sleep(60)\n")
        script.write_text("import sys\nsys.path.insert(0," + repr(str(SOURCE)) + ")\n"
                          "from common import controller_children,run\n"
                          "with controller_children(" + repr(str(record)) + "):\n"
                          "    run(sys.executable,[" + repr(str(adapter)) + "],timeout=60)\n")
        for sig in (signal.SIGTERM, signal.SIGINT):
            pidfile.unlink(missing_ok=True)
            controller = subprocess.Popen([sys.executable, "-B", str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            pgid = None
            try:
                deadline = time.monotonic() + 5
                while not pidfile.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(pidfile.exists())
                pgid = int(pidfile.read_text().split()[0])
                controller.send_signal(sig)
                _out, error = controller.communicate(timeout=5)
                self.assertEqual(controller.returncode, 128 + sig, error)
                deadline = time.monotonic() + 3
                while child_group_alive({"pid": pgid, "pgid": pgid}) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertFalse(child_group_alive({"pid": pgid, "pgid": pgid}), "controller exit must kill the entire child group")
                self.assertFalse(record.exists())
            finally:
                if pgid:
                    try:
                        kill_group(pgid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                if controller.poll() is None:
                    controller.kill()
                    controller.wait(timeout=3)

    def test_controller_normal_and_exception_exit_cancel_children(self):
        from common import controller_children, child_process, child_group_alive, run, cancel_child
        record = self.f.root / "owned-children.json"
        pidfile = self.f.root / "normal-child-pid"
        adapter = self.f.root / "normal-adapter.py"
        adapter.write_text("import subprocess,sys\nfrom pathlib import Path\n"
                           "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'],"
                           "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n"
                           + "Path(" + repr(str(pidfile)) + ").write_text(str(child.pid))\n")
        cancellations = []
        def cancel_normal(process):
            cancelled = cancel_child(process)
            cancellations.append((process.pid, cancelled))
            return cancelled
        child = None
        try:
            with mock.patch("common.cancel_child", side_effect=cancel_normal):
                with controller_children(record):
                    run(sys.executable, [str(adapter)])
            self.assertEqual(len(cancellations), 1)
            pid, cancelled = cancellations[0]
            entry = {"pid": pid, "pgid": pid}
            if cancelled:
                self.assertFalse(record.exists(), "successful cancellation must clear ownership")
                deadline = time.monotonic() + 3
                while child_group_alive(entry) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertFalse(child_group_alive(entry), "successful cancellation must stop descendants")
            else:
                # A restricted host can deny KILL just as the group exits.
                # Require ownership after denial, without racing a second
                # liveness probe against asynchronous process termination.
                self.assertTrue(record.exists(), "denied cancellation must retain exact ownership")
                self.assertEqual(json.loads(record.read_text()), [entry],
                                 "denied cancellation must retain exact ownership")
            with self.assertRaisesRegex(RuntimeError, "fixture exception"), controller_children(record):
                with child_process([sys.executable, "-c", "import time; time.sleep(30)"]) as child:
                    self.assertTrue(record.exists())
                    raise RuntimeError("fixture exception")
            self.assertIsNotNone(child.returncode)
            self.assertFalse(child_group_alive({"pid": child.pid, "pgid": child.pid}))
        finally:
            if child is not None and child.poll() is None:
                child.kill()
                child.wait(timeout=3)
            if pidfile.exists():
                try:
                    os.kill(int(pidfile.read_text()), signal.SIGKILL)
                except OSError:
                    pass

    def test_controller_signal_during_child_registration_cleans_group(self):
        import common
        record = self.f.root / "registration-child.json"
        original = common.atomic_json
        entries = []
        def interrupt_registration(path, value):
            original(path, value)
            if path == record and value:
                entries.extend(value)
                signal.raise_signal(signal.SIGTERM)
        code = None
        with mock.patch("common.atomic_json", side_effect=interrupt_registration):
            try:
                with common.controller_children(record):
                    common.run(sys.executable, ["-c", "import time; time.sleep(30)"])
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, 143)
        self.assertEqual(len({entry["pid"] for entry in entries}), 1)
        with self.assertRaises(ProcessLookupError):
            os.getpgid(entries[0]["pid"])
        if record.exists():
            # Restricted hosts can deny KILL after TERM reaps the leader;
            # retaining that ownership is the fail-closed outcome.
            self.assertEqual(json.loads(record.read_text()), [entries[0]])

    def test_operator_stop_real_live_executor_rolls_back(self):
        from orchestrate import disable_marker
        adapter = self.f.root / "stop-during-acceptance.py"
        marker = disable_marker(self.f.orchestrator)
        adapter.write_text("import json, sys\nfrom pathlib import Path\n"
                           "if sys.argv[1] in ('--preflight','--release'):\n    print('{\"ok\":true}'); sys.exit(0)\n"
                           + "Path(" + repr(str(marker)) + ").write_text(json.dumps({"
                           "'operator':True,'at':'2026-11-27T17:30:34+00:00','reason':'operator stop'}))\n"
                           "print('{\"schema\":\"hausnetz.acceptance.v1\",\"ok\":true}')\n")
        self.f.orchestrator["acceptance_command"] = [sys.executable, str(adapter), "{trusted_rev}", "{url}",
                                                      "{version}", "{caps_sha256}"]
        self.f.tick("live")
        result = self.f.terminal()
        self.assertTrue(result.get("operator_disabled"))
        self.assertEqual(result["acceptance"], "fail")
        self.assertEqual(result["rollback"], "succeeded")
        self.assertEqual(len(self.f.events("switch")), 2)
        self.assertEqual(result["checker_verdict"], "pass")
        self.assertFalse(self.f.state()["failed"])
        self.assertFalse(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())
        self.assertEqual(Path(self.f.executor["current_system"]).resolve(), self.f.old_system)
        self.assertTrue(self.f.state().get("operator_stop", {}).get("operator"))
        self.assertFalse(any("CD DISABLED" in e["text"] for e in self.f.events("mailbox")))

    def operator_stop(self):
        from orchestrate import disable_marker
        self.f.write(disable_marker(self.f.orchestrator), json.dumps({
            "operator": True, "at": "2026-11-27T17:30:34+00:00", "reason": "operator stop"}))

    def test_stop_before_backup_never_acks_or_switches(self):
        import orchestrate
        self.f.orchestrator["mode"] = "live"
        self.f.executor["backup_ack_timeout"] = 1
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(self.f.live_state))
        self.f.save()
        original = orchestrate.remote
        actions = []
        def remote(config, action, *args, **kwargs):
            actions.append(action)
            value = original(config, action, *args, **kwargs)
            if action == "start":
                self.operator_stop()  # before the executor can reach backup_ready
            return value
        with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.remote", side_effect=remote):
            tick(self.f.orchestrator)
        result = self.f.terminal()
        self.assertTrue(result.get("operator_disabled"))
        self.assertEqual(result["reason"], "backup_copy_not_acknowledged")
        self.assertEqual(result["rollback"], "not_required")
        self.assertNotIn("ack", actions)
        self.assertNotIn("export", actions)
        self.assertFalse(list(Path(self.f.executor["state_dir"]).glob("ack-" + result["run_id"])))
        self.assertFalse(self.f.events("switch"))  # executor's switched=False path
        self.assertEqual(Path(self.f.executor["current_system"]).resolve(), self.f.old_system)
        self.assertFalse(self.f.state()["attempted"])
        self.assertFalse(self.f.state()["failed"])

    def test_stop_preserves_latch_and_clears_only_operator(self):
        latch = {"at": "fixture", "reason": "rollback_failed", "run_id": "b" * 32, "alarmed": True}
        state = {**copy.deepcopy(self.f.live_state), "disabled": latch}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.tick(args=("--disable", "--reason", "operator stop"))
        self.f.tick()
        self.assertEqual(self.f.state()["disabled"], latch)
        result = self.f.tick(args=("--clear-disable", "--reason", "inspected operator stop"))
        self.assertIn("cleared operator stop", result.stdout)
        self.assertEqual(self.f.state()["disabled"], latch)
        self.assertNotIn("operator_stop", self.f.state())
        refused = self.f.tick(args=("--clear-disable", "--reason", "wrong clear"), expect_ok=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("--latch", refused.stderr)
        result = self.f.tick(args=("--clear-disable", "--latch", "--reason", "inspected safety latch"))
        self.assertIn("cleared safety latch", result.stdout)
        self.assertNotIn("disabled", self.f.state())

    def test_rollback_failure_while_stopped_sets_safety_latch(self):
        from orchestrate import merge_disable, finish
        self.operator_stop()
        state = copy.deepcopy(self.f.live_state)
        merge_disable(self.f.orchestrator, state)
        result = {**self.pending_record(), "status": "rollback_failed", "rollback": "failed",
                  "reason": "candidate_failed", "rollback_reason": "rollback_health_failed", "operator_disabled": True}
        with mock.patch("orchestrate.report"):
            finish(self.f.orchestrator, state, result)
        self.assertEqual(state["disabled"]["run_id"], result["run_id"])
        self.assertEqual(state["disabled"]["reason"], "rollback_health_failed")
        self.assertFalse(state["disabled"]["alarmed"])
        self.assertIn("operator_stop", state)
        self.assertIn(self.f.key, state["attempted"])
        self.assertIn(self.f.new_hnet, state["failed"])
        self.assertTrue(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())

    def test_checker_fail_then_stop_keeps_failed_target(self):
        import orchestrate
        self.f.orchestrator["mode"] = "live"
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(self.f.live_state))
        self.f.save()
        original = orchestrate.remote
        def remote(config, action, *args, **kwargs):
            value = original(config, action, *args, **kwargs)
            if action == "acceptance" and kwargs["digest"] == "fail":
                self.operator_stop()  # checker FAIL is already decided and sent
            return value
        with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.remote", side_effect=remote), \
                mock.patch("orchestrate.acceptance", return_value="fail"):
            tick(self.f.orchestrator)
        result = self.f.terminal()
        self.assertTrue(result.get("operator_disabled"))
        self.assertEqual(result["checker_verdict"], "fail")
        self.assertEqual(result["rollback"], "succeeded")
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])
        self.assertTrue(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())

    def test_health_failure_stop_during_rollback_keeps_failed_target(self):
        import orchestrate
        self.f.orchestrator["mode"] = "live"
        self.f.scenario.update(health_fail=True, rollback_delay=1)
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(self.f.live_state))
        self.f.save()
        original = orchestrate.remote
        def remote(config, action, *args, **kwargs):
            value = original(config, action, *args, **kwargs)
            if action == "status" and (json.loads(value).get("result") or {}).get("phase") == "rollback":
                self.operator_stop()
            return value
        with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.remote", side_effect=remote):
            tick(self.f.orchestrator)
        result = self.f.terminal()
        self.assertTrue(result.get("operator_disabled"))
        self.assertEqual(result["reason"], "expected_health_failed")
        self.assertEqual(result["rollback"], "succeeded")
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])
        self.assertTrue(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())

    def assert_main_refusal_quiet(self):
        import orchestrate
        reports = copy.deepcopy(self.f.state()["reports"])
        starts = len(self.f.events("start"))
        alarms = len(self.f.events("mailbox"))
        with mock.patch.dict(os.environ, self.f.env), \
                mock.patch("orchestrate.gate_g1", wraps=orchestrate.gate_g1) as g1, \
                mock.patch("orchestrate.gate_g2", wraps=orchestrate.gate_g2) as g2, \
                mock.patch("orchestrate.gate_g4", wraps=orchestrate.gate_g4) as g4, \
                mock.patch("orchestrate.vm_test", wraps=orchestrate.vm_test) as g5:
            for compact in (False, True, False):
                state = self.f.state()
                state.pop("evaluated", None)  # Exercise the durable check, past the cache TTL.
                if compact:
                    state["attempted"].update({"filler-" + str(i): {
                        "status": "reserved", "order": state["sequence"] + i + 1} for i in range(201)})
                    state["sequence"] += 201
                save_state(self.f.orchestrator, state)
                if compact:
                    self.assertNotIn(self.f.key, self.f.state()["attempted"])
                tick(self.f.orchestrator)
            for gate in (g1, g2, g4, g5):
                gate.assert_not_called()
        self.assertEqual(self.f.state()["reports"], reports)
        self.assertEqual(len(self.f.events("start")), starts)
        self.assertEqual(len(self.f.events("mailbox")), alarms)

    def test_stop_after_start_same_main_refused_new_main_retries(self):
        self.test_stop_before_backup_never_acks_or_switches()
        first = self.f.terminal()
        self.f.tick(args=("--clear-disable", "--reason", "inspect stopped backup"))
        self.f.tick()
        refusal = self.f.terminal()
        self.assertEqual(refusal["reason"], "revision_already_attempted")
        self.assertFalse(self.f.state()["failed"])
        self.assertEqual(self.f.state()["attempted"][self.f.key].get("nixcfg_rev"), self.f.new)
        self.assertFalse(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())
        self.assertEqual(self.f.state()["reports"][self.f.key]["result"]["run_id"], first["run_id"])
        self.assertNotEqual(first["run_id"], refusal["run_id"])
        state = self.f.state()
        state["attended_remaining"] = 3
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.assert_main_refusal_quiet()
        self.f.pin(self.f.new_hnet, 3)
        self.f.new = self.f.commit(self.f.repo)
        # The one-second deadline belonged to the intentional no-ack stop.
        self.f.executor["backup_ack_timeout"] = 30
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertEqual(len(self.f.events("switch")), 1)
        self.assertEqual(len(self.f.state()["reports"]), 3)

    def test_stop_during_copy_export_withholds_ack(self):
        import orchestrate
        self.f.orchestrator["mode"] = "live"
        self.f.executor["backup_ack_timeout"] = 1
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(self.f.live_state))
        self.f.save()
        original = orchestrate.remote
        actions = []
        def remote(config, action, *args, **kwargs):
            actions.append(action)
            value = original(config, action, *args, **kwargs)
            if action == "export":
                self.operator_stop()  # backup_ready guard passed; ack has not begun
            return value
        with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.remote", side_effect=remote):
            tick(self.f.orchestrator)
        self.assertIn("export", actions)
        self.assertNotIn("ack", actions)
        self.assertEqual(self.f.terminal()["reason"], "backup_copy_not_acknowledged")
        self.assertFalse(self.f.events("switch"))

    def test_clear_child_replacement_before_unlink_is_preserved(self):
        from orchestrate import clear_child
        record = Path(self.f.orchestrator["state_file"]).parent / "controller-children.json"
        original_read = Path.read_bytes
        for identical in (False, True):
            with self.subTest(identical=identical):
                self.f.write(record, "[]")
                replacement = record.with_name("replacement.json")
                replacement.write_text("[]" if identical else '[{"pid":1,"pgid":1}]')
                replacement_inode = replacement.stat().st_ino
                reads = []
                def read(path):
                    value = original_read(path)
                    if path == record:
                        reads.append(path)
                        if len(reads) == 2:
                            replacement.replace(record)  # after content comparison read
                    return value
                with mock.patch.object(Path, "read_bytes", read):
                    with self.assertRaisesRegex(Manual, "record changed"):
                        clear_child(self.f.orchestrator, "verified dead")
                self.assertTrue(record.exists())
                self.assertEqual(record.stat().st_ino, replacement_inode)
                self.assertFalse(record.with_name("child-cleared.json").exists())

    def test_clear_child_unlinks_before_attribution(self):
        import orchestrate
        record = Path(self.f.orchestrator["state_file"]).parent / "controller-children.json"
        self.f.write(record, "[]")
        original = orchestrate.atomic_json
        def write(path, value):
            self.assertFalse(record.exists())
            original(path, value)
        with mock.patch("orchestrate.atomic_json", side_effect=write):
            orchestrate.clear_child(self.f.orchestrator, "verified dead")

    def test_stopped_latched_tick_reports_once_and_drops_ack_alarm(self):
        from orchestrate import queue_alarm
        pending = self.pending_record()
        state = {**copy.deepcopy(self.f.live_state), "disabled": {"alarmed": True}}
        state["reports"][self.f.key] = {"result": {**pending, "status": "failed"},
                                       "ticket": False, "alarm": False, "order": 1}
        queue_alarm(self.f.orchestrator, state, pending["run_id"] + "-awaiting-ack", pending,
                    "awaiting attended ack")
        self.operator_stop()
        with mock.patch("orchestrate.alarm", return_value=True) as alarm, \
                mock.patch("orchestrate.comment", side_effect=Manual("offline")) as comment:
            tick(self.f.orchestrator)
        self.assertEqual(comment.call_count, 1)
        self.assertEqual(self.f.state()["reports"][self.f.key]["ticket_attempts"], 1)
        self.assertFalse(self.f.state()["pending_alarms"])
        self.assertEqual(alarm.call_count, 0)

    def test_retried_pair_preserves_report_and_outbox(self):
        from orchestrate import finish
        state = copy.deepcopy(self.f.live_state)
        result = {**self.pending_record(), "status": "operator_disabled", "operator_disabled": True}
        with mock.patch("orchestrate.comment", side_effect=Manual("offline")):
            finish(self.f.orchestrator, state, result)
            original_report = copy.deepcopy(state["reports"][self.f.key])
            original_outbox = ledger(self.f.orchestrator, "outbox", self.f.key).read_bytes()
            finish(self.f.orchestrator, state, {**result, "run_id": "b" * 32})
        self.assertEqual(state["reports"][self.f.key], original_report)
        self.assertEqual(ledger(self.f.orchestrator, "outbox", self.f.key).read_bytes(), original_outbox)
        self.assertEqual(len(state["reports"]), 2)
        self.assertTrue(ledger(self.f.orchestrator, "outbox", self.f.key + "-" + "b" * 32).exists())

    def test_operator_stopped_rehearsal_logs_without_aborted_alarm(self):
        from orchestrate import finish
        state = copy.deepcopy(self.f.live_state)
        result = {**self.pending_record("rehearse"), "status": "rehearsal_aborted", "rehearsal": "A",
                  "operator_disabled": True, "reason": "operator_disabled", "rollback": "not_required"}
        output = io.StringIO()
        with mock.patch("orchestrate.comment"), mock.patch("orchestrate.alarm") as alarm, redirect_stdout(output):
            finish(self.f.orchestrator, state, result)
        self.assertEqual(alarm.call_count, 0)
        self.assertIn("rehearsal stopped by operator", output.getvalue())

    def test_clear_absent_safety_latch_is_explicit(self):
        result = self.f.tick(args=("--clear-disable", "--latch", "--reason", "inspect latch"))
        self.assertIn("no safety latch set", result.stdout)
        self.assertNotIn("cleared safety latch", result.stdout)

    def test_alarm_failed_delivery_retries_while_stopped(self):
        from orchestrate import queue_alarm, deliver_alarms
        state = copy.deepcopy(self.f.live_state)
        state["reports"][self.f.key] = {"result": {**self.pending_record(), "status": "failed"},
                                       "ticket": False, "alarm": False, "order": 1}
        queue_alarm(self.f.orchestrator, state, "rollback-failure", self.pending_record(), "ROLLBACK FAILED")
        with mock.patch("orchestrate.alarm", return_value=False) as alarm:
            deliver_alarms(self.f.orchestrator, state)
        self.assertEqual(alarm.call_count, 1)
        self.assertIn("rollback-failure", self.f.state()["pending_alarms"])
        self.operator_stop()
        with mock.patch("orchestrate.alarm", return_value=True) as alarm, mock.patch("orchestrate.report") as report:
            tick(self.f.orchestrator)
        self.assertEqual(alarm.call_count, 1)
        self.assertFalse(self.f.state()["pending_alarms"])
        self.assertEqual(report.call_count, 1)
        self.assertFalse(self.f.events("start"))

    def test_stopped_pair_retries_after_clear(self):
        from orchestrate import start_pending
        pending = self.pending_record("dry-run")
        state = {**copy.deepcopy(self.f.live_state), "pending": pending}
        self.operator_stop()
        with mock.patch("orchestrate.report"):
            started = start_pending(self.f.orchestrator, state)
        self.assertFalse(started)
        self.assertEqual(state["reports"][self.f.key]["result"]["status"], "operator_disabled")
        self.assertFalse(state["attempted"])
        self.assertFalse(ledger(self.f.orchestrator, "attempted", self.f.key).exists())
        self.f.tick(args=("--clear-disable", "--reason", "resume stopped pair"))
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "dry-run")
        self.assertTrue(self.f.events("start"))

    def test_release_detached_from_controller_timeout(self):
        release = self.f.root / "release.py"
        release.write_text('import os,sys,time\nfrom pathlib import Path\n'
                           'root = Path(__file__).parent\n'
                           'assert sys.argv[1:] == ["--release"]\n'
                           '(root / "ready.part").write_text(str(os.getpid()))\n'
                           '(root / "ready.part").rename(root / "release-ready")  # never seen empty\n'
                           'while not (root / "controller-killed").exists(): time.sleep(0.02)\n'
                           '(root / "release-done").touch()\n')
        config = {**self.f.orchestrator, "acceptance_command": [sys.executable, str(release),
                  "{trusted_rev}", "{url}", "{version}", "{caps_sha256}"]}
        code = ('import sys,json,time\nsys.path.insert(0, sys.argv[1])\n'
                'from orchestrate import acceptance_release\n'
                'acceptance_release(json.loads(sys.argv[2]))\ntime.sleep(20)\n')
        controller = subprocess.Popen([sys.executable, "-B", "-c", code, str(SOURCE), json.dumps(config)],
                                      env=self.f.env, start_new_session=True)
        ready, done = self.f.root / "release-ready", self.f.root / "release-done"
        try:
            # Hang guards only: a slow machine must not look like a dead release.
            deadline = time.monotonic() + 60
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(ready.exists())
            os.killpg(controller.pid, signal.SIGTERM)
            controller.wait(timeout=30)
            (self.f.root / "controller-killed").touch()
            while not done.exists() and time.monotonic() < deadline:
                try:
                    os.kill(int(ready.read_text()), 0)
                except ProcessLookupError:
                    break  # gone: finished with its marker, or died with the group
                time.sleep(0.02)
            self.assertTrue(done.exists(), "release died with the controller process group")
        finally:
            if controller.poll() is None:
                os.killpg(controller.pid, signal.SIGKILL)
            controller.wait(timeout=3)
            if ready.exists():
                try:
                    os.kill(int(ready.read_text()), signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_data_guard_case1_equal_counts(self):
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["data_guard"]["outcome"], "pass")
        self.assertEqual(result["data_guard"]["layout"]["before"], {"rev": 3, "entities": 0})
        self.assertEqual(result["checker_verdict"], "pass")
        self.assertEqual([(e["phase"], e["side"]) for e in self.f.events("data-read")],
                         [("before", "site"), ("before", "layout"), ("after", "site"), ("after", "layout")])
        events = self.f.events()
        reads = [i for i, e in enumerate(events) if e["kind"] == "data-read"]
        switch = next(i for i, e in enumerate(events) if e["kind"] == "switch")
        acceptance = next(i for i, e in enumerate(events) if e["kind"] == "acceptance")
        self.assertLess(reads[1], switch)
        self.assertLess(switch, reads[2])
        self.assertLess(reads[-1], acceptance)
        self.assertEqual(len(self.f.events("switch")), 1)
        self.assertFalse(self.f.events("mailbox"))

    def assert_data_guard_rejected(self, side, case):
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["rollback"], "succeeded")
        self.assertEqual(result["acceptance"], "fail")
        self.assertNotIn("checker_verdict", result)
        self.assertEqual(result["data_guard"][side]["case"], case)
        self.assertEqual(result["data_guard"]["outcome"], "reject")
        self.assertFalse(self.f.events("acceptance"))
        self.assertEqual(len(self.f.events("switch")), 2)
        self.assertIn(self.f.new_hnet, self.f.state()["failed"])
        self.assertTrue(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())
        self.assertEqual(self.f.state()["disabled"]["reason"], "data_guard_failed")
        self.assertIn('"case":' + str(case), self.f.events("alarm")[0]["text"])

    def test_data_guard_case2_site_count_change(self):
        self.f.scenario["data_after_site"] = {"nodes": {}}
        self.assert_data_guard_rejected("site", 2)

    def test_data_guard_case2_layout_only_count_change(self):
        self.f.scenario["data_after_layout"] = {"links": {"l": {}}}
        self.assert_data_guard_rejected("layout", 2)
        self.assertEqual(self.f.terminal()["data_guard"]["site"]["case"], 1)

    def test_data_guard_case3_reset(self):
        self.f.scenario["data_after_site"] = {"rev": 0}
        self.assert_data_guard_rejected("site", 3)

    def test_data_guard_case3_layout_lower_overrides_site_save(self):
        self.f.scenario["data_after_site"] = {"rev": 9}
        self.f.scenario["data_after_layout"] = {"rev": 2}
        self.assert_data_guard_rejected("layout", 3)
        self.assertEqual(self.f.terminal()["data_guard"]["site"]["case"], 4)

    def test_data_guard_case4_owner_save_keeps_release(self):
        self.f.scenario["data_after_site"] = {"rev": 9, "nodes": {}}
        self.f.scenario["data_after_layout"] = {"rev": 4, "nodes": {"n": {}}}
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["rollback"], "not_required")
        self.assertEqual(result["data_guard"]["outcome"], "owner_save")
        self.assertEqual([result["data_guard"][s]["case"] for s in ("site", "layout")], [4, 4])
        self.assertEqual(len(self.f.events("switch")), 1)
        self.assertEqual(result["checker_verdict"], "pass")
        self.assertFalse(self.f.state()["failed"])
        self.assertNotIn("disabled", self.f.state())
        receipt = json.loads(ledger(self.f.orchestrator, "attempted", self.f.key).read_text())
        self.assertEqual(receipt["data_guard"]["outcome"], "owner_save")
        self.assertIn("DATA GUARD OWNER SAVE", self.f.events("alarm")[0]["text"])
        self.assertIn('"rev":9', self.f.events("alarm")[0]["text"])
        self.assertIn('data_guard={"outcome":"owner_save"', self.f.events("ticket")[0]["text"])

    def test_data_guard_before_failure_no_ack_retryable(self):
        self.f.scenario["data_read_fail"] = "before-layout"
        entrypoint = self.f.executor_path.read_text()
        self.expire_backup_wait_after_decision()
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["status"], "acceptance_infra_unavailable")
        self.assertEqual(result["data_guard"], {"outcome": "before_read_failed", "side": "layout"})
        self.assertFalse(self.f.events("switch"))
        self.assertFalse(self.f.events("acceptance"))
        self.assertFalse(list(Path(self.f.executor["state_dir"]).glob("ack-[0-9a-f]*")))
        self.assertFalse(self.f.state()["attempted"])
        self.assertFalse(self.f.state()["failed"])
        self.assertNotIn("disabled", self.f.state())
        self.assertFalse(ledger(self.f.orchestrator, "attempted", self.f.key).exists())
        self.assertFalse(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())
        reservation = Path(self.f.executor["state_dir"]) / "attempted" / (self.f.new + ".json")
        self.assertFalse(reservation.exists())
        self.assertEqual(len(self.f.events("alarm")), 1)
        state = self.f.state()
        state["evaluated"]["at"] = 0
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.tick()
        self.assertEqual(len(self.f.events("alarm")), 1)  # one alarm per outage
        self.assertEqual(self.f.terminal()["status"], "acceptance_infra_unavailable")
        self.assertFalse(reservation.exists())
        # A successful run uses the normal ack wait, not the expiring clock.
        self.f.executor_path.write_text(entrypoint)
        self.f.scenario.pop("data_read_fail")
        state = self.f.state()
        state["evaluated"]["at"] = 0
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")
        self.assertTrue(reservation.exists())

    def test_data_guard_after_failure_rolls_back(self):
        self.f.scenario["data_read_fail"] = "after-site"
        self.f.tick("live")
        result = self.f.terminal()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["acceptance"], "fail")
        self.assertEqual(result["rollback"], "succeeded")
        self.assertEqual(result["data_guard"], {"outcome": "after_read_failed", "side": "site"})
        self.assertNotIn("checker_verdict", result)
        self.assertFalse(self.f.events("acceptance"))
        self.assertTrue(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())
        self.assertIn("disabled", self.f.state())

    def test_data_guard_after_layout_failure_rolls_back(self):
        self.f.scenario["data_read_fail"] = "after-layout"
        result = self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "failed")
        self.assertEqual(self.f.terminal()["data_guard"], {"outcome": "after_read_failed", "side": "layout"})
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")
        self.assertNotIn(hausnetz_cd_http.PRIVATE_NAME, result.stderr + result.stdout)
        self.assertNotIn(hausnetz_cd_http.PRIVATE_NAME, Path(self.f.orchestrator["alarm_file"]).read_text())

    def test_data_guard_rejection_survives_alarm_crash(self):
        import orchestrate
        self.f.orchestrator["mode"] = "live"
        self.f.scenario["data_after_site"] = {"nodes": {}}
        self.f.save()
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(self.f.live_state))
        original = orchestrate.save_state
        def save_then_crash(config, state):
            original(config, state)
            if any(key.endswith("-data-guard") for key in state.get("pending_alarms", {})):
                raise RuntimeError("crash after guard decision saved")
        with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.save_state", side_effect=save_then_crash):
            with self.assertRaisesRegex(RuntimeError, "guard decision"):
                tick(self.f.orchestrator)
        self.assertEqual(self.f.state()["pending"]["acceptance"], "fail")
        self.assertTrue(self.f.state()["pending"]["data_guard_failed"])
        # A later read would look safe, but the saved rejection is final.
        self.f.scenario.pop("data_after_site")
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "failed")
        self.assertEqual(self.f.terminal()["rollback"], "succeeded")
        self.assertTrue(ledger(self.f.orchestrator, "failed", self.f.new_hnet).exists())
        self.assertEqual(len(self.f.events("alarm")), 1)

    def test_data_guard_real_failure_not_excused_by_stop(self):
        from orchestrate import finish
        state = copy.deepcopy(self.f.live_state)
        result = {**self.pending_record(), "status": "failed", "operator_disabled": True,
                  "reason": "acceptance_failed_or_timeout", "rollback": "succeeded",
                  "data_guard_failed": True, "disable_reason": "data_guard_failed"}
        with mock.patch("orchestrate.comment"), mock.patch("orchestrate.acceptance_release"):
            finish(self.f.orchestrator, state, result)
        self.assertIn(self.f.new_hnet, state["failed"])
        self.assertIn("disabled", state)

    def test_data_guard_missing_baseline_rejects(self):
        from orchestrate import data_guard
        state = copy.deepcopy(self.f.live_state)
        pending = self.pending_record()
        pending.pop("data_guard_before")
        self.assertTrue(data_guard(self.f.orchestrator, state, pending))
        self.assertEqual(pending["acceptance"], "fail")
        self.assertTrue(pending["data_guard_failed"])

    def test_data_guard_privacy(self):
        self.f.scenario["data_after_site"] = {"nodes": {}}
        result = self.f.tick("live")
        self.assertEqual(self.f.terminal()["data_guard"]["outcome"], "reject")
        persisted = [Path(self.f.orchestrator["state_file"]), Path(self.f.orchestrator["alarm_file"]),
                     self.f.root / "events", self.f.root / "executor.log"]
        persisted.extend((Path(self.f.orchestrator["state_file"]).parent / "hausnetz-cd-ledger").rglob("*.json"))
        for path in persisted:
            self.assertNotIn(hausnetz_cd_http.PRIVATE_NAME, path.read_text(), str(path))
        self.assertNotIn(hausnetz_cd_http.PRIVATE_NAME, result.stderr + result.stdout)

    def test_data_guard_http_fail_closed(self):
        import orchestrate
        valid = {"site": {"rev": 1, "nodes": {}, "building": {"levels": {}, "zones": {}}}}
        invalid = [b'not-json', b'{"site":{}}', b'{"site":{"rev":true}}',
                   b'{"site":{"rev":1.5}}', b'{"site":{"rev":-1}}', b'{"site":{"rev":"1"}}',
                   b'{"site":{"rev":1,"rev":2}}',
                   json.dumps({"site": {**valid["site"], "nodes": None}}).encode(),
                   b'x' * (orchestrate.DATA_READ_LIMIT + 1)]
        for body in invalid:
            response = hausnetz_cd_http.Response(body)
            opener = mock.Mock()
            opener.open.return_value = response
            with self.subTest(body_size=len(body)), mock.patch("orchestrate.urllib.request.build_opener", return_value=opener):
                with self.assertRaises(orchestrate.DataReadUnavailable):
                    orchestrate.data_snapshot(self.f.orchestrator)
        for code in (201, 301, 403, 500):
            opener = mock.Mock()
            opener.open.return_value = hausnetz_cd_http.Response(json.dumps(valid).encode(), status=code)
            with self.subTest(status=code), mock.patch("orchestrate.urllib.request.build_opener", return_value=opener):
                with self.assertRaises(orchestrate.DataReadUnavailable):
                    orchestrate.data_snapshot(self.f.orchestrator)
        for url in ("file:///etc/passwd", "http://user:pass@host/", "http://host/?query", "http://host/#frag",
                    "http://host:99999/", "http://host/\nheader", "http://host/../other"):
            with self.subTest(url=url), mock.patch("orchestrate.urllib.request.build_opener") as build:
                with self.assertRaises(orchestrate.DataReadUnavailable):
                    orchestrate.data_snapshot({"acceptance_url": url})
                build.assert_not_called()
        handler = orchestrate.NoDataRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, "", {}, "http://other.invalid/"))
        for error in (orchestrate.http.client.IncompleteRead(hausnetz_cd_http.PRIVATE_NAME.encode()),
                      TimeoutError(hausnetz_cd_http.PRIVATE_NAME)):
            opener = mock.Mock()
            opener.open.side_effect = error
            with mock.patch("orchestrate.urllib.request.build_opener", return_value=opener):
                with self.assertRaises(orchestrate.DataReadUnavailable) as caught:
                    orchestrate.data_snapshot(self.f.orchestrator)
                self.assertNotIn(hausnetz_cd_http.PRIVATE_NAME, str(caught.exception))

    def test_data_guard_dry_run_makes_no_reads(self):
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "dry-run")
        self.assertFalse(self.f.events("data-read"))

    def test_backup_ready_preflight_can_fail_after_startup(self):
        self.f.scenario["acceptance_preflight_busy"] = [False, True]
        self.expire_backup_wait_after_decision()
        self.f.tick("live")
        self.assertEqual(len(self.f.events("acceptance-preflight")), 2)
        self.assertEqual(self.f.terminal()["status"], "acceptance_infra_unavailable")
        self.assertFalse(self.f.events("switch"))
        self.assertFalse(self.f.events("acceptance"))
        self.assertFalse(list(Path(self.f.executor["state_dir"]).glob("ack-[0-9a-f]*")))
        self.assertFalse((Path(self.f.executor["state_dir"]) / "attempted" / (self.f.new + ".json")).exists())

    def test_guest_url_preflight_refuses_before_attended_ack_and_retries(self):
        self.attended_setup()
        self.f.scenario["guest_url_unreachable"] = True
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "acceptance_infra_unavailable")
        self.assertIsNone(self.f.state()["pending"])
        self.assertFalse(self.f.events("start"))
        self.assertFalse(self.f.events("switch"))
        self.assertFalse(self.f.events("acceptance"))
        self.assertFalse(any("awaiting attended ack" in e["text"] for e in self.f.events("mailbox")))
        self.assertFalse(self.f.state()["failed"])
        self.assertFalse(self.f.state()["attempted"])
        state = self.f.state()
        state["evaluated"]["at"] -= 1801
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        self.f.scenario["guest_url_unreachable"] = False
        self.f.auto_ack = True
        self.f.tick()
        self.assertEqual(self.f.terminal()["status"], "succeeded")

    def test_guest_url_second_preflight_refuses_before_backup_ack_and_switch(self):
        self.f.scenario["guest_url_unreachable"] = [False, True]
        self.expire_backup_wait_after_decision()
        self.f.tick("live")
        self.assertEqual(len(self.f.events("acceptance-preflight")), 2)
        self.assertEqual(self.f.terminal()["status"], "acceptance_infra_unavailable")
        self.assertFalse(self.f.events("switch"))
        self.assertFalse(self.f.events("acceptance"))
        self.assertFalse(self.f.state()["failed"])
        self.assertFalse(list(Path(self.f.executor["state_dir"]).glob("ack-[0-9a-f]*")))
        self.assertFalse((Path(self.f.executor["state_dir"]) / "attempted" / (self.f.new + ".json")).exists())

    def test_copy_export_deadline_guards(self):
        from orchestrate import copy_export
        result = {**self.pending_record(), "backup_ack_deadline":100,
                  "export_sha256":"a"*64, "export_format":"json"}
        for phase, readings in (("before export", [99.95, 99.95]), ("before ack", [99, 99.99])):
            with self.subTest(phase=phase), mock.patch("orchestrate.time.time", side_effect=readings), \
                    mock.patch("orchestrate.remote", return_value=b'{"devices":[]}') as remote, \
                    mock.patch("orchestrate.parse_export", return_value=("json", "a"*64)):
                copied = copy_export(self.f.orchestrator, result)
            self.assertIs(copied, False)
            actions = [call.args[1] for call in remote.call_args_list]
            self.assertEqual(actions, [] if phase == "before export" else ["export"])

    def test_backup_preflight_budget_insufficient_withholds_ack(self):
        self.f.orchestrator["backup_preflight_budget"] = 100
        # The fixture's 30s backup window cannot contain the 100s preflight.
        self.expire_backup_wait_after_decision()
        self.f.tick("live")
        self.assertEqual(self.f.terminal()["status"], "acceptance_infra_unavailable")
        self.assertFalse(self.f.events("switch"))
        self.assertFalse(self.f.state()["failed"])
        self.assertFalse(list(Path(self.f.executor["state_dir"]).glob("ack-[0-9a-f]*")))
        self.assertFalse((Path(self.f.executor["state_dir"]) / "attempted" / (self.f.new + ".json")).exists())
        self.assertEqual(len(self.f.events("acceptance-preflight")), 1)  # startup only

    def test_startup_preflight_precedes_attended_alarm(self):
        self.attended_setup()
        self.f.tick("live")
        events = self.f.events()
        preflight = next(i for i, e in enumerate(events) if e["kind"] == "acceptance-preflight")
        attended = next(i for i, e in enumerate(events) if e["kind"] == "mailbox" and "awaiting attended ack" in e["text"])
        self.assertLess(preflight, attended)
        self.assertFalse(self.f.events("start"))

    def test_start_pending_checks_stop_before_remote_work(self):
        from orchestrate import start_pending
        state = {**copy.deepcopy(self.f.live_state), "pending": self.pending_record()}
        self.operator_stop()
        with mock.patch("orchestrate.remote") as remote, mock.patch("orchestrate.report"), \
                mock.patch("orchestrate.acceptance_preflight", return_value=True) as preflight:
            result = start_pending(self.f.orchestrator, state)
        self.assertFalse(result)
        self.assertEqual(remote.call_count, 0)
        preflight.assert_not_called()
        self.assertIsNone(state["pending"])

    def test_stop_before_attended_request_sends_no_ack_alarm(self):
        import orchestrate
        self.attended_setup()
        self.f.orchestrator["mode"] = "live"
        self.f.save()
        original = orchestrate.gate_g2
        def prepared(*args):
            result = original(*args)
            self.operator_stop()  # lands during preparation, before requesting ack
            return result
        with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.gate_g2", side_effect=prepared), \
                mock.patch("orchestrate.queue_alarm", wraps=orchestrate.queue_alarm) as queue, \
                mock.patch("orchestrate.acceptance_preflight", wraps=orchestrate.acceptance_preflight) as preflight:
            tick(self.f.orchestrator)
        preflight.assert_not_called()  # an existing stop must avoid VM startup too
        self.assertEqual(self.f.terminal()["status"], "operator_disabled")
        self.assertFalse(self.f.events("start"))
        self.assertFalse(any("awaiting attended ack" in e["text"] for e in self.f.events("mailbox")))
        self.assertFalse(any(call.args[4] == "awaiting attended ack" for call in queue.call_args_list))

    def test_rehearsal_stop_after_preflight_never_starts(self):
        config = {**self.f.orchestrator, "mode": "rehearse", "rehearsal": "A", "rehearsal_reason": "fixture stop"}
        with mock.patch("orchestrate.rehearsal_preflight", side_effect=lambda *_: self.operator_stop()), \
                mock.patch("orchestrate.remote") as remote, mock.patch("orchestrate.evidence", return_value=self.f.old), \
                mock.patch("orchestrate.reconcile"):
            tick(config)
        self.assertEqual(remote.call_count, 0)
        self.assertIn("operator_stop", self.f.state())
        self.assertIsNone(self.f.state()["pending"])

    def test_pending_rehearsal_stop_before_switch_and_after_switch(self):
        from orchestrate import reconcile
        for switched in (False, True):
            pending = {**self.pending_record("rehearse"), "rehearsal": "A"}
            state = {**copy.deepcopy(self.f.live_state), "pending": pending}
            self.operator_stop()
            decisions = []
            def remote(_config, action, *_args, **kwargs):
                if action == "acceptance":
                    decisions.append(kwargs["digest"])
                    return ""
                result = {**pending, "schema": "inspr.pharos.guarded-deploy-result.v1",
                          "status": "rolled_back" if switched else "rehearsal_aborted", "phase": "complete",
                          "completed_at": "fixture", "rollback": "succeeded" if switched else "not_required"}
                return json.dumps({"unit_state": "inactive", "result": result})
            with mock.patch("orchestrate.remote", side_effect=remote), mock.patch("orchestrate.report"):
                reconcile(self.f.orchestrator, state)
            self.assertEqual(decisions, ["fail"])
            self.assertTrue(state["reports"][self.f.key]["result"].get("operator_disabled"))
            self.assertEqual(state["reports"][self.f.key]["result"]["rollback"], "succeeded" if switched else "not_required")

    def test_rehearsal_executor_honors_pre_switch_stop(self):
        token, one_shot = "c" * 32, "d" * 32
        self.f.run_id = token
        directory = Path(self.f.executor["state_dir"])
        self.f.write(directory / ("rehearsal-token-" + token), one_shot)
        self.f.write(directory / ("acceptance-" + token), "fail")
        self.f.scenario["activation"] = ""
        self.f.save()
        with mock.patch.dict(os.environ, self.f.env):
            execute_transaction(self.f.executor, self.f.old, self.f.old, "rehearse", self.f.old_version,
                                self.f.manifest_sha, self.f.old, token, rehearsal="A", one_shot=one_shot)
        result = self.f.result()
        self.assertEqual(result["reason"], "operator_disabled")
        self.assertEqual(result["rollback"], "not_required")
        self.assertFalse(self.f.events("switch"))

    def test_child_block_episodes_each_alarm_once_and_reset_on_early_returns(self):
        record = Path(self.f.orchestrator["state_file"]).parent / "controller-children.json"
        for stopped in (False, True):
            self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps({
                **copy.deepcopy(self.f.live_state), "evaluated": {"main": self.f.new, "running": self.f.old, "at": time.time()}}))
            if stopped:
                self.operator_stop()
            alarm_ids = []
            for episode in range(2):
                self.f.write(record, "malformed")
                self.f.tick()
                state = self.f.state()
                self.assertFalse(state["child_blocked"]["alarmed"])
                state["child_blocked"]["since"] -= 1801
                self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
                with mock.patch("orchestrate.alarm", return_value=False):
                    tick(self.f.orchestrator)
                    tick(self.f.orchestrator)
                state = self.f.state()
                alarm_ids.append(state["child_blocked"]["alarm_id"])
                self.assertTrue(state["child_blocked"]["alarmed"])
                # Drain delivery first: the subsequent backoff/operator return
                # must persist the reset even when no other save is needed.
                from orchestrate import deliver_alarms
                with mock.patch("orchestrate.alarm", return_value=True):
                    deliver_alarms(self.f.orchestrator, state)
                record.unlink()
                with mock.patch.dict(os.environ, self.f.env), mock.patch("orchestrate.alarm", return_value=True):
                    tick(self.f.orchestrator)
                self.assertNotIn("child_blocked", self.f.state())
            self.assertNotEqual(*alarm_ids)
            if stopped:
                self.f.tick(args=("--clear-disable", "--reason", "fixture resume"))

    def test_clear_child_dead_alive_malformed_and_force(self):
        record = Path(self.f.orchestrator["state_file"]).parent / "controller-children.json"
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        try:
            self.f.write(record, json.dumps([{"pid": child.pid, "pgid": child.pid}]))
            for args in (("--clear-child", "--reason", "inspect"),
                         ("--clear-child", "--force", "--pgid", str(child.pid), "--reason", "inspect")):
                result = self.f.tick(args=args, expect_ok=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("pid=" + str(child.pid) + " pgid=" + str(child.pid), result.stderr)
                self.assertTrue(record.exists())
            for args in (("--clear-disable", "--reason", "inspect"),
                         ("--clear-failed", self.f.new_hnet, "--reason", "inspect")):
                result = self.f.tick(args=args, expect_ok=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("child still alive", result.stderr)
            self.f.write(record, "malformed")
            result = self.f.tick(args=("--clear-child", "--reason", "inspect"), expect_ok=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("record malformed", result.stderr)
            result = self.f.tick(args=("--clear-child", "--force", "--pgid", str(child.pid), "--reason", "inspect"), expect_ok=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("group alive", result.stderr)
            self.assertTrue(record.exists())
            # A malformed top-level record can still contain ownership data.
            # Force must check that group as well as the operator-supplied one.
            dead = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
            dead.wait(timeout=3)
            self.f.write(record, json.dumps({"pid": "invalid", "pgid": child.pid}))
            result = self.f.tick(args=("--clear-child", "--force", "--pgid", str(dead.pid), "--reason", "inspect"), expect_ok=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("group alive pgid=" + str(child.pid), result.stderr)
            self.assertTrue(record.exists())
        finally:
            child.terminate()
            child.wait(timeout=3)
        self.f.write(record, json.dumps([{"pid": child.pid, "pgid": child.pid}]))
        directory = Path(self.f.orchestrator["cache_dir"])
        directory.mkdir(exist_ok=True)
        with (directory / "orchestrator.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.f.tick(args=("--clear-child", "--reason", "verified dead child"))
        self.assertIn("cleared dead child record", result.stdout)
        self.assertFalse(record.exists())
        self.assertEqual(json.loads(record.with_name("child-cleared.json").read_text())["reason"], "verified dead child")
        self.f.write(record, "malformed")
        self.f.tick(args=("--clear-child", "--force", "--pgid", str(child.pid), "--reason", "verified group gone"))
        self.assertFalse(record.exists())

    def test_clear_commands_refuse_blocking_child_and_malformed_alarm_is_accurate(self):
        record = Path(self.f.orchestrator["state_file"]).parent / "controller-children.json"
        self.f.write(record, "malformed")
        for args in (("--clear-disable", "--reason", "inspect"),
                     ("--clear-failed", self.f.new_hnet, "--reason", "inspect")):
            result = self.f.tick(args=args, expect_ok=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("child record malformed", result.stderr)
        state = self.f.state()
        state["child_blocked"]["since"] -= 1801
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        with mock.patch("orchestrate.alarm", return_value=False):
            tick(self.f.orchestrator)
        self.assertEqual(next(iter(self.f.state()["pending_alarms"].values()))["label"], "CD CHILD RECORD MALFORMED")

    def test_activation_exception_never_kills_group(self):
        import common
        process = mock.Mock(pid=12345, returncode=None, stdin=None, stdout=None, stderr=None)
        process.communicate.side_effect = RuntimeError("activation fixture")
        process.poll.return_value = None
        with mock.patch("common.subprocess.Popen", return_value=process), mock.patch("common.cancel_child") as kill:
            with self.assertRaisesRegex(RuntimeError, "activation fixture"):
                common.run("switch-to-configuration", ["switch"], timeout=None)
        self.assertEqual(kill.call_count, 0)
        self.assertEqual(process.kill.call_count, 0)

    def test_cancel_child_allows_three_second_term_grace(self):
        import common
        process = mock.Mock(pid=12345)
        clock = [0.0]
        def sleep(seconds):
            clock[0] += seconds
        signals = []
        with mock.patch("common.time.monotonic", side_effect=lambda: clock[0]), \
                mock.patch("common.time.sleep", side_effect=sleep), \
                mock.patch("common.os.killpg", side_effect=lambda pgid, sig: signals.append((sig, clock[0]))):
            common.cancel_child(process)
        term = next(t for sig, t in signals if sig == signal.SIGTERM)
        kill = next(t for sig, t in signals if sig == signal.SIGKILL)
        self.assertGreaterEqual(kill - term, 3)
        self.assertLessEqual(kill - term, 3.1)

    def test_process_group_guards(self):
        import process_groups
        class IntSubclass(int):
            pass
        with mock.patch("os.killpg") as send:
            for pgid in (0, 1, -1, True, IntSubclass(2147483647), mock.MagicMock()):
                self.assertIsInstance(process_groups.kill_group(pgid, signal.SIGKILL), str)
                send.assert_not_called()
            # Persisted ownership must match the live Linux leader identity.
            with mock.patch.object(process_groups, "group_identity", return_value=222):
                self.assertIsInstance(process_groups.kill_group(2147483647, signal.SIGKILL,
                                                               identity=111), str)
                send.assert_not_called()
            self.assertIsNone(process_groups.kill_group(2147483647, 0))
            send.assert_called_once_with(2147483647, 0)

    def test_signal_before_popen_returns_is_deferred_until_registered(self):
        import common
        record = self.f.root / "spawn-children.json"
        original = common.subprocess.Popen
        spawned = []
        def popen(*args, **kwargs):
            child = original(*args, **kwargs)
            spawned.append(child)
            signal.raise_signal(signal.SIGTERM)
            return child
        code = None
        try:
            with mock.patch("common.subprocess.Popen", side_effect=popen):
                try:
                    with common.controller_children(record):
                        common.run(sys.executable, ["-c", "import time; time.sleep(60)"])
                except SystemExit as exc:
                    code = exc.code
            self.assertEqual(code, 143)
            self.assertIsNotNone(spawned[0].poll(), "a signal during spawn must not orphan the child")
            if record.exists():
                self.assertEqual(json.loads(record.read_text()), [{"pid": spawned[0].pid, "pgid": spawned[0].pid}])
        finally:
            for child in spawned:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=3)

    def test_malformed_latch_and_operator_cli_errors_are_explicit(self):
        from orchestrate import merge_disable
        state = {**copy.deepcopy(self.f.live_state), "disabled": "broken"}
        with self.assertRaisesRegex(Manual, "invalid_disable_latch"):
            merge_disable(self.f.orchestrator, state)
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        result = self.f.tick(expect_ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid safety latch", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        state = {**copy.deepcopy(self.f.live_state), "pending": self.pending_record()}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        result = self.f.tick(args=("--clear-disable", "--reason", "inspect"), expect_ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot clear disable while a run is pending", result.stderr)
        result = self.f.tick(args=("--reason", "orphan reason"), expect_ok=False)
        self.assertIn("--reason requires", result.stderr)

    def test_malformed_marker_logs_once_per_tick_despite_polling(self):
        from orchestrate import disable_marker, merge_disable
        self.f.write(disable_marker(self.f.orchestrator), "malformed")
        state = {**copy.deepcopy(self.f.live_state), "pending": self.pending_record()}
        self.f.write(Path(self.f.orchestrator["state_file"]), json.dumps(state))
        def reconcile(config, state):
            for _ in range(4):
                self.assertTrue(merge_disable(config, state))
            state["pending"] = None
        for _ in range(2):
            out = io.StringIO()
            with redirect_stdout(out), mock.patch("orchestrate.reconcile", side_effect=reconcile):
                tick(self.f.orchestrator)
            self.assertEqual(out.getvalue().count("malformed or unreadable operator disable marker"), 1)



class TestAcceptanceEvidence(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="t125-evidence-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.config = {"cache_dir": str(self.cache), "state_file": str(self.root / "state.json"),
            "acceptance_command": ["checker", "{trusted_rev}", "{url}", "{version}", "{caps_sha256}"],
            "acceptance_url": "http://fixture.invalid"}
        self.pending = {"run_id": "a" * 32, "trusted_hausnetz_rev": "b" * 40,
                        "expected_version": "261128180000.0.0", "manifest_sha256": "c" * 64}

    def accept(self, output, code=0, pending=None):
        from orchestrate import acceptance
        with mock.patch("orchestrate.run", return_value=(output, code)):
            return acceptance(self.config, self.pending if pending is None else pending)

    def test_verdict_invariant_under_evidence_failures(self):
        for output, code, expected in (
            ('{"schema":"hausnetz.acceptance.v1","ok":true}', 0, "pass"),
            ('{"schema":"hausnetz.acceptance.v1","ok":false}', 1, "fail"),
            ('{"schema":"hausnetz-cd.acceptance-adapter.v1","ok":false,"infra":"unavailable"}', 75, "infra_unavailable"),
            ("garbage", 0, "fail"),
        ):
            baseline = self.accept(output, code, self.pending.copy())
            self.assertEqual(baseline, expected)
            for failure in (PermissionError(), TypeError(), RuntimeError()):
                with self.subTest(expected=expected, failure=type(failure).__name__):
                    pending = self.pending.copy()
                    with mock.patch("orchestrate.write_acceptance_evidence", side_effect=failure):
                        try:
                            verdict = self.accept(output, code, pending)
                        except Exception:
                            self.fail("evidence failure escaped the acceptance decision")
                    self.assertEqual(verdict, baseline, "evidence failure changed the verdict")
                    self.assertIn("evidence_not_stored", pending)
                    self.assertTrue(pending["acceptance_evidence"].startswith("not_stored: "))
                    record = json.loads(ledger(self.config, "acceptance-evidence", pending["run_id"]).read_text())
                    self.assertEqual(record["evidence_not_stored"], pending["evidence_not_stored"])

    def test_verdict_by_schema_version(self):
        def result(version, **fields):
            return json.dumps({"schema": "hausnetz.acceptance.v" + version, **fields})
        for output, code, expected in (
            (result("1", ok=True), 0, "pass"),
            (result("1", ok=True), 1, "fail"),
            (result("2", ok=True, outcome="pass"), 0, "pass"),
            (result("2", ok=True, outcome="pass"), 1, "fail"),
            (result("2", ok=True), 0, "fail"),
            (result("2", ok=True, outcome="passed"), 0, "fail"),
            (result("2", ok=False, outcome="pass"), 0, "fail"),
            (result("3", ok=True, outcome="pass"), 0, "fail"),
            # Only the adapter's own infrastructure result is retryable.
            (result("2", ok=False, outcome="not-reached"), 69, "fail"),
            (result("2", ok=False, outcome="not-reached"), 75, "fail"),
        ):
            with self.subTest(output=output, code=code):
                self.assertEqual(self.accept(output, code, self.pending.copy()), expected)

    def test_evidence_sanitisation(self):
        from orchestrate import write_acceptance_evidence
        value = {"schema": "hausnetz.acceptance.v1", "ok": False, "views": {"plan": {
            "reason": "settle:timeout", "url": "https://fixture.invalid/path?q=private#fragment",
            "message": "request https://user:credential@fixture.invalid/path?q=private#fragment failed",
            "relative": "/api/site?private#fragment", "protocolRelative": "//user:credential@fixture.invalid/?private#fragment",
            "long": "x" * 1000, "errors": list(range(70)),
            "nested": [{key: "private" for key in ("Cookie", "AUTHORIZATION", "access_token", "client-secret",
                        "password", "Set-Cookie", "requestHeaders", "header", "headers")}],
            "csp": [{"directive": "img-src"}], "consoleErrors": 2}}}
        path = write_acceptance_evidence(self.config, self.pending, json.dumps(value))
        stored = json.loads(Path(path).read_text())
        view = stored["views"]["plan"]
        self.assertEqual(view["url"], "https://fixture.invalid/path")
        self.assertEqual(view["message"], "request https://fixture.invalid/path failed")
        self.assertEqual(view["relative"], "/api/site")
        self.assertEqual(view["protocolRelative"], "//fixture.invalid/")
        self.assertEqual(view["nested"], [{}])
        self.assertEqual(view["long"], "x" * 500)
        self.assertEqual(view["errors"], list(range(50)))
        self.assertEqual(view["reason"], "settle:timeout")
        self.assertEqual(view["csp"], [{"directive": "img-src"}])
        self.assertNotIn("private", Path(path).read_text())
        self.assertNotIn("credential", Path(path).read_text())

    def test_evidence_unparsable_envelope(self):
        for raw in ('garbage\N{SNOWMAN}', '{"ok":NaN}', '{"ok":true,"ok":false}'):
            with self.subTest(raw=raw):
                self.assertEqual(self.accept(raw), "fail")
                stored = json.loads(Path(self.pending["acceptance_evidence"]).read_text())
                self.assertEqual(stored, {"unparsable": True, "bytes": len(raw.encode()),
                    "sha256": hashlib.sha256(raw.encode()).hexdigest()})

    def test_evidence_prunes_newest_n_only(self):
        from orchestrate import ACCEPTANCE_EVIDENCE_KEEP, write_acceptance_evidence
        directory = self.cache / "acceptance-evidence"
        directory.mkdir()
        for index in range(ACCEPTANCE_EVIDENCE_KEEP + 4):
            path = directory / (f"{index:032x}" + ".json")
            path.write_text("{}")
            os.utime(path, (1000 + index, 1000 + index))
        unrelated = directory / "operator-note.json"
        unrelated.write_text("keep")
        outside = self.root / "outside.json"
        outside.write_text("keep")
        link = directory / ("f" * 32 + ".json")
        link.symlink_to(outside)
        write_acceptance_evidence(self.config, self.pending, '{"ok":true}')
        expected = {f"{i:032x}.json" for i in range(5, ACCEPTANCE_EVIDENCE_KEEP + 4)} | {"a" * 32 + ".json"}
        actual = {p.name for p in directory.iterdir() if re.fullmatch(r"[0-9a-f]{32}\.json", p.name) and not p.is_symlink()}
        self.assertEqual(actual, expected, "pruning must retain exactly the newest N run files")
        self.assertEqual(unrelated.read_text(), "keep")
        self.assertTrue(link.is_symlink())
        self.assertEqual(outside.read_text(), "keep")

    def test_evidence_atomic_private_write(self):
        from orchestrate import write_acceptance_evidence
        replace = os.replace
        observed = []
        def inspect_replace(source, destination, **kwargs):
            directory = self.cache / "acceptance-evidence"
            temporary = directory / source
            self.assertEqual(temporary.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(temporary.read_text()), {"ok": True})
            self.assertFalse((directory / destination).exists())
            self.assertEqual(kwargs["src_dir_fd"], kwargs["dst_dir_fd"])
            observed.append(source)
            replace(source, destination, **kwargs)
        with mock.patch("orchestrate.os.replace", side_effect=inspect_replace):
            path = write_acceptance_evidence(self.config, self.pending, '{"ok":true}')
        self.assertTrue(observed)
        self.assertEqual(Path(path).stat().st_mode & 0o777, 0o600)
        self.assertEqual(Path(path).parent.stat().st_mode & 0o777, 0o700)
        self.assertFalse(list(Path(path).parent.glob(".evidence-*")))

    def test_evidence_refuses_symlink_file_and_invalid_run_id(self):
        directory = self.cache / "acceptance-evidence"
        directory.mkdir()
        outside = self.root / "outside.json"
        outside.write_text("untouched")
        (directory / (self.pending["run_id"] + ".json")).symlink_to(outside)
        self.assertEqual(self.accept('{"schema":"hausnetz.acceptance.v1","ok":true}'), "pass")
        self.assertEqual(self.pending["evidence_not_stored"], "unsafe_path")
        self.assertEqual(outside.read_text(), "untouched")
        from orchestrate import write_acceptance_evidence
        for run_id in ("../outside", "A" * 32, "b" * 33):
            with self.subTest(run_id=run_id), self.assertRaises(Manual):
                write_acceptance_evidence(self.config, {**self.pending, "run_id": run_id}, "{}")

    def test_evidence_unwritable_cache(self):
        self.cache.chmod(0o500)
        self.addCleanup(self.cache.chmod, 0o700)
        self.assertEqual(self.accept('{"schema":"hausnetz.acceptance.v1","ok":true}'), "pass")
        self.assertEqual(self.pending.get("evidence_not_stored"), "permission_denied")
        self.assertFalse((self.cache / "acceptance-evidence").exists())

    def test_evidence_serialisation_error(self):
        with mock.patch("orchestrate.sanitise_acceptance_evidence", return_value=object()):
            self.assertEqual(self.accept('{"schema":"hausnetz.acceptance.v1","ok":true}'), "pass")
        self.assertEqual(self.pending.get("evidence_not_stored"), "serialization_failed")
        record = json.loads(ledger(self.config, "acceptance-evidence", self.pending["run_id"]).read_text())
        self.assertEqual(record["evidence_not_stored"], "serialization_failed")

    def test_evidence_rename_failure_keeps_previous_file(self):
        from orchestrate import write_acceptance_evidence
        path = Path(write_acceptance_evidence(self.config, self.pending, '{"ok":false}'))
        replace = os.replace
        def fail_evidence_replace(source, destination, **kwargs):
            if "src_dir_fd" in kwargs:
                raise OSError("deliberate disk failure")
            return replace(source, destination, **kwargs)
        with mock.patch("orchestrate.os.replace", side_effect=fail_evidence_replace):
            self.assertEqual(self.accept('{"schema":"hausnetz.acceptance.v1","ok":true}'), "pass")
        self.assertEqual(self.pending.get("evidence_not_stored"), "io_error")
        self.assertEqual(json.loads(path.read_text()), {"ok": False})
        self.assertFalse(list(path.parent.glob(".evidence-*")))

    def test_evidence_ledger_failure_preserves_path_and_verdict(self):
        with mock.patch("orchestrate.atomic_json", side_effect=OSError()):
            self.assertEqual(self.accept('{"schema":"hausnetz.acceptance.v1","ok":true}'), "pass")
        self.assertEqual(self.pending.get("evidence_not_stored"), "ledger_unavailable")
        self.assertTrue(Path(self.pending["acceptance_evidence"]).is_file())


class TestAlertSender(unittest.TestCase):
    def setUp(self):
        import types
        path = SOURCE / "hausnetz-cd-alert.py"
        if not path.exists():
            path = REPO / "hosts/csb1/hausnetz-cd-alert.py"
        self.sender = types.ModuleType("cd_alert")
        exec(compile(path.read_text(), str(path), "exec"), self.sender.__dict__)
        self.temporary = tempfile.TemporaryDirectory(prefix="t125-csb1-alert-")
        self.addCleanup(self.temporary.cleanup)
        self.credential = Path(self.temporary.name) / "notification-fixture"
        self.credential.write_text('WATCHTOWER_NOTIFICATION_URL="telegram://123:fixture_token@telegram?chats=-123,456"\n')

    def test_sender_uses_existing_target_in_process_and_stdin_only(self):
        from urllib.parse import parse_qs
        with mock.patch.object(self.sender.urllib.request, "build_opener") as build:
            build.return_value.open.return_value.__enter__.return_value.status = 200
            self.assertTrue(self.sender.send("ROLLBACK FAILED rev=fixture", str(self.credential)))
            self.assertEqual(build.return_value.open.call_count, 2)
            for call in build.return_value.open.call_args_list:
                request = call.args[0]
                self.assertTrue(request.full_url.startswith("https://api.telegram.org/bot"))
                self.assertEqual(parse_qs(request.data.decode())["text"], ["ROLLBACK FAILED rev=fixture"])
            self.assertEqual(build.call_args.args[0].proxies, {})
            redirect = build.call_args.args[1]
            self.assertIsNone(redirect.redirect_request(None, None, 302, "", {}, "https://other.invalid"))
        with mock.patch.object(sys, "argv", ["sender"]), mock.patch.object(sys, "stdin") as stdin:
            stdin.read.return_value = "alarm"
            self.sender.NOTIFICATION_ENV = str(self.credential)
            with mock.patch.object(self.sender, "send", return_value=True) as send:
                self.assertEqual(self.sender.main(), 0)
                stdin.read.assert_called_once_with(2049)
                send.assert_called_once_with("alarm", str(self.credential))

    def test_sender_rejects_bad_inputs_without_logging_credentials(self):
        import contextlib
        import io
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr), \
                mock.patch.object(self.sender.urllib.request, "build_opener") as build:
            for message in ("", "x" * 2049, "bad\rline"):
                self.assertFalse(self.sender.send(message, str(self.credential)))
            build.assert_not_called()
            for target in ("https://other.invalid", "telegram://bad@telegram?chats=123",
                           "telegram://123:fixture_token@other.invalid?chats=123",
                           "telegram://123:fixture_token@telegram?chats=not-a-chat"):
                self.credential.write_text("WATCHTOWER_NOTIFICATION_URL=" + target + "\n")
                self.assertFalse(self.sender.send("alarm", str(self.credential)))
            build.assert_not_called()
            self.credential.write_text("WATCHTOWER_NOTIFICATION_URL=telegram://123:fixture_token@telegram?chats=123\n")
            build.return_value.open.side_effect = OSError("synthetic sensitive diagnostic")
            self.assertFalse(self.sender.send("alarm", str(self.credential)))
            self.sender.NOTIFICATION_ENV = "@NOTIFICATION_ENV@"
            with mock.patch.object(sys, "argv", ["sender"]):
                self.assertEqual(self.sender.main(), 1)
        self.assertEqual(stdout.getvalue() + stderr.getvalue(), "")

    def test_sender_module_reuses_existing_secret_without_defining_one(self):
        source = (REPO / "hosts/csb1/hausnetz-cd-alert.nix").read_text()
        self.assertIn("config.age.secrets.csb1-watchtower-env.path", source)
        self.assertNotIn("age.secrets.csb1-watchtower-env =", source)
        self.assertIn("./hausnetz-cd-alert.nix", (REPO / "hosts/csb1/configuration.nix").read_text())


# These targets assert short deadlines or process-handshake windows. Run all
# mutants targeting them sequentially after the pool so CPU contention cannot
# turn an unrelated timing assertion into a false kill.
TIMING_WINDOW_TARGETS = frozenset({
    "test_once_requires_both_flags_and_refuses_live_pending",
    "test_acceptance_orphan_pipe_timeout_rolls_back",
    "test_timeout_pipe_from_escaped_descendant_is_bounded",
    "test_controller_term_and_int_kill_descendant_group",
    "test_release_detached_from_controller_timeout",
})

# CI runners are budgeted at 2.5x local wall time. The longest measured mutant
# took ~28s locally; 120s leaves room for ~70s in CI while bounding every child.
MUTANT_TIMEOUT_SECONDS = 120
TRANSACTION_SHARDS = 4


def check_mutant(case):
    started = time.monotonic()
    label, file, edits, test = case
    with tempfile.TemporaryDirectory(prefix="t125-mutant-", dir="/tmp") as temporary:
        source = Path(temporary)
        for path in SOURCE.glob("*"):
            if path.suffix in {".py", ".sh"}:
                shutil.copyfile(path, source / path.name)
        for path in (REPO / "tests/fixtures/hausnetz-cd-command.py", REPO / "hosts/csb1/hausnetz-cd-alert.py"):
            shutil.copyfile(path, source / path.name)
        text = (source / file).read_text()
        for before, after in edits:
            if text.count(before) != 1:
                raise AssertionError("Mutant no longer matches exactly once: " + label)
            text = text.replace(before, after, 1)
        (source / file).write_text(text)
        target = test if "." in test else "TestCD." + test
        result = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), target],
                                env=dict(os.environ, HAUSNETZ_CD_SOURCE=source.name),
                                capture_output=True, text=True, timeout=MUTANT_TIMEOUT_SECONDS, check=False)
        if result.returncode == 0:
            raise AssertionError("SURVIVED guard-removal mutant: " + label)
        # Do not count a syntax/import/fixture setup failure as a killed
        # mutant. The selected behavior assertion itself must fail.
        if "FAIL: " not in result.stderr:
            raise AssertionError("Invalid mutant run: " + label + "\n" + result.stderr)
        elapsed = time.monotonic() - started
        timed_label = f"{label} ({elapsed:.3f}s)"
        if label.startswith(("OPS752", "OPS753", "OPS770")):
            assertion = next(line for line in result.stderr.splitlines() if line.startswith("AssertionError:"))
            return timed_label + " — " + assertion
        return timed_label


def mutants(only=None, start_after=None):
    # Run the same behavioral assertions against real source copies. A zero
    # exit means a guard-removal survived and this entire test must fail.
    cases = [
        ("OPS748 malformed attempt treated as absent", "orchestrate.py",
         [('        return True\n    return any("nixcfg_rev"', '        return False\n    return any("nixcfg_rev"')],
         "test_malformed_attempt_blocks_cached_tick"),
        ("OPS748 malformed attempt raises", "orchestrate.py",
         [('        return True\n    return any("nixcfg_rev"',
           '        raise Manual("invalid_attempt_entry")\n    return any("nixcfg_rev"')],
         "test_malformed_attempt_blocks_cached_tick"),
        ("OPS748 malformed attempt pruned before good entries", "orchestrate.py",
         [('return float("inf")', 'return float("-inf")')],
         "test_attempt_pruning_keeps_malformed_entry_and_newest_good_entries"),
        ("OPS748 attempt disagreement uses weaker entry", "orchestrate.py",
         [('return any("nixcfg_rev" not in entry or entry["nixcfg_rev"] == main for entry in entries)',
           'return all("nixcfg_rev" not in entry or entry["nixcfg_rev"] == main for entry in entries)')],
         "test_attempt_history_disagreement_uses_stricter_entry"),
        ("OPS748 refused main check removed", "orchestrate.py",
         [('attempted_at_main(config, state, key, new)', 'False')],
         "test_stop_after_start_same_main_refused_new_main_retries"),
        ("OPS748 refused main compared with hausnetz", "orchestrate.py",
         [('attempted_at_main(config, state, key, new)', 'attempted_at_main(config, state, key, expected)')],
         "test_stop_after_start_same_main_refused_new_main_retries"),
        ("OPS748 refusal blocks later mains", "orchestrate.py",
         [('entry["nixcfg_rev"] == main', 'True')],
         "test_stop_after_start_same_main_refused_new_main_retries"),
        ("OPS748 ack timeout blocks later mains", "orchestrate.py",
         [('scope = {"nixcfg_rev": result["nixcfg_rev"]} if main_scoped_refusal else {}',
           'scope = {"nixcfg_rev": result["nixcfg_rev"]} if stopped_revision_refusal else {}')],
         "test_attended_ack_timeout_pauses_same_main_later_main_needs_fresh_ack"),
        ("OPS776 G1 ledger written again", "orchestrate.py",
         [('retryable_stop = stop_caused or stopped_revision_refusal or g1_pause',
           'retryable_stop = stop_caused or stopped_revision_refusal')],
         "test_g1_refusals_retryable_table"),
        ("OPS776 G1 alarm dedup removed", "orchestrate.py",
         [('        if alarm_seen:', '        if False:')],
         "test_g1_refusals_retryable_table"),
        ("OPS776 G1 running key dropped", "orchestrate.py",
         [('[running, expected, result["reason"]]', '[expected, result["reason"]]')],
         "test_g1_alarm_key_parts_table"),
        ("OPS776 G1 expected pin key dropped", "orchestrate.py",
         [('[running, expected, result["reason"]]', '[running, result["reason"]]')],
         "test_g1_alarm_key_parts_table"),
        ("OPS776 G1 reason key dropped", "orchestrate.py",
         [('[running, expected, result["reason"]]', '[running, expected]')],
         "test_g1_alarm_key_parts_table"),
        ("OPS776 G1 marker pruning removed", "orchestrate.py",
         [('else item[1]))[-200:]', 'else item[1]))[:]')],
         "test_g1_markers_prune_oldest_keys"),
        ("OPS776 G1 queue receipt fallback removed", "orchestrate.py",
         [('or alarm_key in state.get("pending_alarms", {})\n                      or ledger(config, "alarms", alarm_key).exists()',
           'or False')], "test_g1_markers_prune_oldest_keys"),
        ("OPS776 G1 reminder removed", "orchestrate.py",
         [('and time.time() - episode["last_reminder_at"] >= 24 * 60 * 60', 'and False')],
         "test_g1_reminders_repeat_only_after_24h_table"),
        ("OPS776 G1 reminder unbounded", "orchestrate.py",
         [('and time.time() - episode["last_reminder_at"] >= 24 * 60 * 60', 'and True')],
         "test_g1_reminders_repeat_only_after_24h_table"),
        ("OPS776 G1 main back in key", "orchestrate.py",
         [('[running, expected, result["reason"]]', '[running, expected, main, result["reason"]]')],
         "test_g1_alarm_key_parts_table"),
        ("OPS776 G1 dry run sends", "orchestrate.py",
         [('return (config["mode"] == "live" and result["mode"] == "live"', 'return (True')],
         "test_g1_dry_run_refusal_output_only_table"),
        ("OPS776 G1 dry run recovery save removed", "orchestrate.py",
         [('            save_state(config, state)  # Preserve preflight recovery and cache, without notifications.',
           '            pass  # Lost preflight recovery and cache.')],
         "test_g1_dry_run_refusal_saves_recovery_and_cache"),
        ("OPS776 G1 mode cache invalidation removed", "orchestrate.py",
         [('and evaluated.get("mode", config["mode"]) == config["mode"]', 'and True')],
         "test_g1_dry_run_refusal_output_only_table"),
        ("OPS776 G1 operator stop notification guard removed", "orchestrate.py",
         [('and not config.get("manual_dry_run") and "operator_stop" not in state',
           'and not config.get("manual_dry_run")')],
         "test_g1_queued_notifications_suppressed_table"),
        ("OPS776 G1 latch notification guard removed", "orchestrate.py",
         [('and "disabled" not in state and read_disable(config) is None)',
           'and read_disable(config) is None)')],
         "test_g1_queued_notifications_suppressed_table"),
        ("OPS776 G1 off switch notification guard removed", "orchestrate.py",
         [('and "disabled" not in state and read_disable(config) is None)',
           'and "disabled" not in state)')],
         "test_g1_queued_notifications_suppressed_table"),
        ("OPS776 G1 reminder cache bypass removed", "orchestrate.py",
         [('and time.time() - evaluated.get("g1_last_reminder_at", time.time()) < 24 * 60 * 60',
           'and True')], "test_g1_reminders_repeat_only_after_24h_table"),
        ("OPS773 group range guard removed", "process_groups.py",
         [('elif pgid <= 1:', 'elif False:')], "test_process_group_guards"),
        ("OPS773 exact int guard removed", "process_groups.py",
         [('if type(pgid) is not int:\n        reason = "invalid_group_type"',
           'if False:\n        reason = "invalid_group_type"')], "test_process_group_guards"),
        ("OPS773 file identity guard removed", "process_groups.py",
         [('elif identity is not None and (', 'elif False and (')], "test_process_group_guards"),
        ("OPS770 evidence not written", "orchestrate.py",
         [('        record_acceptance_evidence(config, pending, output)', '        pass')],
         "test_acceptance_evidence_red_transaction"),
        ("OPS770 evidence failure changes verdict", "orchestrate.py",
         [('    except Exception as exc:\n        # Closed reasons only:',
           '    except Exception as exc:\n        raise\n        # Closed reasons only:')],
         "TestAcceptanceEvidence.test_verdict_invariant_under_evidence_failures"),
        ("OPS770 sanitisation removed", "orchestrate.py",
         [('json.dumps(sanitise_acceptance_evidence(value), allow_nan=False, sort_keys=True)',
           'json.dumps(value, allow_nan=False, sort_keys=True)')],
         "TestAcceptanceEvidence.test_evidence_sanitisation"),
        ("OPS770 pruning removed", "orchestrate.py",
         [('sorted(entries, reverse=True)[ACCEPTANCE_EVIDENCE_KEEP:]', 'sorted(entries, reverse=True)[len(entries):]')],
         "TestAcceptanceEvidence.test_evidence_prunes_newest_n_only"),
        ("G1 extra file", "common.py", [('require(len(parts) == 2 and parts[0] == "M" and parts[1] in allowed,', 'require(True,')], "test_g1_extra_file"),
        ("G1 executable mode change", "common.py", [('require(tree_mode(repo, old, parts[1]) == tree_mode(repo, new, parts[1]),', 'require(True,')], "test_g1_mode_change_rejected"),
        ("G1 flake lines", "common.py", [('require(mask_flake(blob(repo, old, "flake.nix"), a)', 'require(True or mask_flake(blob(repo, old, "flake.nix"), a)')], "test_g1_same_file_extra_line"),
        ("G1 lock leaves", "common.py", [("require(mask_lock(a_text) == mask_lock(b_text)", "require(True or mask_lock(a_text) == mask_lock(b_text)")], "test_g1_lock_other_node"),
        ("G1 doc/test lines", "common.py", [('require(mask_doc(blob(repo, old, path), a)', 'require(True or mask_doc(blob(repo, old, path), a)'), ('require(mask_test(blob(repo, old, path), a, a_lock)', 'require(True or mask_test(blob(repo, old, path), a, a_lock)')], "test_g1_docs_and_tests_not_whole_file_allowlisted"),
        ("G1 running baseline", "common.py", [('revision(old)\n    revision(new)', 'old = git(repo, "rev-parse", new + "^").strip()\n    revision(new)')], "test_g1_compares_running_not_merge_parent"),
        ("unchanged pin is silent", "orchestrate.py", [('if expected == running:', 'if False:')], "test_unchanged_running_pin_is_silent"),
        ("bounded state summaries", "orchestrate.py", [('state["failed"][-200:]', 'state["failed"][:]'), ('key=order)[-200:]', 'key=order)[:]')], "test_state_lists_keep_newest_200_across_reload"),
        ("G2 exit status", "common.py", [('if returncode != 0:', 'if False:'), ('returncode == 0 and value["persisted_ok"] is True', 'True and value["persisted_ok"] is True')], "test_prepare_nonzero_is_manual"),
        ("G2 manifest changed", "common.py", [('value["manifest_changed"] is False and not value["problems"]', 'True and not value["problems"]')], "test_prepare_manifest_changed_is_manual"),
        ("G2 persisted data", "common.py", [('returncode == 0 and value["persisted_ok"] is True', 'returncode == 0 and True')], "test_prepare_persisted_false_is_manual"),
        ("G2 narHash", "common.py", [('value["narHash"] == nar_hash', 'True')], "test_prepare_narhash_mismatch_is_manual"),
        ("G2 expected revision", "common.py", [('value["rev"] == expected and value["narHash"]', 'True and value["narHash"]')], "test_prepare_rev_mismatch_is_manual"),
        ("G2 manifest byte identity", "common.py", [('value["manifest_changed"] is False', 'True'), ('value["manifest_sha256"] == value["running_manifest_sha256"]', 'True')], "test_g2_manifest_must_be_byte_identical"),
        ("G2 problems", "common.py", [('not value["problems"]', 'True')], "test_g2_manifest_missing"),
        ("G2 schema", "common.py", [('isinstance(value, dict) and set(value) == fields', 'isinstance(value, dict)')], "test_prepare_unknown_field_is_manual"),
        ("G2 missing checker revision", "common.py", [('"changed_paths_total", "checker_rev", "problems"}', '"changed_paths_total", "problems"}'), ('value["checker_rev"] == running', 'True')], "test_prepare_missing_checker_rev_is_manual"),
        ("G2 no diff taken", "common.py", [('value["changed_paths_total"] == 0', 'value["changed_paths_total"] in {-1, 0}')], "test_prepare_no_diff_is_manual"),
        ("G2 changed path count", "common.py", [('value["changed_paths_total"] == 0', 'value["changed_paths_total"] in {0, 1}')], "test_prepare_changed_paths_total_is_manual"),
        ("G2 checker revision binding", "common.py", [('value["checker_rev"] == running', 'True')], "test_prepare_checker_rev_mismatch_is_manual"),
        ("G2 changed paths retained", "orchestrate.py", [('result["changed_paths"] = exc.changed_paths', 'result["changed_paths"] = []')], "test_prepare_unsafe_diagnostics_are_retained"),
        ("G2 calendar version", "common.py", [('    coordinate(value["version"])', '    pass')], "test_prepare_schema_and_coordinates_fail_closed"),
        ("G2 digest format", "common.py", [('    digest(value["manifest_sha256"])', '    pass'), ('    digest(value["running_manifest_sha256"])', '    pass')], "test_prepare_schema_and_coordinates_fail_closed"),
        ("G2 full-history clone", "common.py", [('git(path, "fetch", "--quiet", "--unshallow", "origin")', 'pass')], "test_full_history_clone_is_maintained"),
        ("G4 nix directory", "common.py", [('def gate_g4(repo, old, new):\n', 'def gate_g4(repo, old, new):\n    return\n')], "test_g4_nix_directory_change_is_manual"),
        ("OPS806 G4 reason word", "common.py", [('require(code != 1, "G4_nix_changed")', 'pass')], "test_g4_nix_directory_change_is_manual"),
        ("OPS806 G4 git error passes", "common.py", [('require(code == 0, "command_failed")', 'pass')], "test_g4_flake_and_lock_changes_are_manual"),
        ("OPS806 G1 pause fetch", "orchestrate.py", [('if result.get("g1_retryable"):\n                # An acceptance', 'if False:\n                # An acceptance')], "test_g1_pause_fetches_checker_and_target"),
        ("OPS806 stop after the deadline", "orchestrate.py", [('if pending.get("phase") == "awaiting_ack" and merge_disable(config, state):', 'if False:')], "test_stop_past_deadline_while_awaiting_ack_is_no_unknown"),
        ("G4 flake.nix", "common.py", [('"--", "nix/", "flake.nix", "flake.lock"], return_status=True)', '"--", "nix/", "flake.lock"], return_status=True)')], "test_g4_flake_and_lock_changes_are_manual"),
        ("G4 flake.lock", "common.py", [('"--", "nix/", "flake.nix", "flake.lock"], return_status=True)', '"--", "nix/", "flake.nix"], return_status=True)')], "test_g4_flake_and_lock_changes_are_manual"),
        ("OPS806 G4 git error reads as a nix change", "orchestrate.py", [('if result.get("reason") == "G4_nix_changed"', 'if True')], "test_g4_git_error_reads_differently_in_the_ticket"),
        ("G3 unit allowlist", "common.py", [('all(unit in allowed[action] for unit in units)', 'True')], "test_g3_extra_unit_on_stderr"),
        ("G3 closure allowlist", "common.py", [('name in {"hausnetz", "etc", "etc-json", "etc-pharos-deployment-evidence.json",\n                         "pharos-deployment-evidence"}', 'True')], "test_g3_extra_closure"),
        ("shared deploy lock", "execute.py", [('fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)', 'pass')], "test_lock_busy_is_skip_and_can_retry"),
        ("pair idempotency", "orchestrate.py", [('attempted_at_main(config, state, key, new)', 'False')], "test_attempted_pair_not_nixcfg_revision"),
        ("failed target tombstone", "orchestrate.py", [('or ledger(config, "failed", expected).exists()', 'or False'), ('attempted_at_main(config, state, key, new)', 'False')], "test_failed_target_survives_bounded_history"),
        ("executor idempotency", "execute.py", [('\n    if mode != "rehearse" and not trial and attempt.exists():', '\n    if False:'), ('\n        if mode != "rehearse" and not trial and attempt.exists():', '\n        if False:')], "test_idempotency_success_and_executor_duplicate"),
        ("crashed executor detection", "orchestrate.py", [('if response["unit_state"] not in {"active", "activating", "deactivating"}:', 'if False:')], "test_crashed_running_unit_is_failed_once_dry_run"),
        ("run-scoped status identity", "orchestrate.py", [('            and result.get("run_id") == pending["run_id"]', '            and True'), ('isinstance(result, dict) and result.get("run_id") == pending["run_id"]', 'isinstance(result, dict)')], "test_stale_skipped_status_is_ignored"),
        ("result identity run ID", "orchestrate.py", [('            and result.get("run_id") == pending["run_id"]', '            and True')], "test_result_identity_requires_run_id"),
        ("SSH retry grace", "orchestrate.py", [('retry = fixture_limit(config, "ssh_retry_timeout", SSH_RETRY_TIMEOUT)', 'retry = 0')], "test_short_ssh_drop_does_not_alarm"),
        ("executor observation budget", "common.py", [('POLL_BUDGET = EXECUTOR_BUDGET + SSH_RETRY_TIMEOUT + 120', 'POLL_BUDGET = 720')], "test_poll_and_runtime_budgets"),
        ("transient memory limit", "orchestrate.py", [('\n      --property=MemoryHigh=1G --property=MemoryMax=1500M', '\n      --property=MemoryHigh=1G --property=MemoryMax=4G')], "test_dry_run_success_and_limits"),
        ("dry-run isolation", "execute.py", [('if mode == "dry-run":\n                result["status"]', 'if False:\n                result["status"]')], "test_dry_run_success_and_limits"),
        ("binary store-path proof", "execute.py", [('require(executable == proof["exe"],', 'require(True,')], "test_exe_mismatch_rolls_back"),
        ("metadata version proof", "execute.py", [('isinstance(value, dict) and value.get("version") == proof["version"]', 'True')], "test_meta_version_mismatch_rolls_back"),
        ("bare HTTP 200 rejected", "execute.py", [('isinstance(value, dict) and value.get("version") == proof["version"]', 'True'), ('value.get("capabilities_sha256") == proof["manifest_sha256"]', 'True')], "test_bare_200_is_not_revision_health"),
        ("G2 usage exit status", "common.py", [('if returncode != 0:', 'if False:'), ('returncode == 0 and value["persisted_ok"] is True', 'returncode in {0, 2} and value["persisted_ok"] is True')], "test_prepare_usage_exit_is_manual"),
        ("G2 unexpected exit status", "common.py", [('if returncode != 0:', 'if False:'), ('returncode == 0 and value["persisted_ok"] is True', 'True and value["persisted_ok"] is True')], "test_prepare_other_exit_is_manual"),
        ("G2 problems retained", "orchestrate.py", [('result["problems"] = exc.problems', 'result["problems"] = []')], "test_prepare_nonzero_records_problems"),
        ("metadata manifest digest proof", "execute.py", [('value.get("capabilities_sha256") == proof["manifest_sha256"]', 'True')], "test_meta_manifest_mismatch_rolls_back"),
        ("metadata manifest missing", "execute.py", [('value.get("capabilities_sha256") == proof["manifest_sha256"]', 'True')], "test_meta_manifest_missing_rolls_back"),
        ("readiness version proof", "execute.py", [('ready.get("version") == proof["version"]', 'True')], "test_readyz_version_mismatch_rolls_back"),
        ("readiness checks proof", "execute.py", [('isinstance(checks, dict) and set(checks) == {"instance", "engine", "site", "ui"}\n                    and all(value is True for value in checks.values())', 'True')], "test_readyz_check_false_rolls_back"),
        ("three-check readiness rejected", "execute.py", [('set(checks) == {"instance", "engine", "site", "ui"}', '{"engine", "site", "ui"}.issubset(checks)')], "test_three_check_readyz_rolls_back"),
        ("capabilities body hash proof", "execute.py", [('hashlib.sha256(capabilities).hexdigest() == proof["manifest_sha256"]', 'True')], "test_capabilities_body_mismatch_rolls_back"),
        ("rollback capabilities body proof", "execute.py", [('hashlib.sha256(capabilities).hexdigest() == proof["manifest_sha256"]', 'True')], "test_rollback_capabilities_body_must_match_old_proof"),
        ("readyz HTTP status", "common.py", [('separator and code == b"200"', 'separator')], "test_readyz_503_rolls_back"),
        ("readyz missing path", "common.py", [('separator and code == b"200"', 'separator')], "test_readyz_missing_rolls_back"),
        ("readyz JSON readiness", "execute.py", [('isinstance(ready, dict) and ready.get("ok") is True', 'True')], "test_readyz_false_rolls_back"),
        ("readiness live gate", "execute.py", [('require(mode != "live" or config.get("require_readyz", True) is True,', 'require(True,'), ('require(config.get("require_readyz", True) is True,', 'require(True,')], "test_readyz_flag_false_prevents_live"),
        ("running system after G3", "execute.py", [('require(evidence(Path(config["evidence_file"]).read_bytes()) == old_rev\n                    and str(Path(config["current_system"]).resolve(strict=True)) == old_system,', 'require(True,')], "test_running_system_changed_at_g3"),
        ("running system after ack", "execute.py", [('require(evidence(Path(config["evidence_file"]).read_bytes()) == old_rev\n                        and str(Path(config["current_system"]).resolve(strict=True)) == old_system\n                        and str(Path(config["system_profile"]).resolve(strict=True)) == old_system,', 'require(True,')], "test_running_system_changed_after_ack"),
        ("expected revision versus lock", "execute.py", [('require(b == expected,', 'require(True,')], "test_expected_rev_must_match_lock"),
        ("profile versus running system", "execute.py", [('require(str(Path(config["system_profile"]).resolve(strict=True)) == old_system,', 'require(True,')], "test_profile_must_match_running_system"),
        ("remote revision regex", "orchestrate.py", [('[[ "$rev" =~ ^[0-9a-f]{40}$ ]]', 'true')], "test_remote_rev_and_digest_regexes"),
        ("remote digest regex", "orchestrate.py", [('[[ "$digest" =~ ^[0-9a-f]{64}$ ]]', 'true')], "test_remote_rev_and_digest_regexes"),
        ("Telegram token outside argv", "execute.py", [('"--max-time", "10", "--config", "-"', '"--max-time", "10", "https://api.telegram.org/bot" + lines[0] + "/sendMessage"')], "test_telegram_token_never_in_argv"),
        ("backup parsing", "common.py", [('def parse_export(data):\n', 'def parse_export(data):\n    return "json", hashlib.sha256(data).hexdigest()\n')], "test_bad_backup_prevents_switch"),
        ("offhost backup ack", "execute.py", [('require(ack.is_file() and ack.read_text().strip() == digest,', 'require(True,')], "test_export_copy_ack_required"),
        ("recorded rollback", "execute.py", [('run(result["old_system"] + "/bin/switch-to-configuration", ["switch"]', 'run(result["new_system"] + "/bin/switch-to-configuration", ["switch"]')], "test_health_fail_rolls_back_recorded_system"),
        ("rollback old proof", "execute.py", [('require(health(config, result["old_proof"]), "rollback_health_failed")', 'require(True, "rollback_health_failed")')], "test_rollback_must_prove_old_revision"),
        ("wait for completed rollback", "orchestrate.py", [('or (result.get("phase") == "complete" and result.get("completed_at"))', 'or True')], "test_health_fail_rolls_back_recorded_system"),
        ("rollback Telegram", "execute.py", [('"auto-rollback" if result["rollback"]', '"wrong" if result["rollback"]')], "test_health_fail_rolls_back_recorded_system"),
        ("rollback failure alarms", "orchestrate.py", [('alarm(config, entry["result"], entry["label"], pre_pair=entry.get("pre_pair", False))', 'False')], "test_rollback_failure_alarms_both_independent_paths"),
        ("host live enable gate", "execute.py", [('require(mode != "live" or config.get("allow_live") is True,', 'require(True,')], "test_live_disabled_on_host"),
        ("independent alert required", "orchestrate.py", [('require(config.get("secondary_telegram_command"),', 'require(True,')], "test_missing_independent_alert_refuses_live"),
        ("agent disabled default", "orchestrate.py", [('if config.get("enabled") is not True and marker is None:', 'if False:')], "test_disabled_agent_has_no_effect"),
        ("build resource limit", "execute.py", [('"--max-jobs", "1", "--cores", "2"', '"--max-jobs", "4", "--cores", "8"')], "test_dry_run_success_and_limits"),
        ("G2 extra stdout", "common.py", [('value = strict_json(stdout)', 'value = json.JSONDecoder().raw_decode(stdout.decode())[0]')], "test_prepare_extra_stdout_is_manual"),
        ("G2 app timeout", "common.py", [('capture_output=True, timeout=600, check=False)', 'capture_output=True, timeout=None, check=False)')], "test_prepare_timeout_is_manual"),
        ("fresh starting status", "execute.py", [('    save()\n    attempt = state', '    attempt = state')], "test_starting_status_precedes_lock"),
        ("lock parse errors per tick", "orchestrate.py", [('except (Manual, OSError, KeyError, TypeError, ValueError) as exc:\n            pre_pair_failure(config, state)', 'except OSError as exc:\n            pre_pair_failure(config, state)')], "test_lock_parse_errors_retry_silently"),
        ("built package versus prepared version", "execute.py", [('require(result["new_proof"]["version"] == expected_version,', 'require(True,')], "test_built_version_must_match_prepare"),
        ("activation never killed by timeout", "execute.py", [('run(new_system + "/bin/switch-to-configuration", ["switch"], timeout=None)', 'run(new_system + "/bin/switch-to-configuration", ["switch"], timeout=120)')], "test_poll_and_runtime_budgets"),
        ("remote expected revision regex", "orchestrate.py", [('[[ "$expected" =~ ^[0-9a-f]{40}$ ]]', 'true')], "test_remote_rev_and_digest_regexes"),
        ("remote run ID regex", "orchestrate.py", [('[[ "$run_id" =~ ^[0-9a-f]{32}$ ]]', 'true')], "test_remote_rev_and_digest_regexes"),
        ("remote version regex", "orchestrate.py", [('[[ "$version" =~ ^[0-9]{12}\\.0\\.0$ ]]', 'true')], "test_remote_rev_and_digest_regexes"),
        ("remote manifest digest regex", "orchestrate.py", [('[[ "$manifest_sha" =~ ^[0-9a-f]{64}$ ]]', 'true')], "test_remote_rev_and_digest_regexes"),
        ("G3 no SGR stripping", "common.py", [('text = re.sub(r"\\x1b\\[[0-9;]*m", "", text)', 'text = text')], "test_g3_captured_pin_only_and_sgr_pass"),
        ("G3 strip all escapes", "common.py", [('r"\\x1b\\[[0-9;]*m"', 'r"\\x1b(?:\\[[0-?]*[ -/]*[@-~]|\\][^\\x07]*(?:\\x07|\\x1b\\\\)|.)"')], "test_g3_other_escapes_and_controls_fail"),
        ("G3 controls rejected", "common.py", [('all(char == "\\n" or char.isprintable() for char in text)', 'True')], "test_g3_other_escapes_and_controls_fail"),
        ("G3 raw control bytes preserved", "execute.py", [('timeout=G3_COMMAND_TIMEOUT, binary=True).decode("utf-8")', 'timeout=G3_COMMAND_TIMEOUT)')], "test_g3_control_bytes_are_not_normalized_away"),
        ("pre-pair SSH failure is retryable", "orchestrate.py", [('"input_error"), flush=True)\n            return\n        state.pop("pre_pair_failure", None)', '"input_error"), flush=True)\n            state["failed"].append(expected)\n            save_state(config, state)\n            return\n        state.pop("pre_pair_failure", None)')], "test_unchanged_pin_and_evidence_ssh_failure_across_two_commits"),
        ("pre-pair old source failure is retryable", "orchestrate.py", [('"input_error"), flush=True)\n            return\n        state.pop("pre_pair_failure", None)', '"input_error"), flush=True)\n            state["failed"].append(expected)\n            save_state(config, state)\n            return\n        state.pop("pre_pair_failure", None)')], "test_missing_old_source_retries_without_tombstone"),
        ("OPS786 skipped tick phase", "orchestrate.py", [('source_phase = "generation"', 'pass')], "test_skipped_tick_line_names_time_phase_and_reason"),
        ("OPS786 foreign exception text in the log", "orchestrate.py", [('" reason=" + (str(exc) if isinstance(exc, Manual) else "input_error"), flush=True)', '" reason=" + str(exc), flush=True)')], "test_skipped_tick_line_names_time_phase_and_reason"),
        ("executor gated baseline", "execute.py", [('require(old_rev == gated_running,', 'require(True,')], "test_executor_rejects_changed_gated_baseline"),
        ("G2 running release checker", "common.py", [('git(repo, "checkout", "--quiet", "--detach", old)', 'git(repo, "checkout", "--quiet", "--detach", new)')], "test_prepare_exact_command"),
        ("G2 independent ancestry", "common.py",
         [('        git(repo, "merge-base", "--is-ancestor", old, new)', '        pass')],
         "test_prepare_rejects_non_descendant_before_app"),
        ("duplicate run refusal terminal", "execute.py", [('result.update(status="manual", phase="complete", reason=reason,', 'result.update(status="running", phase="complete", reason=reason,')], "test_duplicate_run_has_terminal_refusal_without_overwriting_original"),
        ("revision refusal terminal", "execute.py", [('result.update(status="manual", phase="complete", reason=reason,', 'result.update(status="running", phase="complete", reason=reason,')], "test_revision_refusal_is_terminal_before_lock"),
        ("missing lock refusal terminal", "execute.py", [('result.update(status="manual", phase="complete", reason=reason,', 'result.update(status="running", phase="complete", reason=reason,')], "test_missing_deploy_lock_is_terminal_manual"),
        ("old system GC root", "execute.py", [('run("nix-store", ["--add-root", state / "old-system", "--indirect", "--realise", old_system])', 'pass')], "test_gc_roots_protect_both_systems_through_g3_and_completion"),
        ("new system GC root", "execute.py", [('"--out-link", state / "new-system",', '"--no-link",')], "test_gc_roots_protect_both_systems_through_g3_and_completion"),
        ("ticket retry cap", "orchestrate.py", [('entry.get("ticket_attempts", 0) < 5', 'entry.get("ticket_attempts", 0) < 6')], "test_ticket_attempts_cap_and_durable_local_outbox"),
        ("strict readiness booleans", "execute.py", [('all(value is True for value in checks.values())', 'all(checks.values())')], "test_readyz_truthy_nonbooleans_are_rejected"),
        ("controller gate labels", "execute.py", [('result["gates"]["G2"] = "controller_evidence"', 'result["gates"]["G2"] = "pass"'), ('result["gates"]["G4"] = "controller_evidence"', 'result["gates"]["G4"] = "pass"')], "test_dry_run_success_and_limits"),
        ("controller evidence values", "execute.py", [('"running_nixcfg_rev": gated_running,', '"running_nixcfg_rev": new_rev,')], "test_executor_labels_controller_evidence_and_preserves_values"),
        ("controller evidence validation", "orchestrate.py", [('require(result.get("running_nixcfg_rev") == pending["running_nixcfg_rev"]', 'require(True or result.get("running_nixcfg_rev") == pending["running_nixcfg_rev"]')], "test_executor_labels_controller_evidence_and_preserves_values"),
        ("remote running baseline regex", "orchestrate.py", [('[[ "$running" =~ ^[0-9a-f]{40}$ ]]', 'true')], "test_remote_rev_and_digest_regexes"),
        ("G2 checker URL pin", "common.py", [(' + "?rev=" + old + "#cd-prepare"', ' + "#cd-prepare"')], "test_prepare_exact_command"),
        ("G2 offline checker", "common.py", [('\"--offline\", ', '')], "test_prepare_exact_command"),
        ("G2 no lock writes", "common.py", [('\"--no-write-lock-file\", ', '')], "test_prepare_exact_command"),
        ("G2 nonempty paths despite zero total", "common.py", [('and not paths', 'and True')], "test_prepare_nonempty_paths_with_zero_total_is_manual"),
        ("bounded diagnostic count", "common.py", [('limit = 19 if len(items) > 20 else 20', 'limit = len(items)')], "test_schema_failure_diagnostics_are_bounded_at_all_boundaries"),
        ("bounded diagnostic strings", "common.py", [('if len(item) > 200 else item', 'if False else item')], "test_schema_failure_diagnostics_are_bounded_at_all_boundaries"),
        ("checker URL encoding", "common.py", [('quote(path, safe="/")', 'path')], "test_checker_url_encodes_path_and_refuses_controls"),
        ("checker path validation", "common.py", [('Path(repo).is_absolute() and all(c.isprintable() for c in path)', 'True')], "test_checker_url_encodes_path_and_refuses_controls"),
        ("fetch phase is distinct", "orchestrate.py", [('result["phase"] = "fetch"', 'pass')], "test_hausnetz_fetch_failure_is_distinct_and_retryable"),
        ("fetch failures have no reservation", "orchestrate.py", [('if (main_scoped_refusal or not retryable_stop) and result["status"] not in {"operator_disabled", "fetch_failed", "vm_test_wait", "preflight_refused"} and not result.get("trial") and not result.get("rehearsal"):', 'if True:')], "test_hausnetz_fetch_failure_is_distinct_and_retryable"),
        ("pre-pair six hour alarm", "orchestrate.py", [('>= 6 * 60 * 60', '>= 7 * 60 * 60')], "test_pre_pair_failure_alarms_once_after_six_hours_even_dry_run"),
        ("pre-pair alarms once", "orchestrate.py", [('failure["alarmed"] = True', 'failure["alarmed"] = False')], "test_pre_pair_failure_alarms_once_after_six_hours_even_dry_run"),
        ("cached unchanged main", "orchestrate.py", [('evaluated.get("main") == new', 'False')], "test_unchanged_tick_caches_evidence_until_thirty_minutes_or_main_moves"),
        ("cache expires at thirty minutes", "orchestrate.py", [('< 30 * 60', '< 60 * 60')], "test_unchanged_tick_caches_evidence_until_thirty_minutes_or_main_moves"),
        ("cache invalidates on main movement", "orchestrate.py", [('evaluated.get("main") == new', 'True')], "test_unchanged_tick_caches_evidence_until_thirty_minutes_or_main_moves"),
        ("state path confinement", "common.py", [('if not resolved.startswith(STATE_ROOT + os.sep):', 'if False:')], "test_state_path_refuses_traversal_prefix_siblings_and_symlinks"),
        ("fixture utilities use PATH", "hausnetz-cd-command.py", [('shutil.which(name)', '"/usr/bin/" + name')], "test_sudo_fixture_resolves_utilities_from_path"),
        ("executor raw source refuses", "execute.py", [('\n        require(not CONFIG_FILE.startswith("@"), "unsubstituted_configuration")', '\n        pass')], "test_unsubstituted_entrypoints_refuse_existing_placeholder_file"),
        ("orchestrator raw source refuses", "orchestrate.py", [('require(not CONFIG_FILE.startswith("@"), "unsubstituted_configuration")', 'pass')], "test_unsubstituted_entrypoints_refuse_existing_placeholder_file"),
        ("G5 exact revision", "orchestrate.py", [('r.get("head_sha") == rev', 'True')], "test_vm_test_requires_latest_exact_revision_success"),
        ("G5 completed workflow", "orchestrate.py", [('latest.get("status") == "completed"', 'True')], "test_vm_test_requires_latest_exact_revision_success"),
        ("G5 successful conclusion", "orchestrate.py", [('if latest.get("conclusion") != "success":', 'if False:')], "test_vm_test_requires_latest_exact_revision_success"),
        ("G5 latest run", "orchestrate.py", [('latest = max(runs,', 'latest = min(runs,')], "test_vm_test_requires_latest_exact_revision_success"),
        ("G5 live gate", "orchestrate.py", [('config["mode"] == "dry-run" or result["gates"]["G5"] == "pass"', 'True')], "test_vm_test_error_blocks_live_before_executor"),
        ("G5 dry-run observation", "orchestrate.py", [('config["mode"] == "dry-run" or result["gates"]["G5"] == "pass"', 'result["gates"]["G5"] == "pass"')], "test_vm_test_error_is_recorded_but_dry_run_completes"),
        ("dry-run never alarms", "orchestrate.py", [('if result["mode"] != "live" and not pre_pair and not test and not result.get("rehearsal"):', 'if False:')], "test_dry_run_never_alarms_on_executor_failure"),
        ("mailbox excludes lead", "orchestrate.py", [('else:\n        for recipient in ALARM_RECIPIENTS:', 'else:\n        for recipient in ("mac-lead", "lead"):')], "test_alarm_recipients_exclude_lead_on_both_routes"),
        ("mailbox fallback required", "orchestrate.py", [('if fallback:', 'if False:')], "test_test_alarm_missing_file_falls_back_to_local_mailbox"),
        ("mailbox fallback excludes lead", "orchestrate.py", [('if fallback:\n        for recipient in ALARM_RECIPIENTS:', 'if fallback:\n        for recipient in ("mac-lead", "lead"):')], "test_alarm_recipients_exclude_lead_on_both_routes"),
        ("mailbox rejects extra lines", "orchestrate.py", [('text.removesuffix("\\n").split("\\n")', 'text.removesuffix("\\n").split("\\n")[:3]')], "test_test_alarm_invalid_file_falls_back_to_local_mailbox"),
        ("mailbox rejects host junk", "orchestrate.py", [('r"[A-Za-z0-9.:-]+", host', 'r".+", host'), ('require(len(host) <= 253 and re.fullmatch(', 'require(True or re.fullmatch(')], "test_mailbox_target_strictly_rejects_junk"),
        ("mailbox rejects port junk", "orchestrate.py", [('r"[0-9]{1,5}", values["port"]', 'r".+", values["port"]')], "test_mailbox_target_strictly_rejects_junk"),
        ("mailbox failed send triggers fallback", "orchestrate.py", [('fallback = True\n                alarm_route_failed("remote mailbox "', 'fallback = False\n                alarm_route_failed("remote mailbox "')], "test_remote_mac_lead_failure_falls_back_without_duplicate_csb1"),
        ("test alarm never writes state", "orchestrate.py", [('"TEST (no action): CD ALARM", test=True)\n            return', '"TEST (no action): CD ALARM", test=True)\n            atomic_json(config["state_file"], {})\n            return')], "test_test_alarm_leaves_existing_state_and_deploy_paths_untouched"),
        ("test alarm never writes alarm file", "orchestrate.py", [('if not test:', 'if True:')], "test_test_alarm_leaves_existing_state_and_deploy_paths_untouched"),
        ("test alarm explicit only", "orchestrate.py", [('if args.test_alarm:', 'if True:')], "test_test_alarm_is_explicit_and_rejects_deployment_flags"),
        ("test alarm cannot combine deploy flags", "orchestrate.py", [('bool(args.command), args.clear_disable, args.clear_child, args.test_alarm, args.once or args.dry_run', 'bool(args.command), args.clear_disable, args.clear_child, False, args.once or args.dry_run')], "test_test_alarm_is_explicit_and_rejects_deployment_flags"),
        ("dry-run memory measurement", "execute.py", [('result["memory_peak_bytes"] = int(peak)', 'pass')], "test_dry_run_measures_memory_peak_into_status_and_ticket"),
        ("manual dry-run forced mode", "orchestrate.py", [('"enabled": True, "mode": "dry-run", "manual_dry_run": True', '"enabled": True, "manual_dry_run": True')], "test_disabled_once_dry_run_runs_full_chain_and_forces_mode"),
        ("manual dry-run requires both flags", "orchestrate.py", [('if args.once != args.dry_run:', 'if False:')], "test_once_requires_both_flags_and_refuses_live_pending"),
        ("manual dry-run refuses live pending", "orchestrate.py", [('not state["pending"] or state["pending"]["mode"] == "dry-run"', 'True')], "test_once_requires_both_flags_and_refuses_live_pending"),
        ("disabled latch ignored", "orchestrate.py", [('if "disabled" in state:', 'if False:')], "test_latch_blocks_timer_and_once_and_never_clears_itself"),
        ("disabled latch auto-cleared", "orchestrate.py", [('        if "disabled" in state:', '        state.pop("disabled", None)\n        if "disabled" in state:')], "test_latch_blocks_timer_and_once_and_never_clears_itself"),
        ("disabled latch not written", "orchestrate.py", [('state.setdefault("disabled",', 'dict().setdefault("disabled",')], "test_latch_written_on_first_real_rollback_failure"),
        ("live switch without attended ack", "orchestrate.py", [('if not valid_ack:', 'if False:')], "test_attended_counter_initializes_three_and_no_ack_no_switch"),
        ("attended decrement on failure", "orchestrate.py", [('if result["status"] == "succeeded":\n        if result["mode"]', 'if result["status"] in {"succeeded", "failed"}:\n        if result["mode"]')], "test_attended_failure_does_not_decrement"),
        ("attended counter skipped", "orchestrate.py", [('if config["mode"] == "live" and state["attended_remaining"] > 0:', 'if False:')], "test_attended_counter_initializes_three_and_no_ack_no_switch"),
        ("acceptance red accepted", "orchestrate.py", [('value.get("ok") is True, "acceptance_red_or_schema"', 'True, "acceptance_red_or_schema"')], "test_acceptance_red_rolls_back"),
        ("acceptance malformed JSON accepted", "common.py", [(', parse_constant=invalid_constant', '')], "test_acceptance_nonstandard_json_rolls_back"),
        ("acceptance timeout ignored", "orchestrate.py", [('timeout=config.get("acceptance_timeout", ACCEPTANCE_TIMEOUT)', 'timeout=None')], "test_acceptance_timeout_rolls_back"),
        ("acceptance failure skips rollback", "execute.py", [('if switched and not rehearsal_changed:', 'if False:')], "test_acceptance_red_rolls_back"),
        ("executor accepts fetch failure", "orchestrate.py", [('result.get("status") in EXECUTOR_TERMINAL |', 'result.get("status") in TERMINAL |')], "test_executor_result_refuses_controller_only_status"),
        ("trial reserves production pair", "orchestrate.py", [('if not pending.get("trial"):', 'if True:')], "test_once_trial_does_not_reserve_pair_or_executor_revision"),
        ("repeated fetch loses reset", "orchestrate.py", [('if result["status"] in {"fetch_failed", "vm_test_wait"} and key in state["reports"]:\n        save_state(config, state)', 'if result["status"] in {"fetch_failed", "vm_test_wait"} and key in state["reports"]:\n        pass')], "test_repeated_fetch_failure_persists_pre_pair_reset"),
        ("vm-test failure becomes permanent", "orchestrate.py", [('result.update(status="vm_test_wait", run_key=key + "-vm-test")', 'result.update(status="manual", run_key=key + "-vm-test")')], "test_vm_test_retryable_outage_alarm_once_and_recovery"),
        ("health revision identity ignored", "execute.py", [('revision(proof.get("expected_revision")) == revision(proof["revision"])', 'True')], "test_rehearsal_a_real_switch_and_rollback_without_changes"),
        ("rehearsal allows activation changes", "execute.py", [('rehearsal_units(activation.stdout)', 'pass')], "test_rehearsal_refuses_nonempty_activation"),
        ("shared inhibitor chatter removed for G3", "common.py", [('    "Not checking switch inhibitors (action = dry-activate)",\n', '')], "test_g3_real_activation_chatter_and_allowed_units_pass"),
        ("shared inhibitor chatter removed for rehearsal", "common.py", [('    "Not checking switch inhibitors (action = dry-activate)",\n', '')], "test_rehearsal_a_real_switch_and_rollback_without_changes"),
        ("G3 duplicates chatter without inhibitor", "common.py", [('line in DRY_ACTIVATE_CHATTER:', 'line in {"dry activating the configuration...", "would activate the configuration...", "would run sysinit-reactivation", "setting up /etc..."}:')], "test_g3_real_activation_chatter_and_allowed_units_pass"),
        ("rehearsal reason not required", "orchestrate.py", [('    require(reason, command + " requires --reason <text>")', '    pass')], "test_rehearsal_requires_reason_before_any_work"),
        ("rehearsal route preflight skipped", "orchestrate.py", [('        rehearsal_preflight(config)', '        pass')], "test_rehearsal_route_failure_refuses_before_state_or_token"),
        ("csb1 sender bounds message", "hausnetz-cd-alert.py", [('len(message) > 2048', 'False')], "TestAlertSender.test_sender_rejects_bad_inputs_without_logging_credentials"),
        ("alarm uses release ticket", "orchestrate.py", [('return ["-t", ticket]', 'return ["-t", config["release_ticket"]]')], "test_alarm_ticket_is_separate_from_release_ticket_on_all_routes"),
        ("invalid alarm ticket accepted", "orchestrate.py", [('re.fullmatch(r"[A-Z][A-Z0-9]+-[0-9]+", ticket)', 'True')], "test_alarm_ticket_strict_validation"),
        ("unset alarm ticket drops test alarm", "orchestrate.py", [('    ticket_args = alarm_ticket_args(config)', '    if config.get("alarm_ticket") is None:\n        return\n    ticket_args = alarm_ticket_args(config)')], "test_unset_alarm_ticket_still_sends_on_all_routes"),
        ("unset alarm ticket drops real alarm", "orchestrate.py", [('    ticket_args = alarm_ticket_args(config)', '    if config.get("alarm_ticket") is None:\n        return\n    ticket_args = alarm_ticket_args(config)')], "test_real_rollback_alarm_without_ticket_still_sends"),
        ("rehearsal alarm uses transport revision", "orchestrate.py", [('result["hausnetz_rev"] = revision(result["old_hausnetz_rev"]) if result.get("old_hausnetz_rev") else "unknown"', 'pass')], "test_rehearsal_b_exact_alarm_counts_and_latch"),
    ]
    cases += [
        ("unknown does not latch", "orchestrate.py", [('(result["status"] == "unknown" and result["mode"] != "dry-run")', 'False')], "test_unknown_latches_all_controller_outcomes"),
        ("post-switch drift does not latch", "orchestrate.py", [(' or result.get("disable_reason")):', '):')], "test_boot_default_change_latches"),
        ("executor rehearsal token ignored", "execute.py", [('require(token_file.is_file() and token_file.read_text().strip() == one_shot,', 'require(True,')], "test_rehearsal_refuses_missing_token_and_real_target"),
        ("executor rehearsal real target allowed", "execute.py", [('require(new_rev == gated_running and expected == gated_running,', 'require(True,')], "test_rehearsal_executor_real_target_guard"),
        ("executor attended ack ignored", "execute.py", [('require(live_ack.is_file() and live_ack.read_text().strip() == run_token,', 'require(True,')], "test_executor_live_without_ack_refuses"),
        ("failed units ignored", "execute.py", [('require(not names, "preexisting_failed_units:"', 'require(True, "preexisting_failed_units:"')], "test_failed_units_live_preflight_is_retryable"),
        ("skip rollback switch when units are failed", "execute.py", [('                    switching = True\n                    try:\n                        run(result["old_system"]', '                    failed_units()\n                    switching = True\n                    try:\n                        run(result["old_system"]')], "test_new_failed_units_do_not_block_live_rollback"),
        ("boot default comparison skipped", "execute.py", [('require({k: v for k, v in before.items() if k != "boot_entries"}\n            == {k: v for k, v in after.items() if k != "boot_entries"}', 'require(True'), ('for key in new),', 'for key in new if key != before["boot_default"]["entry"]),')], "test_boot_default_change_latches"),
        ("boot additions allowed", "execute.py", [('require(set(new) <= set(old),', 'require(True,'), ('for key in new),', 'for key in new if key in old),'), ('require([key for key in old if key in new] == list(new),', 'require(True,')], "test_boot_nondefault_changes_are_drift"),
        ("boot entry changes allowed", "execute.py", [('require(all({k: v for k, v in new[key].items()', 'require(True or all({k: v for k, v in new[key].items()')], "test_boot_nondefault_changes_are_drift"),
        ("boot entry reordering allowed", "execute.py", [('require([key for key in old if key in new] == list(new),', 'require(True,')], "test_boot_nondefault_reorder_or_move_is_drift"),
        ("extant boot generation removal allowed", "execute.py", [('old[key]["generation"] not in generations', 'True')], "test_boot_nondefault_changes_are_drift"),
        ("stale boot removal refused", "execute.py", [('require(all(old[key]["generation"] is not None', 'require(False and all(old[key]["generation"] is not None')], "test_boot_stale_entry_removal_passes_and_reports"),
        ("trusted acceptance preflight skipped", "orchestrate.py", [('if not acceptance_entrypoint(hausnetz, a):', 'if False:')], "test_acceptance_entrypoint_missing_is_retryable_before_switch"),
        ("acceptance preflight trusts candidate", "orchestrate.py", [('if not acceptance_entrypoint(hausnetz, a):', 'if not acceptance_entrypoint(hausnetz, b):')], "test_acceptance_recipe_in_candidate_cannot_bootstrap_live"),
        ("acceptance alarm never persisted", "orchestrate.py", [('state.setdefault("pending_alarms", {}).setdefault(key,', 'dict().setdefault(key,')], "test_acceptance_failure_alarm_recovers_exact_save_send_crash"),
        ("acceptance timeout kills without TERM", "common.py", [('cancel_group(signal.SIGTERM)', 'cancel_group(signal.SIGKILL)')], "test_acceptance_timeout_terms_adapter_before_kill"),
        ("acceptance decision exposes partial write", "orchestrate.py", [('printf \'%s\\n\' "$digest" | sudo -n tee "$temporary"', 'printf \'%s\\n\' "$digest" | sudo -n tee "$state/acceptance-$run_id"')], "test_acceptance_decision_rename_is_atomic"),
        ("backup ack exposes partial write", "orchestrate.py", [('sudo -n tee "$partial"', 'sudo -n tee "$state/ack-$run_id"')], "test_backup_ack_is_never_visible_before_its_digest"),
        ("completed vm-test failure stays retryable", "orchestrate.py", [('return "failed", "vm_test_completed_" + str(latest.get("conclusion"))', 'return "manual", "vm_test_not_successful_or_unavailable"')], "test_completed_vm_test_failure_marks_pair_failed"),
        ("trial shares production report key", "orchestrate.py", [('("trial-" if config.get("manual_dry_run") else "")', '""')], "test_trial_report_and_outbox_survive_real_run"),
        ("executor trial first tombstone skip removed", "execute.py", [('if mode != "rehearse" and not trial and attempt.exists():\n        refuse', 'if mode != "rehearse" and attempt.exists():\n        refuse')], "test_trial_executor_skips_both_attempt_checks_and_write"),
        ("executor trial locked tombstone skip removed", "execute.py", [('if mode != "rehearse" and not trial and attempt.exists():\n            refuse', 'if mode != "rehearse" and attempt.exists():\n            refuse')], "test_trial_executor_skips_both_attempt_checks_and_write"),
        ("executor trial writes tombstone", "execute.py", [('if mode != "rehearse" and not trial:\n            atomic_json', 'if mode != "rehearse":\n            atomic_json')], "test_trial_executor_skips_both_attempt_checks_and_write"),
    ]
    for label, expression, test in (
        ("pre-switch", 'rehearsal_unchanged(result["readback_before"], rehearsal_readback(config), result), "rehearsal_pre_switch_changed"', "test_readback_pre_switch_guard"),
        ("post-switch", 'rehearsal_unchanged(result["readback_before"], result["readback_after_switch"], result), "rehearsal_switch_changed"', "test_readback_post_switch_guard"),
        ("pre-rollback", 'rehearsal_unchanged(result["readback_before"], rehearsal_readback(config), result), "rehearsal_changed_before_rollback"', "test_readback_pre_rollback_guard"),
        ("final", 'rehearsal_unchanged(result.get("readback_before"), result["readback_after"], result), "rehearsal_readback_changed"', "test_readback_final_guard"),
    ):
        cases.append(("executor " + label + " readback ignored", "execute.py", [(expression, 'True, "mutated_readback"')], test))
    for field in ("nixcfg_rev", "hausnetz_rev", "generation"):
        for label, test in (
            ("real rollback alarm", "test_alarm_ticket_is_separate_from_release_ticket_on_all_routes"),
            ("rehearsal B alarm", "test_rehearsal_b_exact_alarm_counts_and_latch"),
        ):
            cases.append((label + " loses " + field, "orchestrate.py",
                          [('    message = (label + " nixcfg="',
                            '    result["' + field + '"] = "unknown"\n    message = (label + " nixcfg="')], test))

    cases += [
        ("timeout descendant pipe wait unbounded", "common.py", [('process.communicate(timeout=1)', 'process.communicate()')], "test_timeout_pipe_from_escaped_descendant_is_bounded"),
        ("timeout child process group missing", "common.py", [('start_new_session=True, **kwargs)', 'start_new_session=False, **kwargs)')], "test_acceptance_timeout_terms_adapter_before_kill"),
        ("dry-run unknown latches silently", "orchestrate.py", [('result["status"] == "unknown" and result["mode"] != "dry-run"', 'result["status"] == "unknown"')], "test_dry_run_unknown_does_not_latch_or_alarm"),
        ("generation read unavailable but preflight continues", "orchestrate.py", [('generation = remote(config, "generation", new, run_id=uuid.uuid4().hex).strip()', 'generation = "system-1-link"')], "test_generation_failure_uses_six_hour_preflight_alarm"),
        ("alarm receipt despite total delivery outage", "orchestrate.py", [('if not alarm(config, entry["result"], entry["label"], pre_pair=entry.get("pre_pair", False)):', 'if False and not alarm(config, entry["result"], entry["label"], pre_pair=entry.get("pre_pair", False)):')], "test_alarm_all_routes_failed_remains_pending_and_retries"),
        ("disabled alarm not durable", "orchestrate.py", [('queue_alarm(config, state, key,\n                      {"mode": config["mode"], "nixcfg_rev": "unknown", "hausnetz_rev": "unknown"},\n                      prefix + "CD DISABLED", pre_pair=True)', 'pass')], "test_disabled_alarm_recovers_save_send_crash"),
        ("early failed-unit preflight missing", "execute.py", [('failed_units()  # refuse before the build, export and backup copy', 'pass  # no early failed-unit preflight')], "test_failed_units_live_preflight_is_retryable"),
        ("forward failed-unit recheck missing", "execute.py", [('                failed_units()\n                save("switch")', '                save("switch")')], "test_failed_units_are_rechecked_after_backup"),
        ("missing acceptance entry point has no backoff", "orchestrate.py", [('if not acceptance_entrypoint(hausnetz, a):\n                evaluated_tick()', 'if not acceptance_entrypoint(hausnetz, a):\n                pass')], "test_acceptance_entrypoint_missing_is_retryable_before_switch"),
        ("unresolved rehearsal pin uses nixcfg revision", "orchestrate.py", [('if result.get("old_hausnetz_rev") else "unknown"', 'if result.get("old_hausnetz_rev") else result["nixcfg_rev"]')], "test_rehearsal_alarm_without_resolved_pin_is_unknown"),
        ("clear failed leaves failed tombstone", "orchestrate.py", [('if path.stem == target:\n                    path.unlink(missing_ok=True)', 'if path.stem == target:\n                    pass')], "test_clear_failed_requires_reason_and_allows_vm_test_retry"),
    ]

    cases += [
        ("OPS730 pre-rollback diagnostic removed", "execute.py",
         [('result["failed_units_before_rollback"] = failed_units(diagnostic=True)', 'result["failed_units_before_rollback"] = []')],
         "test_failed_units_captured_before_and_after_rollback"),
        ("OPS730 child group cancellation removed", "common.py",
         [('kill_group(process.pid, signal.SIGTERM)', 'process.send_signal(signal.SIGTERM)'),
          ('kill_group(process.pid, signal.SIGKILL)', 'process.send_signal(signal.SIGKILL)')],
         "test_controller_term_and_int_kill_descendant_group"),
        ("OPS730 live child check removed", "orchestrate.py",
         [('alive = any(child_group_alive(entry) for entry in children)', 'alive = False')],
         "test_live_child_blocks_tick_and_queues_one_persistent_alarm"),
        ("OPS730 alarm retry before acceptance decision", "orchestrate.py",
         [('                remote(config, "acceptance", pending["nixcfg_rev"], run_id=pending["run_id"],\n'
           '                       digest=pending["acceptance"])\n                deliver_alarms(config, state)',
           '                deliver_alarms(config, state)\n'
           '                remote(config, "acceptance", pending["nixcfg_rev"], run_id=pending["run_id"],\n'
           '                       digest=pending["acceptance"])')],
         "test_acceptance_decision_precedes_slow_alarm_retry"),
        ("OPS730 preflight alarm sent directly", "orchestrate.py",
         [('queue_alarm(config, state, key,\n'
           '                    {"mode": config["mode"], "nixcfg_rev": "unknown", "hausnetz_rev": "unknown",\n'
           '                     "reason": "source_or_running_evidence_unavailable_6h"},\n'
           '                    "CD PREFLIGHT UNAVAILABLE", pre_pair=True)',
           'alarm(config, {"mode": config["mode"], "nixcfg_rev": "unknown", "hausnetz_rev": "unknown",\n'
           '               "reason": "source_or_running_evidence_unavailable_6h"},\n'
           '      "CD PREFLIGHT UNAVAILABLE", pre_pair=True)')],
         "test_pre_pair_alarm_is_durable_on_delivery_failure"),
        ("OPS730 vm-test alarm sent directly", "orchestrate.py",
         [('queue_alarm(config, state, alarm_id, result, "VM-TEST WAIT EXCEEDED")',
           'alarm(config, result, "VM-TEST WAIT EXCEEDED")')],
         "test_vm_wait_alarm_is_durable_on_delivery_failure"),
        ("OPS730 executor preflight backoff removed", "orchestrate.py",
         [('        if running:\n            state["evaluated"]', '        if False:\n            state["evaluated"]')],
         "test_executor_preflight_backoff_tracks_main_and_running"),
        ("OPS730 pending rehearsal probes routes", "orchestrate.py",
         [('        if state["pending"]:\n            if state["pending"].get("phase") == "awaiting_ack"',
           '        if state["pending"]:\n            rehearsal_preflight(config)\n            if state["pending"].get("phase") == "awaiting_ack"')],
         "test_pending_rehearsal_skips_route_probes"),
        ("OPS730 operator reason empty check removed", "orchestrate.py",
         [('require(reason, command + " requires --reason <text>")', 'pass')],
         "test_operator_reasons_reject_with_exact_messages"),
        ("OPS730 operator reason length check removed", "orchestrate.py",
         [('require(len(value) <= 500, command + " --reason must be at most 500 characters")', 'pass')],
         "test_operator_reasons_reject_with_exact_messages"),
        ("OPS730 operator reason control check removed", "orchestrate.py",
         [('require(all(unicodedata.category(c) not in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in value),\n'
           '            command + " --reason must contain no control characters")', 'pass')],
         "test_operator_reasons_reject_with_exact_messages"),
        ("OPS730 sysinit reactivation allowed", "common.py",
         [('    "setting up /etc...",', '    "would run sysinit-reactivation", "setting up /etc...",')],
         "test_sysinit_reactivation_refuses_g3_and_rehearsal"),
        ("OPS730 tick ignores operator stop marker", "orchestrate.py",
         [('        merge_disable(config, state)\n        if child_record.exists():',
           '        pass\n        if child_record.exists():')],
         "test_disable_works_while_tick_locked_and_survives_restart"),
        ("OPS730 reconcile passes despite operator stop", "orchestrate.py",
         [('                if merge_disable(config, state):\n                    pending.update(acceptance="fail", operator_disabled=True)',
           '                if False:\n                    pending.update(acceptance="fail", operator_disabled=True)')],
         "test_reconcile_operator_stop_refuses_live_and_dry_pass"),
    ]
    cases += [
        ("R2 stopped backup copy still runs", "orchestrate.py",
         [('if not pending.get("operator_disabled") and not merge_disable(config, state):', 'if True:')],
         "test_stop_before_backup_never_acks_or_switches"),
        ("R2 operator merge overwrites safety latch", "orchestrate.py",
         [('state["operator_stop"] = {**marker, "operator": True}', 'state["disabled"] = {**marker, "operator": True}')],
         "test_stop_preserves_latch_and_clears_only_operator"),
        ("R2 stopped alarm retry removed", "orchestrate.py",
         [('            if ("disabled" not in state and\n                    (not state["pending"] or state["pending"].get("phase") == "awaiting_ack")):\n                deliver_alarms(config, state)',
           '            if ("disabled" not in state and\n                    (not state["pending"] or state["pending"].get("phase") == "awaiting_ack")):\n                pass')],
         "test_alarm_failed_delivery_retries_while_stopped"),
        ("R2 activation exception kills group", "common.py",
         [('if timeout is not None and not cancelled and CHILD_RECORD is None and process.poll() is None:',
           'if not cancelled and CHILD_RECORD is None and process.poll() is None:')],
         "test_activation_exception_never_kills_group"),
        ("R2 reconcile top stop removed", "orchestrate.py",
         [('            operator_disabled = merge_disable(config, state)', '            operator_disabled = False')],
         "test_reconcile_operator_stop_refuses_live_and_dry_pass"),
        ("R2 start pending stop removed", "orchestrate.py",
         [('def start_pending(config, state):\n    pending = state["pending"]\n    if merge_disable(config, state):',
           'def start_pending(config, state):\n    pending = state["pending"]\n    if False:')],
         "test_start_pending_checks_stop_before_remote_work"),
        ("R2 rehearsal start stop removed", "orchestrate.py",
         [('            if merge_disable(config, state):\n                return\n            running = evidence',
           '            if False:\n                return\n            running = evidence')],
         "test_rehearsal_stop_after_preflight_never_starts"),
        ("R2 malformed marker fails open", "orchestrate.py",
         [('return {"operator": True, "at": now(), "reason": "invalid_operator_disable_marker"}', 'return None')],
         "test_malformed_disable_marker_fails_closed"),
        ("R2 clear disable leaves marker", "orchestrate.py",
         [('                disable_marker(config).unlink(missing_ok=True)', '                pass')],
         "test_clear_disable_removes_marker_and_latch"),
        ("R2 child pgid equality removed", "common.py",
         [('if os.getpgid(pid) == pgid:', 'if os.getpgid(pid):')],
         "test_stale_child_record_clears_and_tick_proceeds"),
        ("R2 stale child unlink removed", "orchestrate.py",
         [('            child_record.unlink()', '            pass')],
         "test_stale_child_record_clears_and_tick_proceeds"),
        ("R2 once only child alarm removed", "orchestrate.py",
         [('time.time() - blocked["since"] > 30 * 60 and not blocked["alarmed"]:',
           'time.time() - blocked["since"] > 30 * 60:')],
         "test_live_child_blocks_tick_and_queues_one_persistent_alarm"),
        ("R2 signal registration deferral removed", "common.py",
         [('if CHILD_STARTING:', 'if False:')],
         "test_signal_before_popen_returns_is_deferred_until_registered"),
        ("R2 changed running backoff bypass removed", "orchestrate.py",
         [('and (not evaluated.get("check_running") or evaluated.get("running") == old)', 'and True')],
         "test_executor_preflight_backoff_tracks_main_and_running"),
        ("R2 pre rollback diagnostic exception guard removed", "execute.py",
         [('                try:\n                    result["failed_units_before_rollback"] = failed_units(diagnostic=True)\n                except Exception:\n                    result["failed_units_before_rollback"] = ["unavailable"]',
           '                result["failed_units_before_rollback"] = failed_units(diagnostic=True)')],
         "test_failed_units_captured_before_and_after_rollback"),
        ("R2 stopped pair reserved forever", "orchestrate.py",
         [('if (main_scoped_refusal or not retryable_stop) and result["status"] not in {"operator_disabled", "fetch_failed", "vm_test_wait", "preflight_refused"} and',
           'if result["status"] not in {"fetch_failed", "vm_test_wait", "preflight_refused"} and')],
         "test_stopped_pair_retries_after_clear"),
        ("R2 attended ack requested while stopped", "orchestrate.py",
         [('        state["pending"] = pending\n        if merge_disable(config, state):\n            finish(config, state, {**pending,',
           '        state["pending"] = pending\n        if False:\n            finish(config, state, {**pending,')],
         "test_stop_before_attended_request_sends_no_ack_alarm"),
        ("R2 child block episode reset not saved", "orchestrate.py",
         [('        if state.pop("child_blocked", None) is not None:\n            save_state(config, state)',
           '        state.pop("child_blocked", None)')],
         "test_child_block_episodes_each_alarm_once_and_reset_on_early_returns"),
        ("R2 rehearsal executor ignores stop", "execute.py",
         [('require(not decision.exists() or decision.read_text().strip() != "fail", "operator_disabled")', 'pass')],
         "test_rehearsal_executor_honors_pre_switch_stop"),
        ("R2 cancellation grace shortened", "common.py",
         [('deadline = time.monotonic() + 3', 'deadline = time.monotonic() + 0.1')],
         "test_cancel_child_allows_three_second_term_grace"),
    ]
    cases += [
        ("R3 any operator stop skips real failure tombstones", "orchestrate.py",
         [('retryable_stop = stop_caused or stopped_revision_refusal',
           'retryable_stop = bool(result.get("operator_disabled")) or stopped_revision_refusal')],
         "test_rollback_failure_while_stopped_sets_safety_latch"),
        ("R3 never skip stopped target tombstones", "orchestrate.py",
         [('retryable_stop = stop_caused or stopped_revision_refusal', 'retryable_stop = False')],
         "test_stop_before_backup_never_acks_or_switches"),
        ("R3 checker verdict ignored", "orchestrate.py",
         [('or (result.get("reason") == "acceptance_failed_or_timeout"\n                and result.get("checker_verdict") != "fail")',
           'or (result.get("reason") == "acceptance_failed_or_timeout"\n                and True)')],
         "test_checker_fail_then_stop_keeps_failed_target"),
        ("R3 copy_export marker recheck removed", "orchestrate.py",
         [('if read_disable(config) is None:\n        remote(config, "ack",',
           'if True:\n        remote(config, "ack",')],
         "test_stop_during_copy_export_withholds_ack"),
    ]
    cases.extend([
        ("OPS752 preflight skipped", "orchestrate.py",
         [('ready = acceptance_preflight(config, timeout=950)', 'ready = True')],
         "test_infra_preflight_busy_withholds_ack_and_retries"),
        ("OPS752 infra tombstoned", "orchestrate.py",
         [('infra_caused = (result.get("acceptance_infra_unavailable") is True',
           'infra_caused = (False')], "test_infra_after_switch_rolls_back_retryable"),
        ("OPS752 infra accepted", "orchestrate.py",
         [('return "infra_unavailable"', 'return "pass"')],
         "test_infra_after_switch_rolls_back_retryable"),
    ])
    cases.extend([
        ("OPS752 moving main resets infra cap", "orchestrate.py",
         [('pair = key  #', 'pair = key + result["nixcfg_rev"]  #')],
         "test_post_switch_infra_cap_survives_moving_main"),
        ("OPS811 another candidate resets infra cap", "orchestrate.py",
         [('        if config["mode"] == "live" and not startup_preflight(config, state):',
           '        state.pop("post_switch_infra", None)\n        if config["mode"] == "live" and not startup_preflight(config, state):')],
         "test_post_switch_infra_cap_survives_another_candidate"),
        ("OPS811 other infra counts dropped", "orchestrate.py",
         [('"earlier": counts[-200:-1]', '"earlier": []')], "test_post_switch_infra_new_pair_has_its_own_counter"),
        ("OPS811 infra counts unbounded", "orchestrate.py",
         [('counts[-200:-1]', 'counts[:-1]')], "test_post_switch_infra_counters_are_bounded_and_cleared_by_target"),
        ("OPS752 clear failed leaves infra cap", "orchestrate.py",
         [('if not matches_attempt(entry["run_key"])', 'if True')],
         "test_clear_failed_resets_post_switch_infra_cap"),
        ("OPS752 cleared cap alarm receipt reused", "orchestrate.py",
         [('key + "-infra-manual-" + result["run_id"]', 'key + "-infra-manual"')],
         "test_clear_failed_resets_post_switch_infra_cap"),
        ("OPS752 backup ready preflight recheck removed", "orchestrate.py",
         [('and acceptance_preflight(config))', 'and True)')],
         "test_backup_ready_preflight_can_fail_after_startup"),
        ("OPS752 copy export initial deadline guard removed", "orchestrate.py",
         [('if deadline is not None and deadline - time.time() < fixture_limit(config, "backup_copy_budget", 25):',
           'if False:')], "test_copy_export_deadline_guards"),
        ("OPS752 copy export ack deadline guard removed", "orchestrate.py",
         [('if deadline is not None and deadline - time.time() < fixture_limit(config, "backup_ack_margin", 15):',
           'if False:')], "test_copy_export_deadline_guards"),
        ("OPS752 post-switch cap removed", "orchestrate.py",
         [('if count >= 2:', 'if False:')], "test_two_post_switch_infra_failures_tombstone"),
        ("OPS752 checker verdict infra guard removed", "orchestrate.py",
         [('and not result.get("disable_reason") and result.get("checker_verdict") != "fail"',
           'and not result.get("disable_reason")')], "test_checker_fail_is_not_infra_even_with_infra_marker"),
        ("OPS752 schema check removed", "orchestrate.py",
         [('                or (value.get("schema")', '                or True or (value.get("schema")')],
         "test_schemaless_green_rolls_back"),
        ("OPS811 v2 pass without its outcome", "orchestrate.py",
         [(' and value.get("outcome") == "pass"),', '),')], "TestAcceptanceEvidence.test_verdict_by_schema_version"),
        ("OPS752 executor reservation without infra decision", "execute.py",
         [('and decision.read_text().strip() == "infra_unavailable"', 'and True')],
         "test_failed_verdict_keeps_executor_reservation"),
        ("OPS752 executor reservation unrelated failure", "execute.py",
         [('or (result.get("reason") == "acceptance_failed_or_timeout"', 'or (True')],
         "test_infra_marker_does_not_retire_unrelated_executor_failure"),
        ("OPS752 executor reservation rollback failure", "execute.py",
         [('and result.get("rollback") == "succeeded")))', 'and True)))')],
         "test_infra_rollback_failure_still_latches"),
        ("OPS752 live disabled tombstone", "orchestrate.py",
         [('live_disabled = (result.get("reason") == "live_disabled" and not result.get("switched")',
           'live_disabled = (False')], "test_live_disabled_is_retryable_with_one_alarm"),
        ("OPS752 release process group", "orchestrate.py",
         [('stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)',
           'stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=False)')],
         "test_release_detached_from_controller_timeout"),
        ("OPS753 before read skipped", "orchestrate.py",
         [('pending["data_guard_before"] = data_snapshot(config)',
           'pending["data_guard_before"] = {"site": {"rev": 8, "devices": 1, "floors": 1, "rooms": 1}, "layout": {"rev": 3, "entities": 0}}')],
         "test_data_guard_case1_equal_counts"),
        ("OPS753 count difference passes", "orchestrate.py",
         [('elif new != old:', 'elif False:')], "test_data_guard_case2_site_count_change"),
        ("OPS753 higher revision rolls back", "orchestrate.py",
         [('case = 4', 'case = 3')], "test_data_guard_case4_owner_save_keeps_release"),
        ("OPS753 after read failure passes", "orchestrate.py",
         [('pending["data_guard"] = {"outcome": "after_read_failed", "side": exc.side}\n        rejected = True',
           'pending["data_guard"] = {"outcome": "after_read_failed", "side": exc.side}\n        rejected = False')],
         "test_data_guard_after_failure_rolls_back"),
        ("OPS753 layout comparison dropped", "orchestrate.py",
         [('for side in ("site", "layout"):\n            old, new', 'for side in ("site",):\n            old, new')],
         "test_data_guard_case2_layout_only_count_change"),
    ])
    if only is not None:
        cases = [case for case in cases if case[0].startswith(only)]
    if start_after is not None:
        cases = cases[[case[0] for case in cases].index(start_after) + 1:]

    # map yields in case order and re-raises every worker exception. A
    # survivor, invalid run or per-mutant subprocess timeout fails the CLI.
    pooled = [case for case in cases if case[3] not in TIMING_WINDOW_TARGETS]
    sequential = [case for case in cases if case[3] in TIMING_WINDOW_TARGETS]
    with ThreadPoolExecutor(max_workers=4) as workers:
        for result in workers.map(check_mutant, pooled):
            print("must-fail mutant killed: " + result, flush=True)
    print(f"T125: {len(pooled)} pooled mutants killed; {len(sequential)} timing-window mutants next", flush=True)
    for case in sequential:
        print("must-fail mutant killed: " + check_mutant(case), flush=True)
    print("T125: " + str(len(cases)) + " guard-removal mutants killed", flush=True)


def transaction_names():
    """Discover every local TestCase, including future classes and methods."""
    return sorted(
        f"{name}.{method}"
        for name, cls in globals().items()
        if isinstance(cls, type) and issubclass(cls, unittest.TestCase)
        and cls.__module__ == __name__
        for method in unittest.defaultTestLoader.getTestCaseNames(cls)
    )


def transaction_shard(name):
    """One-based assignment, independent of discovery order and Python hash seed."""
    return int.from_bytes(hashlib.sha256(name.encode("utf-8")).digest(), "big") % TRANSACTION_SHARDS + 1


def shard_names(shard):
    if shard not in range(1, TRANSACTION_SHARDS + 1):
        raise ValueError("invalid transaction shard")
    return [name for name in transaction_names() if transaction_shard(name) == shard]


def run_transaction_shard(shard):
    names = shard_names(shard)
    if not names:
        raise SystemExit("T125: empty transaction shard")
    print(f"T125: transaction shard {shard}/{TRANSACTION_SHARDS}: {len(names)} cases", flush=True)
    # One process, standard unittest runner: no threads or concurrent cases.
    suite = unittest.defaultTestLoader.loadTestsFromNames(names, module=sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)


def main():
    if sys.argv[1:] == ["--mutants"]:
        mutants()
    elif sys.argv[1:2] == ["--shard"] and len(sys.argv) == 3:
        run_transaction_shard(int(sys.argv[2]))
    else:
        unittest.main(verbosity=2)


if __name__ == "__main__":
    main()
