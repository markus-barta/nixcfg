"""Synthetic fixture transitions and VM-driver failure handling, without a VM."""

import ast
import builtins
from copy import deepcopy
from contextlib import redirect_stdout
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch


spec = importlib.util.spec_from_file_location(
    "farbspiel_vm_support", Path(__file__).with_name("farbspiel-v3-vm-support.py"),
)
support = importlib.util.module_from_spec(spec)
spec.loader.exec_module(support)


def fixture_path(value):
    """Keep caller-selected sources inside temporary storage or the Nix store."""
    if not value:
        raise AssertionError("empty fixture path")
    candidate = os.path.realpath(value)
    for directory in ("/tmp", tempfile.gettempdir(), "/nix/store"):
        if candidate.startswith(os.path.realpath(directory) + os.sep):
            return Path(candidate)
    raise AssertionError("fixture resolves outside temporary storage or the Nix store")


class FixturePaths(unittest.TestCase):
    def test_source_confinement_resolves_symlinks_and_checks_directory_boundary(self):
        with tempfile.TemporaryDirectory(prefix="ops1001-vm-source-") as temporary:
            root = Path(temporary).resolve()
            source = root / "source"
            source.mkdir()
            self.assertEqual(fixture_path(str(source)), source)
            escape = root / "escape"
            escape.symlink_to("/", target_is_directory=True)
            for value in ("", "/", "/nix/store-outside/source", str(escape)):
                with self.subTest(value=value), self.assertRaises(AssertionError):
                    fixture_path(value)


class HueStreamCandidate(unittest.TestCase):
    def test_guest_stages_built_fixture_without_upstream_imports(self):
        with tempfile.TemporaryDirectory(prefix="ops1001-vm-fixture-") as temporary:
            root = Path(temporary).resolve()
            fixture = root / "etc/ops890/fixtures/hue-stream-candidate.json"
            fixture.parent.mkdir(parents=True)
            payload = b'{"bindings":[{"synthetic":"candidate"}]}\n'
            fixture.write_bytes(payload)
            (root / "etc/ops890/producer").write_text("/synthetic/producer\n")
            (root / "run/systemd/system").mkdir(parents=True)
            original_import, original_stat = builtins.__import__, Path.stat

            def mapped_path(path):
                self.assertTrue(path.startswith(("/run/", "/etc/ops890/")))
                return root / path.lstrip("/")

            def guest_stat(path, *args, **kwargs):
                info = list(original_stat(path, *args, **kwargs))
                info[4] = 0  # Guest root; no privileged filesystem operations.
                return os.stat_result(info)

            def guest_import(name, *args, **kwargs):
                if name.split(".")[0] in ("service", "fakes"):
                    raise ModuleNotFoundError("test-only adapters are absent in the guest producer")
                return original_import(name, *args, **kwargs)

            before = list(sys.path)
            with patch.object(support, "Path", mapped_path), \
                 patch.object(Path, "stat", guest_stat), \
                 patch("builtins.__import__", side_effect=guest_import):
                support.hue_stream_identify()
            self.assertEqual(sys.path, before)
            runtime = root / "run/farbspiel-hue-stream-check"
            candidate = runtime / "candidates/input.json"
            self.assertEqual(candidate.read_bytes(), payload)
            self.assertEqual(fixture.read_bytes(), payload)
            self.assertEqual(runtime.stat().st_mode & 0o777, 0o700)
            self.assertEqual(candidate.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(candidate.stat().st_mode & 0o777, 0o600)
            self.assertEqual(candidate.stat().st_nlink, 1)
            self.assertFalse(candidate.is_symlink())
            self.assertNotEqual(candidate.stat().st_ino, fixture.stat().st_ino)
            dropin = root / "run/systemd/system/farbspiel-hue-stream-check.service.d/ops1001-vm.conf"
            self.assertEqual(dropin.read_text(), (
                "[Service]\nEnvironment=FARBSPIEL_HUE_STREAM_PHASE=identify\n"
                "Environment=FARBSPIEL_HUE_STREAM_CANDIDATE=/run/farbspiel-hue-stream-check/candidates/input.json\n"
                "Environment=FARBSPIEL_HUE_STREAM_SECONDS=1\n"))

    def test_builder_generates_candidate_with_full_pinned_test_source(self):
        value = os.environ.get("FARBSPIEL_TEST_LIGHTYCON_SOURCE")
        reason = "pinned source required (FARBSPIEL_TEST_LIGHTYCON_SOURCE)"
        if value:
            source = fixture_path(value)
            reason = "Paho MQTT required in this Python environment for the VM fixture-builder proof"
            try:
                available = importlib.util.find_spec("paho.mqtt") is not None
            except ModuleNotFoundError:
                available = False
            if available:
                reason = None
        if reason:
            if os.environ.get("FARBSPIEL_REQUIRE_VM_FIXTURE") == "1":
                self.fail(reason)
            self.skipTest(reason)
        with tempfile.TemporaryDirectory(prefix="ops1001-vm-builder-") as temporary:
            root = Path(temporary)
            (root / "lightycon-source").symlink_to(source, target_is_directory=True)
            subprocess.run([sys.executable, str(Path(support.__file__).resolve()), "make-fixtures"],
                           cwd=root, check=True, capture_output=True, text=True, timeout=30)
            candidate = json.loads((root / "fixtures/hue-stream-candidate.json").read_text())
            self.assertEqual(set(candidate), {"bindings"})
            binding, = candidate["bindings"]
            self.assertEqual(set(binding), {"area", "elements", "channels", "strip_order"})
            self.assertEqual(len(binding["elements"]), 3)
            self.assertEqual(len(binding["channels"]), 6)
            devices = json.loads((root / "fixtures/lightycon-v3-devices.json").read_text())
            bound_devices = json.loads((root / "fixtures/hue-bound/lightycon-v3-devices.json").read_text())
            self.assertEqual(bound_devices["wz-hue-area"].pop("binding"), binding)
            self.assertEqual(bound_devices, devices)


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


class CanvasConfigurationProbe(unittest.TestCase):
    def setUp(self):
        self.runtime = Path("/run/farbspiel-ha-route-check")
        self.canvas = dict(id="wz-canvas", route="direct", routes=[
            dict(route="direct", endpoint=dict(address="127.0.0.1", port=80, tls=False)),
            dict(route="ha", endpoint=dict(address="127.0.0.1", port=8123, tls=False),
                 credential_file=str(self.runtime / "ha-authority"),
                 ha=dict(entities=["light.synthetic_canvas"], reviewed=True,
                         profile="nanoleaf", user="lightycon"))])

    def probe(self, canvas):
        return support.canvas_configuration_probe(dict(lights=[canvas]), self.runtime)

    def test_staged_selection_and_order_are_observed_without_projection(self):
        expected = dict(route="direct", routes=["direct", "ha"], ha_entry_intact=True)
        self.assertEqual(self.probe(self.canvas), expected)
        self.canvas["route"] = "ha"
        self.assertEqual(self.probe(self.canvas), expected | dict(route="ha"))
        self.canvas["routes"].reverse()
        self.assertEqual(self.probe(self.canvas)["routes"], ["ha", "direct"])

    def test_every_ha_binding_field_must_match_the_synthetic_fixture(self):
        changes = (
            lambda route: route.pop("endpoint"),
            lambda route: route["endpoint"].update(address="127.0.0.2"),
            lambda route: route["endpoint"].update(port=8124),
            lambda route: route["endpoint"].update(tls=True),
            lambda route: route.pop("credential_file"),
            lambda route: route.update(credential_file="/run/farbspiel-v3/ha-authority"),
            lambda route: route["ha"].update(entities=[]),
            lambda route: route["ha"].update(entities=["light.other_canvas"]),
            lambda route: route["ha"].update(reviewed=False),
            lambda route: route["ha"].update(profile="unknown"),
            lambda route: route["ha"].update(user="other"),
            lambda route: route.update(unexpected=True),
        )
        for index, change in enumerate(changes):
            with self.subTest(change=index):
                canvas = deepcopy(self.canvas)
                change(canvas["routes"][1])
                self.assertFalse(self.probe(canvas)["ha_entry_intact"])
        self.canvas["routes"].pop()
        self.assertFalse(self.probe(self.canvas)["ha_entry_intact"])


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
                ("farbspiel-hue-binding-readout", "farbspiel-hue-readout"),
                ("farbspiel-nanoleaf-panel-readout", "farbspiel-panel-readout"))}

    @staticmethod
    def orientation_refusal(running=False):
        steps = ([dict(step="health", outcome="not-sent", error="not-paired")]
                 if not running else [])
        steps.append(dict(step="result", outcome="refused",
                          message="v3-runtime-must-be-off" if running else "adapter-refused"))
        return dict(verdict="refused", steps=steps)

    def run_result(self, name, result, probe, *, code=2, status="2", producer_running=False,
                   cursor_output="-- No entries --\n-- cursor: synthetic-cursor\n",
                   calls_before=0, calls_after=None, requests_after=0, endpoints_after="", runtime_during=None,
                   properties=None, properties_code=0, extra_messages=(), ha_evidence=None,
                   stream_phase=None, candidate_probes=None):
        if name == "farbspiel-hue-stream-check":
            self.driver["declared"][name] = dict(runtimeDirectory=name)
        if runtime_during is None:
            runtime_during = producer_running
        if calls_after is None:
            calls_after = calls_before
        probe = dict(exit_code="exited", exit_status=status,
                     service_result="success" if status == "0" else "exit-code") | probe
        if probe.get("configuration") == "validated":
            probe = dict(canvas=dict(route="direct", routes=["direct", "ha"], ha_entry_intact=True)) | probe
        messages = ([] if result is None else [json.dumps(result)])
        messages.append("OPS971-CONFIG " + json.dumps(probe))
        messages += ["OPS971-RUNTIME " + json.dumps(dict(
            phase=phase, real_directory=True, mode="0700", owned_by_dynamic_uid=True,
            producer_runtime_present=runtime_during))
                     for phase in ("before", "after")]
        messages.extend(extra_messages)
        if stream_phase == "identify":
            if candidate_probes is None:
                candidate_probes = [dict(phase=phase, owned_by_dynamic_uid=True,
                                        directory_mode="0700", file_mode="0600", links=1, staged_copy=after)
                                    for phase, after in (("before", False), ("after", True))]
            messages += ["OPS1001-CANDIDATE " + json.dumps(probe) for probe in candidate_probes]
        io_reads = 0

        def succeed(command):
            nonlocal io_reads
            if command == "cat /var/lib/ops890/ha-evidence.json":
                io_reads += 1
                if io_reads > 1 and ha_evidence is not None:
                    return json.dumps(ha_evidence)
                return json.dumps(dict(calls=[{}] * (calls_after if io_reads > 1 else calls_before),
                                       requests=[{}] * (requests_after if io_reads > 1 else 0),
                                       violations=0))
            if command == "cat /var/lib/ops890/endpoint-connections":
                return endpoints_after if io_reads > 1 else ""
            if command == "systemctl show farbspiel.service -p NRestarts --value":
                return "0\n"
            if command == "journalctl -q -b -n 0 --show-cursor":
                # Model the possible non-quiet preamble as a robustness case.
                return cursor_output
            if command.startswith("journalctl -b "):
                return "\n".join(json.dumps(dict(
                    MESSAGE=message, SYSLOG_IDENTIFIER="synthetic", UNIT=name + ".service",
                    _TRANSPORT="stdout",
                    __CURSOR="synthetic-cursor", _BOOT_ID="synthetic-boot",
                    _MACHINE_ID="synthetic-machine", _PID="123",
                    __REALTIME_TIMESTAMP="123456789", __MONOTONIC_TIMESTAMP="123456"))
                                 for message in messages)
            return ""

        machine = Mock()
        machine.succeed.side_effect = succeed
        machine.execute.side_effect = lambda command: (
            (properties_code, properties if properties is not None else
             "ExecMainCode=1\nExecMainStatus=" + status + "\nResult=exit-code\n")
            if command.startswith("systemctl show ") else (code, "synthetic systemctl result"))
        self.driver["hsb1like"] = machine
        with redirect_stdout(io.StringIO()):
            self.driver["check"]("subject", lambda: self.driver["check_oneshot"](
                name, producer_running=producer_running, stream_phase=stream_phase))
        if producer_running:
            self.restart.assert_not_called()
        else:
            self.restart.assert_called_once_with()
        return self.driver["results"]["subject"]

    def test_hue_stream_missing_phase_requires_fixed_refusal_and_no_staged_config(self):
        self.assertEqual(self.run_result(
            "farbspiel-hue-stream-check", None, dict(configuration="not-staged"), code=1, status="1",
            extra_messages=["hue-stream-check-refused"]), "PASS")
        for result, configuration, words in (
                ({}, "not-staged", ["hue-stream-check-refused"]),
                (None, "validated", ["hue-stream-check-refused"]),
                (None, "not-staged", []),
                (None, "not-staged", ["hue-stream-check-refused", "unexpected private output"]),
                (None, "not-staged", ["hue-stream-check-refused"] * 2)):
            self.restart.reset_mock()
            self.assertNotEqual(self.run_result(
                "farbspiel-hue-stream-check", result, dict(configuration=configuration), code=1, status="1",
                extra_messages=words), "PASS")

    def stream_refusal(self, running=False):
        steps = [dict(step="configuration", outcome="validated")]
        if not running:
            steps.append(dict(step="runtime-lock", outcome="held"))
        steps.append(dict(step="result", outcome="refused",
                          message="v3-runtime-must-be-off" if running else "not-paired"))
        return dict(light=None, steps=steps, timings={}, evidence={}, verdict="refused")

    def test_hue_stream_identify_requires_custody_exact_refusal_and_no_io(self):
        for running in (False, True):
            self.snapshot.return_value = dict(present=running)
            result = self.stream_refusal(running)
            self.restart.reset_mock()
            self.assertEqual(self.run_result(
                "farbspiel-hue-stream-check", result, dict(configuration="validated"),
                producer_running=running, stream_phase="identify"), "PASS")
            for overrides in (dict(candidate_probes=[]), dict(requests_after=1),
                              dict(endpoints_after="443\n"), dict(status="0"),
                              dict(result=result | dict(light="private-fixture"))):
                self.restart.reset_mock()
                arguments = dict(result=result, probe=dict(configuration="validated"),
                                 producer_running=running, stream_phase="identify") | overrides
                self.assertNotEqual(self.run_result("farbspiel-hue-stream-check", **arguments), "PASS")
            wrong = deepcopy(result)
            wrong["steps"][-1]["message"] = "operation-failed"
            self.restart.reset_mock()
            self.assertNotEqual(self.run_result(
                "farbspiel-hue-stream-check", wrong, dict(configuration="validated"),
                producer_running=running, stream_phase="identify"), "PASS")

    def test_config_refusal_keeps_field_check_and_restarts(self):
        probe = dict(configuration="refused", field="pendant_recovery_file", check="owner")
        verdict = self.run_result("farbspiel-ha-route-check", dict(verdict="refused"), probe)
        self.assertIn("configuration refused", verdict)
        self.assertIn("pendant_recovery_file", verdict)
        self.assertIn("owner", verdict)
        evidence = self.driver["oneshot_results"]["farbspiel-ha-route-check"]
        self.assertEqual(evidence["systemctl_exit"], 2)
        self.assertEqual(evidence["configuration_probe"], dict(
            exit_code="exited", exit_status="2", service_result="exit-code") | probe)
        self.assertEqual(len(evidence["journal"]), 4)

    def test_stored_journal_keeps_only_messages(self):
        result = self.orientation_refusal()
        verdict = self.run_result("farbspiel-nanoleaf-orientation-check", result,
                                  dict(configuration="validated"))
        self.assertEqual(verdict, "PASS")
        rows = self.driver["oneshot_results"]["farbspiel-nanoleaf-orientation-check"]["journal"]
        self.assertEqual(len(rows), 4)
        for row in rows:
            self.assertEqual(set(row), {"MESSAGE"})
        self.assertEqual(json.loads(rows[0]["MESSAGE"]), result)

    def successful_ha(self, probe=None, **overrides):
        result = dict(verdict="passed", steps=[
            dict(step=step, outcome=outcome, **(dict(seconds=3) if step == "hold" else {}))
            for step, outcome in (("configuration", "validated"), ("snapshot", "recorded"),
                                  ("apply", "accepted"), ("hold", "completed"),
                                  ("restore", "accepted"), ("restore-readback", "confirmed"))])
        evidence = dict(violations=0, calls=[dict(state="applied"), dict(state="baseline")],
                        current=dict(state="baseline"), baseline=dict(state="baseline"),
                        requests=[dict(method=method, monotonic=timestamp) for method, timestamp in
                                  (("GET", 0), ("POST", 1), ("GET", 2), ("POST", 4), ("GET", 5))])
        arguments = dict(code=0, status="0", properties="ExecMainCode=0\nExecMainStatus=0\nResult=success\n",
                         ha_evidence=evidence)
        arguments.update(overrides)
        return self.run_result("farbspiel-ha-route-check", result,
                               dict(configuration="validated") | (probe or {}), **arguments)

    def test_ha_pass_requires_staged_direct_default_and_complete_ordered_fallback(self):
        expected = dict(route="direct", routes=["direct", "ha"], ha_entry_intact=True)
        for canvas in (None, {}, expected | dict(route="ha"),
                       expected | dict(routes=["ha", "direct"]),
                       expected | dict(routes=["direct"]),
                       expected | dict(ha_entry_intact=False)):
            with self.subTest(canvas=canvas):
                self.restart.reset_mock()
                verdict = self.successful_ha(probe=dict(canvas=canvas))
                self.assertIn("staged Canvas must select direct", verdict)

    def test_successful_ha_survives_garbage_collected_unit_properties(self):
        self.assertEqual(self.successful_ha(), "PASS")
        evidence = self.driver["oneshot_results"]["farbspiel-ha-route-check"]
        self.assertEqual(evidence["properties"]["ExecMainCode"], "0")
        self.assertEqual(evidence["configuration_probe"]["exit_code"], "exited")
        self.assertEqual(len(evidence["ha_evidence"]["calls"]), 2)

    def test_successful_ha_does_not_require_available_unit_properties(self):
        self.assertEqual(self.successful_ha(properties="Unit unavailable", properties_code=1), "PASS")
        evidence = self.driver["oneshot_results"]["farbspiel-ha-route-check"]
        self.assertEqual(evidence["properties"], {})
        self.assertEqual(evidence["properties_exit"], 1)

    def test_successful_journal_cannot_override_failed_systemctl(self):
        self.assertIn("failed:", self.successful_ha(code=1))

    def test_ha_pass_requires_apply_and_restore_evidence(self):
        evidence = dict(violations=0, calls=[], requests=[])
        self.assertIn("HA apply/restore calls missing", self.successful_ha(ha_evidence=evidence))

    def test_exit_probe_is_authoritative_for_success_and_both_refusal_modes(self):
        for running in (False, True):
            for name in self.driver["declared"]:
                success = name == "farbspiel-ha-route-check" and not running
                result = (dict(verdict="passed") if success else
                          dict(error="v3-runtime-must-be-off" if running else "not-paired")
                          if name in ("farbspiel-hue-binding-readout", "farbspiel-nanoleaf-panel-readout") else
                          self.orientation_refusal(running))
                self.snapshot.return_value = dict(present=running)
                for field, invalid_values in (
                        ("exit_code", (None, "killed")),
                        ("exit_status", (None, "2" if success else "0")),
                        ("service_result", (None, "exit-code" if success else "success"))):
                    for invalid in invalid_values:
                        with self.subTest(running=running, name=name, field=field, invalid=invalid):
                            self.restart.reset_mock()
                            verdict = self.run_result(
                                name, result, dict(configuration="validated") | {field: invalid},
                                code=0 if success else 2, status="0" if success else "2",
                                producer_running=running)
                            self.assertNotEqual(verdict, "PASS")

    def test_refusals_also_ignore_later_unit_properties(self):
        for running in (False, True):
            for name in self.driver["declared"]:
                if name == "farbspiel-ha-route-check" and not running:
                    continue
                result = (dict(error="v3-runtime-must-be-off" if running else "not-paired")
                          if name in ("farbspiel-hue-binding-readout", "farbspiel-nanoleaf-panel-readout") else
                          self.orientation_refusal(running))
                self.snapshot.return_value = dict(present=running)
                self.restart.reset_mock()
                with self.subTest(running=running, name=name):
                    self.assertEqual(self.run_result(
                        name, result, dict(configuration="validated"), producer_running=running,
                        properties="ExecMainCode=0\nExecMainStatus=0\nResult=success\n"), "PASS")

    def test_duplicate_exit_probe_cannot_pass(self):
        verdict = self.run_result(
            "farbspiel-nanoleaf-orientation-check",
            self.orientation_refusal(),
            dict(configuration="validated"), extra_messages=["OPS971-CONFIG {}"])
        self.assertIn("missing exact-sandbox load_config diagnostic", verdict)

    def test_long_and_non_text_journal_messages_are_retained_as_strings(self):
        result = self.orientation_refusal() | dict(detail="ü" * 5000)
        verdict = self.run_result(
            "farbspiel-nanoleaf-orientation-check", result, dict(configuration="validated"),
            extra_messages=[None, list("synthetic ü".encode()) + [255], 123])
        self.assertEqual(verdict, "PASS")
        rows = self.driver["oneshot_results"]["farbspiel-nanoleaf-orientation-check"]["journal"]
        self.assertEqual(json.loads(rows[0]["MESSAGE"]), result)
        self.assertEqual([row["MESSAGE"] for row in rows[-3:]], ["", "synthetic ü\ufffd", "123"])

    def test_byte_array_cli_message_decodes_before_verdict_parsing(self):
        result = self.orientation_refusal()
        # A second valid CLI line must remain visible after byte decoding.
        verdict = self.run_result(
            "farbspiel-nanoleaf-orientation-check", result, dict(configuration="validated"),
            extra_messages=[list(json.dumps(result).encode())])
        self.assertIn("did not emit exactly one JSON line", verdict)

    def test_large_json_evidence_uses_host_file(self):
        path = Path(__file__).with_name("farbspiel-v3-vm.py")
        tree = ast.parse(path.read_text(), filename=str(path))
        transfers = [node.value for node in tree.body
                     if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                     and isinstance(node.value.func, ast.Name)
                     and node.value.func.id == "copy_json_to_machine"]
        self.assertEqual([(call.args[0].id, ast.literal_eval(call.args[1])) for call in transfers],
                         [("oneshot_results", "/var/lib/ops890/oneshots.json"),
                          ("results", "/var/lib/ops890/results.json")])
        # Inspect the real driver too: a safe helper cannot protect a call site
        # that still embeds JSON in printf/echo arguments.
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.assertNotRegex(node.value, r"\b(?:printf|echo)\b")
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

    def test_generic_orientation_failure_cannot_pass_as_pairing_refusal(self):
        verdict = self.run_result("farbspiel-nanoleaf-orientation-check",
                                  dict(verdict="refused", steps=[dict(message="operation-failed")]),
                                  dict(configuration="validated"))
        self.assertIn("must refuse missing pairing", verdict)

    def test_specific_orientation_refusal_passes_and_restarts(self):
        verdict = self.run_result("farbspiel-nanoleaf-orientation-check",
                                  self.orientation_refusal(),
                                  dict(configuration="validated"))
        self.assertEqual(verdict, "PASS")

    def test_orientation_pairing_refusal_requires_exact_health_and_final_words(self):
        for result in (
                dict(verdict="refused", steps=[dict(message="not-direct")]),
                dict(verdict="refused", steps=[dict(message="not-paired")]),
                dict(verdict="refused", steps=[dict(message="adapter-refused")]),
                dict(verdict="refused", steps=[dict(step="layout", outcome="not-sent", error="not-paired"),
                                              dict(message="adapter-refused")]),
                dict(verdict="refused", steps=[dict(step="health", outcome="not-sent", error="operation-failed"),
                                              dict(message="adapter-refused")])):
            with self.subTest(result=result):
                self.restart.reset_mock()
                verdict = self.run_result("farbspiel-nanoleaf-orientation-check", result,
                                          dict(configuration="validated"))
                self.assertIn("must refuse missing pairing", verdict)

    def test_panel_refusal_requires_exact_result_and_exit_2(self):
        for result, code, status, expected in (
                (dict(error="not-paired"), 2, "2", "PASS"),
                (dict(error="not-direct"), 2, "2", "must refuse missing pairing"),
                (dict(error="operation-failed"), 2, "2", "must refuse missing pairing"),
                (self.orientation_refusal(), 2, "2", "must refuse missing pairing"),
                (dict(error="not-paired"), 0, "0", "must return its expected refusal"),
                (dict(error="not-paired"), 1, "1", "must return its expected refusal")):
            with self.subTest(result=result, code=code, status=status):
                self.restart.reset_mock()
                verdict = self.run_result("farbspiel-nanoleaf-panel-readout", result,
                                          dict(configuration="validated"), code=code, status=status)
                self.assertIn(expected, verdict)

    def test_panel_live_refusal_requires_no_device_io(self):
        self.snapshot.return_value = dict(present=True)
        for changes, expected in (
                ({}, "PASS"),
                (dict(calls_after=1), "performed device I/O"),
                (dict(requests_after=1), "performed device I/O"),
                (dict(endpoints_after="80\n"), "performed device I/O")):
            with self.subTest(changes=changes):
                verdict = self.run_result("farbspiel-nanoleaf-panel-readout", dict(error="v3-runtime-must-be-off"),
                                          dict(configuration="validated"), producer_running=True, **changes)
                self.assertIn(expected, verdict)

    def test_panel_live_refusal_requires_exact_result_and_exit_2(self):
        self.snapshot.return_value = dict(present=True)
        for result, code, status in ((dict(error="operation-failed"), 2, "2"),
                                     (dict(error="not-direct"), 2, "2"),
                                     (dict(error="not-paired"), 2, "2"),
                                     (dict(verdict="refused"), 2, "2"),
                                     (dict(error="v3-runtime-must-be-off"), 0, "0"),
                                     (dict(error="v3-runtime-must-be-off"), 1, "1")):
            with self.subTest(result=result, code=code, status=status):
                verdict = self.run_result("farbspiel-nanoleaf-panel-readout", result,
                                          dict(configuration="validated"), producer_running=True,
                                          code=code, status=status)
                self.assertNotEqual(verdict, "PASS")

    def test_panel_configuration_refusal_cannot_pass_as_pairing_refusal(self):
        verdict = self.run_result("farbspiel-nanoleaf-panel-readout", dict(error="not-paired"),
                                  dict(configuration="refused", stage="config-file", check="symlink"))
        self.assertIn("configuration refused", verdict)

    def test_panel_stopped_refusal_requires_no_device_io(self):
        verdict = self.run_result("farbspiel-nanoleaf-panel-readout", dict(error="not-paired"),
                                  dict(configuration="validated"), endpoints_after="80\n")
        self.assertIn("performed device I/O", verdict)

    def test_panel_runtime_mutation_fails_isolation(self):
        self.snapshot.side_effect = [dict(present=False), dict(present=True)]
        self.run_result("farbspiel-nanoleaf-panel-readout", dict(error="not-paired"),
                        dict(configuration="validated"))
        self.assertIn("changed the producer runtime directory", self.driver["results"][
            "farbspiel-nanoleaf-panel-readout/runtime-isolation"])

    def test_quiet_cursor_without_preamble_also_passes(self):
        verdict = self.run_result("farbspiel-nanoleaf-orientation-check",
                                  self.orientation_refusal(),
                                  dict(configuration="validated"),
                                  cursor_output="-- cursor: synthetic-cursor\n")
        self.assertEqual(verdict, "PASS")
        self.driver["hsb1like"].succeed.assert_any_call(
            "journalctl -b --no-pager --all -o json --after-cursor=synthetic-cursor"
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
                                  self.orientation_refusal(),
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
                        self.orientation_refusal(),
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
        result = self.orientation_refusal(running=True)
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


READY, FLICKER, OTHER = (True, False), (False, True), (False, False)
# Recorded run 49878464481, case v2/sky-present: sample at 31.4 s, renewal at 31.44 s.
RECORDED_RENEWALS = [1.2, 1.3, 11.4, 21.4, 31.44, 41.5, 51.5]
RECORDED = 62


def micros(seconds):
    return [round(value * 1_000_000) for value in seconds]


class MqttStayedConnected(unittest.TestCase):
    """OPS-1069: exactly one known flicker is accepted, everything else still fails."""

    def verdict(self, changes, renewals=RECORDED_RENEWALS, sign_ins=1, count=120, start=2):
        samples = [(i * 500_000 + 400_000, *(OTHER if i < start else READY)) for i in range(count)]
        for index, value in changes.items():
            samples[index] = (samples[index][0], *value)
        return support.mqtt_stayed_connected(samples, micros(renewals), sign_ins)

    def test_accepts_no_loss_and_the_recorded_flicker(self):
        self.assertTrue(self.verdict({}))
        self.assertTrue(self.verdict({RECORDED: FLICKER}))
        # A second sign-in alone is no loss; it only rules the exception out.
        self.assertTrue(self.verdict({}, sign_ins=2))

    def test_one_second_is_the_exact_limit_on_both_sides(self):
        for renewal, accepted in ((30.4, True), (32.4, True), (30.399999, False), (32.400001, False)):
            with self.subTest(renewal=renewal):
                self.assertEqual(self.verdict({RECORDED: FLICKER}, renewals=[renewal]), accepted)

    def test_everything_else_still_fails(self):
        for name, changes in (
            ("two in a row", {RECORDED: FLICKER, RECORDED + 1: FLICKER}),
            ("two single ones", {RECORDED: FLICKER, RECORDED + 20: FLICKER}),
            ("any other failure", {RECORDED: OTHER}),
            ("flicker, then another failure", {RECORDED: FLICKER, RECORDED + 1: OTHER}),
            ("flicker, another failure later", {RECORDED: FLICKER, RECORDED + 30: OTHER}),
            ("flicker away from a renewal", {RECORDED + 8: FLICKER}),
            ("flicker in the last sample", {119: FLICKER}),
            ("lost and not back", {i: OTHER for i in range(60, 120)}),
            ("never ready", {i: OTHER for i in range(120)}),
        ):
            with self.subTest(name):
                self.assertFalse(self.verdict(changes))
        self.assertFalse(self.verdict({RECORDED: FLICKER}, renewals=[]))
        for sign_ins in (0, 2):
            self.assertFalse(self.verdict({RECORDED: FLICKER}, sign_ins=sign_ins))
        self.assertFalse(support.mqtt_stayed_connected([], micros(RECORDED_RENEWALS), 1))

    def test_without_a_flicker_the_verdict_is_the_former_one(self):
        for seed in range(5000):
            draw = random.Random(seed)
            samples = [(i * 500_000, *draw.choice((READY,) * 5 + (OTHER,))) for i in range(draw.randint(1, 40))]
            ever = lost = last = False
            for _, ready, _ in samples:
                lost |= ever and not ready
                ever |= ready
                last = ready
            self.assertEqual(support.mqtt_stayed_connected(samples, micros(RECORDED_RENEWALS), 1), last and not lost)


class ObserveMqtt(unittest.TestCase):
    """The whole observer on a fake guest clock, HTTP answer and broker log."""

    STARTED = 1000.0

    def status(self, **changes):
        pendant = dict(id="pendant", state="ready", paired=True, mode="direct", playback=dict(mqtt="connected"),
                       connection=dict(blocked=None),
                       devices=[{"ieee": "0x00124b0000000001"}, {"ieee": "0x00124b0000000002"}])
        status = dict(contract_version=3, mqtt="connected", lights=[pendant])
        for key, value in changes.items():
            (status if key in ("contract_version", "mqtt") else pendant)[key] = value
        return status

    def observe(self, at, renewal=31.44, extra=(), service=()):
        """at: index of the 0.5 s sample -> status, HTTP code or exception. Samples start at 0.4 s."""
        clock = [self.STARTED + .4]

        def answer(url, timeout):
            index = round((clock[0] - self.STARTED - .4) / .5)
            what = at.get(index, self.status())
            if isinstance(what, Exception):
                raise what
            code, status = (what, self.status()) if isinstance(what, int) else (200, what)
            response = MagicMock(status=code, read=Mock(return_value=json.dumps(status).encode()))
            response.__enter__.return_value = response
            response.__exit__.return_value = False
            return response

        def sleep(seconds):
            clock[0] += seconds

        def rows(*selection):
            if selection[0] != "-u":
                return [{"__MONOTONIC_TIMESTAMP": str(round((self.STARTED + 5) * 1_000_000)), "MESSAGE": message}
                        for message in service]
            def row(seconds, message):
                return {"__MONOTONIC_TIMESTAMP": str(round((self.STARTED + seconds) * 1_000_000)), "MESSAGE": message}
            return [row(1, "1: New client connected from 127.0.0.1:5 as auto-A (p5, c1, k60, u'synthetic')."),
                    row(renewal, "1797447902: Received SUBSCRIBE from auto-A"),
                    row(45, "1797447902: Sending SUBACK to auto-A"),
                    *(row(seconds, message) for seconds, message in extra)]
        properties = dict(ExecMainStartTimestampMonotonic=str(int(self.STARTED * 1_000_000)),
                          InvocationID="i", NRestarts="0")
        output = io.StringIO()
        with patch.object(support, "unit_properties", return_value=properties), \
                patch.object(support, "journal_rows", side_effect=rows), \
                patch.object(support.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(support.time, "sleep", side_effect=sleep), \
                patch.object(support.urllib.request, "build_opener", return_value=Mock(open=answer)), \
                redirect_stdout(output):
            support.observe_mqtt()
        self.result = result = json.loads(output.getvalue())
        passed = result["api_connected"] is True and result["disconnected_after_connect"] is False
        return passed, result["accepted_flicker"]

    def offline(self, **changes):
        return self.status(state="offline", connection=dict(blocked="device-unreachable"), **changes)

    def test_only_the_known_flicker_passes_and_it_is_reported(self):
        self.assertEqual(self.observe({}), (True, None))
        self.assertEqual(self.observe({RECORDED: self.offline()}), (True, 31.4))
        # Offline before the first ready sample is the normal start, not a flicker.
        self.assertEqual(self.observe({0: self.offline(), 1: self.offline()}), (True, None))

    def test_each_other_field_at_the_same_moment_fails(self):
        for name, what in (
            ("mqtt disconnected", self.offline(mqtt="disconnected")),
            ("playback disconnected", self.offline(playback=dict(mqtt="disconnected"))),
            ("unpaired", self.offline(paired=False)),
            ("paired is a word", self.offline(paired="false")),
            ("wrong mode", self.offline(mode="home-assistant")),
            ("wrong contract", self.offline(contract_version=2)),
            ("other state", self.status(state="syncing", connection=dict(blocked="device-unreachable"))),
            ("other reason", self.status(state="offline", connection=dict(blocked="sync-unknown"))),
            ("connection is not an object", self.status(state="offline", connection="device-unreachable")),
            ("playback missing", self.offline(playback=None)),
            ("HTTP error", 503),
            ("no answer", OSError("refused")),
        ):
            with self.subTest(name):
                self.assertEqual(self.observe({RECORDED: what}), (False, None))

    def test_a_reconnect_in_the_window_rules_the_flicker_out(self):
        again = (31.3, "1: New client connected from 127.0.0.1:6 as auto-B (p5, c1, k60, u'synthetic').")
        self.assertEqual(self.observe({RECORDED: self.offline()}, extra=[again]), (False, None))

    def test_unreadable_broker_rows_are_ignored(self):
        rows = [(50, None), (51, [1, 2, 3])]
        self.assertEqual(self.observe({RECORDED: self.offline()}, extra=rows), (True, 31.4))

    def test_a_refusal_logged_as_bytes_is_still_seen(self):
        self.observe({}, service=["all fine", None])
        self.assertFalse(self.result["scheduler_refused"])
        self.observe({}, service=[list(b"v3-scheduler-refused \xff")])
        self.assertTrue(self.result["scheduler_refused"])

    def test_a_renewal_of_an_earlier_run_does_not_count(self):
        self.assertEqual(self.observe({1: self.offline()}, renewal=-.05), (False, None))
        self.assertEqual(self.observe({1: self.offline()}, renewal=.05), (True, .9))

    def test_place_and_number_of_flickers_decide(self):
        self.assertEqual(self.observe({RECORDED: self.offline(), RECORDED + 1: self.offline()}), (False, None))
        self.assertEqual(self.observe({RECORDED: self.offline(), 20: self.offline()}), (False, None))
        self.assertEqual(self.observe({119: self.offline()}, renewal=59.9), (False, None))
        # The renewal time uses the samples' zero point: 1.2 s away is too far.
        self.assertEqual(self.observe({RECORDED: self.offline()}, renewal=32.6), (False, None))
        self.assertEqual(self.observe({RECORDED: self.offline()}, renewal=32.3), (True, 31.4))


if __name__ == "__main__":
    unittest.main()
