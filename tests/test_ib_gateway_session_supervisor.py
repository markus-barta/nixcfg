"""Focused tests for the paper IB Gateway session supervisor — HOSTD-58."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
ENGINE_DIR = REPO / "modules" / "shared" / "fleet-alerts"
SCRIPT = REPO / "modules" / "ib-gateway-session" / "supervisor.py"

sys.path.insert(0, str(ENGINE_DIR))
SPEC = importlib.util.spec_from_file_location("ib_gateway_session", SCRIPT)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("unable to load ib-gateway session supervisor")
sup = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = sup
SPEC.loader.exec_module(sup)

# Thursday 2026-05-28, 18:26 Vienna and 12:26 New York: open, and past the automatic start.
NOW = 1_779_985_600.0
TODAY = "2026-05-28"
# Same shape as tests/test_fleet_alerts_engine.py — tests only, never the helper.
FAKE_SHOUTRRR = "telegram://12345:AAbb--cc_ddeeffgghhiijj@telegram?chats=-100123"
PROC_RELAY_ONLY = """
  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000:0FA4 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1
"""
PROC_API_AND_RELAY = PROC_RELAY_ONLY + "\n   1: 00000000:0FA2 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 2\n"
PROC_TIME_WAIT_AND_REMOTE = """
  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000:0FA4 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1
   1: 00000000:0FA2 0100007F:1234 06 00000000:00000000 00:00000000 00000000     0        0 2
   2: 0100007F:1234 00000000:0FA2 0A 00000000:00000000 00:00000000 00000000     0        0 3
"""
HISTORY = json.dumps(
    {
        "identities": ["fill-1"],
        "coverageDay": "2026-09-10",
        "generatedAt": "2026-09-12T03:48:00+02:00",
        "historyBasis": "joel.stage0-keep-excluded.v1",
    }
)
PUSH_DOWN = json.dumps(
    {
        "ok": True,
        "status": 200,
        "equity": 1234.5,
        "generatedAt": "2026-09-12T03:48:00+02:00",
        "gateway": False,
        "lastError": "broker upstream_lost (code 2110)",
    }
)
PUSH_UP = json.dumps(
    {
        "ok": True,
        "status": 200,
        "equity": 1234.5,
        "generatedAt": "2026-09-12T03:48:00+02:00",
        "gateway": True,
    }
)


def cfg(directory: Path, **overrides) -> sup.Config:
    values = dict(
        state_path=str(directory / "supervisor.json"),
        alert_state_path=str(directory / "alerts.json"),
        operator_clear_path=str(directory / "operator-clear"),
        manual_start_path=str(directory / "manual-start"),
        status_path=str(directory / "status.json"),
        compose_lock=str(directory / "compose-hsb0.lock"),
        compose_file="/etc/compose/hsb0/docker-compose.yml",
        compose_project="docker",
        compose_project_dir="/home/mba/Code/nixcfg/hosts/hsb0/docker",
        compose_bin="docker-compose",
        flock_bin="flock",
        alert_enable=False,
        alert_transport="none",
    )
    values.update(overrides)
    return sup.Config(**values)


def alert_ready_cfg(directory: Path, **overrides) -> sup.Config:
    env_path = directory / "watchtower.env"
    env_path.write_text(f"WATCHTOWER_NOTIFICATION_URL={FAKE_SHOUTRRR}\n", encoding="utf-8")
    return cfg(
        directory,
        alert_enable=True,
        alert_transport="shoutrrr",
        notification_env=str(env_path),
        **overrides,
    )


def obs(**overrides) -> sup.Observation:
    values = dict(
        now=NOW,
        container_running=True,
        container_started_at=NOW - 3 * 3600,
        relay_open=True,
        api_listening=False,
        login_state=sup.LOGIN_LOGGED_OUT,
        clock_ok=True,
        logs_read=True,
    )
    values.update(overrides)
    return sup.Observation(**values)


def state(**overrides) -> sup.SupervisorState:
    """A normal day: today's automatic start is used."""
    return sup.SupervisorState(**{"auto_day": TODAY, **overrides})


def fake_proc1_stat(start_ticks: int = 424242) -> str:
    after = ["S", "0", "1", "1", "0", "-1", "1077936192"] + ["0"] * 12
    after.append(str(start_ticks))
    return "1 (tini) " + " ".join(after) + "\n"


def pusher(
    *,
    gateway: bool,
    generated: str = "2026-09-12T03:48:00+02:00",
    observed_at: float | None = NOW,
    observed_at_raw: str | None = "2026-05-25T12:26:40.000000Z",
) -> sup.PusherView:
    return sup.PusherView(
        gateway=gateway,
        generated_at=sup.parse_iso_seconds(generated),
        generated_at_raw=generated,
        source="live_push_log",
        last_error=None if gateway else "broker upstream_lost (code 2110)",
        observed_at=observed_at,
        observed_at_raw=observed_at_raw,
    )


class ParseHelpers(unittest.TestCase):
    def test_relay_open_api_absent_from_proc_net(self) -> None:
        ports = sup.parse_listening_ports(PROC_RELAY_ONLY)
        self.assertIn(4004, ports)
        self.assertNotIn(4002, ports)

    def test_api_and_relay_listen(self) -> None:
        ports = sup.parse_listening_ports(PROC_API_AND_RELAY)
        self.assertEqual({4002, 4004}, ports)

    def test_time_wait_and_remote_0fa2_are_not_listening(self) -> None:
        ports = sup.parse_listening_ports(PROC_TIME_WAIT_AND_REMOTE)
        self.assertIn(4004, ports)
        self.assertNotIn(4002, ports)

    def test_history_generated_at_is_rejected(self) -> None:
        self.assertIsNone(sup.parse_pusher_published_state(HISTORY))

    def test_live_push_line_is_accepted(self) -> None:
        view = sup.parse_pusher_published_state(PUSH_DOWN)
        self.assertIsNotNone(view)
        self.assertFalse(view.gateway)
        self.assertEqual(view.generated_at_raw, "2026-09-12T03:48:00+02:00")
        self.assertEqual(view.source, "live_push_log")
        self.assertIsNone(view.observed_at)

    def test_timestamped_quiet_book_keeps_still_generated_at(self) -> None:
        line = "2026-05-25T12:26:40.000000Z " + PUSH_UP
        view = sup.parse_pusher_published_state(line)
        self.assertIsNotNone(view)
        self.assertTrue(view.gateway)
        self.assertEqual(view.generated_at_raw, "2026-09-12T03:48:00+02:00")
        self.assertEqual(view.observed_at_raw, "2026-05-25T12:26:40.000000Z")
        self.assertIsNotNone(view.observed_at)

    def test_generation_identity_is_id_and_startticks_not_rounded_age(self) -> None:
        ten = NOW - 10 * 60
        eleven = NOW - 11 * 60
        self.assertNotEqual(ten, eleven)
        self.assertEqual(
            sup.format_container_generation("deadbeef0123", 424242),
            sup.format_container_generation("deadbeef0123", 424242),
        )
        self.assertNotEqual(
            sup.format_container_generation("deadbeef0123", 424242),
            sup.format_container_generation("deadbeef0123", 424243),
        )
        self.assertNotEqual(
            sup.format_container_generation("deadbeef0123", 424242),
            sup.format_container_generation("cafef00d9999", 424242),
        )

    def test_parse_proc1_startticks_and_btime_epoch(self) -> None:
        stat = fake_proc1_stat(424242)
        self.assertEqual(sup.parse_proc1_startticks(stat), 424242)
        self.assertEqual(sup.parse_proc_btime("cpu 1\nbtime 1700000000\nintr 0\n"), 1700000000)
        self.assertEqual(
            sup.start_epoch_from_proc(1_700_000_000, 424242, ticks_per_sec=100),
            1_700_000_000 + 4242.42,
        )
        cid, status = sup.parse_docker_ps_id_status("deadbeef0123\tUp 10 minutes")
        self.assertEqual(cid, "deadbeef0123")
        self.assertEqual(status, "Up 10 minutes")
        cid11, status11 = sup.parse_docker_ps_id_status("deadbeef0123\tUp 11 minutes")
        self.assertEqual(cid11, cid)
        self.assertNotEqual(status, status11)

    def test_login_authenticating_is_not_2fa(self) -> None:
        text = "LOGGED_OUT\nAttempt2Authenticating"
        self.assertEqual(sup.login_state_from_log(text), sup.LOGIN_AUTHENTICATING)
        self.assertIsNone(sup.login_problem(text, []))

    def test_authenticating_then_login_completed_is_logged_in(self) -> None:
        text = "Authenticating\nLogin has completed"
        self.assertEqual(sup.login_state_from_log(text), sup.LOGIN_LOGGED_IN)
        self.assertIsNone(sup.login_problem(text, []))

    def test_fullauthrequired_file_is_second_factor_evidence(self) -> None:
        self.assertIn("second factor", sup.login_problem("Authenticating", ["fullauthrequired"]))
        self.assertIsNone(sup.login_problem("Authenticating", ["autorestart"]))

    def test_flood_beyond_tail_80_preserves_current_generation_login(self) -> None:
        started = 9200.0
        auth = "1970-01-01T02:46:40.000000Z Attempt 1 Authenticating\n"
        flood = [
            f"1970-01-01T02:46:41.{i:06d}Z socat[1] N opening connection from 127.0.0.1\n"
            for i in range(90)
        ]
        lines = [auth, *flood]
        naive_tail = "".join(lines[-80:])
        self.assertEqual(sup.login_state_from_log(naive_tail), sup.LOGIN_UNKNOWN)
        collected = sup.collect_meaningful_events_from_lines(lines, started)
        self.assertEqual(collected.kind, "ok")
        self.assertNotIn("socat", collected.text.lower())
        self.assertEqual(sup.login_state_from_log(collected.text), sup.LOGIN_AUTHENTICATING)
        self.assertGreater(collected.scanned_lines, 80)
        self.assertEqual(collected.kept_lines, 1)

    def test_collector_drops_previous_generation_stale_events(self) -> None:
        started = 9200.0
        lines = [
            "1970-01-01T00:16:40.000000Z 2FA challenge\n",
            "1970-01-01T00:16:41.000000Z Login has completed\n",
            "1970-01-01T02:46:40.000000Z Authenticating\n",
            "1970-01-01T02:46:41.000000Z socat[1] N opening connection\n",
        ]
        collected = sup.collect_meaningful_events_from_lines(lines, started)
        self.assertEqual(collected.kind, "ok")
        self.assertEqual(sup.login_state_from_log(collected.text), sup.LOGIN_AUTHENTICATING)
        self.assertIsNone(sup.login_problem(collected.text, []))
        self.assertIsNone(collected.auth_failure_class)

    def test_collector_timeout_or_overflow_is_unknown(self) -> None:
        started = 9200.0
        auth = "1970-01-01T02:46:40.000000Z Authenticating\n"
        timed_out = sup.collect_meaningful_events_from_lines(
            [auth],
            started,
            deadline=0.0,
            now_fn=lambda: 1.0,
        )
        self.assertEqual(timed_out.kind, "timeout")
        self.assertEqual(timed_out.text, "")
        overflow_scan = sup.collect_meaningful_events_from_lines(
            ["1970-01-01T02:46:40.000000Z socat flood\n"] * 5,
            started,
            max_scan_lines=3,
        )
        self.assertEqual(overflow_scan.kind, "overflow")
        self.assertEqual(overflow_scan.text, "")
        overflow_keep = sup.collect_meaningful_events_from_lines(
            [
                "1970-01-01T02:46:40.000000Z Authenticating\n",
                "1970-01-01T02:46:41.000000Z Authenticating\n",
                "1970-01-01T02:46:42.000000Z Authenticating\n",
            ],
            started,
            max_keep_lines=2,
        )
        self.assertEqual(overflow_keep.kind, "overflow")
        self.assertEqual(overflow_keep.text, "")

    def test_collector_preserves_real_login_chronology_despite_flood(self) -> None:
        started = 9200.0
        flood = ["1970-01-01T02:46:41.000000Z socat[1] N opening connection\n"] * 90
        lines = [
            "1970-01-01T02:46:40.000000Z Authenticating\n",
            *flood,
            "1970-01-01T02:47:40.000000Z Login has completed\n",
            *flood,
        ]
        self.assertEqual(sup.login_state_from_log("".join(lines[-80:])), sup.LOGIN_UNKNOWN)
        collected = sup.collect_meaningful_events_from_lines(lines, started)
        self.assertEqual(collected.kind, "ok")
        self.assertEqual(sup.login_state_from_log(collected.text), sup.LOGIN_LOGGED_IN)
        self.assertIsNone(sup.login_problem(collected.text, []))

    def test_auth_failure_classes_are_named_and_not_2fa(self) -> None:
        started = 9200.0
        cases = [
            (
                "1970-01-01T02:46:40.000000Z Authenticating\n"
                "1970-01-01T02:47:40.000000Z Connectivity between TWS and server is broken 2110\n",
                sup.AUTH_CLASS_UPSTREAM_UNAVAILABLE,
                sup.LOGIN_AUTHENTICATING,
            ),
            (
                "1970-01-01T02:46:40.000000Z session conflict: already logged in from another computer\n",
                sup.AUTH_CLASS_SESSION_CONFLICT,
                sup.LOGIN_UNKNOWN,
            ),
            (
                "1970-01-01T02:46:40.000000Z invalid username or password\n",
                sup.AUTH_CLASS_INVALID_CREDENTIALS,
                sup.LOGIN_LOGGED_OUT,
            ),
            (
                "1970-01-01T02:46:40.000000Z SSL handshake failed\n",
                sup.AUTH_CLASS_TLS,
                sup.LOGIN_UNKNOWN,
            ),
        ]
        for blob, expected_class, login in cases:
            collected = sup.collect_meaningful_events_from_lines(blob.splitlines(keepends=True), started)
            self.assertEqual(collected.kind, "ok", expected_class)
            self.assertEqual(collected.auth_failure_class, expected_class)
            self.assertEqual(sup.login_state_from_log(collected.text), login)
            rejected = expected_class == sup.AUTH_CLASS_INVALID_CREDENTIALS
            problem = sup.login_problem(collected.text, [])
            self.assertEqual(problem, "the login was rejected" if rejected else None)
            decision = sup.decide(
                obs(
                    auth_failure_class=expected_class,
                    login_problem=problem,
                    container_started_at=NOW - 60,
                    container_generation="deadbeef0123:424242",
                ),
                state(),
                cfg(Path(tempfile.mkdtemp())),
            )
            self.assertIn(f"auth-class:{expected_class}", decision.notes)
            self.assertEqual(decision.action, sup.ACTION_STOP if rejected else sup.ACTION_NONE)

    def test_login_log_argv_is_since_not_unbounded_tail(self) -> None:
        argv = sup.docker_login_logs_argv(cfg(Path(tempfile.mkdtemp())), 9200.0)
        self.assertNotIn("--tail", argv)
        self.assertNotIn("--follow", argv)
        self.assertIn("--since", argv)
        self.assertIn("--timestamps", argv)
        self.assertEqual(argv[-1], "ib-gateway")
        self.assertNotIn("80", argv)


class DecisionMatrix(unittest.TestCase):
    """Daytime: observe and report, never start or stop a gateway that lost its session."""

    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.cfg = cfg(self.dir)

    def assertObservedOnly(self, decision: sup.Decision, phase: str) -> None:
        self.assertEqual((decision.phase, decision.action), (phase, sup.ACTION_NONE), decision.reason)

    def test_daytime_failures_are_outages_without_any_action(self) -> None:
        started = NOW - 3 * 3600
        cases = [
            obs(),
            obs(api_listening=True, pusher=None),
            obs(api_listening=True, pusher=pusher(gateway=False)),
            obs(api_listening=True, pusher=pusher(gateway=True, observed_at=started - 30)),
            obs(api_listening=True, pusher=pusher(gateway=True), container_started_at=None),
            obs(container_running=False, api_listening=False, relay_open=False),
            obs(container_running=None, api_listening=None, probe_unknown=True, probe_reason="docker ps timeout"),
        ]
        for observation in cases:
            with self.subTest(observation=observation):
                decision = sup.decide(observation, state(last_healthy_at=NOW - 60), self.cfg)
                self.assertObservedOnly(decision, sup.PHASE_OUTAGE)
                self.assertEqual(decision.persist.unhealthy_since, NOW)
                self.assertFalse(decision.failed)

    def test_startup_grace_is_starting(self) -> None:
        for login in (sup.LOGIN_UNKNOWN, sup.LOGIN_AUTHENTICATING, sup.LOGIN_LOGGED_IN):
            decision = sup.decide(
                obs(container_started_at=NOW - 8 * 60, login_state=login), state(), self.cfg
            )
            self.assertObservedOnly(decision, sup.PHASE_STARTING)

    def test_exec_refused_right_after_a_start_keeps_watching(self) -> None:
        unknown = dict(api_listening=None, container_started_at=None, probe_unknown=True, probe_reason="docker exec")
        fresh = sup.decide(obs(**unknown), state(last_start_at=NOW - 5), self.cfg)
        self.assertObservedOnly(fresh, sup.PHASE_STARTING)
        late = sup.decide(obs(**unknown), state(last_start_at=NOW - 3600), self.cfg)
        self.assertObservedOnly(late, sup.PHASE_OUTAGE)
        exited = sup.decide(obs(**{**unknown, "container_running": False}), state(last_start_at=NOW - 5), self.cfg)
        self.assertObservedOnly(exited, sup.PHASE_OUTAGE)

    def test_quiet_book_still_generated_at_is_healthy_when_publish_is_current(self) -> None:
        decision = sup.decide(obs(api_listening=True, pusher=pusher(gateway=True)), state(), self.cfg)
        self.assertObservedOnly(decision, sup.PHASE_API_READY)
        self.assertIsNone(decision.persist.unhealthy_since)

    def test_missing_full_authentication_line_is_reported_not_stopped(self) -> None:
        healthy = obs(api_listening=True, pusher=pusher(gateway=True), container_generation="a:1")
        decision = sup.decide(healthy, state(), self.cfg)
        self.assertObservedOnly(decision, sup.PHASE_API_READY)
        self.assertIn("full-authentication-line-missing", decision.notes)
        # Seen once for this container it stays proven; a new container proves it again.
        seen = sup.decide(obs(**{**healthy.__dict__, "full_auth": True}), state(), self.cfg).persist
        self.assertNotIn("full-authentication-line-missing", sup.decide(healthy, seen, self.cfg).notes)
        other = obs(**{**healthy.__dict__, "container_generation": "b:2"})
        self.assertIn("full-authentication-line-missing", sup.decide(other, seen, self.cfg).notes)

    def test_unfinished_own_login_stops_after_the_startup_time(self) -> None:
        started = NOW - 13 * 60
        current = obs(container_started_at=started, login_state=sup.LOGIN_AUTHENTICATING)
        decision = sup.decide(current, state(last_start_at=started - 2), self.cfg)
        self.assertEqual((decision.phase, decision.action), (sup.PHASE_HALTED, sup.ACTION_STOP))
        self.assertNotIn("second factor", decision.reason)
        # A completed login, or a container this supervisor did not start, is only observed.
        for persist in (state(last_start_at=started - 2, login_completed=True), state()):
            self.assertObservedOnly(sup.decide(current, persist, self.cfg), sup.PHASE_OUTAGE)

    def test_start_argv_names_only_ib_gateway_without_a_profile_flag(self) -> None:
        argv = sup.compose_start_argv(self.cfg)
        self.assertEqual(argv[-5:], ["up", "-d", "--no-deps", "--force-recreate", "ib-gateway"])
        self.assertNotIn("--profile", argv)
        self.assertNotIn("--remove-orphans", argv)


class DockerProbes(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.cfg = cfg(self.dir)
        clock = mock.patch.object(sup, "clock_synchronised", return_value=True)
        clock.start()
        self.addCleanup(clock.stop)

    def test_docker_timeout_is_unknown(self) -> None:
        with mock.patch.object(
            sup.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired("docker", 15),
        ):
            result = sup.docker_command(self.cfg, ["ps"])
        self.assertEqual(result.kind, "timeout")

    def test_iter_fd_lines_yields_complete_lines(self) -> None:
        r_fd, w_fd = os.pipe()
        try:
            os.write(w_fd, b"one\npartial")
            os.write(w_fd, b"-two\n")
            os.close(w_fd)
            w_fd = -1
            lines = list(sup._iter_fd_lines(r_fd, time.monotonic() + 1))
        finally:
            os.close(r_fd)
            if w_fd >= 0:
                os.close(w_fd)
        self.assertEqual(lines, ["one\n", "partial-two\n"])

    def test_newline_free_raw_read_hits_buffer_cap(self) -> None:
        r_fd, w_fd = os.pipe()
        try:
            os.write(w_fd, b"x" * 4096)
            os.close(w_fd)
            w_fd = -1
            with self.assertRaises(sup.CollectBoundExceeded):
                list(
                    sup._iter_fd_lines(
                        r_fd,
                        time.monotonic() + 1,
                        max_buf_bytes=1024,
                        max_raw_bytes=64 * 1024,
                    )
                )
        finally:
            os.close(r_fd)
            if w_fd >= 0:
                os.close(w_fd)

    def test_stderr_stdout_multiplex_drains_and_orders_by_timestamp(self) -> None:
        started = 9200.0
        out_r, out_w = os.pipe()
        err_r, err_w = os.pipe()
        kinds: list[str] = []

        def fill_stderr() -> None:
            os.write(err_w, b"1970-01-01T02:46:40.000000Z Authenticating\n")
            os.write(err_w, b"permission denied\n")
            os.write(err_w, b"1970-01-01T02:46:41.000000Z socat relay\n" * 4000)
            os.close(err_w)

        try:
            os.write(out_w, b"1970-01-01T02:47:40.000000Z Login has completed\n")
            os.close(out_w)
            out_w = -1
            writer = threading.Thread(target=fill_stderr)
            writer.start()
            lines = list(
                sup._iter_multiplexed_log_lines(
                    out_r,
                    err_r,
                    time.monotonic() + 2,
                    client_kinds=kinds,
                )
            )
            writer.join(2)
            self.assertFalse(writer.is_alive())
        finally:
            os.close(out_r)
            os.close(err_r)
            if out_w >= 0:
                os.close(out_w)
        joined = "".join(lines)
        self.assertNotIn("permission denied", joined.lower())
        self.assertIn("permission", kinds)
        collected = sup.collect_meaningful_events_from_lines(lines, started)
        self.assertEqual(collected.kind, "ok")
        self.assertEqual(sup.login_state_from_log(collected.text), sup.LOGIN_LOGGED_IN)
        self.assertNotIn("socat", collected.text.lower())

    def test_lookback_window_retains_auth_and_recognizes_health(self) -> None:
        started = NOW - 3 * 3600
        since = sup.login_logs_since(started, None, NOW)
        self.assertGreater(since, started)
        self.assertAlmostEqual(since, NOW - sup.LOG_LOOKBACK_SEC, delta=0.01)
        self.assertEqual(sup.login_logs_since(NOW - 30, None, NOW), NOW - 30)
        # Continue where the last complete read ended, however long ago that was.
        self.assertEqual(sup.login_logs_since(started, NOW - 5000, NOW), NOW - 5000)
        self.assertEqual(sup.login_logs_since(started, started - 5000, NOW), started)
        self.assertEqual(sup.login_logs_since(None, NOW - 5000, NOW), NOW - 5000)
        argv = sup.docker_login_logs_argv(cfg(Path(tempfile.mkdtemp())), since)
        self.assertIn(sup.docker_since_stamp(since), argv)
        self.assertNotIn(sup.docker_since_stamp(started), argv)
        self.assertNotIn("--tail", argv)
        recent = ["1970-01-01T02:46:41.000000Z socat[1] N opening connection\n"] * 90
        collected = sup.collect_meaningful_events_from_lines(recent, started)
        self.assertEqual(collected.kind, "ok")
        self.assertEqual(sup.login_state_from_log(collected.text), sup.LOGIN_UNKNOWN)

    def test_docker_permission_is_unknown(self) -> None:
        with mock.patch.object(sup.subprocess, "run", side_effect=PermissionError("denied")):
            result = sup.docker_command(self.cfg, ["ps"])
        self.assertEqual(result.kind, "permission")

    def test_observe_timeout_is_unknown_not_stopped(self) -> None:
        with mock.patch.object(sup, "docker_command", return_value=sup.DockerResult(kind="timeout")):
            observation = sup.observe_runtime(self.cfg, state(), now=NOW)
        self.assertTrue(observation.probe_unknown)
        self.assertIsNone(observation.container_running)
        decision = sup.decide(observation, sup.SupervisorState(), self.cfg)
        self.assertEqual((decision.phase, decision.action), (sup.PHASE_OUTAGE, sup.ACTION_NONE))

    def test_observe_reads_the_last_login_lines_of_a_stopped_container(self) -> None:
        def fake_docker(_cfg: sup.Config, args: list[str], timeout: int = 15) -> sup.DockerResult:
            del timeout
            if args[:1] == ["ps"]:
                return sup.DockerResult(kind="ok", stdout="deadbeef0123\tExited (0) 2 minutes ago\n")
            self.assertNotEqual(args[0], "exec", "no exec into a stopped container")
            return sup.DockerResult(kind="nonzero", returncode=1)

        rejected = "1970-01-01T02:46:40.000000Z IBC: Unrecognized Username or Password"
        for logs, unknown, problem in (
            (sup.LogCollectResult(kind="ok", text=rejected), False, "the login was rejected"),
            (sup.LogCollectResult(kind="nonzero"), True, None),
        ):
            with mock.patch.object(sup, "docker_command", side_effect=fake_docker), \
                    mock.patch.object(sup, "observe_login_logs", return_value=logs) as read:
                observation = sup.observe_runtime(self.cfg, state(logs_from=NOW - 700), now=NOW)
            read.assert_called_once_with(self.cfg, NOW - 700)
            self.assertIs(observation.container_running, False)
            self.assertFalse(observation.container_absent)
            self.assertEqual(observation.probe_unknown, unknown)
            self.assertEqual(observation.login_problem, problem)

    def test_observe_absent_container(self) -> None:
        with mock.patch.object(sup, "docker_command", return_value=sup.DockerResult(kind="ok")):
            observation = sup.observe_runtime(self.cfg, state(), now=NOW)
        self.assertIs(observation.container_running, False)
        self.assertTrue(observation.container_absent)
        self.assertFalse(observation.probe_unknown)

    def test_observe_generation_stable_across_rounded_status_age(self) -> None:
        init = fake_proc1_stat(424242) + "btime 1700000000\n"

        def fake_docker(status: str):
            def inner(_cfg: sup.Config, args: list[str], timeout: int = 15) -> sup.DockerResult:
                del timeout
                joined = " ".join(args)
                if args[:1] == ["ps"]:
                    return sup.DockerResult(kind="ok", stdout=f"deadbeef0123\t{status}\n")
                if "/proc/1/stat" in joined:
                    return sup.DockerResult(kind="ok", stdout=init)
                if "/proc/net/tcp" in joined:
                    return sup.DockerResult(kind="ok", stdout=PROC_API_AND_RELAY)
                return sup.DockerResult(kind="ok", stdout="")

            return inner

        with mock.patch.object(
            sup, "observe_login_logs", return_value=sup.LogCollectResult(kind="ok", text="")
        ):
            with mock.patch.object(sup, "docker_command", side_effect=fake_docker("Up 10 minutes")):
                first = sup.observe_runtime(self.cfg, state(), now=NOW)
            with mock.patch.object(sup, "docker_command", side_effect=fake_docker("Up 11 minutes")):
                second = sup.observe_runtime(self.cfg, state(), now=NOW + 60)
        self.assertEqual(first.container_generation, "deadbeef0123:424242")
        self.assertEqual(second.container_generation, first.container_generation)
        self.assertEqual(first.container_started_at, second.container_started_at)
        self.assertEqual(
            first.container_started_at,
            sup.start_epoch_from_proc(1_700_000_000, 424242),
        )
        self.assertNotEqual(NOW - 10 * 60, first.container_started_at)

    def test_observe_login_log_overflow_is_unknown(self) -> None:
        init = fake_proc1_stat(424242) + "btime 1700000000\n"

        def fake_docker(_cfg: sup.Config, args: list[str], timeout: int = 15) -> sup.DockerResult:
            del timeout
            joined = " ".join(args)
            if args[:1] == ["ps"]:
                return sup.DockerResult(kind="ok", stdout="deadbeef0123\tUp 3 hours\n")
            if "/proc/1/stat" in joined:
                return sup.DockerResult(kind="ok", stdout=init)
            if "/proc/net/tcp" in joined:
                return sup.DockerResult(kind="ok", stdout=PROC_RELAY_ONLY)
            return sup.DockerResult(kind="ok", stdout="")

        for kind in ("overflow", "timeout", "nonzero"):
            with self.subTest(kind=kind):
                with mock.patch.object(sup, "docker_command", side_effect=fake_docker):
                    with mock.patch.object(
                        sup,
                        "observe_login_logs",
                        return_value=sup.LogCollectResult(kind=kind),
                    ):
                        observation = sup.observe_runtime(self.cfg, state(), now=NOW)
                self.assertTrue(observation.probe_unknown)
                self.assertEqual(observation.login_state, sup.LOGIN_UNKNOWN)
                self.assertIs(observation.api_listening, False)
                self.assertIn(kind, observation.probe_reason or "")
                self.assertFalse(observation.logs_read)
                decision = sup.decide(observation, state(logs_from=NOW - 900), self.cfg)
                self.assertEqual(decision.action, sup.ACTION_NONE)
                self.assertEqual(decision.phase, sup.PHASE_OUTAGE)
                # Nothing was read, so the next read starts at the same place again.
                self.assertEqual(decision.persist.logs_from, NOW - 900)

    def test_partial_login_then_read_failure_is_unknown(self) -> None:
        r_fd, w_fd = os.pipe()
        seen: list[str] = []
        try:
            os.write(w_fd, b"1970-01-01T02:46:40.000000Z Authenticating\n")
            calls = {"n": 0}
            real_select = sup.select.select

            def fake_select(rlist, wlist, xlist, timeout=None):
                calls["n"] += 1
                if calls["n"] == 1:
                    return real_select(rlist, wlist, xlist, timeout)
                raise OSError("selector failed")

            with mock.patch.object(sup.select, "select", fake_select):
                with self.assertRaises(sup.CollectReadFailed):
                    for line in sup._iter_multiplexed_log_lines(
                        r_fd, None, time.monotonic() + 1
                    ):
                        seen.append(line)
            self.assertTrue(any("Authenticating" in line for line in seen))
        finally:
            os.close(r_fd)
            os.close(w_fd)

        def failing_iter(*_args, **_kwargs):
            yield "1970-01-01T02:46:40.000000Z Authenticating\n"
            raise sup.CollectReadFailed("select failed")

        class DummyStream:
            def fileno(self) -> int:
                return 0

            def close(self) -> None:
                return None

        class DummyProc:
            stdout = DummyStream()
            stderr = DummyStream()
            returncode = 0

            def poll(self) -> int:
                return 0

            def wait(self, timeout: float | None = None) -> int:
                del timeout
                return 0

            def kill(self) -> None:
                return None

        init = fake_proc1_stat(424242) + "btime 1700000000\n"

        def fake_docker(_cfg: sup.Config, args: list[str], timeout: int = 15) -> sup.DockerResult:
            del timeout
            joined = " ".join(args)
            if args[:1] == ["ps"]:
                return sup.DockerResult(kind="ok", stdout="deadbeef0123\tUp 3 hours\n")
            if "/proc/1/stat" in joined:
                return sup.DockerResult(kind="ok", stdout=init)
            if "/proc/net/tcp" in joined:
                return sup.DockerResult(kind="ok", stdout=PROC_RELAY_ONLY)
            return sup.DockerResult(kind="ok", stdout="")

        with mock.patch.object(sup.subprocess, "Popen", return_value=DummyProc()):
            with mock.patch.object(sup, "_iter_multiplexed_log_lines", side_effect=failing_iter):
                with mock.patch.object(sup, "docker_command", side_effect=fake_docker):
                    observation = sup.observe_runtime(self.cfg, state(), now=NOW)
        self.assertTrue(observation.probe_unknown)
        self.assertEqual(observation.login_state, sup.LOGIN_UNKNOWN)
        self.assertNotEqual(observation.login_state, sup.LOGIN_AUTHENTICATING)

    def test_observe_flood_login_is_authenticating_not_unknown(self) -> None:
        init = fake_proc1_stat(424242) + "btime 1700000000\n"
        collected = sup.LogCollectResult(
            kind="ok",
            text="1970-01-01T02:46:40.000000Z Authenticating",
            kept_lines=1,
        )

        def fake_docker(_cfg: sup.Config, args: list[str], timeout: int = 15) -> sup.DockerResult:
            del timeout
            joined = " ".join(args)
            if args[:1] == ["ps"]:
                return sup.DockerResult(kind="ok", stdout="deadbeef0123\tUp 10 minutes\n")
            if "/proc/1/stat" in joined:
                return sup.DockerResult(kind="ok", stdout=init)
            if "/proc/net/tcp" in joined:
                return sup.DockerResult(kind="ok", stdout=PROC_RELAY_ONLY)
            return sup.DockerResult(kind="ok", stdout="")

        with mock.patch.object(sup, "docker_command", side_effect=fake_docker):
            with mock.patch.object(sup, "observe_login_logs", return_value=collected):
                observation = sup.observe_runtime(self.cfg, state(), now=NOW)
        self.assertFalse(observation.probe_unknown)
        self.assertEqual(observation.login_state, sup.LOGIN_AUTHENTICATING)


class AlertAndCycle(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.sent: list[tuple[str, str]] = []
        self.deliver = True

    def send(self, text: str, identifier: str) -> bool:
        if not self.deliver:
            return False
        self.sent.append((text, identifier))
        return True

    def cycle(self, conf: sup.Config, at: float, persist: sup.SupervisorState, *, gateway: bool = False):
        """One timer run; any start or stop would be an error in these cases."""
        observation = obs(now=at, api_listening=True, pusher=pusher(gateway=gateway, observed_at=at))
        return sup.run_cycle(
            observation, conf, persist, sender=self.send,
            starter=mock.Mock(side_effect=AssertionError("start")),
            stopper=mock.Mock(side_effect=AssertionError("stop")),
        )

    def test_disabled_adapter_reports_blocker_and_does_not_claim_delivery(self) -> None:
        decision, code = self.cycle(cfg(self.dir), NOW, state())
        self.assertEqual(decision.phase, sup.PHASE_OUTAGE)
        self.assertEqual(decision.persist.last_alert_status, "not-sent:alert-enable-false")
        self.assertEqual(self.sent, [])
        self.assertEqual(code, 0)

    def test_alert_failure_is_retried_and_not_double_announced(self) -> None:
        conf = alert_ready_cfg(self.dir)
        first, _ = self.cycle(conf, NOW, state())
        self.assertEqual(self.sent, [])  # Below the outage threshold.
        second, _ = self.cycle(conf, NOW + 600, first.persist)
        self.assertEqual(self.sent, [])  # CONFIRM_RUNS = 2

        self.deliver = False
        third, code = self.cycle(conf, NOW + 900, second.persist)
        self.assertEqual(code, sup.engine.EXIT_UNDELIVERED)
        self.assertIsNotNone(json.loads(Path(conf.alert_state_path).read_text()).get("pending"))

        self.deliver = True
        fourth, _ = self.cycle(conf, NOW + 1200, third.persist)
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn("2FA", self.sent[0][0])
        fifth, _ = self.cycle(conf, NOW + 1500, fourth.persist)
        self.assertEqual(len(self.sent), 1, "must not re-announce while the outage persists")

        healthy, code = self.cycle(conf, NOW + 1800, fifth.persist, gateway=True)
        self.assertEqual((healthy.phase, code), (sup.PHASE_API_READY, 0))
        self.assertEqual(len(self.sent), 2)
        self.assertIn("CLEARED", self.sent[1][0])


class ActivationBlockers(unittest.TestCase):
    def test_agent_bus_names_openclaw_parked(self) -> None:
        conf = cfg(Path(tempfile.mkdtemp()), alert_enable=True, alert_transport="agent-bus")
        blocker = sup.resolve_alert_blocker(conf, {"openclaw_running": False})
        self.assertIn("openclaw-gateway is not running", blocker)

    def test_shoutrrr_names_missing_env(self) -> None:
        conf = cfg(Path(tempfile.mkdtemp()), alert_enable=True, alert_transport="shoutrrr")
        blocker = sup.resolve_alert_blocker(conf, {"notification_env_present": False})
        self.assertIn("no notification env file", blocker)
        sender, missing = sup.construct_declared_sender(conf)
        self.assertIsNone(sender)
        self.assertIn("notificationEnvFile", missing)

    def test_construct_declared_sender_from_declared_env(self) -> None:
        directory = Path(tempfile.mkdtemp())
        conf = alert_ready_cfg(directory)
        sender, blocker = sup.construct_declared_sender(conf)
        self.assertIsNone(blocker)
        self.assertIsNotNone(sender)
        self.assertTrue(callable(sender))

    def test_construct_declared_sender_missing_key(self) -> None:
        directory = Path(tempfile.mkdtemp())
        env_path = directory / "watchtower.env"
        env_path.write_text("OTHER=1\n", encoding="utf-8")
        conf = cfg(
            directory,
            alert_enable=True,
            alert_transport="shoutrrr",
            notification_env=str(env_path),
        )
        sender, blocker = sup.construct_declared_sender(conf)
        self.assertIsNone(sender)
        self.assertIn("WATCHTOWER_NOTIFICATION_URL missing", blocker)


if __name__ == "__main__":
    unittest.main()
