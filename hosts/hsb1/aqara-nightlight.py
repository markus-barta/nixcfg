#!/usr/bin/env python3
"""OPS-496: Aqara light/sound API, ported from the verified local prototype.

GET /get?hub=plug, /presets, /config, /signal?hub=round and / for the UI.
Acting endpoints /set, /tone, /stop, /preset, /apply, /settings, /seen and
/signal-test require X-Nightlight: 1 and accept GET or POST.
GET actions are deprecated compatibility for Home Assistant; the UI uses POST.
/desk and /desk-test are adult-view, JSON-body POSTs only. Credentials are
write-only and refused until their counts-only capability can be verified.
KI-18FB is plug; WZ-594F is round; KG-5632 is kg. Default nacht: 5C0701 at 44%.
CLI: set <hub> <RRGGBB> <brightness>, get <hub>, tone <hub> <id> [vol], stop <hub>.
Tone volume defaults to 15% and clamps to 0–40% in both HTTP and CLI use.
The handshake token stays in memory; no library payloads or exceptions are logged.
"""

import base64
import copy
import fcntl
import hashlib
import ipaddress
import json
import logging
import math
import os
import re
import socket
import stat
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse
from urllib.request import Request, urlopen

from miio import DeviceError
from miio.miioprotocol import MiIOProtocol

# A child logger can emit payloads even when the parent's level is raised.
# Sink the whole library subtree as well as suppressing its normal messages.
_miio_log = logging.getLogger("miio")
_miio_log.setLevel(logging.CRITICAL)
_miio_log.addHandler(logging.NullHandler())
_miio_log.propagate = False

# Stable API handles; the page retains the operator-selected hub display labels.
HUBS = {"plug": "192.168.1.106", "round": "192.168.1.108", "kg": "192.168.1.107"}
# Per-hub policy; unspecified hubs retain the full brightness range.
HUB_CONFIG = {"round": {"max_bri": 50}}
TIMEOUT = 1.5
ATTEMPTS = 4
MAX_TONE_VOLUME = 40
IP_FREEBIND = getattr(socket, "IP_FREEBIND", 15)  # Linux; bind before an address is assigned.
ALLOWED_HOSTS = frozenset(
    host + suffix
    for host in ("127.0.0.1", "localhost", "192.168.1.101", "hsb1", "hsb1.lan", "100.64.0.7")
    for suffix in ("", ":8765")
)

def _state_directory():
    """Use systemd's one state root; tests may explicitly inject a Path at import.

    Never return the environment value: after validation the production root
    is the constant below. Test loaders set _TEST_STATE_DIRECTORY on the module
    before executing it; no environment flag enables this in the service.
    """
    root = Path("/var/lib/aqara-nightlight")
    override = globals().get("_TEST_STATE_DIRECTORY")
    configured = str(override) if override is not None else os.environ.get("STATE_DIRECTORY", str(root))
    candidate = Path(configured)
    if (not candidate.is_absolute() or ".." in candidate.parts
            or str(candidate) != configured or "\x00" in configured):
        raise ValueError("Ungültiges Zustandsverzeichnis")
    if override is not None:
        return candidate.resolve()
    if configured != str(root):
        raise ValueError("Ungültiges Zustandsverzeichnis")
    # systemd DynamicUser may symlink this trusted root into /var/lib/private.
    return root.resolve()


STATE_DIRECTORY = _state_directory()
ID_FILE = str(STATE_DIRECTORY / "msgid")
PRESET_FILE = STATE_DIRECTORY / "presets.json"
SETTINGS_FILE = STATE_DIRECTORY / "settings.json"
FEED_FILE = STATE_DIRECTORY / "desk-counts.json"
KEY_DIRECTORY = STATE_DIRECTORY / "desk-keys"
FEED_MAX_AGE = 120
ID_BLOCK = 256
ID_LIMIT = 2147483000
DEFAULT_NIGHTLIGHT = {"rgb": "5C0701", "bri": 44}
ACTING_ENDPOINTS = frozenset(("/set", "/tone", "/stop", "/preset", "/apply",
                              "/settings", "/seen", "/signal-test", "/desk", "/desk-test"))
ALLOWED_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "::1/128", "192.168.1.0/24", "100.64.0.0/10",
))

# Built-in ringtones: get_music_info [0]/[1]/[2] and Xiaomi docs, except
# 14/15 (door_bell_5/6), confirmed playable in the operator's handoff.
TONES = [
    ("Alarm", [(0, "Polizei 1"), (1, "Polizei 2"), (2, "Unfall"), (3, "Countdown"), (4, "Geist"),
               (5, "Scharfschütze"), (6, "Gefecht"), (7, "Fliegeralarm"), (8, "Hundebellen")]),
    ("Türklingel", [(10, "Klingel"), (11, "Klopfen"), (12, "Lustig"), (13, "Wecker-Klingel"),
                    (14, "Klingel 5"), (15, "Klingel 6")]),
    ("Wecker", [(20, "MiMix"), (21, "Enthusiastisch"), (22, "Gitarre klassisch"), (23, "Eiswelt-Klavier"),
                (24, "Freizeit"), (25, "Kindheit"), (26, "Morgenbach"), (27, "Spieluhr"), (28, "Orange"),
                (29, "Denker")]),
]


_dev = {}
_locks = {name: threading.RLock() for name in HUBS}
_idlock = threading.Lock()
_preset_lock = threading.Lock()
_settings_lock = threading.Lock()
_id_blocks = {}
_page_lock = threading.Lock()
_page_active = {name: 0 for name in HUBS}
_tone_timers = {}
_tone_lock = threading.Lock()
_signal_tests = {}
_engine = None
_request_progress = threading.local()
_rgb_context = threading.local()
_overlay = None


@contextmanager
def rgb_context(**metadata):
    previous = getattr(_rgb_context, "value", {})
    _rgb_context.value = metadata
    try:
        yield
    finally:
        _rgb_context.value = previous


class BaseStateError(RuntimeError):
    def __init__(self, accepted=False):
        self.accepted = accepted


class DeferredRGB:
    """Internal acceptance, never a device ACK or a fabricated attempt."""
    def __init__(self, reason, attempts=0):
        self.reason, self.attempts = reason, attempts


class DispatchCancelled(Exception):
    def __init__(self, result):
        self.result = result


class ColorBusyError(RuntimeError):
    pass


class HubUnavailableError(RuntimeError):
    def __init__(self, attempts):
        self.attempts = attempts
        super().__init__(f"Hub antwortet nicht ({attempts} Versuche)")


class PresetStateError(ValueError):
    pass


class MessageIdStateError(RuntimeError):
    pass


def _next_id():
    """Reserve a durable block before use; crashes discard unused IDs.

    The counter is an exclusive high-water mark, shared by CLI and server.
    Never wrap or randomize: exhaustion/corruption fails closed. Cache by PID
    and path so forked processes cannot reuse a parent's reservation.
    """
    key = (os.getpid(), str(ID_FILE))
    with _idlock:
        next_id, end = _id_blocks.get(key, (0, 0))
        if next_id < end:
            _id_blocks[key] = (next_id + 1, end)
            return next_id
        return _reserve_ids(key)


def _reserve_ids(key):
    with open(Path(ID_FILE).with_name("msgid.lock"), "a", encoding="ascii") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            n = int(Path(ID_FILE).read_text(encoding="ascii").strip())
        except FileNotFoundError:
            n = 0
        if not 0 <= n <= ID_LIMIT - ID_BLOCK:
            raise ValueError("Nachrichten-ID erschöpft")
        end = n + ID_BLOCK + 1
        _atomic_json(Path(ID_FILE), end - 1)
        _id_blocks[key] = (n + 2, end)
        return n + 1


def _connect(name):
    protocol = MiIOProtocol(HUBS[name], timeout=TIMEOUT)
    # send_handshake ignores the instance timeout and discover defaults to 5 s.
    # Initialize the same protocol fields from one explicitly bounded discovery.
    handshake = MiIOProtocol.discover(HUBS[name], timeout=TIMEOUT)
    if handshake is None:
        raise TimeoutError()
    protocol._device_id = handshake.header.value.device_id
    protocol._device_ts = handshake.header.value.ts
    protocol._discovered = True
    protocol._last_handshake = datetime.now().astimezone()
    protocol.token = handshake.checksum
    return protocol


def _raw_transport(name, cmd, params, message_id, before_send):
    """The only replaceable device boundary; guard runs after discovery too.

    Resolve existing module seams at call time for standalone and legacy tests.
    Fake transports must call before_send immediately before simulated send.
    """
    if name not in _dev:
        _dev[name] = _connect(name)
    protocol = _dev[name]
    before_send()
    return protocol.send(cmd, params if params is not None else [], retry_count=0,
                         extra_parameters={"id": message_id})


def call(name, cmd, params=None, attempts=ATTEMPTS):
    """Serialize per hub, allocate a fresh ID per attempt and re-handshake on loss."""
    if name not in HUBS:
        raise ValueError("Unbekannter Hub (plug, round oder kg)")
    with _locks[name]:
        controller = _overlay if name == "round" and cmd == "set_rgb" else None
        context = getattr(_rgb_context, "value", {})
        plan = context.get("plan")
        identity = None
        if controller and not plan:
            identity = controller.record(params[0], context)
        started = 0
        admitting = False

        def guard():
            if controller:
                if plan:
                    controller.beat()
                held = controller.admit(plan, identity, params[0], dispatch=False)
                if held:
                    raise DispatchCancelled(DeferredRGB(held, started))

        def before_send():
            nonlocal started, admitting
            admitting = True
            if controller:
                if plan:
                    controller.beat()
                held = controller.admit(plan, identity, params[0], dispatch=True)
                if held:
                    raise DispatchCancelled(DeferredRGB(held, started))
            started += 1
            admitting = False

        for attempt in range(1, attempts + 1):
            try:
                guard()
            except DispatchCancelled as error:
                return error.result
            # Attempt progress includes discovery failures. Socket/callback
            # errors must abort the request, never enter hub retry handling.
            progress = getattr(_request_progress, "callback", None)
            if progress and attempts == ATTEMPTS:
                progress(attempt)
            # Local persistence failures are service faults, never a hub timeout.
            # Reserve before the network attempt; unused IDs are safe gaps.
            try:
                message_id = _next_id()
            except (OSError, ValueError):
                raise MessageIdStateError() from None
            try:
                if controller and plan:
                    controller.beat()
                transport = controller.transport if controller and controller.transport else _raw_transport
                reply = transport(name, cmd, params, message_id, before_send)
            except DispatchCancelled as error:
                return error.result
            except DeviceError:
                # A protocol error is a device verdict, not a lost packet.
                if controller:
                    controller.ack(plan, identity, params[0], False)
                raise
            except Exception as error:
                if admitting:
                    raise  # Controller faults are not transport failures.
                if controller:
                    controller.ack(plan, identity, params[0], False)
                # python-miio wraps reply loss, checksum errors and exhausted
                # recoverable hub errors in DeviceException (not OSError).
                # Fail-fast belongs to controller bookkeeping, not device I/O.
                _dev.pop(name, None)
                if attempt < attempts:
                    time.sleep(0.15 * attempt)
            else:
                if controller:
                    controller.ack(plan, identity, params[0], True)
                # RGB versuche counts admitted sends; other commands retain
                # their existing discovery-inclusive attempt count.
                return reply, started if name == "round" and cmd == "set_rgb" else attempt
    # Never include library exception strings: they can carry packet/token data.
    raise HubUnavailableError(attempts)


def max_brightness(hub):
    if hub not in HUBS:
        raise ValueError("Unbekannter Hub")
    return HUB_CONFIG.get(hub, {}).get("max_bri", 100)


def light_brightness(hub, requested):
    maximum = max_brightness(hub)
    requested = int(requested)
    return {"bri": max(0, min(maximum, requested)), "capped": requested > maximum}


def set_light(name, rgb, bri):
    effective = light_brightness(name, bri)
    bri = effective["bri"]
    rgb = rgb.lstrip("#").upper()
    if re.fullmatch(r"[0-9a-fA-F]{6}", rgb) is None:
        raise ValueError("Farbe muss RRGGBB sein")
    with _color_transaction(name) as path:
        if rgb == "000000" and bri > 0:
            rgb = (_overlay.resume() if name == "round" and _overlay else None) or _resume_color(name, path)
        val = (bri << 24) | int(rgb, 16)
        primary = call(name, "set_rgb", [val])
        deferred = primary if isinstance(primary, DeferredRGB) else None
        reply, attempts = (None, deferred.attempts) if deferred else primary
        # Only an acknowledged non-black command changes the recovery colour.
        # A black/off readback or failed command must never erase it.
        if not deferred and rgb != "000000":
            _atomic_json(path, rgb)
        if not deferred:
            time.sleep(0.3)
            try:
                echo = call(name, "set_rgb", [val], attempts=1)
                if isinstance(echo, DeferredRGB):
                    deferred = echo
            except BaseStateError:
                raise
            except Exception:
                pass
    result = {"ok": True, "hub": name, "cmd": "set_rgb", "sent": f"0x{val:08x}",
            "brightness": bri, **effective, "rgb": rgb.upper(), "reply": reply, "versuche": attempts}
    if deferred:
        snapshot = _overlay.snapshot()
        result.update(accepted=True, confirmed=False, deferred=True, defer_reason=deferred.reason,
                      base_generation=snapshot["base"]["generation"],
                      base=snapshot["base"], overlay=snapshot["overlay"])
    return result


def get_light(name):
    with _color_transaction(name) as path:
        value, attempts = call(name, "get_prop", ["rgb", "illumination"])
        last_rgb = _resume_color(name, path)
    rgb = value[0]
    return {"ok": True, "hub": name, "raw": f"0x{rgb:08x}", "brightness": rgb >> 24,
            "rgb": f"{rgb & 0xFFFFFF:06X}", "last_rgb": last_rgb,
            "illumination": value[1], "versuche": attempts,
            "hinweis": "Rücklesen hinkt oft hinterher"}


def play_tone(name, tid, vol=15, ms=None):
    tid = int(tid)
    vol = max(0, min(MAX_TONE_VOLUME, int(vol)))
    if tid not in {i for _, items in TONES for i, _ in items}:
        raise ValueError("Unbekannter Ton")
    if ms is not None and not 200 <= int(ms) <= 3000:
        raise ValueError("Dauer muss 200–3000 ms sein")
    with _locks[name]:
        reply, attempts = call(name, "play_music_new", [str(tid), vol])
        with _tone_lock:
            previous = _tone_timers.pop(name, None)
            if previous:
                previous.cancel()
            if ms is not None:
                timer = threading.Timer(int(ms) / 1000, _timed_stop, (name,))
                timer.daemon = True
                _tone_timers[name] = timer
                timer.start()
    return {"ok": True, "hub": name, "cmd": "tone", "id": tid, "vol": vol,
            "ms": None if ms is None else int(ms), "reply": reply, "versuche": attempts}


def _timed_stop(name):
    try:
        with _locks[name]:
            with _tone_lock:
                if _tone_timers.get(name) is not threading.current_thread():
                    return
                _tone_timers.pop(name, None)
            call(name, "set_sound_playing", ["off"], attempts=1)
    except Exception:
        print("aqara-nightlight: timed sound stop failed", file=sys.stderr, flush=True)


def stop_sound(name):
    with _tone_lock:
        previous = _tone_timers.pop(name, None)
        if previous:
            previous.cancel()
    reply, attempts = call(name, "set_sound_playing", ["off"])
    return {"ok": True, "hub": name, "cmd": "stop", "reply": reply, "versuche": attempts}


# Only the HTTP server needs the page. CLI commands also work from a standalone
# Nix store script without AQARA_PAGE_FILE or an adjacent HTML file.
PAGE = ""
SCRIPT_HASHES = ""


def _load_page(page_file=None):
    global PAGE, SCRIPT_HASHES
    configured = os.environ.get("AQARA_PAGE_FILE") if page_file is None else None
    page_file = Path(__file__).with_name("aqara-nightlight-page.html") if page_file is None else Path(page_file)
    if configured is not None:
        # Nix passes the immutable store file, never a request-selected path.
        normalized = os.path.normpath(configured)
        if not normalized.startswith("/nix/store/"):
            raise ValueError("Ungültige Seitendatei")
        name = Path(normalized).name
        if (configured != normalized or normalized != "/nix/store/" + name
                or re.fullmatch(r"[0-9a-z]{32}-aqara-nightlight-page\.html", name) is None):
            raise ValueError("Ungültige Seitendatei")
        page_file = Path(normalized)
    page = page_file.read_text(encoding="utf-8")
    marker = "<!--AQARA_INLINE_SCRIPT-->"
    if marker in page:
        # Local source checkout only. Nix embeds this body in its immutable page.
        if configured is not None or page.count(marker) != 1:
            raise ValueError("Ungültige Seitenvorlage")
        source = Path(__file__).with_name("aqara-nightlight-script.cjs").read_text(encoding="utf-8")
        prefix, suffix = "module.exports = function nightlightPage() {", "};\n"
        if not source.startswith(prefix) or not source.endswith(suffix):
            raise ValueError("Ungültiges Seitenskript")
        page = page.replace(marker, "<script>" + source[len(prefix):-len(suffix)] + "</script>")
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script\b[^>]*>", page, re.DOTALL | re.IGNORECASE)
    if len(scripts) != 1:
        raise ValueError("Genau ein Seitenskript erforderlich")
    script_hash = "'sha256-" + base64.b64encode(hashlib.sha256(scripts[0].encode()).digest()).decode() + "'"
    PAGE, SCRIPT_HASHES = page, script_hash


PRESET_IDS = ("nacht", "p2", "p3", "p4", "p5", "p6")
PLACE_DEFAULTS = [
    {"id": "nacht", "name": "Nachtlicht", **DEFAULT_NIGHTLIGHT},
    {"id": "p2", "name": "Warm", "rgb": "FF8C28", "bri": 40},
    {"id": "p3", "name": "Hell", "rgb": "FFF4E0", "bri": 80},
    {"id": "p4", "name": "Rot leise", "rgb": "FF2A00", "bri": 5},
]


def _default_presets():
    return {hub: [dict(p) for p in PLACE_DEFAULTS] for hub in HUBS}


def _valid_light(value):
    return (isinstance(value, dict) and isinstance(value.get("rgb"), str)
            and re.fullmatch(r"[0-9A-F]{6}", value["rgb"]) is not None
            and type(value.get("bri")) is int and 0 <= value["bri"] <= 100)


def _valid_name(value):
    return (isinstance(value, str) and 1 <= len(value.strip()) <= 16
            and all(ord(c) >= 32 and ord(c) != 127 for c in value))


def _atomic_json(path, value):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=Path(path).parent,
                                         prefix="." + Path(path).stem + "-", delete=False) as handle:
            temporary = handle.name
            json.dump(value, handle, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
        directory = os.open(Path(path).parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temporary is not None:
            os.unlink(temporary)


@contextmanager
def _color_transaction(hub, *, nonblocking=False):
    if hub not in HUBS:
        raise ValueError("Unbekannter Hub")
    # Select constant basenames; hub/query text never becomes path data.
    path = STATE_DIRECTORY / {"plug": "last-color-plug.json", "round": "last-color-round.json",
                              "kg": "last-color-kg.json"}[hub]
    # Separate files avoid cross-hub lost updates. flock also serializes CLI
    # and HTTP writers; the RLock keeps the first ACK and echo together.
    lock_path = path.with_name(path.name + ".lock")
    with _locks[hub], open(lock_path, "a", encoding="ascii") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
        except BlockingIOError:
            if nonblocking:
                raise ColorBusyError() from None
            raise
        yield path


def _resume_color(hub, path):
    try:
        rgb = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        with _preset_transaction():
            nacht = next((p for p in _read_presets().get(hub, []) if p["id"] == "nacht"), None)
        rgb = nacht["rgb"] if nacht else DEFAULT_NIGHTLIGHT["rgb"]
        return rgb if rgb != "000000" else DEFAULT_NIGHTLIGHT["rgb"]
    # Invalid durable state fails closed, just like presets/settings.
    if not isinstance(rgb, str) or re.fullmatch(r"[0-9A-F]{6}", rgb) is None or rgb == "000000":
        raise ValueError("Ungültige gespeicherte Farbe")
    return rgb


UINT53 = 2 ** 53 - 1
BASE_SOURCES = frozenset(("external", "signal", "signal_test", "finish", "bootstrap"))


class RoundOverlay:
    """Lease arbiter. Lock order: hub/colour -> state, never the reverse.

    step() is synchronous for deterministic tests. Only its lifecycle owns a
    blink thread; normal writers still run on their original caller threads.
    """
    def __init__(self, *, clock=time, transport=None, exit_action=os._exit):
        self.clock, self.transport, self.exit_action = clock, transport, exit_action
        self.lock = threading.RLock()
        self.wake, self.stopping = threading.Event(), threading.Event()
        self.boot_id, self.revision, self.visual = uuid.uuid4().hex, 0, 0
        self.base = self.fallback = self.lease = self.output = None
        self.transient_until = None
        self.last_rgb = self.last_overlay = -math.inf
        self.restore_pending = self.restore_fallback = self.startup_pending = False
        self.restore_due, self.retry_due = 0, 0
        self.echo = None
        self.frame = None
        self.failures = 0
        self.storage_ok, self.healthy = True, True
        self.last_error = None
        self.heartbeat = self.clock.monotonic()
        self.thread = self.supervisor = None
        self.checkpoint = STATE_DIRECTORY / "base-round.json"

    def beat(self):
        self.heartbeat = self.clock.monotonic()

    def alive(self):
        return self.thread is None or self.thread.is_alive()

    def live(self):
        return (not self.stopping.is_set() and self.healthy and self.alive()
                and self.clock.monotonic() - self.heartbeat <= 10)

    @staticmethod
    def valid_base(base, *, fallback=False):
        keys = {"rgb", "bri", "resume_rgb", "source"} | (set() if fallback else {"generation"})
        return (isinstance(base, dict) and set(base) == keys
                and isinstance(base.get("rgb"), str) and isinstance(base.get("resume_rgb"), str)
                and isinstance(base.get("source"), str)
                and re.fullmatch(r"[0-9A-F]{6}", str(base.get("rgb"))) is not None
                and type(base.get("bri")) is int and 0 <= base["bri"] <= 50
                and (base["rgb"] != "000000" or base["bri"] == 0)
                and re.fullmatch(r"[0-9A-F]{6}", str(base.get("resume_rgb"))) is not None
                and base["resume_rgb"] != "000000" and base.get("source") in BASE_SOURCES
                and (not fallback or base["source"] != "signal_test")
                and (fallback or type(base.get("generation")) is int and 0 <= base["generation"] <= UINT53))

    def read_checkpoint(self):
        with self.checkpoint.open(encoding="utf-8") as handle:
            value = json.load(handle)
        if (not isinstance(value, dict)
                or set(value) != {"version", "written_at", "recovery_pending", "base", "fallback"}
                or type(value["version"]) is not int or value["version"] != 1
                or type(value["written_at"]) is not int or not 0 <= value["written_at"] <= UINT53
                or type(value["recovery_pending"]) is not bool
                or not self.valid_base(value["base"])
                or not self.valid_base(value["fallback"], fallback=True)):
            raise ValueError()
        return value

    def candidate(self, base, fallback, pending):
        return dict(version=1, written_at=int(self.clock.time()), recovery_pending=pending,
                    base=dict(base), fallback=dict(fallback))

    def persist(self, candidate):
        """Re-read uncertain commits, preserving corrupt/ambiguous evidence."""
        try:
            self.read_checkpoint()
        except FileNotFoundError:
            pass
        except (OSError, ValueError, UnicodeError):
            self.storage_ok, self.last_error = False, "base_state"
            self.remove()
            raise BaseStateError() from None
        try:
            _atomic_json(self.checkpoint, candidate)
        except (OSError, ValueError):
            try:
                present = self.read_checkpoint()
            except (OSError, ValueError, UnicodeError):
                present = None
            accepted = present == candidate
            self.storage_ok = False
            self.last_error = "base_state"
            self.remove()
            raise BaseStateError(accepted) from None
        self.storage_ok = True
        if self.last_error == "base_state":
            self.last_error = None

    def increment(self):
        if self.revision == UINT53:
            self.last_error, self.healthy = "overlay_unhealthy", False
            return False
        self.revision += 1
        return True

    def remove(self):
        if self.lease:
            self.lease = None
            if self.visual < UINT53:
                self.visual += 1
            else:
                self.healthy, self.last_error = False, "overlay_unhealthy"
            self.increment()
            self.restore_pending = True
            self.echo = None
            self.restore_due = max(self.clock.monotonic(), self.last_overlay + .5)
            self.retry_due = 0
            self.failures = 0
            self.wake.set()

    def expire(self):
        if self.lease and not self.live():
            self.last_error = self.last_error or "overlay_unhealthy"
        if self.lease and (self.clock.monotonic() >= self.lease["expires"] or not self.live()):
            self.remove()

    def record(self, value, context):
        with self.lock:
            self.expire()
            rgb, bri = f"{value & 0xFFFFFF:06X}", value >> 24
            source = context.get("source", "external")
            resume = rgb if rgb != "000000" else (self.base or {}).get("resume_rgb", "8FA3B0")
            fields = dict(rgb=rgb, bri=bri, resume_rgb=resume, source=source)
            old = self.base
            if old and all(old[key] == fields[key] for key in fields):
                if not self.storage_ok:
                    try:
                        self.persist(self.candidate(old, self.fallback, bool(self.lease or self.restore_pending)))
                    except BaseStateError:
                        if self.admit(None, None, value, dispatch=False):
                            raise
                self.transient_until = context.get("until") if source == "signal_test" else None
                self.restore_fallback = False
                return old["generation"]
            generation = old["generation"] + 1 if old else 1
            base = dict(generation=generation, **fields)
            if not self.valid_base(base):
                self.storage_ok = False
                self.last_error = "base_state"
                self.remove()
                raise BaseStateError()
            fallback = self.fallback if source == "signal_test" else fields
            if fallback is None:
                fallback = dict(rgb="8FA3B0", bri=5, resume_rgb="8FA3B0", source="bootstrap")
            # Also checkpoint ordinary *sent* writes while recovery is pending.
            if self.lease or self.restore_pending or not self.storage_ok:
                degraded = not self.storage_ok
                try:
                    self.persist(self.candidate(base, fallback, bool(self.lease or self.restore_pending)))
                except BaseStateError as error:
                    if error.accepted:
                        self.base, self.fallback = base, dict(fallback)
                        self.restore_fallback = False
                        self.transient_until = context.get("until")
                    if not degraded or self.admit(None, None, value, dispatch=False):
                        raise
                    # Once fenced, storage faults refuse grants only. Ordinary
                    # writers can still update validated RAM and reach the hub;
                    # the pending marker and safe error remain until repaired.
            self.base, self.fallback = base, dict(fallback)
            self.restore_fallback = False
            self.transient_until = context.get("until") if source == "signal_test" else None
            self.wake.set()
            return generation

    def resume(self):
        with self.lock:
            self.expire()
            return self.base["resume_rgb"] if self.base and (self.lease or self.restore_pending) else None

    def phase(self, now):
        return int((now - self.lease["origin"]) / (self.lease["period_ms"] / 2000)) % 2

    def overlay_due(self):
        half = self.lease["period_ms"] / 2000
        origin = self.lease["origin"]
        # A late dispatch may still fit in the following slot after its spacing
        # floor. Rounding the floor up to a grid edge would skip every other
        # phase at the production 500 ms half-period under real wake latency.
        next_slot = (max(0, math.floor((self.last_rgb - origin) / half) + 1)
                     if math.isfinite(self.last_rgb) else 0)
        return max(origin + next_slot * half, self.last_rgb + .5, self.retry_due)

    def effective(self):
        return min(self.lease["bri"], max_brightness("round"), 5 if quiet_hours(self.clock.time()) else 25)

    def admit(self, plan, identity, value, *, dispatch):
        with self.lock:
            self.expire()
            now = self.clock.monotonic()
            if plan:
                if plan["boot"] != self.boot_id or plan["visual"] != self.visual:
                    return "stale"
                if plan["source"] == "overlay":
                    if (not self.lease or not self.live() or plan["phase"] != self.phase(now)
                            or value != (((0 if plan["phase"] else self.effective()) << 24) | int(self.lease["rgb"], 16))
                            or plan["slot"] != int((now - self.lease["origin"]) / (self.lease["period_ms"] / 2000))
                            or now < self.overlay_due()):
                        return "stale"
                elif (self.lease or not self.restore_pending or not self.base
                      or plan["generation"] != self.base["generation"]
                      or now < self.restore_due or now < self.last_overlay + .5):
                    return "stale"
            else:
                if self.lease:
                    return "overlay"
                if self.restore_pending and (now < self.last_overlay + .5 or now < self.restore_due):
                    return "restore_spacing"
            if dispatch:
                self.last_rgb = now
                if plan and plan["source"] == "overlay":
                    self.last_overlay = now
                self.output = dict(source=plan["source"] if plan else "base",
                                   generation=plan["generation"] if plan else identity,
                                   rgb=f"{value & 0xFFFFFF:06X}", bri=value >> 24, confirmed=False)
            return None

    def ack(self, plan, identity, value, confirmed):
        with self.lock:
            generation = plan["generation"] if plan else identity
            source = plan["source"] if plan else "base"
            if self.output and (self.output["source"], self.output["generation"], self.output["rgb"], self.output["bri"]) == (
                    source, generation, f"{value & 0xFFFFFF:06X}", value >> 24):
                self.output["confirmed"] = confirmed

    def snapshot(self):
        with self.lock:
            self.expire()
            now = self.clock.monotonic()
            overlay = {"active": False}
            if self.lease:
                overlay = dict(active=True, owner="call", lease_id=self.lease["lease_id"], pattern="blink",
                               rgb=self.lease["rgb"], requested_bri=self.lease["bri"], effective_bri=self.effective(),
                               period_ms=self.lease["period_ms"], remaining_ms=max(0, math.ceil((self.lease["expires"] - now) * 1000)),
                               phase="off" if self.phase(now) else "on")
            return dict(ok=True, hub="round", boot_id=self.boot_id, revision=self.revision, overlay=overlay,
                        base=copy.deepcopy(self.base), output=copy.deepcopy(self.output),
                        restore_pending=self.restore_pending and not bool(self.lease), restore_fallback=self.restore_fallback,
                        loop=dict(alive=self.alive(), healthy=self.live(), heartbeat_age_ms=max(0, int((now - self.heartbeat) * 1000))),
                        last_error=self.last_error)

    def mutate(self, query, clear=False):
        with self.lock:
            self.expire()
            status, code = 200, None
            if query["boot_id"] != self.boot_id or int(query["if_revision"]) != self.revision:
                status, code = 409, "overlay_conflict"
            elif self.revision == UINT53 or self.visual >= UINT53:
                self.last_error, self.healthy = "overlay_unhealthy", False
                status, code = 503, "overlay_unhealthy"
            elif clear:
                if self.lease:
                    self.remove()
                else:
                    self.increment()
            elif not self.storage_ok or not self.base:
                status, code = 503, "base_state"
            elif not self.live() or self.startup_pending:
                status, code = 503, "overlay_unhealthy"
            else:
                changed = not self.lease or any(self.lease[k] != query[k] for k in ("lease_id", "rgb", "bri", "period_ms"))
                try:
                    self.persist(self.candidate(self.base, self.fallback, True))
                except BaseStateError:
                    status, code = 503, "base_state"
                else:
                    now = self.clock.monotonic()
                    if changed:
                        self.visual += 1
                        self.frame, self.echo, self.failures, self.retry_due = None, None, 0, 0
                    origin = now if changed else self.lease["origin"]
                    self.lease = {k: query[k] for k in ("lease_id", "rgb", "bri", "period_ms")}
                    self.lease.update(origin=origin, expires=now + query["ttl_s"])
                    self.restore_pending = True
                    self.increment()
                    self.wake.set()
            result = self.snapshot()
            if code:
                result.update(ok=False, code=code, error="Rufsignal nicht verfügbar" if status == 503 else "Rufsignal geändert")
            return status, result

    def initialize(self, bootstrap=None):
        """Explicit startup only; perform settings/read I/O outside state/hub locks."""
        try:
            saved = self.read_checkpoint()
        except FileNotFoundError:
            saved = None
        except (OSError, ValueError, UnicodeError):
            self.storage_ok, self.last_error = False, "base_state"
            saved = None
        pending = (saved and saved["recovery_pending"]
                   and 0 <= self.clock.time() - saved["written_at"] <= 7200)
        seed, fallback = None, None
        if pending:
            seed, fallback = saved["base"], saved["fallback"]
            if seed["source"] == "signal_test":
                if seed["generation"] == UINT53:
                    self.storage_ok, self.last_error = False, "base_state"
                    return
                seed = dict(generation=seed["generation"] + 1, **fallback)
                self.restore_fallback = True
            try:
                settings = _engine_settings("round")
                if settings["usage"] == "desk":
                    signal = resolve_signal(settings, read_feed(self.clock.time()), self.clock.time())
                    rule = signal["rule"]
                    if not _valid_rule(rule, signal["key"]):
                        raise ValueError()
                    rgb, bri = rule["rgb"], light_brightness("round", rule["bri"])["bri"]
                    seed = dict(generation=seed["generation"] + 1, rgb=rgb, bri=bri,
                                resume_rgb=rgb if rgb != "000000" else seed["resume_rgb"], source="signal")
                    if not self.valid_base(seed):
                        raise ValueError()
                    fallback = {k: v for k, v in seed.items() if k != "generation"}
                    self.restore_fallback = False
            except Exception:
                # Validated checkpoint immediately wins over a stalled producer.
                seed = dict(seed) if self.valid_base(seed) else dict(saved["base"])
            with self.lock:
                if self.base is None:
                    self.base, self.fallback = dict(seed), dict(fallback)
                self.restore_pending = self.startup_pending = True
                self.restore_due = self.clock.monotonic() + .5
                try:
                    self.persist(self.candidate(self.base, self.fallback, True))
                except BaseStateError:
                    pass
            return
        # Corrupt files are preserved, with neither readback adoption nor paint.
        if not self.storage_ok:
            return
        try:
            resume = _resume_color("round", STATE_DIRECTORY / "last-color-round.json")
        except Exception:
            resume = "8FA3B0"
        try:
            if bootstrap is None:
                response, _ = call("round", "get_prop", ["rgb", "illumination"], attempts=1)
                seed = dict(rgb=f"{response[0] & 0xFFFFFF:06X}", bri=response[0] >> 24)
            else:
                seed = dict(rgb=bootstrap["rgb"], bri=bootstrap["bri"])
            if not _valid_light(seed):
                raise ValueError()
            seed["bri"] = light_brightness("round", seed["bri"])["bri"]
            seed.update(generation=0, source="bootstrap", resume_rgb=resume if seed["rgb"] == "000000" else seed["rgb"])
            if not self.valid_base(seed) or seed["rgb"] == "B00000":
                raise ValueError()
        except Exception:
            seed = dict(generation=0, rgb="8FA3B0", bri=5, resume_rgb=resume, source="bootstrap")
        with self.lock:
            if self.base is None:  # A normal writer may have won during discovery.
                self.base = seed
                self.fallback = {k: v for k, v in seed.items() if k != "generation"}

    def select_fallback(self, now):
        if self.base["source"] != "signal_test" or self.transient_until is not None and now < self.transient_until:
            return
        candidate = dict(generation=self.base["generation"] + 1, **self.fallback)
        if not self.valid_base(candidate):
            self.storage_ok, self.last_error = False, "base_state"
            raise BaseStateError()
        if self.storage_ok:
            try:
                self.persist(self.candidate(candidate, self.fallback, True))
            except BaseStateError:
                # A validated RAM fallback remains available for physical cleanup.
                pass
        self.base, self.transient_until, self.restore_fallback = candidate, None, True

    def step(self):
        self.beat()
        with self.lock:
            self.expire()
            now = self.clock.monotonic()
            if self.lease:
                phase = self.phase(now)
                bri = 0 if phase else self.effective()
                frame = (self.visual, int((now - self.lease["origin"]) / (self.lease["period_ms"] / 2000)), bri)
                if now < self.overlay_due() or frame == self.frame:
                    return
                rgb, generation, source = self.lease["rgb"], self.visual, "overlay"
            elif self.restore_pending and self.base:
                self.select_fallback(now)
                if self.echo and self.echo[0] != self.base["generation"]:
                    self.echo, self.retry_due = None, 0
                if now < max(self.restore_due, self.last_overlay + .5, self.retry_due):
                    return
                if self.echo and now < self.echo[1]:
                    return
                rgb, bri, generation, source = self.base["rgb"], self.base["bri"], self.base["generation"], "base"
                phase, frame = None, None
            else:
                return
            plan = dict(boot=self.boot_id, visual=self.visual, source=source, generation=generation,
                        phase=phase, slot=frame[1] if frame else None)
        self.beat()
        if not _locks["round"].acquire(timeout=.1):
            self.beat()
            return
        try:
            try:
                with _color_transaction("round", nonblocking=True) as path:
                    self.beat()
                    with rgb_context(plan=plan):
                        result = call("round", "set_rgb", [(bri << 24) | int(rgb, 16)], attempts=1)
                    self.beat()
                    if isinstance(result, DeferredRGB):
                        return
                    # Overlay and deferred intents can never pollute this cache.
                    if source == "base" and rgb != "000000":
                        _atomic_json(path, rgb)
            except ColorBusyError:
                return
            except (HubUnavailableError, DeviceError, MessageIdStateError, OSError) as error:
                with self.lock:
                    self.last_error = ("base_state" if isinstance(error, OSError) else
                                       "msgid_state" if isinstance(error, MessageIdStateError) else
                                       "device_error" if isinstance(error, DeviceError) else "hub_unavailable")
                    if self.last_error == "base_state":
                        self.storage_ok = False
                        self.remove()
                    self.failures += 1
                    self.retry_due = self.clock.monotonic() + min(5, 2 ** min(self.failures - 1, 3))
                    self.echo = None
                return
        finally:
            _locks["round"].release()
            self.beat()
        with self.lock:
            self.expire()
            if plan["visual"] != self.visual:
                return
            self.failures, self.retry_due = 0, 0
            if self.storage_ok:
                self.last_error = None
            if source == "overlay":
                self.frame = frame
            elif not self.lease and self.base["generation"] == generation:
                if self.echo is None:
                    self.echo = (generation, self.clock.monotonic() + .3)
                else:
                    try:
                        self.persist(self.candidate(self.base, self.fallback, False))
                    except BaseStateError:
                        self.echo = None
                        self.retry_due = self.clock.monotonic() + 60
                        return
                    self.restore_pending = self.startup_pending = False
                    self.echo = None

    def wait_delay(self):
        with self.lock:
            now = self.clock.monotonic()
            if self.lease:
                due = min(self.lease["expires"], self.overlay_due())
            elif self.restore_pending and self.base:
                due = max(self.restore_due, self.last_overlay + .5, self.retry_due,
                          self.echo[1] if self.echo else 0)
            else:
                return .1
            # Busy locks and stale plans retry on the ordinary bounded poll.
            return min(.1, due - now) if due > now else .1

    def run(self):
        while not self.stopping.is_set():
            self.wake.clear()
            try:
                self.step()
            except Exception:
                print("aqara-nightlight: overlay step failed", file=sys.stderr, flush=True)
                with self.lock:
                    self.healthy, self.last_error = False, "overlay_unhealthy"
                    self.remove()
                return
            self.beat()
            self.wake.wait(self.wait_delay())

    def supervise_once(self):
        # Deliberately no state/hub lock: even a wedged lock must fail fast.
        failed = not self.thread.is_alive() or self.clock.monotonic() - self.heartbeat > 10
        if failed and not self.stopping.is_set():
            self.healthy = False
            self.exit_action(1)
            return False
        return True

    def supervise(self):
        while not self.stopping.wait(.1):
            if not self.supervise_once():
                return

    def start(self):
        self.thread = threading.Thread(target=self.run, name="round-overlay", daemon=True)
        self.supervisor = threading.Thread(target=self.supervise, name="round-overlay-supervisor", daemon=True)
        self.thread.start()
        self.supervisor.start()

    def close(self):
        self.stopping.set()  # Disarm first, before either join.
        self.wake.set()
        if self.supervisor:
            self.supervisor.join(timeout=1)
        if self.thread:
            self.thread.join(timeout=4)


def start_overlay(*, bootstrap=None, clock=time, transport=None, exit_action=os._exit):
    global _overlay
    _overlay = RoundOverlay(clock=clock, transport=transport, exit_action=exit_action)
    _overlay.initialize(bootstrap)
    _overlay.start()
    return _overlay


def _read_presets():
    try:
        with open(PRESET_FILE, encoding="utf-8") as handle:
            presets = json.load(handle)
    except FileNotFoundError:
        return _default_presets()
    except (json.JSONDecodeError, UnicodeError):
        raise PresetStateError("Ungültige Presets") from None
    if not isinstance(presets, dict) or not presets.keys() <= HUBS.keys():
        raise PresetStateError("Ungültige Presets")
    migrated = False
    for hub, values in list(presets.items()):
        if isinstance(values, dict):
            # Legacy files have only nacht. Validate before any migration write;
            # absent nacht remains absent, never silently invent an HA target.
            if not values.keys() <= {"nacht"} or any(
                    not _valid_light(p) or set(p) != {"rgb", "bri"} for p in values.values()):
                raise PresetStateError("Ungültiges Preset")
            presets[hub] = ([{"id": "nacht", "name": "Nachtlicht", **values["nacht"]}]
                            if "nacht" in values else []) + [dict(p) for p in PLACE_DEFAULTS[1:]]
            migrated = True
        values = presets[hub]
        if not isinstance(values, list) or len(values) > 6:
            raise PresetStateError("Ungültige Presets")
        ids = []
        for preset in values:
            if (not _valid_light(preset) or set(preset) != {"id", "name", "rgb", "bri"}
                    or preset["id"] not in PRESET_IDS or not _valid_name(preset["name"])
                    or preset["id"] in ids):
                raise PresetStateError("Ungültiges Preset")
            ids.append(preset["id"])
        values.sort(key=lambda p: PRESET_IDS.index(p["id"]))
    if migrated:
        _atomic_json(PRESET_FILE, presets)
    # Missing KG uses defaults in memory; only an explicit write persists it.
    presets.setdefault("kg", _default_presets()["kg"])
    return presets


@contextmanager
def _preset_transaction():
    with _preset_lock, open(PRESET_FILE.with_name("presets.json.lock"), "a", encoding="ascii") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def get_presets():
    with _preset_transaction():
        return {"ok": True, "presets": _read_presets()}


def save_preset(hub, preset_id=None, rgb=None, bri=None, reset=False, *, name=None,
                new=False, delete=False):
    if hub not in HUBS or sum((bool(reset), bool(new), bool(delete))) > 1:
        raise ValueError("Unbekanntes Preset")
    if name is not None and not _valid_name(name):
        raise ValueError("Name muss 1–16 Zeichen haben")
    if new and preset_id is not None:
        raise ValueError("Neue Plätze erhalten eine feste ID")
    with _preset_transaction():
        presets = _read_presets()
        places = presets.setdefault(hub, [])
        if new:
            if len(places) >= 6:
                return {"ok": False, "error": "Alle sechs Plätze sind belegt"}
            preset_id = next((i for i in PRESET_IDS if i not in {p["id"] for p in places} and i != "nacht"), None)
            if preset_id is None:
                return {"ok": False, "error": "Alle zusätzlichen Plätze sind belegt"}
            place = {"id": preset_id, "name": name.strip() if name else "Neuer Platz", **DEFAULT_NIGHTLIGHT}
        else:
            place = next((p for p in places if p["id"] == preset_id), None)
            if place is None:
                return {"ok": False, "error": "Preset nicht gespeichert"}
        if delete:
            if preset_id == "nacht":
                return {"ok": False, "error": "Nachtlicht kann nicht gelöscht werden"}
            places.remove(place)
        else:
            if reset:
                default = next((p for p in PLACE_DEFAULTS if p["id"] == preset_id), DEFAULT_NIGHTLIGHT)
                place.update(rgb=default["rgb"], bri=default["bri"])
            elif rgb is not None or bri is not None:
                value = {"rgb": rgb.upper() if isinstance(rgb, str) else rgb, "bri": int(bri)}
                if not _valid_light(value):
                    raise ValueError("Ungültige Farbe oder Helligkeit")
                place.update(value)
            elif not new and name is None:
                raise ValueError("Keine Änderung angegeben")
            if name is not None:
                place["name"] = name.strip()
            if new:
                places.append(place)
            places.sort(key=lambda p: PRESET_IDS.index(p["id"]))
        _atomic_json(PRESET_FILE, presets)
    return {"ok": True, "hub": hub, "id": preset_id, "presets": presets}


def apply_preset(hub, name):
    if hub not in HUBS:
        raise ValueError("Unbekannter Hub")
    with _preset_transaction():
        preset = next((p for p in _read_presets().get(hub, []) if p["id"] == name), None)
    if preset is None:
        return {"ok": False, "error": "Preset nicht gespeichert"}
    return set_light(hub, preset["rgb"], preset["bri"])


DESKS = ("ppm", "pma")  # legacy migration identities only
LEVELS = ("urgent", "regular", "open")
LEGACY_RULE_KEYS = tuple(f"{level}:{desk}" for level in LEVELS
                         for desk in (*DESKS, "both")) + ("idle", "unknown")
RULE_KEYS = (*LEVELS, "idle", "unknown")


def _legacy_defaults():
    def hub_settings(hub):
        rules = {}
        for key in LEGACY_RULE_KEYS:
            level, _, desk = key.partition(":")
            rules[key] = {"rgb": {"ppm": "18C2B0", "pma": "FFA020", "both": "9B6BFF"}.get(desk, "8FA3B0"),
                          "bri": {"urgent": 60, "regular": 20, "open": 0, "idle": 0, "unknown": 5}[level],
                          "mode": "blink" if level == "urgent" else "steady", "rgb2": "FFFFFF", "takt": 2}
        return {"usage": "desk" if hub == "round" else "nightlight", "rules": rules,
                "thresholds": {desk: 4 for desk in DESKS}, "auto_sound": False,
                "sound_ms": 1000, "sound_vol": 10, "sound_id": 10,
                "seen": None, "sound_generation": {desk: 0 for desk in DESKS}, "last_sound": 0}
    return {hub: hub_settings(hub) for hub in HUBS}


def _migrate_hub(value):
    """Keep the entire validated matrix as evidence, including unmappable colours.

    Shared urgency behaviour comes from PPM; PMA differences become enabled
    overrides. New desk colours come from Regulär, as approved in v3.3.
    """
    result = copy.deepcopy(value)
    result["version"] = 33
    result["legacy_rules"] = copy.deepcopy(value["rules"])
    result["rules"] = {level: dict(value["rules"][level + ":ppm"]) for level in LEVELS}
    result["rules"].update({k: dict(value["rules"][k]) for k in ("idle", "unknown")})
    multiple_rgb = value["rules"]["regular:both"]["rgb"]
    result["multiple"] = {"mode": "cycle", "rgb": multiple_rgb if multiple_rgb != "000000" else "9B6BFF"}
    result["desks"] = []
    for desk in DESKS:
        rules = {level: dict(value["rules"][level + ":" + desk]) for level in LEVELS}
        own = any(any(rules[level][k] != result["rules"][level][k]
                      for k in ("bri", "mode", "rgb2", "takt")) for level in LEVELS)
        rgb = value["rules"]["regular:" + desk]["rgb"]
        # An old off/black cell is valid history, but cannot become a lit desk colour.
        result["desks"].append({"id": desk, "short": desk.upper(), "name": desk.upper(),
                               "url": "", "rgb": rgb if rgb != "000000" else "8FA3B0",
                               "key_ref": None, "key_set_at": None,
                               "override": own, "rules": rules})
    result["history"] = []
    return result


def default_settings():
    settings = {hub: _migrate_hub(value) for hub, value in _legacy_defaults().items()}
    for value in settings.values():
        value.update(desks=[], thresholds={}, sound_generation={}, legacy_rules=None)
    return settings


class SettingsStateError(ValueError):
    pass


class RuleValidationError(ValueError):
    pass


def _valid_rule(rule, key):
    return (_valid_light(rule) and set(rule) == {"rgb", "bri", "mode", "rgb2", "takt"}
            and rule["mode"] in ("steady", "blink", "alternate")
            and isinstance(rule["rgb2"], str) and re.fullmatch(r"[0-9A-F]{6}", rule["rgb2"]) is not None
            and type(rule["takt"]) is int and 2 <= rule["takt"] <= 5
            and (rule["bri"] == 0 or all(rule[slot] != "000000" for slot in ("rgb", "rgb2")))
            and (key != "unknown" or rule["bri"] >= 1 and rule["mode"] != "blink"))


def _require_settings(condition):
    if not condition:
        raise SettingsStateError()


def _validate_legacy(settings):
    defaults = _legacy_defaults()
    _require_settings(isinstance(settings, dict) and {"plug", "round"} <= set(settings) <= set(HUBS))
    for hub, value in settings.items():
        _require_settings(set(value) == set(defaults[hub]))
        _validate_common(value, DESKS, LEGACY_RULE_KEYS)
        _require_settings(value["seen"] is None or set(value["seen"]) == set(DESKS))


def _validate_common(value, desks, keys):
    _require_settings(value["usage"] in ("nightlight", "desk") and type(value["auto_sound"]) is bool)
    _require_settings(set(value["rules"]) == set(keys))
    _require_settings(all(_valid_rule(r, k) for k, r in value["rules"].items()))
    _require_settings(set(value["thresholds"]) == set(desks))
    _require_settings(all(type(n) is int and 1 <= n <= 48 for n in value["thresholds"].values()))
    _require_settings(value["sound_ms"] is None or type(value["sound_ms"]) is int and 200 <= value["sound_ms"] <= 3000)
    _require_settings(type(value["sound_vol"]) is int and 0 <= value["sound_vol"] <= 15)
    _require_settings(type(value["sound_id"]) is int and value["sound_id"] in {i for _, tones in TONES for i, _ in tones})
    _require_settings(value["seen"] is None or (set(value["seen"]) <= set(desks)
            and all(type(n) is int and n >= 0 for n in value["seen"].values())))
    _require_settings(set(value["sound_generation"]) == set(desks))
    _require_settings(all(type(n) is int and n >= 0 for n in value["sound_generation"].values()))
    _require_settings(type(value["last_sound"]) in (int, float) and 0 <= value["last_sound"] <= 2**53 - 1)


def _valid_url(value, *, missing=False):
    if missing and value == "":
        return True  # legacy/restored desk needs an instance and a new key
    if not isinstance(value, str) or len(value) > 250:
        return False
    try:
        parsed = urlparse(value)
        return (parsed.scheme == "https" and parsed.hostname is not None and parsed.username is None
                and parsed.password is None and parsed.port in (None, 443)
                and parsed.path in ("", "/") and not parsed.query and not parsed.fragment
                and re.fullmatch(r"[A-Za-z0-9.-]+", parsed.hostname) is not None)
    except ValueError:
        return False


def _validate_v33(settings):
    _require_settings(isinstance(settings, dict) and {"plug", "round"} <= set(settings) <= set(HUBS))
    fields = set(default_settings()["round"])
    for value in settings.values():
        _require_settings(isinstance(value, dict) and set(value) == fields and type(value["version"]) is int and value["version"] == 33)
        _require_settings(isinstance(value["desks"], list))
        ids = []
        shorts = []
        for desk in value["desks"]:
            _require_settings(set(desk) == {"id", "short", "name", "url", "rgb", "key_ref", "key_set_at", "override", "rules"})
            _require_settings(isinstance(desk["id"], str) and re.fullmatch(r"(?:ppm|pma|[0-9a-f]{32})", desk["id"]) is not None)
            _require_settings(desk["id"] not in ids and desk["short"] not in shorts)
            ids.append(desk["id"])
            shorts.append(desk["short"])
            _require_settings(isinstance(desk["short"], str) and re.fullmatch(r"[A-Z0-9]{2,4}", desk["short"]) is not None)
            _require_settings(_valid_name(desk["name"]) and _valid_url(desk["url"], missing=desk["key_ref"] is None))
            _require_settings(isinstance(desk["rgb"], str) and re.fullmatch(r"[0-9A-F]{6}", desk["rgb"]) is not None and desk["rgb"] != "000000")
            _require_settings(desk["key_ref"] is None or isinstance(desk["key_ref"], str) and re.fullmatch(r"[0-9a-f]{32}", desk["key_ref"]) is not None)
            _require_settings((desk["key_ref"] is None and desk["key_set_at"] is None)
                              or desk["key_ref"] is not None and type(desk["key_set_at"]) in (int, float) and 0 <= desk["key_set_at"] <= 2**53 - 1)
            _require_settings(type(desk["override"]) is bool and set(desk["rules"]) == set(LEVELS))
            _require_settings(all(_valid_rule(r, k) for k, r in desk["rules"].items()))
        _validate_common(value, ids, RULE_KEYS)
        multiple = value["multiple"]
        _require_settings(set(multiple) == {"mode", "rgb"} and multiple["mode"] in ("cycle", "own"))
        _require_settings(isinstance(multiple["rgb"], str) and re.fullmatch(r"[0-9A-F]{6}", multiple["rgb"]) is not None and multiple["rgb"] != "000000")
        legacy = value["legacy_rules"]
        _require_settings(legacy is None or set(legacy) == set(LEGACY_RULE_KEYS) and all(_valid_rule(r, k) for k, r in legacy.items()))
        _require_settings(isinstance(value["history"], list) and len(value["history"]) <= 100)
        for event in value["history"]:
            _require_settings(set(event) == {"action", "short", "at"} and event["action"] in ("add", "save", "replace", "remove"))
            _require_settings(isinstance(event["short"], str) and re.fullmatch(r"[A-Z0-9]{2,4}", event["short"]) is not None)
            _require_settings(type(event["at"]) in (int, float) and 0 <= event["at"] <= 2**53 - 1)


def _read_settings(*, fill_kg=True):
    try:
        settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {hub: cfg for hub, cfg in default_settings().items() if fill_kg or hub != "kg"}
    except (UnicodeError, ValueError):
        raise SettingsStateError() from None
    try:
        migrated = isinstance(settings, dict) and all(isinstance(v, dict) and "version" not in v for v in settings.values())
        if migrated:
            _validate_legacy(settings)  # every hub before any write
            settings = {hub: _migrate_hub(value) for hub, value in settings.items()}
        _validate_v33(settings)
    except (KeyError, TypeError, AttributeError):
        raise SettingsStateError() from None
    if migrated:
        _atomic_json(SETTINGS_FILE, settings)
    # Two-hub v3.3 state stays untouched on reads, including desk/key metadata.
    if fill_kg:
        settings.setdefault("kg", default_settings()["kg"])
    return settings


@contextmanager
def _settings_transaction():
    with _settings_lock, open(SETTINGS_FILE.with_name("settings.json.lock"), "a", encoding="ascii") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def get_settings():
    with _settings_transaction():
        return {"ok": True, "settings": _public_settings(_read_settings()),
                "max_bri": {hub: max_brightness(hub) for hub in HUBS}}


def _public_settings(settings):
    result = copy.deepcopy(settings)
    for cfg in result.values():
        for desk in cfg["desks"]:
            ref = desk.pop("key_ref")
            desk["key_set"] = ref is not None and _key_exists(ref)
    return result


def _engine_settings(hub):
    with _settings_transaction():
        return _read_settings()[hub]


def save_settings(hub, query):
    if hub not in HUBS:
        raise ValueError("Unbekannter Hub")
    light_result = {}
    with _settings_transaction():
        settings = _read_settings()
        value = settings[hub]
        if "usage" in query:
            if query["usage"] not in ("nightlight", "desk"):
                raise ValueError("Ungültige Verwendung")
            if value["usage"] == "desk" and query["usage"] == "nightlight" and _engine is not None:
                light_result = _engine.finish(hub)
            value["usage"] = query["usage"]
        if "rule" in query:
            key = query["rule"]
            if key not in RULE_KEYS:
                raise ValueError("Unbekannte Regel")
            own = next((d for d in value["desks"] if d["id"] == query.get("desk")), None)
            if "desk" in query and (own is None or key not in LEVELS):
                raise ValueError("Ungültige Desk-Regel")
            rules = own["rules"] if own is not None and key in LEVELS else value["rules"]
            rule = {"rgb": query.get("rgb", rules[key]["rgb"]).upper(), "bri": int(query["bri"]),
                    "mode": query["mode"], "rgb2": query.get("rgb2", "FFFFFF").upper(),
                    "takt": int(query["takt"])}
            if not _valid_rule(rule, key):
                raise RuleValidationError()
            rules[key] = rule
        for desk in value["desks"]:
            if "threshold_" + desk["id"] in query:
                n = int(query["threshold_" + desk["id"]])
                if not 1 <= n <= 48:
                    raise ValueError("Schwelle muss 1–48 h sein")
                value["thresholds"][desk["id"]] = n
        if "multiple_mode" in query:
            if query["multiple_mode"] not in ("cycle", "own"):
                raise ValueError("Ungültige Mehrere-Regel")
            value["multiple"]["mode"] = query["multiple_mode"]
        if "multiple_rgb" in query:
            rgb = query["multiple_rgb"].upper()
            if re.fullmatch(r"[0-9A-F]{6}", rgb) is None or rgb == "000000":
                raise RuleValidationError()
            value["multiple"]["rgb"] = rgb
        if "auto_sound" in query:
            if query["auto_sound"] not in ("0", "1"):
                raise ValueError("Ungültiger Schalter")
            value["auto_sound"] = query["auto_sound"] == "1"
        for field, low, high in (("sound_ms", 200, 3000), ("sound_vol", 0, 15)):
            if field in query:
                n = None if field == "sound_ms" and query[field] == "" else int(query[field])
                if n is not None and not low <= n <= high:
                    raise ValueError("Ungültiger Tonwert")
                value[field] = n
        _validate_v33(settings)
        _atomic_json(SETTINGS_FILE, settings)
    return {"ok": True, "settings": _public_settings(settings),
            "max_bri": {hub: max_brightness(hub) for hub in HUBS}, **light_result}


class DeskKeyError(ValueError):
    pass


def check_desk_key(instance, key):
    """Counts-only capability verifier boundary, deliberately fail closed.

    OPS-502 owns the authenticated upstream protocol. A successful GET returning
    counts is NOT proof that a credential cannot read titles or write. Until a
    reviewed capability verifier exists, neither tests nor saves accept a key.
    Offline tests replace this boundary with obvious fake credentials/verdicts.
    No request-supplied scope flag or successful connection can bypass it.
    """
    raise DeskKeyError()


def _key_directory():
    KEY_DIRECTORY.mkdir(mode=0o700, exist_ok=True)
    info = KEY_DIRECTORY.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise DeskKeyError()
    os.chmod(KEY_DIRECTORY, 0o700)


def _key_exists(ref):
    if not isinstance(ref, str) or re.fullmatch(r"[0-9a-f]{32}", ref) is None:
        return False
    try:
        directory = KEY_DIRECTORY.lstat()
        info = (KEY_DIRECTORY / ref).lstat()
        return (stat.S_ISDIR(directory.st_mode) and stat.S_IMODE(directory.st_mode) == 0o700
                and directory.st_uid == os.getuid() and stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1 and info.st_size <= 1024 and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600)
    except OSError:
        return False


def _read_key(ref):
    if not _key_exists(ref):
        raise DeskKeyError()
    fd = os.open(KEY_DIRECTORY / ref, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, encoding="utf-8") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600):
            raise DeskKeyError()
        raw = handle.read(1025)
        if len(raw) > 1024:
            raise DeskKeyError()
        value = json.loads(raw)
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{16,512}", value):
        raise DeskKeyError()
    return value


def desk_action(hub, query, *, test=False):
    """Secret-bearing input is POST body only; no credential in the return value.

    Immutable random key generations + atomic settings pointer are the commit
    protocol. A failed settings replace retains the old key and removes only
    this operation's new file. A crash can leave an unreferenced private file.
    """
    if hub not in HUBS or not isinstance(query, dict):
        raise DeskKeyError()
    allowed = {"hub", "id", "short", "name", "url", "rgb", "key", "override", "confirm", "action"}
    if not set(query) <= allowed or any(not isinstance(v, str) for v in query.values()):
        raise DeskKeyError()
    with _settings_transaction():
        settings = _read_settings()
        cfg = settings[hub]
        current = next((d for d in cfg["desks"] if d["id"] == query.get("id")), None)
        if query.get("id") and current is None:
            raise DeskKeyError()
        old_ref = current["key_ref"] if current else None
        action = query.get("action", "save")
        if action not in ("save", "remove"):
            raise DeskKeyError()
        if action == "remove":
            if test or current is None or query.get("confirm") != "remove":
                raise DeskKeyError()
            if old_ref:
                _key_directory()  # never unlink through a corrupt directory symlink
            cfg["desks"].remove(current)
            for field in ("thresholds", "sound_generation"):
                cfg[field].pop(current["id"], None)
            cfg["seen"] = None
            short = current["short"]
        else:
            desk = copy.deepcopy(current) if current else {
                "id": uuid.uuid4().hex, "key_ref": None, "key_set_at": None, "override": False,
                "rules": {level: dict(cfg["rules"][level]) for level in LEVELS}}
            for field in ("short", "name", "url", "rgb"):
                if field in query:
                    desk[field] = query[field].strip()
            if "override" in query:
                if query["override"] not in ("0", "1"):
                    raise DeskKeyError()
                desk["override"] = query["override"] == "1"
            replacing = current is not None and bool(query.get("key"))
            if replacing and not test and query.get("confirm") != "replace":
                raise DeskKeyError()
            if not _valid_url(desk.get("url")):
                raise DeskKeyError()
            if (not isinstance(desk.get("short"), str) or re.fullmatch(r"[A-Z0-9]{2,4}", desk["short"]) is None
                    or not _valid_name(desk.get("name")) or not isinstance(desk.get("rgb"), str)
                    or re.fullmatch(r"[0-9A-F]{6}", desk["rgb"]) is None or desk["rgb"] == "000000"):
                raise DeskKeyError()
            if current is not None and desk["url"] != current["url"] and not query.get("key"):
                raise DeskKeyError()  # never forward an existing key to a changed host
            key = query.get("key") or _read_key(old_ref)
            if not re.fullmatch(r"[A-Za-z0-9_.-]{16,512}", key):
                raise DeskKeyError()
            if any(key in desk.get(field, "") for field in ("name", "short", "url", "rgb")):
                raise DeskKeyError()
            # Exactly True from the trusted verifier; truthy strings/dicts fail.
            try:
                checked = check_desk_key(desk["url"], key) is True
            except Exception:
                checked = False
            if not checked:
                raise DeskKeyError()
            if test:
                return {"ok": True, "counts_only": True}
            short = desk.get("short")
            if current is not None:
                cfg["desks"].remove(current)
            cfg["desks"].append(desk)
            if current is not None:
                # Preserve the user's order when editing or replacing a desk.
                order = [d["id"] for d in _read_settings()[hub]["desks"]]
                cfg["desks"].sort(key=lambda d: order.index(d["id"]))
            else:
                cfg["thresholds"][desk["id"]] = 4
                cfg["sound_generation"][desk["id"]] = 0
            new_ref = uuid.uuid4().hex if query.get("key") else old_ref
            desk.update(key_ref=new_ref, key_set_at=time.time() if query.get("key") else desk["key_set_at"])
            action = "replace" if replacing else "save" if current else "add"
        cfg["history"] = (cfg["history"] + [{"action": action, "short": short, "at": time.time()}])[-100:]
        _validate_v33(settings)
        temporary_ref = None
        try:
            if action != "remove" and new_ref != old_ref:
                _key_directory()
                temporary_ref = new_ref
                _atomic_json(KEY_DIRECTORY / new_ref, key)
            _atomic_json(SETTINGS_FILE, settings)
        except Exception:
            if temporary_ref:
                # A directory fsync can fail AFTER the pointer rename. Never
                # delete a generation which may already be committed. On an
                # unreadable pointer, retaining a private orphan is safer too.
                try:
                    referenced = any(d["key_ref"] == temporary_ref
                                     for value in _read_settings().values() for d in value["desks"])
                except Exception:
                    referenced = True
                if not referenced and (KEY_DIRECTORY / temporary_ref).is_file():
                    (KEY_DIRECTORY / temporary_ref).unlink()
            error = DeskKeyError()
            # A write/sync failure can have an uncertain commit outcome. Keep
            # the revocation reminder even on the safe error response.
            error.revoke = action in ("replace", "remove")
            raise error from None
        # Settings is committed; failed cleanup must not make a save ambiguous.
        if old_ref and (action == "remove" or old_ref != new_ref):
            try:
                (KEY_DIRECTORY / old_ref).unlink(missing_ok=True)
            except OSError:
                print("aqara-nightlight: old desk key cleanup required", file=sys.stderr, flush=True)
        print("aqara-nightlight: desk " + action, file=sys.stderr, flush=True)
        return {"ok": True, "settings": _public_settings(settings),
                "max_bri": {hub: max_brightness(hub) for hub in HUBS},
                "revoke": action in ("replace", "remove")}


def quiet_hours(now=None):
    local = datetime.fromtimestamp(time.time() if now is None else now, ZoneInfo("Europe/Vienna"))
    minute = local.hour * 60 + local.minute
    return minute >= 20 * 60 or minute < 7 * 60 + 30


def read_feed(now=None):
    """Strict counts-only, local INPUT. No network, credentials, titles or IDs."""
    now = time.time() if now is None else now
    try:
        with open(FEED_FILE, "rb") as handle:
            raw = handle.read(1048577)
        if len(raw) > 1048576:
            raise ValueError()
        feed = json.loads(raw.decode("utf-8"))
        if set(feed) != {"version", "updated_at", "desks"} or type(feed["version"]) is not int or feed["version"] != 1:
            raise ValueError()
        if type(feed["updated_at"]) not in (int, float) or not 0 <= now - feed["updated_at"] <= FEED_MAX_AGE:
            raise ValueError()
        if not isinstance(feed["desks"], dict) or not feed["desks"] or any(
                re.fullmatch(r"(?:ppm|pma|[0-9a-f]{32})", d) is None for d in feed["desks"]):
            raise ValueError()
        for desk in feed["desks"].values():
            if set(desk) != {"open", "held", "oldest_held_at", "oldest_expiry_at", "generation"}:
                raise ValueError()
            if any(type(desk[k]) is not int or not 0 <= desk[k] <= 2**53 - 1 for k in ("open", "held", "generation")):
                raise ValueError()
            if desk["held"] > desk["open"]:
                raise ValueError()
            for field in ("oldest_held_at", "oldest_expiry_at"):
                stamp = desk[field]
                if stamp is not None and (type(stamp) not in (int, float) or not 0 <= stamp <= 2**53 - 1):
                    raise ValueError()
            if desk["held"] and (desk["oldest_held_at"] is None or desk["oldest_held_at"] > now):
                raise ValueError()
        return feed
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, AttributeError):
        return None


def _generation(feed, desks=None):
    return {d: feed["desks"].get(d, {}).get("generation", 0) for d in (feed["desks"] if desks is None else desks)}


def resolve_signal(settings, feed, now):
    configured = {d["id"]: d for d in settings["desks"]}
    active = []
    if not configured or feed is None or not configured.keys() <= feed["desks"].keys():
        key = "unknown"
    elif settings["seen"] == _generation(feed, configured):
        key = "idle"
    else:
        levels = {}
        for desk, counts in feed["desks"].items():
            if desk not in configured:
                continue
            urgent = counts["held"] and (
                now - counts["oldest_held_at"] >= settings["thresholds"][desk] * 3600
                or counts["oldest_expiry_at"] is not None and counts["oldest_expiry_at"] <= now + 3600)
            levels[desk] = "urgent" if urgent else "regular" if counts["held"] else "open" if counts["open"] else "idle"
        level = next((level for level in ("urgent", "regular", "open") if level in levels.values()), "idle")
        active = [desk for desk in configured if levels.get(desk) == level] if level != "idle" else []
        key = level if level == "idle" else level + ":" + ("both" if len(active) > 1 else active[0])
    level = key.split(":")[0]
    source = (configured[active[0]]["rules"] if len(active) == 1 and configured[active[0]]["override"]
              else settings["rules"])
    rule = dict(source[level])
    colors = []
    if active:
        colors = [configured[d]["rgb"] for d in active]
        rule["rgb"] = colors[0]
        if len(active) > 1 and settings["multiple"]["mode"] == "own":
            rule["rgb"] = settings["multiple"]["rgb"]
            colors = []
        elif len(active) == 1:
            colors = []
    quiet = quiet_hours(now)
    if quiet:
        rule.update(mode="steady", bri=5 if rule["bri"] else 0)
        colors = []
    return {"key": key, "rule": rule, "quiet": quiet, "desks": active, "colors": colors}


def signal_status(hub):
    if hub not in HUBS:
        raise ValueError("Unbekannter Hub")
    settings = _engine_settings(hub)
    now = time.time()
    feed = read_feed(now)
    result = resolve_signal(settings, feed, now)
    return {"ok": True, **result, "feed": feed, "settings": _public_settings({hub: settings})[hub],
            "applied": None if _engine is None else _engine.applied.get(hub),
            "desk_applied": {} if _engine is None else _engine.desk_applied.get(hub, {})}


def mark_seen(hub):
    if hub not in HUBS:
        raise ValueError("Unbekannter Hub")
    feed = read_feed()
    if feed is None:
        return {"ok": False, "error": "Keine aktuellen Desk-Daten"}
    with _settings_transaction():
        settings = _read_settings()
        ids = [d["id"] for d in settings[hub]["desks"]]
        if not ids or not set(ids) <= feed["desks"].keys():
            return {"ok": False, "error": "Keine aktuellen Desk-Daten"}
        settings[hub]["seen"] = _generation(feed, ids)
        _atomic_json(SETTINGS_FILE, settings)
    return signal_status(hub)


def test_signal(hub, query):
    if hub not in HUBS:
        raise ValueError("Unbekannter Hub")
    key = query["rule"]
    settings = _engine_settings(hub)
    if key not in RULE_KEYS or settings["usage"] != "desk":
        raise ValueError("Ungültige Signalprobe")
    rule = dict(settings["rules"][key])
    if key in LEVELS and settings["desks"]:
        desk = next((d for d in settings["desks"] if d["id"] == query.get("desk")), settings["desks"][0])
        if query.get("desk") and desk["override"]:
            rule = dict(desk["rules"][key])
        rule["rgb"] = desk["rgb"]
    if "rgb" in query:
        rule = {"rgb": query["rgb"].upper(), "bri": int(query["bri"]), "mode": query["mode"],
                "rgb2": query["rgb2"].upper(), "takt": int(query["takt"])}
    if not _valid_rule(rule, key):
        raise RuleValidationError()
    if key in LEVELS:
        rule["rgb"] = desk["rgb"] if settings["desks"] else "8FA3B0"
    if not _valid_rule(rule, key):
        raise RuleValidationError()
    if quiet_hours():
        rule.update(mode="steady", bri=5 if rule["bri"] else 0)
    provisional = time.monotonic() + 10
    with rgb_context(source="signal_test", until=provisional):
        result = set_light(hub, rule["rgb"], rule["bri"])
    with _page_lock:
        _signal_tests[hub] = (time.monotonic() + 10, key, rule)
        deadline = _signal_tests[hub][0]
    if hub == "round" and _overlay:
        with _overlay.lock:
            if _overlay.base and _overlay.base["source"] == "signal_test" and _overlay.transient_until == provisional:
                _overlay.transient_until = deadline
    return {**result, "seconds": 10}


@contextmanager
def page_command(hub):
    """Pause the engine from request arrival through the complete HTTP reply."""
    if hub not in HUBS:
        yield
        return
    with _page_lock:
        _page_active[hub] += 1
    try:
        # Wait only for a single engine attempt (discovery + packet <= 3 s).
        if not _locks[hub].acquire(timeout=3.2):
            raise HubBusyError()
        try:
            yield
        finally:
            _locks[hub].release()
    finally:
        with _page_lock:
            _page_active[hub] -= 1


class HubBusyError(RuntimeError):
    pass


class SignalEngine:
    def __init__(self):
        self.stop = threading.Event()
        self.previous = {}
        self.next_tick = {}
        self.phase = {}
        self.applied = {}
        self.desk_applied = {}
        self.cycles = {}

    def finish(self, hub):
        old = self.previous.get(hub)
        if old:
            if not _valid_rule(old[1], old[0]):
                raise RuleValidationError()
            effective = light_brightness(hub, old[1]["bri"])
            with rgb_context(source="finish"):
                result = call(hub, "set_rgb", [(effective["bri"] << 24) | int(old[1]["rgb"], 16)], attempts=1)
            self.previous.pop(hub, None)
            self.applied[hub] = {"key": old[0], "rgb": old[1]["rgb"], **effective,
                                 "at": time.time(), "confirmed": not isinstance(result, DeferredRGB)}
            if isinstance(result, DeferredRGB):
                self.applied[hub]["overridden"] = True
            return effective
        return {}

    def tick(self, hub, now=None, monotonic=None):
        now = time.time() if now is None else now
        monotonic = time.monotonic() if monotonic is None else monotonic
        with _page_lock:
            if _page_active[hub]:
                return False
        if not _locks[hub].acquire(blocking=False):
            return False
        try:
            with _page_lock:
                if _page_active[hub]:
                    return False
            settings = _engine_settings(hub)
            old = self.previous.get(hub)
            if settings["usage"] != "desk":
                if old:
                    # Leave the old animation on its defined first/static colour.
                    self.finish(hub)
                return False
            feed = read_feed(now)
            signal = resolve_signal(settings, feed, now)
            key, rule = signal["key"], signal["rule"]
            colors = signal.get("colors", [])
            with _page_lock:
                test = _signal_tests.get(hub)
                if test and monotonic < test[0]:
                    _, key, rule = test
                    rule = dict(rule)
                    colors = []
                    if signal["quiet"]:
                        rule.update(mode="steady", bri=5 if rule["bri"] else 0)
                elif test:
                    _signal_tests.pop(hub, None)
            # Validate again at the direct-send boundary, including test and
            # cached state. Never route engine sends through set_light retries.
            if not _valid_rule(rule, key):
                raise RuleValidationError()
            if any(not isinstance(c, str) or re.fullmatch(r"[0-9A-F]{6}", c) is None or c == "000000" for c in colors):
                raise RuleValidationError()
            changed = old != (key, rule) or self.cycles.get(hub, []) != colors
            if not changed and monotonic < self.next_tick.get(hub, 0):
                return False
            if monotonic < self.next_tick.get((hub, "attempt"), 0):
                return False
            self.next_tick[(hub, "attempt")] = monotonic + max(2, rule["takt"])
            # State transitions always start on the new defined static colour;
            # no queued off phase can leak from the previous animation.
            phase = 0 if changed else self.phase.get(hub, 0) + 1
            alternating = phase % 2
            rgb = (colors[phase % len(colors)] if colors else
                   rule["rgb2"] if alternating and rule["mode"] == "alternate" else rule["rgb"])
            # Mehrere cycles one desk colour per Takt. Blink/second-colour
            # animation applies to a single desk or the explicit own colour.
            bri = 0 if not colors and alternating and rule["mode"] == "blink" else rule["bri"]
            effective = light_brightness(hub, bri)
            bri = effective["bri"]
            rule_bri = light_brightness(hub, rule["bri"])["bri"]
            self.applied[hub] = {"key": key, "rgb": rgb, **effective, "at": now,
                                 "mode": rule["mode"], "rgb2": rule["rgb2"], "takt": rule["takt"],
                                 "rgb1": rule["rgb"], "rule_bri": rule_bri,
                                 "colors": colors, "confirmed": False}
            transient = bool(test and monotonic < test[0])
            with rgb_context(source="signal_test" if transient else "signal", until=test[0] if transient else None):
                result = call(hub, "set_rgb", [(bri << 24) | int(rgb, 16)], attempts=1)
            self.previous[hub] = (key, rule)
            self.phase[hub] = phase
            self.cycles[hub] = colors
            self.next_tick[hub] = monotonic + (rule["takt"] if colors or rule["mode"] != "steady" else 30)
            self.applied[hub] = {"key": key, "rgb": rgb, **effective, "at": now,
                                 "mode": rule["mode"], "rgb2": rule["rgb2"], "takt": rule["takt"],
                                 "rgb1": rule["rgb"], "rule_bri": rule_bri,
                                 "colors": colors, "confirmed": not isinstance(result, DeferredRGB)}
            if isinstance(result, DeferredRGB):
                self.applied[hub]["overridden"] = True
            participating = signal.get("desks", [])
            if colors:
                participating = [participating[phase % len(participating)]]
            for desk in participating:
                self.desk_applied.setdefault(hub, {})[desk] = dict(self.applied[hub])
            self._auto_sound(hub, settings, feed if key != "unknown" else None, now)
            return True
        finally:
            _locks[hub].release()

    def _auto_sound(self, hub, settings, feed, now):
        if feed is None:
            return
        ids = [d["id"] for d in settings["desks"]]
        generation = _generation(feed, ids)
        fresh = any(feed["desks"].get(d, {}).get("held", 0) and generation[d] > settings["sound_generation"][d] for d in ids)
        if not fresh:
            return
        play = settings["auto_sound"] and not quiet_hours(now) and now - settings["last_sound"] >= 600
        # Persist consumed generations BEFORE playback: restart/failure can drop
        # a notification, but can never repeat it or play a quiet-hours backlog.
        with _settings_transaction():
            # Background writes must not persist KG's in-memory default.
            stored = _read_settings(fill_kg=False)
            for d in ids:
                stored[hub]["sound_generation"][d] = max(stored[hub]["sound_generation"][d], generation[d])
            if play:
                stored[hub]["last_sound"] = now
            _atomic_json(SETTINGS_FILE, stored)
        if play:
            play_tone(hub, settings["sound_id"], settings["sound_vol"], settings["sound_ms"])

    def run(self, hub):
        while not self.stop.is_set():
            try:
                self.tick(hub)
            except Exception:
                print("aqara-nightlight: signal engine tick failed", file=sys.stderr, flush=True)
            # Missed ticks are never queued; schedule from completion.
            self.stop.wait(0.5)

    def start(self):
        for hub in HUBS:
            threading.Thread(target=self.run, args=(hub,), daemon=True,
                             name="desk-signal-" + hub).start()


def error_response(error):
    # Fixed messages only, including DeviceError and unexpected library failures.
    if isinstance(error, BaseStateError):
        return {"ok": False, "code": "base_state", "accepted": error.accepted,
                "error": "Gespeicherte Basis nicht verfügbar; Server prüfen"}
    if isinstance(error, DeskKeyError):
        return {"ok": False, "code": "desk_key_refused", "error":
                "Dieser Schlüssel darf mehr als Zählungen lesen oder seine Berechtigung konnte nicht geprüft werden. Bitte im Desk einen „Desk signal“-Schlüssel erstellen.",
                **({"revoke": True} if getattr(error, "revoke", False) else {})}
    if isinstance(error, MessageIdStateError):
        print("aqara-nightlight: message id state failed", file=sys.stderr, flush=True)
        return {"ok": False, "error": "Nachrichten-Zähler nicht verfügbar; Server prüfen",
                "code": "msgid_state"}
    if isinstance(error, PresetStateError):
        print("aqara-nightlight: preset state corrupt; stop service and move presets.json aside before restart",
              file=sys.stderr, flush=True)
        return {"ok": False, "error": "Gespeicherte Nachtlicht-Vorgaben beschädigt; Server prüfen",
                "code": "presets_corrupt"}
    if isinstance(error, HubUnavailableError):
        return {"ok": False, "error": f"Hub antwortet nicht ({error.attempts} Versuche)",
                "code": "hub_unavailable", "attempts": error.attempts}
    if isinstance(error, SettingsStateError):
        print("aqara-nightlight: settings state corrupt", file=sys.stderr, flush=True)
        return {"ok": False, "error": "Gespeicherte Desk-Einstellungen beschädigt; Server prüfen",
                "code": "settings_corrupt"}
    if isinstance(error, HubBusyError):
        return {"ok": False, "error": "Hub beschäftigt; erneut versuchen", "code": "hub_busy"}
    if isinstance(error, RuleValidationError):
        return {"ok": False, "error": "Ungültige Signal-Regel: Bei Helligkeit über 0 % darf keine der beiden Farben Schwarz sein; Unbekannt muss ohne Blinken leuchten",
                "code": "invalid_rule"}
    if isinstance(error, (ValueError, KeyError, IndexError, TypeError)):
        message = "Ungültige Anfrage: Hub, Farbe, Helligkeit oder Ton prüfen"
    elif isinstance(error, DeviceError):
        message = "Hub hat den Befehl abgelehnt"
    else:
        message = "Hub oder Dienst nicht erreichbar; erneut versuchen"
    return {"ok": False, "error": message}


def allowed_peer(address):
    try:
        peer = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(peer in network for network in ALLOWED_NETWORKS)


def allowed_request(headers):
    # Defence in depth: browsers may omit Origin and fetch metadata on HTTP.
    # Reject duplicate security headers rather than trusting only the first one.
    hosts = headers.get_all("Host", [])
    if len(hosts) != 1 or hosts[0].lower() not in ALLOWED_HOSTS:
        return False
    if headers.get_all("Sec-Fetch-Site", []) not in ([], ["same-origin"], ["none"]):
        return False
    # Direct HTTP UI only: a present Origin must match this request's allowed Host.
    return headers.get_all("Origin", []) in ([], [f"http://{hosts[0].lower()}"])


def overlay_query(target, headers, method):
    """Strict, query-only protocol. Never consume a malformed request body."""
    url = urlparse(target)
    lengths = headers.get_all("Content-Length", [])
    if (len(target) > 2048 or headers.get_all("Transfer-Encoding", [])
            or lengths not in ([], ["0"]) or url.fragment
            or re.search(r"%(?![0-9A-Fa-f]{2})", url.query)):
        raise ValueError()
    pairs = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True, encoding="utf-8", errors="strict")
    query = dict(pairs)
    required = {"hub"}
    if method != "GET":
        required |= {"boot_id", "if_revision"}
    if method == "POST":
        required |= {"lease_id", "pattern", "rgb", "bri", "period_ms", "ttl_s"}
    if len(pairs) != len(query) or set(query) != required or any(not v for v in query.values()) or query["hub"] != "round":
        raise ValueError()
    if method == "GET":
        return query
    if (not re.fullmatch(r"[0-9a-f]{32}", query["boot_id"])
            or not re.fullmatch(r"0|[1-9][0-9]{0,15}", query["if_revision"])
            or int(query["if_revision"]) > UINT53):
        raise ValueError()
    if method == "POST":
        if (not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", query["lease_id"])
                or query["pattern"] != "blink" or not re.fullmatch(r"[0-9a-fA-F]{6}", query["rgb"])
                or query["rgb"] == "000000"):
            raise ValueError()
        for key, low, high in (("bri", 1, 100), ("period_ms", 1000, 5000), ("ttl_s", 5, 60)):
            if not re.fullmatch(r"[1-9][0-9]{0,3}", query[key]) or not low <= int(query[key]) <= high:
                raise ValueError()
            query[key] = int(query[key])
        if query["period_ms"] % 100:
            raise ValueError()
        query["rgb"] = query["rgb"].upper()
    return query


class H(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_DELETE(self):
        self._overlay_method()

    def do_HEAD(self):
        self._overlay_method()

    def do_PUT(self):
        self._overlay_method()

    def do_PATCH(self):
        self._overlay_method()

    def _overlay_method(self):
        if urlparse(self.path).path == "/overlay":
            self._handle()
        else:
            self.send_error(501, "Unsupported method")

    def do_OPTIONS(self):
        # Never approve a cross-origin preflight for the required custom header.
        self.send_error(403)

    def _handle(self):
        if not allowed_peer(self.client_address[0]) or not allowed_request(self.headers):
            self.send_error(403)
            return
        url = urlparse(self.path)
        if url.path == "/overlay":
            self._handle_overlay()
            return
        if url.path in ACTING_ENDPOINTS:
            # Images, navigations and simple cross-origin requests cannot add
            # this header. Reject duplicates as well as missing/wrong values.
            if self.headers.get_all("X-Nightlight", []) != ["1"]:
                self.send_error(403)
                return
            if url.path in ("/desk", "/desk-test"):
                # The adult view is an interaction lock, not authentication.
                # Enforce its explicit assertion as well as network/origin/Host.
                if (self.command != "POST" or url.query
                        or self.headers.get_all("X-Nightlight-Mode", []) != ["erwachsen"]):
                    self.send_error(403)
                    return
            # GET-with-header is deprecated; retained for live HA rest_command.
        elif self.command != "GET":
            self._reply(b"", "text/plain; charset=utf-8", status=405, allow="GET")
            return
        query = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
        if url.path in ("/desk", "/desk-test"):
            try:
                lengths = self.headers.get_all("Content-Length", [])
                if (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,5}", lengths[0])
                        or not 1 <= int(lengths[0]) <= 8192
                        or self.headers.get_all("Transfer-Encoding", [])
                        or self.headers.get_all("Content-Type", []) != ["application/json"]):
                    raise DeskKeyError()
                query = json.loads(self.rfile.read(int(lengths[0])).decode("utf-8"))
                if not isinstance(query, dict) or not isinstance(query.get("hub"), str):
                    raise DeskKeyError()
            except Exception:
                self._reply(json.dumps(error_response(DeskKeyError())).encode(), "application/json; charset=utf-8", status=400)
                return
        try:
            with page_command(query.get("hub")):
                self._dispatch(url, query)
        except HubBusyError as error:
            self._reply(json.dumps(error_response(error)).encode(), "application/json; charset=utf-8")

    def _dispatch(self, url, query):
        status = 200
        self._streaming = self.headers.get_all("Accept", []) == ["application/x-ndjson"] and url.path in (
            "/set", "/get", "/tone", "/stop", "/apply")
        if self._streaming:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            _request_progress.callback = self._progress
        try:
            if url.path == "/set":
                result = set_light(query["hub"], query["rgb"], query["bri"])
            elif url.path == "/get":
                result = get_light(query["hub"])
            elif url.path == "/tone":
                result = play_tone(query["hub"], query["id"], query.get("vol", 15), query.get("ms"))
            elif url.path == "/stop":
                result = stop_sound(query["hub"])
            elif url.path == "/presets":
                result = get_presets()
            elif url.path == "/preset":
                # Keep the old HA name=nacht request compatible; the new API
                # uses id for identity and name only for renaming.
                legacy = "id" not in query and query.get("name") == "nacht" and query.get("new") != "1"
                result = save_preset(query["hub"], "nacht" if legacy else query.get("id"),
                                     query.get("rgb"), query.get("bri"), reset=query.get("reset") == "1",
                                     name=None if legacy else query.get("name"),
                                     new=query.get("new") == "1", delete=query.get("delete") == "1")
            elif url.path == "/apply":
                result = apply_preset(query["hub"], query["preset"])
            elif url.path == "/config":
                result = get_settings()
            elif url.path == "/settings":
                result = save_settings(query["hub"], query)
            elif url.path == "/signal":
                result = signal_status(query["hub"])
            elif url.path == "/seen":
                result = mark_seen(query["hub"])
            elif url.path == "/signal-test":
                result = test_signal(query["hub"], query)
            elif url.path in ("/desk", "/desk-test"):
                result = desk_action(query.get("hub"), query, test=url.path == "/desk-test")
            else:
                self._reply(PAGE.encode(), "text/html; charset=utf-8")
                return
        except Exception as error:
            result = error_response(error)
            if isinstance(error, (RuleValidationError, DeskKeyError)):
                status = 400
        finally:
            _request_progress.callback = None
        self._reply(json.dumps(result, ensure_ascii=False).encode(), "application/json; charset=utf-8", status=status)

    def _handle_overlay(self):
        if self.command not in ("GET", "POST", "DELETE"):
            self._reply(b"", "application/json; charset=utf-8", status=405, allow="GET, POST, DELETE")
            return
        if self.command != "GET" and self.headers.get_all("X-Nightlight", []) != ["1"]:
            self.send_error(403)
            return
        try:
            query = overlay_query(self.path, self.headers, self.command)
        except (ValueError, UnicodeError):
            self.close_connection = True
            status, result = 400, {"ok": False, "code": "invalid_overlay", "error": "Ungültige Rufsignal-Anfrage"}
        else:
            if _overlay is None:
                status, result = 503, {"ok": False, "code": "overlay_unhealthy", "error": "Rufsignal nicht verfügbar"}
            elif self.command == "GET":
                status, result = 200, _overlay.snapshot()
            else:
                status, result = _overlay.mutate(query, clear=self.command == "DELETE")
        self._reply(json.dumps(result, ensure_ascii=False).encode(), "application/json; charset=utf-8", status=status)

    def _progress(self, attempt):
        try:
            self.wfile.write(json.dumps({"progress": attempt, "attempts": ATTEMPTS}).encode() + b"\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _reply(self, body, content_type, status=200, allow=None):
        try:
            if getattr(self, "_streaming", False):
                self.wfile.write(body + b"\n")
                self.wfile.flush()
                return
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if allow:
                self.send_header("Allow", allow)
            if content_type.startswith("text/html"):
                self.send_header("Content-Security-Policy", f"default-src 'none'; script-src {SCRIPT_HASHES}; "
                                 "style-src 'unsafe-inline'; img-src 'self'; connect-src 'self'; base-uri 'none'; "
                                 "form-action 'none'; frame-ancestors 'none'")
                self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


class Server(ThreadingHTTPServer):
    def server_bind(self):
        if sys.platform == "linux":
            try:
                self.socket.setsockopt(socket.IPPROTO_IP, IP_FREEBIND, 1)
            except OSError:
                pass
        super().server_bind()

    def handle_error(self, request, client_address):
        # BaseServer otherwise prints a traceback with arbitrary exception data.
        print("aqara-nightlight: HTTP request failed", file=sys.stderr, flush=True)


def serve():
    # main() covers page-loading failures with the same fixed startup log line.
    _load_page()
    global _engine
    addresses = [address.strip() for address in os.environ.get("AQARA_LISTEN_ADDRESSES", "127.0.0.1").split(",")]
    # Validate every entry before opening any socket. Empty strings bind all IPv4.
    for address in addresses:
        parsed = ipaddress.ip_address(address)
        if parsed.version != 4 or parsed.is_unspecified:
            raise ValueError("Listener muss eine konkrete IPv4-Adresse sein")
    port = int(os.environ.get("AQARA_PORT", "8765"))
    with ExitStack() as stack:
        servers = [stack.enter_context(Server((address, port), H)) for address in addresses]
        lifecycle = start_overlay()
        stack.callback(lifecycle.close)
        _engine = SignalEngine()
        _engine.start()
        stack.callback(_engine.stop.set)
        for server in servers[:-1]:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"aqara-nightlight: UI/API listening on {','.join(addresses)}:{port}", flush=True)
        servers[-1].serve_forever()


def forward_round(rgb, bri):
    request = Request("http://127.0.0.1:8765/set?" + urlencode(dict(hub="round", rgb=rgb, bri=bri)),
                      data=b"", method="POST", headers={"X-Nightlight": "1"})
    with urlopen(request, timeout=20) as response:
        result = json.load(response)
    if not isinstance(result, dict) or type(result.get("ok")) is not bool:
        raise ValueError()
    return result


def main(args):
    if not args:
        try:
            serve()
        except Exception:
            # Listener validation/bind failures are not HTTP/CLI request errors.
            # Keep arbitrary exception data out of the journal.
            print("aqara-nightlight: listener startup failed; check listen addresses and port",
                  file=sys.stderr, flush=True)
            return 1
        return 0
    try:
        if args[0] == "set" and len(args) == 4:
            result = forward_round(args[2], args[3]) if args[1] == "round" else set_light(args[1], args[2], args[3])
        elif args[0] == "get" and len(args) == 2:
            result = get_light(args[1])
        elif args[0] == "tone" and len(args) in (3, 4):
            result = play_tone(args[1], args[2], args[3] if len(args) > 3 else 15)
        elif args[0] == "stop" and len(args) == 2:
            result = stop_sound(args[1])
        else:
            print(__doc__)
            return 2
    except Exception as error:
        print(json.dumps(error_response(error), ensure_ascii=False), flush=True)
        return 1
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
