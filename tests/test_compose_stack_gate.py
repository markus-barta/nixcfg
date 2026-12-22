"""Keep the compose gate usable after a host retires its migration YAML."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import compose_stack_gate as gate


FOLDER = f"/nix/store/{'a' * 32}-container-ca-certificates"
NO_ROOTS = {"services": [], "nodeServices": [], "folder": FOLDER}


class ComposeStackGateTest(unittest.TestCase):
    def test_discovers_nix_and_legacy_hosts_once(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            for relative in (
                "hosts/hsb1/docker/compose-spec.nix",
                "hosts/csb0/docker/compose-spec.nix",
                "hosts/csb0/docker/docker-compose.yml",
            ):
                path = repo / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            with patch.object(gate, "REPO", repo):
                self.assertEqual(gate.known_hosts(), ["csb0", "hsb1"])

    def test_nix_baseline_uses_the_host_spec_option(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(gate, "REPO", Path(directory)), patch.object(
                gate, "run", return_value='{"services": {}}'
            ) as run:
                self.assertEqual(gate.original_spec("hsb1"), {"services": {}})
                run.assert_called_once_with(
                    ["nix", "eval", "--impure", "--json", "--file",
                     str(Path(directory) / "tests/compose-stack-eval.nix"), "hsb1.spec"]
                )

    def test_rendering_still_rejects_changed_services_mounts_and_dns(self):
        expected = {
            "services": {
                "edge": {"network_mode": "host", "volumes": ["/data:/data"]},
                "bridge": {"image": "example:1"},
            }
        }
        rendered = json.loads(json.dumps(expected))
        rendered["services"]["edge"]["dns"] = ["192.0.2.1"]
        mutants = {}
        for name in ("dropped service", "changed mount", "missing host DNS", "bridge DNS", "project"):
            mutants[name] = json.loads(json.dumps(rendered))
        del mutants["dropped service"]["services"]["bridge"]
        mutants["changed mount"]["services"]["edge"]["volumes"] = ["/wrong:/data"]
        del mutants["missing host DNS"]["services"]["edge"]["dns"]
        mutants["bridge DNS"]["services"]["bridge"]["dns"] = ["192.0.2.1"]
        mutants["project"]["name"] = "changed"
        for name, spec in [("valid", rendered), *mutants.items()]:
            with self.subTest(name=name), patch.object(gate, "original_spec", return_value=expected), patch.object(
                gate, "rendered_spec", return_value=spec
            ), patch.object(gate, "host_roots", return_value=NO_ROOTS), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gate.check("fixture"), name == "valid")

    def test_host_roots_go_to_the_listed_services_only(self):
        mount = f"{FOLDER}:/etc/ssl/certs:ro"
        node = ["NODE_OPTIONS=--use-openssl-ca", "SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt"]
        listed = {"services": ["go", "node"], "nodeServices": ["node"], "folder": FOLDER}
        expected = {
            "services": {
                "go": {"image": "go:1"},
                "node": {"image": "node:1", "volumes": ["data:/data"], "environment": ["TZ=UTC"]},
                "other": {"image": "other:1", "volumes": ["/other:/other"]},
            }
        }
        rendered = json.loads(json.dumps(expected))
        rendered["services"]["go"]["volumes"] = [mount]
        rendered["services"]["node"]["volumes"].append(mount)
        rendered["services"]["node"]["environment"] += node
        mutants = {}
        for name in ("not mounted", "writable", "other folder", "stale folder", "not listed", "no Node variables", "own mount gone"):
            mutants[name] = json.loads(json.dumps(rendered))["services"]
        del mutants["not mounted"]["go"]["volumes"]
        mutants["writable"]["go"]["volumes"] = [mount.removesuffix(":ro")]
        mutants["other folder"]["go"]["volumes"] = ["/tmp:/etc/ssl/certs:ro"]
        mutants["stale folder"]["go"]["volumes"] = [mount.replace("a" * 32, "b" * 32)]
        mutants["not listed"]["other"]["volumes"].append(mount)
        mutants["no Node variables"]["node"]["environment"] = ["TZ=UTC"]
        mutants["own mount gone"]["node"]["volumes"] = [mount]
        for name, services in [("valid", rendered["services"]), *mutants.items()]:
            with self.subTest(name=name), patch.object(gate, "original_spec", return_value=expected), patch.object(
                gate, "rendered_spec", return_value={"services": services}
            ), patch.object(gate, "host_roots", return_value=listed), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gate.check("fixture"), name == "valid")

    def judge(self, authored, rendered, listed):
        with patch.object(gate, "original_spec", return_value={"services": authored}), patch.object(
            gate, "rendered_spec", return_value={"services": rendered}
        ), patch.object(gate, "host_roots", return_value={**listed, "folder": FOLDER}), contextlib.redirect_stdout(io.StringIO()):
            return gate.check("fixture")

    def test_a_list_that_cannot_work_fails_without_the_module(self):
        """The module refuses these too, but the gate also runs on its own."""
        mount = f"{FOLDER}:/etc/ssl/certs:ro"
        node = {"NODE_OPTIONS": "--use-openssl-ca", "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt"}
        self.assertFalse(self.judge({"a": {"image": "a"}}, {"a": {"image": "a", "environment": node}}, {"services": [], "nodeServices": ["a"]}))
        for own in ({"SSL_CERT_DIR": "/own"}, ["SSL_CERT_DIR=/own"], {"SSL_CERT_FILE": "/own.pem"}, ["SSL_CERT_FILE=/own.pem"]):
            service = {"image": "a", "environment": own}
            with self.subTest(own=own):
                self.assertFalse(self.judge({"a": service}, {"a": {**service, "volumes": [mount]}}, {"services": ["a"], "nodeServices": []}))
        for target, valid in (("/etc/ssl/certs/ca-certificates.crt", False), ("/etc/ssl//certs/", False), ("/etc/ssl/./certs/x", False), ("/etc/ssl/certs-own", True), ("/data", True)):
            for own in (f"/own:{target}:ro", {"type": "bind", "source": "/own", "target": target}):
                with self.subTest(own=own):
                    self.assertEqual(self.judge({"a": {"volumes": [own]}}, {"a": {"volumes": [own, mount]}}, {"services": ["a"], "nodeServices": []}), valid)
        # NODE_OPTIONS matters only where the module sets it.
        service = {"image": "a", "environment": {"NODE_OPTIONS": "--trace-warnings"}}
        self.assertTrue(self.judge({"a": service}, {"a": {**service, "volumes": [mount]}}, {"services": ["a"], "nodeServices": []}))

    def test_a_name_listed_twice_counts_once(self):
        mount = f"{FOLDER}:/etc/ssl/certs:ro"
        for mounts, valid in (([mount], True), ([mount, mount], False)):
            with self.subTest(mounts=len(mounts)):
                self.assertEqual(self.judge({"a": {}}, {"a": {"volumes": list(mounts)}}, {"services": ["a", "a"], "nodeServices": []}), valid)

    def test_an_empty_field_of_the_author_stays(self):
        mount = f"{FOLDER}:/etc/ssl/certs:ro"
        node = {"NODE_OPTIONS": "--use-openssl-ca", "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt"}
        listed = {"services": ["a"], "nodeServices": ["a"]}
        for empty, added in (({}, node), ([], [f"{key}={value}" for key, value in node.items()])):
            with self.subTest(empty=empty):
                self.assertTrue(self.judge({"a": {"volumes": [], "environment": empty}}, {"a": {"volumes": [mount], "environment": added}}, listed))
                self.assertTrue(self.judge({"a": {}}, {"a": {"volumes": [mount], "environment": added}}, listed))

    def test_whatever_breaks_the_check_fails_the_gate(self):
        """A service that is null raised an AttributeError, which passed as "not migrated yet"."""
        listed = {"services": ["go"], "nodeServices": [], "folder": FOLDER}
        for name, rendered in (("null service", {"services": {"go": None}}), ("no evaluation", RuntimeError("attribute 'composeStack' missing"))):
            with self.subTest(name), patch.object(gate, "known_hosts", return_value=["fixture"]), patch.object(
                gate.sys, "argv", ["gate", "fixture"]
            ), patch.object(gate, "original_spec", return_value={"services": {"go": {"image": "go:1"}}}), patch.object(
                gate, "rendered_spec", side_effect=[rendered]
            ), patch.object(gate, "host_roots", return_value=listed), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gate.main(), 1)

    def test_hsb1_retirement_rejects_v1_and_wrong_v2_port(self):
        for port, v1, valid in ((8080, False, True), (8082, False, False), (8080, True, False)):
            services = {"pixdcon2-edge": {"environment": [f"WEB_PORT={port}"]}}
            if v1:
                services["pixdcon"] = {"image": "retired"}
            spec = {"services": services}
            with self.subTest(port=port, v1=v1), patch.object(
                gate, "original_spec", return_value=spec
            ), patch.object(gate, "rendered_spec", return_value=spec), patch.object(
                gate, "host_roots", return_value=NO_ROOTS
            ), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gate.check("hsb1"), valid)


if __name__ == "__main__":
    unittest.main()
