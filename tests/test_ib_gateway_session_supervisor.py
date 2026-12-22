"""Focused tests for the paper IB Gateway session supervisor — HOSTD-58."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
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
        guard_heartbeat=str(directory / "alive"),
        guard_markers=(str(directory / "guard-halt.json"),),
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
        guard_ok=True,
    )
    values.update(overrides)
    values.setdefault("logs_until", values["now"])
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

    def test_parse_proc1_startticks_and_btime_epoch(self) -> None:
        stat = fake_proc1_stat(424242)
        self.assertEqual(sup.parse_proc1_startticks(stat), 424242)
        self.assertEqual(sup.parse_proc_btime("cpu 1\nbtime 1700000000\nintr 0\n"), 1700000000)
        self.assertEqual(
            sup.start_epoch_from_proc(1_700_000_000, 424242, ticks_per_sec=100),
            1_700_000_000 + 4242.42,
        )


class LoginLogTests(unittest.TestCase):
    """What the supervisor reads from the log; the guard has its own suite."""

    SINCE = sup.parse_iso_seconds("2026-05-28T12:00:00Z")

    def scan(self, *lines: str) -> sup.LogScan:
        scan = sup.LogScan()
        for line in lines:
            scan.add(line if line[:2] == "20" else "2026-05-28T12:00:01.5Z " + line, self.SINCE)
        return scan

    def test_login_states_and_completion(self) -> None:
        self.assertEqual(self.scan("LOGGED_OUT", "Attempt2Authenticating").login_state, sup.LOGIN_AUTHENTICATING)
        done = self.scan("Authenticating", "Login has completed", *["socat[7] N opening connection"] * 90)
        self.assertEqual((done.login_state, done.login_completed), (sup.LOGIN_LOGGED_IN, True))
        # A completed login stays completed even when the session is lost later.
        lost = self.scan("Login has completed", "Re-login is required")
        self.assertEqual((lost.login_state, lost.login_completed), (sup.LOGIN_LOGGED_OUT, True))

    def test_lines_before_the_start_or_without_a_time_do_not_count(self) -> None:
        scan = self.scan(
            "2026-05-28T11:59:59.9Z Second Factor Authentication initiated", "2026-05-28T11:59:59Z Login has completed",
            "20 Unrecognized Username or Password",
        )
        self.assertEqual((scan.halts, scan.login_completed, scan.login_state), ([], False, sup.LOGIN_UNKNOWN))

    def test_halt_lines_keep_their_time_and_survive_any_flood(self) -> None:
        scan = self.scan(
            "2026-05-28T12:00:09.25Z Unrecognized Username or Password", *["Attempt 1 Authenticating"] * 5000,
            "autorestart file not found: full authentication will be required",
        )
        self.assertEqual(scan.halts, [(self.SINCE + 9.25, "the login was rejected")])
        self.assertTrue(scan.full_auth)

    def test_each_halt_line_counts_on_its_own(self) -> None:
        # The guard may see only one of them, and IBC's cold restart is the next password login.
        for reason, lines in {
            "rejected": (
                "Unrecognized Username or Password", "Invalid credentials", "Incorrect password",
                "Authentication failed", "Login failed", "Login error message", "Cold restart in progress",
            ),
            "locked": ("Too many failed login attempts", "You are locked out", "The account has been locked"),
            "second factor": ("Second Factor Authentication", "2FA dialog", "two-factor", "TWOFA"),
            "saved login token": ("autorestart file found at x: authentication will not be required",),
        }.items():
            for line in lines:
                with self.subTest(line):
                    self.assertIn(reason, sup.halt_reason("IBC: " + line) or "")

    def test_failure_classes_are_for_the_journal(self) -> None:
        for line, name, halts in (
            ("Connectivity between TWS and server is broken 2110", sup.AUTH_CLASS_UPSTREAM_UNAVAILABLE, 0),
            ("session conflict: already logged in from another computer", sup.AUTH_CLASS_SESSION_CONFLICT, 0),
            ("SSL handshake failed", sup.AUTH_CLASS_TLS, 0),
            ("invalid username or password", sup.AUTH_CLASS_INVALID_CREDENTIALS, 1),
        ):
            scan = self.scan(line)
            self.assertEqual((scan.auth_failure_class, len(scan.halts)), (name, halts))

    def test_real_process_order_exit_code_and_time_limit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            docker = Path(directory) / "docker"
            conf = cfg(Path(directory), docker_bin=str(docker))
            for script, complete, limit in (
                ("exit 0", True, 15), ("exit 1", False, 15), ("exec sleep 60", False, 0.5),
            ):
                docker.write_text(
                    "#!/bin/sh\n"
                    '[ "$*" = "logs --timestamps --since 2026-05-28T12:00:00Z ib-gateway" ] || exit 9\n'
                    'echo "2026-05-28T12:00:01Z Authenticating"\n'
                    'echo "2026-05-28T12:00:02Z Unrecognized Username or Password" >&2\n'
                    'echo "2026-05-28T12:00:03Z Login has completed"\n'
                    f"{script}\n"
                )
                docker.chmod(0o700)
                with self.subTest(script=script), mock.patch.object(sup, "LOG_SCAN_TIMEOUT_SEC", limit):
                    scan = sup.scan_login_log(conf, self.SINCE)
                    self.assertEqual((scan.complete, len(scan.halts)), (complete, 1))
                    self.assertEqual(scan.login_state, sup.LOGIN_LOGGED_IN)
            self.assertFalse(sup.scan_login_log(cfg(Path(directory), docker_bin="/nonexistent"), self.SINCE).complete)

    def test_reads_on_from_the_last_complete_read(self) -> None:
        self.assertEqual(sup.login_logs_since(NOW - 9000, None, NOW), NOW - sup.LOG_LOOKBACK_SEC)
        self.assertEqual(sup.login_logs_since(NOW - 30, None, NOW), NOW - 30)
        self.assertEqual(sup.login_logs_since(NOW - 9000, NOW - 5000, NOW), NOW - 5000)
        self.assertEqual(sup.login_logs_since(NOW - 30, NOW - 5000, NOW), NOW - 30)
        self.assertEqual(sup.login_logs_since(None, NOW - 5000, NOW), NOW - 5000)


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
                decision = sup.decide(observation, state(), self.cfg)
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
        opened = dict(attempt_day=TODAY)
        for observation, persist, phase in (
            (obs(**unknown), state(last_start_at=NOW - 5, **opened), sup.PHASE_STARTING),
            (obs(**unknown), state(last_start_at=NOW - 3600, **opened), sup.PHASE_OUTAGE),
            (obs(**unknown), state(last_start_at=NOW - 5), sup.PHASE_OUTAGE),
        ):
            decision = sup.decide(observation, persist, self.cfg)
            self.assertObservedOnly(decision, phase)
            self.assertEqual(decision.watch, phase == sup.PHASE_STARTING)

    def test_missing_full_authentication_line_is_reported_not_stopped(self) -> None:
        healthy = obs(api_listening=True, pusher=pusher(gateway=True))
        decision = sup.decide(healthy, state(attempt_day=TODAY), self.cfg)
        self.assertObservedOnly(decision, sup.PHASE_API_READY)
        self.assertIsNone(decision.persist.attempt_day, "a working session closes the attempt")
        self.assertIn("full-authentication-line-missing", decision.notes)
        self.assertNotIn("full-authentication-line-missing", sup.decide(healthy, state(full_auth=True), self.cfg).notes)

    def test_unfinished_own_login_stops_after_the_startup_time(self) -> None:
        started = NOW - 13 * 60
        current = obs(container_started_at=started, login_state=sup.LOGIN_AUTHENTICATING)
        decision = sup.decide(current, state(last_start_at=started - 2, attempt_day=TODAY), self.cfg)
        self.assertEqual((decision.phase, decision.action), (sup.PHASE_HALTED, sup.ACTION_STOP))
        self.assertEqual(decision.reason, sup.UNFINISHED_REASON)
        # After a completed login, or without an own start, a lost API is only observed.
        self.assertObservedOnly(sup.decide(current, state(last_start_at=started - 2), self.cfg), sup.PHASE_OUTAGE)

    def test_quiet_book_still_generated_at_is_healthy_when_publish_is_current(self) -> None:
        decision = sup.decide(obs(api_listening=True, pusher=pusher(gateway=True)), state(), self.cfg)
        self.assertObservedOnly(decision, sup.PHASE_API_READY)
        self.assertIsNone(decision.persist.unhealthy_since)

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

    def fake(self, status: str, ports: str = PROC_RELAY_ONLY):
        def docker(_cfg: sup.Config, args: list[str], timeout: int = 15) -> sup.DockerResult:
            del timeout
            joined = " ".join(args)
            if args[0] == "ps":
                return sup.DockerResult(kind="ok", stdout=status + "\n" if status else "")
            if args[0] == "exec":
                self.assertTrue(status.startswith("Up"), "no exec into a stopped container")
            if "/proc/1/stat" in joined:
                return sup.DockerResult(kind="ok", stdout=fake_proc1_stat(424242) + "btime 1700000000\n")
            return sup.DockerResult(kind="ok", stdout=ports if "/proc/net/tcp" in joined else "")

        return mock.patch.object(sup, "docker_command", side_effect=docker)

    def test_observe_running_container(self) -> None:
        scan = sup.LogScan(complete=True, login_state=sup.LOGIN_LOGGED_IN, login_completed=True)
        with self.fake("Up 10 minutes", PROC_API_AND_RELAY), \
                mock.patch.object(sup, "scan_login_log", return_value=scan) as read:
            observation = sup.observe_runtime(self.cfg, state(logs_from=NOW - 700), now=NOW)
        started = sup.start_epoch_from_proc(1_700_000_000, 424242)
        read.assert_called_once_with(self.cfg, max(started, NOW - 700))
        self.assertEqual((observation.container_started_at, observation.logs_until), (started, NOW))
        self.assertTrue(observation.api_listening and observation.relay_open and observation.login_completed)
        self.assertFalse(observation.probe_unknown)

    def test_observe_stopped_container_and_the_guard_s_markers(self) -> None:
        Path(self.cfg.guard_markers[0]).write_text(json.dumps({"at": NOW - 9, "reason": "from the guard"}))
        for complete in (True, False):
            scan = sup.LogScan(complete=complete, halts=[(NOW - 10, "from the log")])
            with self.fake("Exited (0) 2 minutes ago"), mock.patch.object(sup, "scan_login_log", return_value=scan):
                observation = sup.observe_runtime(self.cfg, state(), now=NOW)
            self.assertIs(observation.container_running, False)
            # A halt line counts even when the rest of the log could not be read.
            self.assertEqual(observation.halts, ((NOW - 10, "from the log"), (NOW - 9, "from the guard")))
            self.assertEqual((observation.probe_unknown, observation.logs_until), (not complete, NOW if complete else None))

    def test_observe_absent_container(self) -> None:
        with self.fake(""):
            observation = sup.observe_runtime(self.cfg, state(), now=NOW)
        self.assertEqual((observation.container_running, observation.probe_unknown), (False, False))
        self.assertEqual(observation.logs_until, NOW)

    def test_unreadable_log_keeps_the_place_to_read_from(self) -> None:
        kept = sup.decide(obs(probe_unknown=True, logs_until=None), state(logs_from=NOW - 900), self.cfg).persist
        self.assertEqual(kept.logs_from, NOW - 900)
        self.assertEqual(sup.decide(obs(), state(logs_from=NOW - 900), self.cfg).persist.logs_from, NOW - 60)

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
        forbidden = mock.Mock(side_effect=AssertionError("the gateway must be left alone"))
        with mock.patch.multiple(sup, start_gateway=forbidden, stop_gateway=forbidden):
            _, decision, code = sup.run_cycle(lambda: observation, conf, persist, sender=self.send)
        return decision, code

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
