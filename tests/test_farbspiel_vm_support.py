"""Synthetic fixture transitions and VM-driver failure handling, without a VM."""

import ast
from contextlib import redirect_stdout
import errno
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch


spec = importlib.util.spec_from_file_location(
    "farbspiel_vm_support", Path(__file__).with_name("farbspiel-v3-vm-support.py"),
)
support = importlib.util.module_from_spec(spec)
spec.loader.exec_module(support)


class SkyTransitions(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ops967-vm-fixture-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for directory in ("run/agenix", "run/credstore", "var/lib/ops890"):
            (self.root / directory).mkdir(parents=True)
        original_rename = Path.rename

        def mapped_path(path):
            assert path.startswith(("/run/", "/var/lib/ops890/"))
            return self.root / path.lstrip("/")

        def rename(source, destination):
            # Model /run tmpfs vs /var without requiring privileged mounts.
            if source.relative_to(self.root).parts[0] != destination.relative_to(self.root).parts[0]:
                raise OSError(errno.EXDEV, "synthetic cross-device rename")
            return original_rename(source, destination)

        path_patch = patch.object(support, "Path", mapped_path)
        rename_patch = patch.object(Path, "rename", rename)
        path_patch.start()
        rename_patch.start()
        self.addCleanup(path_patch.stop)
        self.addCleanup(rename_patch.stop)

    def test_all_four_cases_and_removal_preserve_evidence(self):
        token = self.root / "run/agenix/hsb1-lightycon-lametric-sky-key"
        alias = self.root / "run/credstore/hsb1-lightycon-lametric-sky-key"
        for version, present in (("v1", False), ("v1", True), ("v2", False), ("v2", True)):
            with self.subTest(version=version, present=present):
                support.set_sky(present)
                self.assertEqual(token.exists(), present)
                self.assertEqual(alias.is_symlink(), present)
                self.assertEqual((self.root / "var/lib/ops890/sky-state").read_text(),
                                 "present" if present else "absent")
                if present:
                    self.assertEqual(alias.resolve(strict=True), token)
                    self.assertEqual(token.stat().st_mode & 0o777, 0o400)
        retired_token = self.root / "run/ops890-retired-sky-agenix"
        retired_alias = self.root / "run/ops890-retired-sky-credstore"
        self.assertEqual(retired_token.read_bytes(), token.read_bytes())
        self.assertTrue(retired_alias.is_symlink())
        self.assertEqual(retired_alias.readlink(), alias.readlink())

    def test_existing_retirement_evidence_is_never_overwritten(self):
        support.set_sky(True)
        retired = self.root / "run/ops890-retired-sky-credstore"
        retired.write_text("previous evidence")
        with self.assertRaises(AssertionError):
            support.set_sky(False)
        self.assertEqual(retired.read_text(), "previous evidence")

    def test_unexpected_alias_is_never_retired(self):
        other = self.root / "run/agenix/unexpected"
        other.write_text("synthetic")
        alias = self.root / "run/credstore/hsb1-lightycon-lametric-sky-key"
        alias.symlink_to(other)
        with self.assertRaises(AssertionError):
            support.set_sky(False)
        self.assertEqual(alias.resolve(strict=True), other)


class OneShotDriver(unittest.TestCase):
    def setUp(self):
        # Load the driver's definitions, stopping before its guest boot. These
        # checks prove failure handling, never systemd identity or VM behaviour.
        path = Path(__file__).with_name("farbspiel-v3-vm.py")
        tree = ast.parse(path.read_text(), filename=str(path))
        definitions = []
        for node in tree.body:
            if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Name) and node.value.func.id == "start_all"):
                break
            definitions.append(node)
        self.driver = {}
        exec(compile(ast.Module(body=definitions, type_ignores=[]), str(path), "exec"), self.driver)
        self.restart = Mock()
        self.snapshot = Mock(return_value=dict(present=False))
        self.driver.update(check_idle=Mock(), oneshot_diagnostics=Mock(), restart_baseline=self.restart,
                           producer_runtime_snapshot=self.snapshot)
        self.driver["declared"] = {
            name: dict(runtimeDirectory=runtime) for name, runtime in (
                ("farbspiel-ha-route-check", "farbspiel-ha-route-check"),
                ("farbspiel-nanoleaf-orientation-check", "farbspiel-orientation-check"),
                ("farbspiel-hue-binding-readout", "farbspiel-hue-readout"))}

    def run_result(self, name, result, probe, *, code=2, status="2", producer_running=False,
                   cursor_output="-- No entries --\n-- cursor: synthetic-cursor\n",
                   calls_before=0, calls_after=None, requests_after=0, endpoints_after="", runtime_during=None):
        if runtime_during is None:
            runtime_during = producer_running
        if calls_after is None:
            calls_after = calls_before
        messages = [json.dumps(result), "OPS971-CONFIG " + json.dumps(probe)]
        messages += ["OPS971-RUNTIME " + json.dumps(dict(
            phase=phase, real_directory=True, mode="0700", owned_by_dynamic_uid=True,
            producer_runtime_present=runtime_during))
                     for phase in ("before", "after")]
        io_reads = 0

        def succeed(command):
            nonlocal io_reads
            if command == "cat /var/lib/ops890/ha-evidence.json":
                io_reads += 1
                return json.dumps(dict(calls=[{}] * (calls_after if io_reads > 1 else calls_before),
                                       requests=[{}] * (requests_after if io_reads > 1 else 0),
                                       violations=0))
            if command == "cat /var/lib/ops890/endpoint-connections":
                return endpoints_after if io_reads > 1 else ""
            if command == "systemctl show farbspiel.service -p NRestarts --value":
                return "0\n"
            if command.startswith("systemctl show "):
                return "ExecMainCode=1\nExecMainStatus=" + status + "\nResult=exit-code\n"
            if command == "journalctl -q -b -n 0 --show-cursor":
                # Model the possible non-quiet preamble as a robustness case.
                return cursor_output
            if command.startswith("journalctl -b "):
                return "\n".join(json.dumps(dict(
                    MESSAGE=message, SYSLOG_IDENTIFIER="synthetic", UNIT=name + ".service",
                    __CURSOR="synthetic-cursor", _BOOT_ID="synthetic-boot",
                    _MACHINE_ID="synthetic-machine", _PID="123",
                    __REALTIME_TIMESTAMP="123456789", __MONOTONIC_TIMESTAMP="123456"))
                                 for message in messages)
            return ""

        machine = Mock()
        machine.succeed.side_effect = succeed
        machine.execute.return_value = (code, "synthetic systemctl result")
        self.driver["hsb1like"] = machine
        with redirect_stdout(io.StringIO()):
            self.driver["check"]("subject", lambda: self.driver["check_oneshot"](
                name, producer_running=producer_running))
        if producer_running:
            self.restart.assert_not_called()
        else:
            self.restart.assert_called_once_with()
        return self.driver["results"]["subject"]

    def test_config_refusal_keeps_field_check_and_restarts(self):
        probe = dict(configuration="refused", field="pendant_recovery_file", check="owner")
        verdict = self.run_result("farbspiel-ha-route-check", dict(verdict="refused"), probe)
        self.assertIn("configuration refused", verdict)
        self.assertIn("pendant_recovery_file", verdict)
        self.assertIn("owner", verdict)
        evidence = self.driver["oneshot_results"]["farbspiel-ha-route-check"]
        self.assertEqual(evidence["systemctl_exit"], 2)
        self.assertEqual(evidence["configuration_probe"], probe)
        self.assertEqual(len(evidence["journal"]), 4)

    def test_stored_journal_keeps_only_messages(self):
        result = dict(verdict="refused", steps=[dict(message="not-direct")])
        verdict = self.run_result("farbspiel-nanoleaf-orientation-check", result,
                                  dict(configuration="validated"))
        self.assertEqual(verdict, "PASS")
        rows = self.driver["oneshot_results"]["farbspiel-nanoleaf-orientation-check"]["journal"]
        self.assertEqual(len(rows), 4)
        for row in rows:
            self.assertEqual(set(row), {"MESSAGE"})
        self.assertEqual(json.loads(rows[0]["MESSAGE"]), result)

    def test_large_json_evidence_uses_host_file(self):
        payload = dict(journal=[dict(MESSAGE="synthetic '\n\\ ü " * 20000)])
        self.assertGreater(len(json.dumps(payload).encode()), 128 * 1024)
        machine = Mock()
        self.driver["hsb1like"] = machine
        sources = []

        def copy_from_host(source, destination):
            sources.append(Path(source))
            self.assertEqual(destination, expected_destination)
            self.assertEqual(json.loads(Path(source).read_text(encoding="utf-8")), payload)

        machine.copy_from_host.side_effect = copy_from_host
        for name in ("oneshots", "results"):
            expected_destination = "/var/lib/ops890/" + name + ".json"
            self.driver["copy_json_to_machine"](payload, expected_destination)
            self.assertFalse(sources[-1].exists())
        self.assertEqual(machine.copy_from_host.call_count, 2)
        machine.succeed.assert_not_called()
        machine.execute.assert_not_called()

    def test_generic_orientation_failure_cannot_pass_as_route_refusal(self):
        verdict = self.run_result("farbspiel-nanoleaf-orientation-check",
                                  dict(verdict="refused", steps=[dict(message="operation-failed")]),
                                  dict(configuration="validated"))
        self.assertIn("must refuse the HA route", verdict)

    def test_specific_orientation_refusal_passes_and_restarts(self):
        verdict = self.run_result("farbspiel-nanoleaf-orientation-check",
                                  dict(verdict="refused", steps=[dict(message="not-direct")]),
                                  dict(configuration="validated"))
        self.assertEqual(verdict, "PASS")

    def test_quiet_cursor_without_preamble_also_passes(self):
        verdict = self.run_result("farbspiel-nanoleaf-orientation-check",
                                  dict(verdict="refused", steps=[dict(message="not-direct")]),
                                  dict(configuration="validated"),
                                  cursor_output="-- cursor: synthetic-cursor\n")
        self.assertEqual(verdict, "PASS")
        self.driver["hsb1like"].succeed.assert_any_call(
            "journalctl -b --no-pager -o json --after-cursor=synthetic-cursor"
            " -u farbspiel-nanoleaf-orientation-check.service")

    def test_missing_cursor_cannot_select_an_unbounded_journal(self):
        verdict = self.run_result("farbspiel-nanoleaf-orientation-check", {}, {},
                                  cursor_output="-- No entries --\n")
        self.assertIn("missing one-shot journal cursor", verdict)
        self.driver["hsb1like"].execute.assert_not_called()

    def test_stopped_producer_runtime_creation_during_run_fails(self):
        # Before/after root snapshots both say absent; the in-unit probe still
        # catches a directory that appeared during the actual invocation.
        verdict = self.run_result("farbspiel-nanoleaf-orientation-check",
                                  dict(verdict="refused", steps=[dict(message="not-direct")]),
                                  dict(configuration="validated"), runtime_during=True)
        self.assertIn("changed producer runtime presence during the one-shot", verdict)

    def test_each_unit_waits_for_only_its_own_runtime_cleanup(self):
        for name, unit in self.driver["declared"].items():
            with self.subTest(name=name):
                self.restart.reset_mock()
                self.run_result(name, {}, dict(configuration="validated"))
                runtime = "/run/" + unit["runtimeDirectory"]
                self.driver["hsb1like"].wait_until_succeeds.assert_called_once_with(
                    "test ! -e " + runtime + " && test ! -L " + runtime, timeout=30)

    def test_stopped_producer_runtime_creation_fails_isolation(self):
        self.snapshot.side_effect = [dict(present=False), dict(present=True)]
        self.run_result("farbspiel-nanoleaf-orientation-check",
                        dict(verdict="refused", steps=[dict(message="not-direct")]),
                        dict(configuration="validated"))
        self.assertIn("changed the producer runtime directory", self.driver["results"][
            "farbspiel-nanoleaf-orientation-check/runtime-isolation"])

    def test_running_producer_is_checked_without_restart(self):
        self.snapshot.return_value = dict(present=True, inode=1, mode="0700", listing=["runtime.json"])
        verdict = self.run_result("farbspiel-ha-route-check", dict(verdict="refused"),
                                  dict(configuration="validated"), producer_running=True)
        self.assertEqual(verdict, "PASS")
        self.assertEqual(self.driver["results"]["farbspiel-ha-route-check/producer-running/runtime-isolation"],
                         "PASS")

    def test_running_producer_runtime_mutation_fails_isolation(self):
        self.snapshot.side_effect = [dict(present=True, inode=1), dict(present=True, inode=2)]
        self.run_result("farbspiel-ha-route-check", dict(verdict="refused"),
                        dict(configuration="validated"), producer_running=True)
        self.assertIn("changed the producer runtime directory", self.driver["results"][
            "farbspiel-ha-route-check/producer-running/runtime-isolation"])

    def test_live_producer_requires_refused_verdict_and_exit_2(self):
        self.snapshot.return_value = dict(present=True)
        for code, status, result in ((0, "0", dict(verdict="passed")),
                                     (1, "1", dict(verdict="refused")),
                                     (1, "2", dict(verdict="passed"))):
            with self.subTest(code=code, status=status, result=result):
                verdict = self.run_result("farbspiel-ha-route-check", result,
                                          dict(configuration="validated"), code=code, status=status,
                                          producer_running=True)
                self.assertNotEqual(verdict, "PASS")

    def test_live_producer_refusal_must_not_make_ha_calls_or_requests(self):
        self.snapshot.return_value = dict(present=True)
        for calls, requests in ((1, 0), (0, 1)):
            with self.subTest(calls=calls, requests=requests):
                verdict = self.run_result("farbspiel-ha-route-check", dict(verdict="refused"),
                                          dict(configuration="validated"), producer_running=True,
                                          calls_after=calls, requests_after=requests)
                self.assertIn("performed device I/O", verdict)

    def test_live_refusal_preserves_existing_ha_call_count(self):
        self.snapshot.return_value = dict(present=True)
        verdict = self.run_result("farbspiel-ha-route-check", dict(verdict="refused"),
                                  dict(configuration="validated"), producer_running=True, calls_before=2)
        self.assertEqual(verdict, "PASS")
        self.assertEqual(self.driver["oneshot_results"][
            "farbspiel-ha-route-check/producer-running"]["device_io_after"]["ha_calls"], 2)

    def test_live_orientation_refusal_requires_no_device_io(self):
        self.snapshot.return_value = dict(present=True)
        result = dict(verdict="refused", steps=[dict(message="not-direct")])
        verdict = self.run_result("farbspiel-nanoleaf-orientation-check", result,
                                  dict(configuration="validated"), producer_running=True)
        self.assertEqual(verdict, "PASS")
        verdict = self.run_result("farbspiel-nanoleaf-orientation-check", result,
                                  dict(configuration="validated"), producer_running=True,
                                  endpoints_after="80\n")
        self.assertIn("performed device I/O", verdict)

    def test_live_hue_requires_lock_refusal_and_no_device_io(self):
        self.snapshot.return_value = dict(present=True)
        for result, endpoints, expected in (
                (dict(error="v3-runtime-must-be-off"), "", "PASS"),
                (dict(error="not-paired"), "", "must refuse the live producer lock"),
                (dict(error="v3-runtime-must-be-off"), "443\n", "performed device I/O")):
            with self.subTest(result=result, endpoints=endpoints):
                verdict = self.run_result("farbspiel-hue-binding-readout", result,
                                          dict(configuration="validated"), producer_running=True,
                                          endpoints_after=endpoints)
                self.assertIn(expected, verdict)


if __name__ == "__main__":
    unittest.main()
