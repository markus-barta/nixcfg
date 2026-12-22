"""Offline adapter boundary tests: real local bundles, fake VM and checker."""

import ast
import importlib.util
import json
import io
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock


REPO = Path(__file__).resolve().parents[1]
SOURCE = REPO / "modules/hausnetz-cd"
SPECIAL_ARGS = ["a b", 'double"quote', "single'quote", "$HOME", "line\nbreak",
                "", "*", r"\n", "`touch should-not-exist`", "ümlaut"]
override = os.environ.get("T125_ADAPTER_MUTANT")
if override:
    import re
    if not re.fullmatch(r"t125-adapter-[A-Za-z0-9_-]+", override):
        raise ValueError("unsafe mutant")
    resolved = os.path.realpath(Path("/tmp") / override)
    if not resolved.startswith(os.path.realpath("/tmp") + os.sep):
        raise ValueError("unsafe mutant source")
    SOURCE = Path(resolved)


sys.path.insert(0, str(SOURCE))
import process_groups


FAKE = r'''
import json, os, pathlib, subprocess, sys, time
root = pathlib.Path(__file__).resolve().parent.parent
name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
scenario = json.loads((root / 'scenario').read_text())
def event(kind, **kw):
    with (root / 'events').open('a') as out:
        out.write(json.dumps(dict(kind=kind, args=args, **kw)) + '\n')
if name == 'colima':
    if args == ['list', '--json']:
        print(json.dumps({'name':'ci', 'status':'Running' if (root / 'running').exists() else 'Stopped'}))
    else:
        assert args[:4] == ['--profile','ci','ssh','--']
        # Colima/Lima quotes each word after --; it never splits a command
        # string. Model the resulting guest argv, including the old bug's 127.
        remote = args[4:]
        if len(remote) == 1:
            print('bash: line 1: ' + remote[0] + ': command not found', file=sys.stderr)
            raise SystemExit(127)
        assert remote[:5] == ['sudo','-n','-u','ci-hausnetz','--']
        if remote[5] == '/usr/bin/curl':
            event('url-probe')
            assert remote[6:] == ['-q', '--fail', '--silent', '--show-error', '--max-time', '8',
                '--output', '/dev/null', scenario.get('ready_url', 'http://hausnetz.lan/readyz')]
            raise SystemExit(scenario.get('curl_exit', 0))
        if remote[5] == '/usr/bin/env':
            event('probe')
            assert remote[6:10] == ['HOME=/var/lib/ci-runners/hausnetz',
                'PATH=/nix/var/nix/profiles/default/bin:/usr/bin:/bin', '/bin/sh', '-c']
            if scenario.get('probe_fail'):
                raise SystemExit(75)
            # Map only the guest filesystem/tool locations into the fixture;
            # execute the actual constant script and retain every argv word.
            result = subprocess.run(['/usr/bin/env', 'HOME=' + str(root / 'guest-home'),
                'PATH=' + str(root / 'bin') + ':/usr/bin:/bin', *remote[8:]])
            raise SystemExit(1 if result.returncode else 0)
        assert remote[5:7] == ['/usr/bin/python3', '-c']
        event('remote-' + remote[8])
        if scenario.get('ssh_fail'):
            raise SystemExit(1)  # Actual Colima transport errors collapse here.
        if remote[8] == 'run' and scenario.get('setup_hang'):
            time.sleep(20)
        if remote[8] == 'run' and scenario.get('transport_hang_after_start'):
            print('{"schema": "hausnetz-cd.checker-started.v1"}', flush=True)
            time.sleep(20)
        result = subprocess.run([sys.executable, *remote[6:]])
        raise SystemExit(1 if result.returncode else 0)
elif name == 'ci-vm':
    event('ci-vm')
    if args == ['start','--provision-only']:
        if scenario.get('busy'):
            raise SystemExit(75)
        if scenario.get('start_fail'):
            raise SystemExit(1)
        (root / 'running').touch()
    elif args == ['stop']:
        time.sleep(scenario.get('stop_delay', 0))
        (root / 'running').unlink(missing_ok=True)
    else:
        raise AssertionError(args)
elif name == 'git':
    event('guest-git', global_config=os.environ.get('GIT_CONFIG_GLOBAL'),
          nosystem=os.environ.get('GIT_CONFIG_NOSYSTEM'))
    if args[-2:] == ['status','--porcelain'] and scenario.get('dirty'):
        print('?? injected')
        raise SystemExit(0)
    if args[-2:] == ['rev-parse','HEAD'] and scenario.get('head_mismatch'):
        print('b' * 40)
    else:
        raise SystemExit(subprocess.run([str(root / 'real-git'), *args]).returncode)
elif name == 'nix':
    event('checker', head=subprocess.check_output([str(root / 'real-git'),'rev-parse','HEAD'], text=True).strip(),
          home=os.environ['HOME'], path=os.environ['PATH'],
          demand=(root / 'ci-state/acceptance-demand').exists())
    assert args[:4] == ['develop','-c','just','acceptance']
    assert args[4:] == scenario.get('checker_args', ['http://hausnetz.lan/', '261127164749.0.0', 'a' * 64])
    candidate = (root / 'candidate-rev').read_text()
    assert subprocess.run([str(root / 'real-git'), 'cat-file', '-e', candidate], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0, 'bundle included the candidate'
    (root / 'checker-pid').write_text(str(os.getpid()))
    if scenario.get('orphan_after_exit'):
        orphan = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (root / 'orphan-pid').write_text(str(orphan.pid))
    if scenario.get('hang'):
        time.sleep(20)
    print('checker chatter')
    print('checker stderr', file=sys.stderr)
    if 'result' in scenario:
        for item in scenario['result'] if isinstance(scenario['result'], list) else [scenario['result']]:
            if item is not None:
                print(item if isinstance(item, str) else json.dumps(item))
        raise SystemExit(scenario['checker_exit'])
    if scenario.get('no_json'):
        raise SystemExit(0)
    if scenario.get('duplicate_json'):
        print('{"schema":"hausnetz.acceptance.v1","ok":false,"ok":true}')
        raise SystemExit(0)
    print(json.dumps({'schema':'hausnetz.acceptance.v1','ok':False,'old':True}))
    print(json.dumps({'schema':'hausnetz.acceptance.v1','ok':not scenario.get('red')}))
    raise SystemExit(scenario.get('checker_exit', 1 if scenario.get('red') else 0))
else:
    raise AssertionError(name)
'''


# These existing tests hold the actual Popen handle, never a file-derived PID.
# Scope every exception to its file, function and handle expression.
OWNED_POPEN_SIGNALS = {
    ("test_codex_accounts.py", "invoke", "proc"),
    ("test_hausnetz_cd.py", "test_release_detached_from_controller_timeout", "controller"),
    ("test_home_config.py", "test_sigkill_during_scan_or_ref_publication_does_not_block_next_run", "child"),
    ("test_update_ai_clis.py", "start_slow_update", "process"),
    ("test_update_ai_clis.py", "test_signal_during_staging_preserves_old_links_and_releases_lock", "process"),
    ("docker-image-gc-realtime.py", "close", "proc"),
    ("docker-image-gc-realtime.py", "four_acquisitions", "user"),
    ("test_docker_image_gc.py", "test_real_shell_trapped_term_exit_requires_per_auxiliary_declaration", "proc"),
    ("test_docker_image_gc.py", "test_real_shell_trapped_term_exit_requires_per_auxiliary_declaration", "cleanup"),
}


def bare_group_signals(code, filename):
    """Find direct group-signal boundaries and statically visible bypasses."""
    tree = ast.parse(code)
    modules = {"os", "posix"}
    kill_names = set()
    forbidden_names = set()
    values = {}
    findings = set()

    def number(node):
        if isinstance(node, ast.Constant) and type(node.value) is int:
            return node.value
        if isinstance(node, ast.Name):
            return values.get(node.id)
        if isinstance(node, ast.UnaryOp):
            value = number(node.operand)
            if value is not None and isinstance(node.op, (ast.USub, ast.UAdd)):
                return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp):
            left, right = number(node.left), number(node.right)
            if left is not None and right is not None:
                if isinstance(node.op, ast.Add):
                    return left + right
                if isinstance(node.op, ast.Sub):
                    return left - right
                if isinstance(node.op, ast.Mult):
                    return left * right
        return None

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.asname or alias.name for alias in node.names
                           if alias.name in {"os", "posix"})
        elif isinstance(node, ast.ImportFrom) and node.module in {"os", "posix", "signal"}:
            for alias in node.names:
                if alias.name in {"killpg", "pidfd_send_signal"}:
                    forbidden_names.add(alias.asname or alias.name)
                    findings.add(node.lineno)
                elif alias.name == "kill":
                    kill_names.add(alias.asname or alias.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    values[target.id] = number(node.value)

    class Scan(ast.NodeVisitor):
        function = None
        allowed = None

        def visit_FunctionDef(self, node):
            previous = self.function
            self.function = node.name
            self.generic_visit(node)
            self.function = previous

        def visit_Call(self, node):
            func = node.func
            previous = self.allowed
            if isinstance(func, ast.Attribute) and func.attr == "killpg":
                helper = (filename == "process_groups.py" and self.function == "kill_group"
                          and ast.unparse(func) == "os.killpg"
                          and [ast.unparse(arg) for arg in node.args] == ["pgid", "sig"])
                arg = node.args[0] if node.args else None
                owned = (isinstance(arg, ast.Attribute) and arg.attr == "pid"
                         and isinstance(arg.value, ast.Name)
                         and (filename, self.function, arg.value.id) in OWNED_POPEN_SIGNALS)
                if helper or owned:
                    self.allowed = func
            if (isinstance(func, ast.Name) and func.id == "getattr" and len(node.args) > 1
                    and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value in {"killpg", "pidfd_send_signal"}):
                findings.add(node.lineno)
            kill = (isinstance(func, ast.Attribute) and func.attr == "kill"
                    and isinstance(func.value, ast.Name) and func.value.id in modules
                    or isinstance(func, ast.Name) and func.id in kill_names)
            if kill and node.args:
                arg = node.args[0]
                value = number(arg)
                negative = (isinstance(arg, ast.UnaryOp) and isinstance(arg.op, ast.USub)
                            or isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Sub)
                            and number(arg.left) == 0)
                if negative or value is not None and value <= 0:
                    findings.add(node.lineno)
            self.generic_visit(node)
            self.allowed = previous

        def visit_Attribute(self, node):
            if node is not self.allowed and node.attr in {"killpg", "pidfd_send_signal"}:
                findings.add(node.lineno)
            self.generic_visit(node)

        def visit_Name(self, node):
            if isinstance(node.ctx, ast.Load) and node.id in forbidden_names:
                findings.add(node.lineno)

    Scan().visit(tree)
    return sorted(findings)


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="t125-adapter-fixture-")
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.repo = self.root / "cache/hausnetz"
        self.repo.mkdir(parents=True)
        self.git = shutil.which("git")
        (self.root / "real-git").symlink_to(self.git)
        def git(*args):
            return subprocess.check_output([self.git, "-C", str(self.repo), *args], stderr=subprocess.DEVNULL,
                                           text=True).strip()
        git("init", "--quiet")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@invalid")
        git("config", "commit.gpgsign", "false")
        (self.repo / "justfile").write_text("acceptance url version caps:\n    true\n")
        git("add", "justfile")
        git("commit", "--quiet", "-m", "trusted")
        self.rev = git("rev-parse", "HEAD")
        (self.repo / "candidate").write_text("must not run")
        git("add", "candidate")
        git("commit", "--quiet", "-m", "candidate")
        (self.root / "candidate-rev").write_text(git("rev-parse", "HEAD"))
        self.scenario = {}
        self.home = self.root / "guest-home"
        self.home.mkdir()
        for name in ("colima", "ci-vm", "git", "nix"):
            path = self.bin / name
            path.write_text("#!" + sys.executable + "\n" + FAKE)
            path.chmod(0o700)
        guest = (SOURCE / "acceptance-guest.py").read_text()
        guest = guest.replace('HOME = Path("/var/lib/ci-runners/hausnetz")', "HOME = Path(" + repr(str(self.home)) + ")")
        guest = guest.replace('PATH = "/nix/var/nix/profiles/default/bin:/usr/bin:/bin"',
                              'PATH = ' + repr(str(self.bin) + ":/usr/bin:/bin"))
        # macOS has no /proc. Supply kernel-stat fixtures only for these owned
        # children, while exercising the unchanged production parser/checks.
        proc_root = self.root / "fixture-proc"
        (self.root / "process_groups.py").write_text(
            (SOURCE / "process_groups.py").read_text().replace(
                'proc_root=Path("/proc")', 'proc_root=Path(' + repr(str(proc_root)) + ')'))
        guest = guest.replace('atomic(work / "pgid", group_record(child.pid))',
            'fixture_proc = Path(' + repr(str(proc_root)) + ') / str(child.pid)\n'
            '                fixture_proc.mkdir(parents=True)\n'
            '                (fixture_proc / "stat").write_text(\n'
            '                    f"{child.pid} (fixture checker) S {os.getpid()} '
            '{os.getpgid(child.pid)} {os.getsid(child.pid)}" + " 0" * 15 + " 98765")\n'
            '                atomic(work / "pgid", group_record(child.pid))')
        (self.root / "guest.py").write_text(guest)
        self.config = {"acceptance_url":"http://hausnetz.lan/", "cache_dir":str(self.root / "cache"),
                       "state_dir":str(self.root / "state"), "git":self.git,
                       "demand_stamp":str(self.root / "ci-state/acceptance-demand"),
                       "colima":str(self.bin / "colima"), "ci_vm":str(self.bin / "ci-vm"), "timeout":5, "budget":600}
        self.path = self.root / "adapter.py"
        self.path.write_text((SOURCE / "acceptance-adapter.py").read_text()
                             .replace("@CONFIG@", str(self.root / "config"))
                             .replace("@GUEST@", str(self.root / "guest.py")))
        self.env = dict(os.environ, PYTHONPATH=str(SOURCE), PYTHONDONTWRITEBYTECODE="1")
        self.args = [self.rev, self.config["acceptance_url"], "261127164749.0.0", "a" * 64]
        self.children = []

    def tearDown(self):
        for child in self.children:
            if child.poll() is None:
                child.kill()
            child.wait()
        # A deliberate remote-kill mutant can leave this fixture's checker in
        # its own session. Contain that owned test process before deleting it.
        pidfile = self.root / "checker-pid"
        if pidfile.exists():
            try:
                process_groups.kill_group(int(pidfile.read_text()), signal.SIGKILL,
                                          identity=98765, proc_root=self.root / "fixture-proc")
            except ProcessLookupError:
                pass
        self.temp.cleanup()

    def save(self):
        (self.root / "scenario").write_text(json.dumps(self.scenario))
        (self.root / "config").write_text(json.dumps(self.config))

    def run_adapter(self, args=None):
        self.save()
        result = subprocess.run([sys.executable, "-B", str(self.path), *(self.args if args is None else args)],
                                env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(len(result.stdout.splitlines()), 1, result.stdout + result.stderr)
        value = json.loads(result.stdout)
        self.assertIsInstance(value, dict)
        return result, value

    def events(self, name):
        path = self.root / "events"
        return [v for v in map(json.loads, path.read_text().splitlines()) if v["kind"] == name] if path.exists() else []

    def adapter(self):
        namespace = {"__name__": "fixture", "__file__": str(self.path)}
        exec(compile(self.path.read_text(), str(self.path), "exec"), namespace)
        # Match external adapter.py's local helper import, including the
        # fixture /proc root used for owned checker identity on macOS.
        namespace["process_groups"] = mock.Mock(__file__=str(self.root / "process_groups.py"))
        adapter = namespace["Adapter"](self.config)
        adapter.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.save()
        return adapter

    def trust_schemas(self, *schemas):
        """Trust a revision with this scripts/qa-acceptance-schemas, beside the candidate."""
        def git(*args):
            return subprocess.check_output([self.git, "-C", str(self.repo), *args],
                                           stderr=subprocess.DEVNULL, text=True).strip()
        git("checkout", "--quiet", "--detach", self.rev)
        listed = self.repo / "scripts/qa-acceptance-schemas"
        listed.parent.mkdir(exist_ok=True)
        listed.write_text("".join(schema + "\n" for schema in schemas))
        git("add", "scripts/qa-acceptance-schemas")
        git("commit", "--quiet", "-m", "schemas")
        self.args[0] = git("rev-parse", "HEAD")

    def checker(self, code, result, *flags):
        self.scenario.update(checker_exit=code, result=result, checker_args=[*self.args[1:], *flags])
        before = len(self.events("checker"))
        completed, value = self.run_adapter()
        self.assertEqual(len(self.events("checker")), before + 1, completed.stderr)
        return completed.returncode, value

    def test_v2_status_table(self):
        spec = importlib.util.spec_from_file_location("acceptance_guest", SOURCE / "acceptance-guest.py")
        guest = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guest)
        v1, v2 = "hausnetz.acceptance.v1", "hausnetz.acceptance.v2"
        def result(ok, outcome):
            return {"ok": ok, "outcome": outcome}
        for name, schema, code, value, expected in (
            ("pass", v2, 0, result(True, "pass"), 0),
            ("fail", v2, 1, result(False, "fail"), 1),
            ("not reached", v2, 69, result(False, "not-reached"), 69),
            ("bare 69", v2, 69, None, 1),
            ("69 with ok true", v2, 69, result(True, "not-reached"), 1),
            ("69 with ok 0", v2, 69, result(0, "not-reached"), 1),
            ("69 with fail", v2, 69, result(False, "fail"), 1),
            ("69 with an unknown outcome", v2, 69, result(False, "unreachable"), 1),
            ("69 without an outcome", v2, 69, {"ok": False}, 1),
            ("not reached without 69", v2, 1, result(False, "not-reached"), 1),
            ("not reached with 75", v2, 75, result(False, "not-reached"), 1),
            ("not reached with 0", v2, 0, result(False, "not-reached"), 1),
            ("exit 0 with ok false", v2, 0, result(False, "pass"), 1),
            ("exit 0 with ok 1", v2, 0, result(1, "pass"), 1),
            ("exit 0 with an unknown outcome", v2, 0, result(True, "passed"), 1),
            ("exit 0 without a result", v2, 0, None, 1),
            ("v1 pass", v1, 0, {"ok": True}, 0),
            # As before OPS-811: the controller refuses this ok, not the guest.
            ("v1 exit 0 with ok false", v1, 0, {"ok": False}, 0),
            ("v1 fail", v1, 1, {"ok": False}, 1),
            ("v1 with 69", v1, 69, result(False, "not-reached"), 1),
            ("v1 without a result", v1, 0, None, 1),
        ):
            with self.subTest(name=name):
                self.assertEqual(guest.checker_status(schema, code, value), expected)

    def test_v2_result_crosses_the_transport(self):
        v1, v2, v3 = ("hausnetz.acceptance.v" + n for n in "123")
        self.trust_schemas(v1, v2)
        flags = ("--schema", v2)
        passed = {"schema": v2, "ok": True, "outcome": "pass"}
        unreached = {"schema": v2, "ok": False, "outcome": "not-reached", "reach": {"attempts": 4}}
        self.assertEqual(self.checker(0, passed, *flags), (0, passed))
        self.assertEqual(self.checker(69, unreached, *flags),
                         (75, {"schema": "hausnetz-cd.acceptance-adapter.v1", "ok": False, "infra": "unavailable",
                               "reason": "instance_not_reached", "result": unreached}))
        # Asked for v2: any other version, and no result at all, is a FAIL.
        for code, value in ((69, None), (69, {**unreached, "schema": v1}), (0, {**passed, "schema": v3})):
            with self.subTest(code=code, value=value):
                rc, printed = self.checker(code, value, *flags)
                self.assertEqual((rc, printed["reason"]), (1, "checker_json_missing"))
                self.assertNotIn("infra", printed)

    def test_last_result_decides(self):
        v1, v2, v3 = ({"schema": "hausnetz.acceptance.v" + n, "ok": True, "outcome": "pass"} for n in "123")
        unreadable = '{"schema":"hausnetz.acceptance.v2","ok":true,"ok":false}'
        def check(passed, flags, rows):
            for name, last, expected in rows:
                with self.subTest(schema=passed["schema"], name=name):
                    rc, value = self.checker(0, last, *flags)
                    self.assertEqual(rc, expected)
                    self.assertEqual(value.get("reason"), "checker_json_missing" if expected else None)
        check(v1, (), (("other schema last", [v1, v2], 1),))
        self.trust_schemas(v1["schema"], v2["schema"])
        check(v2, ("--schema", v2["schema"]), (
            ("unknown schema last", [v2, v3], 1),
            ("unreadable object last", [v2, unreadable], 1),
            ("unknown schema over several lines last", [v2, json.dumps(v3, indent=2)], 1),
            ("other output over several lines last", [v2, json.dumps({"timing": {"ms": 5}}, indent=2)], 0),
            # Chatter and an earlier unknown result do not overrule the last one.
            ("own schema last", [v3, v2, "done", {"ok": False}], 0),
        ))

    def test_v2_only_when_the_trusted_revision_lists_it(self):
        v1, v2 = "hausnetz.acceptance.v1", "hausnetz.acceptance.v2"
        passed, failed = {"schema": v1, "ok": True}, {"schema": v1, "ok": False}
        # No list: no flag, and v1 exactly as before; a v2 result is chatter.
        self.assertEqual(self.checker(0, passed), (0, passed))
        self.assertEqual(self.checker(1, failed), (1, failed))
        rc, value = self.checker(69, {"schema": v2, "ok": False, "outcome": "not-reached"})
        self.assertEqual((rc, value["reason"]), (1, "checker_json_missing"))
        self.assertNotIn("infra", value)
        for schemas in ((v1,), (v1, v2 + "2", "x" + v2)):
            with self.subTest(schemas=schemas):
                self.trust_schemas(*schemas)
                self.assertEqual(self.checker(0, passed), (0, passed))

    def test_missing_checker_commit_is_named(self):
        self.args[0] = "b" * 40
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(value, {"schema": "hausnetz-cd.acceptance-adapter.v1", "ok": False, "infra": "unavailable",
                                 "reason": "checker_commit_missing", "checker_rev": "b" * 9})
        self.assertFalse(self.events("checker"))
        # An unusable cache proves nothing about the commit.
        self.config["cache_dir"] = str(self.root / "no-cache")
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual((value["reason"], value["infra"]), ("bundle_failed", "unavailable"))
        self.assertNotIn("checker_rev", value)

    def test_fake_colima_preserves_words_and_rejects_command_string(self):
        self.save()
        prefix = [str(self.bin / "colima"), "--profile", "ci", "ssh", "--"]
        broken = subprocess.run([*prefix, 'echo "a b"'], capture_output=True, text=True)
        self.assertEqual(broken.returncode, 127)
        self.assertEqual(broken.stderr, 'bash: line 1: echo "a b": command not found\n')
        source = 'import json,sys; print(json.dumps(sys.argv[1:]))'
        result = subprocess.run([*prefix, "sudo", "-n", "-u", "ci-hausnetz", "--",
                                 "/usr/bin/python3", "-c", source, "roundtrip", *SPECIAL_ARGS],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), ["roundtrip", *SPECIAL_ARGS])

    def test_ssh_argv_round_trip(self):
        adapter = self.adapter()
        adapter.guest = ('import json,sys; print(json.dumps(sys.argv[1:]))\n#'
                         + "x" * 36000 + repr(SPECIAL_ARGS))
        adapter.token = "token " + "|".join(SPECIAL_ARGS)
        for mode in ("run", "kill", *SPECIAL_ARGS):
            with self.subTest(mode=mode):
                command = adapter.ssh(mode, *SPECIAL_ARGS)
                self.assertEqual(command[5:], ["sudo", "-n", "-u", "ci-hausnetz", "--",
                    "/usr/bin/python3", "-c", adapter.guest, mode, adapter.token, *SPECIAL_ARGS])
                rc, output = adapter.command(command)
                self.assertEqual(rc, 0)
                self.assertEqual(json.loads(output), [mode, adapter.token, *SPECIAL_ARGS])
        self.assertFalse((self.root / "should-not-exist").exists())

    def test_ready_argv_round_trip(self):
        adapter = self.adapter()
        command = adapter.command
        def transport(argv, **kwargs):
            if argv[1:5] == ["--profile", "ci", "ssh", "--"] and "/usr/bin/env" in argv:
                # ready's script is constant. Extra shell positional parameters
                # exercise the transport without interpolating data into it.
                argv = [*argv, "probe", *SPECIAL_ARGS]
            return command(argv, **kwargs)
        with mock.patch.object(adapter, "command", side_effect=transport):
            adapter.ready()
        probe, = self.events("probe")
        self.assertEqual(probe["args"][4:], ["sudo", "-n", "-u", "ci-hausnetz", "--",
            "/usr/bin/env", "HOME=/var/lib/ci-runners/hausnetz",
            "PATH=/nix/var/nix/profiles/default/bin:/usr/bin:/bin", "/bin/sh", "-c",
            'test -d "$HOME" && command -v nix >/dev/null', "probe", *SPECIAL_ARGS])
        self.assertFalse((self.root / "should-not-exist").exists())
        adapter.release()

    def test_guest_url_preflight(self):
        for running in (False, True):
            for code in (0, 6, 22, 28):  # reachable, unresolved, HTTP 503, timeout
                with self.subTest(running=running, curl_exit=code):
                    (self.root / "running").unlink(missing_ok=True)
                    if running:
                        (self.root / "running").touch()
                    self.scenario["curl_exit"] = code
                    before = len(self.events("url-probe"))
                    result, value = self.run_adapter(["--preflight", self.args[1]])
                    self.assertEqual(len(self.events("url-probe")), before + 1)
                    self.assertEqual(result.returncode, 75 if code else 0, result.stderr)
                    self.assertEqual(value["ok"], code == 0)
                    if code:
                        self.assertEqual(value["reason"], "guest_url_unreachable")
                        self.assertEqual(value["infra"], "unavailable")
                    self.assertFalse(self.events("checker"))
                    self.assertEqual(self.run_adapter(["--release"])[0].returncode, 0)
                    self.assertEqual((self.root / "running").exists(), running)

    def test_guest_url_is_one_argument(self):
        self.config["acceptance_url"] = "http://fixture.invalid/a b/$HOME/`touch should-not-exist`/"
        self.scenario["ready_url"] = self.config["acceptance_url"] + "readyz"
        result, value = self.run_adapter(["--preflight", self.config["acceptance_url"]])
        self.assertEqual((result.returncode, value["ok"]), (0, True), result.stderr)
        probe, = self.events("url-probe")
        self.assertEqual(probe["args"][-1], self.scenario["ready_url"])
        self.assertEqual(probe["args"][10], "-q", "curl must ignore job-writable .curlrc")
        self.assertEqual(probe["args"][4:10], ["sudo", "-n", "-u", "ci-hausnetz", "--", "/usr/bin/curl"])
        self.assertFalse((self.root / "should-not-exist").exists())
        self.assertEqual(self.run_adapter(["--release"])[0].returncode, 0)

    def test_guest_url_probe_budget(self):
        adapter = self.adapter()
        calls = []
        def command(argv, **kwargs):
            calls.append(kwargs.get("timeout", 30))
            if argv[1:] == ["list", "--json"]:
                return 0, '{"name":"ci","status":"Running"}'
            if "/usr/bin/curl" in argv:
                raise adapter.ready.__globals__["Unavailable"]("command_timeout")
            return 0, ""
        with mock.patch.object(adapter, "command", side_effect=command):
            with self.assertRaisesRegex(adapter.ready.__globals__["Unavailable"], "^guest_url_unreachable$"):
                adapter.ready()
        self.assertLess(sum(calls), 70)
        self.assertEqual(calls[-1], 10)

    def test_checker_argv_round_trip(self):
        adapter = self.adapter()
        adapter.guest += "\n#" + "x" * 36000 + repr(SPECIAL_ARGS)
        # run() is the internal transport boundary; the public CLI separately
        # rejects invalid revision/version/digest coordinates in test_arguments.
        for offset in range(0, len(SPECIAL_ARGS), 3):
            fields = (SPECIAL_ARGS + SPECIAL_ARGS)[offset:offset + 3]
            with self.subTest(fields=fields):
                self.scenario["checker_args"] = fields
                self.save()
                try:
                    rc, value = adapter.run([self.rev, *fields])
                finally:
                    adapter.release()
                self.assertEqual((rc, value), (0, {"schema": "hausnetz.acceptance.v1", "ok": True}))
                self.assertEqual(self.events("checker")[-1]["args"][4:], fields)
                remote = self.events("remote-run")[-1]["args"][4:]
                self.assertEqual(remote[7:14], [adapter.guest, "run", adapter.token, self.rev, *fields])
        self.assertFalse((self.root / "should-not-exist").exists())

    def test_running_vm_preflight_release_preserves_unowned_vm(self):
        (self.root / "running").touch()
        result, value = self.run_adapter(["--preflight", self.args[1]])
        self.assertEqual((result.returncode, value["ok"]), (0, True))
        self.assertTrue(Path(self.config["demand_stamp"]).exists())
        self.assertEqual(list((self.root / "state").glob("vm-*.json")), [])
        self.assertEqual(self.run_adapter(["--release"])[0].returncode, 0)
        self.assertTrue((self.root / "running").exists())
        self.assertFalse(Path(self.config["demand_stamp"]).exists())
        self.assertFalse(self.events("ci-vm"))

    def test_packaged_transport_version_assertion(self):
        result = subprocess.run(["nix-instantiate", "--eval", "--strict", "--json",
            str(REPO / "tests/hausnetz-cd-eval.nix")], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads(result.stdout)
        self.assertEqual(config["adapterVersionChecks"],
                         {"proven": True, "changedColima": False, "changedLima": False})
        self.assertEqual(config["adapterRunner"]["limaVersion"], "2.3.0")
        module = (REPO / "hosts/mbp2607/hausnetz-cd.nix").read_text()
        self.assertIn('assert lib.assertMsg', module)
        self.assertIn("re-prove the acceptance adapter on the real VM (OPS-788) before changing colima/lima", module)

    def test_arguments(self):
        for index, bad in ((0,"A"*40),(0,"a"*39),(1,"http://wrong.invalid/"),
                           (2,"26.11.27"),(2,"260229164749.0.0"),(3,"z"*64),(3,"a"*63)):
            with self.subTest(index=index, bad=bad):
                args = list(self.args)
                args[index] = bad
                result, value = self.run_adapter(args)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(value["ok"])
        self.assertEqual(self.run_adapter([])[0].returncode, 2)
        self.assertEqual(self.run_adapter(["--preflight", "http://wrong.invalid/"])[0].returncode, 2)
        self.assertFalse(self.events("probe"))

    def test_stopped_vm_bundle_and_single_json(self):
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(value["ok"])
        self.assertNotIn("old", value)
        self.assertIn("checker chatter", result.stderr)
        self.assertIn("checker stderr", result.stderr)
        self.assertEqual([e["args"] for e in self.events("ci-vm")], [["start","--provision-only"],["stop"]])
        checker, = self.events("checker")
        self.assertEqual(checker["head"], self.rev)
        self.assertEqual(checker["home"], str(self.home))
        self.assertFalse(list((self.home / "cd-acceptance").glob("run-*")))

    def test_running_vm_not_owned(self):
        (self.root / "running").touch()
        self.assertEqual(self.run_adapter()[0].returncode, 0)
        self.assertFalse(self.events("ci-vm"))

    def test_busy_lock(self):
        self.scenario["busy"] = True
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 75)
        self.assertEqual(value["infra"], "unavailable")
        self.assertEqual(value["reason"], "heavy_lock_busy")
        self.assertFalse(self.events("remote-run"))
        self.assertEqual([e["args"] for e in self.events("ci-vm")], [["start","--provision-only"]])

    def test_preflight_release_and_lease_transfer(self):
        self.assertEqual(self.run_adapter(["--preflight", self.args[1]])[0].returncode, 0)
        self.assertTrue((self.root / "running").exists())
        self.assertEqual(len(list((self.root / "state").glob("vm-*.json"))), 1)
        self.assertFalse(self.events("checker"))
        self.assertEqual(self.run_adapter()[0].returncode, 0)
        self.assertFalse((self.root / "running").exists())
        self.assertEqual(self.run_adapter(["--preflight", self.args[1]])[0].returncode, 0)
        self.assertEqual(self.run_adapter(["--release"])[0].returncode, 0)
        self.assertFalse((self.root / "running").exists())
        self.assertFalse(list((self.root / "state").glob("vm-*.json")))
        self.assertFalse(Path(self.config["demand_stamp"]).exists())

    def test_head_mismatch(self):
        self.scenario["head_mismatch"] = True
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 75)
        self.assertFalse(value["ok"])
        self.assertFalse(self.events("checker"))
        self.assertFalse(list((self.home / "cd-acceptance").glob("run-*")))

    def test_missing_commit(self):
        self.args[0] = "a" * 40
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 75)
        self.assertFalse(value["ok"])
        self.assertFalse(self.events("remote-run"))

    def test_ssh_start_and_probe_failures(self):
        for key in ("ssh_fail", "start_fail", "probe_fail"):
            self.scenario = {key:True}
            result, value = self.run_adapter()
            self.assertEqual(result.returncode, 75, key)
            self.assertEqual(value["infra"], "unavailable")

    def test_missing_json_fails_closed(self):
        self.scenario["no_json"] = True
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 1)
        self.assertFalse(value["ok"])

    def test_duplicate_checker_keys_fail_closed(self):
        self.scenario["duplicate_json"] = True
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 1)
        self.assertFalse(value["ok"])

    def test_real_red_exit_forwarded(self):
        self.scenario["red"] = True
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(value, {"schema":"hausnetz.acceptance.v1", "ok":False})
        # Feed the actual guest/adapter result into the controller classifier.
        from orchestrate import acceptance
        config = dict(self.config, acceptance_command=[str(self.path), "{trusted_rev}", "{url}",
                      "{version}", "{caps_sha256}"], state_file=str(self.root / "controller.json"))
        pending = {"run_id": "a" * 32, "trusted_hausnetz_rev": self.rev,
                   "expected_version": self.args[2], "manifest_sha256": self.args[3]}
        with mock.patch("orchestrate.run", return_value=(result.stdout, result.returncode)):
            self.assertEqual(acceptance(config, pending), "fail")

    def test_checker_status_survives_colima_exit_collapse(self):
        self.scenario.update(red=True, checker_exit=42)
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 1)
        self.assertFalse(value["ok"])

    def test_sigterm_remote_kill_and_stop(self):
        self.scenario["hang"] = True
        self.save()
        process = subprocess.Popen([sys.executable, "-B", str(self.path), *self.args],
                                   env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   start_new_session=True)
        self.children.append(process)
        deadline = time.monotonic() + 5
        while not (self.root / "checker-pid").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue((self.root / "checker-pid").exists())
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=3)
        self.assertNotEqual(process.returncode, 0, stderr)
        self.assertEqual(len(stdout.splitlines()), 1)
        self.assertTrue(self.events("remote-kill"))
        deadline = time.monotonic() + 3
        while (self.root / "running").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse((self.root / "running").exists())
        pid = int((self.root / "checker-pid").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_setup_expiry_returns_infra_before_slow_vm_stop(self):
        self.config["budget"] = 0.8
        self.scenario.update(setup_hang=True, stop_delay=1.5)
        started = time.monotonic()
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 75)
        self.assertEqual(value["infra"], "unavailable")
        self.assertLess(time.monotonic() - started, 1.9)
        self.assertTrue(self.events("remote-kill"))
        deadline = time.monotonic() + 4
        while (self.root / "running").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse((self.root / "running").exists())

    def test_sigterm_during_stop_still_emits_json_and_releases(self):
        self.scenario["stop_delay"] = 2
        self.save()
        process = subprocess.Popen([sys.executable, "-B", str(self.path), *self.args],
                                   env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   start_new_session=True)
        self.children.append(process)
        deadline = time.monotonic() + 5
        while not any(e["args"] == ["stop"] for e in self.events("ci-vm")) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(any(e["args"] == ["stop"] for e in self.events("ci-vm")))
        self.scenario["stop_delay"] = 0
        self.save()
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=3)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual(len(stdout.splitlines()), 1)
        self.assertTrue(json.loads(stdout)["ok"])
        deadline = time.monotonic() + 3
        while (self.root / "running").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse((self.root / "running").exists())

    def test_checker_timeout_is_fail(self):
        self.config["timeout"] = 0.1
        self.scenario["hang"] = True
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(value["reason"], "checker_timeout")
        self.assertNotIn("infra", value)

    def test_slow_setup_preserves_full_checker_budget(self):
        code = (self.root / "guest.py").read_text().split('if __name__ == "__main__":')[0]
        namespace = {"__name__":"fixture"}
        exec(compile(code, "guest", "exec"), namespace)
        # 91 of the 100 seconds are spent on setup. The 5-second checker and
        # its 5-second exit margin no longer fit, so no marker may be emitted.
        clock = mock.Mock()
        clock.time.return_value = 1000
        clock.monotonic.side_effect = [2000, 2091]
        namespace["time"] = clock
        argv = ["guest", "run", "a" * 32, *self.args, "5", "100"]
        with mock.patch.dict(os.environ, self.env), mock.patch.object(sys, "argv", argv), \
                mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(b"bundle"))), \
                mock.patch.object(sys, "stdout", io.StringIO()) as output, \
                mock.patch.object(sys, "__stdout__", io.StringIO()) as transport, \
                mock.patch("subprocess.check_output", side_effect=[self.rev + " refs/heads/trusted", "", "", self.rev, ""]), \
                mock.patch("subprocess.Popen") as spawn, mock.patch("os.killpg"):
            spawn.return_value.pid = 2147483647
            status = namespace["main"]()
        self.assertEqual(status, 75)
        self.assertEqual(json.loads(output.getvalue())["reason"], "budget_refused")
        spawn.assert_not_called()
        self.assertEqual(transport.getvalue(), "")

    def guest_budget(self, remaining, *, elapsed=0, wall=1000, timeout=5):
        code = (SOURCE / "acceptance-guest.py").read_text().split('if __name__ == "__main__":')[0]
        namespace = {"__name__": "fixture"}
        exec(compile(code, "guest", "exec"), namespace)
        clock = mock.Mock()
        clock.time.return_value = wall
        clock.monotonic.side_effect = [2000, 2000 + elapsed]
        namespace.update(time=clock, HOME=self.home, PATH=str(self.bin) + ":/usr/bin:/bin",
                         group_record=mock.Mock(return_value="fixture"), kill_group=mock.Mock())
        argv = ["guest", "run", "a" * 32, *self.args, str(timeout), str(remaining)]
        with mock.patch.dict(os.environ, self.env), mock.patch.object(sys, "argv", argv), \
                mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(b"bundle"))), \
                mock.patch.object(sys, "stdout", io.StringIO()) as output, \
                mock.patch.object(sys, "__stdout__", io.StringIO()), \
                mock.patch("subprocess.check_output", side_effect=[self.rev + " refs/heads/trusted", "", "", self.rev, ""]) as git, \
                mock.patch("subprocess.Popen") as spawn:
            spawn.return_value.pid = 2147483647
            spawn.return_value.returncode = 0
            spawn.return_value.communicate.return_value = ('{"schema":"hausnetz.acceptance.v1","ok":true}', None)
            status = namespace["main"]()
        return status, json.loads(output.getvalue()), spawn, git

    def test_guest_clock_skew_preserves_budget(self):
        for wall in (1700000000 - 3600, 1700000000 + 3600):
            for elapsed, expected in ((4, 0), (6, 75)):
                with self.subTest(wall=wall, elapsed=elapsed):
                    status, value, spawn, _ = self.guest_budget(100, elapsed=elapsed, wall=wall, timeout=90)
                    self.assertEqual(status, expected)
                    if expected:
                        self.assertEqual(value["reason"], "budget_refused")
                        spawn.assert_not_called()
                    else:
                        self.assertTrue(value["ok"])
                        spawn.return_value.communicate.assert_called_once_with(timeout=90)

    def test_guest_invalid_budgets_refused_before_materialization(self):
        for remaining in ("invalid", "nan", "inf", "-inf", 0, -1, 600.01, 1700000000):
            with self.subTest(remaining=remaining):
                status, value, spawn, git = self.guest_budget(remaining)
                self.assertEqual(status, 75)
                self.assertEqual(value["reason"], "budget_refused")
                self.assertEqual(value["infra"], "unavailable")
                spawn.assert_not_called()
                git.assert_not_called()
        status, value, _, _ = self.guest_budget(600)
        self.assertEqual((status, value["ok"]), (0, True))

    def test_adapter_handoff_remaining_seconds_and_cap(self):
        self.config["budget"] = 100
        for remaining, expected in ((30, 30), (200, 100)):
            with self.subTest(remaining=remaining):
                adapter = self.adapter()
                clock = mock.Mock()
                clock.monotonic.return_value = 100
                clock.time.return_value = 1700000000
                command = adapter.command
                sent = []
                def transport(argv, **kwargs):
                    if argv[0] == self.config["colima"]:
                        sent.append(float(argv[-1]))
                        return 0, json.dumps({"schema": "hausnetz-cd.acceptance-transport.v1", "exit_status": 0,
                                              "result": {"schema": "hausnetz.acceptance.v1", "ok": True}})
                    return command(argv, **kwargs)
                def ready():
                    adapter.deadline = 100 + remaining
                with mock.patch.dict(adapter.run.__globals__, time=clock), \
                        mock.patch.object(adapter, "ready", side_effect=ready), \
                        mock.patch.object(adapter, "command", side_effect=transport):
                    rc, value = adapter.run(self.args)
                self.assertEqual((rc, value["ok"]), (0, True))
                self.assertEqual(sent, [expected])

    def test_adapter_invalid_remaining_budget_refused(self):
        for remaining in (0, -1, float("nan"), float("inf")):
            with self.subTest(remaining=remaining):
                adapter = self.adapter()
                command = adapter.command
                sent = []
                def transport(argv, **kwargs):
                    if "bundle" in argv and "list-heads" in argv:
                        # Expire only after local bundle creation, immediately
                        # before the real handoff validation.
                        result = command(argv, **kwargs)
                        adapter.deadline = time.monotonic() + remaining
                        return result
                    if argv[0] == self.config["colima"] and "run" in argv:
                        sent.append(argv)
                    return command(argv, **kwargs)
                with mock.patch.object(adapter, "ready"), \
                        mock.patch.object(adapter, "command", side_effect=transport):
                    with self.assertRaisesRegex(adapter.run.__globals__["Unavailable"], "budget_refused"):
                        adapter.run(self.args)
                self.assertEqual(len(sent), 0)

    def test_budget_refused_reason_crosses_transport(self):
        self.config["budget"] = 8  # Cannot fit the five-second checker plus grace.
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(value["reason"], "budget_refused")
        self.assertEqual(value["infra"], "unavailable")
        self.assertFalse(self.events("checker"))
        self.assertFalse(self.events("remote-kill"))

    def test_group_id_boundary(self):
        class IntSubclass(int):
            pass
        with mock.patch("os.killpg") as send:
            for pgid in (0, 1, -1, True, IntSubclass(2147483647), mock.MagicMock()):
                self.assertIsInstance(process_groups.kill_group(pgid, signal.SIGKILL), str)
                send.assert_not_called()
            self.assertIsNone(process_groups.kill_group(2147483647, signal.SIGTERM))
            send.assert_called_once_with(2147483647, signal.SIGTERM)
        # Exercise a real, owned fixture group with signal zero only.
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"],
                                 start_new_session=True)
        self.children.append(child)
        self.assertIsNone(process_groups.kill_group(child.pid, 0))
        # Preserve the syscall's liveness exception for existing callers.
        with mock.patch("os.killpg", side_effect=ProcessLookupError):
            with self.assertRaises(ProcessLookupError):
                process_groups.kill_group(2147483647, 0)

    def proc_stat(self, pgid=2147483647, *, group=None, session=None, start=98765):
        root = self.root / "proc"
        path = root / str(pgid)
        path.mkdir(parents=True, exist_ok=True)
        # Include ')' and spaces in comm to exercise Linux stat parsing.
        fields = ["S", "2", str(pgid if group is None else group),
                  str(pgid if session is None else session), *(["0"] * 15), str(start)]
        (path / "stat").write_text(f"{pgid} (checker ) name) " + " ".join(fields))
        return root

    def test_group_identity_boundary(self):
        root = self.proc_stat()
        self.assertEqual(process_groups.group_identity(2147483647, proc_root=root), 98765)
        with mock.patch("os.killpg") as send:
            self.assertIsNone(process_groups.kill_group(2147483647, 0, identity=98765, proc_root=root))
            send.assert_called_once_with(2147483647, 0)
            send.reset_mock()
            for identity in (98764, 0, True, "98765", mock.MagicMock()):
                self.assertEqual(process_groups.kill_group(2147483647, signal.SIGKILL,
                                 identity=identity, proc_root=root), "group_identity_mismatch")
                send.assert_not_called()
            for changes in ({"group": 2}, {"session": 2}, {"start": 0}):
                self.proc_stat(**changes)
                self.assertEqual(process_groups.kill_group(2147483647, signal.SIGKILL,
                                 identity=98765, proc_root=root), "group_identity_mismatch")
                send.assert_not_called()
            for data in ("", "garbage", "424243 (wrong pid) S 2 2147483647 2147483647"):
                (root / "2147483647/stat").write_text(data)
                self.assertIsNone(process_groups.group_identity(2147483647, proc_root=root))
            self.assertEqual(process_groups.kill_group(2147483647, signal.SIGKILL,
                             identity=98765, proc_root=self.root / "missing-proc"),
                             "group_identity_mismatch")
            send.assert_not_called()
            with mock.patch.object(process_groups, "group_identity", return_value=None):
                with self.assertRaisesRegex(RuntimeError, "group_identity_unverifiable"):
                    process_groups.group_record(2147483647)
            send.assert_not_called()

    def test_cancel_file_requires_live_identity(self):
        code = (self.root / "guest.py").read_text().split('if __name__ == "__main__":')[0]
        namespace = {"__name__": "fixture"}
        exec(compile(code, "guest", "exec"), namespace)
        work = self.home / "cd-acceptance" / ("run-" + "a" * 32)
        work.mkdir(parents=True)
        path = work / "pgid"
        root = self.proc_stat()
        real_identity = process_groups.group_identity
        def identity(pgid, **_kwargs):
            return real_identity(pgid, proc_root=root)
        argv = ["guest", "kill", "a" * 32]
        with mock.patch.object(sys, "argv", argv), mock.patch.dict(os.environ), \
                mock.patch("os.killpg") as send, \
                mock.patch.object(process_groups, "group_identity", side_effect=identity):
            # Legacy, corrupt and broadcast records never reach the syscall.
            for data in ("1", "", "0", "garbage", "-1", "2147483647",
                         "hausnetz-cd.pgid.v1 1 98765\n",
                         "hausnetz-cd.pgid.v1 0 98765\n",
                         "hausnetz-cd.pgid.v1 2147483647 98765\nextra",
                         "hausnetz-cd.pgid.v1 2147483647 98764\n"):
                path.write_text(data)
                self.assertEqual(namespace["main"](), 0)
                send.assert_not_called()
            path.write_bytes(b"\xff")
            self.assertEqual(namespace["main"](), 0)
            send.assert_not_called()
            record = process_groups.group_record(2147483647)
            self.assertEqual(record, "hausnetz-cd.pgid.v1 2147483647 98765\n")
            namespace["atomic"](path, record)
            self.assertEqual(path.read_text(), record)
            self.assertEqual(namespace["main"](), 0)
            send.assert_called_once_with(2147483647, signal.SIGKILL)
            send.reset_mock()
            (root / "2147483647/stat").unlink()
            self.assertEqual(namespace["main"](), 0)
            send.assert_not_called()

    def test_spawn_publishes_identity_atomically(self):
        code = (self.root / "guest.py").read_text().split('if __name__ == "__main__":')[0]
        namespace = {"__name__": "fixture"}
        exec(compile(code, "guest", "exec"), namespace)
        process = mock.Mock(pid=2147483647, returncode=0)
        process.communicate.return_value = ('{"schema":"hausnetz.acceptance.v1","ok":true}', None)
        published = []
        real_atomic = namespace["atomic"]
        def publish(path, value):
            real_atomic(path, value)
            if path.name == "pgid":
                published.append(path.read_text())
        namespace["atomic"] = publish
        argv = ["guest", "run", "a" * 32, *self.args, "5", "100"]
        root = self.proc_stat()
        real_identity = process_groups.group_identity
        with mock.patch.dict(os.environ), mock.patch.object(sys, "argv", argv), \
                mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(b"bundle"))), \
                mock.patch.object(sys, "stdout", io.StringIO()), \
                mock.patch.object(sys, "__stdout__", io.StringIO()), \
                mock.patch("subprocess.check_output", side_effect=[self.rev + " refs/heads/trusted", "", "", self.rev, ""]), \
                mock.patch("subprocess.Popen", return_value=process), \
                mock.patch("os.getpgid", return_value=2147483647), \
                mock.patch("os.getsid", return_value=2147483647), \
                mock.patch("os.killpg") as send, \
                mock.patch.object(process_groups, "group_identity",
                                  side_effect=lambda pgid: real_identity(pgid, proc_root=root)):
            self.assertEqual(namespace["main"](), 0)
        self.assertEqual(published, ["hausnetz-cd.pgid.v1 2147483647 98765\n"])
        send.assert_called_once_with(2147483647, signal.SIGKILL)

    def test_no_bare_group_signals(self):
        for path in SOURCE.rglob("*.py"):
            self.assertEqual(bare_group_signals(path.read_text(), path.name), [], str(path))
        for path in (REPO / "tests").rglob("*.py"):
            self.assertEqual(bare_group_signals(path.read_text(), path.name), [], str(path))
        for code in (
            "os.killpg(pgid, sig)", "x.killpg(pgid, sig)",
            "from os import killpg as send; send(pgid, sig)",
            "import os as o; o.killpg(pgid, sig)",
            "k = os.killpg", "k = x.killpg", 'getattr(os, "killpg")',
            "import posix; posix.killpg(pgid, sig)",
            "signal.pidfd_send_signal(fd, sig)",
            "from signal import pidfd_send_signal as send",
            'getattr(signal, "pidfd_send_signal")',
            "os.kill(-pgid, sig)", "os.kill(0, sig)", "os.kill(-1, sig)",
            "os.kill(10 - 11, sig)", "pid = 2 - 3; os.kill(pid, sig)",
            "import os as o; o.kill(2 * -3, sig)",
            "from posix import kill as send; send(0 - pgid, sig)",
            "os.kill(-abs(pgid), sig)",
        ):
            with self.subTest(code=code):
                self.assertTrue(bare_group_signals(code, "fixture.py"), code)
        # Exceptions are scoped to a named test and an explicit Popen handle's
        # .pid; replacing that expression with a file-derived int is rejected.
        allowed = "def test_release_detached_from_controller_timeout():\n    os.killpg(controller.pid, sig)"
        self.assertEqual(bare_group_signals(allowed, "test_hausnetz_cd.py"), [])
        self.assertTrue(bare_group_signals(allowed.replace("controller.pid", "int(path.read_text())"),
                                          "test_hausnetz_cd.py"))
        self.assertTrue(bare_group_signals(allowed, "fixture.py"))

    @unittest.skipUnless(sys.platform == "linux", "real /proc identity parsing requires Linux")
    def test_real_linux_group_identity(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"],
                                 start_new_session=True)
        self.children.append(child)
        start = process_groups.group_identity(child.pid)
        self.assertIs(type(start), int)
        self.assertGreater(start, 0)

    def test_guest_helper_marker_must_occur_once(self):
        namespace = {"__name__": "fixture", "__file__": str(self.path)}
        code = self.path.read_text().split('if __name__ == "__main__":')[0]
        exec(compile(code, "adapter", "exec"), namespace)
        path = self.root / "guest.py"
        original = path.read_text()
        marker = "from process_groups import group_record, kill_group, parse_group_record"
        for text in (original.replace(marker, ""), original + "\n" + marker):
            with self.subTest(count=text.count(marker)):
                path.write_text(text)
                with self.assertRaisesRegex(RuntimeError, "guest_helper_marker_count"):
                    namespace["Adapter"](self.config)
        path.write_text(original)
        self.assertNotIn(marker, namespace["Adapter"](self.config).guest)

    def test_guest_helper_is_self_contained(self):
        namespace = {"__name__": "fixture", "__file__": str(self.path)}
        code = self.path.read_text().split('if __name__ == "__main__":')[0]
        exec(compile(code, "adapter", "exec"), namespace)
        guest = namespace["Adapter"](self.config).guest
        # -I excludes PYTHONPATH and the working directory: the VM receives
        # only this command string, with no installed process_groups module.
        result = subprocess.run([sys.executable, "-I", "-B", "-c", guest, "kill", "a" * 32],
                                cwd=self.root, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_exited_checker_leader_still_kills_descendants(self):
        self.scenario["orphan_after_exit"] = True
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(value["ok"])
        pid = int((self.root / "orphan-pid").read_text())
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.02)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_transport_expiry_after_start_is_fail(self):
        self.config["budget"] = 1.2
        self.scenario["transport_hang_after_start"] = True
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(value["reason"], "checker_timeout")
        self.assertNotIn("infra", value)

    def test_post_start_timeout_survives_transport_cleanup_error(self):
        namespace = {"__name__":"fixture", "__file__":str(self.path)}
        source = self.path.read_text().split('if __name__ == "__main__":')[0]
        with mock.patch.object(sys, "path", [str(SOURCE), *sys.path]):
            exec(compile(source, "adapter", "exec"), namespace)
        adapter = namespace["Adapter"](self.config)
        process = mock.MagicMock()
        process.pid = 2147483647
        process.poll.return_value = None
        process.communicate.side_effect = subprocess.TimeoutExpired(
            "fixture", 1, output=b'{"schema": "hausnetz-cd.checker-started.v1"}\n')
        error = None
        with mock.patch("subprocess.Popen", return_value=process), \
                mock.patch("os.killpg", side_effect=ProcessLookupError), mock.patch("sys.stderr") as stderr:
            try:
                adapter.command(["fixture"], checker_transport=True)
            except BaseException as exc:
                error = exc
        self.assertIsInstance(error, namespace["CheckerTimeout"])
        self.assertIsNone(adapter.process)
        self.assertTrue(stderr.write.called)

    def test_checker_75_is_fail(self):
        self.scenario.update(checker_exit=75, red=True)
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("infra", value)

    def test_cleanup_errors_preserve_verdict(self):
        guest = self.root / "guest.py"
        guest.write_text(guest.read_text().replace('shutil.rmtree(work)',
                         '(_ for _ in ()).throw(OSError("fixture cleanup"))'))
        for red, code in ((False, 0), (True, 1)):
            self.scenario["red"] = red
            result, value = self.run_adapter()
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertEqual(value["ok"], not red)
            self.assertIn("directory cleanup failed", result.stderr)

    def test_second_communicate_error_preserves_timeout(self):
        guest = self.root / "guest.py"
        guest.write_text(guest.read_text().replace('child.communicate(timeout=1)',
                         '(_ for _ in ()).throw(subprocess.TimeoutExpired("fixture", 1))'))
        self.config["timeout"] = 0.1
        self.scenario["hang"] = True
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(value["reason"], "checker_timeout")
        self.assertNotIn("infra", value)

    def test_dirty_checkout_refuses_before_checker(self):
        self.scenario["dirty"] = True
        result, value = self.run_adapter()
        self.assertEqual(result.returncode, 75)
        self.assertFalse(self.events("checker"))

    def test_git_ignores_shared_config(self):
        result, _ = self.run_adapter()
        self.assertEqual(result.returncode, 0)
        for event in self.events("guest-git"):
            self.assertEqual(event["global_config"], "/dev/null")
            self.assertEqual(event["nosystem"], "1")
            self.assertEqual(event["args"][:4], ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"])
        self.assertTrue(self.events("guest-git"))

    def test_lease_retains_dispatcher_drain(self):
        result, _ = self.run_adapter(["--preflight", self.args[1]])
        self.assertEqual(result.returncode, 0)
        self.assertTrue(Path(self.config["demand_stamp"]).exists())
        source = (REPO / "modules/ci-vm/files/dispatcher.sh").read_text()
        active = source[source.index("acceptance_active() {"):source.index("worker_cap_reached() {")]
        stop = source[source.index("stop_if_idle() {"):source.index("vm_status() {")]
        script = ('state=$1\nlog() { :; }\nworker_cap_reached() { return 1; }\n'
                  'guest_status() { echo drained; }\nstop_now() { echo stopped; }\n'
                  + active + stop + 'local_worker_active || exit 2\nstop_if_idle fixture; test "$?" = 3\n')
        checked = subprocess.run(["/bin/bash", "-c", script, "fixture", str(Path(self.config["demand_stamp"]).parent)],
                                 capture_output=True, text=True)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertNotIn("stopped", checked.stdout)
        self.assertEqual(self.run_adapter()[0].returncode, 0)
        self.assertTrue(self.events("checker")[0]["demand"])
        self.assertFalse(Path(self.config["demand_stamp"]).exists())

    def test_preflight_has_no_system_just_probe(self):
        result, _ = self.run_adapter(["--preflight", self.args[1]])
        self.assertEqual(result.returncode, 0)
        probe = self.events("probe")[0]["args"][-1]
        self.assertIn("command -v nix", probe)
        self.assertNotIn("command -v just", probe)
        self.run_adapter(["--release"])

    def test_prune_only_owned_directories(self):
        root = self.home / "cd-acceptance"
        root.mkdir()
        unrelated = root / "keep-me"
        unrelated.mkdir()
        for index in range(7):
            (root / ("run-" + format(index,"032x"))).mkdir()
        (root / ("run-" + "f"*32)).symlink_to(unrelated, target_is_directory=True)
        # Run the production pruning function against this fixture's root.
        code = (self.root / "guest.py").read_text().split('if __name__ == "__main__":')[0]
        namespace = {"__name__":"fixture"}
        exec(compile(code, "guest", "exec"), namespace)
        namespace["prune"](root)
        self.assertEqual(len([p for p in root.glob("run-*") if not p.is_symlink()]), 3)
        self.assertTrue(unrelated.exists())
        self.assertTrue((root / ("run-" + "f"*32)).is_symlink())

    def test_prune_dead_legacy_live_and_corrupt_records(self):
        code = (SOURCE / "acceptance-guest.py").read_text().split('if __name__ == "__main__":')[0]
        namespace = {"__name__": "fixture"}
        exec(compile(code, "guest", "exec"), namespace)
        # No /proc entry for these records: identity must not gate signal zero.
        cases = (
            (b"hausnetz-cd.pgid.v1 2147483647 98765\n", ProcessLookupError, False, True),
            (b"2147483647\n", ProcessLookupError, False, True),
            (b"hausnetz-cd.pgid.v1 2147483647 damaged\n", ProcessLookupError, False, True),
            (b"hausnetz-cd.pgid.v1 2147483647 98765\n", None, True, True),
            (b"2147483647\n", PermissionError, True, True),
            (b"9" * 100, OverflowError, False, True),
            (b"garbage", None, False, False),
            (b"\xff", None, False, False),
            (b"0", None, False, False),
            (b"1", None, False, False),
            (b"-1", None, False, False),
            (b"hausnetz-cd.pgid.v1 1 damaged\n", None, False, False),
        )
        for index, (record, failure, retained, probed) in enumerate(cases):
            with self.subTest(record=record, failure=failure):
                root = self.root / ("residue-" + str(index))
                root.mkdir()
                old = root / ("run-" + "a" * 32)
                old.mkdir()
                (old / "pgid").write_bytes(record)
                os.utime(old, (100, 100))
                recent = []
                for token in range(3):
                    path = root / ("run-" + format(token, "032x"))
                    path.mkdir()
                    (path / "pgid").write_text("garbage")
                    os.utime(path, (200 + token, 200 + token))
                    recent.append(path)
                with mock.patch("os.killpg", side_effect=failure) as send:
                    namespace["prune"](root)
                    if probed:
                        candidate = record.split()[1] if record.startswith(b"hausnetz-cd.pgid.v1 ") else record
                        send.assert_called_once_with(int(candidate), 0)
                    else:
                        send.assert_not_called()
                self.assertEqual(old.exists(), retained)
                self.assertTrue(all(path.exists() for path in recent))

    def test_prune_keeps_locked_corrupt_residue(self):
        import fcntl
        code = (SOURCE / "acceptance-guest.py").read_text().split('if __name__ == "__main__":')[0]
        namespace = {"__name__": "fixture"}
        exec(compile(code, "guest", "exec"), namespace)
        root = self.root / "locked-residue"
        root.mkdir()
        for token in range(4):
            path = root / ("run-" + format(token, "032x"))
            path.mkdir()
            (path / "pgid").write_text("garbage")
            (path / "control.lock").touch()
            os.utime(path, (100 + token, 100 + token))
        old = root / ("run-" + "0" * 32)
        with (old / "control.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with mock.patch("os.killpg") as send:
                namespace["prune"](root)
                send.assert_not_called()
        self.assertEqual(len(list(root.iterdir())), 4)


def mutants():
    cases = [
        ("remaining handoff over-generous", "acceptance-adapter.py", 'str(remaining)), stdin=data,', 'str(remaining + 1)), stdin=data,', "test_adapter_handoff_remaining_seconds_and_cap", 1),
        ("absolute wall-clock handoff", "acceptance-adapter.py", 'str(remaining)), stdin=data,', 'str(time.time() + remaining)), stdin=data,', "test_adapter_handoff_remaining_seconds_and_cap", 1),
        ("remaining cap removed", "acceptance-adapter.py", 'remaining = min(remaining, budget)', 'remaining = remaining', "test_adapter_handoff_remaining_seconds_and_cap", 1),
        ("nonpositive adapter budget accepted", "acceptance-adapter.py", 'or remaining <= 0 or budget <= 0', 'or budget <= 0', "test_adapter_invalid_remaining_budget_refused", 1),
        ("nonfinite adapter budget accepted", "acceptance-adapter.py", 'not math.isfinite(remaining) or ', '', "test_adapter_invalid_remaining_budget_refused", 1),
        ("nonpositive guest budget accepted", "acceptance-guest.py", 'not 0 < remaining <= MAX_REMAINING_SECONDS', 'remaining > MAX_REMAINING_SECONDS', "test_guest_invalid_budgets_refused_before_materialization", 1),
        ("absolute guest budget accepted", "acceptance-guest.py", 'not 0 < remaining <= MAX_REMAINING_SECONDS', 'remaining <= 0', "test_guest_invalid_budgets_refused_before_materialization", 1),
        ("guest clock affects budget", "acceptance-guest.py", 'deadline = time.monotonic() + remaining', 'deadline = time.monotonic() + remaining + 1700000000 - time.time()', "test_guest_clock_skew_preserves_budget", 1),
        ("budget refusal reason lost", "acceptance-adapter.py", 'if infra is not None and infra.get("reason") == "budget_refused":', 'if False:', "test_budget_refused_reason_crosses_transport", 1),
        ("guest curl config enabled", "acceptance-adapter.py", '"/usr/bin/curl", "-q",', '"/usr/bin/curl",', "test_guest_url_is_one_argument", 1),
        ("guest GET removed", "acceptance-adapter.py", 'rc, _ = self.command([self.config["colima"], "--profile", "ci", "ssh", "--", *url_probe], timeout=10)', 'rc = 0', "test_guest_url_preflight", 1),
        ("guest URL argv rejoined", "acceptance-adapter.py", '"ssh", "--", *url_probe]', '"ssh", "--", __import__("shlex").join(url_probe)]', "test_guest_url_is_one_argument", 1),
        ("guest URL failure passes", "acceptance-adapter.py", 'raise Unavailable("guest_url_unreachable")', 'rc = 0 #', "test_guest_url_preflight", 2),
        ("SSH argv rejoined", "acceptance-adapter.py", '"ssh", "--", *remote]', '"ssh", "--", __import__("shlex").join(remote)]', "test_ssh_argv_round_trip", 1),
        ("readiness argv rejoined", "acceptance-adapter.py", '"ssh", "--", *probe]', '"ssh", "--", __import__("shlex").join(probe)]', "test_preflight_release_and_lease_transfer", 1),
        ("checker argv rejoined", "acceptance-adapter.py", '"ssh", "--", *remote]', '"ssh", "--", *([__import__("shlex").join(remote)] if mode == "run" else remote)]', "test_stopped_vm_bundle_and_single_json", 1),
        ("cancel argv rejoined", "acceptance-adapter.py", '"ssh", "--", *remote]', '"ssh", "--", *([__import__("shlex").join(remote)] if mode == "kill" else remote)]', "test_sigterm_remote_kill_and_stop", 1),
        ("leader process group equality", "process_groups.py", ' or int(fields[2]) != pgid', '', "test_group_identity_boundary", 1),
        ("leader session equality", "process_groups.py", ' or int(fields[3]) != pgid', '', "test_group_identity_boundary", 1),
        ("group id > 1", "process_groups.py", 'elif pgid <= 1:', 'elif False:', "test_group_id_boundary", 1),
        ("exact group int type", "process_groups.py", 'if type(pgid) is not int:\n        reason = "invalid_group_type"', 'if False:\n        reason = "invalid_group_type"', "test_group_id_boundary", 1),
        ("persisted group identity", "process_groups.py", 'elif identity is not None and (', 'elif False and (', "test_cancel_file_requires_live_identity", 1),
        ("full checker budget after setup", "acceptance-guest.py", 'if deadline - time.monotonic() < timeout + 5:', 'if False:', "test_slow_setup_preserves_full_checker_budget", 1),
        ("exited leader group cleanup", "acceptance-guest.py", 'if child is not None:\n            try:\n                try:\n                    kill_group(child.pid, signal.SIGKILL)', 'if child is not None:\n            try:\n                try:\n                    if child.poll() is None:\n                        kill_group(child.pid, signal.SIGKILL)', "test_exited_checker_leader_still_kills_descendants", 1),
        ("post-start timeout cleanup preserves FAIL", "acceptance-adapter.py", 'except (OSError, subprocess.SubprocessError):', 'except ():', "test_post_start_timeout_survives_transport_cleanup_error", 1),
        ("VM ownership", "acceptance-adapter.py", 'if markers:', 'if True:', "test_running_vm_not_owned", 1),
        ("OPS811 bare 69 counts", "acceptance-guest.py", 'if value is None:\n        return 1', 'if value is None:\n        return code', "test_v2_status_table", 1),
        ("OPS811 69 without ok false", "acceptance-guest.py", 'and ok is False and', 'and', "test_v2_status_table", 1),
        ("OPS811 69 without its outcome", "acceptance-guest.py", ' and outcome == "not-reached":', ':', "test_v2_status_table", 1),
        ("OPS811 not-reached without 69", "acceptance-guest.py", 'if code == EXIT_NOT_REACHED and', 'if', "test_v2_status_table", 1),
        ("OPS811 pass without its outcome", "acceptance-guest.py", ' and outcome == "pass" else 1', ' else 1', "test_v2_status_table", 1),
        ("OPS811 other schema accepted", "acceptance-guest.py", 'if value is not None and value["schema"] != schema:', 'if False:', "test_v2_result_crosses_the_transport", 1),
        ("OPS811 earlier PASS outlives another schema", "acceptance-guest.py", 'isinstance(candidate, dict) and "schema" in candidate:', 'isinstance(candidate, dict) and candidate.get("schema") == schema:', "test_last_result_decides", 1),
        ("OPS811 earlier PASS outlives an unreadable object", "acceptance-guest.py", 'candidate = {"schema": None} if names_schema else None', 'candidate = None', "test_last_result_decides", 1),
        ("OPS811 earlier PASS outlives a result over several lines", "acceptance-guest.py", """head.startswith(("{", '"schema"'))""", 'head.startswith("{")', "test_last_result_decides", 1),
        ("OPS811 output over several lines refuses a valid PASS", "acceptance-guest.py", """ and '"schema"' in head""", "", "test_last_result_decides", 1),
        ("OPS811 v2 asked of every revision", "acceptance-guest.py", 'if listed.is_file() and SCHEMA_V2.encode() in listed.read_bytes().split(b"\\n")', 'if True', "test_v2_only_when_the_trusted_revision_lists_it", 1),
        ("OPS811 schema matched by substring", "acceptance-guest.py", 'listed.read_bytes().split(b"\\n")', 'listed.read_bytes()', "test_v2_only_when_the_trusted_revision_lists_it", 1),
        ("OPS811 not-reached stays FAIL", "acceptance-adapter.py", 'if rc == 69:', 'if False:', "test_v2_result_crosses_the_transport", 1),
        ("OPS806 missing checker commit unnamed", "acceptance-adapter.py", 'if rc == 1:', 'if False:', "test_missing_checker_commit_is_named", 1),
        ("candidate exclusion", "acceptance-adapter.py", 'rev + ":refs/heads/trusted"', '"HEAD:refs/heads/trusted"', "test_stopped_vm_bundle_and_single_json", 1),
        ("transport 75 mapping", "acceptance-adapter.py", 'if rc == 75:', 'if False:', "test_head_mismatch", 2),
        ("post-start timeout becomes infra", "acceptance-adapter.py", 'rc, value = 1, error("checker_timeout", infra=False)', 'rc, value = 75, error("checker_timeout")', "test_transport_expiry_after_start_is_fail", 1),
        ("checker timeout becomes infra", "acceptance-guest.py", '"reason": "checker_timeout"}))\n                return 1', '"reason": "checker_timeout"}))\n                return 75', "test_checker_timeout_is_fail", 1),
        ("clean worktree check", "acceptance-guest.py", 'if git("-C", checkout, "status", "--porcelain"):', 'if False:', "test_dirty_checkout_refuses_before_checker", 1),
        ("URL check", "acceptance-adapter.py", 'if args[1] != config["acceptance_url"]:', 'if False:', "test_arguments", 2),
        ("HEAD verification", "acceptance-guest.py", 'if git("-C", checkout, "rev-parse", "HEAD") != rev:', 'if False:', "test_head_mismatch", 1),
        ("lock busy fail closed", "acceptance-adapter.py", 'raise Unavailable("heavy_lock_busy")', 'rc = 0', "test_busy_lock", 1),
        ("single JSON", "acceptance-adapter.py", 'print(json.dumps(value, allow_nan=False))', 'print(json.dumps(value)); print(json.dumps(value))', "test_stopped_vm_bundle_and_single_json", 1),
        ("SIGTERM remote kill", "acceptance-adapter.py", 'self.command(self.ssh("kill"), timeout=1)', 'None', "test_sigterm_remote_kill_and_stop", 1),
    ]
    for name, filename, before, after, test, count in cases:
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="t125-adapter-", dir="/tmp") as tmp:
            source = Path(tmp)
            for path in SOURCE.glob("*.py"):
                shutil.copyfile(path, source / path.name)
            path = source / filename
            code = path.read_text()
            if code.count(before) != count:
                raise AssertionError("mutant no longer matches: " + name)
            compile(code.replace(before, after), str(path), "exec")
            path.write_text(code.replace(before, after))
            result = subprocess.run([sys.executable, "-B", __file__, "AdapterTests." + test],
                                    env=dict(os.environ, T125_ADAPTER_MUTANT=source.name),
                                    capture_output=True, text=True, timeout=20)
            if result.returncode == 0 or "FAIL: " not in result.stderr:
                raise AssertionError("survived or invalid mutant: " + name + "\n" + result.stderr)
            assertion = next(line for line in result.stderr.splitlines() if line.startswith("AssertionError:"))
            print(f"must-fail adapter mutant killed: {name} ({time.monotonic() - started:.3f}s) — {assertion}", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--mutants"]:
        mutants()
    else:
        unittest.main(verbosity=2)
