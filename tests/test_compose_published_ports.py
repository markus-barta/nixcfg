"""OPS-246: the rule must see every way in which Compose can publish a port."""

import json
import unittest
from unittest.mock import patch

import compose_published_ports as rule


def check(entry, allowed=()):
    with patch.object(rule, "ALLOWED", {"host": dict.fromkeys(allowed, "reason")}):
        return rule.problems("host", {"stack": {"services": {"db": {"ports": [entry]}}}})


class PublishedPortsTest(unittest.TestCase):
    def test_all_interfaces_fail(self):
        for entry, port in {
            "8080:80": "8080:80/tcp",
            "8080:80/udp": "8080:80/udp",
            "0.0.0.0:8080:80": "8080:80/tcp",
            "[::]:8080:80": "8080:80/tcp",
            ":::8080:80": "8080:80/tcp",
            "8000-8005:9000-9005": "8000-8005:9000-9005/tcp",
            "80": "random:80/tcp",
            80: "random:80/tcp",
            "0.0.0.0::80": "random:80/tcp",
            "${PORT}:80": "${PORT}:80/tcp",
        }.items():
            with self.subTest(entry=entry):
                self.assertIn(f"db publishes {port} on ", check(entry)[0])
                self.assertEqual(check(entry, [f"db {port}"]), [])

    def test_all_interfaces_fail_in_long_syntax(self):
        for entry, port in [
            ({"target": 80, "published": "8080"}, "8080:80/tcp"),
            ({"target": 80, "published": 8080, "host_ip": "0.0.0.0", "protocol": "udp"}, "8080:80/udp"),
            ({"target": 80, "published": "8080", "host_ip": "::"}, "8080:80/tcp"),
            ({"target": 80, "published": "8080", "host_ip": None}, "8080:80/tcp"),
            ({"target": 80, "published": "8000-8005", "mode": "host"}, "8000-8005:80/tcp"),
            ({"target": 80}, "random:80/tcp"),
        ]:
            with self.subTest(entry=entry):
                self.assertIn(f"db publishes {port} on ", check(entry)[0])
                self.assertEqual(check(entry, [f"db {port}"]), [])

    def test_public_and_unknown_addresses_fail(self):
        for address in ["203.0.113.7", "100.128.0.1", "172.32.0.1", "[2001:db8::1]", "${ADDRESS}", "localhost"]:
            with self.subTest(address=address):
                self.assertTrue(check(f"{address}:8080:80"))

    def test_loopback_tailnet_and_lan_pass(self):
        for entry in [
            "127.0.0.1:5432:5432",
            "127.0.0.1:5432:5432/udp",
            "127.0.0.1:8000-8005:8000-8005",
            "127.0.0.1::5432",
            "[::1]:5432:5432",
            "::1:5432:5432",
            "100.64.0.4:8088:8080",
            "[fd7a:115c:a1e0::4]:8088:8080",
            "192.168.1.100:8378:8378",
            {"target": 8080, "published": "8099", "host_ip": "100.64.0.4", "protocol": "tcp"},
        ]:
            with self.subTest(entry=entry):
                self.assertEqual(check(entry), [])

    def test_defaults_of_variables_are_read_whole(self):
        self.assertEqual(check("127.0.0.1:${PORT:-8080}:80"), [])
        self.assertIn("db publishes ${PORT}:80/tcp on all interfaces", check("${PORT:-8080}:80")[0])
        self.assertTrue(check("${ADDRESS:-127.0.0.1}:8080:80"))

    def test_content_decides_what_a_compose_file_is(self):
        self.assertTrue(rule.is_compose({"include": ["/opt/vendor/compose.yaml"]}))
        self.assertTrue(rule.is_compose({"services": {"db": {}}, "x-common": {}}))
        self.assertTrue(rule.is_compose({"include": ["a.yml"], "x-env": {"env_file": "a.env"}}))
        self.assertFalse(rule.is_compose({"services": ["db"]}))
        self.assertFalse(rule.is_compose({"services": {"db": "active"}}))
        self.assertFalse(rule.is_compose({"include": ["other.yml"], "stages": ["build"]}))
        db = {"services": {"db": {"ports": ["5432:5432"]}}}
        files = {"compose/x/docker-compose.yml": db, "docker-compose/relay.yml": json.dumps(db), "stack.json": json.dumps(db),
                 "app/settings.json": "{}", "app/list.yml": "a: 1\n", "app/generated.yml": {"fromSource": "/nix/store/x-generated.yml"},
                 "hausv-next/compose.yml": {"fromSource": "/nix/store/x-source/hosts/csb1/docker/hausv-next/compose.yml"}}
        self.assertEqual(list(rule.host_specs(files)), ["compose/x/docker-compose.yml", "docker-compose/relay.yml", "stack.json"])
        for name, content in {"relay.yml": "services:\n  db: {}\n", "docker-compose/relay.yml": {"fromSource": "/nix/store/x-relay.yml"}}.items():
            with self.assertRaises(SystemExit):
                rule.host_specs({name: content})

    def test_repository_scan_sees_json_in_any_layout(self):
        spec = {"services": {"db": {"ports": ["5432:5432"]}}}
        for text in (json.dumps(spec), json.dumps(spec, indent=2)):
            self.assertTrue(rule.mentions_compose_keys("relay/relay.json", text))
        self.assertFalse(rule.mentions_compose_keys("relay/relay.json", '{"note": "services"}'))
        self.assertTrue(rule.mentions_compose_keys("stack.yml", "name: a\nservices:\n"))

    def test_exception_is_exact(self):
        self.assertEqual(check("443:443", ["db 443:443/tcp"]), [])
        for entry in ["443:443/udp", "443:5432", "5432:443"]:
            with self.subTest(entry=entry):
                self.assertTrue(check(entry, ["db 443:443/tcp"]))
        self.assertTrue(check("443:443", ["web 443:443/tcp"]))

    def test_stale_exception_fails(self):
        # Also what stops an evaluation that returns no ports at all from passing.
        self.assertIn("nothing publishes 'db 80:80/tcp'", check("127.0.0.1:80:80", ["db 80:80/tcp"])[0])
        for host in rule.ALLOWED:
            with self.subTest(host=host):
                self.assertTrue(rule.problems(host, {}))

    def test_ports_from_elsewhere_fail(self):
        self.assertTrue(rule.problems("x", {"stack": {"include": ["other.yml"], "services": {}}}))
        self.assertTrue(rule.problems("x", {"stack": {"services": {"db": {"extends": {"service": "web"}}}}}))

    def test_repository_files_are_found(self):
        files = rule.compose_files()
        self.assertIn("hosts/csb1/docker/hausv-next/compose.yml", files)
        self.assertNotIn(rule.EXAMPLE, files)


if __name__ == "__main__":
    unittest.main()
