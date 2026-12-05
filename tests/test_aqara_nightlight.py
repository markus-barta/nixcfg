"""OPS-496: offline counter, miio retry, wire payload and HTTP boundary tests."""

import base64
import hashlib
import importlib.util
import io
import json
import logging
import os
import shutil
import stat
import re
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode
from unittest.mock import MagicMock, Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "hosts/hsb1/aqara-nightlight.py"


class PageParser(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.ids = {}
        self.elements = []
        self.raw_elements = []
        self.feed(page)

    def handle_starttag(self, tag, attributes):
        self.raw_elements.append((tag, attributes))
        attributes = dict(attributes)
        self.elements.append((tag, attributes))
        if "id" in attributes:
            if attributes["id"] in self.ids:
                raise AssertionError("duplicate page id: " + attributes["id"])
            self.ids[attributes["id"]] = (tag, attributes)


try:
    # Pure exception definitions only; importing the protocol is never needed.
    from miio.exceptions import DeviceException
except ImportError:
    class DeviceException(Exception):
        """Stdlib-only fallback; also run these tests with upstream definitions."""


class FakeDeviceError(DeviceException):
    pass


def load(page=True, *, state_directory=None, page_file=None):
    # Stub the device protocol; never open UDP sockets in this suite.
    miio = types.ModuleType("miio")
    miio.DeviceError = FakeDeviceError
    miio.DeviceException = DeviceException
    protocol = types.ModuleType("miio.miioprotocol")
    protocol.MiIOProtocol = Mock()
    spec = importlib.util.spec_from_file_location("aqara_nightlight", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    if state_directory is not None:
        module._TEST_STATE_DIRECTORY = state_directory
    with patch.dict(sys.modules, {"miio": miio, "miio.miioprotocol": protocol}):
        spec.loader.exec_module(module)
    if page_file is not None:
        original_load_page = module._load_page
        module._load_page = lambda: original_load_page(page_file)
    if page:
        module._load_page()
    return module


class StateDirectoryTest(unittest.TestCase):
    def test_production_uses_only_the_canonical_systemd_root(self):
        for configured in (None, "/var/lib/aqara-nightlight"):
            with self.subTest(configured=configured), patch.dict(os.environ, {}, clear=True):
                if configured is not None:
                    os.environ["STATE_DIRECTORY"] = configured
                module = load(page=False)
            root = Path("/var/lib/aqara-nightlight").resolve()
            self.assertEqual(module.STATE_DIRECTORY, root)
            self.assertEqual(Path(module.ID_FILE), root / "msgid")
            self.assertEqual(module.PRESET_FILE, root / "presets.json")
            self.assertEqual(module.SETTINGS_FILE, root / "settings.json")
            self.assertEqual(module.FEED_FILE, root / "desk-counts.json")

    def test_invalid_or_noncanonical_environment_fails_before_file_io(self):
        for configured in ("", "relative", "/tmp", "/var/lib/aqara-nightlight/../aqara-nightlight",
                           "/var/lib//aqara-nightlight", "/var/lib/aqara-nightlight/.",
                           "/var/lib/aqara-nightlight/", "//var/lib/aqara-nightlight",
                           "/var/lib/aqara-nightlight:/tmp"):
            with self.subTest(configured=configured), patch.dict(os.environ, {"STATE_DIRECTORY": configured}), patch.object(Path, "open") as opened:
                with self.assertRaises(ValueError):
                    load(page=False)
                opened.assert_not_called()

    def test_test_override_is_explicit_resolved_and_validated_at_import(self):
        with tempfile.TemporaryDirectory() as directory:
            module = load(page=False, state_directory=directory)
            self.assertEqual(module.STATE_DIRECTORY, Path(directory).resolve())
            with patch.dict(os.environ, {"STATE_DIRECTORY": "/tmp/changed-after-import"}):
                self.assertEqual(module.PRESET_FILE, Path(directory).resolve() / "presets.json")
        for directory in ("relative", "/tmp/../tmp", "/tmp//state", "/tmp/state/"):
            with self.subTest(directory=directory), self.assertRaises(ValueError):
                load(page=False, state_directory=directory)

    def test_query_hub_cannot_be_used_as_a_state_filename(self):
        with tempfile.TemporaryDirectory() as directory:
            module = load(page=False, state_directory=directory)
            with patch("builtins.open") as opened:
                for hub in ("../msgid", "plug/../../outside", "/tmp/outside", "__proto__"):
                    with self.subTest(hub=hub), self.assertRaises(ValueError):
                        with module._color_transaction(hub):
                            self.fail("invalid hub entered a state transaction")
                opened.assert_not_called()
            for hub, filename in (("plug", "last-color-plug.json"), ("round", "last-color-round.json"),
                                  ("kg", "last-color-kg.json")):
                with module._color_transaction(hub) as path:
                    self.assertEqual(path, Path(directory).resolve() / filename)
            self.assertEqual(sorted(p.name for p in Path(directory).iterdir()),
                             ["last-color-kg.json.lock", "last-color-plug.json.lock", "last-color-round.json.lock"])


class CounterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.module = load()
        self.path = Path(self.tmp.name, "msgid")
        self.module.ID_FILE = str(self.path)

    def test_counter_survives_reload(self):
        self.path.write_text("4000")
        self.assertEqual(self.module._next_id(), 4001)
        fresh = load()
        fresh.ID_FILE = str(self.path)
        self.assertEqual(fresh._next_id(), 4257)  # unspent reserved IDs are discarded

    def test_counter_never_wraps_and_corrupt_state_fails_closed(self):
        for state in ("", "corrupt", "-1", str(self.module.ID_LIMIT)):
            with self.subTest(state=state):
                self.path.write_text(state)
                with self.assertRaises(ValueError):
                    self.module._next_id()
                self.assertEqual(self.path.read_text(), state)
        self.path.write_text("9998")
        self.assertEqual(self.module._next_id(), 9999)
        self.assertEqual(self.module._next_id(), 10000)

    def test_concurrent_threads_get_distinct_ids(self):
        self.path.write_text("100")
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(lambda _: self.module._next_id(), range(80)))
        self.assertEqual(sorted(ids), list(range(101, 181)))

    def test_independent_processes_share_the_file_lock(self):
        self.path.write_text("100")
        program = """
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / 'tests'))
from test_aqara_nightlight import load
module = load()
module.ID_FILE = sys.argv[2]
print(','.join(str(module._next_id()) for _ in range(40)))
"""
        children = [subprocess.Popen(
            [sys.executable, "-B", "-c", program, str(ROOT), str(self.path)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) for _ in range(4)]
        ids = []
        for child in children:
            stdout, stderr = child.communicate(timeout=15)
            self.assertEqual(child.returncode, 0, stderr)
            ids.extend(map(int, stdout.strip().split(",")))
        self.assertEqual(len(set(ids)), 160)
        expected = sorted(start+i for start in (101,357,613,869) for i in range(40))
        self.assertEqual(sorted(ids), expected)
        self.assertEqual(int(self.path.read_text()), 1124)


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        self.module = load()
        self.ids = patch.object(self.module, "_next_id", side_effect=range(101, 120)).start()
        self.sleep = patch.object(self.module.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def fake_protocol(self, outcome=None):
        protocol = Mock()
        def send(*args, **kwargs):
            protocol._MiIOProtocol__id = kwargs["extra_parameters"]["id"]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome or ["ok"]
        protocol.send.side_effect = send
        return protocol

    def test_handshake_and_timeout_contract(self):
        protocol = self.module.MiIOProtocol.return_value
        handshake = self.module.MiIOProtocol.discover.return_value
        self.assertIs(self.module._connect("plug"), protocol)
        self.module.MiIOProtocol.assert_called_once_with("192.168.1.106", timeout=1.5)
        self.module.MiIOProtocol.discover.assert_called_once_with("192.168.1.106", timeout=1.5)
        protocol.send_handshake.assert_not_called()
        self.assertTrue(protocol._discovered)
        self.assertIs(protocol.token, handshake.checksum)

    def test_retry_rehandshakes_and_uses_new_id_without_library_retry(self):
        lost, good = self.fake_protocol(TimeoutError()), self.fake_protocol()
        with patch.object(self.module, "_connect", side_effect=[lost, good]) as connect:
            self.assertEqual(self.module.call("plug", "set_rgb", [1]), (["ok"], 2))
            self.assertEqual(self.module.call("plug", "get_prop"), (["ok"], 1))
        self.assertEqual(connect.call_count, 2)
        self.assertEqual(lost._MiIOProtocol__id, 101)
        self.assertEqual(good._MiIOProtocol__id, 103)
        lost.send.assert_called_once_with("set_rgb", [1], retry_count=0, extra_parameters={"id":101})
        good.send.assert_has_calls([call("set_rgb", [1], retry_count=0, extra_parameters={"id":102}), call("get_prop", [], retry_count=0, extra_parameters={"id":103})])
        self.sleep.assert_called_once_with(0.15)

    def test_exactly_four_attempts_then_no_cached_session_or_exception_payload(self):
        peers = [self.fake_protocol(TimeoutError("private-packet-fixture")) for _ in range(4)]
        with patch.object(self.module, "_connect", side_effect=peers) as connect:
            with self.assertRaises(RuntimeError) as caught:
                self.module.call("round", "get_prop")
        self.assertEqual(connect.call_count, 4)
        self.assertEqual(self.ids.call_count, 4)
        self.assertNotIn("round", self.module._dev)
        self.assertNotIn("private-packet-fixture", str(caught.exception))
        self.assertEqual(self.module.error_response(caught.exception), {
            "ok": False, "error": "Hub antwortet nicht (4 Versuche)",
            "code": "hub_unavailable", "attempts": 4,
        })
        self.assertEqual([p._MiIOProtocol__id for p in peers], [101, 102, 103, 104])

    def test_handshake_failure_gets_a_fresh_handshake(self):
        peer = self.fake_protocol()
        with patch.object(self.module, "_connect", side_effect=[TimeoutError(), peer]) as connect:
            self.assertEqual(self.module.call("round", "get_prop"), (["ok"], 2))
        self.assertEqual(connect.call_count, 2)
        self.assertEqual(self.ids.call_count, 2)

    def test_device_verdict_is_not_retried(self):
        peer = self.fake_protocol(FakeDeviceError("private-packet-fixture"))
        with patch.object(self.module, "_connect", return_value=peer) as connect:
            with self.assertRaises(FakeDeviceError):
                self.module.call("plug", "set_rgb", [1])
        connect.assert_called_once()
        self.sleep.assert_not_called()

    def test_unknown_hub_never_connects(self):
        with patch.object(self.module, "_connect") as connect:
            with self.assertRaises(ValueError):
                self.module.call("192.0.2.1", "get_prop")
        connect.assert_not_called()

    def test_same_hub_serialized_but_other_hub_can_proceed(self):
        entered, release = threading.Event(), threading.Event()
        peer, other = self.fake_protocol(), self.fake_protocol()
        def block(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise AssertionError("fixture timed out")
            return ["ok"]
        peer.send.side_effect = block
        self.module._dev.update(plug=peer, round=other)
        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(self.module.call, "plug", "get_prop")
            try:
                self.assertTrue(entered.wait(2))
                second = pool.submit(self.module.call, "plug", "get_prop")
                independent = pool.submit(self.module.call, "round", "get_prop")
                self.assertEqual(independent.result(timeout=2), (["ok"], 1))
                self.assertEqual(peer.send.call_count, 1)
                self.assertFalse(second.done())
            finally:
                release.set()
            self.assertEqual(first.result(timeout=2), (["ok"], 1))
            self.assertEqual(second.result(timeout=2), (["ok"], 1))


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.module = load()
        self.module.STATE_DIRECTORY = Path(self.tmp.name)
        self.module.PRESET_FILE = Path(self.tmp.name, "presets.json")

    def test_light_wire_encoding_clamping_and_300ms_echo(self):
        for hub, maximum in (("round", 50), ("plug", 100)):
            for brightness in (-1, 0, 10, 50, 51, 80, 100, 101):
                with self.subTest(hub=hub, brightness=brightness), patch.object(self.module, "call", return_value=(["ok"], 1)) as send, patch.object(self.module.time, "sleep") as sleep:
                    result = self.module.set_light(hub, "#FF8C28", brightness)
                    expected = max(0, min(maximum, brightness))
                    packed = (expected << 24) | 0xFF8C28
                    self.assertEqual(send.call_args_list, [call(hub, "set_rgb", [packed]), call(hub, "set_rgb", [packed], attempts=1)])
                    sleep.assert_called_once_with(0.3)
                    self.assertEqual(result["brightness"], expected)
                    self.assertEqual(result["bri"], expected)
                    self.assertIs(result["capped"], brightness > maximum)

    def test_failed_echo_does_not_erase_first_ack(self):
        with patch.object(self.module, "call", side_effect=[(["ok"], 2), RuntimeError()]), patch.object(self.module.time, "sleep"):
            result = self.module.set_light("plug", "FF8C28", 10)
        self.assertTrue(result["ok"])
        self.assertEqual(result["versuche"], 2)

    def test_readback_and_quiet_sound_and_stop_payloads(self):
        with patch.object(self.module, "call", return_value=([(10 << 24) | 0xFF8C28, 42], 1)) as send:
            value = self.module.get_light("round")
        self.assertEqual((value["brightness"], value["rgb"], value["illumination"]), (10, "FF8C28", 42))
        send.assert_called_once_with("round", "get_prop", ["rgb", "illumination"])
        with patch.object(self.module, "call", return_value=(["ok"], 1)) as send:
            self.module.play_tone("round", "27")
            self.module.play_tone("plug", 20, 10)
            self.module.stop_sound("round")
        self.assertEqual(send.call_args_list, [call("round", "play_music_new", ["27", 15]), call("plug", "play_music_new", ["20", 10]), call("round", "set_sound_playing", ["off"])])

    def test_invalid_color_and_tone_do_not_contact_hub(self):
        with patch.object(self.module, "call") as send:
            for color in ("1000000", "-12345", "notrgb"):
                with self.assertRaises(ValueError):
                    self.module.set_light("plug", color, 10)
            with self.assertRaises(ValueError):
                self.module.play_tone("plug", 5001)
        send.assert_not_called()

    def test_tone_volume_is_capped_on_the_wire(self):
        for volume, expected in ((-1, 0), (0, 0), (15, 15), (40, 40), (41, 40), (100, 40)):
            with self.subTest(volume=volume), patch.object(self.module, "call", return_value=(["ok"], 1)) as send:
                result = self.module.play_tone("plug", 27, volume)
                send.assert_called_once_with("plug", "play_music_new", ["27", expected])
                self.assertEqual(result["vol"], expected)

    def test_http_and_cli_enforce_the_volume_cap(self):
        with patch.object(self.module, "call", return_value=(["ok"], 1)) as send:
            handler = self.request("/tone?hub=plug&id=27&vol=100", method="POST")
            self.assertEqual(json.loads(handler._reply.call_args.args[0])["vol"], 40)
            with patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(self.module.main(["tone", "plug", "27", "100"]), 0)
            self.assertEqual(json.loads(output.getvalue())["vol"], 40)
        self.assertEqual(send.call_args_list, [call("plug", "play_music_new", ["27", 40])] * 2)

    def test_all_25_tones_and_ui_defaults(self):
        tones = [tone for _, items in self.module.TONES for tone in items]
        self.assertEqual([i for i, _ in tones], list(range(9)) + list(range(10, 16)) + list(range(20, 30)))
        self.assertEqual(len(tones), 25)
        for i, name in tones:
            self.assertIn(f'data-t="{i}"', self.module.PAGE)
            self.assertIn(name, self.module.PAGE)
        page = PageParser(self.module.PAGE)
        for key, low, high, default in (("bri", "0", "100", "0"), ("vol", "0", "40", "15")):
            attributes = page.ids[key][1]
            self.assertEqual([attributes[k] for k in ("min", "max", "value")], [low, high, default])
        self.assertEqual(page.ids["col"][1]["value"], "#5c0701")

    def test_allowed_peers_cover_only_loopback_lan_and_tailnet(self):
        for peer in ("127.0.0.1", "::1", "192.168.1.42", "100.64.0.1", "100.127.255.254"):
            self.assertTrue(self.module.allowed_peer(peer), peer)
        for peer in ("192.168.2.1", "100.63.255.255", "100.128.0.1", "203.0.113.1", "2001:db8::1", "invalid"):
            self.assertFalse(self.module.allowed_peer(peer), peer)

    def request(self, path, peer="192.168.1.42", headers=None, method="GET", body=None):
        handler = object.__new__(self.module.H)
        handler.path, handler.client_address = path, (peer, 12345)
        handler.command = method
        handler.headers = Message()
        for name, value in headers if headers is not None else [("Host", "hsb1:8765"), ("X-Nightlight", "1")]:
            handler.headers[name] = value
        if body is not None:
            raw = body if isinstance(body, bytes) else json.dumps(body).encode()
            handler.rfile = io.BytesIO(raw)
            if "Content-Length" not in handler.headers:
                handler.headers["Content-Length"] = str(len(raw))
            if "Content-Type" not in handler.headers:
                handler.headers["Content-Type"] = "application/json"
        handler._reply = Mock()
        handler.send_error = Mock()
        getattr(handler, "do_" + method)()
        return handler

    def parsed_request(self, raw):
        request = Mock()
        request.makefile.return_value = io.BytesIO(raw)
        output = io.BytesIO()
        request.sendall.side_effect = output.write
        self.module.H(request, ("192.168.1.42", 12345), Mock())
        return output.getvalue().split(b"\r\n\r\n", 1)

    def test_http_routes_and_response_shape(self):
        for path, function, args in (
            ("/set?hub=plug&rgb=FF8C28&bri=10", "set_light", ("plug", "FF8C28", "10")),
            ("/get?hub=round", "get_light", ("round",)),
            ("/tone?hub=plug&id=27", "play_tone", ("plug", "27", 15, None)),
            ("/stop?hub=round", "stop_sound", ("round",)),
        ):
            with self.subTest(path=path), patch.object(self.module, function, return_value={"ok": True}) as route:
                handler = self.request(path, method="GET" if path.startswith("/get?") else "POST")
                route.assert_called_once_with(*args)
                self.assertEqual(json.loads(handler._reply.call_args.args[0]), {"ok": True})
        self.assertEqual(self.request("/")._reply.call_args.args[0], self.module.PAGE.encode())

    def test_denied_http_peer_never_sends_a_command(self):
        with patch.object(self.module, "stop_sound") as stop:
            handler = self.request("/stop?hub=plug", peer="203.0.113.1", method="POST")
        handler.send_error.assert_called_once_with(403)
        handler._reply.assert_not_called()
        stop.assert_not_called()

    def test_foreign_missing_and_malformed_hosts_are_rejected(self):
        for host in (None, "", "foreign.example:8765", "hsb1.foreign.example:8765", "hsb1:80", "hsb1:8765@foreign.example"):
            headers = [] if host is None else [("Host", host)]
            headers.append(("X-Nightlight", "1"))
            with self.subTest(host=host), patch.object(self.module, "stop_sound") as stop:
                handler = self.request("/stop?hub=plug", headers=headers, method="POST")
                handler.send_error.assert_called_once_with(403)
                handler._reply.assert_not_called()
                stop.assert_not_called()

    def test_cross_site_fetch_metadata_is_rejected(self):
        for site in ("cross-site", "same-site", "", "same-origin, cross-site"):
            with self.subTest(site=site), patch.object(self.module, "stop_sound") as stop:
                handler = self.request("/stop?hub=plug", headers=[("Host", "hsb1:8765"), ("Sec-Fetch-Site", site), ("X-Nightlight", "1")], method="POST")
                handler.send_error.assert_called_once_with(403)
                handler._reply.assert_not_called()
                stop.assert_not_called()

    def test_mismatched_or_malformed_origin_is_rejected(self):
        for origin in ("http://foreign.example", "http://hsb1.lan:8765", "https://hsb1:8765", "null", "", "http://hsb1:8765/", "http://hsb1:8765@foreign.example"):
            with self.subTest(origin=origin), patch.object(self.module, "stop_sound") as stop:
                headers = [("Host", "hsb1:8765"), ("Sec-Fetch-Site", "same-origin"), ("Origin", origin), ("X-Nightlight", "1")]
                handler = self.request("/stop?hub=plug", headers=headers, method="POST")
                handler.send_error.assert_called_once_with(403)
                handler._reply.assert_not_called()
                stop.assert_not_called()

    def test_all_allowed_hosts_support_their_own_ui_requests(self):
        for name in ("127.0.0.1", "localhost", "192.168.1.101", "hsb1", "hsb1.lan", "100.64.0.7"):
            for suffix in ("", ":8765"):
                host = name + suffix
                for site in (None, "same-origin", "none"):
                    for origin in (None, "http://" + host):
                        headers = [("Host", host), ("X-Nightlight", "1")]
                        if site is not None:
                            headers.append(("Sec-Fetch-Site", site))
                        if origin is not None:
                            headers.append(("Origin", origin))
                        with self.subTest(host=host, site=site, origin=origin), patch.object(self.module, "stop_sound", return_value={"ok": True}) as stop:
                            handler = self.request("/stop?hub=plug", headers=headers, method="POST")
                            handler.send_error.assert_not_called()
                            stop.assert_called_once_with("plug")
                            self.assertEqual(json.loads(handler._reply.call_args.args[0]), {"ok": True})

    def test_duplicate_security_headers_are_rejected(self):
        for name, value in (("Host", "hsb1:8765"), ("Sec-Fetch-Site", "same-origin"), ("Origin", "http://hsb1:8765")):
            headers = [("Host", "hsb1:8765"), ("X-Nightlight", "1")]
            if name != "Host":
                headers.append((name, value))
            headers.append((name, value))
            with self.subTest(header=name), patch.object(self.module, "stop_sound") as stop:
                handler = self.request("/stop?hub=plug", headers=headers, method="POST")
                handler.send_error.assert_called_once_with(403)
                stop.assert_not_called()

    def test_same_origin_browser_request_through_http_parser(self):
        with patch.object(self.module, "call", return_value=(["ok"], 1)) as send:
            headers, body = self.parsed_request(
                b"POST /tone?hub=plug&id=27&vol=100 HTTP/1.1\r\n"
                b"Host: hsb1:8765\r\nSec-Fetch-Site: same-origin\r\n"
                b"Origin: http://hsb1:8765\r\nX-Nightlight: 1\r\nContent-Length: 0\r\n\r\n"
            )
        self.assertIn(b"200 OK", headers)
        self.assertTrue(json.loads(body)["ok"])
        send.assert_called_once_with("plug", "play_music_new", ["27", 40])

    def test_acting_endpoints_require_one_exact_custom_header(self):
        for path in ("/set?hub=plug&rgb=FF8C28&bri=10", "/tone?hub=plug&id=27", "/stop?hub=plug",
                     "/preset?hub=plug&name=nacht&rgb=5C0701&bri=44", "/apply?hub=plug&preset=nacht"):
            for method in ("GET", "POST"):
                for values in ([], [""], ["0"], ["true"], ["1, 1"], ["1", "1"], ["1", "0"]):
                    headers = [("Host", "192.168.1.101:8765")] + [("X-Nightlight", v) for v in values]
                    with self.subTest(path=path, method=method, values=values), patch.object(self.module, "call") as send:
                        handler = self.request(path, headers=headers, method=method)
                        handler.send_error.assert_called_once_with(403)
                        handler._reply.assert_not_called()
                        send.assert_not_called()

    def test_acting_get_with_header_remains_compatible(self):
        for path, function in (
            ("/set?hub=plug&rgb=5C0701&bri=44", "set_light"),
            ("/tone?hub=plug&id=27", "play_tone"),
            ("/stop?hub=plug", "stop_sound"),
            ("/preset?hub=plug&name=nacht&reset=1", "save_preset"),
            ("/apply?hub=plug&preset=nacht", "apply_preset"),
        ):
            for method in ("GET", "POST"):
                with self.subTest(path=path, method=method), patch.object(self.module, function, return_value={"ok": True}) as action:
                    headers, body = self.parsed_request(
                        f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:8765\r\nX-Nightlight: 1\r\nContent-Length: 0\r\n\r\n".encode()
                    )
                    self.assertIn(b"200 OK", headers)
                    self.assertTrue(json.loads(body)["ok"])
                    action.assert_called_once()

    def test_safe_gets_need_no_custom_header(self):
        with patch.object(self.module, "get_light", return_value={"ok": True}) as read:
            handler = self.request("/get?hub=plug", headers=[("Host", "hsb1:8765")])
            read.assert_called_once_with("plug")
            handler.send_error.assert_not_called()
            self.assertTrue(json.loads(handler._reply.call_args.args[0])["ok"])
        handler = self.request("/", headers=[("Host", "hsb1:8765")])
        handler.send_error.assert_not_called()
        self.assertEqual(handler._reply.call_args.args[0], self.module.PAGE.encode())

    def test_safe_routes_reject_post(self):
        for path in ("/", "/get?hub=plug", "/presets", "/unknown"):
            with self.subTest(path=path), patch.object(self.module, "call") as send:
                handler = self.request(path, method="POST")
                self.assertEqual(handler._reply.call_args.kwargs, {"status": 405, "allow": "GET"})
                send.assert_not_called()

    def test_options_preflight_is_denied_without_cors_permission(self):
        for path in ("/set", "/tone", "/stop", "/preset", "/apply", "/presets", "/get", "/"):
            for origin in ("http://foreign.example", "http://hsb1:8765"):
                with self.subTest(path=path, origin=origin), patch.object(self.module, "call") as send:
                    headers, _ = self.parsed_request(
                        (
                            f"OPTIONS {path} HTTP/1.1\r\nHost: hsb1:8765\r\nOrigin: {origin}\r\n"
                            "Access-Control-Request-Method: POST\r\n"
                            "Access-Control-Request-Headers: x-nightlight\r\n\r\n"
                        ).encode()
                    )
                    self.assertIn(b"403 Forbidden", headers)
                    self.assertNotIn(b"access-control-allow-", headers.lower())
                    send.assert_not_called()

    def test_http_lan_and_tailnet_without_browser_metadata_cannot_act(self):
        for host in ("192.168.1.101:8765", "100.64.0.7:8765"):
            for path in ("/set?hub=plug&rgb=FF8C28&bri=10", "/tone?hub=plug&id=27", "/stop?hub=plug",
                     "/preset?hub=plug&name=nacht&rgb=5C0701&bri=44", "/apply?hub=plug&preset=nacht"):
                for method in ("GET", "POST"):
                    with self.subTest(host=host, path=path, method=method), patch.object(self.module, "call") as send:
                        headers, _ = self.parsed_request(
                            f"{method} {path} HTTP/1.1\r\nHost: {host}\r\nContent-Length: 0\r\n\r\n".encode()
                        )
                        self.assertIn(b"403 Forbidden", headers)
                        send.assert_not_called()

    def test_html_response_denies_framing_and_restricts_resources(self):
        headers, body = self.parsed_request(b"GET / HTTP/1.1\r\nHost: hsb1:8765\r\n\r\n")
        self.assertIn(b"200 OK", headers)
        self.assertIn(b"X-Frame-Options: DENY", headers)
        self.assertIn(b"Content-Security-Policy: default-src 'none'", headers)
        for directive in (b"frame-ancestors 'none'", b"connect-src 'self'", b"base-uri 'none'", b"form-action 'none'"):
            self.assertIn(directive, headers)
        self.assertEqual(body, self.module.PAGE.encode())

    def test_http_cli_and_library_logging_do_not_disclose_exceptions(self):
        payload = "private-packet-fixture"
        for error in (FakeDeviceError(payload), TimeoutError(payload), ValueError(payload)):
            with patch.object(self.module, "get_light", side_effect=error):
                handler = self.request("/get?hub=plug")
                self.assertNotIn(payload.encode(), handler._reply.call_args.args[0])
                with patch("sys.stdout", new_callable=io.StringIO) as output:
                    self.assertEqual(self.module.main(["get", "plug"]), 1)
                self.assertNotIn(payload, output.getvalue())
        with patch("sys.stderr", new_callable=io.StringIO) as output:
            child = logging.getLogger("miio.miioprotocol")
            old_level = child.level
            try:
                child.setLevel(logging.DEBUG)
                child.critical(payload)
            finally:
                child.setLevel(old_level)
        self.assertEqual(output.getvalue(), "")


def nacht(presets, hub):
    p = next(p for p in presets[hub] if p["id"] == "nacht")
    return {"rgb":p["rgb"], "bri":p["bri"]}


class PresetTest(unittest.TestCase):
    request = ApiTest.request
    parsed_request = ApiTest.parsed_request

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.module = load()
        self.module.STATE_DIRECTORY = Path(self.tmp.name)
        self.path = Path(self.tmp.name, "presets.json")
        self.module.PRESET_FILE = self.path
        self.module.ID_FILE = str(Path(self.tmp.name, "msgid"))

    def result(self, path, method="POST", headers=None, peer="127.0.0.1"):
        response = self.request(path, method=method, headers=headers, peer=peer)
        return json.loads(response._reply.call_args.args[0])

    def test_defaults_for_both_hubs_are_readable_without_custom_header(self):
        with patch.object(self.module, "call") as send:
            result = self.result("/presets", method="GET", headers=[("Host", "127.0.0.1:8765")])
        self.assertEqual(result, {"ok": True, "presets": self.module._default_presets()})
        send.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_save_and_reset_are_per_hub_and_never_contact_hardware(self):
        with patch.object(self.module, "call") as send:
            saved = self.result("/preset?hub=plug&name=nacht&rgb=ffb46b&bri=5")
            self.assertTrue(saved["ok"])
            self.assertEqual(nacht(saved["presets"], "plug"), {"rgb": "FFB46B", "bri": 5})
            self.assertEqual(nacht(saved["presets"], "round"), {"rgb": "5C0701", "bri": 44})
            self.result("/preset?hub=round&name=nacht&rgb=112233&bri=6", method="GET")
            reset = self.result("/preset?hub=plug&name=nacht&reset=1")
            self.assertEqual(nacht(reset["presets"], "plug"), {"rgb": "5C0701", "bri": 44})
            self.assertEqual(nacht(reset["presets"], "round"), {"rgb": "112233", "bri": 6})
        send.assert_not_called()

    def test_persists_across_a_fresh_process_module_with_state_directory(self):
        self.module.save_preset("plug", "nacht", "FFB46B", "5")
        restarted = load(state_directory=self.tmp.name)
        self.assertEqual(restarted.PRESET_FILE, self.path.resolve())
        self.assertEqual(nacht(restarted.get_presets()["presets"], "plug"), {"rgb": "FFB46B", "bri": 5})
        self.assertEqual(nacht(restarted.get_presets()["presets"], "round"), {"rgb": "5C0701", "bri": 44})
        restarted.save_preset("plug", "nacht", reset=True)
        self.assertEqual(nacht(self.module.get_presets()["presets"], "plug"), self.module.DEFAULT_NIGHTLIGHT)

    def test_atomic_write_is_complete_private_and_preserves_counter_inode(self):
        counter = Path(self.module.ID_FILE)
        counter.write_text("3456")
        inode = counter.stat().st_ino
        replace = self.module.os.replace
        observed = []
        def inspect_replace(source, destination):
            staged = Path(source)
            self.assertEqual(staged.parent, self.path.parent)
            self.assertEqual(staged.stat().st_mode & 0o777, 0o600)
            self.assertEqual(nacht(json.loads(staged.read_text()), "plug"), {"rgb": "ABCDEF", "bri": 9})
            observed.append((source, destination))
            replace(source, destination)
        with patch.object(self.module.os, "replace", side_effect=inspect_replace):
            self.module.save_preset("plug", "nacht", "ABCDEF", 9)
        self.assertEqual(len(observed), 1)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.path.parent.glob(".presets-*")), [])
        self.assertEqual((counter.stat().st_ino, counter.read_text()), (inode, "3456"))

    def test_failed_replace_preserves_previous_preset_and_cleans_own_temporary_file(self):
        self.module.save_preset("plug", "nacht", "ABCDEF", 9)
        previous = self.path.read_bytes()
        with patch.object(self.module.os, "replace", side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                self.module.save_preset("plug", "nacht", "FFFFFF", 50)
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(list(self.path.parent.glob(".presets-*")), [])

    def test_concurrent_hub_saves_preserve_both_hubs(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda i: self.module.save_preset("plug" if i % 2 else "round", "nacht", "123456" if i % 2 else "ABCDEF", 5), range(40)))
        presets = self.module.get_presets()["presets"]
        self.assertEqual(nacht(presets, "plug"), {"rgb": "123456", "bri": 5})
        self.assertEqual(nacht(presets, "round"), {"rgb": "ABCDEF", "bri": 5})

    def test_independent_processes_do_not_lose_other_hub_updates(self):
        program = """
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / 'tests'))
from test_aqara_nightlight import load
module = load()
module.PRESET_FILE = Path(sys.argv[2])
for i in range(12):
    module.save_preset(sys.argv[3], 'nacht', sys.argv[4], i)
"""
        children = [subprocess.Popen([sys.executable, "-B", "-c", program, str(ROOT), str(self.path), hub, rgb], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    for hub, rgb in (("plug", "123456"), ("round", "ABCDEF"))]
        for child in children:
            _, error = child.communicate(timeout=15)
            self.assertEqual(child.returncode, 0, error)
        saved = self.module.get_presets()["presets"]
        self.assertEqual(nacht(saved, "plug"), {"rgb": "123456", "bri": 11})
        self.assertEqual(nacht(saved, "round"), {"rgb": "ABCDEF", "bri": 11})

    def test_apply_default_and_saved_nightlight_returns_set_shape_for_ha(self):
        for method in ("GET", "POST"):
            for hub in ("plug", "round"):
                with self.subTest(method=method, hub=hub), patch.object(self.module, "call", return_value=(["ok"], 2)) as send, patch.object(self.module.time, "sleep"):
                    # No browser Origin/CSRF token, exactly the HA loopback contract.
                    result = self.result(f"/apply?hub={hub}&preset=nacht", method=method, headers=[("Host", "127.0.0.1:8765"), ("X-Nightlight", "1")])
                    self.assertEqual((result["ok"], result["rgb"], result["brightness"], result["versuche"]), (True, "5C0701", 44, 2))
                    self.assertEqual(send.call_args_list, [call(hub, "set_rgb", [(44 << 24) | 0x5C0701]), call(hub, "set_rgb", [(44 << 24) | 0x5C0701], attempts=1)])
        self.module.save_preset("round", "nacht", "112233", "7")
        with patch.object(self.module, "set_light", return_value={"ok": True}) as action:
            self.result("/apply?hub=round&preset=nacht")
            action.assert_called_once_with("round", "112233", 7)

    def test_unknown_and_unsaved_preset_or_hub_never_contacts_hardware(self):
        with patch.object(self.module, "call") as send:
            for method in ("GET", "POST"):
                for query in ("hub=plug&preset=unknown", "hub=missing&preset=nacht", "hub=plug", "preset=nacht", "hub=plug&preset=../msgid"):
                    self.assertFalse(self.result("/apply?" + query, method=method)["ok"])
            self.path.write_text(json.dumps({"plug": {}, "round": {}}))
            for hub in ("plug", "round"):
                self.assertFalse(self.result(f"/apply?hub={hub}&preset=nacht")["ok"])
        send.assert_not_called()

    def test_invalid_saves_cannot_change_state_or_contact_hardware(self):
        self.module.save_preset("plug", "nacht", reset=True)
        before = self.path.read_bytes()
        with patch.object(self.module, "call") as send:
            for query in ("hub=other&name=nacht&rgb=ABCDEF&bri=5", "hub=plug&name=other&rgb=ABCDEF&bri=5", "hub=plug&name=nacht&rgb=invalid&bri=5", "hub=plug&name=nacht&rgb=FFFFFF&bri=-1", "hub=plug&name=nacht&rgb=FFFFFF&bri=101", "hub=plug&name=nacht&rgb=FFFFFF&bri=44.5", "hub=plug&name=nacht", "hub=plug&name=nacht&reset=0"):
                self.assertFalse(self.result("/preset?" + query)["ok"], query)
                self.assertEqual(self.path.read_bytes(), before)
        send.assert_not_called()

    def test_corrupt_state_fails_closed_without_hub_calls_or_overwrite(self):
        for content in ("not json", "[]", '{"plug":{"nacht":{"rgb":"5C0701","bri":101}}}', '{"plug":{"nacht":{"rgb":"invalid","bri":3}}}', '{"plug":{"nacht":{"rgb":"5C0701","bri":true}}}'):
            self.path.write_text(content)
            with patch.object(self.module, "call") as send, patch("sys.stderr", new_callable=io.StringIO) as journal:
                self.assertFalse(self.result("/apply?hub=plug&preset=nacht")["ok"])
                self.assertFalse(self.result("/preset?hub=plug&name=nacht&reset=1")["ok"])
                self.assertFalse(self.result("/presets", method="GET")["ok"])
            self.assertEqual(journal.getvalue().count("aqara-nightlight: preset state corrupt;"), 3)
            self.assertEqual(self.path.read_text(), content)
            send.assert_not_called()

    def test_corrupt_state_has_specific_safe_error_and_journal_line(self):
        for content in (b"not json", b"[]", b"\xff", b'{"plug":{"nacht":{"rgb":"invalid","bri":44}}}'):
            self.path.write_bytes(content)
            with patch("sys.stderr", new_callable=io.StringIO) as journal, patch.object(self.module, "call") as hub:
                result = self.result("/presets", method="GET")
            self.assertEqual(result, {"ok": False, "error": "Gespeicherte Nachtlicht-Vorgaben beschädigt; Server prüfen", "code": "presets_corrupt"})
            self.assertEqual(journal.getvalue(), "aqara-nightlight: preset state corrupt; stop service and move presets.json aside before restart\n")
            self.assertEqual(self.path.read_bytes(), content)
            hub.assert_not_called()

    def test_new_routes_preserve_host_origin_fetch_and_peer_guards(self):
        for path in ("/presets", "/preset?hub=plug&name=nacht&reset=1", "/apply?hub=plug&preset=nacht"):
            for method in (("GET",) if path == "/presets" else ("GET", "POST")):
                for bad_headers in ([('Host', 'foreign.example'), ('X-Nightlight', '1')], [('Host', 'hsb1:8765'), ('X-Nightlight', '1'), ('Origin', 'http://foreign.example')], [('Host', 'hsb1:8765'), ('X-Nightlight', '1'), ('Sec-Fetch-Site', 'cross-site')]):
                    with self.subTest(path=path, method=method, headers=bad_headers), patch.object(self.module, "call") as send:
                        response = self.request(path, headers=bad_headers, method=method)
                        response.send_error.assert_called_once_with(403)
                        send.assert_not_called()
                response = self.request(path, peer="203.0.113.1", method=method)
                response.send_error.assert_called_once_with(403)
        self.assertFalse(self.path.exists())


class PageTest(unittest.TestCase):
    def setUp(self):
        self.module = load()
        self.page = PageParser(self.module.PAGE)

    def test_packaged_page_has_controls_and_no_remote_assets_or_inline_handlers(self):
        for key in ("mode", "theme", "nightlight", "off", "bri", "vol", "own-color", "col", "stop", "status", "retry", "reload", "undo", "readback", "save-nightlight", "save-sheet", "confirm-save", "reset-preset", "goodnight", "alarm-list"):
            self.assertIn(key, self.page.ids)
        for tag, attrs in self.page.elements:
            self.assertFalse(any(name.startswith("on") for name in attrs), tag)
            for key in ("src", "href"):
                if key in attrs:
                    self.assertTrue(attrs[key].startswith("#"), (tag, key))
                    self.assertIn(attrs[key][1:], self.page.ids)
        self.assertIn("hidden", self.page.ids["alarm-list"][1])
        self.assertEqual(self.page.ids["loud-toggle"][1]["aria-expanded"], "false")
        self.assertEqual(self.page.ids["status"][1]["role"], "status")
        self.assertEqual(self.page.ids["save-sheet"][0], "dialog")
        self.assertEqual(sum(tag == "main" for tag, _ in self.page.elements), 1)
        self.assertFalse(any(tag == "figure" for tag, _ in self.page.elements))

    def test_exact_page_script_hash_is_in_csp_with_no_unsafe_inline_script(self):
        scripts = re.findall(r"<script\b[^>]*>(.*?)</script\b[^>]*>", self.module.PAGE, re.DOTALL | re.IGNORECASE)
        self.assertEqual(len(scripts), 1)
        expected = "'sha256-" + base64.b64encode(hashlib.sha256(scripts[0].encode()).digest()).decode() + "'"
        self.assertEqual(self.module.SCRIPT_HASHES, expected)
        headers, _ = ApiTest.parsed_request(self, b"GET / HTTP/1.1\r\nHost: hsb1:8765\r\n\r\n")
        self.assertIn(("script-src " + expected).encode(), headers)
        self.assertNotIn(b"script-src 'unsafe-inline'", headers)
        self.assertIn(b"img-src 'self'", headers)  # Inline SVG fragment references.
        self.assertIn(b"Cache-Control: no-store", headers)

    def test_script_hash_preserves_exact_body_with_case_and_attributes(self):
        body = "\n  const text = '<tag>';\n"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "page.html")
            for opening, closing in (("<SCRIPT>", "</SCRIPT>"), ("<ScRiPt type=\"text/javascript\">", "</sCrIpT >"),
                                     ("<script type=\"text/javascript\">", "</script\t\n bar>")):
                with self.subTest(opening=opening):
                    path.write_text(opening + body + closing)
                    self.module._load_page(path)
                    expected = "'sha256-" + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode() + "'"
                    self.assertEqual(self.module.SCRIPT_HASHES, expected)
                    self.assertEqual(self.module.PAGE, opening + body + closing)

    def test_missing_or_multiple_scripts_fail_closed_and_preserve_loaded_page(self):
        before = self.module.PAGE, self.module.SCRIPT_HASHES
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "page.html")
            for page in ("<html></html>", "<scripture>not a script</scripture>",
                         "<script>a()</script><SCRIPT>b()</SCRIPT>"):
                path.write_text(page)
                with self.subTest(page=page), self.assertRaises(ValueError):
                    self.module._load_page(path)
                self.assertEqual((self.module.PAGE, self.module.SCRIPT_HASHES), before)

    def test_local_template_assembly_fails_closed_on_marker_or_module_drift(self):
        before = self.module.PAGE, self.module.SCRIPT_HASHES
        with tempfile.TemporaryDirectory() as directory:
            page = Path(directory, "page.html")
            page.write_text("<!--AQARA_INLINE_SCRIPT--><!--AQARA_INLINE_SCRIPT-->")
            with self.assertRaises(ValueError):
                self.module._load_page(page)
            page.write_text("<!--AQARA_INLINE_SCRIPT-->")
            read_text = Path.read_text
            def broken_source(path, *args, **kwargs):
                if path.name == "aqara-nightlight-script.cjs":
                    return "invalid module wrapper"
                return read_text(path, *args, **kwargs)
            with patch.object(Path, "read_text", broken_source), self.assertRaises(ValueError):
                self.module._load_page(page)
            self.assertEqual((self.module.PAGE, self.module.SCRIPT_HASHES), before)
        asset = "/nix/store/" + "a" * 32 + "-aqara-nightlight-page.html"
        with patch.dict(os.environ, {"AQARA_PAGE_FILE": asset}), patch.object(Path, "read_text", return_value="<!--AQARA_INLINE_SCRIPT-->"), self.assertRaises(ValueError):
            self.module._load_page()

    def test_environment_page_is_only_an_immutable_nix_store_asset(self):
        asset = "/nix/store/" + "a" * 32 + "-aqara-nightlight-page.html"
        with patch.dict(os.environ, {"AQARA_PAGE_FILE": asset}), patch.object(Path, "read_text", return_value="<script>const a=1;</script>") as read:
            self.module._load_page()
            read.assert_called_once_with(encoding="utf-8")
        for path in ("page.html", "/tmp/page.html", asset + "/../other", "/nix/store/../" + Path(asset).name,
                     "/nix/store//" + Path(asset).name):
            with self.subTest(path=path), patch.dict(os.environ, {"AQARA_PAGE_FILE": path}), patch.object(Path, "read_text") as read:
                with self.assertRaises(ValueError):
                    self.module._load_page()
                read.assert_not_called()

    def test_each_button_has_one_matching_preset_swatch_or_tone_attribute_set(self):
        expected = {
            "data-preset": {i:None for i in ("p2", "p3", "p4", "p5", "p6")},
            "data-color": {"FF8C28": "Warmweiß", "FFB46B": "Hellwarm", "FF5A00": "Orange", "FF0000": "Rot", "0000FF": "Blau", "FFFFFF": "Weiß"},
            "data-t": {str(i): name for _, tones in self.module.TONES for i, name in tones},
        }
        found = {key: {} for key in expected}
        for tag, pairs in self.page.raw_elements:
            if tag != "button":
                continue
            attrs = dict(pairs)
            classes = attrs.get("class", "").split()
            key = "data-preset" if "pre" in classes else "data-color" if "sw" in classes and attrs.get("id") != "own-color" else "data-t" if "tone" in classes else None
            self.assertEqual([attribute for attribute in expected if attribute in attrs], [] if key is None else [key], pairs)
            if key is None:
                continue
            names = [name for name, _ in pairs]
            self.assertEqual(names.count(key), 1, pairs)
            value = attrs[key]
            self.assertNotIn(value, found[key])
            if key != "data-preset":
                companion = "data-color-name" if key == "data-color" else "title"
                self.assertEqual(names.count(companion), 1, pairs)
                found[key][value] = attrs[companion]
            else:
                found[key][value] = None
        self.assertEqual(found, expected)

    def test_stop_fill_and_mode_ring_are_scoped_to_their_active_classes(self):
        for rule in re.findall(r"\.stop\s*\{([^}]*)\}", self.module.PAGE):
            backgrounds = re.findall(r"background:\s*([^;]+);", rule)
            self.assertTrue(all(value == "var(--surface)" for value in backgrounds), rule)
        self.assertRegex(self.module.PAGE, r"(?s)\.stop\.on\s*\{[^}]*background: var\(--stop-bg\);")
        self.assertRegex(self.module.PAGE, r"(?s)\.ib \.mring\s*\{[^}]*visibility: hidden;")
        self.assertRegex(self.module.PAGE, r"(?s)\.ib\.holding \.mring\s*\{[^}]*visibility: visible;")
        self.assertRegex(self.module.PAGE, r"(?s)\.mhint\s*\{[^}]*height: 16px;")
        self.assertNotIn("Ansicht und Hell/Dunkel werden auf diesem Gerät gespeichert.", self.module.PAGE)

    def test_page_path_is_read_once_at_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            page = Path(directory, "page.html")
            page.write_text("<!doctype html><title>fixture</title><script>const a=1;</script>")
            restarted = load(page=False, page_file=page)
            self.assertEqual(restarted.PAGE, "")
            with patch.dict(restarted.os.environ, {"AQARA_LISTEN_ADDRESSES": "127.0.0.1"}), patch.object(restarted, "Server", MagicMock()), patch.object(restarted.SignalEngine, "start"), patch.object(restarted, "start_overlay"), patch("sys.stdout", new_callable=io.StringIO):
                restarted.serve()
            self.assertEqual(restarted.PAGE, page.read_text())
            page.write_text("changed after startup")
            self.assertIn("<title>fixture</title>", restarted.PAGE)

    def test_standalone_cli_does_not_need_the_page_or_page_environment(self):
        with patch.object(self.module.Path, "read_text", side_effect=AssertionError("CLI read the page")):
            standalone = load(page=False)
            for args, name in ((["get", "plug"], "get_light"), (["set", "round", "5C0701", "44"], "forward_round"), (["tone", "plug", "27"], "play_tone"), (["stop", "round"], "stop_sound")):
                with patch.object(standalone, name, return_value={"ok": True}) as action, patch("sys.stdout", new_callable=io.StringIO):
                    self.assertEqual(standalone.main(args), 0)
                    action.assert_called_once()

    def test_missing_page_uses_fixed_startup_error_before_opening_sockets(self):
        with tempfile.TemporaryDirectory() as directory:
            standalone = load(page=False, page_file=Path(directory, "missing.html"))
            with patch.object(standalone, "Server") as server, patch("sys.stderr", new_callable=io.StringIO) as journal:
                self.assertEqual(standalone.main([]), 1)
            self.assertEqual(journal.getvalue(), "aqara-nightlight: listener startup failed; check listen addresses and port\n")
            server.assert_not_called()


class DesignFixTest(unittest.TestCase):
    """Offline contracts for Tick's five blocking design findings.

    These check shipped CSS/markup; real layout remains a browser QA gate.
    """

    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "hosts/hsb1/aqara-nightlight-page.html").read_text()
        cls.page = PageParser(cls.html)
        cls.css = re.sub(r"/\*.*?\*/", "", re.search(r"<style>(.*?)</style>", cls.html, re.S).group(1), flags=re.S)

    def declarations(self, selector):
        result = {}
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", self.css):
            if selector in [s.strip() for s in selectors.split(",")]:
                result.update(part.strip().split(":", 1) for part in body.split(";") if ":" in part)
        return {key: value.strip() for key, value in result.items()}

    def test_fix1_presets_keep_64px_and_name_above_icon_value_row(self):
        self.assertEqual(self.declarations(".pre")["height"], "64px")
        self.assertEqual(self.declarations(".pre-k")["flex-direction"], "column")
        self.assertEqual(self.declarations(".pre-kv")["display"], "flex")
        for place in ("p2", "p3", "p4", "p5", "p6"):
            with self.subTest(place=place):
                button = re.search(r'<button\b[^>]*data-preset="' + place + r'"[^>]*>(.*?)</button', self.html, re.S).group(1)
                self.assertRegex(button, r'(?s)class="pre-k".*?class="pre-n".*?class="pre-kv".*?<svg.*?class="pre-v"')

    def test_fix2_tabs_have_centered_icons_and_add_desk_has_padding(self):
        for tab in ("light", "sounds", "signal", "rules", "auto-tone", "desks"):
            with self.subTest(tab=tab):
                button = re.search(r'<button\b[^>]*data-tab="' + tab + r'"[^>]*>(.*?)</button', self.html, re.S).group(1)
                self.assertRegex(button, r'(?s)class="tab-in".*?<svg.*?class="tab-l"')
        self.assertEqual(self.declarations(".tab").get("display"), "grid")
        self.assertEqual(self.declarations(".tab").get("justify-items"), "center")
        self.assertEqual(self.declarations(".tab-in").get("justify-items"), "center")
        self.assertEqual(self.declarations(".widebtn").get("padding"), "0 14px")

    def test_fix3_panel_padding_preserves_page_margin_and_outer_rings(self):
        self.assertEqual(self.declarations(".pg")["padding"], "10px 16px 0")
        self.assertEqual(self.declarations(".cols").get("margin"), "0 -16px")
        self.assertEqual(self.declarations(".cols > [data-panel]").get("padding"), "4px 16px")
        self.assertEqual(self.declarations(".cols > [data-panel]")["overflow"], "hidden")

    def test_fix4_slider_accessible_name_uses_the_dynamic_cap_label(self):
        attrs = self.page.ids["bri"][1]
        self.assertEqual(attrs.get("aria-labelledby"), "light-bri")
        self.assertNotIn("aria-label", attrs)

    def test_fix5_multiple_desks_share_verwendung_selected_styles(self):
        selected = self.declarations('.mh-seg button[aria-pressed="true"]')
        self.assertEqual(selected.get("background"), "var(--raised)")
        self.assertEqual(selected, self.declarations('.seg button[aria-checked="true"]'))


class ListenerTest(unittest.TestCase):
    def setUp(self):
        self.module = load()

    def test_empty_wildcard_and_invalid_binds_fail_before_opening_any_listener(self):
        for addresses in ("", " ", "*", "0.0.0.0", "::", "::0", "127.0.0.1,", ",127.0.0.1", "127.0.0.1,,100.64.0.7", "127.0.0.1,0.0.0.0", "127.0.0.1,*", "127.0.0.1,::", "localhost", "invalid"):
            with self.subTest(addresses=addresses), patch.dict(self.module.os.environ, {"AQARA_LISTEN_ADDRESSES": addresses}), patch.object(self.module, "Server") as server:
                with self.assertRaises(ValueError):
                    self.module.serve()
                server.assert_not_called()

    def test_startup_failures_log_a_distinct_fixed_line_without_exception_details(self):
        message = "aqara-nightlight: listener startup failed; check listen addresses and port\n"
        for error in (ValueError("private-packet-fixture"), OSError("private-packet-fixture")):
            with self.subTest(error=type(error).__name__), patch.object(self.module, "serve", side_effect=error), patch("sys.stderr", new_callable=io.StringIO) as stderr, patch("sys.stdout", new_callable=io.StringIO) as stdout:
                self.assertEqual(self.module.main([]), 1)
                self.assertEqual(stderr.getvalue(), message)
                self.assertEqual(stdout.getvalue(), "")

    def test_explicit_addresses_start_separate_listeners(self):
        servers = [MagicMock() for _ in range(3)]
        for server in servers:
            server.__enter__.return_value = server
        settings = {"AQARA_LISTEN_ADDRESSES": "127.0.0.1, 192.168.1.101,100.64.0.7", "AQARA_PORT": "8765"}
        with patch.dict(self.module.os.environ, settings), patch.object(self.module, "Server", side_effect=servers) as constructor, patch.object(self.module.threading, "Thread") as thread, patch.object(self.module, "start_overlay") as lifecycle, patch("sys.stdout", new_callable=io.StringIO):
            self.module.serve()
        self.assertEqual(constructor.call_args_list, [call((address, 8765), self.module.H) for address in ("127.0.0.1", "192.168.1.101", "100.64.0.7")])
        self.assertEqual(thread.call_count, 5)  # lifecycle stubbed; two listeners + three signal workers
        lifecycle.return_value.close.assert_called_once()
        self.assertEqual(thread.return_value.start.call_count, 5)
        servers[-1].serve_forever.assert_called_once_with()
        for server in servers:
            server.__exit__.assert_called_once()

    def test_freebind_is_enabled_before_binding(self):
        server = object.__new__(self.module.Server)
        server.socket = Mock()
        def bind():
            server.socket.setsockopt.assert_called_once_with(self.module.socket.IPPROTO_IP, self.module.IP_FREEBIND, 1)
        with patch.object(self.module.sys, "platform", "linux"), patch.object(self.module.ThreadingHTTPServer, "server_bind", side_effect=bind) as parent_bind:
            server.server_bind()
        parent_bind.assert_called_once_with()

    def test_missing_tailnet_address_does_not_prevent_other_listeners(self):
        addresses = ("127.0.0.1", "192.168.1.101", "100.64.0.7")
        sockets = [Mock() for _ in addresses]
        for address, listener in zip(addresses, sockets):
            listener.getsockname.return_value = (address, 8765)
        def bind_tailnet(address):
            # Simulate Linux EADDRNOTAVAIL until freebind has been set.
            if call(self.module.socket.IPPROTO_IP, self.module.IP_FREEBIND, 1) not in sockets[-1].setsockopt.call_args_list:
                raise OSError("address not assigned")
        sockets[-1].bind.side_effect = bind_tailnet
        settings = {"AQARA_LISTEN_ADDRESSES": ",".join(addresses), "AQARA_PORT": "8765"}
        with patch.dict(self.module.os.environ, settings), patch.object(self.module.sys, "platform", "linux"), patch.object(self.module.socket, "socket", side_effect=sockets), patch.object(self.module.socket, "getfqdn", return_value="hsb1"), patch.object(self.module.Server, "serve_forever") as serve, patch.object(self.module.threading, "Thread") as thread, patch.object(self.module, "start_overlay") as lifecycle, patch("sys.stdout", new_callable=io.StringIO):
            self.module.serve()
        for address, listener in zip(addresses, sockets):
            listener.bind.assert_called_once_with((address, 8765))
            listener.listen.assert_called_once()
            listener.close.assert_called_once_with()
        self.assertEqual(thread.return_value.start.call_count, 5)
        serve.assert_called_once_with()

    def test_unsupported_freebind_still_attempts_normal_bind(self):
        server = object.__new__(self.module.Server)
        server.socket = Mock()
        server.socket.setsockopt.side_effect = OSError("unsupported")
        with patch.object(self.module.sys, "platform", "linux"), patch.object(self.module.ThreadingHTTPServer, "server_bind") as parent_bind:
            server.server_bind()
        parent_bind.assert_called_once_with()

    def test_non_linux_does_not_set_linux_socket_options(self):
        server = object.__new__(self.module.Server)
        server.socket = Mock()
        with patch.object(self.module.sys, "platform", "darwin"), patch.object(self.module.ThreadingHTTPServer, "server_bind") as parent_bind:
            server.server_bind()
        server.socket.setsockopt.assert_not_called()
        parent_bind.assert_called_once_with()


class RoundFourTest(unittest.TestCase):
    request = ApiTest.request

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.module = load()
        root = Path(self.tmp.name)
        self.module.STATE_DIRECTORY = root
        self.module.PRESET_FILE = root / 'presets.json'
        self.module.SETTINGS_FILE = root / 'settings.json'
        self.module.FEED_FILE = root / 'desk-counts.json'
        self.module.ID_FILE = str(root / 'msgid')
        self.module.KEY_DIRECTORY = root / 'desk-keys'
        # Existing round-4 installations migrate; fresh installations have 0 desks.
        seeded = {h:self.module._migrate_hub(v) for h,v in self.module._legacy_defaults().items()}
        self.module._atomic_json(self.module.SETTINGS_FILE, seeded)
        self.send = patch.object(self.module, 'call', return_value=(["ok"], 1)).start()
        self.addCleanup(patch.stopall)
        self.now = self.stamp('2026-10-29T12:00:00+01:00')

    def stamp(self, text):
        return self.module.datetime.fromisoformat(text).timestamp()

    def feed(self, **overrides):
        counts = dict(open=2, held=1, oldest_held_at=self.now-3600,
                      oldest_expiry_at=None, generation=1)
        counts.update(overrides)
        feed = dict(version=1, updated_at=self.now, desks={'ppm': counts, 'pma':dict(open=0,held=0,oldest_held_at=None,oldest_expiry_at=None,generation=0)})
        self.module.FEED_FILE.write_text(json.dumps(feed))
        return feed

    def result(self, path, method='POST', **kwargs):
        handler = self.request(path, method=method, **kwargs)
        return json.loads(handler._reply.call_args.args[0])

    def test_lossless_atomic_idempotent_legacy_migration(self):
        old = {h:{'nacht':dict(rgb='5C0701',bri=44)} for h in ('plug','round')}
        self.module.PRESET_FILE.write_text(json.dumps(old))
        with patch.object(self.module.os, 'replace', wraps=self.module.os.replace) as replace:
            result = self.module.get_presets()
            self.assertEqual(replace.call_count, 1)
            first = self.module.PRESET_FILE.read_bytes()
            self.assertEqual(self.module.get_presets(), result)
            self.assertEqual(self.module.PRESET_FILE.read_bytes(), first)
            self.assertEqual(replace.call_count, 1)
        for hub in ('plug', 'round'):
            self.assertEqual(nacht(result['presets'],hub), old[hub]['nacht'])
            self.assertEqual([p['id'] for p in result['presets'][hub]], ['nacht','p2','p3','p4'])
        self.send.assert_not_called()

    def test_migration_validates_every_hub_before_writing_and_preserves_on_failure(self):
        old = dict(plug={'nacht':dict(rgb='5C0701',bri=44)}, round={'nacht':dict(rgb='bad',bri=44)})
        self.module.PRESET_FILE.write_text(json.dumps(old))
        before = self.module.PRESET_FILE.read_bytes()
        with self.assertRaises(self.module.PresetStateError):
            self.module.get_presets()
        self.assertEqual(self.module.PRESET_FILE.read_bytes(), before)
        old['round']['nacht']['rgb']='5C0701'
        self.module.PRESET_FILE.write_text(json.dumps(old))
        before = self.module.PRESET_FILE.read_bytes()
        with patch.object(self.module.os,'replace',side_effect=OSError()), self.assertRaises(OSError):
            self.module.get_presets()
        self.assertEqual(self.module.PRESET_FILE.read_bytes(),before)
        self.assertEqual(list(self.module.PRESET_FILE.parent.glob('.presets-*')),[])

    def test_all_preset_ops_fixed_ids_names_capacity_and_delete_refusals(self):
        saved=self.result('/preset?hub=plug&id=p2&rgb=123456&bri=12')
        self.assertTrue(saved['ok'])
        renamed=self.result('/preset?hub=plug&id=p2&name=Lesen')
        self.assertEqual(renamed['presets']['plug'][1],dict(id='p2',name='Lesen',rgb='123456',bri=12))
        for name in ('','%20','12345678901234567','bad%0Aname'):
            self.assertFalse(self.result('/preset?hub=plug&id=p2&name='+name)['ok'])
        created=self.result('/preset?hub=plug&new=1&rgb=AABBCC&bri=8&name=Leselicht')
        self.assertEqual(created['id'],'p5')
        self.assertEqual(self.result('/preset?hub=plug&new=1')['id'],'p6')
        self.assertFalse(self.result('/preset?hub=plug&new=1')['ok'])
        self.assertFalse(self.result('/preset?hub=plug&id=nacht&delete=1')['ok'])
        self.assertFalse(self.result('/preset?hub=plug&id=missing&delete=1')['ok'])
        self.assertTrue(self.result('/preset?hub=plug&id=p3&delete=1')['ok'])
        remaining=self.module.get_presets()['presets']['plug']
        self.assertEqual([p['id'] for p in remaining],['nacht','p2','p4','p5','p6'])
        reset=self.result('/preset?hub=plug&id=p2&reset=1')['presets']['plug'][1]
        self.assertEqual((reset['id'],reset['name'],reset['rgb'],reset['bri']),('p2','Lesen','FF8C28',40))
        self.send.assert_not_called()

    def test_ha_can_apply_any_saved_id_and_refusals_never_call_hub(self):
        with patch.object(self.module,'set_light',return_value={'ok':True}) as light:
            for preset in self.module.PLACE_DEFAULTS:
                self.assertTrue(self.result('/apply?hub=round&preset='+preset['id'],method='GET')['ok'])
                light.assert_called_with('round',preset['rgb'],preset['bri'])
            self.result('/preset?hub=round&id=p2&delete=1')
            light.reset_mock()
            for id in ('p2','p5','unknown','../msgid',''):
                self.assertFalse(self.result('/apply?hub=round&preset='+id,method='GET')['ok'])
            light.assert_not_called()

    def test_usage_and_rules_persist_per_hub_across_restart(self):
        defaults=self.result('/config',method='GET')['settings']
        self.assertEqual(defaults['round']['usage'],'desk')
        self.assertEqual(defaults['plug']['usage'],'nightlight')
        result=self.result('/settings?hub=round&usage=nightlight')
        self.assertTrue(result['ok'])
        fresh=load(state_directory=self.tmp.name)
        self.assertEqual(fresh.get_settings()['settings']['round']['usage'],'nightlight')
        self.assertEqual(fresh.get_settings()['settings']['plug'],defaults['plug'])
        self.assertTrue(self.result('/settings?hub=round&rule=urgent&rgb=ABCDEF&bri=42&mode=alternate&rgb2=123456&takt=3&all=1')['ok'])
        rules=fresh.get_settings()['settings']['round']['rules']
        self.assertEqual(set(rules), set(self.module.RULE_KEYS))
        self.assertEqual(rules['urgent']['bri'],42)
        self.assertEqual(rules['urgent']['mode'],'alternate')
        for suffix in ('usage=bad','threshold_ppm=0','threshold_pma=49','auto_sound=2','sound_vol=16','sound_ms=199'):
            self.assertFalse(self.result('/settings?hub=round&'+suffix)['ok'])
        self.send.assert_not_called()

    def test_rule_minimum_and_unknown_never_off_including_alternate(self):
        for query in ('rule=urgent&bri=60&mode=blink&takt=1',
                      'rule=unknown&bri=0&mode=steady&takt=2',
                      'rule=unknown&bri=5&mode=blink&takt=2',
                      'rule=unknown&bri=5&mode=steady&takt=6'):
            self.assertFalse(self.result('/settings?hub=round&rgb=8FA3B0&rgb2=000000&'+query)['ok'])
        self.assertEqual(self.module._engine_settings('round')['rules']['urgent']['takt'],2)
        self.assertTrue(self.result('/settings?hub=round&rule=unknown&rgb=8FA3B0&rgb2=18C2B0&bri=5&mode=alternate&takt=2')['ok'])

    def test_new_endpoints_preserve_every_http_guard(self):
        paths=('/settings?hub=round&usage=desk','/seen?hub=round','/signal-test?hub=round&rule=unknown')
        for path in paths:
            for headers in ([('Host','hsb1:8765')], [('Host','hsb1:8765'),('X-Nightlight','1'),('X-Nightlight','1')],
                            [('Host','foreign.example'),('X-Nightlight','1')],
                            [('Host','hsb1:8765'),('X-Nightlight','1'),('Origin','null')],
                            [('Host','hsb1:8765'),('X-Nightlight','1'),('Sec-Fetch-Site','cross-site')]):
                for method in ('GET','POST'):
                    handler=self.request(path,headers=headers,method=method)
                    handler.send_error.assert_called_once_with(403)
            self.request(path,method='OPTIONS').send_error.assert_called_once_with(403)
        self.send.assert_not_called()

    def test_tone_duration_is_validated_before_play_and_timer_sends_stop(self):
        for ms in (199,3001,'bad'):
            self.assertFalse(self.result('/tone?hub=plug&id=10&ms='+str(ms))['ok'])
        self.send.assert_not_called()
        with patch.object(self.module.threading,'Timer') as timer:
            value=self.result('/tone?hub=plug&id=10&vol=100&ms=200')
            self.assertEqual((value['ms'],value['vol']),(200,40))
            timer.assert_called_once_with(.2,self.module._timed_stop,('plug',))
            timer.return_value.start.assert_called_once()
            with patch.object(self.module.threading,'current_thread',return_value=timer.return_value):
                self.module._timed_stop('plug')
        self.send.assert_called_with('plug','set_sound_playing',['off'],attempts=1)

    def test_replacing_or_stopping_sound_cancels_old_duration(self):
        with patch.object(self.module.threading,'Timer') as timer:
            first,second=Mock(),Mock()
            timer.side_effect=[first,second]
            self.module.play_tone('plug',10,10,1000)
            self.module.play_tone('plug',10,10,3000)
            first.cancel.assert_called_once()
            self.module.stop_sound('plug')
            second.cancel.assert_called_once()
            before=self.send.call_count
            with patch.object(self.module.threading,'current_thread',return_value=first):
                self.module._timed_stop('plug')
            self.assertEqual(self.send.call_count,before)

    def test_quiet_hours_vienna_midnight_boundaries_and_dst(self):
        for text,quiet in [('2026-10-29T19:59:59+01:00',False),('2026-10-29T20:00:00+01:00',True),
                           ('2026-10-30T00:00:00+01:00',True),('2026-10-30T07:29:59+01:00',True),
                           ('2026-10-30T07:30:00+01:00',False),('2026-07-01T20:00:00+02:00',True),
                           ('2026-10-25T02:30:00+02:00',True),('2026-10-25T02:30:00+01:00',True)]:
            self.assertEqual(self.module.quiet_hours(self.stamp(text)),quiet,text)

    def test_feed_absent_stale_invalid_or_future_is_unknown_never_idle(self):
        cfg=self.module._engine_settings('round')
        for content in (None,'bad','{}','[]'):
            if content is not None:self.module.FEED_FILE.write_text(content)
            feed=self.module.read_feed(self.now)
            result=self.module.resolve_signal(cfg,feed,self.now)
            self.assertEqual(result['key'],'unknown')
            self.assertEqual(result['rule']['bri'],5)
        good=self.feed()
        for stamp in (self.now-121,self.now+1):
            bad={**good,'updated_at':stamp}
            self.module.FEED_FILE.write_text(json.dumps(bad))
            self.assertIsNone(self.module.read_feed(self.now))
        self.feed(held=3,open=2)
        self.assertIsNone(self.module.read_feed(self.now))
        self.feed()
        self.assertIsNotNone(self.module.read_feed(self.now+120))

    def test_mapping_threshold_expiry_open_minus_held_and_both(self):
        cfg=self.module._engine_settings('round')
        def key(feed):return self.module.resolve_signal(cfg,feed,self.now)['key']
        self.assertEqual(key(self.feed()),'regular:ppm')
        self.assertEqual(key(self.feed(oldest_held_at=self.now-4*3600)),'urgent:ppm')
        self.assertEqual(key(self.feed(oldest_expiry_at=self.now+3600)),'urgent:ppm')
        self.assertEqual(key(self.feed(oldest_expiry_at=self.now+3601)),'regular:ppm')
        self.assertEqual(key(self.feed(held=0,oldest_held_at=None)),'open:ppm')
        self.assertEqual(key(self.feed(held=0,open=0,oldest_held_at=None)),'idle')
        feed=self.feed();feed['desks']['pma']=dict(feed['desks']['ppm'])
        self.assertEqual(key(feed),'regular:both')
        feed['desks']['pma']['oldest_expiry_at']=self.now+60
        self.assertEqual(key(feed),'urgent:pma')

    def test_seen_survives_restart_until_new_held_generation(self):
        feed=self.feed()
        with patch.object(self.module.time,'time',return_value=self.now):
            self.assertTrue(self.module.mark_seen('round')['ok'])
        cfg=self.module.get_settings()['settings']['round']
        self.assertEqual(self.module.resolve_signal(cfg,feed,self.now)['key'],'idle')
        feed['desks']['ppm']['generation']+=1
        self.assertEqual(self.module.resolve_signal(cfg,feed,self.now)['key'],'regular:ppm')
        self.assertEqual(self.module.resolve_signal(cfg,None,self.now)['key'],'unknown')

    def test_engine_single_attempt_minimum_no_echo_and_static_on_transition(self):
        self.feed(oldest_expiry_at=self.now+60)
        engine=self.module.SignalEngine()
        self.assertTrue(engine.tick('round',self.now,0))
        self.send.assert_called_once_with('round','set_rgb',[(50<<24)|0x18C2B0],attempts=1)
        self.assertFalse(engine.tick('round',self.now+1,1))
        self.assertTrue(engine.tick('round',self.now+2,2))
        self.send.assert_called_with('round','set_rgb',[0x18C2B0],attempts=1)
        self.feed(oldest_expiry_at=None)
        self.assertTrue(engine.tick('round',self.now+4,4))
        self.send.assert_called_with('round','set_rgb',[(20<<24)|0x18C2B0],attempts=1)
        self.assertFalse(engine.tick('round',self.now+6,6))

    def test_engine_skips_busy_hub_without_queue_or_blocking_other_hub(self):
        engine=self.module.SignalEngine()
        entered,release=threading.Event(),threading.Event()
        def busy():
            with self.module._locks['round']:
                entered.set();release.wait(3)
        worker=threading.Thread(target=busy);worker.start()
        try:
            self.assertTrue(entered.wait(1))
            self.assertFalse(engine.tick('round',self.now,0))
            self.send.assert_not_called()
        finally:release.set();worker.join(2)
        self.assertTrue(engine.tick('round',self.now,2))
        self.assertEqual(self.send.call_count,1)

    def test_page_command_pauses_engine_until_http_reply_has_been_sent(self):
        engine=self.module.SignalEngine()
        def reply(*args,**kwargs):
            self.assertFalse(engine.tick('round',self.now,0))
            self.assertEqual(self.module._page_active['round'],1)
        handler=object.__new__(self.module.H)
        handler.path='/signal?hub=round';handler.client_address=('127.0.0.1',123)
        handler.command='GET';handler.headers=Message();handler.headers['Host']='hsb1:8765'
        handler._reply=Mock(side_effect=reply)
        handler.do_GET()
        self.assertEqual(self.module._page_active['round'],0)
        self.send.assert_not_called()
        self.assertTrue(engine.tick('round',self.now,2))

    def test_quiet_hours_force_steady_five_percent_and_unknown_stays_lit(self):
        night=self.stamp('2026-10-29T23:00:00+01:00')
        self.now=night;self.feed(oldest_expiry_at=night+60)
        engine=self.module.SignalEngine()
        self.assertTrue(engine.tick('round',night,0))
        self.send.assert_called_once_with('round','set_rgb',[(5<<24)|0x18C2B0],attempts=1)
        self.assertFalse(engine.tick('round',night+2,2))
        self.assertEqual(engine.previous['round'][1]['mode'],'steady')
        self.module.FEED_FILE.write_text('bad')
        self.assertTrue(engine.tick('round',night+4,4))
        self.send.assert_called_with('round','set_rgb',[(5<<24)|0x8FA3B0],attempts=1)

    def test_alternate_and_ten_second_test_return_to_static_live_state(self):
        self.module.save_settings('round',dict(rule='regular',rgb='18C2B0',rgb2='FFA020',bri='20',mode='alternate',takt='2'))
        self.feed();engine=self.module.SignalEngine()
        engine.tick('round',self.now,0);engine.tick('round',self.now+2,2)
        self.send.assert_called_with('round','set_rgb',[(20<<24)|0xFFA020],attempts=1)
        self.module._signal_tests['round']=(10,'unknown',self.module._engine_settings('round')['rules']['unknown'])
        engine.tick('round',self.now+4,4)
        self.send.assert_called_with('round','set_rgb',[(5<<24)|0x8FA3B0],attempts=1)
        engine.tick('round',self.now+10,10)
        self.send.assert_called_with('round','set_rgb',[(20<<24)|0x18C2B0],attempts=1)

    def test_automatic_sound_off_by_default_rate_limited_and_durable_deduplication(self):
        feed=self.feed()
        engine=self.module.SignalEngine()
        with patch.object(self.module,'play_tone') as tone:
            engine._auto_sound('round',self.module.get_settings()['settings']['round'],feed,self.now)
            tone.assert_not_called()
            self.module.save_settings('round',{'auto_sound':'1'})
            feed['desks']['ppm']['generation']=2
            engine._auto_sound('round',self.module.get_settings()['settings']['round'],feed,self.now)
            tone.assert_called_once_with('round',10,10,1000)
            feed['desks']['ppm']['generation']=3
            engine._auto_sound('round',self.module.get_settings()['settings']['round'],feed,self.now+100)
            self.assertEqual(tone.call_count,1)
            engine._auto_sound('round',self.module.get_settings()['settings']['round'],feed,self.now+700)
            self.assertEqual(tone.call_count,1)  # suppressed item never replays later
            feed['desks']['ppm']['generation']=4
            engine._auto_sound('round',self.module.get_settings()['settings']['round'],feed,self.now+700)
            self.assertEqual(tone.call_count,2)
            fresh=self.module.SignalEngine()
            fresh._auto_sound('round',self.module.get_settings()['settings']['round'],feed,self.now+1400)
            self.assertEqual(tone.call_count,2)

    def test_automatic_sound_never_runs_in_vienna_quiet_hours(self):
        self.module.save_settings('round',{'auto_sound':'1'})
        engine=self.module.SignalEngine()
        with patch.object(self.module,'play_tone') as tone:
            for stamp in ('2026-10-29T20:00:00+01:00','2026-10-30T07:29:00+01:00'):
                self.now=self.stamp(stamp);feed=self.feed(generation=int(self.now))
                engine._auto_sound('round',self.module.get_settings()['settings']['round'],feed,self.now)
            tone.assert_not_called()

    def test_engine_exceptions_have_fixed_log_and_worker_keeps_running(self):
        engine=self.module.SignalEngine()
        engine.stop=Mock();engine.stop.is_set.side_effect=[False,False,True]
        with patch.object(engine,'tick',side_effect=[RuntimeError('private-packet-fixture'),True]) as tick, patch('sys.stderr',new_callable=io.StringIO) as log:
            engine.run('round')
        self.assertEqual(tick.call_count,2)
        self.assertEqual(log.getvalue(),'aqara-nightlight: signal engine tick failed\n')
        self.assertEqual(engine.stop.wait.call_count,2)

    def test_leaving_desk_finishes_blink_before_a_later_page_command(self):
        self.feed(oldest_expiry_at=self.now+60)
        engine=self.module.SignalEngine();self.module._engine=engine
        engine.tick('round',self.now,0);engine.tick('round',self.now+2,2)
        self.send.reset_mock()
        self.module.save_settings('round',{'usage':'nightlight'})
        self.send.assert_called_once_with('round','set_rgb',[(50<<24)|0x18C2B0],attempts=1)
        self.assertFalse(engine.tick('round',self.now+4,4))
        self.assertEqual(self.send.call_count,1)

    def test_unknown_black_colours_are_rejected_in_both_slots(self):
        for first,second in [('000000','18C2B0'),('8FA3B0','000000')]:
            self.assertFalse(self.result(f'/settings?hub=round&rule=unknown&rgb={first}&rgb2={second}&bri=5&mode=alternate&takt=2')['ok'])

    def test_every_lit_rule_rejects_black_in_either_slot_in_every_mode(self):
        for key in self.module.RULE_KEYS:
            for mode in ('steady', 'blink', 'alternate'):
                for slot in ('rgb', 'rgb2'):
                    for bri in (1, 20, 100):
                        with self.subTest(key=key, mode=mode, slot=slot, bri=bri):
                            rule = dict(rgb='18C2B0', rgb2='FFA020', bri=bri, mode=mode, takt=2)
                            rule[slot] = '000000'
                            self.assertFalse(self.module._valid_rule(rule, key))
                            rule['bri'] = 0
                            self.assertEqual(self.module._valid_rule(rule, key), key != 'unknown')

    def test_black_rule_saves_and_signal_tests_return_400_without_side_effects(self):
        self.module.save_settings('round', {})
        before = self.module.SETTINGS_FILE.read_bytes()
        with patch.object(self.module, 'set_light') as light, patch.object(self.module, 'quiet_hours', return_value=True):
            for endpoint in ('settings', 'signal-test'):
                for method in ('GET', 'POST'):
                    for key in self.module.RULE_KEYS:
                        for mode in ('steady', 'blink', 'alternate'):
                            for slot in ('rgb', 'rgb2'):
                                with self.subTest(endpoint=endpoint, method=method, key=key, mode=mode, slot=slot):
                                    colors = dict(rgb='18C2B0', rgb2='FFA020')
                                    colors[slot] = '000000'
                                    handler = self.request(f'/{endpoint}?hub=round&rule={key}&rgb={colors["rgb"]}&rgb2={colors["rgb2"]}&bri=20&mode={mode}&takt=2&all=1', method=method)
                                    result = json.loads(handler._reply.call_args.args[0])
                                    self.assertEqual(handler._reply.call_args.kwargs['status'], 400)
                                    self.assertFalse(result['ok'])
                                    self.assertEqual(result['code'], 'invalid_rule')
                                    self.assertIn('Schwarz', result['error'])
                                    self.assertEqual(self.module.SETTINGS_FILE.read_bytes(), before)
            light.assert_not_called()
        self.assertEqual(self.module._signal_tests, {})
        self.send.assert_not_called()

    def test_saved_black_lit_rules_fail_closed_on_read(self):
        for slot in ('rgb', 'rgb2'):
            with self.subTest(slot=slot):
                settings = self.module.default_settings()
                settings['round']['rules']['regular'][slot] = '000000'
                self.module.SETTINGS_FILE.write_text(json.dumps(settings))
                with self.assertRaises(self.module.SettingsStateError):
                    self.module.SignalEngine().tick('round', self.now, 0)
        self.send.assert_not_called()

    def test_engine_rejects_black_in_live_and_test_rules_before_single_attempt_send(self):
        for source in ('live', 'test'):
            for slot in ('rgb', 'rgb2'):
                for mode in ('steady', 'blink', 'alternate'):
                    with self.subTest(source=source, slot=slot, mode=mode):
                        rule = dict(rgb='18C2B0', rgb2='FFA020', bri=20, mode=mode, takt=2)
                        rule[slot] = '000000'
                        engine = self.module.SignalEngine()
                        signal = dict(key='regular:ppm', rule=rule, quiet=False)
                        if source == 'test':
                            self.module._signal_tests['round'] = (10, 'regular:ppm', rule)
                            signal = dict(key='unknown', rule=self.module._engine_settings('round')['rules']['unknown'], quiet=False)
                        with patch.object(self.module, 'resolve_signal', return_value=signal), self.assertRaises(self.module.RuleValidationError):
                            engine.tick('round', self.now, 0)
                        self.send.assert_not_called()
                        self.assertEqual(engine.next_tick, {})
                        self.assertEqual(engine.previous, {})
                        self.assertEqual(engine.applied, {})
                        self.module._signal_tests.clear()
        self.feed()
        engine = self.module.SignalEngine()
        self.assertTrue(engine.tick('round', self.now, 0))
        self.send.assert_called_once_with('round', 'set_rgb', [(20 << 24) | 0x18C2B0], attempts=1)

    def test_engine_finish_rejects_cached_black_in_either_slot(self):
        for slot in ('rgb', 'rgb2'):
            with self.subTest(slot=slot):
                rule = dict(rgb='18C2B0', rgb2='FFA020', bri=20, mode='alternate', takt=2)
                rule[slot] = '000000'
                engine = self.module.SignalEngine()
                engine.previous['round'] = ('regular:ppm', rule)
                with self.assertRaises(self.module.RuleValidationError):
                    engine.finish('round')
        self.send.assert_not_called()

    def test_explicit_zero_brightness_black_rule_remains_off(self):
        query = dict(rule='regular', rgb='000000', rgb2='000000', bri='0', mode='alternate', takt='2')
        self.assertTrue(self.module.save_settings('round', query)['ok'])
        with patch.object(self.module, 'set_light', return_value={'ok': True}) as light:
            self.assertTrue(self.module.test_signal('round', query)['ok'])
            light.assert_called_once_with('round', '18C2B0', 0)
        self.module._signal_tests.clear()
        self.feed()
        engine = self.module.SignalEngine()
        self.assertTrue(engine.tick('round', self.now, 0))
        self.assertTrue(engine.tick('round', self.now + 2, 2))
        self.assertEqual(self.send.call_args_list, [call('round', 'set_rgb', [0x18C2B0], attempts=1),call('round', 'set_rgb', [0], attempts=1)])

    def test_block_reservation_reduces_fsync_and_never_reuses_after_crash(self):
        with patch.object(self.module.os,'fsync',wraps=self.module.os.fsync) as sync:
            ids=[self.module._next_id() for _ in range(256)]
            self.assertEqual(ids,list(range(1,257)))
            self.assertEqual(sync.call_count,2)  # data + directory, once per block
            self.assertEqual(self.module._next_id(),257)
            self.assertEqual(sync.call_count,4)
        fresh=load(state_directory=self.tmp.name)
        self.assertEqual(fresh._next_id(),513)
        self.assertEqual(int(Path(self.module.ID_FILE).read_text()),768)

    def test_counter_file_failure_never_calls_or_blames_the_hub(self):
        module = load()
        module.ID_FILE = self.module.ID_FILE
        Path(module.ID_FILE).write_text('corrupt')
        with patch.object(module,'_connect') as connect:
            with self.assertRaises(module.MessageIdStateError) as caught:
                module.call('round','set_rgb',[1])
            connect.assert_not_called()
        with patch('sys.stderr',new_callable=io.StringIO) as journal:
            result=module.error_response(caught.exception)
        self.assertEqual(result['code'],'msgid_state')
        self.assertEqual(journal.getvalue(),'aqara-nightlight: message id state failed\n')

    def test_failed_reservation_does_not_issue_ids_or_damage_high_water_mark(self):
        Path(self.module.ID_FILE).write_text('10000')
        with patch.object(self.module.os,'replace',side_effect=OSError()), self.assertRaises(OSError):
            self.module._next_id()
        self.assertEqual(Path(self.module.ID_FILE).read_text(),'10000')
        self.assertEqual(self.module._next_id(),10001)

    def test_every_new_control_attribute_has_one_value_and_expected_identity(self):
        page=PageParser(self.module.PAGE)
        expected={'data-usage':{'nightlight','desk'},'data-duration':{'full','short'},'data-auto-duration':{'full','short'},
                  'data-tab':{'light','sounds','signal','rules','auto-tone','desks'},
                  'data-multiple':{'cycle','own'},
                  'data-rule':set(self.module.RULE_KEYS),'data-rule-mode':{'steady','blink','alternate'},
                  'data-rule-slot':{'rgb','rgb2'}, 'data-rule-color':{'18C2B0','FFA020','9B6BFF','8FA3B0','FF2A00','FFFFFF'},
                  'data-save-place':set(self.module.PRESET_IDS),'data-rename-place':set(self.module.PRESET_IDS),
                  'data-delete-place':set(self.module.PRESET_IDS),'data-rule-place':set(self.module.PRESET_IDS)}
        for attribute,values in expected.items():
            found=[]
            for tag,pairs in page.raw_elements:
                if tag!='button':continue
                keys=[key for key,_ in pairs]
                self.assertEqual(len(keys),len(set(keys)),pairs)
                found.extend(v for k,v in pairs if k==attribute)
            self.assertEqual(set(found),values,attribute)
            self.assertEqual(len(found),len(values),attribute)


class Version33Test(unittest.TestCase):
    request = ApiTest.request
    FAKE_KEY = "FAKE-DESK-SIGNAL-KEY-DO-NOT-USE"
    FAKE_REPLACEMENT = "FAKE-REPLACEMENT-KEY-DO-NOT-USE"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.module = load(state_directory=self.tmp.name)
        self.now = self.module.datetime.fromisoformat("2026-10-30T12:00:00+01:00").timestamp()
        self.payload = dict(hub="round", short="ABC", name="Example", url="https://desk.invalid", rgb="18C2B0", key=self.FAKE_KEY)
        self.guard = [("Host", "hsb1:8765"), ("X-Nightlight", "1"), ("X-Nightlight-Mode", "erwachsen")]

    def save_fake(self, **changes):
        with patch.object(self.module, "check_desk_key", return_value=True), patch("sys.stderr", new_callable=io.StringIO):
            return self.module.desk_action("round", {**self.payload, **changes})

    def seed(self, n=2):
        settings = {h:self.module._migrate_hub(v) for h,v in self.module._legacy_defaults().items()}
        for cfg in settings.values():
            for i in range(2, n):
                desk = json.loads(json.dumps(cfg["desks"][0]))
                desk.update(id=f"{i:032x}", short=f"D{i:03}", name="Example", rgb="AABBCC")
                cfg["desks"].append(desk)
                cfg["thresholds"][desk["id"]] = 4
                cfg["sound_generation"][desk["id"]] = 0
            cfg["desks"] = cfg["desks"][:n]
            for field in ("thresholds", "sound_generation"):
                cfg[field] = {d["id"]:cfg[field][d["id"]] for d in cfg["desks"]}
        self.module._atomic_json(self.module.SETTINGS_FILE, settings)
        return settings

    def feed(self, settings):
        return dict(version=1, updated_at=self.now, desks={d["id"]:dict(open=2, held=1, oldest_held_at=self.now-3600, oldest_expiry_at=None, generation=1) for d in settings["desks"]})

    def test_fresh_install_has_zero_desks_and_never_false_idle(self):
        cfg = self.module.get_settings()["settings"]["round"]
        self.assertEqual(cfg["desks"], [])
        for feed in (None, dict(desks={})):
            resolved = self.module.resolve_signal(cfg, feed, self.now)
            self.assertEqual(resolved["key"], "unknown")
            self.assertGreater(resolved["rule"]["bri"], 0)

    def test_settings_matrix_migration_is_lossless_atomic_and_idempotent(self):
        old = self.module._legacy_defaults()
        old["round"]["rules"]["regular:ppm"]["rgb"] = "123456"
        old["round"]["rules"]["urgent:pma"]["bri"] = 81
        old["round"]["rules"]["urgent:pma"]["rgb2"] = "ABCDEF"
        old["round"]["rules"]["open:both"]["rgb"] = "000000"
        old["round"]["seen"] = dict(ppm=4,pma=8)
        self.module.SETTINGS_FILE.write_text(json.dumps(old))
        with patch.object(self.module.os, "replace", wraps=self.module.os.replace) as replace:
            migrated = self.module._engine_settings("round")
            self.assertEqual(replace.call_count, 1)
            inode = self.module.SETTINGS_FILE.stat().st_ino
            raw = self.module.SETTINGS_FILE.read_bytes()
            self.assertEqual(self.module._engine_settings("round"), migrated)
            self.assertEqual(replace.call_count, 1)
            self.assertEqual(self.module.SETTINGS_FILE.stat().st_ino, inode)
            self.assertEqual(self.module.SETTINGS_FILE.read_bytes(), raw)
        self.assertEqual(migrated["legacy_rules"], old["round"]["rules"])
        self.assertEqual(migrated["desks"][0]["rgb"], "123456")
        self.assertEqual(migrated["rules"]["urgent"], old["round"]["rules"]["urgent:ppm"])
        self.assertTrue(migrated["desks"][1]["override"])
        self.assertEqual(migrated["desks"][1]["rules"]["urgent"]["bri"], 81)
        self.assertEqual(migrated["seen"], old["round"]["seen"])
        self.assertEqual(stat.S_IMODE(self.module.SETTINGS_FILE.stat().st_mode), 0o600)

    def test_invalid_matrix_and_failed_migration_preserve_original_bytes(self):
        old = self.module._legacy_defaults()
        old["round"]["rules"]["urgent:pma"]["takt"] = 1
        self.module.SETTINGS_FILE.write_text(json.dumps(old))
        before = self.module.SETTINGS_FILE.read_bytes()
        with self.assertRaises(self.module.SettingsStateError): self.module.get_settings()
        self.assertEqual(self.module.SETTINGS_FILE.read_bytes(), before)
        self.module.SETTINGS_FILE.write_text(json.dumps(self.module._legacy_defaults()))
        before = self.module.SETTINGS_FILE.read_bytes()
        with patch.object(self.module.os, "replace", side_effect=OSError()), self.assertRaises(OSError): self.module.get_settings()
        self.assertEqual(self.module.SETTINGS_FILE.read_bytes(), before)
        self.assertEqual(list(Path(self.tmp.name).glob(".settings-*")), [])

    def test_corrupt_new_schema_fails_closed_without_overwriting(self):
        settings = self.seed()
        for modify in (
            lambda s:s["round"].update(version=True),
            lambda s:s["round"]["desks"][0].update(id="../../outside"),
            lambda s:s["round"]["desks"][0].update(rgb="000000"),
            lambda s:s["round"]["multiple"].update(rgb="000000"),
            lambda s:s["round"]["desks"].append(s["round"]["desks"][0]),
        ):
            value = json.loads(json.dumps(settings)); modify(value)
            self.module.SETTINGS_FILE.write_text(json.dumps(value)); before = self.module.SETTINGS_FILE.read_bytes()
            with self.assertRaises(self.module.SettingsStateError): self.module.get_settings()
            self.assertEqual(self.module.SETTINGS_FILE.read_bytes(), before)

    def test_counts_capability_must_be_verified_on_test_and_every_save(self):
        for test in (False, True):
            with self.assertRaises(self.module.DeskKeyError): self.module.desk_action("round", self.payload, test=test)
            for verdict in (False, None, "true", {"counts_only":True}):
                with patch.object(self.module, "check_desk_key", return_value=verdict), self.assertRaises(self.module.DeskKeyError): self.module.desk_action("round", self.payload, test=test)
        self.assertFalse(self.module.KEY_DIRECTORY.exists())
        self.assertFalse(self.module.SETTINGS_FILE.exists())
        with patch.object(self.module, "check_desk_key", side_effect=RuntimeError(self.FAKE_KEY)), self.assertRaises(self.module.DeskKeyError) as caught:
            self.module.desk_action("round", self.payload)
        self.assertNotIn(self.FAKE_KEY, str(caught.exception))
        saved = self.save_fake()["settings"]["round"]["desks"][0]
        before = self.module.SETTINGS_FILE.read_bytes()
        with self.assertRaises(self.module.DeskKeyError): self.module.desk_action("round", dict(hub="round",id=saved["id"]))
        self.assertEqual(self.module.SETTINGS_FILE.read_bytes(), before)

    def test_key_modes_write_only_output_and_audit_never_contain_material(self):
        with patch.object(self.module, "check_desk_key", return_value=True), patch("sys.stderr", new_callable=io.StringIO) as log:
            result = self.module.desk_action("round", self.payload)
        cfg = self.module._engine_settings("round"); desk = cfg["desks"][0]
        path = self.module.KEY_DIRECTORY / desk["key_ref"]
        self.assertEqual(stat.S_IMODE(self.module.KEY_DIRECTORY.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(self.module._read_key(desk["key_ref"]), self.FAKE_KEY)
        public = json.dumps([result, self.module.get_settings(), self.module.signal_status("round")])
        self.assertNotIn(self.FAKE_KEY, public)
        self.assertNotIn("key_ref", public)
        self.assertNotIn(self.FAKE_KEY, log.getvalue())
        self.assertEqual(log.getvalue(), "aqara-nightlight: desk add\n")
        self.assertNotIn(self.FAKE_KEY, self.module.SETTINGS_FILE.read_text())
        self.assertEqual(cfg["history"][0]["action"], "add")
        self.assertEqual(set(cfg["history"][0]), {"action","short","at"})

    def test_test_only_never_persists_a_key_or_settings(self):
        with patch.object(self.module, "check_desk_key", return_value=True):
            self.assertEqual(self.module.desk_action("round",self.payload,test=True), {"ok":True,"counts_only":True})
        self.assertFalse(self.module.KEY_DIRECTORY.exists())
        self.assertFalse(self.module.SETTINGS_FILE.exists())

    def test_replace_and_remove_require_confirmation_and_leave_revoke_reminder(self):
        first = self.save_fake(); desk = first["settings"]["round"]["desks"][0]
        ref = self.module._engine_settings("round")["desks"][0]["key_ref"]
        with patch.object(self.module, "check_desk_key", return_value=True):
            with self.assertRaises(self.module.DeskKeyError): self.module.desk_action("round",{**self.payload,"id":desk["id"],"key":self.FAKE_REPLACEMENT})
            with self.assertRaises(self.module.DeskKeyError): self.module.desk_action("round",dict(id=desk["id"],action="remove"))
        replaced = self.save_fake(id=desk["id"],key=self.FAKE_REPLACEMENT,confirm="replace")
        self.assertTrue(replaced["revoke"])
        self.assertFalse((self.module.KEY_DIRECTORY / ref).exists())
        current = self.module._engine_settings("round")["desks"][0]
        self.assertEqual(self.module._read_key(current["key_ref"]),self.FAKE_REPLACEMENT)
        with patch("sys.stderr",new_callable=io.StringIO):
            removed = self.module.desk_action("round",dict(id=desk["id"],action="remove",confirm="remove"))
        self.assertTrue(removed["revoke"])
        self.assertEqual(removed["settings"]["round"]["desks"],[])
        self.assertEqual(list(self.module.KEY_DIRECTORY.iterdir()),[])
        self.assertEqual([e["action"] for e in removed["settings"]["round"]["history"]],["add","replace","remove"])

    def test_failed_key_or_settings_commit_preserves_previous_key_and_metadata(self):
        desk = self.save_fake()["settings"]["round"]["desks"][0]
        before = self.module.SETTINGS_FILE.read_bytes(); files = list(self.module.KEY_DIRECTORY.iterdir())
        replace = self.module.os.replace
        def fail_settings(source,target):
            if target == self.module.SETTINGS_FILE: raise OSError(self.FAKE_REPLACEMENT)
            return replace(source,target)
        for operation in ("settings","key"):
            with patch.object(self.module.os,"replace",side_effect=fail_settings if operation == "settings" else OSError(self.FAKE_REPLACEMENT)):
                with self.assertRaises(self.module.DeskKeyError): self.save_fake(id=desk["id"],key=self.FAKE_REPLACEMENT,confirm="replace")
            self.assertEqual(self.module.SETTINGS_FILE.read_bytes(),before)
            self.assertEqual(list(self.module.KEY_DIRECTORY.iterdir()),files)
            self.assertEqual(self.module._read_key(files[0].name),self.FAKE_KEY)

    def test_post_rename_sync_failure_never_deletes_a_committed_generation(self):
        desk = self.save_fake()["settings"]["round"]["desks"][0]
        atomic = self.module._atomic_json
        def fail_after_settings(path,value):
            atomic(path,value)
            if path == self.module.SETTINGS_FILE: raise OSError("FAKE-FSYNC-FAILURE")
        with patch.object(self.module,"_atomic_json",side_effect=fail_after_settings), self.assertRaises(self.module.DeskKeyError) as caught:
            self.save_fake(id=desk["id"],key=self.FAKE_REPLACEMENT,confirm="replace")
        committed = self.module._engine_settings("round")["desks"][0]
        self.assertEqual(self.module._read_key(committed["key_ref"]),self.FAKE_REPLACEMENT)
        self.assertEqual(len(list(self.module.KEY_DIRECTORY.iterdir())),2)
        self.assertTrue(self.module.error_response(caught.exception)["revoke"])

    def test_corrupt_key_directory_cannot_redirect_removal_outside_state(self):
        desk = self.save_fake()["settings"]["round"]["desks"][0]
        original = self.module.KEY_DIRECTORY
        retained = original.with_name("retained-private-keys")
        original.rename(retained)
        original.symlink_to(retained,target_is_directory=True)
        before = self.module.SETTINGS_FILE.read_bytes()
        with self.assertRaises(self.module.DeskKeyError):
            self.module.desk_action("round",dict(id=desk["id"],action="remove",confirm="remove"))
        self.assertEqual(len(list(retained.iterdir())),1)
        self.assertEqual(self.module.SETTINGS_FILE.read_bytes(),before)

    def test_hardlinked_and_oversized_key_files_are_not_read(self):
        desk = self.save_fake()["settings"]["round"]["desks"][0]
        path = next(self.module.KEY_DIRECTORY.iterdir())
        sibling = path.with_name("fake-hardlink")
        os.link(path,sibling)
        with self.assertRaises(self.module.DeskKeyError): self.module._read_key(path.name)
        sibling.unlink()
        path.write_text("FAKE"*1024)
        with self.assertRaises(self.module.DeskKeyError): self.module._read_key(path.name)

    def test_restore_and_wrong_key_permissions_report_missing_without_reading(self):
        desk = self.save_fake()["settings"]["round"]["desks"][0]
        path = next(self.module.KEY_DIRECTORY.iterdir())
        path.chmod(0o644)
        self.assertFalse(self.module.get_settings()["settings"]["round"]["desks"][0]["key_set"])
        with self.assertRaises(self.module.DeskKeyError): self.module._read_key(path.name)
        path.unlink()
        restored = load(state_directory=self.tmp.name).get_settings()["settings"]["round"]["desks"][0]
        self.assertEqual(restored["id"],desk["id"])
        self.assertFalse(restored["key_set"])

    def test_symlinked_key_directory_and_files_are_refused(self):
        elsewhere = Path(self.tmp.name)/"elsewhere"; elsewhere.mkdir()
        self.module.KEY_DIRECTORY.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaises(self.module.DeskKeyError): self.save_fake()
        self.assertEqual(list(elsewhere.iterdir()),[])
        self.assertFalse(self.module.SETTINGS_FILE.exists())

    def test_key_destinations_and_untrusted_scope_assertions_are_refused(self):
        for changes in (dict(url="http://desk.invalid"),dict(url="https://user:pass@desk.invalid"),dict(url="https://desk.invalid/other"),dict(url="https://desk.invalid?key=FAKE"),dict(counts_only="1"),dict(key="tiny"),dict(short="X"),dict(name=""),dict(rgb="000000")):
            with patch.object(self.module,"check_desk_key",return_value=True), self.assertRaises((self.module.DeskKeyError,self.module.SettingsStateError)):
                self.module.desk_action("round",{**self.payload,**changes})
        desk = self.save_fake()["settings"]["round"]["desks"][0]
        with patch.object(self.module,"check_desk_key",return_value=True) as verifier, self.assertRaises(self.module.DeskKeyError):
            self.module.desk_action("round",dict(id=desk["id"],url="https://other.invalid"))
        verifier.assert_not_called()

    def test_desk_http_requires_one_marker_adult_post_and_network_guards(self):
        denied = [[],[("X-Nightlight","1"),("X-Nightlight","1"),("X-Nightlight-Mode","erwachsen")],[("X-Nightlight","1"),("X-Nightlight-Mode","kind")],[("X-Nightlight","1"),("X-Nightlight-Mode","erwachsen"),("X-Nightlight-Mode","erwachsen")]]
        for endpoint in ("/desk","/desk-test"):
            for headers in denied:
                request = self.request(endpoint,headers=[("Host","hsb1:8765"),*headers],method="POST",body=self.payload)
                request.send_error.assert_called_once_with(403)
            for method in ("GET","OPTIONS"):
                self.request(endpoint,headers=self.guard,method=method).send_error.assert_called_once_with(403)
            for bad in (dict(peer="203.0.113.8"),dict(headers=[*self.guard,("Origin","https://foreign.invalid")]),dict(headers=[*self.guard,("Sec-Fetch-Site","cross-site")])):
                self.request(endpoint,method="POST",body=self.payload,**bad).send_error.assert_called_once_with(403)
            self.request(endpoint+"?key=FAKE-DO-NOT-USE",headers=self.guard,method="POST",body=self.payload).send_error.assert_called_once_with(403)
        self.assertFalse(self.module.KEY_DIRECTORY.exists())

    def test_desk_http_body_only_write_only_safe_refusal_and_success(self):
        refused = self.request("/desk",headers=self.guard,method="POST",body=self.payload)
        self.assertEqual(refused._reply.call_args.kwargs["status"],400)
        self.assertNotIn(self.FAKE_KEY,refused._reply.call_args.args[0].decode())
        with patch.object(self.module,"check_desk_key",return_value=True), patch("sys.stderr",new_callable=io.StringIO):
            accepted = self.request("/desk",headers=self.guard,method="POST",body=self.payload)
        self.assertTrue(json.loads(accepted._reply.call_args.args[0])["ok"])
        self.assertNotIn(self.FAKE_KEY,accepted._reply.call_args.args[0].decode())
        self.assertNotIn(self.FAKE_KEY,json.dumps(self.module.get_settings()))
        for body,extra in ((b"{",[]),(b"[]",[]),(b"{}",[("Content-Length","1"),("Content-Length","1")]),(b"{}",[("Transfer-Encoding","chunked")]),(b"{}",[("Content-Type","text/plain")])):
            handler = self.request("/desk",headers=[*self.guard,*extra],method="POST",body=body)
            self.assertEqual(handler._reply.call_args.kwargs["status"],400)

    def test_arbitrary_desks_only_highest_urgency_colours_cycle_each_takt(self):
        settings = self.seed(5); cfg = settings["round"]; feed = self.feed(cfg)
        resolved = self.module.resolve_signal(cfg,feed,self.now)
        self.assertEqual(resolved["colors"],[d["rgb"] for d in cfg["desks"]])
        feed["desks"]["pma"]["oldest_expiry_at"] = self.now+60
        resolved = self.module.resolve_signal(cfg,feed,self.now)
        self.assertEqual(resolved["key"],"urgent:pma")
        self.assertEqual(resolved["rule"]["rgb"],cfg["desks"][1]["rgb"])
        self.assertEqual(resolved["colors"],[])
        feed["desks"]["ppm"]["oldest_expiry_at"] = self.now+60
        resolved = self.module.resolve_signal(cfg,feed,self.now)
        self.assertEqual(resolved["colors"],["18C2B0","FFA020"])
        self.module.FEED_FILE.write_text(json.dumps(feed))
        engine = self.module.SignalEngine()
        with patch.object(self.module,"call",return_value=(["ok"],1)) as send:
            for phase in range(5):
                self.assertTrue(engine.tick("round",self.now+phase*2,phase*2))
                self.assertEqual(send.call_args.args[2][0],(50<<24)|int(resolved["colors"][phase%2],16))
                self.assertEqual(engine.applied["round"]["bri"], 50)
                self.assertIs(engine.applied["round"]["capped"], True)
                self.assertEqual(send.call_args.kwargs,{"attempts":1})
                self.assertFalse(engine.tick("round",self.now+phase*2+1,phase*2+1))
        self.assertEqual(engine.desk_applied["round"]["ppm"]["rgb"],"18C2B0")
        self.assertEqual(engine.desk_applied["round"]["pma"]["rgb"],"FFA020")

    def test_multiple_own_colour_override_and_incomplete_feed(self):
        cfg = self.seed()["round"]; feed = self.feed(cfg)
        before = self.module.SETTINGS_FILE.read_bytes()
        for query in (dict(multiple_mode="bad"),dict(multiple_rgb="000000"),dict(multiple_rgb="BAD")):
            with self.assertRaises(ValueError): self.module.save_settings("round",query)
            self.assertEqual(self.module.SETTINGS_FILE.read_bytes(),before)
        cfg["multiple"] = dict(mode="own",rgb="ABCDEF")
        resolved = self.module.resolve_signal(cfg,feed,self.now)
        self.assertEqual(resolved["rule"]["rgb"],"ABCDEF")
        self.assertEqual(resolved["colors"],[])
        cfg["desks"][0]["override"] = True
        cfg["desks"][0]["rules"]["regular"].update(bri=81,mode="alternate",rgb2="FF2A00",takt=5)
        feed["desks"]["pma"].update(open=0,held=0,oldest_held_at=None)
        resolved = self.module.resolve_signal(cfg,feed,self.now)
        self.assertEqual((resolved["rule"]["rgb"],resolved["rule"]["bri"],resolved["rule"]["takt"]),("18C2B0",81,5))
        del feed["desks"]["pma"]
        self.assertEqual(self.module.resolve_signal(cfg,feed,self.now)["key"],"unknown")

    @unittest.skipUnless(shutil.which("nix-instantiate"),"Nix is required for pure backup config evaluation")
    def test_restic_exclusion_is_in_actual_evaluated_compose_and_script(self):
        expression = 'let c = import ./hosts/hsb1/docker/compose-spec.nix; in { exclude = c.services.restic-cron-hetzner.environment.RESTIC_EXCLUDE_NIGHTLIGHT_KEYS; mounts = c.services.restic-cron-hetzner.volumes; }'
        result = subprocess.run(["nix-instantiate","--eval","--strict","--json","--expr",expression],cwd=ROOT,capture_output=True,text=True,check=True)
        value = json.loads(result.stdout)
        self.assertEqual(value["exclude"],"*/aqara-nightlight/desk-keys")
        self.assertIn("./restic-cron/hetzner/run_backup.sh:/usr/local/bin/run_backup.sh:ro",value["mounts"])
        script = (ROOT/"hosts/hsb1/docker/restic-cron/hetzner/run_backup.sh").read_text()
        self.assertIn('--exclude "${RESTIC_EXCLUDE_NIGHTLIGHT_KEYS:-*/aqara-nightlight/desk-keys}"',script)
        import fnmatch
        for root in ("/var/lib","/var/lib/private","/backup/var/lib/private"):
            self.assertTrue(fnmatch.fnmatch(root+"/aqara-nightlight/desk-keys",value["exclude"]))


    @unittest.skipUnless(shutil.which("restic"),"Restic is required to exercise its real exclusion matcher")
    def test_real_restic_snapshot_excludes_keys_at_both_state_roots(self):
        root = Path(self.tmp.name)
        source = root/"FAKE-BACKUP-SOURCE"
        for parent in (source/"var/lib",source/"var/lib/private",source/"backup/var/lib/private"):
            state = parent/"aqara-nightlight"
            keys = state/"desk-keys"
            keys.mkdir(parents=True)
            (keys/"FAKE-KEY-DO-NOT-USE").write_text(self.FAKE_KEY)
            (state/"settings.json").write_text('{"fixture":"FAKE-METADATA"}')
        password = root/"FAKE-RESTIC-PASSWORD-DO-NOT-USE"
        password.write_text("FAKE-LOCAL-TEST-PASSWORD-DO-NOT-USE")
        repository = root/"FAKE-LOCAL-RESTIC-REPOSITORY"
        args = [shutil.which("restic"),"--no-cache","--repo",str(repository),"--password-file",str(password)]
        def local(*arguments):
            return subprocess.run([*args,*arguments],check=True,text=True,capture_output=True,timeout=30).stdout
        local("init")
        local("backup","--exclude","*/aqara-nightlight/desk-keys",str(source))
        entries = [json.loads(line) for line in local("ls","--json","latest").splitlines()]
        paths = [e["path"] for e in entries if e.get("type") == "file"]
        self.assertEqual(len([p for p in paths if p.endswith("/settings.json")]),3)
        self.assertFalse(any("desk-keys" in p for p in paths))


class ThirdHubV33Test(unittest.TestCase):
    """Exercise the activation boundary using existing two-hub v3.3 files."""
    request = ApiTest.request

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.module = load(state_directory=self.tmp.name)
        # Model a migrated installation with customised places, desk rules,
        # overrides and generation watermarks, rather than a fresh install.
        self.settings = {
            hub: self.module._migrate_hub(value)
            for hub, value in self.module._legacy_defaults().items() if hub != "kg"
        }
        self.settings["plug"].update(desks=[], thresholds={}, sound_generation={}, legacy_rules=None)
        cfg = self.settings["round"]
        cfg["desks"][1]["override"] = True
        cfg["desks"][1]["rules"]["regular"]["bri"] = 37
        cfg["rules"]["urgent"].update(rgb="ABCDEF", bri=81)
        cfg["thresholds"]["pma"] = 12
        cfg.update(seen={"ppm": 8, "pma": 13}, sound_generation={"ppm": 8, "pma": 13})
        self.presets = {
            "plug": [{"id": "nacht", "name": "Leise", "rgb": "123456", "bri": 17}],
            "round": [{"id": "nacht", "name": "Abend", "rgb": "ABCDEF", "bri": 73},
                      {"id": "p5", "name": "Warm", "rgb": "FF8C28", "bri": 29}],
        }
        self.module.SETTINGS_FILE.write_text(json.dumps(self.settings, indent=2) + "\n")
        self.module.PRESET_FILE.write_text(json.dumps(self.presets, indent=2) + "\n")
        self.original = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                         for p in (self.module.SETTINGS_FILE, self.module.PRESET_FILE)}

    def result(self, path, method="POST"):
        handler = self.request(path, method=method)
        return json.loads(handler._reply.call_args.args[0])

    def assert_original(self, *paths):
        for path in paths or self.original:
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), self.original[path])

    def assert_existing_entries(self, path, expected):
        stored = json.loads(path.read_text())
        for hub in ("plug", "round"):
            self.assertEqual(stored[hub], expected[hub])
        return stored

    def test_two_hub_reads_fill_only_kg_in_memory_and_never_write(self):
        with patch.object(self.module, "_atomic_json") as write, patch.object(self.module, "call") as send:
            for _ in range(2):
                cfg = self.result("/config", "GET")
                presets = self.result("/presets", "GET")["presets"]
                kg = cfg["settings"]["kg"]
                self.assertEqual(kg, self.module.default_settings()["kg"])
                self.assertEqual((kg["version"], kg["usage"], kg["auto_sound"]), (33, "nightlight", False))
                self.assertEqual((kg["desks"], kg["thresholds"], kg["sound_generation"], kg["history"]),
                                 ([], {}, {}, []))
                self.assertIsNone(kg["legacy_rules"])
                self.assertEqual(presets["kg"], self.module._default_presets()["kg"])
                self.assertEqual(cfg["max_bri"], {"plug": 100, "round": 50, "kg": 100})
                for hub in ("plug", "round"):
                    self.assertEqual(presets[hub], self.presets[hub])
                    self.assertEqual(self.module._engine_settings(hub), self.settings[hub])
                self.module.signal_status("kg")
                self.assertFalse(self.module.SignalEngine().tick("kg"))
            write.assert_not_called()
            send.assert_not_called()
        self.assert_original()
        self.assertFalse(self.module.KEY_DIRECTORY.exists())

    def test_background_sound_generation_writes_preserve_on_disk_hubs(self):
        now = self.module.datetime.fromisoformat("2026-10-30T12:00:00+01:00").timestamp()
        for include_kg in (False, True):
            for auto_sound in (False, True):
                for through_tick in (False, True):
                    with self.subTest(include_kg=include_kg, auto_sound=auto_sound, through_tick=through_tick):
                        expected = json.loads(json.dumps(self.settings))
                        if include_kg:
                            expected["kg"] = self.module.default_settings()["kg"]
                            expected["kg"]["rules"]["regular"]["bri"] = 27
                        cfg = expected["round"]
                        cfg.update(usage="desk", auto_sound=auto_sound)
                        self.module.SETTINGS_FILE.write_text(json.dumps(expected))
                        feed = {"version": 1, "updated_at": now, "desks": {
                            "ppm": {"open": 2, "held": 1, "oldest_held_at": now - 60,
                                    "oldest_expiry_at": None, "generation": 9},
                            "pma": {"open": 0, "held": 0, "oldest_held_at": None,
                                    "oldest_expiry_at": None, "generation": 12},
                        }}
                        self.module.FEED_FILE.write_text(json.dumps(feed))
                        engine = self.module.SignalEngine()
                        with patch.object(self.module, "call", return_value=(["ok"], 1)), \
                                patch.object(self.module, "play_tone") as tone:
                            if through_tick:
                                self.assertTrue(engine.tick("round", now, 0))
                            else:
                                engine._auto_sound("round", self.module._engine_settings("round"),
                                                   self.module.read_feed(now), now)
                            cfg["sound_generation"]["ppm"] = 9
                            if auto_sound:
                                cfg["last_sound"] = now
                                tone.assert_called_once_with("round", cfg["sound_id"], cfg["sound_vol"], cfg["sound_ms"])
                            else:
                                tone.assert_not_called()
                        stored = self.assert_existing_entries(self.module.SETTINGS_FILE, expected)
                        self.assertEqual(stored, expected)
                        if not include_kg:
                            self.assertNotIn("kg", stored)
                        self.assert_original(self.module.PRESET_FILE)

    def test_kg_nacht_apply_uses_defaults_without_persisting_config_or_presets(self):
        with patch.object(self.module, "call", return_value=(["ok"], 1)) as send, patch.object(self.module.time, "sleep"):
            result = self.result("/apply?hub=kg&preset=nacht")
        self.assertTrue(result["ok"])
        self.assertEqual((result["hub"], result["rgb"], result["brightness"], result["capped"]),
                         ("kg", "5C0701", 44, False))
        self.assertEqual(send.call_args_list[0], call("kg", "set_rgb", [(44 << 24) | 0x5C0701]))
        self.assert_original()
        self.assertEqual(json.loads(Path(self.tmp.name, "last-color-kg.json").read_text()), "5C0701")

    def test_each_first_preset_write_save_rename_or_reset_persists_kg_only(self):
        for query, expected in (
            ("rgb=abcdef&bri=100", {"id": "nacht", "name": "Nachtlicht", "rgb": "ABCDEF", "bri": 100}),
            ("name=Schlaflicht", {"id": "nacht", "name": "Schlaflicht", "rgb": "5C0701", "bri": 44}),
            ("reset=1", {"id": "nacht", "name": "Nachtlicht", "rgb": "5C0701", "bri": 44}),
        ):
            with self.subTest(query=query):
                self.module.PRESET_FILE.write_bytes(self.original[self.module.PRESET_FILE][0])
                with patch.object(self.module, "call") as send:
                    result = self.result("/preset?hub=kg&id=nacht&" + query)
                self.assertTrue(result["ok"])
                stored = self.assert_existing_entries(self.module.PRESET_FILE, self.presets)
                self.assertEqual(stored["kg"][0], expected)
                self.assertEqual(load(state_directory=self.tmp.name).get_presets()["presets"]["kg"][0], expected)
                self.assert_original(self.module.SETTINGS_FILE)
                send.assert_not_called()

    def test_settings_first_write_persists_neutral_kg_without_changing_old_desks(self):
        with patch.object(self.module, "call") as send:
            result = self.result("/settings?hub=kg&usage=nightlight")
        self.assertTrue(result["ok"])
        stored = self.assert_existing_entries(self.module.SETTINGS_FILE, self.settings)
        self.assertEqual(stored["kg"], self.module.default_settings()["kg"])
        self.assertEqual(load(state_directory=self.tmp.name)._engine_settings("kg"), stored["kg"])
        self.assert_original(self.module.PRESET_FILE)
        self.assertFalse(self.module.KEY_DIRECTORY.exists())
        send.assert_not_called()

    def test_kg_shares_counter_above_50000_and_never_creates_a_hub_counter(self):
        self.assertEqual((self.module.ID_LIMIT, self.module.ID_BLOCK), (2147483000, 256))
        Path(self.module.ID_FILE).write_text("50200\n")
        peers = {hub: Mock() for hub in self.module.HUBS}
        with patch.object(self.module, "_connect", side_effect=lambda hub: peers[hub]):
            for hub in ("plug", "kg", "round", "kg"):
                self.module.call(hub, "get_prop")
        self.assertEqual(peers["plug"].send.call_args.kwargs["extra_parameters"], {"id": 50201})
        self.assertEqual(peers["round"].send.call_args.kwargs["extra_parameters"], {"id": 50203})
        self.assertEqual([c.kwargs["extra_parameters"]["id"] for c in peers["kg"].send.call_args_list],
                         [50202, 50204])
        self.assertEqual(int(Path(self.module.ID_FILE).read_text()), 50456)
        self.assertEqual(sorted(p.name for p in Path(self.tmp.name).glob("msgid*")), ["msgid", "msgid.lock"])
        fresh = load(state_directory=self.tmp.name)
        self.assertEqual(fresh._next_id(), 50457)
        self.assert_original()

    def test_kg_exhausted_counter_fails_before_connecting_and_never_wraps(self):
        Path(self.module.ID_FILE).write_text(str(self.module.ID_LIMIT))
        with patch.object(self.module, "_connect") as connect:
            with self.assertRaises(self.module.MessageIdStateError):
                self.module.call("kg", "get_prop")
        connect.assert_not_called()
        self.assertEqual(Path(self.module.ID_FILE).read_text(), str(self.module.ID_LIMIT))

    def test_hub_identity_locks_recovery_and_brightness_are_independent(self):
        self.assertEqual(self.module.HUBS,
                         {"plug": "192.168.1.106", "round": "192.168.1.108", "kg": "192.168.1.107"})
        self.assertEqual(self.module.HUB_CONFIG, {"round": {"max_bri": 50}})
        self.assertEqual(len({id(lock) for lock in self.module._locks.values()}), 3)
        with patch.object(self.module, "call", return_value=(["ok"], 1)), patch.object(self.module.time, "sleep"):
            for hub, rgb in (("plug", "112233"), ("round", "AABBCC"), ("kg", "123456")):
                result = self.module.set_light(hub, rgb, 100)
                self.assertEqual((result["brightness"], result["capped"]),
                                 (50, True) if hub == "round" else (100, False))
            fresh = load(state_directory=self.tmp.name)
            with patch.object(fresh, "call", return_value=(["ok"], 1)):
                result = fresh.set_light("kg", "000000", 100)
            self.assertEqual((result["rgb"], result["brightness"]), ("123456", 100))
        for hub, rgb in (("plug", "112233"), ("round", "AABBCC"), ("kg", "123456")):
            self.assertEqual(json.loads(Path(self.tmp.name, "last-color-" + hub + ".json").read_text()), rgb)
        self.assert_original()


class StreamingProgressTest(unittest.TestCase):
    parsed_request = ApiTest.parsed_request

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.module = load()
        self.module.STATE_DIRECTORY = Path(self.tmp.name)
        self.ids = patch.object(self.module, '_next_id', side_effect=range(101,120)).start()
        patch.object(self.module.time,'sleep').start()
        self.addCleanup(patch.stopall)

    def test_offline_discovery_still_streams_all_attempts(self):
        for hub in ('plug', 'round', 'kg'):
            with self.subTest(hub=hub), patch.object(self.module, '_connect', side_effect=TimeoutError()) as connect:
                _, body = self.parsed_request(
                    f'GET /get?hub={hub} HTTP/1.1\r\nHost: hsb1:8765\r\nAccept: application/x-ndjson\r\n\r\n'.encode())
            frames = [json.loads(line) for line in body.splitlines()]
            self.assertEqual(frames[:-1], [dict(progress=i, attempts=4) for i in range(1, 5)])
            self.assertEqual(frames[-1]['code'], 'hub_unavailable')
            self.assertEqual(connect.call_count, 4)
            self.assertIsNone(self.module._request_progress.callback)

    def test_progress_callback_error_aborts_before_transport_or_id_reservation(self):
        callback = Mock(side_effect=BrokenPipeError())
        self.module._request_progress.callback = callback
        try:
            with patch.object(self.module, '_raw_transport') as transport:
                with self.assertRaises(BrokenPipeError):
                    self.module.call('round', 'set_rgb', [(10 << 24) | 0x112233])
                transport.assert_not_called()
        finally:
            del self.module._request_progress.callback
        callback.assert_called_once_with(1)
        self.ids.assert_not_called()

    def test_successful_rgb_reply_counts_discovery_attempts(self):
        protocol = Mock()
        protocol.send.return_value = ['ok']
        with patch.object(self.module, '_connect', side_effect=[TimeoutError(), protocol]):
            reply, attempts = self.module.call('round', 'set_rgb', [(10 << 24) | 0x112233])
        self.assertEqual((reply, attempts), (['ok'], 2))
        protocol.send.assert_called_once()

    def test_ordinary_set_discovery_retry_matches_progress_with_real_controller(self):
        self.module._overlay = controller = self.module.RoundOverlay()
        controller.initialize(bootstrap=dict(rgb='ABCDEF', bri=40))
        for hub in ('round', 'plug', 'kg'):
            protocol = Mock()
            protocol.send.return_value = ['ok']
            with self.subTest(hub=hub), patch.object(
                    self.module, '_connect', side_effect=[TimeoutError(), protocol]) as connect:
                _, body = self.parsed_request(
                    f'POST /set?hub={hub}&rgb=112233&bri=20 HTTP/1.1\r\nHost: hsb1:8765\r\n'
                    'X-Nightlight: 1\r\nAccept: application/x-ndjson\r\nContent-Length: 0\r\n\r\n'.encode())
            frames = [json.loads(line) for line in body.splitlines()]
            self.assertEqual(frames[:-1], [dict(progress=i, attempts=4) for i in (1, 2)])
            self.assertEqual((frames[-1]['ok'], frames[-1]['reply'], frames[-1]['versuche']),
                             (True, ['ok'], 2))
            self.assertNotIn('deferred', frames[-1])
            self.assertEqual(connect.call_count, 2)
            self.assertEqual(protocol.send.call_count, 2)  # Primary and ordinary echo.
            self.assertIsNone(self.module._request_progress.callback)

    def test_retry_frames_and_final_reply_share_one_guarded_response(self):
        lost,good=Mock(),Mock()
        lost.send.side_effect=TimeoutError()
        good.send.return_value=['ok']
        with patch.object(self.module,'_connect',side_effect=[lost,good]):
            headers,body=self.parsed_request(b'POST /set?hub=round&rgb=5C0701&bri=90 HTTP/1.1\r\nHost: hsb1:8765\r\nX-Nightlight: 1\r\nAccept: application/x-ndjson\r\nContent-Length: 0\r\n\r\n')
        self.assertIn(b'application/x-ndjson',headers)
        frames=[json.loads(line) for line in body.splitlines()]
        self.assertEqual(frames[:-1],[dict(progress=1,attempts=4),dict(progress=2,attempts=4)])
        self.assertEqual(frames[-1]['versuche'],2)
        self.assertTrue(frames[-1]['ok'])
        self.assertEqual(frames[-1]['bri'], 50)
        self.assertEqual(frames[-1]['brightness'], 50)
        self.assertIs(frames[-1]['capped'], True)
        self.assertIsNone(self.module._request_progress.callback)
        self.assertNotIn(b'access-control-',headers.lower())
        self.assertEqual(good.send.call_args_list[0].kwargs['extra_parameters'],{'id':102})

    def test_ha_without_stream_accept_keeps_plain_json_and_header_guards(self):
        good=Mock();good.send.return_value=['ok']
        with patch.object(self.module,'_connect',return_value=good):
            headers,body=self.parsed_request(b'GET /stop?hub=plug HTTP/1.1\r\nHost: 127.0.0.1:8765\r\nX-Nightlight: 1\r\n\r\n')
        self.assertIn(b'application/json',headers)
        self.assertTrue(json.loads(body)['ok'])
        headers,body=self.parsed_request(b'POST /stop?hub=plug HTTP/1.1\r\nHost: hsb1:8765\r\nAccept: application/x-ndjson\r\nContent-Length: 0\r\n\r\n')
        self.assertIn(b'403 Forbidden',headers)
        self.assertNotIn(b'application/x-ndjson',headers)


class ColorRecoveryTest(unittest.TestCase):
    request = ApiTest.request

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.module = load(state_directory=self.tmp.name)
        self.send = patch.object(self.module, "call", return_value=(["ok"], 1)).start()
        patch.object(self.module.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def color_path(self, hub="plug"):
        return Path(self.tmp.name, f"last-color-{hub}.json")

    def result(self, query):
        response = self.request(query, method="POST")
        return json.loads(response._reply.call_args.args[0])

    def test_set_recovers_saved_color_after_black_off_and_process_restart(self):
        self.assertTrue(self.result("/set?hub=plug&rgb=123456&bri=30")["ok"])
        self.assertTrue(self.result("/set?hub=plug&rgb=000000&bri=0")["ok"])
        fresh = load(state_directory=self.tmp.name)
        with patch.object(fresh, "call", return_value=(["ok"], 1)) as send:
            result = fresh.set_light("plug", "000000", 70)
        self.assertEqual(result["rgb"], "123456")
        self.assertEqual(send.call_args_list[0], call("plug", "set_rgb", [(70 << 24) | 0x123456]))
        self.assertEqual(json.loads(self.color_path().read_text()), "123456")

    def test_fallback_uses_each_hubs_saved_nacht_without_replacing_it(self):
        for hub, rgb in (("plug", "ABCDEF"), ("round", "123456")):
            self.module.save_preset(hub, "nacht", rgb, 44)
        before = self.module.PRESET_FILE.read_bytes()
        for hub, rgb in (("plug", "ABCDEF"), ("round", "123456")):
            result = self.result(f"/set?hub={hub}&rgb=000000&bri=65")
            self.assertEqual((result["rgb"], result["brightness"]), (rgb, 50 if hub == "round" else 65))
            self.assertIs(result["capped"], hub == "round")
        self.assertEqual(self.module.PRESET_FILE.read_bytes(), before)

    def test_missing_or_black_nacht_still_cannot_send_black_with_brightness(self):
        self.module.save_preset("plug", "nacht", "000000", 44)
        self.assertEqual(self.module.set_light("plug", "000000", 50)["rgb"], "5C0701")
        self.assertEqual(self.module.set_light("round", "000000", 50)["rgb"], "5C0701")

    def test_apply_updates_recovery_color_and_preserves_ha_response_shape(self):
        result = self.result("/apply?hub=round&preset=p2")
        self.assertEqual(set(result), {"ok", "hub", "cmd", "sent", "brightness", "bri", "capped", "rgb", "reply", "versuche"})
        self.assertEqual(json.loads(self.color_path("round").read_text()), "FF8C28")
        self.assertFalse(self.color_path("plug").exists())
        self.assertEqual(self.module.set_light("round", "000000", 80)["rgb"], "FF8C28")

    def test_readback_keeps_raw_black_and_exposes_per_hub_recovery_color(self):
        self.module.set_light("plug", "ABCDEF", 20)
        self.send.return_value = ([0, 42], 1)
        result = self.module.get_light("plug")
        self.assertEqual((result["raw"], result["rgb"], result["brightness"], result["last_rgb"]),
                         ("0x00000000", "000000", 0, "ABCDEF"))
        self.assertEqual(self.module.get_light("round")["last_rgb"], "5C0701")
        self.assertFalse(self.color_path("round").exists())

    def test_failed_set_never_changes_the_durable_color(self):
        self.module.set_light("plug", "123456", 20)
        before = self.color_path().read_bytes()
        self.send.side_effect = self.module.HubUnavailableError(4)
        self.assertFalse(self.result("/set?hub=plug&rgb=ABCDEF&bri=50")["ok"])
        self.assertEqual(self.color_path().read_bytes(), before)

    def test_atomic_color_file_is_private_and_failed_replace_preserves_previous(self):
        self.module.set_light("plug", "123456", 20)
        self.assertEqual(self.color_path().stat().st_mode & 0o777, 0o600)
        before = self.color_path().read_bytes()
        with patch.object(self.module.os, "replace", side_effect=OSError()):
            self.assertFalse(self.result("/set?hub=plug&rgb=ABCDEF&bri=50")["ok"])
        self.assertEqual(self.color_path().read_bytes(), before)
        self.assertEqual(list(Path(self.tmp.name).glob(".last-color-*")), [])

    def test_corrupt_color_state_fails_without_contacting_hub(self):
        for invalid in ('"000000"', '"GGGGGG"', '{}', 'broken'):
            self.color_path().write_text(invalid)
            self.send.reset_mock()
            self.assertFalse(self.result("/set?hub=plug&rgb=000000&bri=50")["ok"])
            self.send.assert_not_called()
            self.assertEqual(self.color_path().read_text(), invalid)

    def test_independent_hub_writers_preserve_both_colors(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda args: self.module.set_light(*args),
                                    (("plug", "123456", 20), ("round", "ABCDEF", 30))))
        self.assertTrue(all(r["ok"] for r in results))
        self.assertEqual(json.loads(self.color_path().read_text()), "123456")
        self.assertEqual(json.loads(self.color_path("round").read_text()), "ABCDEF")


class BrightnessLimitTest(unittest.TestCase):
    request = ApiTest.request
    seed = Version33Test.seed
    feed = Version33Test.feed

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.module = load(state_directory=self.tmp.name)
        self.now = self.module.datetime.fromisoformat("2026-10-30T12:00:00+01:00").timestamp()
        self.send = patch.object(self.module, "call", return_value=(["ok"], 1)).start()
        patch.object(self.module.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def result(self, path, method="POST"):
        handler = self.request(path, method=method)
        return json.loads(handler._reply.call_args.args[0])

    def assert_effective(self, result, bri, capped):
        self.assertTrue(result["ok"])
        self.assertEqual(result["bri"], bri)
        self.assertIs(result["capped"], capped)

    def configure(self):
        settings = self.seed()
        for cfg in settings.values():
            cfg["usage"] = "desk"
            for rule in cfg["rules"].values():
                rule.update(bri=90, mode="steady")
        self.module._atomic_json(self.module.SETTINGS_FILE, settings)
        return settings

    def test_http_and_cli_set_reply_with_each_hubs_effective_brightness(self):
        for hub, expected, capped in (("round", 50, True), ("plug", 90, False)):
            for method in ("GET", "POST"):
                with self.subTest(hub=hub, method=method):
                    result = self.result(f"/set?hub={hub}&rgb=ABCDEF&bri=90", method)
                    self.assert_effective(result, expected, capped)
                    self.assertEqual(result["brightness"], expected)
            with patch("sys.stdout", new_callable=io.StringIO) as output, patch.object(self.module, "forward_round", side_effect=lambda rgb, bri: self.result(f"/set?hub=round&rgb={rgb}&bri={bri}", "POST")):
                self.assertEqual(self.module.main(["set", hub, "ABCDEF", "90"]), 0)
            self.assert_effective(json.loads(output.getvalue()), expected, capped)
        self.assert_effective(self.result("/set?hub=round&rgb=ABCDEF&bri=50"), 50, False)

    def test_default_saved_and_legacy_presets_clamp_on_apply_without_rewriting(self):
        for hub, expected, capped in (("round", 50, True), ("plug", 90, False)):
            self.assert_effective(self.result(f"/apply?hub={hub}&preset=p3"), min(80, expected), capped)
            saved = self.result(f"/preset?hub={hub}&id=p3&rgb=ABCDEF&bri=90")
            self.assertTrue(saved["ok"])
            self.assertEqual(next(p for p in saved["presets"][hub] if p["id"] == "p3")["bri"], 90)
            before = self.module.PRESET_FILE.read_bytes()
            self.assert_effective(self.result(f"/apply?hub={hub}&preset=p3"), expected, capped)
            self.assertEqual(self.module.PRESET_FILE.read_bytes(), before)
            self.assertTrue(self.result(f"/preset?hub={hub}&name=nacht&rgb=ABCDEF&bri=90")["ok"])
            self.assert_effective(self.result(f"/apply?hub={hub}&preset=nacht"), expected, capped)

    def test_settings_expose_limits_without_changing_other_hub_or_saved_rules(self):
        expected = {"round": 50, "plug": 100, "kg": 100}
        config = self.result("/config", "GET")
        self.assertEqual(config["max_bri"], expected)
        other = config["settings"]["plug"]
        saved = self.result("/settings?hub=round&rule=urgent&rgb=ABCDEF&bri=90&mode=blink&takt=2")
        self.assertEqual(saved["max_bri"], expected)
        self.assertEqual(saved["settings"]["round"]["rules"]["urgent"]["bri"], 90)
        self.assertEqual(saved["settings"]["plug"], other)
        self.assertEqual(load(state_directory=self.tmp.name).get_settings()["max_bri"], expected)
        self.send.assert_not_called()

    def test_engine_clamps_each_live_state_and_blink_or_alternate_phase(self):
        settings = self.configure()
        for hub, maximum in (("round", 50), ("plug", 90)):
            for level in ("unknown", "idle", "open", "regular", "urgent"):
                for mode in ("steady", "blink", "alternate"):
                    if level == "unknown" and mode == "blink":
                        continue  # unknown must stay lit
                    with self.subTest(hub=hub, level=level, mode=mode):
                        cfg = settings[hub]
                        cfg["rules"][level]["mode"] = mode
                        self.module._atomic_json(self.module.SETTINGS_FILE, settings)
                        feed = self.feed(cfg)
                        feed["desks"]["pma"].update(open=0, held=0, oldest_held_at=None)
                        counts = feed["desks"]["ppm"]
                        if level in ("open", "idle"):
                            counts.update(open=2 if level == "open" else 0, held=0, oldest_held_at=None)
                        if level == "urgent":
                            counts["oldest_expiry_at"] = self.now + 60
                        if level == "unknown":
                            feed["updated_at"] = self.now - 300
                        self.module.FEED_FILE.write_text(json.dumps(feed))
                        engine = self.module.SignalEngine()
                        self.send.reset_mock()
                        for phase in range(3):
                            at = phase * (30 if mode == "steady" else 2)
                            self.assertTrue(engine.tick(hub, self.now + at, at))
                            bri = 0 if mode == "blink" and phase % 2 else maximum
                            applied = engine.applied[hub]
                            self.assertEqual(applied["key"].split(":")[0], level)
                            self.assertEqual(applied["bri"], bri)
                            self.assertEqual(applied["rule_bri"], maximum)
                            self.assertIs(applied["capped"], hub == "round" and bri > 0)
                            self.assertTrue(applied["confirmed"])
                            self.assertEqual(self.send.call_args.args[2][0] >> 24, bri)
                            self.assertEqual(self.send.call_args.kwargs, {"attempts": 1})
                        self.assertEqual(self.send.call_count, 3)

    def test_signal_test_and_cached_animation_frames_remain_capped(self):
        self.configure()
        self.module._engine = engine = self.module.SignalEngine()
        for hub, expected, capped in (("round", 50, True), ("plug", 90, False)):
            with patch.object(self.module, "quiet_hours", return_value=False), patch.object(self.module.time, "monotonic", return_value=0):
                result = self.result(f"/signal-test?hub={hub}&rule=regular&rgb=ABCDEF&bri=90&rgb2=FFA020&mode=alternate&takt=2")
            self.assert_effective(result, expected, capped)
            self.assertEqual(result["seconds"], 10)
            for phase in range(2):
                self.assertTrue(engine.tick(hub, self.now + phase * 2, phase * 2))
                status = self.result(f"/signal?hub={hub}", "GET")["applied"]
                self.assertEqual(status["bri"], expected)
                self.assertIs(status["capped"], capped)
                self.assertEqual(self.send.call_args.args[2][0] >> 24, expected)
            self.assertEqual(self.module._signal_tests[hub][2]["bri"], 90)

    def test_desk_override_and_multiple_own_animation_use_hub_cap(self):
        settings = self.configure()
        cfg = settings["round"]
        cfg["desks"][0]["override"] = True
        cfg["desks"][0]["rules"]["regular"].update(bri=81, mode="alternate")
        feed = self.feed(cfg)
        feed["desks"]["pma"].update(open=0, held=0, oldest_held_at=None)
        for multiple in (False, True):
            with self.subTest(multiple=multiple):
                if multiple:
                    feed = self.feed(cfg)
                    cfg["multiple"] = {"mode": "own", "rgb": "ABCDEF"}
                    cfg["rules"]["regular"]["mode"] = "alternate"
                self.module._atomic_json(self.module.SETTINGS_FILE, settings)
                self.module.FEED_FILE.write_text(json.dumps(feed))
                engine = self.module.SignalEngine()
                for phase in range(2):
                    self.assertTrue(engine.tick("round", self.now + phase * 2, phase * 2))
                    self.assertEqual(self.send.call_args.args[2][0] >> 24, 50)
                    self.assertIs(engine.applied["round"]["capped"], True)
                self.assertTrue(all(value["bri"] == 50 for value in engine.desk_applied["round"].values()))

    def test_failed_engine_attempt_reports_capped_unconfirmed_brightness(self):
        self.configure()
        engine = self.module.SignalEngine()
        self.send.side_effect = self.module.HubUnavailableError(1)
        with self.assertRaises(self.module.HubUnavailableError):
            engine.tick("round", self.now, 0)
        self.assertEqual(engine.applied["round"]["bri"], 50)
        self.assertIs(engine.applied["round"]["capped"], True)
        self.assertFalse(engine.applied["round"]["confirmed"])
        self.assertNotIn("round", engine.previous)
        self.assertFalse(engine.tick("round", self.now + 1, 1))
        self.assertEqual(self.send.call_count, 1)

    def test_leaving_desk_clamps_static_finish_and_returns_effective_reply(self):
        self.configure()
        self.module._engine = engine = self.module.SignalEngine()
        for hub, expected, capped in (("round", 50, True), ("plug", 90, False)):
            rule = {"rgb": "ABCDEF", "rgb2": "FFA020", "bri": 90, "mode": "blink", "takt": 2}
            engine.previous[hub] = ("urgent", rule)
            self.send.reset_mock()
            result = self.result(f"/settings?hub={hub}&usage=nightlight")
            self.assert_effective(result, expected, capped)
            self.send.assert_called_once_with(hub, "set_rgb", [(expected << 24) | 0xABCDEF], attempts=1)
            self.assertEqual(engine.applied[hub]["bri"], expected)
            self.assertIs(engine.applied[hub]["capped"], capped)
            self.assertNotIn(hub, engine.previous)
            self.assertFalse(engine.tick(hub, self.now + 2, 2))
            self.assertEqual(engine.finish(hub), {})




class OverlayClock:
    def __init__(self):
        self.mono, self.wall = 0., 1807012800.  # daytime; lease time is independent

    def monotonic(self):
        return self.mono

    def time(self):
        return self.wall

    def advance(self, seconds):
        self.mono += seconds
        self.wall += seconds


class RoundOverlayTest(unittest.TestCase):
    parsed_request = ApiTest.parsed_request

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.module = load(state_directory=self.tmp.name)
        self.clock = OverlayClock()
        self.sent, self.hook, self.failure, self.dropped = [], None, None, False
        self.light = dict(rgb='ABCDEF', bri=40)
        self.raw_transport = self.module._raw_transport
        self.module._raw_transport = self.transport
        self.controller = self.module.RoundOverlay(clock=self.clock)
        self.module._overlay = self.controller
        self.controller.initialize(bootstrap=self.light)
        self.sleep = patch.object(self.module.time, 'sleep', side_effect=self.clock.advance)
        self.sleep.start()
        self.addCleanup(self.sleep.stop)
        self.quiet = patch.object(self.module, 'quiet_hours', return_value=False)
        self.quiet.start()
        self.addCleanup(self.quiet.stop)

    def transport(self, hub, command, params, message_id, before_send):
        if self.hook:
            hook, self.hook = self.hook, None
            hook()
        before_send()
        self.sent.append((self.clock.monotonic(), hub, command, params))
        if self.failure:
            raise self.failure
        if command == 'get_prop':
            return [(self.light['bri'] << 24) | int(self.light['rgb'], 16), 0]
        if command == 'set_rgb' and not self.dropped:
            self.light.update(rgb=f'{params[0] & 0xFFFFFF:06X}', bri=params[0] >> 24)
        self.dropped = False
        return ['ok']

    def grant(self, **changes):
        c = self.controller
        query = dict(hub='round', boot_id=c.boot_id, if_revision=str(c.revision), lease_id='test',
                     pattern='blink', rgb='B00000', bri=25, period_ms=1000, ttl_s=15)
        query.update(changes)
        return c.mutate(query)

    def clear(self):
        c = self.controller
        return c.mutate(dict(boot_id=c.boot_id, if_revision=str(c.revision)), clear=True)

    def at(self, instant):
        self.clock.advance(instant - self.clock.mono)
        self.controller.step()

    def colors(self):
        return [(t, f'{p[0] & 0xFFFFFF:06X}', p[0] >> 24) for t, h, cmd, p in self.sent if cmd == 'set_rgb' and h == 'round']

    def http(self, method, query='hub=round', headers='', path='/overlay'):
        raw = f'{method} {path}?{query} HTTP/1.1\r\nHost: hsb1:8765\r\n{headers}\r\n'.encode()
        head, body = self.parsed_request(raw)
        return head, json.loads(body) if body.startswith(b'{') else body

    def test_exact_cadence_renewal_caps_and_phase_skip(self):
        self.assertEqual(self.grant(bri=100)[0], 200)
        for t in (0, .5, 1, 1.5):
            self.at(t)
        self.assertEqual(self.colors(), [(0., 'B00000', 25), (.5, 'B00000', 0), (1., 'B00000', 25), (1.5, 'B00000', 0)])
        self.at(1.7)
        self.assertEqual(self.grant(bri=100)[0], 200)
        self.controller.step()
        self.assertEqual(len(self.colors()), 4)
        self.at(4.5)  # missed edges never catch up
        self.assertEqual(self.colors()[-1], (4.5, 'B00000', 0))
        self.quiet.stop()
        with patch.object(self.module, 'quiet_hours', return_value=True):
            self.at(5)
        self.assertEqual(self.colors()[-1][2], 5)
        self.assertEqual(self.module.max_brightness('round'), 50)

    def test_ttl_equality_expiry_revision_once_and_wall_jumps(self):
        self.grant(ttl_s=5)
        self.at(0)
        self.clock.wall += 86400 * 10
        self.clock.advance(4.999 - self.clock.mono)
        self.assertTrue(self.controller.snapshot()['overlay']['active'])
        self.at(5)
        self.assertFalse(self.controller.snapshot()['overlay']['active'])
        revision = self.controller.revision
        self.controller.snapshot()
        self.assertEqual(self.controller.revision, revision)
        self.at(5.3)
        self.assertFalse(self.controller.restore_pending)
        self.assertEqual(self.colors()[-2:], [(5., 'ABCDEF', 40), (5.3, 'ABCDEF', 40)])

    def test_normal_parity_real_controller_and_inert_disk(self):
        result = self.module.set_light('round', '123456', 90)
        self.assertEqual(set(result), {'ok', 'hub', 'cmd', 'sent', 'brightness', 'bri', 'capped', 'rgb', 'reply', 'versuche'})
        self.assertEqual(result['bri'], 50)
        self.assertEqual([x[1:] for x in self.colors()], [('123456', 50), ('123456', 50)])
        self.assertFalse(self.controller.checkpoint.exists())

    def test_deferred_set_apply_black_resume_and_latest_off_pair(self):
        self.grant()
        self.at(0)
        count = len(self.sent)
        self.module.save_preset('round', 'p2', '112233', 90)
        result = self.module.apply_preset('round', 'p2')
        self.assertTrue(result['deferred'])
        self.assertEqual((result['versuche'], result['reply'], result['bri']), (0, None, 50))
        result = self.module.set_light('round', '000000', 30)
        self.assertEqual(result['rgb'], '112233')
        self.module.set_light('round', '000000', 0)
        self.assertEqual(len(self.sent), count)
        self.assertFalse(Path(self.tmp.name, 'last-color-round.json').exists())
        self.clear()
        result = self.module.set_light('round', 'FEDCBA', 0)
        self.assertEqual(result['defer_reason'], 'restore_spacing')
        self.at(.499)
        self.assertEqual(len(self.sent), count)
        self.at(.5)
        self.assertTrue(self.controller.restore_pending)
        self.at(.799)
        self.assertTrue(self.controller.restore_pending)
        self.at(.8)
        self.assertFalse(self.controller.restore_pending)
        self.assertEqual(self.colors()[-2:], [(.5, 'FEDCBA', 0), (.8, 'FEDCBA', 0)])
        self.assertFalse(self.controller.read_checkpoint()['recovery_pending'])

    def test_cleanup_repairs_acked_drop_and_new_base_cancels_echo(self):
        self.grant(); self.at(0); self.clear()
        self.dropped = True
        self.at(.5)
        self.assertEqual(self.light['rgb'], 'B00000')
        self.at(.8)
        self.assertEqual(self.light['rgb'], 'ABCDEF')
        self.grant(); self.at(1.3); self.clear(); self.at(1.8)
        self.module.set_light('round', '123456', 12)
        self.controller.step()  # fresh pair for the new base, not stale echo
        self.clock.advance(.3); self.controller.step()
        self.assertEqual(self.colors()[-1][1:], ('123456', 12))
        self.assertFalse(self.controller.restore_pending)

    def test_renewal_new_lease_and_dispatch_spacing(self):
        self.grant(); self.at(0)
        self.clock.advance(.1)
        self.grant(lease_id='new')
        self.controller.step()
        self.assertEqual(len(self.colors()), 1)
        self.at(.5)
        self.assertEqual(self.colors()[-1], (.5, 'B00000', 25))  # Still inside new slot 0.
        self.at(.6)
        self.assertEqual(len(self.colors()), 2)  # Spacing floor is 1.0, inside slot 1.
        self.at(1)
        self.assertEqual(self.colors()[-1], (1., 'B00000', 0))
        self.clear(); self.at(1.5)
        self.grant(lease_id='third'); self.at(1.6)
        self.assertEqual(self.colors()[-1][1], 'ABCDEF')
        self.at(2)
        self.assertEqual(self.colors()[-1][1], 'B00000')

    def test_restore_failure_pair_backoff_from_completion(self):
        self.grant(); self.at(0); self.clear()
        self.failure = TimeoutError()
        self.at(.5)
        self.assertEqual(self.controller.retry_due, 1.5)
        self.failure = None
        self.at(1.499)
        self.assertEqual(len(self.colors()), 2)
        self.at(1.5); self.at(1.8)
        self.assertFalse(self.controller.restore_pending)

    def test_overlay_failure_backoff_expiry_bypasses_it(self):
        self.grant(ttl_s=5)
        self.failure = self.module.DeviceError()
        self.at(0); self.at(1); self.at(3)
        self.assertEqual(self.controller.retry_due, 7)
        self.failure = None
        self.at(5); self.at(5.3)
        self.assertFalse(self.controller.restore_pending)
        self.assertEqual(self.colors()[-1][1], 'ABCDEF')

    def test_grant_during_discovery_and_expiry_before_send(self):
        self.hook = lambda: self.grant()
        progress = Mock()
        self.module._request_progress.callback = progress
        try:
            result = self.module.set_light('round', '112233', 20)
        finally:
            del self.module._request_progress.callback
        # Discovery started before the grant, so attempt 1 was announced even
        # though admission then held it back with zero actual sends.
        progress.assert_called_once_with(1)
        self.assertTrue(result['deferred'])
        self.assertEqual((result['versuche'], result['reply']), (0, None))
        self.assertEqual(self.sent, [])
        self.controller.step()
        self.clear(); self.at(.5); self.at(.8)
        self.grant(ttl_s=5)
        self.hook = lambda: self.clock.advance(5)
        self.at(1.3)
        self.assertNotEqual(self.colors()[-1][1], 'B00000')
        self.assertFalse(self.controller.snapshot()['overlay']['active'])

    def test_grant_during_retry_and_echo(self):
        def fail_then_grant(hub, cmd, params, message_id, before_send):
            before_send()
            self.grant()
            raise TimeoutError()
        with patch.object(self.module, '_raw_transport', side_effect=fail_then_grant):
            result = self.module.set_light('round', '112233', 20)
        self.assertTrue(result['deferred'])
        self.clear(); self.at(.5); self.at(.8)
        def sleep(seconds):
            self.clock.advance(seconds)
            self.grant()
        with patch.object(self.module.time, 'sleep', side_effect=sleep):
            result = self.module.set_light('round', 'ABC123', 15)
        self.assertTrue(result['deferred'])
        self.assertEqual(result['reply'], ['ok'])
        self.assertEqual(result['versuche'], 1)
        self.assertEqual(self.colors()[-1][1], 'ABC123')

    def test_test_fallback_expiry_independent_of_producer_and_page(self):
        self.grant(); self.at(0)
        with self.module.rgb_context(source='signal_test', until=1):
            self.module.set_light('round', 'FFFFFF', 10)
        self.module._page_active['round'] = 1
        self.clear()
        with patch.object(self.module, '_engine_settings', side_effect=ValueError()):
            self.at(1); self.at(1.3)
        self.assertTrue(self.controller.restore_fallback)
        self.assertEqual(self.colors()[-1][1:], ('ABCDEF', 40))
        self.assertNotEqual(self.controller.base['source'], 'signal_test')

    def test_checkpoint_active_changes_only_and_private_mode(self):
        self.grant()
        path = self.controller.checkpoint
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        with patch.object(self.module, '_atomic_json', wraps=self.module._atomic_json) as write:
            self.module.set_light('round', '123456', 20)
            self.module.set_light('round', '123456', 20)
        self.assertEqual(write.call_count, 1)
        self.assertEqual(self.controller.read_checkpoint()['base']['rgb'], '123456')
        self.clear(); self.at(.5)
        self.module.set_light('round', 'FEDCBA', 40)
        self.assertEqual(self.controller.read_checkpoint()['base']['rgb'], 'FEDCBA')

    def test_uncertain_replace_adopts_candidate_but_returns_safe_failure(self):
        self.grant()
        atomic = self.module._atomic_json
        def uncertain(path, value):
            atomic(path, value)
            raise OSError('private exception')
        with patch.object(self.module, '_atomic_json', side_effect=uncertain):
            with self.assertRaises(self.module.BaseStateError) as caught:
                self.module.set_light('round', '123456', 20)
        self.assertTrue(caught.exception.accepted)
        self.assertEqual(self.controller.base['rgb'], '123456')
        self.assertFalse(self.controller.lease)
        self.assertEqual(self.grant()[0], 503)
        self.assertNotIn('private', json.dumps(self.module.error_response(caught.exception)))
        self.at(.5); self.at(.8)
        self.assertEqual(self.light['rgb'], '123456')
        self.assertFalse(self.controller.restore_pending)
        self.assertTrue(self.controller.storage_ok)

    def test_old_record_retained_on_replace_failure_and_corruption_preserved(self):
        self.grant()
        before = self.controller.checkpoint.read_bytes()
        with patch.object(self.module.os, 'replace', side_effect=OSError()):
            with self.assertRaises(self.module.BaseStateError) as caught:
                self.module.set_light('round', '123456', 20)
        self.assertFalse(caught.exception.accepted)
        self.assertEqual(self.controller.base['rgb'], 'ABCDEF')
        self.assertEqual(self.controller.checkpoint.read_bytes(), before)
        self.controller.checkpoint.write_text('{}')
        restarted = self.module.RoundOverlay(clock=self.clock)
        self.module._overlay = restarted
        restarted.initialize()
        restarted.step()
        self.assertEqual(restarted.last_error, 'base_state')
        self.assertEqual(restarted.checkpoint.read_text(), '{}')
        self.assertIsNone(restarted.base)

    def test_startup_pending_pair_and_no_saved_colour_on_clean_start(self):
        self.grant(); self.at(0)
        old_boot = self.controller.boot_id
        restarted = self.module.RoundOverlay(clock=self.clock)
        self.module._overlay = restarted
        self.controller = restarted
        with patch.object(self.module, '_engine_settings', side_effect=ValueError()):
            restarted.initialize()
        self.assertNotEqual(old_boot, restarted.boot_id)
        self.assertIsNone(restarted.lease)
        self.assertEqual(self.grant()[0], 503)
        self.at(.499); self.assertEqual(len(self.colors()), 1)
        self.at(.5); self.at(.8)
        self.assertFalse(restarted.restore_pending)
        count = len(self.colors())
        self.light.update(rgb='112233', bri=20)
        clean = self.module.RoundOverlay(clock=self.clock)
        self.module._overlay = clean
        clean.initialize(); clean.step()
        self.assertEqual(len(self.colors()), count)
        self.assertEqual(clean.base['rgb'], '112233')

    def test_stale_pending_is_inert_and_red_read_is_unknown(self):
        self.grant(); self.at(0)
        self.clock.wall += 7201
        restarted = self.module.RoundOverlay(clock=self.clock)
        self.module._overlay = restarted
        restarted.initialize(); restarted.step()
        self.assertEqual(restarted.base['rgb'], '8FA3B0')
        self.assertFalse(restarted.restore_pending)
        self.assertEqual(len(self.colors()), 1)

    def test_restart_does_not_restore_transient_test(self):
        self.grant()
        with self.module.rgb_context(source='signal_test', until=100):
            self.module.set_light('round', 'FFFFFF', 10)
        generation = self.controller.base['generation']
        restarted = self.module.RoundOverlay(clock=self.clock)
        self.module._overlay = restarted
        with patch.object(self.module, '_engine_settings', side_effect=ValueError()):
            restarted.initialize()
        self.assertEqual(restarted.base['rgb'], 'ABCDEF')
        self.assertGreater(restarted.base['generation'], generation)
        self.assertTrue(restarted.restore_fallback)

    def test_startup_physical_read_cannot_overwrite_normal_writer(self):
        restarted = self.module.RoundOverlay(clock=self.clock)
        self.module._overlay = restarted
        self.hook = lambda: self.module.set_light('round', '112233', 20)
        restarted.initialize()
        self.assertEqual(restarted.base['rgb'], '112233')
        self.assertEqual(restarted.base['source'], 'external')

    def test_cas_clear_expiry_boot_and_no_replay(self):
        revision = self.controller.revision
        self.assertEqual(self.clear()[0], 200)
        self.assertEqual(self.grant(if_revision=str(revision))[0], 409)
        self.assertEqual(self.grant(boot_id='0' * 32)[0], 409)
        self.assertEqual(self.grant()[0], 200)
        used = self.controller.revision - 1
        self.assertEqual(self.grant(if_revision=str(used))[0], 409)
        self.assertEqual(self.clear()[0], 200)
        self.assertEqual(self.grant(if_revision=str(used))[0], 409)

    def test_counter_exhaustion_never_wraps(self):
        self.controller.base['generation'] = self.module.UINT53
        with self.assertRaises(self.module.BaseStateError):
            self.module.set_light('round', '112233', 20)
        self.assertEqual(self.controller.base['generation'], self.module.UINT53)
        self.controller.revision = self.module.UINT53
        self.assertEqual(self.grant()[0], 503)
        self.assertEqual(self.controller.revision, self.module.UINT53)

    def test_strict_http_overlay_json_guards_methods_and_validation(self):
        head, state = self.http('GET')
        self.assertIn(b'200 OK', head)
        self.assertFalse(state['overlay']['active'])
        self.assertEqual(self.sent, [])
        mutation = urlencode(dict(hub='round', boot_id=state['boot_id'], if_revision=0, lease_id='x',
                                  pattern='blink', rgb='b00000', bri=25, period_ms=1000, ttl_s=15))
        head, result = self.http('POST', mutation, 'X-Nightlight: 1\r\nContent-Length: 0\r\nAccept: application/x-ndjson\r\n')
        self.assertIn(b'application/json', head)
        self.assertTrue(result['overlay']['active'])
        for query in ('hub=round&hub=round', 'hub=round&x=1', 'hub=', 'hub=%zz', 'hub=%ff', 'hub=round&', 'hub=plug'):
            with self.subTest(query=query):
                head, result = self.http('GET', query)
                self.assertIn(b'400 Bad Request', head)
                self.assertEqual(result['code'], 'invalid_overlay')
        for headers in ('Content-Length: 1\r\n', 'Content-Length: 0\r\nContent-Length: 0\r\n', 'Transfer-Encoding: chunked\r\n'):
            self.assertIn(b'400 Bad Request', self.http('GET', headers=headers)[0])
        for method in ('HEAD', 'PUT', 'PATCH'):
            head, _ = self.http(method)
            self.assertIn(b'405 Method Not Allowed', head)
            self.assertIn(b'Allow: GET, POST, DELETE', head)
        self.assertIn(b'501 Unsupported method', self.parsed_request(b'HEAD / HTTP/1.1\r\nHost: hsb1:8765\r\n\r\n')[0])
        head, _ = self.http('DELETE', f'hub=round&boot_id={self.controller.boot_id}&if_revision={self.controller.revision}', 'X-Nightlight: 1\r\n')
        self.assertIn(b'200 OK', head)
        self.module._overlay = None
        self.assertIn(b'503 Service Unavailable', self.http('GET')[0])

    def test_api_fault_200_deferred_stream_has_only_final_and_no_ids(self):
        self.grant()
        raw = b'POST /set?hub=round&rgb=112233&bri=20 HTTP/1.1\r\nHost: hsb1:8765\r\nX-Nightlight: 1\r\nAccept: application/x-ndjson\r\nContent-Length: 0\r\n\r\n'
        with patch.object(self.module, '_next_id') as ids:
            _, body = self.parsed_request(raw)
        frames = [json.loads(line) for line in body.splitlines()]
        self.assertEqual(len(frames), 1)
        self.assertTrue(frames[0]['deferred'])
        ids.assert_not_called()
        with patch.object(self.module, '_atomic_json', side_effect=OSError('private')):
            head, body = self.parsed_request(raw.replace(b'112233', b'223344'))
        self.assertIn(b'200 OK', head)
        self.assertEqual(json.loads(body)['code'], 'base_state')
        self.assertIsNone(self.module._request_progress.callback)

    def test_supervisor_dead_wedged_and_stop_disarmed_without_locks(self):
        exits = []
        c = self.controller
        c.exit_action = exits.append
        c.thread = Mock()
        c.thread.is_alive.return_value = True
        self.clock.advance(9.9)
        self.assertTrue(c.supervise_once())
        self.clock.advance(.2)
        with patch.object(c, 'lock', object()):
            self.assertFalse(c.supervise_once())
        self.assertEqual(exits, [1])
        c.stopping.set()
        c.thread.is_alive.return_value = False
        self.assertTrue(c.supervise_once())
        self.assertEqual(exits, [1])

    def test_cli_loopback_forwards_and_never_uses_udp_on_failure(self):
        reply = io.BytesIO(b'{"ok":true,"deferred":true,"brightness":50}')
        with patch.object(self.module, 'urlopen', return_value=reply) as http, patch.object(self.module, '_raw_transport') as udp, patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(self.module.main(['set', 'round', 'ABCDEF', '90']), 0)
        request = http.call_args.args[0]
        self.assertEqual(request.method, 'POST')
        self.assertTrue(request.full_url.startswith('http://127.0.0.1:8765/set?'))
        self.assertEqual(http.call_args.kwargs['timeout'], 20)
        udp.assert_not_called()
        with patch.object(self.module, 'urlopen', side_effect=OSError('private')), patch.object(self.module, '_raw_transport') as udp, patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(self.module.main(['set', 'round', 'ABCDEF', '90']), 1)
        udp.assert_not_called()
        self.assertNotIn('private', output.getvalue())

    def test_real_engine_tick_finish_test_expiry_and_steady_refresh(self):
        engine = self.module.SignalEngine()
        self.module._engine = engine
        self.grant(); self.at(0)
        self.assertTrue(engine.tick('round', self.clock.time(), 0))
        self.assertFalse(engine.applied['round']['confirmed'])
        self.assertTrue(engine.applied['round']['overridden'])
        self.assertEqual(len(self.colors()), 1)
        with patch.object(self.module.time, 'monotonic', side_effect=self.clock.monotonic):
            result = self.module.test_signal('round', dict(rule='unknown'))
        self.assertTrue(result['deferred'])
        self.assertEqual(self.controller.base['source'], 'signal_test')
        self.clock.advance(11)
        self.controller.beat()
        self.assertTrue(engine.tick('round', self.clock.time(), 30))
        self.assertEqual(self.controller.base['source'], 'signal')
        engine.finish('round')
        self.assertEqual(self.controller.base['source'], 'finish')
        self.clear(); self.controller.step(); self.clock.advance(.3); self.controller.step()
        engine = self.module.SignalEngine()
        count = len(self.colors())
        for mono in (0, 30, 60):
            self.assertTrue(engine.tick('round', self.clock.time(), mono))
        self.assertEqual(len(self.colors()), count + 3)
        self.assertTrue(engine.applied['round']['confirmed'])

    def test_settings_finish_cannot_clear_and_non_rgb_routes_still_work(self):
        engine = self.module.SignalEngine()
        self.module._engine = engine
        engine.tick('round', self.clock.time(), 0)
        self.grant(); self.at(.5)
        writes = len(self.colors())
        self.module.save_settings('round', dict(usage='nightlight'))
        self.assertTrue(self.controller.lease)
        self.assertEqual(self.controller.base['source'], 'finish')
        self.module.get_light('round')
        self.module.play_tone('round', 10, 100)
        self.module.stop_sound('round')
        self.assertEqual(len(self.colors()), writes)
        self.module.set_light('plug', '112233', 90)
        self.assertEqual(self.sent[-1][1], 'plug')

    def test_feed_freshness_and_quiet_ticks_update_overridden_base_without_sound_replay(self):
        settings = Version33Test.seed(self)
        self.now = self.clock.wall
        feed = Version33Test.feed(self, settings['round'])
        self.module._atomic_json(self.module.FEED_FILE, feed)
        engine = self.module.SignalEngine()
        self.grant(ttl_s=60)
        engine.tick('round', self.now, 0)
        self.assertEqual(self.controller.base['rgb'], '18C2B0')
        self.assertEqual(self.controller.base['bri'], 20)
        with patch.object(self.module, 'quiet_hours', return_value=True):
            engine.tick('round', self.now + 2, 2)
        self.assertEqual(self.controller.base['bri'], 5)
        engine.tick('round', self.now + 121, 4)
        self.assertEqual(self.controller.base['rgb'], '8FA3B0')
        self.assertEqual(self.sent, [])
        self.assertEqual(self.module._engine_settings('round')['sound_generation'], {'ppm': 1, 'pma': 1})

    def test_startup_pure_desk_resolution_supersedes_checkpoint_without_engine(self):
        self.grant()
        settings = Version33Test.seed(self)
        self.now = self.clock.wall
        self.module._atomic_json(self.module.FEED_FILE, Version33Test.feed(self, settings['round']))
        restarted = self.module.RoundOverlay(clock=self.clock)
        self.module._overlay = restarted
        restarted.initialize()
        self.assertEqual(restarted.base['source'], 'signal')
        self.assertEqual(restarted.base['rgb'], '18C2B0')
        self.assertIsNone(self.module._engine)
        self.assertEqual(self.sent, [])

    def test_checkpoint_exact_schema_rejects_bad_types_and_lit_black(self):
        saved = self.controller.candidate(self.controller.base, self.controller.fallback, True)
        for change in (lambda v: v.update(extra=1), lambda v: v.update(version=True),
                       lambda v: v['base'].update(rgb=123456), lambda v: v['base'].update(source=[]),
                       lambda v: v['base'].update(rgb='000000', bri=5),
                       lambda v: v['base'].update(generation=True), lambda v: v['fallback'].update(source='signal_test')):
            value = json.loads(json.dumps(saved)); change(value)
            self.controller.checkpoint.write_text(json.dumps(value))
            with self.assertRaises(ValueError):
                self.controller.read_checkpoint()

    def test_http_validation_ranges_security_conflicts_and_no_hub_lock(self):
        c = self.controller
        fields = dict(hub='round', boot_id=c.boot_id, if_revision=0, lease_id='x', pattern='blink', rgb='B00000', bri=25, period_ms=1000, ttl_s=15)
        for key, values in dict(bri=['0', '101', '01', '+1', 'true', '1.0', ' 1'], period_ms=['999', '1050', '5001'], ttl_s=['4', '61'], rgb=['000000', 'ABC'], lease_id=['x/' * 40], pattern=['steady'], if_revision=['00', '-1', str(self.module.UINT53+1)]).items():
            for value in values:
                with self.subTest(key=key, value=value):
                    head, reply = self.http('POST', urlencode({**fields, key:value}), 'X-Nightlight: 1\r\n')
                    self.assertIn(b'400 Bad Request', head)
        self.assertIn(b'403 Forbidden', self.http('POST', urlencode(fields))[0])
        self.assertIn(b'403 Forbidden', self.http('POST', urlencode(fields), 'X-Nightlight: 1\r\nX-Nightlight: 1\r\n')[0])
        for header in ('Origin: http://example.invalid\r\n', 'Sec-Fetch-Site: cross-site\r\n'):
            self.assertIn(b'403 Forbidden', self.http('GET', headers=header)[0])
        with patch.dict(self.module._locks, {'round': object()}):
            head, reply = self.http('POST', urlencode(fields), 'X-Nightlight: 1\r\n')
        self.assertIn(b'200 OK', head)
        self.assertIn(b'409 Conflict', self.http('POST', urlencode(fields), 'X-Nightlight: 1\r\n')[0])
        self.assertIn(b'400 Bad Request', self.http('GET', 'hub=round&' + 'x'*2048)[0])
        self.assertEqual(self.sent, [])

    def test_busy_colour_flock_and_hub_retry_keep_heartbeat_fresh(self):
        self.grant()
        path = Path(self.tmp.name, 'last-color-round.json.lock')
        with path.open('a') as handle:
            self.module.fcntl.flock(handle, self.module.fcntl.LOCK_EX | self.module.fcntl.LOCK_NB)
            self.at(0)
        self.assertEqual(self.sent, [])
        self.controller.step()
        self.assertEqual(len(self.colors()), 1)
        self.assertEqual(self.controller.heartbeat, self.clock.monotonic())


    def test_post_rename_directory_fsync_fault_is_accepted_but_not_healthy(self):
        self.grant()
        original = self.module.os.fsync
        count = 0
        def fail_directory(fd):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError()
            return original(fd)
        with patch.object(self.module.os, 'fsync', side_effect=fail_directory):
            with self.assertRaises(self.module.BaseStateError) as caught:
                self.module.set_light('round', '112233', 20)
        self.assertTrue(caught.exception.accepted)
        self.assertEqual(self.controller.base['rgb'], '112233')
        self.assertFalse(self.controller.storage_ok)

    def test_cache_error_and_message_id_failure_keep_cleanup_pending(self):
        self.grant(); self.at(0); self.clear()
        with patch.object(self.module, '_next_id', side_effect=self.module.MessageIdStateError()):
            self.at(.5)
        self.assertEqual(self.controller.last_error, 'msgid_state')
        self.assertTrue(self.controller.restore_pending)
        atomic = self.module._atomic_json
        def fail_cache(path, value):
            if path.name == 'last-color-round.json':
                raise BlockingIOError('private')
            return atomic(path, value)
        with patch.object(self.module, '_atomic_json', side_effect=fail_cache):
            self.at(1.5)
        self.assertEqual(self.controller.last_error, 'base_state')
        self.assertEqual(self.grant()[0], 503)
        self.at(3.5); self.at(3.8)
        self.assertEqual(self.light['rgb'], 'ABCDEF')
        self.assertFalse(self.controller.restore_pending)
        self.assertTrue(self.controller.storage_ok)

    def test_run_uses_grid_with_send_and_nonzero_wake_latency(self):
        for latency, wake_latency in ((.02, 0), (.05, 0), (.2, 0), (.45, 0),
                                      (.02, .00005), (.02, .02), (.02, .45)):
            with self.subTest(latency=latency, wake_latency=wake_latency), tempfile.TemporaryDirectory() as directory:
                n = load(state_directory=directory)
                clock = OverlayClock()
                frames = []
                def transport(hub, command, params, message_id, before_send):
                    before_send()
                    frames.append((clock.mono, params[0] >> 24))
                    clock.advance(latency)
                    return ['ok']
                c = n.RoundOverlay(clock=clock, transport=transport)
                n._overlay = c
                c.initialize(bootstrap=dict(rgb='ABCDEF', bri=40))
                c.mutate(dict(boot_id=c.boot_id, if_revision='0', lease_id='grid',
                              rgb='B00000', bri=25, period_ms=1000, ttl_s=60))
                class Wake:
                    def clear(self): pass
                    def set(self): pass
                    def wait(self, delay):
                        self_outer.assertLessEqual(delay, .1)
                        self_outer.assertGreater(delay, 0)
                        clock.advance(delay + wake_latency)
                        if clock.mono >= 30:
                            c.stopping.set()
                self_outer = self
                c.wake = Wake()
                with patch.object(n, 'quiet_hours', return_value=False):
                    c.run()
                slots = [int(t / .5) for t, _ in frames]
                self.assertEqual(len(slots), len(set(slots)))
                self.assertEqual([b for _, b in frames], [25 if i % 2 == 0 else 0 for i in slots])
                self.assertTrue(all(b[0] - a[0] >= .5 for a, b in zip(frames, frames[1:])))
                self.assertGreaterEqual(len(frames), 30)
                if wake_latency <= .02:
                    alternating = sum(a[1] != b[1] for a, b in zip(frames, frames[1:]))
                    self.assertGreaterEqual(alternating / (len(frames) - 1), .9)
                if wake_latency == 0:
                    self.assertEqual(frames, [(i / 2, 25 if i % 2 == 0 else 0) for i in range(60)])

    def test_late_frame_uses_next_slot_after_spacing_floor(self):
        self.grant()
        self.at(.02)
        self.at(.5)
        self.assertEqual(len(self.colors()), 1)
        self.at(.52)
        self.at(1)
        self.at(1.02)
        self.at(1.52)
        self.assertEqual(self.colors(), [(.02, 'B00000', 25), (.52, 'B00000', 0),
                                        (1.02, 'B00000', 25), (1.52, 'B00000', 0)])
        self.assertTrue(all(b[0] - a[0] >= .5 for a, b in zip(self.colors(), self.colors()[1:])))

    def test_missed_slot_sends_only_current_grid_phase(self):
        self.grant()
        self.at(.02)
        self.at(1.01)  # Slot 1 has ended: skip it, without a catch-up OFF.
        self.at(1.5)
        self.assertEqual(len(self.colors()), 2)
        self.at(1.51)
        self.assertEqual(self.colors(), [(.02, 'B00000', 25), (1.01, 'B00000', 25), (1.51, 'B00000', 0)])

    def test_real_device_exception_backoff_overlay_and_cleanup(self):
        self.module._raw_transport = self.raw_transport
        for message in ('No response from the device', 'Unable to recover failed command',
                        'Checksum error', 'sendto failed'):
            with self.subTest(message=message):
                self.assertEqual(self.grant()[0], 200)
                self.clock.advance(self.controller.overlay_due() - self.clock.mono)
                protocol = Mock()
                def lost_reply(*args, **kwargs):
                    self.clock.advance(.02)
                    raise DeviceException(message)
                protocol.send.side_effect = lost_reply
                with patch.object(self.module, '_connect', return_value=protocol):
                    self.module._dev['round'] = protocol
                    self.controller.step()
                    self.assertTrue(self.controller.live())
                    self.assertEqual(self.controller.last_error, 'hub_unavailable')
                    self.assertAlmostEqual(self.controller.retry_due, self.clock.mono + 1)
                    self.assertNotIn('round', self.module._dev)
                    self.clear()
                    self.clock.advance(.5)
                    self.controller.step()  # cleanup primary also loses a reply
                    self.assertTrue(self.controller.restore_pending)
                    self.assertAlmostEqual(self.controller.retry_due, self.clock.mono + 1)
                    self.assertTrue(self.controller.live())
                    protocol.send.side_effect = None
                    protocol.send.return_value = ['ok']
                    self.clock.advance(1)
                    self.controller.step()
                    self.clock.advance(.3)
                    self.controller.step()
                    self.assertFalse(self.controller.restore_pending)

    def test_real_device_exception_startup_restores_red_without_process_exit(self):
        self.grant(); self.at(0)
        self.assertEqual(self.light['rgb'], 'B00000')
        restarted = self.module.RoundOverlay(clock=self.clock, exit_action=Mock())
        self.module._overlay = restarted
        with patch.object(self.module, '_engine_settings', side_effect=ValueError()):
            restarted.initialize()
        self.assertIsNone(restarted.lease)
        self.assertTrue(restarted.startup_pending)
        self.module._raw_transport = self.raw_transport
        protocol = Mock()
        def send(command, params, **kwargs):
            if protocol.send.call_count == 1:
                raise DeviceException('No response from the device')
            self.light.update(rgb=f'{params[0] & 0xFFFFFF:06X}', bri=params[0] >> 24)
            return ['ok']
        protocol.send.side_effect = send
        with patch.object(self.module, '_connect', return_value=protocol):
            self.clock.advance(.5); restarted.step()
            self.assertTrue(restarted.live())
            self.assertEqual(restarted.retry_due, 1.5)
            self.clock.advance(1); restarted.step()
            self.clock.advance(.3); restarted.step()
        self.assertEqual(self.light, dict(rgb='ABCDEF', bri=40))
        self.assertFalse(restarted.restore_pending)
        self.assertFalse(restarted.startup_pending)
        restarted.exit_action.assert_not_called()

    def test_device_exception_expiry_bypasses_blink_backoff_and_retries_red_cleanup(self):
        self.module._raw_transport = self.raw_transport
        self.grant(ttl_s=5)
        protocol = Mock()
        failed_restore = False
        def send(command, params, **kwargs):
            nonlocal failed_restore
            rgb, bri = f'{params[0] & 0xFFFFFF:06X}', params[0] >> 24
            if rgb != 'B00000' and not failed_restore:
                failed_restore = True
                raise DeviceException('No response from the device')
            self.light.update(rgb=rgb, bri=bri)
            if rgb == 'B00000':
                raise DeviceException('No response from the device')
            return ['ok']
        protocol.send.side_effect = send
        with patch.object(self.module, '_connect', return_value=protocol):
            self.at(0); self.at(1); self.at(3)
            self.assertEqual(self.controller.retry_due, 7)
            self.assertEqual(self.light['rgb'], 'B00000')
            self.at(5)  # expiry does not wait for the blink retry at 7
            self.assertFalse(self.controller.lease)
            self.assertEqual(self.controller.retry_due, 6)
            self.assertTrue(self.controller.live())
            self.at(6); self.at(6.3)
        self.assertEqual(self.light, dict(rgb='ABCDEF', bri=40))
        self.assertFalse(self.controller.restore_pending)

    def test_transient_storage_failure_recovers_and_ordinary_writers_progress(self):
        self.grant(); self.at(0)
        with patch.object(self.module, '_atomic_json', side_effect=OSError()):
            with self.assertRaises(self.module.BaseStateError):
                self.module.set_light('round', '112233', 20)
        self.assertFalse(self.controller.storage_ok)
        self.assertEqual(self.grant()[0], 503)
        self.at(.5)
        result = self.module.set_light('round', '334455', 30)
        self.assertTrue(result['ok'])
        self.assertTrue(self.controller.storage_ok)
        self.assertEqual(self.controller.base['rgb'], '334455')
        self.controller.step(); self.clock.advance(.3); self.controller.step()
        self.assertFalse(self.controller.restore_pending)
        count = len(self.colors())
        self.clock.advance(60); self.controller.step()
        self.assertEqual(len(self.colors()), count)
        self.assertEqual(self.grant()[0], 200)

    def test_persistent_checkpoint_fault_does_not_refuse_ordinary_rgb(self):
        self.grant(); self.at(0)
        atomic = self.module._atomic_json
        def fail_checkpoint(path, value):
            if path == self.controller.checkpoint:
                raise OSError()
            return atomic(path, value)
        with patch.object(self.module, '_atomic_json', side_effect=fail_checkpoint):
            with self.assertRaises(self.module.BaseStateError):
                self.module.set_light('round', '112233', 20)
            self.at(.5)
            self.assertTrue(self.module.set_light('round', '334455', 30)['ok'])
            with self.module.rgb_context(source='signal'):
                self.module.call('round', 'set_rgb', [(20 << 24) | 0x00FF00], attempts=1)
            self.assertEqual(self.light['rgb'], '00FF00')
            self.assertEqual(self.grant()[0], 503)
        self.controller.step(); self.clock.advance(.3); self.controller.step()
        self.assertTrue(self.controller.storage_ok)
        self.assertFalse(self.controller.restore_pending)

    def test_persistent_checkpoint_fault_backs_off_cleanup_pairs_to_60s(self):
        self.grant(); self.at(0); self.clear()
        atomic = self.module._atomic_json
        def fail_checkpoint(path, value):
            if path == self.controller.checkpoint:
                raise OSError()
            return atomic(path, value)
        with patch.object(self.module, '_atomic_json', side_effect=fail_checkpoint):
            self.at(.5); self.at(.8)
            self.assertEqual(len(self.colors()), 3)
            self.assertAlmostEqual(self.controller.retry_due, 60.8)
            for instant in range(1, 61):
                self.at(instant)
            self.assertEqual(len(self.colors()), 3)
            self.at(60.8); self.at(61.1)
            self.assertEqual(len(self.colors()), 5)
            self.assertTrue(self.controller.restore_pending)
            self.assertFalse(self.controller.storage_ok)
            self.assertEqual(self.grant()[0], 503)
        self.at(121.1); self.at(121.4)
        self.assertTrue(self.controller.storage_ok)
        self.assertFalse(self.controller.restore_pending)

    def test_degraded_deferred_writes_require_checkpoint_for_changed_and_identical_base(self):
        self.controller.record((40 << 24) | 0xABCDEF, {})
        self.grant(); self.at(0)
        before = self.controller.read_checkpoint()
        with patch.object(self.module, '_atomic_json', side_effect=OSError()):
            for rgb, bri, accepted in (('112233', 20, False), ('334455', 30, False), ('ABCDEF', 40, True)):
                with self.subTest(rgb=rgb):
                    # The first failure fences the lease. Subsequent requests
                    # are still inside the restore floor with broken storage.
                    head, result = self.http('POST', f'hub=round&rgb={rgb}&bri={bri}',
                                             'X-Nightlight: 1\r\n', path='/set')
                    self.assertIn(b'200 OK', head)
                    self.assertEqual((result['ok'], result['code'], result['accepted']),
                                     (False, 'base_state', accepted))
                    # The identical base may be accepted only because its
                    # exact checkpoint was already present before the fault.
                    self.assertEqual(self.controller.base['rgb'], 'ABCDEF')
            self.assertEqual(self.controller.read_checkpoint(), before)
            self.assertEqual(len(self.colors()), 1)
            self.assertEqual(self.grant()[0], 503)
        self.at(.5); self.at(.8)
        self.assertFalse(self.controller.restore_pending)

    def test_identical_ordinary_write_recovers_storage_without_new_generation(self):
        self.grant()
        with patch.object(self.module, '_atomic_json', side_effect=OSError()):
            with self.assertRaises(self.module.BaseStateError):
                self.module.set_light('round', '112233', 20)
        generation = self.controller.base['generation']
        self.module.set_light('round', 'ABCDEF', 40)
        self.assertEqual(self.controller.base['generation'], generation + 1)  # bootstrap -> external
        self.controller.storage_ok = False
        self.controller.last_error = 'base_state'
        generation = self.controller.base['generation']
        self.assertTrue(self.module.set_light('round', 'ABCDEF', 40)['ok'])
        self.assertEqual(self.controller.base['generation'], generation)
        self.assertTrue(self.controller.storage_ok)
        self.assertIsNone(self.controller.last_error)

    def test_supervisor_does_not_exit_when_stop_wins_liveness_race(self):
        def exit_thread():
            self.controller.stopping.set()
            return False
        self.controller.thread = Mock()
        self.controller.thread.is_alive.side_effect = exit_thread
        with patch.object(self.controller, 'exit_action') as exit_action:
            self.assertTrue(self.controller.supervise_once())
            exit_action.assert_not_called()

    def test_clean_start_readback_above_cap_is_clamped(self):
        self.light = dict(rgb='123456', bri=80)
        c = self.module.RoundOverlay(clock=self.clock)
        self.module._overlay = c
        c.initialize()
        self.assertEqual((c.base['rgb'], c.base['bri']), ('123456', 50))
        self.assertEqual(self.colors(), [])

    def test_normal_base_clears_restore_fallback(self):
        self.controller.restore_fallback = True
        self.module.set_light('round', '112233', 20)
        self.assertFalse(self.controller.snapshot()['restore_fallback'])

    def test_busy_normal_handler_does_not_stale_loop_heartbeat(self):
        self.grant()
        held, release = threading.Event(), threading.Event()
        def hold():
            with self.module._locks['round']:
                held.set()
                release.wait(3)
        worker = threading.Thread(target=hold)
        worker.start()
        self.assertTrue(held.wait(1))
        try:
            self.clock.advance(11)
            self.controller.step()
            self.assertEqual(self.sent, [])
            self.assertEqual(self.controller.heartbeat, self.clock.monotonic())
            self.controller.thread = Mock()
            self.controller.thread.is_alive.return_value = True
            with patch.object(self.controller, 'exit_action') as exit_action:
                self.assertTrue(self.controller.supervise_once())
                exit_action.assert_not_called()
        finally:
            self.controller.thread = None
            release.set()
            worker.join(timeout=1)
        self.assertFalse(worker.is_alive())


class OverlayThreadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.module = load(state_directory=self.tmp.name)
        self.changed = threading.Condition()
        self.sent, self.failures, self.concurrent = [], [], 0
        self.max_concurrent = 0
        self.exited = threading.Event()
        self.before_ack = None
        self.module._raw_transport = self.transport
        self.lifecycle = self.module.start_overlay(bootstrap=dict(rgb='ABCDEF', bri=40), exit_action=self.exit)
        self.addCleanup(self.lifecycle.close)

    def exit(self, status):
        self.failures.append(status)
        self.exited.set()

    def transport(self, hub, command, params, message_id, before_send):
        before_send()
        with self.changed:
            self.concurrent += 1
            self.max_concurrent = max(self.max_concurrent, self.concurrent)
            self.sent.append((time.monotonic(), hub, command, params))
            self.changed.notify_all()
        if self.before_ack:
            self.before_ack(hub)
        with self.changed:
            self.concurrent -= 1
        return ['ok']

    def grant(self, period_ms=1000):
        c = self.lifecycle
        return c.mutate(dict(boot_id=c.boot_id, if_revision=str(c.revision), lease_id='smoke', rgb='B00000', bri=25, period_ms=period_ms, ttl_s=15))

    def wait_count(self, count):
        with self.changed:
            self.assertTrue(self.changed.wait_for(lambda: len(self.sent) >= count, timeout=6))

    def test_production_thread_order_spacing_pair_and_bounded_join(self):
        started = time.monotonic()
        self.assertEqual(self.grant(period_ms=1000)[0], 200)
        self.wait_count(2)
        c = self.lifecycle
        self.assertEqual(c.mutate(dict(boot_id=c.boot_id, if_revision=str(c.revision)), clear=True)[0], 200)
        self.wait_count(4)
        # Observe completion after the final ACK/checkpoint, not just dispatch.
        deadline = time.monotonic() + 2
        while c.snapshot()['restore_pending'] and time.monotonic() < deadline:
            c.wake.set()
            threading.Event().wait(.01)
        self.assertFalse(c.snapshot()['restore_pending'])
        c.close()
        self.assertFalse(c.thread.is_alive())
        self.assertFalse(c.supervisor.is_alive())
        self.assertEqual(self.failures, [])
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(self.max_concurrent, 1)
        colors = [(p[0] & 0xFFFFFF, p[0] >> 24) for _, _, _, p in self.sent]
        self.assertEqual([x[0] for x in colors], [0xB00000, 0xB00000, 0xABCDEF, 0xABCDEF])
        self.assertEqual(colors[1][1], 0)
        for left, right in zip(self.sent[:2], self.sent[1:3]):
            self.assertGreaterEqual(right[0] - left[0], .35)
            self.assertLessEqual(right[0] - left[0], 2)
        self.assertGreaterEqual(self.sent[3][0] - self.sent[2][0], .25)

    def test_production_1000ms_thread_alternates_over_twelve_seconds(self):
        with patch.object(self.module, 'quiet_hours', return_value=False):
            self.assertEqual(self.grant(period_ms=1000)[0], 200)
            self.wait_count(1)
            threading.Event().wait(12)
            self.lifecycle.close()
        self.assertEqual(self.failures, [])
        frames = [(t, params[0] >> 24) for t, _, _, params in self.sent]
        # At least 20 adjacent pairs keep the 90% requirement while tolerating
        # two repeated phases around a single CI scheduling stall.
        self.assertGreaterEqual(len(frames), 21)
        self.assertIn(0, [b for _, b in frames])
        alternating = sum(a[1] != b[1] for a, b in zip(frames, frames[1:]))
        self.assertGreaterEqual(alternating / (len(frames) - 1), .9)
        self.assertTrue(all(b[0] - a[0] >= .5 for a, b in zip(frames, frames[1:])))
        self.assertFalse(self.lifecycle.thread.is_alive())
        self.assertFalse(self.lifecycle.supervisor.is_alive())

    def test_clear_during_admitted_on_late_ack_and_other_hubs(self):
        entered, release = threading.Event(), threading.Event()
        def block(hub):
            if hub == 'round':
                entered.set()
                self.assertTrue(release.wait(4))
        self.before_ack = block
        self.grant()
        self.assertTrue(entered.wait(2))
        try:
            c = self.lifecycle
            self.assertEqual(c.mutate(dict(boot_id=c.boot_id, if_revision=str(c.revision)), clear=True)[0], 200)
            self.module.call('plug', 'set_sound_playing', ['off'], attempts=1)
            self.assertEqual(self.sent[-1][1], 'plug')
            self.assertFalse(c.snapshot()['overlay']['active'])
        finally:
            self.before_ack = None
            release.set()
        self.wait_count(4)
        self.assertEqual(self.sent[0][3][0] & 0xFFFFFF, 0xB00000)
        self.assertEqual(self.sent[2][3][0] & 0xFFFFFF, 0xABCDEF)
        self.assertEqual(self.failures, [])

    def test_unexpected_loop_failure_exits_and_next_start_has_no_lease(self):
        self.grant(); self.wait_count(1)
        with patch.object(self.lifecycle, 'ack', side_effect=RuntimeError('private')), patch('sys.stderr', new_callable=io.StringIO) as log:
            self.lifecycle.wake.set()
            self.assertTrue(self.exited.wait(2))
        self.assertEqual(self.failures, [1])
        self.assertEqual(log.getvalue(), 'aqara-nightlight: overlay step failed\n')
        self.lifecycle.close()
        clock = OverlayClock()
        clock.wall = time.time()
        restarted = self.module.RoundOverlay(clock=clock)
        self.module._overlay = restarted
        with patch.object(self.module, '_engine_settings', side_effect=ValueError()):
            restarted.initialize()
        self.assertIsNone(restarted.lease)
        self.assertTrue(restarted.restore_pending)
        self.assertNotEqual(restarted.boot_id, self.lifecycle.boot_id)
        clock.advance(.5); restarted.step(); clock.advance(.3); restarted.step()
        self.assertFalse(restarted.restore_pending)


if __name__ == '__main__':
    unittest.main()
