#!/usr/bin/env python3
"""Paper IB Gateway session supervisor — HOSTD-58, planned nightly off time OPS-1127.

Docker Up and socat 4004 are not a broker session. This timer stops the gateway
at 22:55 Vienna, starts it once per New York day at 02:00 New York with a full
password login, reports readiness, and pages through the declared adapter. It
never restarts the gateway during the day. A rejected login, a lock or a second
factor request stops the gateway until an operator clears the halt. When in
doubt it stays off: the login is the owner's real-money login.
"""

from __future__ import annotations

import errno
import json
import math
import os
import re
import select
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable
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
TWOFA_RE = re.compile(
    r"\b2FA\b|second factor|two[- ]factor|TWOFA",
    re.IGNORECASE,
)
RELOGIN_REQUIRED_RE = re.compile(r"\bRe-login is required\b", re.IGNORECASE)
# IBC logs these before each start of the Java process.
TOKEN_RESUME_RE = re.compile(r"autorestart file found", re.IGNORECASE)
FULL_AUTH_RE = re.compile(r"autorestart file not found: full authentication", re.IGNORECASE)
# IBC answers its "Login failed" and "Login Error" dialogs with a cold restart
# inside the container, which submits the password again.
LOGIN_REJECTED_RE = re.compile(
    r"Unrecognized Username or Password|invalid (?:username|password|credentials)|"
    r"incorrect password|authentication failed|login failed|Login error message|"
    r"Cold restart in progress",
    re.IGNORECASE,
)
LOGIN_LOCKED_RE = re.compile(
    r"too many failed login|locked out|\b(?:account|user(?:name)?|login)\b.{0,40}\blocked\b",
    re.IGNORECASE,
)
# One such line in the current generation stops the gateway and latches the halt.
HALT_PATTERNS = (
    (LOGIN_REJECTED_RE, "the login was rejected"),
    (LOGIN_LOCKED_RE, "the login is locked or had too many failed attempts"),
    (TWOFA_RE, "the login asks for a second factor"),
    (TOKEN_RESUME_RE, "the gateway resumed a saved login token instead of a full login"),
)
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

# Named failure classes for the journal only; HALT_PATTERNS decides about halts.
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

# Bound memory of login observation. Transport flood is scanned and dropped,
# never stored. Overflow/timeout/failure is unknown and never permits a start.
LOG_SCAN_MAX_BYTES = 4 * 1024 * 1024
LOG_SCAN_MAX_LINES = 50_000
LOG_KEEP_MAX_LINES = 128
LOG_KEEP_MAX_BYTES = 32 * 1024
LOG_RAW_BUF_MAX_BYTES = 64 * 1024
LOG_COLLECT_TIMEOUT_SEC = 15
# Do not rescan from container start every cycle — old socat volume would
# overflow a healthy long-lived generation into permanent probe_unknown.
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
    pusher: PusherView | None = None
    operator_clear: bool = False
    manual_request: bool = False
    clock_ok: bool = False
    logs_read: bool = False
    probe_unknown: bool = False
    probe_reason: str | None = None
    container_generation: str | None = None
    container_absent: bool = False
    auth_failure_class: str | None = None
    login_problem: str | None = None
    full_auth: bool = False


@dataclass
class SupervisorState:
    """Days are New York dates. A day field is only ever moved forward, never refunded."""

    phase: str = PHASE_PLANNED_OFF
    auto_day: str | None = None
    manual_day: str | None = None
    halt_day: str | None = None
    halt_reason: str | None = None
    last_start_at: float | None = None
    run_until: float | None = None
    generation: str | None = None
    login_completed: bool = False
    full_auth: bool = False
    logs_from: float | None = None
    last_healthy_at: float | None = None
    unhealthy_since: float | None = None
    last_alert_status: str = "not-configured"
    corrupt: bool = False

    def to_dict(self) -> dict:
        return {"version": STATE_VERSION, **asdict(self)}

    @classmethod
    def from_dict(cls, raw: object) -> "SupervisorState":
        """Anything unexpected is corrupt, and a corrupt state never starts the gateway."""
        def valid(name: str, value: object) -> bool:
            if name in ("login_completed", "full_auth", "corrupt"):
                return type(value) is bool
            if name in ("phase", "last_alert_status"):
                return isinstance(value, str)
            if value is None:
                return True
            if name in ("halt_reason", "generation"):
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
    # A failure of the supervisor or of a request, as opposed to a gateway state.
    failed: bool = False
    notes: list[str] = field(default_factory=list)


def _opt_float(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def format_container_generation(container_id: str, start_ticks: int) -> str:
    return f"{container_id}:{start_ticks}"


def parse_docker_ps_id_status(stdout: str) -> tuple[str | None, str]:
    """ID + Status from docker ps. Status is Up/Exited only — never a start epoch."""
    line = (stdout or "").strip().splitlines()[0] if stdout and stdout.strip() else ""
    if not line:
        return None, ""
    if "\t" in line:
        container_id, _, status = line.partition("\t")
        return (container_id.strip() or None), status.strip()
    return None, line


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


def login_problem(log_text: str, present_files: list[str]) -> str | None:
    """Why this login must not be repeated, value-free. Later success lines do not cancel it."""
    bodies = [log_line_body(line) for line in (log_text or "").splitlines()]
    for regex, reason in HALT_PATTERNS:
        if any(regex.search(body) for body in bodies):
            return reason
    names = [Path(item).name.lower() for item in present_files]
    if any(mark in name for name in names for mark in ("fullauthrequired", "twofa", "2fa")):
        return "the login asks for a second factor"
    return None


def login_state_from_log(log_text: str) -> str:
    last = LOGIN_UNKNOWN
    for line in (log_text or "").splitlines():
        for regex, state in LINE_LOGIN_PATTERNS:
            if regex.search(line):
                last = state
                break
    return last


def log_line_body(raw: str) -> str:
    match = DOCKER_TS_RE.match((raw or "").strip())
    return match.group(2) if match else (raw or "").strip()


def log_line_in_generation(raw: str, started_at: float | None) -> bool:
    if not raw or started_at is None:
        return False
    match = DOCKER_TS_RE.match(raw.strip())
    if not match:
        return False
    observed = parse_iso_seconds(match.group(1))
    return observed is not None and observed >= started_at


def meaningful_auth_event_line(raw: str) -> bool:
    """Login/2FA/named-failure only. Transport flood (socat) is not an event."""
    body = log_line_body(raw)
    if not body:
        return False
    if FULL_AUTH_RE.search(body) or any(regex.search(body) for regex, _reason in HALT_PATTERNS):
        return True
    for regex, _state in LINE_LOGIN_PATTERNS:
        if regex.search(body):
            return True
    for _name, regex in AUTH_FAILURE_CLASSES:
        if regex.search(body):
            return True
    return False


def classify_auth_failure(log_text: str) -> str | None:
    """Last named failure class in chronological kept events. Never raw text."""
    last = None
    for line in (log_text or "").splitlines():
        body = log_line_body(line)
        for name, regex in AUTH_FAILURE_CLASSES:
            if regex.search(body):
                last = name
                break
    return last


def docker_since_stamp(started_at: float) -> str:
    return datetime.fromtimestamp(started_at, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def login_logs_since(started_at: float | None, logs_from: float | None, now: float) -> float:
    """From the last complete read, else a recent window; never before this generation's start."""
    return max(started_at or 0.0, now - LOG_LOOKBACK_SEC if logs_from is None else logs_from)


def docker_login_logs_argv(cfg: Config, since_at: float) -> list[str]:
    """Bounded --since window. Never --tail/--follow (hide or unbounded-follow)."""
    return [
        cfg.docker_bin,
        "logs",
        "--timestamps",
        "--since",
        docker_since_stamp(since_at),
        cfg.container_name,
    ]


@dataclass(frozen=True)
class LogCollectResult:
    kind: str
    text: str = ""
    auth_failure_class: str | None = None
    scanned_lines: int = 0
    kept_lines: int = 0


def collect_meaningful_events_from_lines(
    lines: Iterable[str],
    started_at: float | None,
    *,
    deadline: float | None = None,
    now_fn: Callable[[], float] = time.monotonic,
    max_scan_bytes: int = LOG_SCAN_MAX_BYTES,
    max_scan_lines: int = LOG_SCAN_MAX_LINES,
    max_keep_lines: int = LOG_KEEP_MAX_LINES,
    max_keep_bytes: int = LOG_KEEP_MAX_BYTES,
) -> LogCollectResult:
    """Keep current-generation login/2FA/failure events only. Bound scan and memory.

    Truncation is kind=overflow/timeout with empty text so callers cannot act
    on a partial chronology. Previous-generation and untimestamped lines drop.
    """
    if started_at is None:
        return LogCollectResult(kind="ok", text="")
    kept: list[str] = []
    keep_bytes = 0
    scan_bytes = 0
    scan_lines = 0
    for raw_line in lines:
        if deadline is not None and now_fn() >= deadline:
            return LogCollectResult(kind="timeout")
        line = raw_line if isinstance(raw_line, str) else str(raw_line)
        scan_lines += 1
        scan_bytes += len(line.encode("utf-8", "replace"))
        if scan_lines > max_scan_lines or scan_bytes > max_scan_bytes:
            return LogCollectResult(kind="overflow")
        raw = line.strip()
        if not raw or not log_line_in_generation(raw, started_at):
            continue
        if not meaningful_auth_event_line(raw):
            continue
        encoded = len(raw.encode("utf-8", "replace"))
        if len(kept) >= max_keep_lines or keep_bytes + encoded > max_keep_bytes:
            return LogCollectResult(kind="overflow")
        kept.append(raw)
        keep_bytes += encoded
    kept.sort(key=_log_line_sort_key)
    text = "\n".join(kept)
    return LogCollectResult(
        kind="ok",
        text=text,
        auth_failure_class=classify_auth_failure(text),
        scanned_lines=scan_lines,
        kept_lines=len(kept),
    )


def _log_line_sort_key(raw: str) -> float:
    match = DOCKER_TS_RE.match((raw or "").strip())
    if not match:
        return 0.0
    observed = parse_iso_seconds(match.group(1))
    return observed if observed is not None else 0.0


class CollectBoundExceeded(Exception):
    """Raw read exceeded byte/line caps before a complete chronology existed."""


class CollectReadFailed(Exception):
    """select/os.read failed; chronology is partial and must not be used."""


def classify_docker_client_error_line(line: str) -> str | None:
    lowered = (line or "").lower()
    if "permission denied" in lowered or "eacces" in lowered or "eperm" in lowered:
        return "permission"
    return None


class _BoundedLineDecoder:
    """Incomplete-line buffer is capped during raw read, not after yield."""

    def __init__(self, raw_bytes: list[int], max_buf_bytes: int, max_raw_bytes: int) -> None:
        self.buf = ""
        self.raw_bytes = raw_bytes
        self.max_buf_bytes = max_buf_bytes
        self.max_raw_bytes = max_raw_bytes

    def feed(self, chunk: bytes) -> list[str]:
        if not chunk:
            return self.flush()
        self.raw_bytes[0] += len(chunk)
        if self.raw_bytes[0] > self.max_raw_bytes:
            raise CollectBoundExceeded
        self.buf += chunk.decode("utf-8", "replace")
        lines: list[str] = []
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            lines.append(line + "\n")
        if len(self.buf.encode("utf-8", "replace")) > self.max_buf_bytes:
            raise CollectBoundExceeded
        return lines

    def flush(self) -> list[str]:
        if not self.buf:
            return []
        if len(self.buf.encode("utf-8", "replace")) > self.max_buf_bytes:
            raise CollectBoundExceeded
        leftover = self.buf
        self.buf = ""
        return [leftover]


def _iter_multiplexed_log_lines(
    stdout_fd: int,
    stderr_fd: int | None,
    deadline: float,
    *,
    client_kinds: list[str] | None = None,
    max_chunk: int = 8192,
    max_buf_bytes: int = LOG_RAW_BUF_MAX_BYTES,
    max_raw_bytes: int = LOG_SCAN_MAX_BYTES,
    max_lines: int = LOG_SCAN_MAX_LINES,
):
    """Drain stdout and stderr together. Cap incomplete buffers during os.read."""
    raw_bytes = [0]
    decoders = {stdout_fd: _BoundedLineDecoder(raw_bytes, max_buf_bytes, max_raw_bytes)}
    if stderr_fd is not None:
        decoders[stderr_fd] = _BoundedLineDecoder(raw_bytes, max_buf_bytes, max_raw_bytes)
    open_fds = set(decoders)
    yielded = 0

    def emit(fd: int, lines: list[str]):
        nonlocal yielded
        for line in lines:
            if stderr_fd is not None and fd == stderr_fd and not DOCKER_TS_RE.match(line.strip()):
                kind = classify_docker_client_error_line(line)
                if kind and client_kinds is not None:
                    client_kinds.append(kind)
                continue
            yielded += 1
            if yielded > max_lines:
                raise CollectBoundExceeded
            yield line

    while open_fds:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        try:
            ready, _, _ = select.select(list(open_fds), [], [], remaining)
        except (ValueError, OSError) as error:
            raise CollectReadFailed("select failed") from error
        if not ready:
            raise TimeoutError
        for fd in ready:
            try:
                chunk = os.read(fd, max_chunk)
            except OSError as error:
                raise CollectReadFailed("os.read failed") from error
            decoder = decoders[fd]
            if not chunk:
                yield from emit(fd, decoder.flush())
                open_fds.discard(fd)
                continue
            yield from emit(fd, decoder.feed(chunk))


def _iter_fd_lines(
    fd: int,
    deadline: float,
    max_chunk: int = 8192,
    max_buf_bytes: int = LOG_RAW_BUF_MAX_BYTES,
    max_raw_bytes: int = LOG_SCAN_MAX_BYTES,
):
    yield from _iter_multiplexed_log_lines(
        fd,
        None,
        deadline,
        max_chunk=max_chunk,
        max_buf_bytes=max_buf_bytes,
        max_raw_bytes=max_raw_bytes,
    )


def _reap_docker_logs(proc: subprocess.Popen, *, kill: bool = False) -> None:
    try:
        if kill and proc.poll() is None:
            proc.kill()
        if proc.poll() is None:
            proc.wait(timeout=1)
    except Exception:
        pass
    for stream in (proc.stdout, proc.stderr):
        if stream is None:
            continue
        try:
            stream.close()
        except Exception:
            pass


def _kill_process(proc: subprocess.Popen) -> None:
    _reap_docker_logs(proc, kill=True)


def observe_login_logs(cfg: Config, since_at: float) -> LogCollectResult:
    """Stream docker logs; retain only bounded meaningful events from since_at on."""
    argv = docker_login_logs_argv(cfg, since_at)
    deadline = time.monotonic() + LOG_COLLECT_TIMEOUT_SEC
    try:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except PermissionError:
        return LogCollectResult(kind="permission")
    except OSError as error:
        if getattr(error, "errno", None) in {13, 1}:
            return LogCollectResult(kind="permission")
        return LogCollectResult(kind="nonzero")
    if proc.stdout is None:
        _reap_docker_logs(proc, kill=True)
        return LogCollectResult(kind="nonzero")
    client_kinds: list[str] = []
    stderr_fd = proc.stderr.fileno() if proc.stderr is not None else None
    kill = True
    try:
        try:
            result = collect_meaningful_events_from_lines(
                _iter_multiplexed_log_lines(
                    proc.stdout.fileno(),
                    stderr_fd,
                    deadline,
                    client_kinds=client_kinds,
                ),
                since_at,
                deadline=deadline,
            )
        except TimeoutError:
            return LogCollectResult(kind="timeout")
        except CollectBoundExceeded:
            return LogCollectResult(kind="overflow")
        except CollectReadFailed:
            return LogCollectResult(kind="nonzero")
        if result.kind != "ok":
            return result
        try:
            proc.wait(timeout=max(0.05, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            return LogCollectResult(kind="timeout")
        if proc.returncode not in (0, None):
            if "permission" in client_kinds:
                return LogCollectResult(kind="permission")
            return LogCollectResult(kind="nonzero")
        kill = False
        return result
    finally:
        _reap_docker_logs(proc, kill=kill)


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


def decide(obs: Observation, state: SupervisorState, cfg: Config) -> Decision:
    persist = replace(state)
    schedule = schedule_at(obs.now, cfg.weekend_off)
    day = schedule.day if schedule else None
    running = obs.container_running
    notes = [f"auth-class:{obs.auth_failure_class}"] if obs.auth_failure_class else []

    def verdict(phase: str, reason: str, action: str = ACTION_NONE, **extra) -> Decision:
        persist.phase = phase
        if phase == PHASE_API_READY or (phase == PHASE_PLANNED_OFF and action == ACTION_NONE):
            persist.unhealthy_since = None
        elif persist.unhealthy_since is None:
            persist.unhealthy_since = obs.now
        if obs.manual_request and action != ACTION_START:
            extra["failed"] = True
            notes.append("manual-start-refused")
            reason += (
                "; manual start refused: it needs a stopped gateway, a synchronised clock and no halt, "
                "and today no earlier manual start and no rejected or unclear login"
            )
        return Decision(phase, action, reason, persist, schedule, notes=notes, **extra)

    def latch(reason: str) -> None:
        persist.halt_reason = persist.halt_reason or reason
        persist.halt_day = day or persist.halt_day

    cleared = obs.operator_clear and schedule is not None and (obs.clock_ok or not persist.corrupt)
    if obs.operator_clear:
        notes.append("operator-clear" if cleared else "operator-clear-refused")
    if cleared:
        if persist.corrupt:
            # What was spent or rejected today is unknown, so today counts as used.
            persist = SupervisorState(auto_day=day, halt_day=day)
        persist.halt_reason = None
        persist.logs_from = obs.now
        persist.unhealthy_since = None
    elif obs.logs_read:
        # One minute of overlap covers log lines still on their way when they were read.
        persist.logs_from = max(persist.logs_from or 0.0, obs.now - 60)

    if obs.container_generation and obs.container_generation != persist.generation:
        persist.generation = obs.container_generation
        persist.login_completed = persist.full_auth = False
    persist.login_completed = persist.login_completed or obs.login_state == LOGIN_LOGGED_IN
    persist.full_auth = persist.full_auth or obs.full_auth

    # A clear covers what the stopped gateway logged, never what a running one shows.
    if obs.login_problem and not (cleared and running is False):
        latch(obs.login_problem)

    closed = (
        schedule is not None
        and not schedule.open
        and not (running is not False and obs.now < (persist.run_until or 0.0))
    )
    stop_if_needed = ACTION_NONE if running is False else ACTION_STOP
    if persist.halt_reason:
        return verdict(PHASE_HALTED, persist.halt_reason, stop_if_needed)
    if persist.corrupt:
        return verdict(
            PHASE_HALTED,
            "supervisor state missing or unreadable; nothing starts before an operator clear",
            stop_if_needed if closed else ACTION_NONE,
        )

    # A gateway that already runs at the opening uses the day's automatic start.
    if schedule and schedule.open and running and (persist.auto_day or "") < day:
        persist.auto_day = day
    auto_due = schedule is not None and schedule.morning and (persist.auto_day or "") < day
    if schedule and running is False and not obs.probe_unknown and obs.clock_ok:
        if auto_due:
            return verdict(PHASE_STARTING, "planned start", ACTION_START, start_kind="auto")
        # A container that vanished took its login log with it: unclear.
        unclear = obs.container_absent and persist.generation is not None and not closed
        if obs.manual_request and not unclear and max(persist.manual_day or "", persist.halt_day or "") < day:
            return verdict(PHASE_STARTING, "manual start", ACTION_START, start_kind="manual")

    if closed:
        return verdict(PHASE_PLANNED_OFF, "planned off time", stop_if_needed)
    if obs.probe_unknown:
        # Docker can refuse an exec in the first seconds; keep watching a fresh start.
        fresh = persist.last_start_at is not None and obs.now - persist.last_start_at < cfg.startup_grace_sec
        return verdict(
            PHASE_STARTING if fresh and running is not False else PHASE_OUTAGE,
            obs.probe_reason or "docker probe unknown",
        )
    if session_healthy(obs, cfg):
        persist.login_completed = True
        persist.last_healthy_at = obs.now
        if not persist.full_auth:
            notes.append("full-authentication-line-missing")
        return verdict(PHASE_API_READY, "paper API 4002 listening and recent pusher publish reports gateway true")
    if running and in_startup_grace(obs, cfg):
        return verdict(PHASE_STARTING, "ib-gateway is inside its startup time")
    if running:
        own = persist.last_start_at is not None and (obs.container_started_at or 0.0) >= persist.last_start_at - 5
        if own and not persist.login_completed and not obs.api_listening:
            latch("the login did not complete within the startup time")
            return verdict(PHASE_HALTED, persist.halt_reason, ACTION_STOP)
        if not obs.api_listening:
            reason = "paper API 4002 is not listening"
        elif obs.pusher is None or not pusher_publish_is_current(obs, cfg):
            reason = "API 4002 listening without a recent pusher publish"
        else:
            reason = "API 4002 listening but the recent pusher publish reports gateway false"
    elif schedule is None:
        reason = "time zone data is missing; not starting"
    elif auto_due:
        reason = "the clock is not synchronised; not starting"
    else:
        reason = "ib-gateway is not running and today's automatic start is used or over"
    return verdict(PHASE_OUTAGE, reason)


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


def stop_gateway(cfg: Config) -> bool | None:
    """Clean, bounded stop. True only when Docker confirms it, None when that is unknown."""
    docker_command(cfg, ["stop", "-t", str(STOP_TIMEOUT_SEC), cfg.container_name], timeout=STOP_TIMEOUT_SEC + 30)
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
    """Last checks, under the compose lock and before anything is reserved."""
    if probe_container(cfg).running is not False:
        return "ib-gateway is not confirmed stopped"
    problem = password_file_problem(cfg.password_file, cfg.gateway_uid)
    if problem:
        return problem
    try:
        remove_login_tokens(cfg.settings_dir)
    except OSError as error:
        return f"saved login tokens could not be removed ({type(error).__name__})"
    return None


def execute_reserved_start(
    cfg: Config,
    decision: Decision,
    now: float,
    starter: Callable[[Config], int],
    locker: Callable[[], object] | None = None,
    unlocker: Callable[[object], None] | None = None,
    dir_sync: Callable[[str], None] | None = None,
) -> str | None:
    """Hold the managed lock, reserve the day (fsync file and directory), THEN start.

    Returns why the gateway did not start. Before the reservation nothing is
    spent; after it a failure, timeout or crash never gives the day back.
    """
    held = (locker or (lambda: acquire_compose_lock(cfg.compose_lock)))()
    if not held:
        return "the managed compose lock is busy"
    try:
        blocker = start_blocker(cfg)
        if blocker:
            return blocker
        persist, schedule = decision.persist, decision.schedule
        if decision.start_kind == "auto":
            persist.auto_day = schedule.day
        else:
            persist.manual_day = schedule.day
        persist.run_until = schedule.next_stop
        persist.last_start_at = persist.logs_from = now
        persist.generation = None
        persist.login_completed = persist.full_auth = False
        save_supervisor_state(cfg.state_path, persist, dir_sync=dir_sync)
        return "the start command failed; this start is spent" if starter(cfg) != 0 else None
    finally:
        (unlocker or release_compose_lock)(held)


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


def write_status(path: str, decision: Decision, now: float) -> None:
    """World-readable state for other services. No private data, and never worth a failed run."""
    payload = {
        "state": decision.phase,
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


def run_cycle(
    obs: Observation,
    cfg: Config,
    state: SupervisorState | None = None,
    sender: engine.Sender | None = None,
    starter: Callable[[Config], int] | None = None,
    stopper: Callable[[Config], bool | None] | None = None,
    locker: Callable[[], object] | None = None,
    unlocker: Callable[[object], None] | None = None,
    notification_senders: dict[str, engine.Sender] | None = None,
) -> tuple[Decision, int]:
    previous = state or SupervisorState(corrupt=True)
    decision = decide(obs, previous, cfg)
    persist = decision.persist
    still_running = False
    new_halt = decision.phase == PHASE_HALTED and previous.phase != PHASE_HALTED
    if new_halt and disabled_alert_reason(cfg) is None:
        # Close the earlier incident first: a halt pages even when an outage or
        # a halt that was cleared since is still announced.
        from notification_state import retire_notifications

        retire_notifications(cfg.alert_state_path, obs.now, "superseded")

    if decision.action == ACTION_START:
        problem = execute_reserved_start(
            cfg, decision, obs.now, starter or apply_compose_start, locker=locker, unlocker=unlocker
        )
        if problem:
            decision.phase = persist.phase = PHASE_OUTAGE if decision.schedule.open else PHASE_PLANNED_OFF
            decision.reason += f" did not happen: {problem}"
            decision.failed = decision.start_kind == "manual"
    elif decision.action == ACTION_STOP:
        # The latch must be on disk before the stop, which can take a minute.
        save_supervisor_state(cfg.state_path, persist)
        stopped = (stopper or stop_gateway)(cfg)
        still_running = stopped is False
        if stopped:
            persist.generation = None
            if decision.phase == PHASE_PLANNED_OFF:
                persist.unhealthy_since = None
        else:
            decision.reason += (
                "; ib-gateway is STILL RUNNING after the stop" if still_running
                else "; the stop of ib-gateway could not be confirmed"
            )
            if decision.phase == PHASE_PLANNED_OFF:
                decision.phase = persist.phase = PHASE_OUTAGE
            else:
                decision.failed = True

    # Before any message: a failed delivery must not lose the halt or the budget.
    save_supervisor_state(cfg.state_path, persist)
    write_status(cfg.status_path, decision, obs.now)

    exit_code = engine.EXIT_PROBLEMS if decision.failed or persist.corrupt else engine.EXIT_CLEAN
    if decision.phase in (PHASE_PLANNED_OFF, PHASE_STARTING):
        return decision, exit_code

    age = obs.now - persist.unhealthy_since if persist.unhealthy_since is not None else 0.0
    eligible = decision.phase == PHASE_HALTED or still_running or (
        decision.phase == PHASE_OUTAGE and age >= ALERT_THRESHOLD_SEC
    )
    if decision.phase == PHASE_OUTAGE and eligible:
        exit_code = engine.EXIT_PROBLEMS
    delivery, persist.last_alert_status = notify(
        obs, cfg, decision, eligible, sender, notification_senders
    )
    save_supervisor_state(cfg.state_path, persist)
    # A halt that has been paged is not a failed unit: hausnetz deploys refuse a
    # host with failed units. A halt that nobody was told about is one.
    if decision.phase == PHASE_HALTED and persist.last_alert_status.startswith("not-sent:"):
        exit_code = engine.EXIT_PROBLEMS
    return decision, delivery if delivery == engine.EXIT_UNDELIVERED else exit_code


def notify(
    obs: Observation,
    cfg: Config,
    decision: Decision,
    eligible: bool,
    sender: engine.Sender | None,
    notification_senders: dict[str, engine.Sender] | None,
) -> tuple[int, str]:
    """Announce or clear through the declared adapter; return (engine exit, alert status)."""
    ready = decision.phase == PHASE_API_READY
    # Unknown probes preserve an announced outage and only page once sustained.
    health = True if ready else (None if obs.probe_unknown and not eligible else False)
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
            follow_up = "It stays off until an operator clear; IB-GATEWAY.md says who decides that."
        else:
            follow_up = f"It is not restarted during the day. Next planned opening: {next_opening(decision) or 'unknown'}."
        notice = f"Paper Gateway is unavailable: {decision.reason}. {follow_up} Paper trading only."
        senders = notification_senders if notification_senders is not None else declared_senders(
            cfg.notification_config, cfg.docker_bin, cfg.aeon_notification_key_file,
        )
        delivery = run_notifications(
            str(Path(cfg.alert_state_path).with_suffix(".channels")), obs.now,
            health, eligible, notice, senders,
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

    blocker = resolve_alert_blocker(cfg)
    if blocker is None and sender is None:
        blocker = "alert enabled but no sender wired; refusing to invent an endpoint"
    if blocker is not None:
        print("warning: configured alert adapter unavailable; reason=sender-unavailable")
        return engine.EXIT_UNDELIVERED, "undelivered"

    problems = [engine.Problem(PROBLEM_KEY, _alert_text(obs, decision.reason))] if eligible else []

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
    container_id: str | None = None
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
            "{{.ID}}\t{{.Status}}",
        ],
    )
    if ps.kind != "ok":
        return ContainerProbe(None, reason=f"docker ps {ps.kind}")
    container_id, status = parse_docker_ps_id_status(ps.stdout)
    lowered = status.lower()
    if not status:
        return ContainerProbe(False, absent=True)
    if lowered.startswith("up"):
        return ContainerProbe(True, container_id)
    if lowered.startswith(("exited", "created", "dead")):
        return ContainerProbe(False, container_id)
    return ContainerProbe(None, reason=f"docker ps status {status!r} is not a confirmed running/stopped state")


def observe_runtime(cfg: Config, state: SupervisorState, now: float | None = None) -> Observation:
    stamp = now if now is not None else time.time()
    container = probe_container(cfg)
    seen = Observation(
        now=stamp,
        container_running=container.running,
        container_absent=container.absent,
        clock_ok=clock_synchronised(),
        probe_unknown=container.running is None,
        probe_reason=container.reason,
    )
    if container.running is None or container.absent:
        return seen
    unknown: list[str] = []
    started_at = None
    file_names: list[str] = []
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
        if ticks is not None and boot is not None and container.container_id:
            started_at = start_epoch_from_proc(boot, ticks)
            seen = replace(
                seen,
                container_started_at=started_at,
                container_generation=format_container_generation(container.container_id, ticks),
            )
        else:
            unknown.append("container start time unreadable")
        files = inside(
            "find /home/ibgateway /opt/ibc /tmp -maxdepth 3 "
            "\\( -iname '*fullauthrequired*' -o -iname '*twofa*' \\) "
            "2>/dev/null | sed 's|.*/||'",
        )
        if files.kind == "ok":
            file_names = [line.strip() for line in files.stdout.splitlines() if line.strip()]
    # Also for a stopped container: its last lines say whether the login was rejected.
    logs = observe_login_logs(cfg, login_logs_since(started_at, state.logs_from, stamp))
    if logs.kind != "ok":
        unknown.append(f"docker login-log {logs.kind}")
    pusher_logs = docker_command(
        cfg, ["logs", "--timestamps", "--since", "20m", "--tail", "80", cfg.pusher_container]
    )
    return replace(
        seen,
        logs_read=logs.kind == "ok",
        probe_unknown=bool(unknown),
        probe_reason="; ".join(unknown) or None,
        login_state=login_state_from_log(logs.text),
        auth_failure_class=logs.auth_failure_class,
        login_problem=login_problem(logs.text, file_names),
        full_auth=bool(FULL_AUTH_RE.search(logs.text)),
        pusher=parse_pusher_published_state(pusher_logs.stdout) if pusher_logs.kind == "ok" else None,
    )


def consume_request(path: str, max_age_sec: float | None = None) -> bool:
    """Take an operator's request file once. An old request is dropped, never acted on."""
    target = Path(path)
    try:
        age = time.time() - target.lstat().st_mtime
        target.unlink()
    except FileNotFoundError:
        return False
    return max_age_sec is None or 0 <= age <= max_age_sec


def main() -> int:
    cfg = config_from_env()
    Path(cfg.state_path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    clear = consume_request(cfg.operator_clear_path)
    manual = consume_request(cfg.manual_start_path, MANUAL_REQUEST_MAX_AGE_SEC)
    state = load_supervisor_state(cfg.state_path)
    sender, _blocker = construct_declared_sender(cfg)
    while True:
        obs = replace(observe_runtime(cfg, state), operator_clear=clear, manual_request=manual)
        decision, code = run_cycle(obs, cfg, state, sender=sender)
        # Watch a login until it is decided, at most the startup time: after a
        # rejection IBC can submit the password again within seconds, long
        # before the next timer run.
        if decision.phase != PHASE_STARTING or decision.failed:
            break
        clear = manual = False
        state = decision.persist
        time.sleep(5)
    persist = decision.persist
    summary = {
        "phase": decision.phase,
        "action": decision.action,
        "reason": decision.reason,
        "next_opening": next_opening(decision),
        "auto_day": persist.auto_day,
        "manual_day": persist.manual_day,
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
