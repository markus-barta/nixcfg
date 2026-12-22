"""OPS-1127: planned nightly off time, one login per day, no login after a rejection.

A simulated host drives the real main() through whole days: real schedule, state
file, log scan, reservation, token removal and paging. Docker commands take time,
IBC submits a refused password again after seven seconds, and the log guard acts as
test_ib_gateway_guard.py measures it. No broker, no network, no credentials.
"""

from __future__ import annotations

import heapq
import io
import itertools
import json
import os
import stat
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import test_ib_gateway_session_supervisor as fixture  # first: it sets up the module path
import notification_delivery

sup = fixture.sup
VIENNA = ZoneInfo("Europe/Vienna")
NEW_YORK = ZoneInfo("America/New_York")
FULL_LOGIN = "autorestart file not found: full authentication will be required"
TOKEN_LOGIN = "autorestart file found at /home/ibgateway/tws_settings/x/autorestart: authentication will not be required"
REJECTED = "IBC: detected dialog entitled: Unrecognized Username or Password; event=Opened"
GOOD_LOGIN = ((2, FULL_LOGIN), (20, "IBC: Login attempt: 1"), (60, "IBC: Login has completed"))
REJECTED_LOGIN = ((2, FULL_LOGIN), (30, REJECTED))
RED = sup.EXIT_SESSION_PROBLEM


def vienna(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=VIENNA).timestamp()


def local(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, VIENNA).strftime("%a %Y-%m-%d %H:%M")


class Crash(BaseException):
    """The supervisor is killed: none of its handlers may swallow it."""


class Host:
    """hsb0 as the supervisor sees it, on one timeline."""

    def __init__(self, test: unittest.TestCase, now: float, **config) -> None:
        directory = tempfile.TemporaryDirectory()
        test.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.settings = self.root / "tws_settings"
        self.settings.mkdir()
        self.password = self.root / "password"
        self.password.write_text("x")
        self.password.chmod(0o400)
        self.marker = self.root / "guard-halt.json"
        self.config = fixture.cfg(
            self.root, alert_enable=True, alert_transport="email-agent-bus",
            settings_dir=str(self.settings), password_file=str(self.password), gateway_uid=os.getuid(),
            gateway_image="registry.invalid/gateway:1@sha256:0", guard_markers=(str(self.marker),), **config,
        )
        self.clock = now
        self.events: list = []
        self.order = itertools.count()
        # Gateway and broker
        self.running = self.exists = False
        self.generation = 0
        self.started_at = 0.0
        self.login = GOOD_LOGIN      # (seconds after the start, log line) of the next container
        self.lines: list[tuple[float, str]] = []
        self.api_after: float | None = 70
        self.gateway_ok = True
        self.submissions: list[float] = []
        self.halt_lines: list[float] = []
        # Docker, guard and host
        self.latency = {"exec": 0.2, "ps": 0.1, "logs": 0.3, "scan": 0.5}
        self.docker_ok = self.logs_ok = self.image_ok = self.clock_ok = True
        self.guard_ok = self.guard_kills = True
        self.disk_full = False
        self.stop_works = True
        self.start_effect = None     # replaces the effect of the start command
        self.starts: list[float] = []
        self.stops: list[tuple[float, str]] = []
        self.kills: list[float] = []
        self.mails: list[str] = []
        self.mail_ok = True
        self.codes: list[int] = []
        self.summary: dict = {}
        sup.save_supervisor_state(self.config.state_path, sup.SupervisorState())
        write = sup.engine.atomic_write_state

        def write_state(path, value):
            if self.disk_full:
                raise OSError(28, "No space left on device")
            write(path, value)

        for target, name, value in (
            (sup, "config_from_env", lambda: self.config),
            (sup, "docker_command", self.docker),
            (sup, "scan_login_log", self.scan),
            (sup, "apply_compose_start", self.start),
            (sup, "clock_synchronised", lambda: self.clock_ok),
            (sup, "guard_answers", lambda _config: self.guard_ok and self.docker_ok),
            (sup.engine, "atomic_write_state", write_state),
            (sup.time, "time", lambda: self.now),
            (sup.time, "sleep", self.sleep),
            (os, "fsync", lambda _fd: None),
            (notification_delivery, "declared_senders", lambda *_: {"email": self.mail}),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            test.addCleanup(patch.stop)

    # Timeline ---------------------------------------------------------------
    @property
    def now(self) -> float:
        return self.clock

    @now.setter
    def now(self, value: float) -> None:
        while self.events and self.events[0][0] <= value:
            at, _, action = heapq.heappop(self.events)
            self.clock = max(self.clock, at)
            action()
        self.clock = max(self.clock, value)

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def at(self, when: float, action) -> None:
        """Do something to the container that runs now, if it still runs then."""
        generation = self.generation
        heapq.heappush(self.events, (
            when, next(self.order), lambda: action() if self.running and self.generation == generation else None,
        ))

    # Gateway, IBC and guard ---------------------------------------------------
    def boot_container(self) -> int:
        """A new container is a new password login."""
        self.now += 5
        self.exists = self.running = True
        self.generation += 1
        self.started_at = self.now
        self.lines = []
        self.submit(self.now, self.login)
        return 0

    def submit(self, start: float, lines) -> None:
        self.submissions.append(start)
        for delay, text in lines:
            self.at(start + delay, lambda text=text: self.log(text, lines))

    def log(self, text: str, lines=((2, REJECTED),)) -> None:
        self.lines.append((self.now, text))
        if not sup.halt_reason(text):
            return
        first = not any(at >= self.started_at for at in self.halt_lines)
        self.halt_lines.append(self.now)
        self.guard_reads(self.now + 0.1)
        if first:
            self.resubmit(self.now + 7, lines)

    def resubmit(self, when: float, lines) -> None:
        """IBC answers a refused login with the next one, over and over."""

        def again() -> None:
            self.submissions.append(self.now)
            self.lines.append((self.now + 1, REJECTED))
            self.resubmit(self.now + 7, lines)

        self.at(when, again)

    def guard_reads(self, when: float) -> None:
        """The guard kills for any halt line of the running container, also after it was away."""

        def kill() -> None:
            if not (self.guard_ok and self.guard_kills and self.docker_ok):
                return
            if any(sup.halt_reason(text) for _, text in self.lines):
                self.running = False
                self.kills.append(self.now)
                if not self.disk_full:
                    reason = next(filter(None, (sup.halt_reason(text) for _, text in self.lines)))
                    self.marker.write_text(json.dumps({"at": self.now, "reason": reason}))

        self.at(when, kill)

    def guard_back(self) -> None:
        self.guard_ok = True
        self.guard_reads(self.now + 1)

    def api_up(self) -> bool:
        return self.running and self.api_after is not None and self.now >= self.started_at + self.api_after

    # Fakes for the supervisor -------------------------------------------------
    def mail(self, text: str, _event: str) -> bool:
        if self.mail_ok:
            self.mails.append(text)
        return self.mail_ok

    def start(self, config) -> int:
        """The Compose start command."""
        assert config is self.config
        self.starts.append(self.now)
        return self.start_effect() if self.start_effect is not None else self.boot_container()

    def docker(self, _config, args, timeout=15):
        ok = lambda text="": sup.DockerResult(kind="ok", stdout=text)  # noqa: E731
        if not self.docker_ok:
            self.now += timeout
            return sup.DockerResult(kind="timeout")
        self.now += self.latency.get(args[0], 0.1)
        command = " ".join(args)
        if args[0] == "ps":
            status = "Up 1 minute (healthy)" if self.running else "Exited (0) 1 minute ago"
            return ok(f"{status}\n" if self.exists else "")
        if args[0] in ("stop", "kill"):
            self.stops.append((self.now, args[0]))
            self.now += 10 if args[0] == "stop" else 0.2
            self.running = self.running and not self.stop_works
            return ok()
        if args[0] == "image":
            assert args[-1] == self.config.gateway_image
            return ok("sha256:0") if self.image_ok else sup.DockerResult(kind="nonzero", returncode=1)
        if args[0] == "exec":
            if not self.running:
                return sup.DockerResult(kind="nonzero", returncode=1)
            if "/proc/net/tcp" in command:
                return ok(fixture.PROC_API_AND_RELAY if self.api_up() else fixture.PROC_RELAY_ONLY)
            assert "/proc/1/stat" in command, command
            btime = int(self.started_at) - 1000
            ticks = round((self.started_at - btime) * sup.clk_tck())
            return ok(fixture.fake_proc1_stat(ticks) + f"btime {btime}\n")
        assert args[0] == "logs" and args[-1] == "joe-board-pusher", command
        push = json.dumps({"generatedAt": "x", "gateway": self.api_up() and self.gateway_ok})
        return ok(sup.docker_since_stamp(self.now) + " " + push)

    def scan(self, _config, since):
        scan = sup.LogScan()
        for at, text in self.lines:
            if at <= self.now:
                scan.add(datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z") + " " + text, since)
        self.now += self.latency["scan"]
        scan.complete = self.logs_ok
        return scan

    # Driving ------------------------------------------------------------------
    def tick(self, *, clear: str | None = None, manual: bool = False) -> dict:
        """One timer run, like systemd: the process result and the journal summary."""
        for text, path in ((clear, self.config.operator_clear_path), ("" if manual else None, self.config.manual_start_path)):
            if text is not None:
                Path(path).write_text(text + "\n")
                os.utime(path, (self.now, self.now))
        output = io.StringIO()
        with redirect_stdout(output):
            self.codes.append(sup.main())
        self.summary = json.loads(output.getvalue().splitlines()[-1])
        return self.summary

    def clear(self) -> dict:
        """What the runbook says: the incident comes from the status file."""
        return self.tick(clear=self.published()["incident"])

    def run_until(self, end: float, each=None, coarse: bool = False) -> None:
        """The timer grid. A run that takes longer than a slot skips it, as in systemd.

        coarse keeps every run around the openings and stops, and one per hour between them.
        """
        while True:
            hour = datetime.fromtimestamp(self.now, VIENNA).hour
            step = 3600 if coarse and hour not in (6, 7, 8, 22, 23) else 300
            slot = (self.now // step + 1) * step
            if slot > end:
                self.now = end
                return
            self.now = slot
            self.tick()
            if each:
                each()

    def state(self):
        return sup.load_supervisor_state(self.config.state_path)

    def published(self) -> dict:
        return json.loads(Path(self.config.status_path).read_text())


class HostTest(unittest.TestCase):
    def assertNoLoginAfter(self, host: Host) -> None:
        """No password submission after the first halt line, by IBC or by anybody else."""
        self.assertTrue(host.halt_lines, "the scenario shows no halt line")
        after = [at for at in host.submissions if at > host.halt_lines[0]]
        self.assertEqual([local(at) for at in after], [])

    def opened(self, **login) -> Host:
        """Tuesday morning after the automatic start."""
        host = Host(self, vienna("2026-12-22 07:58"))
        for name, value in login.items():
            setattr(host, name, value)
        host.run_until(vienna("2026-12-22 08:30"))
        self.assertEqual([local(at) for at in host.starts], ["Tue 2026-12-22 08:00"])
        return host


class ScheduleTests(unittest.TestCase):
    def at(self, text: str, weekend_off: bool = True):
        return sup.schedule_at(vienna(text), weekend_off)

    def test_opening_follows_new_york_in_both_mismatch_periods(self) -> None:
        for day, opening in (
            ("2026-12-22", "08:00"), ("2026-07-01", "08:00"),
            # New York changed on 03-08, Vienna only on 03-29.
            ("2026-03-06", "08:00"), ("2026-03-09", "07:00"), ("2026-03-27", "07:00"), ("2026-03-30", "08:00"),
            # Vienna changed on 10-25, New York only on 11-01.
            ("2026-10-23", "08:00"), ("2026-10-26", "07:00"), ("2026-10-30", "07:00"), ("2026-11-02", "08:00"),
        ):
            with self.subTest(day=day):
                opened = vienna(f"{day} {opening}")
                self.assertFalse(sup.schedule_at(opened - 1, True).open)
                self.assertEqual(sup.schedule_at(opened - 1, True).next_open, opened)
                schedule = sup.schedule_at(opened, True)
                self.assertTrue(schedule.open and schedule.morning)
                self.assertEqual(schedule.day, day)
                self.assertTrue(self.at(f"{day} 22:54").open)
                self.assertFalse(self.at(f"{day} 22:55").open)
                self.assertEqual(self.at(f"{day} 22:54").next_stop, vienna(f"{day} 22:55"))

    def test_skipped_opening_hour_uses_the_first_valid_time(self) -> None:
        # Sunday 2027-03-14 has no 02:00 in New York.
        first = datetime(2027, 3, 14, 3, 0, tzinfo=NEW_YORK).timestamp()
        self.assertEqual(first, vienna("2027-03-14 08:00"))
        self.assertFalse(sup.schedule_at(first - 1, False).open)
        self.assertTrue(sup.schedule_at(first, False).open)
        self.assertFalse(sup.schedule_at(first, True).open)

    def test_doubled_autumn_hour_opens_once_after_both(self) -> None:
        opened = vienna("2026-11-01 08:00")
        for fold in (0, 1):
            half_past_one = datetime(2026, 11, 1, 1, 30, fold=fold, tzinfo=NEW_YORK).timestamp()
            self.assertLess(half_past_one, opened)
            self.assertFalse(sup.schedule_at(half_past_one, False).open)
        self.assertTrue(sup.schedule_at(opened, False).open)

    def test_vienna_midnight_stays_closed(self) -> None:
        for text in ("2026-12-22 23:59", "2026-12-23 00:00", "2026-12-23 00:05", "2026-12-23 06:01"):
            self.assertFalse(self.at(text).open, text)

    def test_weekend_is_one_closure_and_switchable(self) -> None:
        for text in ("2026-12-18 22:55", "2026-12-19 12:00", "2026-12-20 12:00", "2026-12-21 07:59"):
            self.assertFalse(self.at(text).open, text)
            self.assertEqual(self.at(text).next_open, vienna("2026-12-21 08:00"))
        self.assertTrue(self.at("2026-12-19 12:00", weekend_off=False).open)
        self.assertEqual(self.at("2026-12-18 22:55", weekend_off=False).next_open, vienna("2026-12-19 08:00"))

    def test_weekend_switch_from_the_unit_environment(self) -> None:
        self.assertTrue(sup.config_from_env({"X": "1"}).weekend_off)
        self.assertTrue(sup.config_from_env({"IBGSS_WEEKEND_OFF": "1"}).weekend_off)
        self.assertFalse(sup.config_from_env({"IBGSS_WEEKEND_OFF": "0"}).weekend_off)


class WeekTests(HostTest):
    """Every timer run over clock changes and weekends."""

    def run_week(self, first: str, last: str, openings: list[str], **config) -> None:
        host = Host(self, vienna(first), **config)

        def check() -> None:
            schedule = sup.schedule_at(host.now, host.config.weekend_off)
            self.assertEqual(host.running, schedule.open, local(host.now))
            self.assertEqual(host.published()["state"], "api_ready" if schedule.open else "planned_off")

        host.run_until(vienna(last), check, coarse=True)
        self.assertEqual([local(at) for at in host.starts], openings)
        self.assertEqual(len(host.submissions), len(openings))
        self.assertEqual({(local(at)[-5:], how) for at, how in host.stops}, {("22:55", "stop")})
        self.assertEqual((set(host.codes), host.mails), ({0}, []))

    def test_normal_week_with_weekend_off(self) -> None:
        self.run_week("2026-12-17 05:00", "2026-12-22 23:30", [
            "Thu 2026-12-17 08:00", "Fri 2026-12-18 08:00", "Mon 2026-12-21 08:00", "Tue 2026-12-22 08:00",
        ])

    def test_weekend_option_off(self) -> None:
        self.run_week("2026-12-18 05:00", "2026-12-21 23:30", [
            "Fri 2026-12-18 08:00", "Sat 2026-12-19 08:00", "Sun 2026-12-20 08:00", "Mon 2026-12-21 08:00",
        ], weekend_off=False)

    def test_spring_and_autumn_mismatch(self) -> None:
        self.run_week("2026-03-06 05:00", "2026-03-09 23:30", ["Fri 2026-03-06 08:00", "Mon 2026-03-09 07:00"])
        self.run_week("2026-03-27 05:00", "2026-03-30 23:30", ["Fri 2026-03-27 07:00", "Mon 2026-03-30 08:00"])
        self.run_week("2026-10-23 05:00", "2026-10-26 23:30", ["Fri 2026-10-23 08:00", "Mon 2026-10-26 07:00"])
        self.run_week("2026-10-30 05:00", "2026-11-02 23:30", ["Fri 2026-10-30 07:00", "Mon 2026-11-02 08:00"])

    def test_clock_change_sundays_with_the_weekend_option_off(self) -> None:
        self.run_week("2027-03-13 05:00", "2027-03-15 09:00", [
            "Sat 2027-03-13 08:00", "Sun 2027-03-14 08:00", "Mon 2027-03-15 07:00",
        ], weekend_off=False)
        self.run_week("2026-10-31 05:00", "2026-11-02 09:00", [
            "Sat 2026-10-31 07:00", "Sun 2026-11-01 08:00", "Mon 2026-11-02 08:00",
        ], weekend_off=False)


class BudgetTests(HostTest):
    def test_reboot_does_not_start_a_second_time(self) -> None:
        host = self.opened()
        host.running = False
        host.now = vienna("2026-12-22 10:02")
        host.run_until(vienna("2026-12-22 22:30"), coarse=True)
        self.assertEqual((len(host.starts), host.stops), (1, []))
        self.assertEqual(len(host.mails), 1, "a real outage during the day still pages, once")
        self.assertIn("not running", host.mails[0])
        self.assertEqual((host.published()["state"], set(host.codes)), ("outage", {0}))
        host.run_until(vienna("2026-12-23 09:00"), coarse=True)
        self.assertEqual([local(at) for at in host.starts][1:], ["Wed 2026-12-23 08:00"])
        self.assertEqual(len(host.mails), 1, "the off time ended that incident")

    def test_the_next_day_s_outage_pages_again(self) -> None:
        host = self.opened()
        host.running = False
        host.run_until(vienna("2026-12-23 07:55"), coarse=True)
        host.start_effect = lambda: 1
        host.run_until(vienna("2026-12-23 09:00"))
        self.assertEqual(len(host.mails), 2)

    def test_daytime_api_loss_is_only_observed_and_paged(self) -> None:
        host = self.opened()
        host.api_after = None
        first = host.now
        host.run_until(vienna("2026-12-22 12:00"), lambda: self.assertTrue(host.mails or host.now < first + 1200))
        self.assertEqual((len(host.starts), host.stops, len(host.mails)), (1, [], 1))
        host.api_after = 1
        host.run_until(vienna("2026-12-22 12:10"))
        self.assertIn("recovered", host.mails[1])

    def test_container_recreated_by_hand_does_not_reopen_the_budget(self) -> None:
        host = self.opened()
        host.boot_container()
        host.run_until(vienna("2026-12-22 09:30"))
        host.running = False
        host.run_until(vienna("2026-12-22 22:30"), coarse=True)
        self.assertEqual(len(host.starts), 1)

    def test_gateway_already_running_at_the_opening_uses_the_day(self) -> None:
        host = Host(self, vienna("2026-12-22 07:58"))
        host.now = vienna("2026-12-22 07:59")
        host.boot_container()
        host.run_until(vienna("2026-12-22 09:00"))
        host.running = False
        host.run_until(vienna("2026-12-22 22:30"), coarse=True)
        self.assertEqual(host.starts, [])

    def test_supervisor_killed_between_reservation_and_start(self) -> None:
        host = Host(self, vienna("2026-12-22 07:58"))

        def crash() -> int:
            self.assertEqual(host.state().auto_day, "2026-12-22", "reserved on disk before the start command")
            self.assertEqual(host.state().attempt_day, "2026-12-22")
            raise Crash

        host.start_effect = crash
        with self.assertRaises(Crash):
            host.run_until(vienna("2026-12-22 08:30"))
        host.start_effect = None
        host.run_until(vienna("2026-12-23 09:00"), coarse=True)
        self.assertEqual(len(host.starts), 1, "an attempt without a result needs a person")
        self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 1))
        self.assertIn(sup.UNCLEAR_REASON, host.mails[0])

    def test_reservation_that_cannot_be_written_starts_nothing(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.disk_full = True
        host.tick()
        self.assertEqual((host.starts, host.codes), ([], [RED]))
        self.assertIn("could not be written", host.summary["reason"])
        host.disk_full = False
        host.run_until(vienna("2026-12-22 08:10"))
        self.assertEqual([local(at) for at in host.starts], ["Tue 2026-12-22 08:05"])

    def test_file_and_directory_are_synced_before_the_start(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        order: list[str] = []
        host.start_effect = lambda: order.append("start") or host.boot_container()
        real = sup.engine.atomic_write_state

        def write(path, value):
            if path == host.config.state_path:
                order.append("file")
            real(path, value)

        with mock.patch.object(sup.engine, "atomic_write_state", write), \
                mock.patch.object(sup, "fsync_directory", lambda _path: order.append("directory")):
            host.tick()
        self.assertEqual(order[:3], ["file", "directory", "start"])

    def test_busy_lock_spends_nothing_and_the_next_run_starts(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        with mock.patch.object(sup, "acquire_compose_lock", return_value=None):
            self.assertIn("lock is busy", host.tick()["reason"])
        self.assertEqual((host.starts, host.state().auto_day), ([], None))
        host.run_until(vienna("2026-12-22 08:10"))
        self.assertEqual([local(at) for at in host.starts], ["Tue 2026-12-22 08:05"])

    def waiting(self, seconds: float, then=lambda: None):
        """The compose lock is free only after a while."""

        def lock(_path):
            self.host.now += seconds
            then()
            return os.open(os.devnull, os.O_RDONLY)

        return mock.patch.multiple(sup, acquire_compose_lock=lock, release_compose_lock=mock.DEFAULT)

    def test_gateway_that_appeared_while_waiting_for_the_lock_is_not_recreated(self) -> None:
        self.host = host = Host(self, vienna("2026-12-22 08:00"))
        with self.waiting(10, host.boot_container):
            host.tick()
        self.assertEqual((host.starts, len(host.submissions)), ([], 1))
        self.assertEqual(host.summary["phase"], "api_ready")

    def test_day_change_while_waiting_for_the_lock_charges_the_new_day(self) -> None:
        # Codex 7: a request at 05:59:50, the lock 20 s later, New York midnight in between.
        self.host = host = Host(self, vienna("2026-12-22 05:59:50"))
        with self.waiting(20):
            host.tick(manual=True)
        self.assertEqual((len(host.starts), host.state().manual_day), (1, "2026-12-22"))
        host.running = False
        host.now = vienna("2026-12-22 06:30")
        host.tick(manual=True)
        self.assertEqual(len(host.starts), 1)

    def test_no_automatic_start_when_the_lock_is_free_only_after_noon(self) -> None:
        self.host = host = Host(self, vienna("2026-12-22 17:59:50"))
        with self.waiting(20):
            host.tick()
        self.assertEqual((host.starts, host.state().auto_day), ([], None))

    def test_no_automatic_start_when_the_checks_last_past_noon(self) -> None:
        host = Host(self, vienna("2026-12-22 17:59:50"))
        host.latency["image"] = 12
        host.tick()
        self.assertEqual((host.starts, host.state().auto_day), ([], None))
        self.assertIn("its time passed", host.summary["reason"])

    def test_host_down_at_the_opening_catches_up_once_that_morning(self) -> None:
        for back, starts in (
            ("2026-12-22 10:02", ["Tue 2026-12-22 10:05"]),
            ("2026-12-22 17:54", ["Tue 2026-12-22 17:55"]),
            ("2026-12-22 17:56", []),  # 18:00 Vienna is noon in New York.
            ("2026-12-22 23:30", []),
        ):
            with self.subTest(back=back):
                host = Host(self, vienna(back))
                host.run_until(vienna("2026-12-23 00:30"))
                self.assertEqual([local(at) for at in host.starts], starts)

    def test_several_missed_days_are_not_replayed(self) -> None:
        host = self.opened()
        host.running = False
        host.now = vienna("2026-12-30 09:01")
        host.run_until(vienna("2026-12-30 22:30"), coarse=True)
        self.assertEqual([local(at) for at in host.starts][1:], ["Wed 2026-12-30 10:00"])

    def test_no_start_without_state_clock_zone_data_guard_or_image(self) -> None:
        def missing(host):
            Path(host.config.state_path).unlink()

        def corrupt(host):
            Path(host.config.state_path).write_text('{"version": 2, "auto_day": null}')

        def old_schema(host):
            Path(host.config.state_path).write_text('{"phase": "api_ready", "restarts_this_outage": 0}')

        def clock(host):
            host.clock_ok = False

        def guard(host):
            host.guard_ok = False

        def image(host):
            host.image_ok = False

        def zone(_host):
            patch = mock.patch.object(sup, "ZoneInfo", side_effect=ZoneInfoNotFoundError("none"))
            patch.start()
            self.addCleanup(patch.stop)

        for breaks in (missing, corrupt, old_schema, clock, guard, image, zone):
            with self.subTest(breaks=breaks.__name__):
                host = Host(self, vienna("2026-12-22 07:58"))
                breaks(host)
                host.run_until(vienna("2026-12-22 20:00"), coarse=True)
                self.assertEqual((host.starts, len(host.mails)), ([], 1))
                # Red for as long as the error can be seen; the image is only looked at before a start.
                self.assertIn(RED, host.codes)
                self.assertEqual(host.codes[-1], 0 if breaks is image else RED)
                if breaks is image:
                    self.assertIn("pull it first", host.mails[0])
                    self.assertIsNone(host.state().auto_day)

    def test_inconsistent_state_is_corrupt(self) -> None:
        good = sup.SupervisorState(auto_day="2026-12-22").to_dict()
        self.assertFalse(sup.SupervisorState.from_dict(good).corrupt)
        for change in (
            {"phase": "halted"},  # Codex 9: the reason was lost
            {"phase": "halted", "halt_reason": "x"}, {"halt_reason": "x", "halt_at": 1.0},
            {"attempt_day": "2026-12-23"}, {"auto_day": None, "attempt_day": "2026-12-22"},
            {"auto_day": "22.12.2026"}, {"full_auth": 1}, {"logs_from": "1"}, {"version": 1}, {"extra": 1},
        ):
            with self.subTest(change=change):
                self.assertTrue(sup.SupervisorState.from_dict({**good, **change}).corrupt)

    def test_no_start_while_the_last_login_log_is_unreadable(self) -> None:
        host = self.opened()
        host.run_until(vienna("2026-12-22 23:30"), coarse=True)
        host.logs_ok = False
        host.run_until(vienna("2026-12-23 07:55"), coarse=True)
        self.assertEqual((host.summary["phase"], host.mails), ("planned_off", []), "no reason to wake anyone")
        host.run_until(vienna("2026-12-23 09:00"))
        self.assertEqual((len(host.starts), len(host.mails)), (1, 1))
        host.logs_ok = True
        host.run_until(vienna("2026-12-23 09:05"))
        self.assertEqual(len(host.starts), 2)

    def test_late_clock_synchronisation_still_starts_that_morning(self) -> None:
        host = Host(self, vienna("2026-12-22 07:58"))
        host.clock_ok = False
        host.run_until(vienna("2026-12-22 08:05"))
        host.clock_ok = True
        host.run_until(vienna("2026-12-22 22:30"), coarse=True)
        self.assertEqual([local(at) for at in host.starts], ["Tue 2026-12-22 08:10"])

    def test_cleared_corrupt_state_leaves_only_a_manual_start_that_day(self) -> None:
        host = Host(self, vienna("2026-12-22 07:31"))
        Path(host.config.state_path).write_text('{"phase": "api_ready", "restarts_this_outage": 0}')
        host.tick()
        self.assertEqual((host.summary["phase"], host.codes), ("halted", [RED]))
        host.clear()
        self.assertEqual((host.summary["phase"], host.codes[-1]), ("planned_off", 0))
        host.run_until(vienna("2026-12-22 09:00"))
        self.assertEqual(host.starts, [], "it may have started that day already")
        host.tick(manual=True)
        self.assertEqual((len(host.starts), host.summary["phase"]), (1, "api_ready"))

    def test_corrupt_state_leaves_a_running_gateway_alone_until_the_off_time(self) -> None:
        host = self.opened()
        Path(host.config.state_path).write_text("{")
        host.run_until(vienna("2026-12-22 22:50"), coarse=True)
        self.assertTrue(host.running)
        host.run_until(vienna("2026-12-22 23:00"))
        self.assertFalse(host.running)
        host.run_until(vienna("2026-12-23 12:00"), coarse=True)
        self.assertEqual(len(host.starts), 1)

    def test_corrupt_state_and_no_guard_ends_the_session(self) -> None:
        host = self.opened()
        Path(host.config.state_path).write_text("{")
        host.guard_ok = False
        host.tick()
        self.assertEqual((host.running, host.summary["phase"]), (False, "halted"))


class ManualStartTests(HostTest):
    def test_one_manual_start_outside_the_schedule_until_the_next_stop(self) -> None:
        host = Host(self, vienna("2026-12-19 10:01"))  # Saturday
        host.tick(manual=True)
        self.assertEqual((host.summary["phase"], host.codes), ("api_ready", [0]))
        host.run_until(vienna("2026-12-19 14:00"))
        self.assertTrue(host.running)
        host.running = False
        host.tick(manual=True)
        self.assertIn("manual start refused", host.summary["reason"])
        self.assertEqual((host.codes[-1], len(host.starts)), (RED, 1))
        host.run_until(vienna("2026-12-20 10:00"), coarse=True)
        self.assertEqual(host.mails, [])
        host.tick(manual=True)
        host.run_until(vienna("2026-12-20 22:50"), coarse=True)
        self.assertTrue(host.running)
        host.run_until(vienna("2026-12-20 23:00"))
        self.assertFalse(host.running)
        self.assertEqual(len(host.starts), 2)

    def test_manual_start_before_the_opening_is_that_day_s_automatic_one(self) -> None:
        host = Host(self, vienna("2026-12-22 06:31"))
        host.tick(manual=True)
        host.running = False
        host.run_until(vienna("2026-12-22 12:00"), coarse=True)
        self.assertEqual(len(host.starts), 1, "a second login that day needs a person")

    def test_second_login_of_a_day_is_the_last_one(self) -> None:
        host = self.opened()
        host.running = False
        host.tick(manual=True)
        self.assertEqual((host.summary["phase"], len(host.starts)), ("api_ready", 2))
        self.assertEqual((host.summary["auto_day"], host.summary["manual_day"]), ("2026-12-22", "2026-12-22"))
        host.running = False
        host.tick(manual=True)
        host.run_until(vienna("2026-12-22 22:30"), coarse=True)
        self.assertEqual(len(host.submissions), 2)

    def test_manual_start_is_refused_while_running_and_without_the_guard(self) -> None:
        host = self.opened()
        host.tick(manual=True)
        self.assertEqual((len(host.starts), host.codes[-1]), (1, RED))
        self.assertFalse(Path(host.config.manual_start_path).exists())
        host.running = host.guard_ok = False
        host.tick(manual=True)
        self.assertEqual(len(host.starts), 1)

    def test_old_request_is_dropped(self) -> None:
        host = Host(self, vienna("2026-12-19 10:01"))
        Path(host.config.manual_start_path).touch()
        os.utime(host.config.manual_start_path, (host.now - 601, host.now - 601))
        host.tick()
        self.assertEqual(host.starts, [])
        self.assertFalse(Path(host.config.manual_start_path).exists())


class HaltTests(HostTest):
    EVIDENCE = {
        "rejected": ((30, REJECTED),),
        "rejected after the re-login dialog": ((30, "IBC: Re-login is required"), (31, REJECTED)),
        "login failed dialog": ((30, "IBC: Login failed"), (30, "IBC: Cold restart in progress")),
        "login error dialog": ((30, "IBC: Login error message:"),),
        "locked": ((30, "IBC: Too many failed login attempts. Please wait 4 minutes & 47 seconds"),),
        "account locked": ((30, "Your account has been locked"),),
        "second factor": ((30, "IBC: Second Factor Authentication initiated"),),
        "token resume": ((2, TOKEN_LOGIN),),
    }

    def assertHalted(self, host: Host, until: str = "2026-12-23 08:10") -> None:
        """Stopped, paged once, green, and nothing starts until a clear."""
        self.assertFalse(host.running)
        self.assertEqual((host.summary["phase"], host.codes[-1], len(host.mails)), ("halted", 0, 1))
        self.assertNoLoginAfter(host)
        host.run_until(vienna("2026-12-22 09:30"))
        host.run_until(vienna(until), coarse=True)
        self.assertNoLoginAfter(host)
        self.assertEqual((len(host.mails), host.published()["state"]), (1, "halted"))
        self.assertEqual(set(host.codes), {0})

    def test_evidence_during_startup(self) -> None:
        for name, lines in self.EVIDENCE.items():
            with self.subTest(name):
                host = Host(self, vienna("2026-12-22 08:00"))
                host.login, host.api_after = lines, None
                host.tick()
                self.assertHalted(host, "2026-12-29 12:00" if name == "rejected" else "2026-12-23 08:10")

    def test_evidence_outranks_health_and_later_success_lines(self) -> None:
        for name, lines in self.EVIDENCE.items():
            with self.subTest(name):
                host = Host(self, vienna("2026-12-22 08:00"))
                host.guard_kills = False  # so that the later line and the healthy API are there to see
                host.tick()
                self.assertEqual(host.summary["phase"], "api_ready")
                for _, text in lines:
                    host.log(text)
                host.log("IBC: Login has completed")
                host.run_until(vienna("2026-12-22 08:10"))
                self.assertFalse(host.running)
                self.assertEqual(host.stops[0][1], "kill", "no clean stop of 90 seconds after a halt line")
                self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 1))

    def test_slow_docker_does_not_delay_the_kill(self) -> None:
        # Codex 2: the pusher probe takes 15 s and the rejection comes right after a log poll.
        for login in (REJECTED_LOGIN, GOOD_LOGIN):
            host = Host(self, vienna("2026-12-22 08:00"))
            host.latency.update(logs=15, scan=10)
            host.login = login
            host.tick()
            if login is GOOD_LOGIN:
                host.now = vienna("2026-12-22 14:00:30")
                host.log(REJECTED)
                host.run_until(vienna("2026-12-22 14:05"))
            self.assertLess(host.kills[0] - host.halt_lines[0], 7)
            self.assertNoLoginAfter(host)
            self.assertEqual(host.summary["phase"], "halted")

    def test_supervisor_killed_during_the_login(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login = REJECTED_LOGIN

        def crash() -> int:
            host.boot_container()
            raise Crash

        host.start_effect = crash
        with self.assertRaises(Crash):
            host.tick()
        host.run_until(vienna("2026-12-22 08:05"))
        self.assertHalted(host)

    def test_compose_error_although_the_container_started(self) -> None:
        # Codex 3: the login is watched whatever Compose reports.
        for login, phase in ((REJECTED_LOGIN, "halted"), (GOOD_LOGIN, "api_ready")):
            for delay in (0, 20):
                with self.subTest(phase=phase, delay=delay):
                    host = Host(self, vienna("2026-12-22 08:00"))
                    host.login = login

                    def fails(host=host, delay=delay) -> int:
                        heapq.heappush(host.events, (host.now + delay, next(host.order), host.boot_container))
                        host.now += 1
                        return 1

                    host.start_effect = fails
                    host.tick()
                    self.assertEqual((host.summary["phase"], len(host.submissions)), (phase, 1))
                    self.assertLess(host.now, vienna("2026-12-22 08:04"))

    def test_start_command_that_starts_nothing_ends_unclear(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.start_effect = lambda: 1
        host.tick()
        self.assertEqual((host.summary["phase"], len(host.mails), host.codes), ("halted", 1, [0]))
        self.assertIn(sup.UNCLEAR_REASON, host.mails[0])
        host.start_effect = None
        host.clear()
        self.assertEqual(len(host.starts), 1, "no automatic second start")
        host.tick(manual=True)
        self.assertEqual((host.summary["phase"], len(host.starts)), ("api_ready", 2))

    def test_lost_container_and_log_of_an_open_attempt(self) -> None:
        # Codex 4: manual start, supervisor killed, rejection, then a cleanup deletes container and log.
        for marker_lost in (False, True):
            with self.subTest(marker_lost=marker_lost):
                host = Host(self, vienna("2026-12-22 07:30"))
                host.login = REJECTED_LOGIN

                def crash(host=host) -> int:
                    host.boot_container()
                    raise Crash

                host.start_effect = crash
                with self.assertRaises(Crash):
                    host.tick(manual=True)
                host.now = vienna("2026-12-22 07:33")
                host.exists, host.lines = False, []
                if marker_lost:
                    host.marker.unlink()
                host.run_until(vienna("2026-12-22 09:00"))
                self.assertNoLoginAfter(host)
                self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 1))
                self.assertIn(sup.UNCLEAR_REASON if marker_lost else "the login was rejected", host.mails[0])

    def test_full_disk(self) -> None:
        # Codex 5: nothing that has to be written may come before the stop.
        for guard_kills in (True, False):
            with self.subTest(guard_kills=guard_kills):
                host = self.opened()
                host.disk_full, host.guard_kills = True, guard_kills
                host.now = vienna("2026-12-22 14:04:55")
                host.log(REJECTED)
                host.run_until(vienna("2026-12-22 14:05"))
                self.assertFalse(host.running)
                self.assertNoLoginAfter(host)
                self.assertEqual((host.summary["phase"], host.codes[-1], host.mails), ("halted", RED, []))
                self.assertEqual(host.published()["state"], "halted")
                host.disk_full = False
                host.run_until(vienna("2026-12-23 09:00"), coarse=True)
                self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 1), "paged as soon as it can")
                self.assertNoLoginAfter(host)

    def test_halt_line_counts_although_the_rest_of_the_log_is_lost(self) -> None:
        # Codex 8: a flood after the rejection.
        host = self.opened()
        host.guard_kills, host.logs_ok = False, False
        host.log(REJECTED)
        host.run_until(vienna("2026-12-22 08:35"))
        self.assertEqual((host.running, host.summary["phase"]), (False, "halted"))

    def test_rejection_missed_by_a_dead_supervisor_blocks_the_next_morning(self) -> None:
        host = self.opened()
        host.now = vienna("2026-12-22 14:00")
        host.log(REJECTED)
        host.now = vienna("2026-12-23 07:59")
        host.run_until(vienna("2026-12-23 12:00"), coarse=True)
        self.assertNoLoginAfter(host)
        self.assertEqual(host.summary["phase"], "halted")

    def test_halt_pages_even_when_an_outage_was_already_announced(self) -> None:
        host = self.opened()
        host.api_after = None
        host.run_until(vienna("2026-12-22 09:00"))
        self.assertEqual(len(host.mails), 1)
        host.log(REJECTED)
        host.run_until(vienna("2026-12-22 10:00"))
        self.assertEqual(len(host.mails), 2)
        self.assertIn("the login was rejected", host.mails[1])

    def test_unfinished_login_is_a_halt_of_its_own_kind(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login, host.api_after = ((2, FULL_LOGIN), (20, "IBC: Login attempt: 1")), None
        host.tick()
        self.assertFalse(host.running)
        self.assertEqual([how for _, how in host.stops], ["stop"])
        self.assertIn(sup.UNFINISHED_REASON, host.mails[0])

    def test_real_reason_replaces_an_unclear_end(self) -> None:
        # The guard could not write its marker at first; the unclear halt must not hide a rejection.
        host = Host(self, vienna("2026-12-22 08:00"))
        host.start_effect = lambda: 1
        host.tick()
        unclear = host.published()["incident"]
        host.marker.write_text(json.dumps({"at": host.now - 30, "reason": "the login was rejected"}))
        host.tick(clear=unclear)
        self.assertEqual((host.summary["phase"], host.codes[-1]), ("halted", RED))
        self.assertIn("the login was rejected", host.mails[-1])
        self.assertEqual(len(host.mails), 2)

    def test_unreadable_marker_counts_as_a_rejection(self) -> None:
        host = Host(self, vienna("2026-12-22 07:55"))
        host.marker.write_text("{")
        os.utime(host.marker, (host.now, host.now))
        host.run_until(vienna("2026-12-22 08:30"))
        self.assertEqual((host.starts, host.summary["phase"]), ([], "halted"))

    def test_halted_gateway_that_does_not_stop_fails_the_unit(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login, host.guard_kills, host.stop_works = REJECTED_LOGIN, False, False
        host.tick()
        self.assertEqual((host.summary["phase"], host.codes[-1]), ("halted", RED))
        self.assertIn("STILL RUNNING", host.mails[0])
        host.stop_works = True
        host.run_until(vienna("2026-12-22 08:10"))
        self.assertEqual((host.running, host.codes[-1]), (False, 0))

    def test_harmless_lines_do_not_halt(self) -> None:
        for text in (
            ".>\t\ton2fatimeout: exit", "IBC: Auto logoff time set to 11:00 PM",
            "IBC: Configuration tasks completed: Lock and Exit", "IBC: Login dialog WINDOW_OPENED: LoginState is LOGGED_OUT",
            "socat[4711] N opening connection to AF=2 127.0.0.1:4002", FULL_LOGIN, "IBC: Re-login is required",
        ):
            self.assertIsNone(sup.halt_reason(text), text)


class ClearTests(HostTest):
    def halted(self) -> Host:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login = REJECTED_LOGIN
        host.tick()
        self.assertEqual(host.summary["phase"], "halted")
        return host

    def test_clear_allows_one_manual_start_that_day_and_no_automatic_one(self) -> None:
        host = self.halted()
        host.tick(manual=True)
        self.assertEqual((host.summary["phase"], len(host.starts), host.codes[-1]), ("halted", 1, RED))
        host.clear()
        self.assertIn("operator-clear", host.summary["notes"])
        self.assertEqual((host.summary["phase"], host.codes[-1]), ("outage", 0))
        host.run_until(vienna("2026-12-22 09:00"))
        self.assertEqual(len(host.starts), 1)
        host.login = GOOD_LOGIN
        host.tick(manual=True)
        self.assertEqual((host.summary["phase"], len(host.starts)), ("api_ready", 2))
        host.run_until(vienna("2026-12-23 09:00"), coarse=True)
        self.assertEqual([local(at) for at in host.starts][2:], ["Wed 2026-12-23 08:00"])

    def test_rejected_manual_start_before_the_opening(self) -> None:
        # Codex 1: 07:30 manual login, rejected, 07:45 clear, 08:00 nothing.
        host = Host(self, vienna("2026-12-22 07:30"))
        host.login = REJECTED_LOGIN
        host.tick(manual=True)
        host.now = vienna("2026-12-22 07:45")
        host.clear()
        self.assertEqual((host.summary["phase"], host.codes[-1]), ("planned_off", 0))
        host.run_until(vienna("2026-12-22 22:30"), coarse=True)
        host.tick(manual=True)
        self.assertNoLoginAfter(host)

    def test_rejection_after_a_clear_pages_again(self) -> None:
        host = self.halted()
        host.run_until(vienna("2026-12-23 09:01"), coarse=True)
        host.clear()  # Cleared the next morning: that day's automatic start follows.
        self.assertEqual((len(host.starts), len(host.mails)), (2, 2))
        self.assertEqual(host.summary["phase"], "halted")
        self.assertIn("the login was rejected", host.mails[1])

    def test_refusal_of_a_foreign_start_spends_the_day_too(self) -> None:
        host = Host(self, vienna("2026-12-22 07:10"))
        host.login = REJECTED_LOGIN
        host.boot_container()  # not by the supervisor, so nothing was reserved
        host.run_until(vienna("2026-12-22 07:20"))
        host.clear()
        self.assertIn("operator-clear", host.summary["notes"])
        host.run_until(vienna("2026-12-22 12:00"), coarse=True)
        self.assertNoLoginAfter(host)

    def refused(self, host: Host, why: str) -> None:
        self.assertIn(why, host.summary["reason"])
        self.assertEqual((host.codes[-1], host.summary["phase"]), (RED, host.published()["state"]))
        self.assertFalse(Path(host.config.operator_clear_path).exists())

    def test_clear_without_a_halt_does_not_wait_for_one(self) -> None:
        # Codex 6: a queued clear must not swallow the next rejection.
        host = Host(self, vienna("2026-12-22 07:51"))
        host.tick(clear="")
        self.refused(host, "there is no halt")
        host.login = REJECTED_LOGIN
        host.run_until(vienna("2026-12-22 08:30"))
        self.assertEqual((host.summary["phase"], len(host.submissions)), ("halted", 1))

    def test_clear_for_another_incident(self) -> None:
        host = self.halted()
        first = host.published()["incident"]
        self.assertIn(first, host.mails[0])
        host.now += 60
        host.boot_container()  # somebody starts it by hand, and it is refused again
        host.now += 40
        host.tick(clear=first)
        self.refused(host, "does not name the open halt")
        self.assertNotEqual(host.published()["incident"], first)
        self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 2))
        host.clear()
        self.assertIn("operator-clear", host.summary["notes"])

    def test_clear_while_the_gateway_runs_or_its_log_is_unreadable(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login, host.guard_kills, host.stop_works = REJECTED_LOGIN, False, False
        host.resubmit = lambda *_: None  # one refused login, then nothing: the incident stays the same
        host.tick()
        host.now = vienna("2026-12-22 08:40")  # the rejection is older than any look back
        host.clear()
        self.refused(host, "not confirmed stopped")
        host.stop_works = True
        host.tick()
        host.logs_ok = False
        host.clear()
        self.refused(host, "readable log")
        self.assertEqual(host.summary["phase"], "halted")

    def test_clear_does_not_move_the_cursor_over_unread_lines(self) -> None:
        host = self.halted()
        host.logs_ok = False
        before = host.state().logs_from
        host.now += 600
        host.clear()
        self.assertEqual(host.state().logs_from, before)
        host.logs_ok = True
        started = host.now
        host.clear()
        self.assertIn("operator-clear", host.summary["notes"])
        self.assertLess(host.state().logs_from, started, "only up to what was read")


class GuardTests(HostTest):
    def test_guard_that_comes_back_quickly_is_no_incident(self) -> None:
        host = self.opened()
        host.guard_ok = False
        self.assertTrue(host.running)
        heapq.heappush(host.events, (host.now + 5, next(host.order), host.guard_back))
        host.tick()
        self.assertEqual((host.summary["phase"], host.mails, host.stops), ("api_ready", [], []))

    def test_guard_that_stays_away_is_an_alarm_and_ends_the_session(self) -> None:
        host = self.opened()
        host.guard_ok = False
        lost = host.now
        host.tick()
        self.assertFalse(host.running)
        self.assertLess(host.stops[0][0] - lost, 90)
        self.assertEqual((len(host.mails), host.codes[-1]), (1, RED))
        self.assertIn("log guard", host.mails[0])
        host.guard_ok = True
        host.run_until(vienna("2026-12-22 12:00"), coarse=True)
        self.assertEqual((len(host.starts), len(host.mails)), (1, 1))
        host.tick(manual=True)
        self.assertEqual(host.summary["phase"], "api_ready")

    def test_rejection_while_the_guard_is_away(self) -> None:
        host = self.opened()
        host.guard_ok = False
        host.log(REJECTED)
        heapq.heappush(host.events, (host.now + 1.5, next(host.order), host.guard_back))
        host.run_until(vienna("2026-12-22 08:35"))
        self.assertNoLoginAfter(host)
        self.assertEqual(host.summary["phase"], "halted")

    def test_sign_of_life_must_be_fresh(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "alive"
            config = fixture.cfg(Path(directory), guard_heartbeat=str(path))
            self.assertFalse(sup.guard_answers(config))
            path.touch()
            for age, expected in ((0, True), (14, True), (16, False), (-5, False)):
                with mock.patch.object(sup.time, "time", return_value=path.stat().st_mtime + age):
                    self.assertIs(sup.guard_answers(config), expected, age)


class StopTests(HostTest):
    def evening(self) -> Host:
        host = self.opened()
        host.run_until(vienna("2026-12-22 22:50"), coarse=True)
        self.assertTrue(host.running)
        return host

    def test_failed_stop_is_an_alarm_and_not_planned_off(self) -> None:
        host = self.evening()
        host.stop_works = False
        host.run_until(vienna("2026-12-22 22:55"))
        self.assertEqual((host.summary["phase"], host.codes[-1], len(host.mails)), ("outage", RED, 1))
        self.assertIn("STILL RUNNING", host.mails[0])
        host.stop_works = True
        host.run_until(vienna("2026-12-22 23:00"))
        self.assertEqual((host.summary["phase"], host.codes[-1], len(host.stops)), ("planned_off", 0, 2))

    def test_unconfirmed_stop_pages_even_when_the_logoff_works(self) -> None:
        # Codex 10: Docker does not answer at 22:55, the gateway's own logoff ends it at 23:00.
        for earlier_outage in (False, True):
            with self.subTest(earlier_outage=earlier_outage):
                host = self.evening()
                if earlier_outage:
                    host.api_after = None
                    host.now = vienna("2026-12-22 22:31") if host.now < vienna("2026-12-22 22:31") else host.now
                    host.tick()
                    host.now += 0
                before = len(host.mails)
                host.docker_ok = False
                host.run_until(vienna("2026-12-22 22:59"))
                self.assertEqual((len(host.mails), host.codes[-1]), (before + 1, RED))
                self.assertIn("could not be confirmed", host.mails[-1])
                host.docker_ok, host.running = True, False
                host.run_until(vienna("2026-12-22 23:10"))
                self.assertEqual((host.summary["phase"], host.codes[-1], len(host.mails)), ("planned_off", 0, before + 1))

    def test_failed_stop_is_not_absorbed_by_an_announced_outage(self) -> None:
        host = self.opened()
        host.api_after = None
        host.run_until(vienna("2026-12-22 22:50"), coarse=True)
        self.assertEqual(len(host.mails), 1)
        host.stop_works = False
        host.run_until(vienna("2026-12-22 22:55"))
        self.assertEqual(len(host.mails), 2)
        self.assertIn("STILL RUNNING", host.mails[1])

    def test_evening_stop_with_a_full_disk(self) -> None:
        host = self.evening()
        host.disk_full = True
        host.run_until(vienna("2026-12-22 22:55"))
        self.assertEqual((host.running, host.codes[-1]), (False, RED))

    def test_undelivered_page_is_sent_later_and_stays_red_until_then(self) -> None:
        host = self.evening()
        host.stop_works = host.mail_ok = False
        host.run_until(vienna("2026-12-22 22:55"))
        host.stop_works = True
        host.run_until(vienna("2026-12-22 23:00"))
        self.assertEqual((host.summary["phase"], host.codes[-1]), ("planned_off", sup.engine.EXIT_UNDELIVERED))
        host.mail_ok = True
        host.run_until(vienna("2026-12-22 23:10"))
        self.assertEqual((len(host.mails), host.codes[-1]), (1, 0))
        host.run_until(vienna("2026-12-23 09:00"), coarse=True)
        self.assertEqual((len(host.mails), host.summary["phase"]), (1, "api_ready"))

    def test_silent_docker_later_at_night_pages_only_when_it_lasts(self) -> None:
        host = self.evening()
        host.run_until(vienna("2026-12-23 02:00"), coarse=True)
        host.docker_ok = False
        host.tick()
        self.assertEqual((host.summary["phase"], host.mails), ("outage", []))
        host.run_until(vienna("2026-12-23 02:20"))
        self.assertEqual(len(host.mails), 1)

    def test_gateway_started_by_anything_else_at_night_is_stopped(self) -> None:
        host = self.evening()
        host.run_until(vienna("2026-12-23 02:00"), coarse=True)
        host.boot_container()
        host.run_until(vienna("2026-12-23 02:05"))
        self.assertEqual((host.running, host.mails), (False, []))

    def test_stop_command_is_bounded_and_confirmed_by_docker(self) -> None:
        config = fixture.cfg(Path("/nonexistent"))
        for kill, command in ((False, (["stop", "-t", "90", "ib-gateway"], 120)), (True, (["kill", "ib-gateway"], 15))):
            for status, result in (("Exited (143) 1 second ago", True), ("Up 15 hours", False), ("", True), (None, None)):
                calls = []

                def docker(_config, args, timeout=15, status=status, calls=calls):
                    calls.append((args, timeout))
                    if args[0] == "ps" and status is None:
                        return sup.DockerResult(kind="timeout")
                    return sup.DockerResult(kind="ok", stdout=f"{status}\n" if status else "")

                with mock.patch.object(sup, "docker_command", docker):
                    self.assertIs(sup.stop_gateway(config, kill=kill), result)
                self.assertEqual(calls[0], command)


class PrerequisiteTests(HostTest):
    def test_saved_login_tokens_are_removed_before_the_start(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        inside = [host.settings / "autorestart", host.settings / "abc" / "autorestart", host.settings / "a/b/autorestart"]
        kept = [host.settings / "jts.ini", host.settings / "abc" / "autorestart.log", host.settings / "abc" / "ibg.xml"]
        for path in (*inside, *kept):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")
        host.start_effect = lambda: self.assertFalse([p for p in inside if p.exists()]) or host.boot_container()
        host.tick()
        self.assertEqual(len(host.starts), 1)
        self.assertTrue(all(path.exists() for path in kept))

    def test_symlinks_and_paths_outside_are_not_touched(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, outside = Path(directory) / "settings", Path(directory) / "outside"
            for path in (root / "real", outside):
                path.mkdir(parents=True)
            (outside / "autorestart").write_text("x")
            (root / "linked").symlink_to(outside)
            (root / "real" / "autorestart").symlink_to(outside / "autorestart")
            (root / "autorestart").mkdir()
            (root / "autorestart" / "autorestart").write_text("x")
            sup.remove_login_tokens(str(root))
            self.assertTrue((outside / "autorestart").exists())
            self.assertTrue((root / "real" / "autorestart").is_symlink())
            self.assertFalse((root / "autorestart" / "autorestart").exists())
            alias = Path(directory) / "alias"
            alias.symlink_to(root)
            for unsafe in (alias, Path(directory) / "missing"):
                with self.assertRaises(OSError):
                    sup.remove_login_tokens(str(unsafe))

    def test_token_that_cannot_be_removed_starts_nothing(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        with mock.patch.object(sup, "remove_login_tokens", side_effect=PermissionError):
            self.assertIn("could not be removed", host.tick()["reason"])
        self.assertEqual(host.starts, [])
        self.assertIsNone(host.state().auto_day)

    def test_bad_password_file_pages_once_and_spends_nothing(self) -> None:
        def empty(host):
            host.password.chmod(0o600)
            host.password.write_text("")

        def unreadable(host):
            host.password.chmod(0o000)

        def directory(host):
            host.password.unlink()
            host.password.mkdir()

        for breaks, reason in ((empty, "empty"), (unreadable, "not readable"), (directory, "not readable")):
            with self.subTest(breaks=breaks.__name__):
                host = Host(self, vienna("2026-12-22 07:58"))
                breaks(host)
                host.run_until(vienna("2026-12-22 11:00"))
                self.assertEqual((host.starts, len(host.mails)), ([], 1))
                self.assertIn(reason, host.mails[0])
                self.assertEqual(host.codes[-1], sup.EXIT_SESSION_PROBLEM)
                self.assertIsNone(host.state().auto_day)
        host.password.rmdir()
        host.password.write_text("x")
        host.run_until(vienna("2026-12-22 11:30"))
        self.assertEqual([local(at) for at in host.starts], ["Tue 2026-12-22 11:05"])

    def test_password_readability_is_judged_for_the_gateway_user(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "password"
            path.write_text("x")
            other = os.getuid() + 12345
            for mode, uid, readable in (
                (0o400, os.getuid(), True), (0o004, os.getuid(), False), (0o400, other, False), (0o404, other, True),
            ):
                path.chmod(mode)
                self.assertEqual(sup.password_file_problem(str(path), uid) is None, readable, (oct(mode), uid))

    def test_clock_check_accepts_only_a_clear_yes(self) -> None:
        for code, text, expected in ((0, "yes\n", True), (0, "no\n", False), (1, "yes\n", False), (0, "", False)):
            result = subprocess.CompletedProcess([], code, stdout=text, stderr="")
            with mock.patch.object(sup.subprocess, "run", return_value=result):
                self.assertIs(sup.clock_synchronised(), expected)
        for error in (FileNotFoundError("timedatectl"), subprocess.TimeoutExpired("timedatectl", 10)):
            with mock.patch.object(sup.subprocess, "run", side_effect=error):
                self.assertIs(sup.clock_synchronised(), False)


class StatusFileTests(HostTest):
    def test_status_file_is_public_small_and_free_of_private_data(self) -> None:
        host = Host(self, vienna("2026-12-22 07:55"))
        host.tick()
        path = Path(host.config.status_path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
        self.assertEqual(host.published(), {
            "state": "planned_off", "incident": None, "next_opening": "2026-12-22T08:00:00+01:00",
            "updated_at": "2026-12-22T06:55:00+00:00",
        })
        self.assertEqual(host.summary["next_opening"], "2026-12-22T08:00:00+01:00")
        states: list[str] = []
        host.start_effect = lambda: states.append(host.published()["state"]) or host.boot_container()
        real = sup.write_status
        with mock.patch.object(sup, "write_status", lambda p, d, now: states.append(d.phase) or real(p, d, now)):
            host.run_until(vienna("2026-12-22 08:00"))
        self.assertEqual(list(dict.fromkeys(states)), ["planned_off", "starting", "api_ready"])
        self.assertEqual(host.published()["next_opening"], "2026-12-23T08:00:00+01:00")

    def test_unwritable_status_does_not_hide_a_halt(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"), status_path="/nonexistent/status.json")
        host.login = REJECTED_LOGIN
        host.tick()
        self.assertEqual((host.summary["phase"], len(host.mails), host.running), ("halted", 1, False))
        self.assertEqual(host.codes[-1], RED)


if __name__ == "__main__":
    unittest.main()
