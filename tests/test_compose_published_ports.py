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

    def test_repository_scan_sees_every_layout(self):
        spec = {"services": {"db": {"ports": ["5432:5432"]}}}
        for text in (json.dumps(spec), json.dumps(spec, indent=2), "name: a\nservices:\n", "{services: {db: {}}}", "'include': [a.yml]\n"):
            self.assertTrue(rule.mentions_compose_keys(text), text)
        self.assertFalse(rule.mentions_compose_keys('{"note": "services"}'))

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

    def filtered(self, *lines, ports=("1883:1883",), allow=("127.0.0.0/8", "192.168.1.0/24", "100.64.0.0/10"), network=None, files={}, **service):
        """The rule on hsb1 for a unit with these lines, next to a broker container."""
        broker = {"ports": list(ports), **service}
        spec = {"services": {"broker": broker}, "networks": {"default": network} if network else {}}
        unit = "\n".join(["[Service]", *lines, *(f"IPAddressAllow={net}" for net in allow), "IPAddressDeny=any"])
        own = {"192.168.1.101": ["hsb1", "hsb1.lan"], "100.64.0.7": []}
        return rule.own_address_problems("hsb1", {"stack": spec}, own, {"a.service": {"unit": unit, **files}})

    def test_the_unit_of_2026_12_06_fails(self):
        # farbspiel.service of hsb1 at 780de895e. The port was only in the credential file.
        unit = ['Environment="FARBSPIEL_ALLOWED_HOSTS=127.0.0.1,192.168.1.101,100.64.0.7,localhost,hsb1,hsb1.lan"',
                'Environment="FARBSPIEL_ALLOWED_NETWORKS=127.0.0.0/8,::1/128,192.168.1.0/24,100.64.0.0/10"',
                'Environment="FARBSPIEL_LISTEN_ADDRESSES=127.0.0.1,192.168.1.101,100.64.0.7"', 'Environment="FARBSPIEL_PORT=8766"',
                "LoadCredential=mqtt:/run/agenix/hsb1-mqtt-client-env"]
        self.assertEqual(self.filtered(*unit), [])
        found = self.filtered(*unit, 'Environment="FARBSPIEL_MQTT_HOST=192.168.1.101"')
        self.assertEqual(len(found), 1)
        self.assertIn("a.service: FARBSPIEL_MQTT_HOST uses the host's own address 192.168.1.101, names no port", found[0])

    def test_every_way_to_name_a_published_port_on_the_own_address_fails(self):
        for line in ("ExecStart=/bin/x --mqtt-host 192.168.1.101 --mqtt-port 1883", "ExecStart=/bin/x --listen 127.0.0.1 --mqtt-host=100.64.0.7",
                     'ExecStart=/bin/x "--mqtt-host" "192.168.1.101"', "ExecStart=/bin/x 192.168.1.101:1883", "Environment=BROKER=hsb1:1883",
                     "Environment=URL=mqtt://user@hsb1.lan:1883/topic", "Environment=URL=mqtt://[192.168.1.101]:1883",
                     r'"text","{\"listen\":[\"127.0.0.1\"],\"host\":\"192.168.1.101\",\"port\":1883}"',
                     r'"text","set -eu\nexec curl http://192.168.1.101:1883/\n"', "Environment=PEERS=192.168.1.5,192.168.1.101"):
            with self.subTest(line=line):
                self.assertEqual(len(self.filtered(line)), 1)
        for ports in (["1880-1890:1880-1890"], ["192.168.1.101:1883:1883"], ["0.0.0.0:1883:1883"], [{"target": 1883, "published": "1883"}]):
            with self.subTest(ports=ports):
                self.assertEqual(len(self.filtered("Environment=BROKER=192.168.1.101:1883", ports=ports)), 1)

    def test_what_the_filter_does_not_drop_passes(self):
        own = "Environment=BROKER=192.168.1.101:1883"
        for line in ("Environment=BROKER=127.0.0.1:1883", "Environment=BROKER=192.168.1.99:1883", "Environment=BROKER=192.168.1.101:1884",
                     "ExecStart=/bin/x --listen 100.64.0.7 --port 8475", "ListenStream=100.64.0.7:9109", "SocketBindAllow=192.168.1.101",
                     "Environment=PEERS=192.168.1.101/32", "Environment=FILE=/etc/hsb1/hsb1.json", "ExecStart=/bin/hsb1-watch",
                     r'"text","set -eu\n  # the broker on 192.168.1.101 is a container\nexit 0"'):
            with self.subTest(line=line):
                self.assertEqual(self.filtered(line), [])
        self.assertEqual(self.filtered(own, ports=["127.0.0.1:1883:1883"]), [])
        self.assertEqual(self.filtered(own, network_mode="host"), [])
        # An allow-list with the bridge network: Docker's own range, or the subnet that the stack names.
        subnet = {"ipam": {"config": [{"subnet": "10.253.254.0/29"}]}}
        self.assertEqual(self.filtered(own, allow=["172.16.0.0/12"]), [])
        self.assertEqual(self.filtered(own, allow=["any"]), [])
        self.assertEqual(self.filtered(own, allow=["10.253.254.0/24"], network=subnet), [])
        self.assertEqual(len(self.filtered(own, allow=["172.16.0.0/12"], network=subnet)), 1)
        self.assertEqual(len(self.filtered(own, allow=["172.18.0.0/16", "localhost"])), 1)

    def test_a_port_next_to_the_address_decides(self):
        for line in ("--host X --port P", '"--host" "X" "--port" "P"', "--port P --host X", "--mqtt-host=X --mqtt-port=P",
                     '{"broker":{"host":"X","port":P}}', "connect(host='X', port=P)",
                     "-h X -p P -t lights", '["-h","X","-p","P"]', 'HTTPConnection("X", P)', "connect('X',P)", "nc X P"):
            with self.subTest(line=line):
                line = "ExecStart=/bin/x " + line.replace("X", "192.168.1.101")
                self.assertEqual(self.filtered(line.replace("P", "8766")), [])
                self.assertEqual(len(self.filtered(line.replace("P", "1883"))), 1)
        own = "Environment=MQTT_HOST=192.168.1.101"
        self.assertEqual(self.filtered(own, "Environment=MQTT_PORT=8766"), [])
        self.assertEqual(len(self.filtered(own, "Environment=MQTT_PORT=1883")), 1)
        # The port of the next command on the same line says nothing.
        for end in (" | ", "; ", " && "):
            with self.subTest(end=end):
                line = end.join(["ExecStart=/bin/x -p 1883 -h 192.168.1.101 -t a", "/bin/y -h 192.168.1.102 -p 8883 -t a"])
                self.assertEqual(len(self.filtered(line)), 1)
        # Neither does the port of another setting.
        self.assertEqual(len(self.filtered(own, "Environment=PORT=8766")), 1)
        self.assertEqual(len(self.filtered("ExecStart=/bin/x --mqtt-host 192.168.1.101 --port 8766")), 1)
        self.assertEqual(len(self.filtered('ExecStart=/bin/x {"mqtt":{"host":"192.168.1.101"},"web":{"port":8766}}')), 1)

    def test_a_host_name_counts_in_any_case_and_only_as_an_address(self):
        for line in ("Environment=URL=mqtt://HSB1.lan:1883/topic", "Environment=BROKER=Hsb1:1883", "Environment=MQTT_HOST=HSB1",
                     "Environment=URL=http://HSB1/", "ExecStart=mosquitto_sub -h hsb1 -p 1883 -t lights", "ExecStart=mosquitto_sub -h hsb1 -t lights",
                     "ExecStart=/bin/x --host hsb1", "Environment=HOST=hsb1", 'ExecStart=/bin/x connect("hsb1", 1883)'):
            with self.subTest(line=line):
                self.assertEqual(len(self.filtered(line)), 1)
        for line in ("Environment=HOSTNAME=hsb1", "Environment=HOSTNAME=HSB1", "ExecStart=/bin/x --name hsb1", "Description=Lights of hsb1",
                     "ExecStart=mosquitto_sub -h hsb1 -p 8766", "Description=hsb1, 80-90 lights", "Environment=PEERS=hsb1,192.168.1.5"):
            with self.subTest(line=line):
                self.assertEqual(self.filtered(line), [])

    def test_source_scripts_are_read(self):
        path = "/nix/store/" + "a" * 32 + "-gateway.py"
        unit = f"ExecStart=/bin/python3 {path} --listen 100.64.0.7"
        self.assertEqual(self.filtered(unit, files={path: "PORT = 8475\n"}), [])
        self.assertIn("did not get the text of gateway.py", self.filtered(unit)[0])
        # A generated script comes under the name of its derivation.
        self.assertEqual(self.filtered(unit, files={"/nix/store/" + "b" * 32 + "-gateway.py.drv": ""}), [])
        for text in ('parser.add_argument("--mqtt-host", default="192.168.1.101")', 'BROKER = ("hsb1.lan", 1883)', 'client.connect("192.168.1.101", 1883)'):
            with self.subTest(text=text):
                self.assertEqual(len(self.filtered(unit, files={path: text})), 1)
        for text in ('parser.add_argument("--listen", default="192.168.1.101")', "hsb1 stores only the hash", "# broker: 192.168.1.101",
                     'ALLOWED_HOSTS = frozenset(\n    host + suffix\n    for host in ("127.0.0.1", "192.168.1.101", "hsb1", "hsb1.lan")\n)'):
            with self.subTest(text=text):
                self.assertEqual(self.filtered(unit, files={path: text}), [])
        self.assertEqual(len(self.filtered(unit, files={path: 'ALLOWED_HOSTS = 1\n\nconnect("192.168.1.101")'})), 1)

    def test_a_host_without_addresses_fails(self):
        self.assertTrue(rule.own_address_problems("hsb1", {}, {}, {}))

    def test_repository_files_are_found(self):
        files = rule.compose_files()
        self.assertIn("hosts/csb1/docker/hausv-next/compose.yml", files)
        self.assertNotIn(rule.EXAMPLE, files)


if __name__ == "__main__":
    unittest.main()
