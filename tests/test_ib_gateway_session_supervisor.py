"""Focused tests for the paper IB Gateway session supervisor — HOSTD-58."""

from __future__ import annotations

import importlib.util
import json
import os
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
        alert_enable=False,
    )
    values.update(overrides)
    return sup.Config(**values)


def obs(**overrides) -> sup.Observation:
    values = dict(
        now=NOW,
        container_running=True,
        container_started_at=NOW - 3 * 3600,
        relay_open=True,
        api_listening=False,
        clock_ok=True,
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
        self.assertEqual(sup.parse_pusher_log("2026-05-25T12:26:40.000000Z " + HISTORY), ([], None))

    def test_pusher_log(self) -> None:
        def at(second: int) -> str:
            return f"2026-05-25T12:26:{second}.000000Z"

        first = sup.parse_iso_seconds(at(40))
        views, posted_at = sup.parse_pusher_log("\n".join((
            f"{at(40)} {PUSH_DOWN}", f'{at(41)} {{"event":"ib_notice"}}', f"{at(42)} {PUSH_UP}", f"{at(43)} [1]",
            f'{at(44)} {{"event":"v2_post","generatedAt":"2026-05-25T12:26:14.000Z"}}', PUSH_DOWN,
            f'{at(46)} {{"generatedAt":', f"{at(47)} starting",
        )))
        self.assertEqual([(view.gateway, view.observed_at) for view in views], [(False, first), (True, first + 2)])
        self.assertEqual({view.observed_at_raw for view in views}, {at(40), at(42)})
        self.assertEqual({view.generated_at_raw for view in views}, {"2026-09-12T03:48:00+02:00"})
        self.assertEqual({view.generated_at for view in views}, {sup.parse_iso_seconds("2026-09-12T01:48:00Z")})
        self.assertEqual(posted_at, first + 4, "also a post that says nothing about the gateway")
        self.assertEqual(sup.parse_pusher_log(""), ([], None))

    def test_parse_proc1_startticks_and_btime_epoch(self) -> None:
        stat = fake_proc1_stat(424242)
        self.assertEqual(sup.parse_proc1_startticks(stat), 424242)
        self.assertEqual(sup.parse_proc_btime("cpu 1\nbtime 1700000000\nintr 0\n"), 1700000000)
        self.assertEqual(
            sup.start_epoch_from_proc(1_700_000_000, 424242, ticks_per_sec=100),
            1_700_000_000 + 4242.42,
        )


class LoginLogTests(unittest.TestCase):
    """What the supervisor reads from the log."""

    SINCE = sup.parse_iso_seconds("2026-05-28T12:00:00Z")

    def scan(self, *lines: str) -> sup.LogScan:
        stamped = [line if line[:2] == "20" else "2026-05-28T12:00:01.5Z " + line for line in lines]
        return sup.scan_login_log("\n".join(stamped), self.SINCE)

    def test_completions_and_relogins(self) -> None:
        flood = ["socat[7] N opening connection"] * 90
        done = self.scan("Login attempt: 1", "2026-05-28T12:00:02Z IBC: Login has completed", *flood)
        self.assertEqual((done.completed, done.relogins), ([self.SINCE + 2], []))
        # Three lines of one dialog are one click, and the title alone is none.
        again = self.scan(
            "IBC: detected dialog entitled: Re-login is required; event=Activated",
            "IBC: detected dialog entitled: Re-login is required; event=Opened", "IBC: Re-login to session",
            "2026-05-28T12:00:09Z IBC: Re-login to session",
        )
        self.assertEqual((again.relogins, again.completed), ([self.SINCE + 1.5, self.SINCE + 9], []))
        self.assertEqual(self.scan("IBC: Login has not completed: exiting immediately").completed, [])

    def test_lines_before_the_start_or_without_a_time_do_not_count(self) -> None:
        scan = self.scan(
            "2026-05-28T11:59:59.9Z Second Factor Authentication initiated", "2026-05-28T11:59:59Z Login has completed",
            "2026-05-28T11:59:59Z Re-login to session", "20 Unrecognized Username or Password",
        )
        self.assertEqual(scan, sup.LogScan())

    def test_halt_lines_keep_their_time_and_survive_any_flood(self) -> None:
        scan = self.scan(
            "2026-05-28T12:00:09.25Z Unrecognized Username or Password", *["Attempt 1 Authenticating"] * 5000,
        )
        self.assertEqual(scan.halts, [(self.SINCE + 9.25, "the login was rejected")])

    def test_each_halt_line_counts_on_its_own(self) -> None:
        for reason, lines in {
            "rejected": (
                "Unrecognized Username or Password", "Invalid credentials", "Incorrect password",
                "Authentication failed", "Login failed", "Login error message",
            ),
            "locked": ("Too many failed login attempts", "You are locked out", "The account has been locked"),
            "second factor": ("Second Factor Authentication", "2FA dialog", "two-factor", "TWOFA"),
        }.items():
            for line in lines:
                with self.subTest(line):
                    self.assertIn(reason, self.scan("IBC: " + line).halts[0][1])

    def test_network_fault_is_no_refusal(self) -> None:
        # IBC 3.24.2 writes this line also after "Connection to server failed".
        self.assertEqual(self.scan(
            "IBC: Connection to server failed: Server disconnected, please try again.",
            "IBC: Cold restart in progress", "IBC: Login has not completed: exiting immediately",
        ).halts, [])

    def test_real_process_both_streams_exit_code_and_time_limit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            docker = Path(directory) / "docker"
            conf = cfg(Path(directory), docker_bin=str(docker))
            for script, kind in (("exit 0", "ok"), ("exit 1", "nonzero"), ("exec sleep 60", "timeout")):
                docker.write_text(
                    "#!/bin/sh\n"
                    'echo "2026-05-28T12:00:02Z Unrecognized Username or Password" >&2\n'
                    'echo "2026-05-28T12:00:03Z Login has completed"\n'
                    f"{script}\n"
                )
                docker.chmod(0o700)
                with self.subTest(script=script):
                    result = sup.docker_command(conf, ["logs"], timeout=2)
                    self.assertEqual(result.kind, kind)
                    self.assertIn("Unrecognized", result.stderr)
                    self.assertIn("completed", result.stdout)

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
        decision = sup.decide(obs(container_started_at=NOW - 8 * 60), state(), self.cfg)
        self.assertObservedOnly(decision, sup.PHASE_STARTING)

    def test_exec_refused_right_after_a_start_is_starting(self) -> None:
        unknown = dict(api_listening=None, container_started_at=None, probe_unknown=True, probe_reason="docker exec")
        opened = dict(attempt_open=True)
        for observation, persist, phase in (
            (obs(**unknown), state(last_login_at=NOW - 5, **opened), sup.PHASE_STARTING),
            (obs(**unknown), state(last_login_at=NOW - 3600, **opened), sup.PHASE_OUTAGE),
            (obs(**unknown), state(last_login_at=NOW - 5), sup.PHASE_OUTAGE),
        ):
            decision = sup.decide(observation, persist, self.cfg)
            self.assertObservedOnly(decision, phase)

    def test_only_proof_from_within_its_time_closes_an_attempt(self) -> None:
        begun, limit = NOW - 780, NOW - 60
        for earliest, latest, phase in (
            (begun + 1, limit, sup.PHASE_API_READY), (begun, limit, sup.PHASE_HALTED),
            (begun + 1, limit + 1, sup.PHASE_HALTED),
        ):
            healthy = obs(api_listening=True, pusher=pusher(gateway=True), completions=((earliest, latest),))
            decision = sup.decide(healthy, state(last_login_at=begun, attempt_open=True), self.cfg)
            self.assertEqual((decision.phase, decision.persist.attempt_open), (phase, False))

    def test_unfinished_own_login_stops_after_the_startup_time(self) -> None:
        started = NOW - 13 * 60
        current = obs(container_started_at=started)
        decision = sup.decide(current, state(last_login_at=started - 2, attempt_open=True), self.cfg)
        self.assertEqual((decision.phase, decision.action), (sup.PHASE_HALTED, sup.ACTION_STOP))
        self.assertEqual(decision.reason, sup.UNFINISHED_REASON)
        # After a completed login, or without an own start, a lost API is only observed.
        self.assertObservedOnly(sup.decide(current, state(last_login_at=started - 2), self.cfg), sup.PHASE_OUTAGE)

    def test_rejection_replaces_a_halt_without_a_log_line(self) -> None:
        # The log was unreadable when the state file turned out to be bad.
        line = ((NOW - 300, "the login was rejected"),)
        for earlier, reason in ((sup.CORRUPT_REASON, line[0][1]), (sup.HALT_PATTERNS[2][1], sup.HALT_PATTERNS[2][1])):
            persist = state(phase=sup.PHASE_HALTED, halt_reason=earlier, halt_at=NOW - 60)
            decision = sup.decide(obs(container_running=False, halts=line), persist, self.cfg)
            self.assertEqual((decision.phase, decision.reason), (sup.PHASE_HALTED, reason))

    def test_quiet_book_still_generated_at_is_healthy_when_publish_is_current(self) -> None:
        decision = sup.decide(obs(api_listening=True, pusher=pusher(gateway=True)), state(), self.cfg)
        self.assertObservedOnly(decision, sup.PHASE_API_READY)
        self.assertIsNone(decision.persist.unhealthy_since)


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

    def fake(self, status: str, ports: str = PROC_RELAY_ONLY, log: sup.DockerResult | None = None):
        def docker(_cfg: sup.Config, args: list[str], timeout: int = 15) -> sup.DockerResult:
            del timeout
            joined = " ".join(args)
            if args[0] == "ps":
                return sup.DockerResult(kind="ok", stdout=status + "\n" if status else "")
            if args[0] == "exec":
                self.assertTrue(status.startswith("Up"), "no exec into a stopped container")
            if args[0] == "logs" and args[-1] == "ib-gateway":
                self.assertEqual(args[:3], ["logs", "--timestamps", "--since"])
                self.since = args[3]
                return log
            if "/proc/1/stat" in joined:
                return sup.DockerResult(kind="ok", stdout=fake_proc1_stat(424242) + "btime 1700000000\n")
            return sup.DockerResult(kind="ok", stdout=ports if "/proc/net/tcp" in joined else "")

        return mock.patch.object(sup, "docker_command", side_effect=docker)

    STARTED = sup.start_epoch_from_proc(1_700_000_000, 424242)

    def test_observe_running_container(self) -> None:
        log = sup.DockerResult(kind="ok", stdout=f"{sup.docker_since_stamp(NOW - 600)} Login has completed\n")
        for logs_from in (NOW - 700, self.STARTED - 700):
            with self.fake("Up 10 minutes", PROC_API_AND_RELAY, log):
                observation = sup.observe_runtime(self.cfg, state(logs_from=logs_from), now=NOW)
            self.assertEqual(self.since, sup.docker_since_stamp(max(self.STARTED, logs_from)))
        self.assertEqual((observation.container_started_at, observation.logs_until), (self.STARTED, NOW))
        self.assertTrue(observation.api_listening and observation.relay_open)
        self.assertEqual((observation.completions, observation.probe_unknown), (((NOW - 600, NOW - 600),), False))

    def test_observe_stopped_container(self) -> None:
        line = f"{sup.docker_since_stamp(NOW - 10)} Unrecognized Username or Password"
        for kind in ("ok", "timeout"):
            for stream in ("stdout", "stderr"):
                with self.fake("Exited (0) 2 minutes ago", log=sup.DockerResult(kind=kind, **{stream: line})):
                    observation = sup.observe_runtime(self.cfg, state(), now=NOW)
                self.assertIs(observation.container_running, False)
                # A halt line counts even when the rest of the log could not be read.
                self.assertEqual(observation.halts, ((NOW - 10, "the login was rejected"),))
                complete = kind == "ok"
                self.assertEqual(
                    (observation.probe_unknown, observation.logs_until), (not complete, NOW if complete else None)
                )

    def test_observe_absent_container(self) -> None:
        with self.fake(""):
            observation = sup.observe_runtime(self.cfg, state(), now=NOW)
        self.assertEqual((observation.container_running, observation.probe_unknown), (False, False))
        self.assertIsNone(observation.logs_until, "no log is not a log without a refusal")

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


class CommandTests(unittest.TestCase):
    """Every command line and time limit, once and exactly: no other test sees a wrong option."""

    PS = (["docker", "ps", "-a", "--filter", "name=^ib-gateway$", "--format", "{{.Status}}"], 15)
    CLOCK = (["timedatectl", "show", "--property=NTPSynchronized", "--value"], 10)
    LOG = (["docker", "logs", "--timestamps", "--since", "2026-05-28T16:21:40Z", "ib-gateway"], 60)
    PUSHER = (["docker", "logs", "--timestamps", "--since", "20m", "--tail", "80", "joe-board-pusher"], 15)
    PORTS = (["docker", "exec", "ib-gateway", "sh", "-c", "cat /proc/net/tcp /proc/net/tcp6 2>/dev/null"], 15)
    PROCESS = (["docker", "exec", "ib-gateway", "sh", "-c", "cat /proc/1/stat; echo; grep ^btime /proc/stat"], 15)
    IMAGE = (["docker", "image", "inspect", "--format", "{{.Id}}", "registry.invalid/gateway@sha256:0"], 15)
    START = ([
        "docker-compose", "-p", "docker", "-f", "/etc/compose/hsb0/docker-compose.yml",
        "--project-directory", "/home/mba/Code/nixcfg/hosts/hsb0/docker",
        "up", "-d", "--no-deps", "--force-recreate", "ib-gateway",
    ], 300)
    STOP = (["docker", "stop", "-t", "90", "ib-gateway"], 120)

    def cycle(self, status: str, log: str = "", manual: bool = False) -> list:
        directory = Path(tempfile.mkdtemp())
        password = directory / "password"
        password.write_text("x")
        conf = cfg(
            directory, password_file=str(password), gateway_uid=os.getuid(),
            gateway_image="registry.invalid/gateway@sha256:0",
        )
        begun = state(logs_from=NOW - 300)
        calls = []

        def run(argv, **options):
            calls.append((argv, options.pop("timeout")))
            self.assertIs(options["capture_output"], True)
            text = {
                "ps": status, "show": "yes", "logs": log if argv[-1] == "ib-gateway" else "",
                "exec": fake_proc1_stat(100) + f"btime {int(NOW - 3600)}\n",
            }.get(argv[1], "")
            return subprocess.CompletedProcess(argv, 0, stdout=text, stderr="")

        with mock.patch.object(sup.subprocess, "run", side_effect=run), \
                mock.patch.object(sup.time, "time", return_value=NOW), mock.patch("builtins.print"):
            sup.run_cycle(
                lambda: sup.replace(sup.observe_runtime(conf, begun), manual_request=manual), conf, begun,
            )
        return calls

    def test_look_at_a_running_gateway(self) -> None:
        self.assertEqual(
            self.cycle("Up 1 hour"), [self.PS, self.CLOCK, self.PORTS, self.PROCESS, self.LOG, self.PUSHER],
        )

    def test_start(self) -> None:
        look = [self.PS, self.CLOCK, self.LOG, self.PUSHER]
        self.assertEqual(
            self.cycle("Exited (0) 1 hour ago", manual=True), [*look, *look, self.IMAGE, self.START],
        )

    def test_stop(self) -> None:
        calls = self.cycle("Up 1 hour", log="2026-05-28T16:24:00Z IBC: Login failed")
        self.assertEqual(calls[-2:], [self.STOP, self.PS])


if __name__ == "__main__":
    unittest.main()
