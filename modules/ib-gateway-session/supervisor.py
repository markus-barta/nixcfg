#!/usr/bin/env python3
"""Paper IB Gateway session supervisor — HOSTD-58, planned nightly off time OPS-1127.

Docker Up and socat 4004 are not a broker session. This timer stops the gateway
at 22:55 Vienna, starts it once per New York day at 02:00 New York with a full
password login, reports readiness, and pages through the declared adapter. It
never restarts the gateway during the day. A rejected login, a lock or a second
factor request stops the gateway until an operator clears the halt; the kill
itself is done by guard.py, which follows the log and needs none of this. When
in doubt the gateway stays off: the login is the owner's real-money login.
"""

from __future__ import annotations

import errno
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import date, datetime, timedelta, timezone
from datetime import time as clock_time
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import engine  # noqa: E402
from login_patterns import FULL_AUTH_RE, HALT_PATTERNS, LOGIN_REJECTED_RE, halt_reason  # noqa: E402

ALLOWED_SERVICE = "ib-gateway"
# The published states. "outage" means: should be up, is not confirmed ready.
PHASE_PLANNED_OFF = "planned_off"
PHASE_STARTING = "starting"
PHASE_API_READY = "api_ready"
PHASE_HALTED = "halted"
PHASE_OUTAGE = "outage"

ACTION_NONE = "none"
ACTION_START = "start_ib_gateway"
ACTION_STOP = "stop_ib_gateway"
ACTION_KILL = "kill_ib_gateway"

PROBLEM_KEY = "ib-gateway:session"
LISTEN_STATE = "0A"
PORT_API = 4002
PORT_RELAY = 4004
# Map the shared engine's EXIT_PROBLEMS (1) to session status 3 at main().
# This unit accepts only 0; an uncaught Python crash (1) must also fail.
EXIT_SESSION_PROBLEM = 3

LOGIN_LOGGED_OUT = "logged_out"
LOGIN_AUTHENTICATING = "authenticating"
LOGIN_LOGGED_IN = "logged_in"
LOGIN_UNKNOWN = "unknown"

START_LOCK_TIMEOUT_SEC = 30
START_TIMEOUT_SEC = 300
STOP_TIMEOUT_SEC = 90
ALERT_THRESHOLD_SEC = 600
MANUAL_REQUEST_MAX_AGE_SEC = 600
# Compose may report an error while Docker still starts the container.
START_SETTLE_SEC = 60
# IBC logs one rejection in several lines; a later line is another incident.
SAME_INCIDENT_SEC = 60
GUARD_FRESH_SEC = 15
GUARD_HICCUP_SEC = 10
GUARD_RETURN_SEC = 60

HALT_LINE_REASONS = frozenset(reason for _regex, reason in HALT_PATTERNS)
CORRUPT_REASON = "supervisor state missing or unreadable"
UNCLEAR_REASON = "the last login attempt ended without a result"
UNFINISHED_REASON = "the login did not complete within the startup time"

NEW_YORK = "America/New_York"
VIENNA = "Europe/Vienna"
STATE_VERSION = 2

PUSH_LINE_KEYS = frozenset({"generatedAt", "gateway"})
HISTORY_MARKERS = frozenset(
    {
        "identities",
        "coverageDay",
        "coverage",
        "family-ledger",
        "familyHistory",
        "historyBasis",
        "capturedFifo",
    }
)

AUTHENTICATING_RE = re.compile(
    r"Attempt\s*\d+\s*Authenticating|Authenticating|LOGGING_IN|LOGIN IN PROGRESS",
    re.IGNORECASE,
)
LOGGED_OUT_RE = re.compile(r"LOGGED_OUT|Logged out|not logged in", re.IGNORECASE)
LOGGED_IN_RE = re.compile(
    r"Login has completed|Login completed|Logged in successfully|IBC:\s*TWS.*logged in",
    re.IGNORECASE,
)
RELOGIN_REQUIRED_RE = re.compile(r"\bRe-login is required\b", re.IGNORECASE)
DOCKER_TS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T[0-9:.+-]+Z)\s+(.*)$",
)

LINE_LOGIN_PATTERNS = (
    (LOGGED_IN_RE, LOGIN_LOGGED_IN),
    (LOGIN_REJECTED_RE, LOGIN_LOGGED_OUT),
    (RELOGIN_REQUIRED_RE, LOGIN_LOGGED_OUT),
    (AUTHENTICATING_RE, LOGIN_AUTHENTICATING),
    (LOGGED_OUT_RE, LOGIN_LOGGED_OUT),
)

# Named failure classes for the journal only; login_patterns.py decides about halts.
AUTH_CLASS_SESSION_CONFLICT = "session_conflict"
AUTH_CLASS_INVALID_CREDENTIALS = "invalid_credentials"
AUTH_CLASS_UPSTREAM_UNAVAILABLE = "upstream_unavailable"
AUTH_CLASS_TLS = "tls"

AUTH_FAILURE_CLASSES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        AUTH_CLASS_SESSION_CONFLICT,
        re.compile(
            r"session conflict|competing session|already logged in from another|"
            r"another (?:computer|user).*(?:logged|connected)|existing session",
            re.IGNORECASE,
        ),
    ),
    (
        AUTH_CLASS_INVALID_CREDENTIALS,
        LOGIN_REJECTED_RE,
    ),
    (
        AUTH_CLASS_TLS,
        re.compile(
            r"SSL handshake|TLS handshake|certificate (?:expired|verify failed)|"
            r"javax\.net\.ssl|SSLException",
            re.IGNORECASE,
        ),
    ),
    (
        AUTH_CLASS_UPSTREAM_UNAVAILABLE,
        re.compile(
            r"farm (is )?lost|disconnected from farm|upstream_lost|"
            r"connectivity between .{0,80}(has been lost|is broken)|"
            r"\b2110\b|\b1100\b",
            re.IGNORECASE,
        ),
    ),
)

# The scan holds no lines, so only its time is bounded.
LOG_SCAN_TIMEOUT_SEC = 15
# Without a remembered position do not read a whole old generation.
LOG_LOOKBACK_SEC = 20 * 60


@dataclass(frozen=True)
class Config:
    weekend_off: bool = True
    startup_grace_sec: int = 12 * 60
    stale_generated_at_sec: int = 10 * 60
    state_path: str = "/var/lib/ib-gateway-session/supervisor.json"
    alert_state_path: str = "/var/lib/ib-gateway-session/alerts.json"
    operator_clear_path: str = "/var/lib/ib-gateway-session/operator-clear"
    manual_start_path: str = "/run/ib-gateway-session/manual-start"
    status_path: str = "/run/ib-gateway-session/status.json"
    settings_dir: str = "/var/lib/ib-gateway/tws_settings"
    password_file: str = "/run/agenix/hsb0-ib-gateway-password"
    gateway_uid: int = 1000
    gateway_image: str = ""
    guard_heartbeat: str = "/run/ib-gateway-guard/alive"
    guard_markers: tuple[str, ...] = (
        "/run/ib-gateway-guard/halt.json",
        "/var/lib/ib-gateway-session/guard-halt.json",
    )
    compose_lock: str = "/run/lock/compose-hsb0.lock"
    compose_file: str = "/etc/compose/hsb0/docker-compose.yml"
    compose_project: str = "docker"
    compose_project_dir: str = "/home/mba/Code/nixcfg/hosts/hsb0/docker"
    compose_bin: str = "docker-compose"
    flock_bin: str = "flock"
    docker_bin: str = "docker"
    container_name: str = "ib-gateway"
    pusher_container: str = "joe-board-pusher"
    alert_enable: bool = False
    alert_transport: str = "none"
    notification_env: str = ""
    notification_config: str = ""
    aeon_notification_key_file: str = ""
    alert_blocker: str = (
        "alert adapter disabled: nixcfg.ibGatewaySession.alert.enable is false. "
        "hsb0 has no declared WATCHTOWER_NOTIFICATION_URL secret. To activate Amy "
        "paging, add an agenix env decryptable by hsb0 with WATCHTOWER_NOTIFICATION_URL "
        "(same fleet-alerts shape as csb1-watchtower-env / hsb1-tailnet-watch-env), then "
        "set alert.enable=true, alert.transport=shoutrrr, alert.notificationEnvFile to that path. "
        "openclaw-gateway is retired (OPS-860) so agent-bus is not a live receiver. Do not invent an endpoint."
    )


@dataclass(frozen=True)
class PusherView:
    gateway: bool
    generated_at: float | None
    generated_at_raw: str | None
    source: str
    last_error: str | None = None
    observed_at: float | None = None
    observed_at_raw: str | None = None


@dataclass(frozen=True)
class Observation:
    now: float
    container_running: bool | None
    container_started_at: float | None = None
    relay_open: bool | None = None
    api_listening: bool | None = None
    login_state: str = LOGIN_UNKNOWN
    login_completed: bool = False
    full_auth: bool = False
    auth_failure_class: str | None = None
    # Halt lines in the log and the guard's markers as (time, reason), oldest first.
    halts: tuple[tuple[float, str], ...] = ()
    # Set when the log was read completely up to that time.
    logs_until: float | None = None
    pusher: PusherView | None = None
    guard_ok: bool = False
    clock_ok: bool = False
    clear_id: str | None = None
    manual_request: bool = False
    probe_unknown: bool = False
    probe_reason: str | None = None


@dataclass
class SupervisorState:
    """Days are New York dates and only ever move forward: a start is never given back."""

    phase: str = PHASE_PLANNED_OFF
    auto_day: str | None = None
    manual_day: str | None = None
    # Set by a reservation, until the login is seen completed or a halt is latched.
    attempt_day: str | None = None
    halt_reason: str | None = None
    halt_at: float | None = None
    # Halt lines up to here were judged by an operator clear.
    cleared_until: float | None = None
    last_start_at: float | None = None
    run_until: float | None = None
    full_auth: bool = False
    logs_from: float | None = None
    guard_lost_at: float | None = None
    unhealthy_since: float | None = None
    # What was paged last; another kind of incident pages again.
    incident: str | None = None
    last_alert_status: str = "not-configured"
    corrupt: bool = False

    def to_dict(self) -> dict:
        return {"version": STATE_VERSION, **asdict(self)}

    @classmethod
    def from_dict(cls, raw: object) -> "SupervisorState":
        """Anything unexpected is corrupt, and a corrupt state never starts the gateway."""

        def valid(name: str, value: object) -> bool:
            if name in ("full_auth", "corrupt"):
                return type(value) is bool
            if name in ("phase", "last_alert_status"):
                return isinstance(value, str)
            if value is None:
                return True
            if name in ("halt_reason", "incident"):
                return isinstance(value, str)
            if name.endswith("_day"):
                try:
                    return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
                except ValueError:
                    return False
            return _opt_float(value) is not None

        names = {item.name for item in fields(cls)}
        if (
            not isinstance(raw, dict)
            or set(raw) != names | {"version"}
            or raw["version"] != STATE_VERSION
            or not all(valid(name, raw[name]) for name in names)
            # A halt has a phase, a reason and a time; an attempt has spent its day.
            or (raw["phase"] == PHASE_HALTED) != (raw["halt_reason"] is not None)
            or (raw["halt_reason"] is None) != (raw["halt_at"] is None)
            or (raw["attempt_day"] or "") > (raw["auto_day"] or "")
        ):
            return cls(corrupt=True)
        return cls(**{name: raw[name] for name in names})


@dataclass(frozen=True)
class Schedule:
    """The off time at one instant. `day` is the New York date the budgets count by."""

    day: str
    open: bool
    morning: bool
    next_open: float
    next_stop: float


def schedule_at(now: float, weekend_off: bool) -> Schedule | None:
    """Open from 02:00 New York to 22:55 Vienna of the same date. None without zone data."""
    try:
        new_york, vienna = ZoneInfo(NEW_YORK), ZoneInfo(VIENNA)
    except (KeyError, ValueError, OSError):
        return None

    def at(day: date, hour: int, minute: int, zone: ZoneInfo) -> float:
        # A 02:00 skipped by the clock change maps to 03:00, the first valid time.
        return datetime.combine(day, clock_time(hour, minute), zone).timestamp()

    def works(day: date) -> bool:
        return not (weekend_off and day.weekday() >= 5)

    today = datetime.fromtimestamp(now, new_york).date()
    days = [today + timedelta(days=offset) for offset in range(-1, 8)]
    opened = works(today) and at(today, 2, 0, new_york) <= now
    return Schedule(
        day=today.isoformat(),
        open=opened and now < at(today, 22, 55, vienna),
        morning=opened and now < at(today, 12, 0, new_york),
        next_open=min(t for t in (at(d, 2, 0, new_york) for d in days if works(d)) if t > now),
        next_stop=min(t for t in (at(d, 22, 55, vienna) for d in days) if t > now),
    )


@dataclass
class Decision:
    phase: str
    action: str
    reason: str
    persist: SupervisorState
    schedule: Schedule | None = None
    start_kind: str = ""
    # What to page: "outage" (after the threshold), or "guard", "stop", "halt <id>" (at once).
    incident: str = ""
    # An error of the supervisor, the guard or a prerequisite: red once it is due.
    fault: bool = False
    # A refused request or a failed stop: red in this run.
    failed: bool = False
    # Look again in seconds instead of at the next timer run.
    watch: bool = False
    notes: list[str] = field(default_factory=list)


def _opt_float(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def parse_proc1_startticks(stat_text: str) -> int | None:
    """PID 1 starttime field (clock ticks after boot). comm may contain spaces/parens."""
    line = (stat_text or "").splitlines()[0] if stat_text else ""
    close = line.rfind(")")
    if close < 0:
        return None
    fields = line[close + 1 :].split()
    if len(fields) < 20:
        return None
    try:
        return int(fields[19])
    except ValueError:
        return None


def parse_proc_btime(stat_text: str) -> int | None:
    for line in (stat_text or "").splitlines():
        if line.startswith("btime "):
            parts = line.split()
            if len(parts) < 2:
                return None
            try:
                return int(parts[1])
            except ValueError:
                return None
    return None


def clk_tck() -> int:
    try:
        value = int(os.sysconf("SC_CLK_TCK"))
    except (ValueError, OSError, AttributeError):
        return 100
    return value if value > 0 else 100


def start_epoch_from_proc(btime: int, start_ticks: int, ticks_per_sec: int | None = None) -> float:
    hz = ticks_per_sec if ticks_per_sec and ticks_per_sec > 0 else clk_tck()
    return float(btime) + (float(start_ticks) / float(hz))


def parse_iso_seconds(value: str | None, now: float | None = None) -> float | None:
    """Parse an ISO-8601 timestamp. Returns None instead of inventing now()."""
    del now
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    match = re.match(r"^(.*)(\.)(\d+)([+-].*)$", raw)
    if match:
        frac = match.group(3)[:6].ljust(6, "0")
        raw = match.group(1) + match.group(2) + frac + match.group(4)
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed.timestamp()


def parse_listening_ports(proc_net_tcp: str) -> set[int]:
    """LISTEN (state 0A) local ports only. Remote/TIME_WAIT :0fa2 must not match."""
    ports: set[int] = set()
    for line in proc_net_tcp.splitlines():
        parts = line.split()
        if len(parts) < 4 or not parts[1] or ":" not in parts[1]:
            continue
        if parts[0] == "sl":
            continue
        if parts[3].upper() != LISTEN_STATE:
            continue
        port_hex = parts[1].rsplit(":", 1)[-1]
        try:
            ports.add(int(port_hex, 16))
        except ValueError:
            continue
    return ports


def docker_since_stamp(started_at: float) -> str:
    return datetime.fromtimestamp(started_at, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def login_logs_since(started_at: float | None, logs_from: float | None, now: float) -> float:
    """From the last complete read, else a recent window; never before this generation's start."""
    return max(started_at or 0.0, now - LOG_LOOKBACK_SEC if logs_from is None else logs_from)


@dataclass
class LogScan:
    """What a login log says. Holds no lines, so a flood cannot push a halt line out."""

    complete: bool = False
    halts: list[tuple[float, str]] = field(default_factory=list)
    login_state: str = LOGIN_UNKNOWN
    login_completed: bool = False
    full_auth: bool = False
    auth_failure_class: str | None = None

    def add(self, raw: str, since: float) -> None:
        match = DOCKER_TS_RE.match(raw)
        at = parse_iso_seconds(match.group(1)) if match else None
        if at is None or at < since:
            return
        body = match.group(2)
        reason = halt_reason(body)
        # IBC logs one rejection in several lines; the first few of each kind are enough.
        if reason and len(self.halts) < 1000:
            self.halts.append((at, reason))
        self.full_auth = self.full_auth or bool(FULL_AUTH_RE.search(body))
        for regex, state in LINE_LOGIN_PATTERNS:
            if regex.search(body):
                self.login_state = state
                self.login_completed = self.login_completed or state == LOGIN_LOGGED_IN
                break
        for name, regex in AUTH_FAILURE_CLASSES:
            if regex.search(body):
                self.auth_failure_class = name
                break


def scan_login_log(cfg: Config, since: float) -> LogScan:
    """Read the container log from `since` on. A halt line found counts even when the rest is lost."""
    scan = LogScan()
    try:
        # One pipe keeps stdout and stderr in order. Errors of the client itself carry no timestamp.
        proc = subprocess.Popen(
            [cfg.docker_bin, "logs", "--timestamps", "--since", docker_since_stamp(since), cfg.container_name],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
    except OSError:
        return scan
    timer = threading.Timer(LOG_SCAN_TIMEOUT_SEC, proc.kill)
    timer.start()
    try:
        while raw := proc.stdout.readline(65536):
            scan.add(raw.decode("utf-8", "replace").strip(), since)
        scan.complete = proc.wait() == 0  # not when the timer killed it
    finally:
        timer.cancel()
        proc.kill()
        proc.wait()
        proc.stdout.close()
    return scan


def parse_pusher_published_state(payload: str) -> PusherView | None:
    """Accept live pusher push lines. Reject history ledgers.

    generatedAt is the financial snapshot. Publication time is the docker
    `--timestamps` prefix, not generatedAt. Ungtimestamped lines are kept with
    observed_at=None and cannot prove a recent publish.
    """
    if not payload or not payload.strip():
        return None
    views: list[PusherView] = []
    for observed_at, observed_raw, chunk in _timestamped_json_blobs(payload):
        view = _pusher_view_from_obj(chunk)
        if view is None:
            continue
        views.append(
            replace(view, observed_at=observed_at, observed_at_raw=observed_raw)
        )
    if not views:
        return None
    return views[-1]


def _timestamped_json_blobs(payload: str) -> list[tuple[float | None, str | None, dict]]:
    blobs: list[tuple[float | None, str | None, dict]] = []
    text = payload.strip()
    try:
        loaded = json.loads(text)
        if isinstance(loaded, dict):
            return [(None, None, loaded)]
        if isinstance(loaded, list):
            return [(None, None, item) for item in loaded if isinstance(item, dict)]
    except json.JSONDecodeError:
        pass
    for line in text.splitlines():
        raw = line.strip()
        observed_at = None
        observed_raw = None
        match = DOCKER_TS_RE.match(raw)
        if match:
            observed_raw = match.group(1)
            observed_at = parse_iso_seconds(observed_raw)
            raw = match.group(2).strip()
        if not raw.startswith("{"):
            continue
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(loaded, dict):
            blobs.append((observed_at, observed_raw, loaded))
    return blobs


def _pusher_view_from_obj(obj: dict) -> PusherView | None:
    keys = set(obj)
    if keys & HISTORY_MARKERS:
        return None
    if obj.get("schema") == "inspr.joe.household.v1":
        safety = obj.get("safety") if isinstance(obj.get("safety"), dict) else {}
        gateway_obj = safety.get("gateway") if isinstance(safety.get("gateway"), dict) else {}
        status = gateway_obj.get("status")
        gateway = status == "ok"
        generated_raw = obj.get("generatedAt") if isinstance(obj.get("generatedAt"), str) else None
        last_error = None
        if not gateway:
            last_error = gateway_obj.get("detail") if isinstance(gateway_obj.get("detail"), str) else None
        return PusherView(
            gateway=gateway,
            generated_at=parse_iso_seconds(generated_raw),
            generated_at_raw=generated_raw,
            source="household_snapshot",
            last_error=last_error,
        )
    if not PUSH_LINE_KEYS <= keys:
        return None
    if not isinstance(obj.get("gateway"), bool):
        return None
    generated_raw = obj.get("generatedAt") if isinstance(obj.get("generatedAt"), str) else None
    last_error = obj.get("lastError") if isinstance(obj.get("lastError"), str) else None
    return PusherView(
        gateway=bool(obj.get("gateway")),
        generated_at=parse_iso_seconds(generated_raw),
        generated_at_raw=generated_raw,
        source="live_push_log",
        last_error=last_error,
    )


def in_startup_grace(obs: Observation, cfg: Config) -> bool:
    return obs.container_started_at is not None and obs.now - obs.container_started_at < cfg.startup_grace_sec


def pusher_publish_is_current(obs: Observation, cfg: Config) -> bool:
    """Recent docker-log publish after this Gateway init. generatedAt may be still.

    Requires the exact /proc start epoch. Never guess from rounded docker ps age.
    """
    pusher = obs.pusher
    if pusher is None or pusher.observed_at is None:
        return False
    if obs.container_started_at is None:
        return False
    if pusher.observed_at < obs.container_started_at:
        return False
    if obs.now - pusher.observed_at > cfg.stale_generated_at_sec:
        return False
    return True


def session_healthy(obs: Observation, cfg: Config) -> bool:
    """API 4002 listening AND a recent pusher publish with gateway true.

    generatedAt may stay still on a quiet book. A pre-start or untimestamped
    gateway:true proves nothing. Unknown probes are not health.
    """
    if obs.probe_unknown or obs.container_running is not True or obs.api_listening is not True:
        return False
    if obs.pusher is None or not obs.pusher.gateway:
        return False
    return pusher_publish_is_current(obs, cfg)


def incident_id(persist: SupervisorState) -> str:
    return datetime.fromtimestamp(persist.halt_at, timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def decide(obs: Observation, state: SupervisorState, cfg: Config) -> Decision:
    persist = replace(state)
    schedule = schedule_at(obs.now, cfg.weekend_off)
    # Without zone data the UTC date stands in; it is never behind New York.
    day = schedule.day if schedule else datetime.fromtimestamp(obs.now, timezone.utc).date().isoformat()
    running = obs.container_running
    notes = [f"auth-class:{obs.auth_failure_class}"] if obs.auth_failure_class else []
    refused: list[str] = []

    def latch(reason: str, at: float) -> None:
        """A halt closes the attempt and spends the day: no automatic login follows it."""
        persist.halt_reason, persist.halt_at = reason, at
        persist.attempt_day = None
        persist.auto_day = max(persist.auto_day or "", day)

    def verdict(phase: str, reason: str, action: str = ACTION_NONE, **extra) -> Decision:
        persist.phase = phase
        if phase == PHASE_API_READY or (phase == PHASE_PLANNED_OFF and action == ACTION_NONE):
            persist.unhealthy_since = None
        elif persist.unhealthy_since is None:
            persist.unhealthy_since = obs.now
        if obs.manual_request and action != ACTION_START:
            refused.append(
                "manual start refused: it needs a stopped gateway, the log guard, a synchronised clock, "
                "no halt and no earlier manual start today"
            )
        if phase == PHASE_OUTAGE:
            extra.setdefault("incident", "outage")
        extra.setdefault("watch", phase == PHASE_STARTING)
        return Decision(
            phase, action, "; ".join([reason, *refused]), persist, schedule,
            failed=bool(refused), notes=notes, **extra,
        )

    # Evidence outranks startup time, apparent health and later success lines.
    for at, reason in obs.halts:
        if at > (persist.cleared_until or 0.0) and (
            # Halts without a log line give way to the real reason; a later line is a new incident.
            persist.halt_reason not in HALT_LINE_REASONS or at > persist.halt_at + SAME_INCIDENT_SEC
        ):
            latch(reason, at)
    if persist.corrupt and persist.halt_reason is None:
        latch(CORRUPT_REASON, obs.now)
    if obs.logs_until is not None:
        # One minute of overlap covers log lines still on their way when they were read.
        persist.logs_from = max(persist.logs_from or 0.0, obs.logs_until - 60)
    if obs.login_completed or session_healthy(obs, cfg):
        persist.attempt_day = None
    persist.full_auth = persist.full_auth or obs.full_auth

    age = obs.now - (persist.last_start_at or 0.0)
    settling = persist.attempt_day is not None and age < START_SETTLE_SEC
    if persist.attempt_day is not None and running is False and not obs.probe_unknown and not settling:
        latch(UNCLEAR_REASON, obs.now)

    if obs.clear_id is not None:
        if persist.halt_reason is None:
            refused.append("clear refused: there is no halt")
        elif obs.clear_id != incident_id(persist):
            refused.append(f"clear refused: it does not name the open halt {incident_id(persist)}")
        elif running is not False or obs.logs_until is None:
            refused.append("clear refused: the gateway is not confirmed stopped with a readable log")
        elif persist.corrupt and not obs.clock_ok:
            refused.append("clear refused: the clock is not synchronised")
        else:
            if persist.corrupt:
                # What started today is unknown; only a person may start it again.
                persist.auto_day = max(persist.auto_day or "", day)
            persist.cleared_until = max(persist.halt_at, *(at for at, _ in obs.halts), 0.0)
            persist.halt_reason = persist.halt_at = persist.unhealthy_since = None
            persist.corrupt = False
            notes.append("operator-clear")

    closed = (
        schedule is not None
        and not schedule.open
        and not (running is not False and obs.now < (persist.run_until or 0.0))
    )
    if persist.halt_reason is not None:
        if running is False:
            action = ACTION_NONE
        elif persist.halt_reason == CORRUPT_REASON:
            action = ACTION_STOP if closed or not obs.guard_ok else ACTION_NONE
        else:
            action = ACTION_KILL
        return verdict(PHASE_HALTED, persist.halt_reason, action, incident=f"halt {incident_id(persist)}")

    # A gateway that already runs at the opening uses the day's automatic start.
    if schedule and schedule.open and running:
        persist.auto_day = max(persist.auto_day or "", day)
    auto_due = schedule is not None and schedule.morning and (persist.auto_day or "") < day
    manual_due = obs.manual_request and schedule is not None and (persist.manual_day or "") < day
    if running is False and settling:
        return verdict(PHASE_STARTING, "waiting for the container of a fresh start")
    if running is False and not obs.probe_unknown and (auto_due or manual_due):
        if obs.clock_ok and obs.guard_ok:
            kind = "auto" if auto_due else "manual"
            return verdict(PHASE_STARTING, f"{kind} start", ACTION_START, start_kind=kind)
        missing = "the log guard does not answer" if obs.clock_ok else "the clock is not synchronised"
        if not closed:
            return verdict(PHASE_OUTAGE, f"{missing}; not starting", fault=True)
        notes.append(missing)

    if closed:
        return verdict(
            PHASE_PLANNED_OFF, "planned off time", ACTION_NONE if running is False else ACTION_STOP
        )
    if running and not obs.guard_ok:
        # Nobody would see a rejection. systemd restarts the guard within seconds, or it is broken.
        persist.guard_lost_at = persist.guard_lost_at or obs.now
        lost = obs.now - persist.guard_lost_at
        return verdict(
            PHASE_OUTAGE, "the log guard does not answer",
            ACTION_STOP if lost >= GUARD_RETURN_SEC else ACTION_NONE,
            incident="guard" if lost >= GUARD_HICCUP_SEC else "", fault=True, watch=lost < GUARD_RETURN_SEC,
        )
    persist.guard_lost_at = None
    if obs.probe_unknown:
        # Docker can refuse an exec in the first seconds; keep watching a fresh start.
        fresh = persist.attempt_day is not None and age < cfg.startup_grace_sec and running is not False
        return verdict(
            PHASE_STARTING if fresh else PHASE_OUTAGE, obs.probe_reason or "docker probe unknown"
        )
    if session_healthy(obs, cfg):
        if not persist.full_auth:
            notes.append("full-authentication-line-missing")
        return verdict(PHASE_API_READY, "paper API 4002 listening and recent pusher publish reports gateway true")
    if running and in_startup_grace(obs, cfg):
        return verdict(PHASE_STARTING, "ib-gateway is inside its startup time")
    if running and persist.attempt_day is not None and not obs.api_listening:
        latch(UNFINISHED_REASON, obs.now)
        return verdict(PHASE_HALTED, UNFINISHED_REASON, ACTION_STOP, incident=f"halt {incident_id(persist)}")
    if running:
        if not obs.api_listening:
            reason = "paper API 4002 is not listening"
        elif obs.pusher is None or not pusher_publish_is_current(obs, cfg):
            reason = "API 4002 listening without a recent pusher publish"
        else:
            reason = "API 4002 listening but the recent pusher publish reports gateway false"
        return verdict(PHASE_OUTAGE, reason)
    if schedule is None:
        return verdict(PHASE_OUTAGE, "time zone data is missing; not starting", fault=True)
    return verdict(
        PHASE_OUTAGE, "ib-gateway is not running and today's automatic start is used or over",
        fault=not (obs.guard_ok and obs.clock_ok),
    )


def _alert_text(obs: Observation, reason: str) -> str:
    api = "unknown" if obs.api_listening is None else ("up" if obs.api_listening else "down")
    relay = "unknown" if obs.relay_open is None else ("open" if obs.relay_open else "absent")
    gw = "unknown"
    generated = "absent"
    published = "absent"
    if obs.pusher is not None:
        gw = "true" if obs.pusher.gateway else "false"
        generated = obs.pusher.generated_at_raw or "absent"
        published = obs.pusher.observed_at_raw or "absent"
    return (
        "hsb0 paper IB Gateway session: "
        f"{reason}. api4002={api} relay4004={relay} login={obs.login_state} "
        f"pusher_gateway={gw} generatedAt={generated} publishedAt={published}. "
        "Paper 4002 only; live 4001 untouched. "
        "Operator clear: /var/lib/ib-gateway-session/operator-clear"
    )


def compose_start_argv(cfg: Config) -> list[str]:
    """The only start command. Naming the service enables its profile without a --profile flag."""
    return [
        cfg.compose_bin,
        "-p",
        cfg.compose_project,
        "-f",
        cfg.compose_file,
        "--project-directory",
        cfg.compose_project_dir,
        "up",
        "-d",
        "--no-deps",
        "--force-recreate",
        ALLOWED_SERVICE,
    ]


def acquire_compose_lock(lock_path: str, timeout_sec: int = START_LOCK_TIMEOUT_SEC):
    import fcntl

    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    deadline = time.time() + timeout_sec
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if time.time() >= deadline:
                os.close(fd)
                return None
            time.sleep(0.1)


def release_compose_lock(fd: int | None) -> None:
    if fd is None:
        return
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def apply_compose_start(cfg: Config) -> int:
    try:
        return subprocess.run(
            compose_start_argv(cfg), check=False, capture_output=True, text=True, timeout=START_TIMEOUT_SEC
        ).returncode
    except (OSError, subprocess.SubprocessError):
        return 1


def stop_gateway(cfg: Config, kill: bool = False) -> bool | None:
    """Clean and bounded, or a kill after a halt. True only when Docker confirms it, None when unknown."""
    args = ["kill"] if kill else ["stop", "-t", str(STOP_TIMEOUT_SEC)]
    docker_command(cfg, [*args, cfg.container_name], timeout=15 if kill else STOP_TIMEOUT_SEC + 30)
    running = probe_container(cfg).running
    return None if running is None else not running


def clock_synchronised() -> bool:
    try:
        result = subprocess.run(
            ["timedatectl", "show", "--property=NTPSynchronized", "--value"],
            check=False, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and result.stdout.strip() == "yes"


def password_file_problem(path: str, uid: int) -> str | None:
    """Type, access bits and size only. The content is never read."""
    try:
        info = os.stat(path)
    except OSError:
        return "the login password file is missing"
    bit = 0o400 if info.st_uid == uid else 0o040 if info.st_gid == uid else 0o004
    if not stat.S_ISREG(info.st_mode) or not info.st_mode & bit:
        return "the login password file is not readable by the gateway user"
    return None if info.st_size else "the login password file is empty"


def remove_login_tokens(root: str) -> None:
    """Remove saved login tokens (files named autorestart), so that the start is a full login.

    Works on directory descriptors and follows no symlink, so it cannot leave root.
    """

    def fail(error: OSError) -> None:
        raise error

    if not stat.S_ISDIR(os.lstat(root).st_mode):
        raise NotADirectoryError(errno.ENOTDIR, "settings directory")
    for _path, _dirs, names, directory in os.fwalk(root, onerror=fail, follow_symlinks=False):
        if "autorestart" in names and stat.S_ISREG(
            os.stat("autorestart", dir_fd=directory, follow_symlinks=False).st_mode
        ):
            os.unlink("autorestart", dir_fd=directory)


def start_blocker(cfg: Config) -> str | None:
    """Prerequisites, under the compose lock and before anything is reserved."""
    if docker_command(cfg, ["image", "inspect", "--format", "{{.Id}}", cfg.gateway_image]).kind != "ok":
        return "the pinned image is not on this host; pull it first"
    problem = password_file_problem(cfg.password_file, cfg.gateway_uid)
    if problem:
        return problem
    try:
        remove_login_tokens(cfg.settings_dir)
    except OSError as error:
        return f"saved login tokens could not be removed ({type(error).__name__})"
    return None


def start_gateway(
    cfg: Config, state: SupervisorState, observe: Callable[[], Observation], decision: Decision
) -> tuple[Observation | None, Decision]:
    """Hold the managed lock, look and decide again, reserve the day on disk, THEN start.

    The lock can take long, so nothing decided before it counts. Before the
    reservation nothing is spent; after it nothing gives the day back, and the
    caller keeps watching whatever Compose reports: the container may run anyway.
    """

    def blocked(problem: str, fault: bool = True) -> Decision:
        is_open = decision.schedule.open
        decision.phase = decision.persist.phase = PHASE_OUTAGE if is_open else PHASE_PLANNED_OFF
        decision.incident = "outage" if is_open else ""
        decision.reason += f" did not happen: {problem}"
        decision.failed, decision.fault = decision.start_kind == "manual", fault
        decision.action, decision.watch = ACTION_NONE, False
        return decision

    held = acquire_compose_lock(cfg.compose_lock)
    if not held:
        return None, blocked("the managed compose lock is busy", fault=False)
    try:
        obs = observe()
        decision = decide(obs, state, cfg)
        if decision.action != ACTION_START:
            return obs, decision
        problem = start_blocker(cfg)
        if problem:
            return obs, blocked(problem)
        now, automatic = time.time(), decision.start_kind == "auto"
        schedule = schedule_at(now, cfg.weekend_off)
        if schedule is None or schedule.day != decision.schedule.day or (automatic and not schedule.morning):
            return obs, blocked("its time passed during the preparation", fault=False)
        # Any start spends the automatic one, so a second login always has a person behind it.
        reserved = replace(
            decision.persist,
            auto_day=max(decision.persist.auto_day or "", schedule.day),
            manual_day=decision.persist.manual_day if automatic else schedule.day,
            attempt_day=schedule.day, run_until=schedule.next_stop,
            last_start_at=now, logs_from=now, full_auth=False,
        )
        try:
            save_supervisor_state(cfg.state_path, reserved)
        except OSError as error:
            return obs, blocked(f"the reservation could not be written ({type(error).__name__})")
        decision.persist = reserved
        if apply_compose_start(cfg) != 0:
            decision.notes.append("start-command-failed")
        reserved.last_start_at = time.time()
        return obs, decision
    finally:
        release_compose_lock(held)


def load_supervisor_state(path: str) -> SupervisorState:
    """A missing file is corrupt too: what was spent today is then unknown."""
    try:
        return SupervisorState.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return SupervisorState(corrupt=True)


def fsync_directory(path: str) -> None:
    """fsync the parent directory after replace so a crash cannot lose the reservation.

    engine.atomic_write_state fsyncs the file then os.replace; the directory entry
    must be fsynced too. Implemented here — do not edit shared engine.py.
    """
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError as error:
        if error.errno not in {errno.EINVAL, errno.ENOTSUP}:
            raise
    finally:
        os.close(fd)


def save_supervisor_state(
    path: str,
    state: SupervisorState,
    *,
    dir_sync: Callable[[str], None] | None = None,
) -> None:
    engine.atomic_write_state(path, state.to_dict())
    sync = fsync_directory if dir_sync is None else dir_sync
    sync(str(Path(path).resolve().parent))


def config_from_env(env: dict[str, str] | None = None) -> Config:
    env = env or dict(os.environ)

    def _i(name: str, default: int) -> int:
        try:
            return int(env.get(name, default))
        except (TypeError, ValueError):
            return default

    return Config(
        weekend_off=env.get("IBGSS_WEEKEND_OFF", "1") != "0",
        startup_grace_sec=_i("IBGSS_STARTUP_GRACE_SEC", 12 * 60),
        stale_generated_at_sec=_i("IBGSS_STALE_GENERATED_AT_SEC", 10 * 60),
        state_path=env.get("IBGSS_STATE_PATH", Config.state_path),
        alert_state_path=env.get("IBGSS_ALERT_STATE_PATH", Config.alert_state_path),
        operator_clear_path=env.get("IBGSS_OPERATOR_CLEAR_PATH", Config.operator_clear_path),
        manual_start_path=env.get("IBGSS_MANUAL_START_PATH", Config.manual_start_path),
        status_path=env.get("IBGSS_STATUS_PATH", Config.status_path),
        settings_dir=env.get("IBGSS_SETTINGS_DIR", Config.settings_dir),
        password_file=env.get("IBGSS_PASSWORD_FILE", Config.password_file),
        gateway_image=env.get("IBGSS_GATEWAY_IMAGE", ""),
        guard_heartbeat=env.get("IBGSS_GUARD_HEARTBEAT", Config.guard_heartbeat),
        guard_markers=tuple(env.get("IBGSS_GUARD_MARKERS", ":".join(Config.guard_markers)).split(":")),
        compose_lock=env.get("IBGSS_COMPOSE_LOCK", Config.compose_lock),
        compose_file=env.get("IBGSS_COMPOSE_FILE", Config.compose_file),
        compose_project=env.get("IBGSS_COMPOSE_PROJECT", "docker"),
        compose_project_dir=env.get("IBGSS_COMPOSE_PROJECT_DIR", Config.compose_project_dir),
        compose_bin=env.get("IBGSS_COMPOSE_BIN", "docker-compose"),
        flock_bin=env.get("IBGSS_FLOCK_BIN", "flock"),
        docker_bin=env.get("IBGSS_DOCKER_BIN", "docker"),
        alert_enable=env.get("IBGSS_ALERT_ENABLE", "0") == "1",
        alert_transport=env.get("IBGSS_ALERT_TRANSPORT", "none"),
        notification_env=env.get("IBGSS_NOTIFICATION_ENV", ""),
        notification_config=env.get("IBGSS_NOTIFICATION_CONFIG", str(Path(env.get("CREDENTIALS_DIRECTORY", "/nonexistent")) / "destinations.json")),
        aeon_notification_key_file=env.get("IBGSS_AEON_NOTIFICATION_KEY_FILE", str(Path(env.get("CREDENTIALS_DIRECTORY", "/nonexistent")) / "aeon-notifier-key")),
        alert_blocker=env.get("IBGSS_ALERT_BLOCKER", Config.alert_blocker),
    )


def construct_declared_sender(cfg: Config) -> tuple[engine.Sender | None, str | None]:
    """Build a fleet-alerts sender from a declared env file. Never invent a URL."""
    if not cfg.alert_enable or cfg.alert_transport in ("", "none"):
        return None, cfg.alert_blocker
    if cfg.alert_transport == "agent-bus":
        return None, (
            "alert transport agent-bus blocked: openclaw-gateway is retired (OPS-860), "
            "so sessions_send is not live"
        )
    if cfg.alert_transport != "shoutrrr":
        return None, f"alert transport {cfg.alert_transport} is not a supported declared mechanic"
    path = cfg.notification_env.strip()
    if not path:
        return None, (
            "shoutrrr selected but nixcfg.ibGatewaySession.alert.notificationEnvFile is unset; "
            "hsb0 has no declared WATCHTOWER_NOTIFICATION_URL secret. Add an agenix env "
            "decryptable by hsb0 with WATCHTOWER_NOTIFICATION_URL (same shape as "
            "csb1-watchtower-env / hsb1-tailnet-watch-env) and set notificationEnvFile to its path."
        )
    if not Path(path).is_file():
        return None, f"shoutrrr env file missing at configured path (WATCHTOWER_NOTIFICATION_URL unread)"
    url = engine.env_file_value(path, "WATCHTOWER_NOTIFICATION_URL")
    if not url:
        return None, "WATCHTOWER_NOTIFICATION_URL missing from the configured notification env file"
    try:
        return engine.shoutrrr_telegram_sender(url), None
    except ValueError:
        return None, "WATCHTOWER_NOTIFICATION_URL is not a supported fleet-alerts telegram target"


def resolve_alert_blocker(cfg: Config, extra: dict[str, object] | None = None) -> str | None:
    extra = extra or {}
    if extra.get("openclaw_running") is False and cfg.alert_transport == "agent-bus":
        return (
            "alert transport agent-bus blocked: openclaw-gateway is not running "
            "(retired on hsb0, OPS-860)"
        )
    if extra.get("token_file_present") is False and cfg.alert_transport == "agent-bus":
        return "alert transport agent-bus blocked: token file missing"
    if extra.get("notification_env_present") is False and cfg.alert_transport == "shoutrrr":
        return (
            "alert transport shoutrrr blocked: no notification env file configured "
            "for this unit (hsb0 has no declared WATCHTOWER_NOTIFICATION_URL for it)"
        )
    sender, blocker = construct_declared_sender(cfg)
    del sender
    return blocker


def disabled_alert_status(blocker: str) -> str:
    return f"not-sent:{blocker}"


def disabled_alert_reason(cfg: Config) -> str | None:
    """Only intentional absence is disabled; broken declared receivers fail."""
    if not cfg.alert_enable:
        return "alert-enable-false"
    if cfg.alert_transport in ("", "none"):
        return "transport-none"
    if cfg.alert_transport == "agent-bus":
        return "receiver-parked"
    if cfg.alert_transport == "shoutrrr" and not cfg.notification_env.strip():
        return "receiver-not-declared"
    return None


def vienna_iso(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, ZoneInfo(VIENNA)).isoformat(timespec="seconds")


def next_opening(decision: Decision) -> str | None:
    """None while nothing will open: halted, or no zone data to compute it."""
    if decision.phase == PHASE_HALTED or decision.schedule is None:
        return None
    return vienna_iso(decision.schedule.next_open)


def write_status(path: str, decision: Decision, now: float) -> bool:
    """World-readable state for other services. No private data."""
    payload = {
        "state": decision.phase,
        "incident": incident_id(decision.persist) if decision.phase == PHASE_HALTED else None,
        "next_opening": next_opening(decision),
        "updated_at": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
    }
    try:
        descriptor, temporary = tempfile.mkstemp(prefix=".status-", dir=Path(path).parent)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            os.fchmod(descriptor, 0o644)
            handle.write(json.dumps(payload, sort_keys=True) + "\n")
        os.replace(temporary, path)
    except OSError as error:
        print(f"warning: status file not written: {type(error).__name__}")
        return False
    return True


def run_cycle(
    observe: Callable[[], Observation],
    cfg: Config,
    state: SupervisorState,
    sender: engine.Sender | None = None,
    notification_senders: dict[str, engine.Sender] | None = None,
) -> tuple[Observation, Decision, int]:
    """Look, act on the gateway, and only then write and tell: no disk error may delay a stop."""
    obs = observe()
    decision = decide(obs, state, cfg)
    if decision.action == ACTION_START:
        fresh, decision = start_gateway(cfg, state, observe, decision)
        obs = fresh or obs
    if decision.action in (ACTION_STOP, ACTION_KILL):
        stopped = stop_gateway(cfg, kill=decision.action == ACTION_KILL)
        if not stopped:
            decision.reason += (
                "; the stop of ib-gateway could not be confirmed" if stopped is None
                else "; ib-gateway is STILL RUNNING after the stop"
            )
            # At night a silent Docker is no news about a gateway that was already confirmed off.
            news = stopped is False or state.phase != PHASE_PLANNED_OFF
            decision.failed = decision.failed or news
            if decision.phase == PHASE_PLANNED_OFF:
                decision.phase = decision.persist.phase = PHASE_OUTAGE
                decision.incident = "stop" if news else "outage"
        elif decision.phase == PHASE_PLANNED_OFF:
            decision.persist.unhealthy_since = None
    try:
        code = report(obs, cfg, decision, sender, notification_senders)
    except OSError as error:
        # Tried again by the next run; the evidence, the open attempt or the marker is still there.
        print(f"warning: state or page not written: {type(error).__name__}")
        code = engine.EXIT_PROBLEMS
    return obs, decision, code


def report(
    obs: Observation,
    cfg: Config,
    decision: Decision,
    sender: engine.Sender | None,
    notification_senders: dict[str, engine.Sender] | None,
) -> int:
    """Persist, publish and page. Returns the exit code of the run."""
    from notification_state import retire_notifications

    persist, incident = decision.persist, decision.incident
    age = obs.now - persist.unhealthy_since if persist.unhealthy_since is not None else 0.0
    due = bool(incident) and (incident != "outage" or age >= ALERT_THRESHOLD_SEC)
    announced = persist.incident
    if "operator-clear" in decision.notes:
        persist.incident = None
    if due and (incident != "outage" or persist.incident is None):
        persist.incident = incident
    elif decision.phase == PHASE_API_READY:
        persist.incident = announced = None
    elif decision.phase == PHASE_PLANNED_OFF and persist.last_alert_status != "undelivered":
        # The off time ends an incident that was told; tomorrow's trouble is news again.
        persist.incident = None
    if announced is not None and persist.incident != announced and disabled_alert_reason(cfg) is None:
        # Close it, or it would absorb the next page.
        retire_notifications(cfg.alert_state_path, obs.now, "superseded")
    # /run first: a full disk must not hide a halt.
    published = write_status(cfg.status_path, decision, obs.now)
    save_supervisor_state(cfg.state_path, persist)
    delivery, persist.last_alert_status = notify(obs, cfg, decision, due, sender, notification_senders)
    save_supervisor_state(cfg.state_path, persist)
    if delivery == engine.EXIT_UNDELIVERED:
        return delivery
    # A paged halt or outage is no failed unit: hausnetz deploys refuse a host with
    # failed units. Red are errors of the supervisor, and trouble nobody was told about.
    untold = due and persist.last_alert_status.startswith("not-sent:")
    red = decision.failed or persist.corrupt or untold or not published or (decision.fault and due)
    return engine.EXIT_PROBLEMS if red else engine.EXIT_CLEAN


def notify(
    obs: Observation,
    cfg: Config,
    decision: Decision,
    due: bool,
    sender: engine.Sender | None,
    notification_senders: dict[str, engine.Sender] | None,
) -> tuple[int, str]:
    """Announce or clear through the declared adapter; return (engine exit, alert status)."""
    ready = decision.phase == PHASE_API_READY
    # None announces and clears nothing, but still delivers a page that is waiting.
    quiet = decision.phase in (PHASE_PLANNED_OFF, PHASE_STARTING) or (obs.probe_unknown and not due)
    health = True if ready else None if quiet else False
    disabled_reason = disabled_alert_reason(cfg)
    if disabled_reason is not None:
        if ready:
            from notification_state import retire_notifications

            retire_notifications(cfg.alert_state_path, obs.now, disabled_reason)
        print(f"warning: alert adapter disabled; reason={disabled_reason}")
        return engine.EXIT_CLEAN, disabled_alert_status(disabled_reason)

    if cfg.alert_transport == "email-agent-bus":
        from notification_delivery import declared_senders
        from notification_state import retire_notifications, run_notifications

        if decision.phase == PHASE_HALTED:
            follow_up = f"Incident {incident_id(decision.persist)}. It stays off until it is cleared; IB-GATEWAY.md says who may do that."
        else:
            follow_up = f"It is not restarted during the day. Next planned opening: {next_opening(decision) or 'unknown'}."
        notice = f"Paper Gateway is unavailable: {decision.reason}. {follow_up} Paper trading only."
        senders = notification_senders if notification_senders is not None else declared_senders(
            cfg.notification_config, cfg.docker_bin, cfg.aeon_notification_key_file,
        )
        delivery = run_notifications(
            str(Path(cfg.alert_state_path).with_suffix(".channels")), obs.now,
            health, due, notice, senders,
        )
        if ready and "grok" not in senders:
            # A deliberately unenrolled chat receiver has no retry destination.
            # Email remains configured; never retire its events or the legacy WAL.
            retire_notifications(
                cfg.alert_state_path, obs.now, "receiver-not-enrolled",
                channels=("grok",), retire_legacy=False,
            )
        if delivery == engine.EXIT_UNDELIVERED:
            return delivery, "undelivered"
        return delivery, "cleared" if ready else "pending-or-announced"

    if quiet:
        return engine.EXIT_CLEAN, "quiet"
    blocker = resolve_alert_blocker(cfg)
    if blocker is None and sender is None:
        blocker = "alert enabled but no sender wired; refusing to invent an endpoint"
    if blocker is not None:
        print("warning: configured alert adapter unavailable; reason=sender-unavailable")
        return engine.EXIT_UNDELIVERED, "undelivered"

    problems = [engine.Problem(PROBLEM_KEY, _alert_text(obs, decision.reason))] if due else []

    def render(announced: list[str], cleared: list[str]) -> str:
        return " | ".join(announced + [f"CLEARED {item}" for item in cleared])

    delivery = engine.run_cycle(cfg.alert_state_path, obs.now, lambda: problems, render, sender)
    if delivery == engine.EXIT_UNDELIVERED:
        return delivery, "undelivered"
    return delivery, "attempted" if problems else "cleared"


@dataclass(frozen=True)
class DockerResult:
    kind: str
    stdout: str = ""
    returncode: int | None = None


def docker_command(cfg: Config, args: list[str], timeout: int = 15) -> DockerResult:
    try:
        result = subprocess.run(
            [cfg.docker_bin, *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return DockerResult(kind="timeout")
    except PermissionError:
        return DockerResult(kind="permission")
    except OSError as error:
        if getattr(error, "errno", None) in {13, 1}:
            return DockerResult(kind="permission")
        return DockerResult(kind="nonzero")
    stderr = (result.stderr or "").lower()
    if result.returncode != 0:
        if result.returncode in {1, 126, 127} and (
            "permission denied" in stderr or "eacces" in stderr or "eperm" in stderr
        ):
            return DockerResult(kind="permission", returncode=result.returncode)
        return DockerResult(kind="nonzero", stdout=result.stdout or "", returncode=result.returncode)
    return DockerResult(kind="ok", stdout=result.stdout or "", returncode=0)


@dataclass(frozen=True)
class ContainerProbe:
    running: bool | None
    absent: bool = False
    reason: str | None = None


def probe_container(cfg: Config) -> ContainerProbe:
    ps = docker_command(
        cfg,
        [
            "ps",
            "-a",
            "--filter",
            f"name=^{cfg.container_name}$",
            "--format",
            "{{.Status}}",
        ],
    )
    if ps.kind != "ok":
        return ContainerProbe(None, reason=f"docker ps {ps.kind}")
    status = ps.stdout.strip()
    lowered = status.lower()
    if not status:
        return ContainerProbe(False, absent=True)
    if lowered.startswith("up"):
        return ContainerProbe(True)
    if lowered.startswith(("exited", "created", "dead")):
        return ContainerProbe(False)
    return ContainerProbe(None, reason=f"docker ps status {status!r} is not a confirmed running/stopped state")


def guard_answers(cfg: Config) -> bool:
    """The guard touches this file only while it runs and Docker answers it."""
    try:
        return 0 <= time.time() - os.stat(cfg.guard_heartbeat).st_mtime <= GUARD_FRESH_SEC
    except OSError:
        return False


def guard_halts(cfg: Config) -> list[tuple[float, str]]:
    """What the guard killed for. Never deleted here: an operator clear covers it by its time."""
    halts = []
    for path in cfg.guard_markers:
        try:
            marker = json.loads(Path(path).read_text(encoding="utf-8"))
            halts.append((float(marker["at"]), str(marker["reason"])))
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError):
            # The worst reading: only Markus clears it.
            halts.append((os.stat(path).st_mtime, HALT_PATTERNS[0][1]))
    return halts


def observe_runtime(cfg: Config, state: SupervisorState, now: float | None = None) -> Observation:
    def clock() -> float:
        return time.time() if now is None else now

    container = probe_container(cfg)
    seen = Observation(
        now=clock(), container_running=container.running, halts=tuple(sorted(guard_halts(cfg))),
        guard_ok=guard_answers(cfg), clock_ok=clock_synchronised(),
        probe_unknown=container.running is None, probe_reason=container.reason,
    )
    if container.running is None:
        return seen
    if container.absent:
        return replace(seen, logs_until=clock())
    unknown: list[str] = []
    started_at = None
    if container.running:

        def inside(script: str) -> DockerResult:
            return docker_command(cfg, ["exec", cfg.container_name, "sh", "-c", script])

        listen = inside("cat /proc/net/tcp /proc/net/tcp6 2>/dev/null")
        if listen.kind == "ok":
            ports = parse_listening_ports(listen.stdout)
            seen = replace(seen, relay_open=PORT_RELAY in ports, api_listening=PORT_API in ports)
        else:
            unknown.append(f"docker exec listen-table {listen.kind}")
        identity = inside("cat /proc/1/stat; echo; grep ^btime /proc/stat")
        ticks = parse_proc1_startticks(identity.stdout) if identity.kind == "ok" else None
        boot = parse_proc_btime(identity.stdout) if identity.kind == "ok" else None
        if ticks is not None and boot is not None:
            started_at = start_epoch_from_proc(boot, ticks)
        else:
            unknown.append("container start time unreadable")
    # Also for a stopped container: its last lines say whether the login was rejected.
    logs_until = clock()
    scan = scan_login_log(cfg, login_logs_since(started_at, state.logs_from, logs_until))
    if not scan.complete:
        unknown.append("docker login-log incomplete")
    pusher_logs = docker_command(
        cfg, ["logs", "--timestamps", "--since", "20m", "--tail", "80", cfg.pusher_container]
    )
    # The probes take seconds. What is decided now must use the time now.
    return replace(
        seen,
        now=clock(),
        container_started_at=started_at,
        guard_ok=guard_answers(cfg),
        probe_unknown=bool(unknown),
        probe_reason="; ".join(unknown) or None,
        login_state=scan.login_state,
        login_completed=scan.login_completed,
        full_auth=scan.full_auth,
        auth_failure_class=scan.auth_failure_class,
        halts=tuple(sorted([*scan.halts, *guard_halts(cfg)])),
        logs_until=logs_until if scan.complete else None,
        pusher=parse_pusher_published_state(pusher_logs.stdout) if pusher_logs.kind == "ok" else None,
    )


def take_request(path: str, max_age_sec: float | None = None) -> str | None:
    """Take an operator's request file once and return its text; an old one is dropped.

    A request that cannot be removed is not given: it would come back every run.
    """
    target = Path(path)
    try:
        age = time.time() - target.lstat().st_mtime
        text = target.read_text(encoding="utf-8", errors="replace").strip()[:64]
        target.unlink()
    except OSError:
        return None
    return text if max_age_sec is None or 0 <= age <= max_age_sec else None


def main() -> int:
    cfg = config_from_env()
    clear = take_request(cfg.operator_clear_path)
    manual = take_request(cfg.manual_start_path, MANUAL_REQUEST_MAX_AGE_SEC) is not None
    state = load_supervisor_state(cfg.state_path)
    sender, _blocker = construct_declared_sender(cfg)
    while True:
        obs, decision, code = run_cycle(
            lambda state=state, clear=clear, manual=manual: replace(
                observe_runtime(cfg, state), clear_id=clear, manual_request=manual
            ),
            cfg, state, sender,
        )
        # From a reservation on, whatever Compose said, until the login is decided.
        if not decision.watch or decision.failed:
            break
        clear, manual, state = None, False, decision.persist
        time.sleep(5)
    persist = decision.persist
    summary = {
        "phase": decision.phase,
        "action": decision.action,
        "reason": decision.reason,
        "next_opening": next_opening(decision),
        "auto_day": persist.auto_day,
        "manual_day": persist.manual_day,
        "incident": decision.incident or None,
        "guard": obs.guard_ok,
        "api4002": obs.api_listening,
        "relay4004": obs.relay_open,
        "login": obs.login_state,
        "auth_class": obs.auth_failure_class,
        "pusher_gateway": None if obs.pusher is None else obs.pusher.gateway,
        "generatedAt": None if obs.pusher is None else obs.pusher.generated_at_raw,
        "publishedAt": None if obs.pusher is None else obs.pusher.observed_at_raw,
        "alert": persist.last_alert_status,
        "notes": decision.notes,
    }
    print(json.dumps(summary, sort_keys=True, separators=(",", ":")))
    return EXIT_SESSION_PROBLEM if code == engine.EXIT_PROBLEMS else code


if __name__ == "__main__":
    sys.exit(main())
