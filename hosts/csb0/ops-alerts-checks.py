#!/usr/bin/env python3
"""OPS-104 checks for csb0, running on the shared OPS-107 engine.

The engine owns durability (write-ahead delivery, atomic state, confirm-before-
alert). This file owns only WHAT is checked and HOW it reads to a human.
"""

from __future__ import annotations

import datetime
import errno
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

import engine
from engine import Problem

STATE_PATH = "/var/lib/ops-alerts/state.json"
TIMEOUT = 15
# The broker probe is a loopback read of an already-published retained value, so
# it either answers at once or the broker is not there. Kept well under the
# unit's TimeoutStartSec so a wedged broker cannot stall the whole cycle.
BROKER_TIMEOUT = 8

# Substituted by ops-alerts.nix at build time, so the built script holds literals
# and no runtime data reaches a request URL (CodeQL partial-SSRF, 2026-07-30).
TARGETS = json.loads(r"""@TARGETS_JSON@""")
PEERS = json.loads(r"""@PEERS_JSON@""")
SMARTHOME_LINKS = json.loads(r"""@SMARTHOME_LINKS_JSON@""")
EMERGENCY_LOGINS = json.loads(r"""@EMERGENCY_LOGINS_JSON@""")
DISK_HOSTS = json.loads(r"""@DISK_HOSTS_JSON@""")
SPACE_HOSTS = json.loads(r"""@SPACE_HOSTS_JSON@""")

# OPS-284. Free space in percent. A reported problem ends only this much above its limit,
# so that a disk at the limit does not send a message every hour.
SPACE_FLOOR = 15
SPACE_MARGIN = 2

# OPS-1090. Console tests are due every quarter.
EMERGENCY_CONSOLE_MAX_AGE = 100 * 86400

# Only tailnet Home Assistant addresses may ever be requested. Anchored and
# narrow so the SSRF shape is unreachable rather than merely unlikely, and so a
# typo in the Nix target list fails loudly here instead of quietly sending a
# bearer token somewhere unintended.
ALLOWED_BASE = re.compile(r"^http://100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}:8123$")


def ha_get(base: str, token: str, path: str):
    if not ALLOWED_BASE.match(base):
        raise ValueError("target base URL is not an allowed tailnet HA address")
    if not path.startswith("/api/"):
        raise ValueError("path must stay under /api/")
    request = urllib.request.Request(
        urllib.parse.urljoin(base, path), headers={"Authorization": f"Bearer {token}"}
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310
        return json.loads(response.read().decode())


def check_home_assistant(target: dict) -> list[Problem]:
    name = target["name"]
    token = os.environ.get(target["tokenVar"], "")
    if not token:
        return [Problem(f"{name}:token", f"{name}: no API token in the environment")]

    # 1. Is Home Assistant answering at all? The check no in-HA automation can
    #    ever perform on itself.
    try:
        ha_get(target["url"], token, "/api/")
    except urllib.error.HTTPError as error:
        return [Problem(f"{name}:api", f"{name}: HA API returned HTTP {error.code}")]
    except Exception as error:  # noqa: BLE001 - any failure here means unreachable
        return [Problem(f"{name}:api", f"{name}: HA unreachable ({type(error).__name__})")]

    found: list[Problem] = []

    # 2. Did a config entry fail to load? 'unavailable' means the entry is not
    #    loaded. 'unknown' is a healthy but SLEEPING car and must NOT alert --
    #    tesla_fleet sets updated_once only after a successful vehicle_data fetch,
    #    so a parked car reports 'unknown' for hours.
    witness = target.get("witness")
    if witness:
        try:
            state = ha_get(target["url"], token, f"/api/states/{witness}").get("state")
            if state == "unavailable":
                found.append(
                    Problem(
                        f"{name}:entry",
                        f"{name}: Tesla integration not loaded ({witness} is unavailable). "
                        f"The self-heal automation should reload it within the hour.",
                    )
                )
        except Exception as error:  # noqa: BLE001
            found.append(
                Problem(f"{name}:entry", f"{name}: cannot read {witness} ({type(error).__name__})")
            )

    # 3. Is the Fleet API budget burning faster than planned?
    budget = target.get("budgetEntity")
    if budget:
        try:
            used = int(float(ha_get(target["url"], token, f"/api/states/{budget}").get("state")))
            limit = target.get("budgetLimit", 0)
            if used > limit:
                found.append(
                    Problem(
                        f"{name}:budget",
                        f"{name}: Tesla API budget at {used} billed polls this month "
                        f"(threshold {limit}). Check that built-in polling was not "
                        f"re-enabled and that no new vehicle joined the account.",
                    )
                )
        except Exception:  # noqa: BLE001 - a missing counter is not an outage
            pass

    return found


def check_peer(peer: dict) -> list[Problem]:
    """Is the peer host's poller still running? See heartbeat.nix for the design.

    A host cannot detect its own death, so csb0 and csb1 check each other. The
    heartbeat is the peer's state-file mtime, served as one integer over the
    tailnet.
    """
    name = peer["name"]
    try:
        with socket.create_connection((peer["address"], peer["port"]), timeout=TIMEOUT) as sock:
            raw = sock.recv(64).decode().strip()
        stamp = float(raw)
    except Exception as error:  # noqa: BLE001
        return [
            Problem(
                f"peer:{name}",
                f"{name}: poller heartbeat unreachable ({type(error).__name__}). "
                f"That host may be down, or its alert poller stopped -- so its own "
                f"alerts would be silent.",
            )
        ]

    if stamp <= 0:
        return [Problem(f"peer:{name}", f"{name}: poller has never recorded a run")]

    age = int(time.time() - stamp)
    if age > peer["maxAgeSeconds"]:
        return [
            Problem(
                f"peer:{name}",
                f"{name}: poller last ran {age // 60} min ago "
                f"(limit {peer['maxAgeSeconds'] // 60} min). Its alerts are not firing.",
            )
        ]
    return []


def emergency_login_due(now: float) -> float:
    """The 09:00 whose self-test must have passed by now: today's from 11:00 on, before that yesterday's.

    In local time, so the days with a clock change are right as well. The self-test
    stamps the 09:00 it belongs to and needs at most 25 minutes.
    """
    local = datetime.datetime.fromtimestamp(now)
    day = local.date() if local.hour >= 11 else local.date() - datetime.timedelta(days=1)
    return datetime.datetime.combine(day, datetime.time(9)).timestamp()


def check_emergency_login(host: dict) -> list[Problem]:
    """Does the emergency way into this server still work? (OPS-1090)

    The host answers with three epoch seconds, 0 for never: the last scheduled
    self-test that passed, the last complete console test, and the last time the
    copy in 1Password was compared. See modules/shared/emergency-login.
    """
    name = host["name"]
    key = f"emergency:{name}"
    try:
        with socket.create_connection((host["address"], host["port"]), timeout=TIMEOUT) as sock:
            raw = b""
            while not raw.endswith(b"\n") and len(raw) < 128:
                chunk = sock.recv(128)
                if not chunk:
                    break
                raw += chunk
        login, console, copy = (int(field) for field in raw.decode().split())
        if not all(0 <= stamp <= time.time() + 3600 for stamp in (login, console, copy)):
            raise ValueError("time stamp out of range")
    except Exception as error:  # noqa: BLE001
        # No answer is no recovery: what was announced about this host stays announced.
        seen = engine.load_state(STATE_PATH)["seen"]
        kept = [
            Problem(known, str(entry.get("text") or known))
            for known, entry in seen.items()
            if known.startswith(f"{key}:") and known != f"{key}:unread" and entry.get("alerted")
        ]
        return kept + [
            Problem(
                f"{key}:unread",
                f"{name}: emergency login status not readable ({type(error).__name__}). "
                f"The host may be down.",
            )
        ]

    now = time.time()
    found: list[Problem] = []
    if login < emergency_login_due(now):
        last = datetime.datetime.fromtimestamp(login)
        when = f"last passed on {last:%Y-%m-%d}" if login > 0 else "has never passed"
        found.append(
            Problem(
                f"{key}:login",
                f"{name}: the daily emergency login test {when}. The password way in may not "
                f"work: run `sudo systemctl start emergency-login-test` there and read its log.",
            )
        )
    if host["console"] and now - console > EMERGENCY_CONSOLE_MAX_AGE:
        when = f"{int((now - console) // 86400)} days ago" if console > 0 else "never"
        found.append(
            Problem(
                f"{key}:console",
                f"{name}: last complete console login test: {when}. One is due every quarter.",
            )
        )
    if copy <= 0:
        found.append(
            Problem(
                f"{key}:copy",
                f"{name}: the emergency password is not confirmed in 1Password. "
                f"Without that copy nobody can use it.",
            )
        )
    return found


class Asleep(Exception):
    """A Mac cannot be reached: it sleeps or is away. On an awake one at least the connection works."""


def read_report(host: dict) -> list[str]:
    """The lines a server answers with. It ends with "ok"; without it the answer is cut.

    TIMEOUT counts for the whole answer, so that slow servers cannot use up the time of a run.
    """
    raw = b""
    end_of_time = time.monotonic() + TIMEOUT
    try:
        sock = socket.create_connection((host["address"], host["port"]), timeout=TIMEOUT)
    except OSError as error:
        unreachable = isinstance(error, TimeoutError) or error.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH)
        if host.get("sleeps") and unreachable:
            raise Asleep from error
        raise
    with sock:
        while len(raw) < 65536:
            left = end_of_time - time.monotonic()
            if left <= 0:
                raise TimeoutError
            sock.settimeout(left)
            if not (chunk := sock.recv(4096)):
                break
            raw += chunk
    *lines, end = raw.decode().splitlines()
    if end != "ok":
        raise ValueError("incomplete answer")
    return lines


def last_known(key: str, *, alerted: bool, unread: bool = False) -> list[Problem]:
    """What the last run knew about this server. No answer is no recovery.

    `alerted`: only what was already sent; then a single reading stays a single reading.
    `unread`: also that it was not readable, for a run that could not find out anything new.
    """
    seen = engine.load_state(STATE_PATH)["seen"]
    return [
        Problem(known, str(entry.get("text") or known))
        for known, entry in seen.items()
        if known.startswith(f"{key}:")
        and (unread or known != f"{key}:unread")
        and (entry.get("alerted") or not alerted)
    ]


def check_disk_warnings(host: dict) -> list[Problem]:
    """What has smartd on this host warned about? (OPS-485)

    One line "record<TAB>text" per disk and kind of problem, then "ok". Without the
    "ok" the answer is cut or smartd is not running. See modules/shared/smartd.nix.
    """
    name = host["name"]
    key = f"disk:{name}"
    try:
        records = [line.split("\t", 1) for line in read_report(host)]
        return [Problem(f"{key}:{record}", f"{name}: disk warning from smartd: {text}") for record, text in records]
    except Exception as error:  # noqa: BLE001
        # A disk may die right after its first warning: keep all that is known, confirmed or not.
        return last_known(key, alerted=False) + [
            Problem(
                f"{key}:unread",
                f"{name}: disk warnings not readable ({type(error).__name__}). "
                f"smartd there or the host may be down.",
            )
        ]



def check_free_space(host: dict) -> list[Problem]:
    """Has every pool and disk of this server enough room? (OPS-284)

    One line "name<TAB>free bytes<TAB>total bytes" each. The disks named in "floors" must be
    there; one that is not named has the usual limit. See modules/shared/free-space.nix, for the
    Macs modules/uzumaki/free-space.nix.
    """
    name = host["name"]
    key = f"space:{name}"
    floors = host["floors"]
    try:
        disks = {}
        for line in read_report(host):
            disk, free, total = line.split("\t")
            disks[disk] = (int(free), int(total))
            if not 0 <= int(free) <= int(total) or not int(total):
                raise ValueError("impossible numbers")
    except Asleep:
        # The number it gave before is a real one: a full disk needs no second reading, or a Mac
        # that wakes up for one run at a time would never be reported. The rest waits.
        sent = {problem.key for problem in last_known(key, alerted=True, unread=True)}
        return [
            problem
            for problem in last_known(key, alerted=False, unread=True)
            if problem.key in sent or not problem.key.endswith((":unread", ":missing"))
        ]
    except Exception as error:  # noqa: BLE001
        return last_known(key, alerted=True) + [
            Problem(
                f"{key}:unread",
                f"{name}: free space not readable ({type(error).__name__}). "
                f"A disk there may hang or the host may be down.",
            )
        ]
    seen = engine.load_state(STATE_PATH)["seen"]
    found = []
    # Also one that nobody named, once it was reported as full. Taken out for good: delete its
    # two entries from the state file.
    full = {
        known.removeprefix(f"{key}:")
        for known, entry in seen.items()
        if known.startswith(f"{key}:") and entry.get("alerted") and not known.endswith((":unread", ":missing"))
    }
    for disk in sorted(floors.keys() | full):
        if disk not in disks:
            found.append(Problem(f"{key}:{disk}:missing", f"{name}: {disk} is not there, its free space is unknown."))
            if (entry := seen.get(f"{key}:{disk}", {})).get("alerted"):
                found.append(Problem(f"{key}:{disk}", entry["text"]))  # gone is not emptied
    for disk, (free, total) in disks.items():
        floor = floors.get(disk, SPACE_FLOOR)
        reported = seen.get(f"{key}:{disk}", {}).get("alerted")
        if free * 100 < total * (floor + SPACE_MARGIN if reported else floor):
            unit, size = ("GiB", 1 << 30) if total >= 10 << 30 else ("MiB", 1 << 20)
            found.append(
                Problem(
                    f"{key}:{disk}",
                    f"{name}: {disk} is getting full, {free * 100 // total} % free "
                    f"({free // size} of {total // size} {unit}, limit {floor} %).",
                )
            )
    return found

def read_retained(host: str, port: int, user: str, password: str, topic: str, timeout: int):
    """Return the retained payload on `topic`, or None if none is set.

    A retained message is delivered the instant we subscribe, so this is a
    bounded read, not a wait for the next publish. Returning None means the
    broker answered and has nothing retained there -- a different fact from the
    broker being unreachable, and the caller reports them differently.
    """
    import paho.mqtt.client as mqtt

    received: dict[str, bytes] = {}

    def on_connect(client, userdata, flags, reason_code, properties=None):
        client.subscribe(topic, qos=0)

    def on_message(client, userdata, message):
        received["payload"] = message.payload

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="ops-alerts-probe")
    client.username_pw_set(user, password)
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(host, port, keepalive=30)
    deadline = time.time() + timeout
    try:
        while time.time() < deadline and "payload" not in received:
            client.loop(timeout=0.5)
    finally:
        try:
            client.disconnect()
        except Exception:  # noqa: BLE001 - teardown must not mask the result
            pass
    return received.get("payload")


def check_smarthome_link(link: dict) -> list[Problem]:
    """Is the smart-home command path from this host to hsb1 still carrying traffic?

    hsb1's Node-RED publishes a retained timestamp every 60s THROUGH this broker.
    That is the same hop every Telegram /zufahrt takes, so the heartbeat goes
    stale for the same reasons a real command would be dropped.

    Why this check exists: on 2026-07-29 hsb1's container lost DNS and could no
    longer re-resolve mosquitto.barta.cm to reconnect here. Every access-gate
    command was accepted, permission-checked, logged as success on this host, and
    published to a broker with no subscriber -- for two days, with every existing
    check green (OPS-113/OPS-115). A check that only proved 'Node-RED is up'
    would have stayed green throughout; this one would not.
    """
    name = link["name"]
    user = os.environ.get("MQTT_USER", "")
    password = os.environ.get("MQTT_PASS", "")
    if not user or not password:
        return [Problem(f"link:{name}", f"{name}: no broker credentials in the environment")]

    try:
        payload = read_retained(
            link["host"], link["port"], user, password, link["topic"], BROKER_TIMEOUT
        )
    except Exception as error:  # noqa: BLE001 - any failure here means we cannot tell
        return [
            Problem(
                f"link:{name}",
                f"{name}: cannot read the local MQTT broker ({type(error).__name__}). "
                f"Smart-home command delivery is unverifiable, not necessarily broken.",
            )
        ]

    if payload is None:
        return [
            Problem(
                f"link:{name}",
                f"{name}: nothing retained on {link['topic']}. Either hsb1 has never "
                f"published since the broker last lost its retained set, or its "
                f"heartbeat flow is gone. Access-gate commands from Telegram would "
                f"be silently dropped.",
            )
        ]

    try:
        stamp = float(payload.decode().strip())
    except (ValueError, UnicodeDecodeError):
        return [Problem(f"link:{name}", f"{name}: heartbeat on {link['topic']} is not a timestamp")]

    # Node-RED's inject emits epoch milliseconds; tolerate seconds too so a
    # future publisher change cannot silently read as 55 years stale.
    if stamp > 1e12:
        stamp /= 1000.0

    age = int(time.time() - stamp)
    if age > link["maxAgeSeconds"]:
        return [
            Problem(
                f"link:{name}",
                f"{name}: last heartbeat {age // 60} min ago (limit "
                f"{link['maxAgeSeconds'] // 60} min). hsb1 is no longer reaching this "
                f"broker, so Telegram commands to the access gate are being dropped "
                f"even though the bot still reports success.",
            )
        ]
    return []


def collect() -> list[Problem]:
    found: list[Problem] = []
    for target in TARGETS:
        found.extend(check_home_assistant(target))
    for peer in PEERS:
        found.extend(check_peer(peer))
    for link in SMARTHOME_LINKS:
        found.extend(check_smarthome_link(link))
    for host in EMERGENCY_LOGINS:
        found.extend(check_emergency_login(host))
    for host in DISK_HOSTS:
        found.extend(check_disk_warnings(host))
    for host in SPACE_HOSTS:
        found.extend(check_free_space(host))
    return found


def render(announced: list[str], cleared: list[str]) -> str:
    lines: list[str] = []
    if announced:
        lines += ["\U0001f534 Fleet problem:"] + [f"• {item}" for item in announced]
    if cleared:
        lines += ["✅ Cleared — no longer failing:"] + [f"• {item}" for item in cleared]
    return "\n".join(lines)


def main() -> int:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    # Shape-validated before reaching a URL: Telegram requires the token in the
    # path, so this is what stops a malformed value steering the request.
    if not re.match(r"^\d{5,20}:[A-Za-z0-9_-]{20,255}$", token) or not re.match(
        r"^-?\d{1,32}$", chat
    ):
        print("telegram credentials missing or malformed", flush=True)
        return engine.EXIT_UNDELIVERED
    return engine.run_cycle(
        STATE_PATH, time.time(), collect, render, engine.telegram_sender(token, chat)
    )


if __name__ == "__main__":
    raise SystemExit(main())
