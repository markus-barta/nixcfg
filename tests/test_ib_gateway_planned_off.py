"""OPS-1127: planned nightly off time, one login per day, no login after a rejection.

A simulated host drives the real main() through whole days: real schedule, state
file, log collector, reservation, token removal and paging. Only Docker, Compose,
the clock and the mail relay are fakes. No broker, no network, no credentials.
"""

from __future__ import annotations

import io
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


def vienna(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=VIENNA).timestamp()


def local(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, VIENNA).strftime("%a %Y-%m-%d %H:%M")


class Crash(BaseException):
    """Power loss: no handler of the supervisor may swallow it."""


class Host:
    """hsb0 as the supervisor sees it."""

    def __init__(self, test: unittest.TestCase, now: float, **config) -> None:
        directory = tempfile.TemporaryDirectory()
        test.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.settings = self.root / "tws_settings"
        self.settings.mkdir()
        self.password = self.root / "password"
        self.password.write_text("x")
        self.password.chmod(0o400)
        self.config = fixture.cfg(
            self.root, alert_enable=True, alert_transport="email-agent-bus",
            settings_dir=str(self.settings), password_file=str(self.password),
            gateway_uid=os.getuid(), **config,
        )
        self.now = now
        self.running = False
        self.exists = False
        self.generation = 0
        self.started_at = 0.0
        self.login = GOOD_LOGIN      # (seconds after the start, log line) of the next container
        self.lines: list[tuple[float, str]] = []
        self.api_after: float | None = 70
        self.gateway_ok = True
        self.clock_ok = True
        self.docker_ok = True
        self.logs_ok = True
        self.stop_works = True
        self.start_effect = None     # replaces the effect of the start command
        self.starts: list[float] = []
        self.stops: list[float] = []
        self.mails: list[str] = []
        self.mail_ok = True
        self.codes: list[int] = []
        self.summary: dict = {}
        sup.save_supervisor_state(self.config.state_path, sup.SupervisorState())
        for target, name, value in (
            (sup, "config_from_env", lambda: self.config),
            (sup, "docker_command", self.docker),
            (sup, "observe_login_logs", self.logs),
            (sup, "apply_compose_start", self.start),
            (sup, "clock_synchronised", lambda: self.clock_ok),
            (sup.time, "time", lambda: self.now),
            (sup.time, "sleep", self.sleep),
            (os, "fsync", lambda _fd: None),
            (notification_delivery, "declared_senders", lambda *_: {"email": self.mail}),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            test.addCleanup(patch.stop)

    # Fakes -----------------------------------------------------------------
    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def mail(self, text: str, _event: str) -> bool:
        if self.mail_ok:
            self.mails.append(text)
        return self.mail_ok

    def start(self, config) -> int:
        """The Compose start command: always a new container and a new password login."""
        assert config is self.config
        self.starts.append(self.now)
        if self.start_effect is not None:
            return self.start_effect()
        return self.boot_container()

    def boot_container(self) -> int:
        self.now += 5
        self.exists = self.running = True
        self.generation += 1
        self.started_at = self.now
        self.lines = [(self.now + delay, text) for delay, text in self.login]
        return 0

    def api_up(self) -> bool:
        return self.running and self.api_after is not None and self.now >= self.started_at + self.api_after

    def docker(self, _config, args, timeout=15):
        del timeout
        ok = lambda text="": sup.DockerResult(kind="ok", stdout=text)  # noqa: E731
        if not self.docker_ok:
            return sup.DockerResult(kind="timeout")
        command = " ".join(args)
        if args[0] == "ps":
            status = "Up 1 minute (healthy)" if self.running else "Exited (0) 1 minute ago"
            return ok(f"c{self.generation}\t{status}\n" if self.exists else "")
        if args[0] == "stop":
            self.stops.append(self.now)
            self.now += 10
            self.running = self.running and not self.stop_works
            return ok()
        if args[0] == "exec":
            assert self.running, "exec into a stopped container"
            if "/proc/net/tcp" in command:
                return ok(fixture.PROC_API_AND_RELAY if self.api_up() else fixture.PROC_RELAY_ONLY)
            if "/proc/1/stat" in command:
                btime = int(self.started_at) - 1000
                ticks = round((self.started_at - btime) * sup.clk_tck())
                return ok(fixture.fake_proc1_stat(ticks) + f"btime {btime}\n")
            return ok()
        assert args[0] == "logs" and args[-1] == "joe-board-pusher", command
        push = json.dumps({"generatedAt": "x", "gateway": self.api_up() and self.gateway_ok})
        return ok(sup.docker_since_stamp(self.now) + " " + push)

    def logs(self, _config, since):
        if not self.logs_ok:
            return sup.LogCollectResult(kind="overflow")
        stamped = [
            datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z") + " " + text
            for at, text in self.lines if at <= self.now
        ]
        return sup.collect_meaningful_events_from_lines(stamped, since)

    # Driving ---------------------------------------------------------------
    def tick(self, *, clear: bool = False, manual: bool = False) -> dict:
        """One timer run, like systemd: the process result and the journal summary."""
        for wanted, path in ((clear, self.config.operator_clear_path), (manual, self.config.manual_start_path)):
            if wanted:
                Path(path).touch()
                os.utime(path, (self.now, self.now))
        output = io.StringIO()
        with redirect_stdout(output):
            self.codes.append(sup.main())
        self.summary = json.loads(output.getvalue().splitlines()[-1])
        return self.summary

    def run_until(self, end: float, each=None, coarse: bool = False) -> None:
        """The timer grid. A run that takes longer than a slot skips it, as in systemd.

        coarse keeps every run around the openings and stops, and one per hour between them.
        """
        while True:
            hour = datetime.fromtimestamp(self.now, VIENNA).hour
            step = 3600 if coarse and hour not in (6, 7, 8, 22, 23) else 300
            slot = (self.now // step + 1) * step
            if slot > end:
                self.now = max(self.now, end)
                return
            self.now = slot
            self.tick()
            if each:
                each()

    def state(self):
        return sup.load_supervisor_state(self.config.state_path)

    def published(self) -> dict:
        return json.loads(Path(self.config.status_path).read_text())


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


class WeekTests(unittest.TestCase):
    """Every timer run over clock changes and weekends."""

    def run_week(self, first: str, last: str, openings: list[str], **config) -> None:
        host = Host(self, vienna(first), **config)

        def check() -> None:
            schedule = sup.schedule_at(host.now, host.config.weekend_off)
            self.assertEqual(host.running, schedule.open, local(host.now))
            self.assertEqual(host.published()["state"], "api_ready" if schedule.open else "planned_off")

        host.run_until(vienna(last), check, coarse=True)
        self.assertEqual([local(at) for at in host.starts], openings)
        self.assertEqual({local(at)[-5:] for at in host.stops}, {"22:55"})
        self.assertEqual(set(host.codes), {0})
        self.assertEqual(host.mails, [])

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


class BudgetTests(unittest.TestCase):
    def opened(self) -> Host:
        """Tuesday morning with a normal automatic start."""
        host = Host(self, vienna("2026-12-22 07:51"))
        host.run_until(vienna("2026-12-22 09:00"))
        self.assertEqual([local(at) for at in host.starts], ["Tue 2026-12-22 08:00"])
        self.assertEqual(host.published()["state"], "api_ready")
        return host

    def test_reboot_does_not_start_a_second_time(self) -> None:
        host = self.opened()
        host.running = False
        host.now = vienna("2026-12-22 10:02")
        host.run_until(vienna("2026-12-22 22:30"), coarse=True)
        self.assertEqual(len(host.starts), 1)
        self.assertEqual(host.stops, [])
        self.assertEqual(len(host.mails), 1, "a real outage during the day still pages, once")
        self.assertIn("not running", host.mails[0])
        self.assertEqual(host.published()["state"], "outage")
        host.run_until(vienna("2026-12-23 09:00"))
        self.assertEqual([local(at) for at in host.starts][1:], ["Wed 2026-12-23 08:00"])
        self.assertIn("recovered", host.mails[1])

    def test_daytime_api_loss_is_only_observed_and_paged(self) -> None:
        host = self.opened()
        host.api_after = None
        first = host.now
        host.run_until(vienna("2026-12-22 12:00"), lambda: self.assertTrue(host.mails or host.now < first + 1200))
        self.assertEqual((len(host.starts), len(host.stops), len(host.mails)), (1, 0, 1))

    def test_container_recreated_by_hand_does_not_reopen_the_budget(self) -> None:
        host = self.opened()
        host.boot_container()
        host.run_until(vienna("2026-12-22 09:30"))
        host.running = False
        host.run_until(vienna("2026-12-22 22:30"), coarse=True)
        self.assertEqual(len(host.starts), 1)

    def test_gateway_already_running_at_the_opening_uses_the_day(self) -> None:
        host = Host(self, vienna("2026-12-22 07:58"))
        host.now = vienna("2026-12-22 08:00")
        host.boot_container()
        host.run_until(vienna("2026-12-22 09:00"))
        host.running = False
        host.run_until(vienna("2026-12-22 22:30"), coarse=True)
        self.assertEqual(host.starts, [])

    def test_crash_between_reservation_and_start_spends_the_day(self) -> None:
        host = Host(self, vienna("2026-12-22 07:58"))

        def crash() -> int:
            self.assertEqual(host.state().auto_day, "2026-12-22", "reserved on disk before the start command")
            raise Crash

        host.start_effect = crash
        with self.assertRaises(Crash):
            host.run_until(vienna("2026-12-22 08:30"))
        host.start_effect = None
        host.run_until(vienna("2026-12-22 22:30"), coarse=True)
        self.assertEqual(len(host.starts), 1)
        host.run_until(vienna("2026-12-23 08:30"))
        self.assertEqual(len(host.starts), 2)

    def test_reservation_that_cannot_be_written_starts_nothing(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        with mock.patch.object(sup, "fsync_directory", side_effect=OSError("disk")), self.assertRaises(OSError):
            host.tick()
        self.assertEqual(host.starts, [])

    def test_file_and_directory_are_synced_before_the_start(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        order: list[str] = []
        host.start_effect = lambda: order.append("start") or 1
        real = sup.engine.atomic_write_state

        def write(path, value):
            if path == host.config.state_path:
                order.append("file")
            real(path, value)

        with mock.patch.object(sup.engine, "atomic_write_state", write), \
                mock.patch.object(sup, "fsync_directory", lambda _path: order.append("directory")):
            host.tick()
        self.assertEqual(order[:3], ["file", "directory", "start"])

    def test_failed_start_command_is_not_refunded(self) -> None:
        host = Host(self, vienna("2026-12-22 07:58"))
        host.start_effect = lambda: 1
        host.run_until(vienna("2026-12-22 22:30"), coarse=True)
        self.assertEqual(len(host.starts), 1)
        self.assertEqual(len(host.mails), 1)

    def test_busy_lock_spends_nothing_and_the_next_run_starts(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        with mock.patch.object(sup, "acquire_compose_lock", return_value=None):
            self.assertIn("lock is busy", host.tick()["reason"])
        self.assertEqual(host.starts, [])
        self.assertIsNone(host.state().auto_day)
        host.run_until(vienna("2026-12-22 08:10"))
        self.assertEqual([local(at) for at in host.starts], ["Tue 2026-12-22 08:05"])

    def test_gateway_that_appeared_while_waiting_for_the_lock_is_not_recreated(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))

        def lock(_path):
            host.boot_container()
            return os.open(os.devnull, os.O_RDONLY)

        with mock.patch.object(sup, "acquire_compose_lock", lock), mock.patch.object(sup, "release_compose_lock"):
            self.assertIn("not confirmed stopped", host.tick()["reason"])
        self.assertEqual(host.starts, [])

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
        host.run_until(vienna("2026-12-30 22:30"))
        self.assertEqual([local(at) for at in host.starts][1:], ["Wed 2026-12-30 09:05"])

    def test_no_start_without_state_clock_or_zone_data(self) -> None:
        def missing(host):
            Path(host.config.state_path).unlink()

        def corrupt(host):
            Path(host.config.state_path).write_text('{"version": 2, "auto_day": null}')

        def old_schema(host):
            Path(host.config.state_path).write_text('{"phase": "api_ready", "restarts_this_outage": 0}')

        def future_day(host):
            sup.save_supervisor_state(host.config.state_path, sup.SupervisorState(auto_day="2099-01-01"))

        def clock(host):
            host.clock_ok = False

        def zone(_host):
            patch = mock.patch.object(sup, "ZoneInfo", side_effect=ZoneInfoNotFoundError("none"))
            patch.start()
            self.addCleanup(patch.stop)

        for breaks in (missing, corrupt, old_schema, future_day, clock, zone):
            with self.subTest(breaks=breaks.__name__):
                host = Host(self, vienna("2026-12-22 07:58"))
                breaks(host)
                host.run_until(vienna("2026-12-22 20:00"), coarse=True)
                self.assertEqual(host.starts, [])
                self.assertEqual(len(host.mails), 1)
                self.assertEqual(host.codes[-1], sup.EXIT_SESSION_PROBLEM)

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

    def test_initialising_an_old_state_file_counts_today_as_used(self) -> None:
        host = Host(self, vienna("2026-12-21 23:31"))
        Path(host.config.state_path).write_text('{"phase": "api_ready", "restarts_this_outage": 0}')
        host.tick(clear=True)
        self.assertEqual((host.summary["phase"], host.codes, host.mails), ("planned_off", [0], []))
        host.tick(manual=True)
        self.assertEqual(host.starts, [], "what happened earlier that day is unknown")
        host.run_until(vienna("2026-12-22 09:00"))
        self.assertEqual([local(at) for at in host.starts], ["Tue 2026-12-22 08:00"])

    def test_corrupt_state_leaves_a_running_gateway_alone_until_the_off_time(self) -> None:
        host = self.opened()
        Path(host.config.state_path).write_text("{")
        host.run_until(vienna("2026-12-22 22:50"), coarse=True)
        self.assertTrue(host.running)
        host.run_until(vienna("2026-12-22 23:00"))
        self.assertFalse(host.running)
        host.run_until(vienna("2026-12-23 12:00"), coarse=True)
        self.assertEqual(len(host.starts), 1)


class ManualStartTests(unittest.TestCase):
    def test_one_manual_start_outside_the_schedule_until_the_next_stop(self) -> None:
        host = Host(self, vienna("2026-12-19 10:01"))  # Saturday
        host.tick(manual=True)
        self.assertEqual((host.summary["phase"], host.codes), ("api_ready", [0]))
        host.run_until(vienna("2026-12-19 14:00"))
        self.assertTrue(host.running)
        host.running = False
        host.tick(manual=True)
        self.assertIn("manual start refused", host.summary["reason"])
        self.assertEqual(host.codes[-1], sup.EXIT_SESSION_PROBLEM)
        self.assertEqual(len(host.starts), 1)
        host.run_until(vienna("2026-12-20 10:00"), coarse=True)
        self.assertEqual(host.mails, [])
        host.tick(manual=True)
        host.run_until(vienna("2026-12-20 22:50"), coarse=True)
        self.assertTrue(host.running)
        host.run_until(vienna("2026-12-20 23:00"))
        self.assertFalse(host.running)
        self.assertEqual(len(host.starts), 2)

    def test_manual_start_after_an_unfinished_day_needs_no_successful_login(self) -> None:
        host = Host(self, vienna("2026-12-22 07:58"))
        host.start_effect = lambda: 1
        host.run_until(vienna("2026-12-22 09:00"))
        host.start_effect = None
        host.tick(manual=True)
        self.assertEqual(host.summary["phase"], "api_ready")
        self.assertEqual(len(host.starts), 2)
        self.assertEqual((host.summary["auto_day"], host.summary["manual_day"]), ("2026-12-22", "2026-12-22"))
        host.running = False
        host.run_until(vienna("2026-12-22 22:30"), coarse=True)
        self.assertEqual(len(host.starts), 2)

    def test_manual_start_is_refused_while_running_or_unclear(self) -> None:
        host = Host(self, vienna("2026-12-22 07:58"))
        host.run_until(vienna("2026-12-22 09:00"))
        host.tick(manual=True)
        self.assertEqual(len(host.starts), 1)
        self.assertFalse(Path(host.config.manual_start_path).exists())
        # The container vanished, and with it the log that says how its login went.
        host.running = host.exists = False
        host.tick(manual=True)
        self.assertEqual(len(host.starts), 1)
        self.assertIn("unclear", host.summary["reason"])

    def test_old_request_is_dropped(self) -> None:
        host = Host(self, vienna("2026-12-19 10:01"))
        Path(host.config.manual_start_path).touch()
        os.utime(host.config.manual_start_path, (host.now - 601, host.now - 601))
        host.tick()
        self.assertEqual(host.starts, [])
        self.assertFalse(Path(host.config.manual_start_path).exists())


class HaltTests(unittest.TestCase):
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

    def assertHaltedForDays(self, host: Host, seen_at: float, until: str) -> None:
        self.assertFalse(host.running)
        self.assertLess(host.stops[0] - seen_at, 10, "stopped before IBC can submit the password again")
        self.assertEqual((host.summary["phase"], host.codes[-1]), ("halted", 0))
        self.assertEqual(len(host.mails), 1)
        starts = len(host.starts)
        host.run_until(vienna("2026-12-22 09:30"))
        host.run_until(vienna(until), coarse=True)
        self.assertEqual(len(host.starts), starts)
        self.assertEqual(len(host.mails), 1, "one page")
        self.assertEqual(set(host.codes), {0})
        self.assertEqual(host.published()["state"], "halted")

    def test_evidence_during_startup_stops_latches_and_pages_once(self) -> None:
        for name, lines in self.EVIDENCE.items():
            with self.subTest(name):
                host = Host(self, vienna("2026-12-22 08:00"))
                host.login = lines
                host.api_after = None
                host.tick()
                until = "2026-12-29 12:00" if name == "rejected" else "2026-12-23 08:10"
                self.assertHaltedForDays(host, host.starts[0] + 5 + lines[0][0], until)

    def test_evidence_outranks_health_and_later_success_lines(self) -> None:
        for name, lines in self.EVIDENCE.items():
            with self.subTest(name):
                host = Host(self, vienna("2026-12-22 08:00"))
                host.tick()
                self.assertEqual(host.summary["phase"], "api_ready")
                seen = host.now
                host.lines += [(seen + 1, text) for _, text in lines] + [(seen + 2, "IBC: Login has completed")]
                host.run_until(vienna("2026-12-22 08:10"))
                self.assertFalse(host.running)
                self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 1))

    def test_rejection_of_a_running_session_during_the_day(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.run_until(vienna("2026-12-22 14:00"), coarse=True)
        host.lines.append((host.now + 100, REJECTED))
        host.run_until(vienna("2026-12-22 14:05"))
        self.assertFalse(host.running)
        self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 1))

    def test_rejection_logged_just_before_the_container_exited(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.run_until(vienna("2026-12-22 14:00"), coarse=True)
        host.lines.append((host.now + 100, REJECTED))
        host.running = False
        host.run_until(vienna("2026-12-22 14:05"))
        self.assertEqual((host.summary["phase"], host.stops), ("halted", []))

    def test_rejection_missed_by_a_dead_supervisor_blocks_the_next_morning(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.run_until(vienna("2026-12-22 14:00"), coarse=True)
        host.lines.append((host.now + 100, REJECTED))
        host.running = False
        host.now = vienna("2026-12-23 07:59")
        host.run_until(vienna("2026-12-23 12:00"), coarse=True)
        self.assertEqual(len(host.starts), 1)
        self.assertEqual(host.summary["phase"], "halted")

    def test_halt_pages_even_when_an_outage_was_already_announced(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.run_until(vienna("2026-12-22 14:00"), coarse=True)
        host.api_after = None
        host.run_until(vienna("2026-12-22 15:00"))
        self.assertEqual(len(host.mails), 1)
        host.lines.append((host.now + 1, REJECTED))
        host.run_until(vienna("2026-12-22 16:00"), coarse=True)
        self.assertEqual(len(host.mails), 2)
        self.assertIn("the login was rejected", host.mails[1])

    def halted(self) -> Host:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login = self.EVIDENCE["rejected"]
        host.tick()
        self.assertEqual(host.summary["phase"], "halted")
        return host

    def test_only_a_clear_lifts_the_halt_and_not_for_the_same_day(self) -> None:
        host = self.halted()
        host.tick(manual=True)
        self.assertEqual((host.summary["phase"], len(host.starts)), ("halted", 1))
        self.assertEqual(host.codes[-1], sup.EXIT_SESSION_PROBLEM)
        host.tick(clear=True)
        self.assertIn("operator-clear", host.summary["notes"])
        self.assertNotEqual(host.summary["phase"], "halted")
        host.tick(manual=True)
        self.assertIn("manual start refused", host.summary["reason"])
        self.assertEqual(len(host.starts), 1)
        host.login = GOOD_LOGIN
        host.run_until(vienna("2026-12-22 23:30"), coarse=True)
        self.assertEqual(len(host.mails), 1, "the rest of that day is the same incident")
        host.run_until(vienna("2026-12-23 08:30"), coarse=True)
        self.assertEqual(len(host.mails), 2)
        self.assertIn("recovered", host.mails[1])
        self.assertEqual([local(at) for at in host.starts][1:], ["Wed 2026-12-23 08:00"])
        self.assertEqual(host.summary["phase"], "api_ready")

    def test_second_rejection_after_a_clear_pages_again(self) -> None:
        host = self.halted()
        host.run_until(vienna("2026-12-23 09:01"))
        host.tick(clear=True)  # Cleared in the morning: today's one automatic start follows.
        self.assertEqual((len(host.starts), len(host.mails)), (2, 2))
        self.assertEqual(host.summary["phase"], "halted")

    def test_halted_gateway_that_does_not_stop_fails_the_unit(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login = self.EVIDENCE["rejected"]
        host.stop_works = False
        host.tick()
        self.assertEqual((host.summary["phase"], host.codes[-1]), ("halted", sup.EXIT_SESSION_PROBLEM))
        self.assertIn("STILL RUNNING", host.mails[0])
        host.stop_works = True
        host.run_until(vienna("2026-12-22 08:10"))
        self.assertFalse(host.running)
        self.assertEqual(host.codes[-1], 0)

    def test_clear_does_not_cover_a_gateway_that_still_shows_the_rejection(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login = self.EVIDENCE["rejected"]
        host.stop_works = False
        host.tick()
        host.tick(clear=True)
        self.assertEqual(host.summary["phase"], "halted")
        self.assertEqual(host.state().halt_reason, "the login was rejected")

    def test_harmless_lines_do_not_halt(self) -> None:
        for text in (
            ".>\t\ton2fatimeout: exit", "IBC: Auto logoff time set to 11:00 PM",
            "IBC: Configuration tasks completed: Lock and Exit", "IBC: Login dialog WINDOW_OPENED: LoginState is LOGGED_OUT",
            "socat[4711] N opening connection to AF=2 127.0.0.1:4002", FULL_LOGIN, "IBC: Re-login is required",
        ):
            self.assertIsNone(sup.login_problem(text, []), text)


class StopTests(unittest.TestCase):
    def evening(self) -> Host:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.run_until(vienna("2026-12-22 22:50"), coarse=True)
        self.assertTrue(host.running)
        return host

    def test_failed_stop_is_an_alarm_and_not_planned_off(self) -> None:
        host = self.evening()
        host.stop_works = False
        host.run_until(vienna("2026-12-22 22:55"))
        self.assertEqual((host.summary["phase"], host.codes[-1]), ("outage", sup.EXIT_SESSION_PROBLEM))
        self.assertEqual(len(host.mails), 1)
        self.assertIn("STILL RUNNING", host.mails[0])
        host.stop_works = True
        host.run_until(vienna("2026-12-22 23:00"))
        self.assertEqual((host.summary["phase"], host.codes[-1]), ("planned_off", 0))
        self.assertEqual(len(host.stops), 2)

    def test_undelivered_outage_page_waits_for_the_morning(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.run_until(vienna("2026-12-22 22:35"), coarse=True)
        host.running = host.mail_ok = False
        host.run_until(vienna("2026-12-22 22:50"))
        self.assertEqual(host.codes[-1], sup.engine.EXIT_UNDELIVERED)
        host.mail_ok = True
        host.codes.clear()
        host.run_until(vienna("2026-12-23 07:55"), coarse=True)
        self.assertEqual((set(host.codes), host.mails), ({0}, []))
        host.run_until(vienna("2026-12-23 08:30"))
        self.assertEqual(["unavailable" in host.mails[0], "recovered" in host.mails[1]], [True, True])

    def test_silent_docker_at_night_pages_only_when_it_lasts(self) -> None:
        host = self.evening()
        host.docker_ok = False
        host.run_until(vienna("2026-12-22 23:00"))
        self.assertEqual((host.summary["phase"], host.mails), ("outage", []))
        host.run_until(vienna("2026-12-22 23:15"))
        self.assertEqual((host.codes[-1], len(host.mails)), (sup.EXIT_SESSION_PROBLEM, 1))

    def test_gateway_started_by_anything_else_at_night_is_stopped(self) -> None:
        host = self.evening()
        host.run_until(vienna("2026-12-23 02:00"), coarse=True)
        host.boot_container()
        host.run_until(vienna("2026-12-23 02:05"))
        self.assertFalse(host.running)
        self.assertEqual(host.mails, [])

    def test_stop_command_is_bounded_and_confirmed_by_docker(self) -> None:
        config = fixture.cfg(Path("/nonexistent"))
        for status, result in (("Exited (143) 1 second ago", True), ("Up 15 hours", False), ("", True), (None, None)):
            calls = []

            def docker(_config, args, timeout=15, status=status, calls=calls):
                calls.append((args, timeout))
                if args[0] == "ps" and status is None:
                    return sup.DockerResult(kind="timeout")
                return sup.DockerResult(kind="ok", stdout=f"c1\t{status}\n" if status else "")

            with mock.patch.object(sup, "docker_command", docker):
                self.assertIs(sup.stop_gateway(config), result)
            self.assertEqual(calls[0], (["stop", "-t", "90", "ib-gateway"], 120))


class PrerequisiteTests(unittest.TestCase):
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


class StatusFileTests(unittest.TestCase):
    def test_status_file_is_public_small_and_free_of_private_data(self) -> None:
        host = Host(self, vienna("2026-12-22 07:55"))
        host.tick()
        path = Path(host.config.status_path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
        self.assertEqual(host.published(), {
            "state": "planned_off", "next_opening": "2026-12-22T08:00:00+01:00",
            "updated_at": "2026-12-22T06:55:00+00:00",
        })
        self.assertEqual(host.summary["next_opening"], "2026-12-22T08:00:00+01:00")
        states: list[str] = []
        host.start_effect = lambda: states.append(host.published()["state"]) or host.boot_container()
        real = sup.write_status
        with mock.patch.object(sup, "write_status", lambda p, d, now: (states.append(d.phase), real(p, d, now))):
            host.run_until(vienna("2026-12-22 08:00"))
        self.assertEqual(list(dict.fromkeys(states)), ["planned_off", "starting", "api_ready"])
        self.assertEqual(host.published()["next_opening"], "2026-12-23T08:00:00+01:00")

    def test_unwritable_status_does_not_hide_a_halt(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"), )
        host.login = HaltTests.EVIDENCE["rejected"]
        host.config = sup.replace(host.config, status_path="/nonexistent/status.json")
        host.tick()
        self.assertEqual((host.summary["phase"], len(host.mails), host.running), ("halted", 1, False))


if __name__ == "__main__":
    unittest.main()
