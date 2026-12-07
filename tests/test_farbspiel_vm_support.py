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

    def run_result(self, name, result, probe, *, code=2, status="2", producer_running=False):
        messages = [json.dumps(result), "OPS971-CONFIG " + json.dumps(probe)]
        messages += ["OPS971-RUNTIME " + json.dumps(dict(
            phase=phase, real_directory=True, mode="0700", owned_by_dynamic_uid=True))
                     for phase in ("before", "after")]

        def succeed(command):
            if command == "systemctl show farbspiel.service -p NRestarts --value":
                return "0\n"
            if command.startswith("systemctl show "):
                return "ExecMainCode=1\nExecMainStatus=" + status + "\nResult=exit-code\n"
            if command == "journalctl -b -n 0 --show-cursor":
                return "-- cursor: synthetic-cursor\n"
            if command.startswith("journalctl -b "):
                return "\n".join(json.dumps(dict(MESSAGE=message)) for message in messages)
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


if __name__ == "__main__":
    unittest.main()
