"""OPS-1127: planned nightly off time, one login per day, no login after a rejection.

A simulated host drives the real main() through whole days: real schedule, state
file, log scan, reservation and paging. Docker commands take time. A container
starts Java once and then stays or ends, as test_ib_gateway_once.py proves for the
real script; inside a session IBC logs in again when IB asks for it. No broker, no
network, no credentials.
"""

from __future__ import annotations

import heapq
import io
import itertools
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import test_ib_gateway_session_supervisor as fixture  # first: it sets up the module path
import notification_delivery

sup = fixture.sup
VIENNA = ZoneInfo("Europe/Vienna")
NEW_YORK = ZoneInfo("America/New_York")
FULL_LOGIN = "autorestart file not found: full authentication will be required"
REJECTED = "IBC: detected dialog entitled: Unrecognized Username or Password; event=Opened"
GOOD_LOGIN = ((2, FULL_LOGIN), (20, "IBC: Login attempt: 1"), (60, "IBC: Login has completed"))
REJECTED_LOGIN = ((2, FULL_LOGIN), (30, REJECTED))  # IBC leaves this dialog open
ENDS = "Gateway finished"
# What IBC 3.24.2 logs when the network fails during the login. It is not a refusal.
NO_NETWORK = (
    (30, "IBC: Connection to server failed: Server disconnected, please try again."),
    (30, "IBC: Cold restart in progress"), (31, "IBC: Login has not completed: exiting immediately"), (33, ENDS),
)
RED = sup.EXIT_SESSION_PROBLEM


def vienna(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=VIENNA).timestamp()


def local(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, VIENNA).strftime("%a %Y-%m-%d %H:%M")


def halts(text: str) -> bool:
    return bool(sup.scan_login_log(f"2026-12-22T00:00:00Z {text}", 0.0).halts)


class Crash(BaseException):
    """The supervisor is killed: none of its handlers may swallow it."""


class Host:
    """hsb0 as the supervisor sees it, on one timeline."""

    def __init__(self, test: unittest.TestCase, now: float, **config) -> None:
        directory = tempfile.TemporaryDirectory()
        test.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.password = self.root / "password"
        self.password.write_text("x")
        self.password.chmod(0o400)
        self.config = fixture.cfg(
            self.root, alert_enable=True,
            password_file=str(self.password), gateway_uid=os.getuid(),
            gateway_image="registry.invalid/gateway:1@sha256:0", **config,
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
        self.gaps: list[list[float]] = []  # from when until when the session was lost
        self.last_post = float("inf")  # of the pusher
        self.submissions: list[float] = []
        self.halt_lines: list[float] = []
        # Docker and host
        self.latency = {"exec": 0.2, "ps": 0.1, "logs": 0.3}
        self.docker_ok = self.logs_ok = self.image_ok = self.clock_ok = True
        self.disk_full = False
        self.stop_works = True
        self.start_effect = None     # replaces the effect of the start command
        self.starts: list[float] = []
        self.stops: list[float] = []
        self.mails: list[str] = []
        self.mail_ok = True
        self.codes: list[int] = []
        self.summary: dict = {}
        sup.save_supervisor_state(self.config.state_path, sup.SupervisorState(confirmed_off=True))
        write = sup.engine.atomic_write_state

        def write_state(path, value):
            if self.disk_full and not str(path).startswith(str(self.root / "alerts")):  # those are in /run
                raise OSError(28, "No space left on device")
            write(path, value)

        for target, name, value in (
            (sup, "config_from_env", lambda: self.config),
            (sup, "docker_command", self.docker),
            (sup, "apply_compose_start", self.start),
            (sup, "clock_synchronised", lambda: self.clock_ok),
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

    # Gateway and IBC -----------------------------------------------------------
    def boot_container(self) -> int:
        """A new container is a new password login."""
        self.now += 5
        self.exists = self.running = True
        self.generation += 1
        self.started_at = self.now
        self.gaps = []
        self.lines = []
        self.submissions.append(self.now)
        for delay, text in self.login:
            self.at(self.now + delay, lambda text=text: self.log(text))
        return 0

    def log(self, text: str) -> None:
        self.lines.append((self.now, text))
        if halts(text):
            self.halt_lines.append(self.now)
        if text == ENDS:
            self.running = False

    def relogin(self, back: float | None = 40, then: tuple = ()) -> None:
        """IB ends the session, and IBC logs in again by itself. The API port stays open.

        `back` is when the session works again, `then` what is logged after the click.
        """
        self.log("IBC: detected dialog entitled: Re-login is required; event=Activated")
        self.log("IBC: detected dialog entitled: Re-login is required; event=Opened")
        self.log("IBC: Re-login to session")
        self.submissions.append(self.now)
        if self.session(self.now):
            self.gaps.append([self.now, 0.0])
        if self.gaps:
            self.gaps[-1][1] = float("inf") if back is None else self.now + back
        for delay, text in then:
            self.at(self.now + delay, lambda text=text: self.log(text))

    def api_up(self, at: float | None = None) -> bool:
        return self.running and self.api_after is not None and (at or self.now) >= self.started_at + self.api_after

    def session(self, at: float) -> bool:
        return self.api_up(at) and not any(lost <= at < back for lost, back in self.gaps)

    def posts(self) -> str:
        """The real pusher posts every 30 s what it put together 30 s before. That says gateway
        true when the broker answered less than 60 s before that, so also right after a loss.
        Later it says false, and without any answer nothing about the gateway.
        """
        text = ""
        for at in range(int(self.now) // 30 * 30 - 570, int(min(self.now, self.last_post)) + 1, 30):
            made = at - 30
            gap = next((lost for lost, back in self.gaps if lost <= made < back), None)
            line = {"event": "v2_post", "generatedAt": sup.docker_since_stamp(made)}
            if self.session(made) or gap is not None and made - gap < 180:
                line["gateway"] = gap is None or made - gap < 60
            text += f"{sup.docker_since_stamp(at)} {json.dumps(line)}\n"
        return text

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
            self.now += min(timeout, 15)
            return sup.DockerResult(kind="timeout")
        self.now += self.latency.get(args[0], 0.1)
        command = " ".join(args)
        if args[0] == "ps":
            status = "Up 1 minute (healthy)" if self.running else "Exited (0) 1 minute ago"
            return ok(f"{status}\n" if self.exists else "")
        if args[0] == "stop":
            self.stops.append(self.now)
            self.now += 10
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
        assert args[0] == "logs", command
        if args[-1] == self.config.container_name:
            text = "".join(f"{sup.docker_since_stamp(at)} {line}\n" for at, line in self.lines if at <= self.now)
            return ok(text) if self.logs_ok else sup.DockerResult(kind="timeout", stdout=text)
        assert args[-1] == self.config.pusher_container, command
        return ok(self.posts())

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

    def login_run(self, manual: bool = False) -> dict:
        """The run that starts the gateway, and the next one on the grid."""
        self.tick(manual=manual)
        self.run_until((self.now // 300 + 1) * 300)
        return self.summary

    def clear(self, flag: str = "") -> dict:
        """What the runbook says: the incident comes from the status file."""
        return self.tick(clear=self.published()["incident"] + flag)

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

    def test_hours_for_a_start_by_hand(self) -> None:
        for text, allowed in (
            ("2026-12-22 07:59:59", False), ("2026-12-22 08:00", True), ("2026-12-22 22:44:59", True),
            ("2026-12-22 22:45", False), ("2026-12-22 23:30", False), ("2026-12-23 05:59", False),
            ("2026-12-23 06:00", False), ("2026-12-19 07:59", False), ("2026-12-19 08:00", True),
            ("2026-12-20 22:44", True), ("2026-12-20 22:45", False), ("2026-12-21 07:00", False),
            ("2026-03-09 06:59", False), ("2026-03-09 07:00", True),
        ):
            self.assertIs(self.at(text).by_hand, allowed, text)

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
            opening = bool(host.starts) and host.now - host.starts[-1] < 60
            state = "planned_off" if not schedule.open else "starting" if opening else "api_ready"
            self.assertEqual(host.published()["state"], state)

        host.run_until(vienna(last), check, coarse=True)
        self.assertEqual([local(at) for at in host.starts], openings)
        self.assertEqual(len(host.submissions), len(openings))
        self.assertEqual({local(at)[-5:] for at in host.stops}, {"22:55"})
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
        self.assertEqual(len(host.mails), 2)
        self.assertIn("recovered", host.mails[1])

    def test_the_next_day_s_outage_pages_again(self) -> None:
        host = self.opened()
        host.running = False
        host.run_until(vienna("2026-12-23 07:55"), coarse=True)
        self.assertEqual(len(host.mails), 1)
        host.image_ok = False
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

    def test_start_by_somebody_else_uses_the_day(self) -> None:
        host = Host(self, vienna("2026-12-22 07:11"))
        host.boot_container()
        host.run_until(vienna("2026-12-22 12:00"))
        self.assertEqual((host.running, host.starts, len(host.stops)), (False, [], 1))

    def test_supervisor_killed_between_reservation_and_start(self) -> None:
        host = Host(self, vienna("2026-12-22 07:58"))

        def crash() -> int:
            self.assertEqual(host.state().auto_day, "2026-12-22", "reserved on disk before the start command")
            self.assertTrue(host.state().attempt_open)
            raise Crash

        host.start_effect = crash
        with self.assertRaises(Crash):
            host.run_until(vienna("2026-12-22 08:30"))
        host.start_effect = None
        host.run_until(vienna("2026-12-23 09:00"), coarse=True)
        self.assertEqual(len(host.starts), 1, "an attempt without a result needs a person")
        self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 1))
        self.assertIn(sup.UNCLEAR_REASON, host.mails[0])

    def test_full_disk_at_the_opening_starts_nothing_and_pages_at_once(self) -> None:
        # Codex round 2, 6: no start and no page from 08:00 to 10:00.
        host = Host(self, vienna("2026-12-22 08:00"))
        host.disk_full = True
        host.tick()
        self.assertEqual((host.starts, host.codes, len(host.mails)), ([], [RED], 1))
        self.assertIn("could not be written", host.mails[0])
        host.run_until(vienna("2026-12-22 10:00"))
        self.assertEqual((host.starts, set(host.codes), len(host.mails)), ([], {RED}, 1))
        host.disk_full = False
        host.run_until(vienna("2026-12-22 10:10"))
        self.assertEqual([local(at) for at in host.starts], ["Tue 2026-12-22 10:05"])

    def test_login_of_yesterday_leaves_today_s_start(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.tick()
        host.now += 90
        host.running = False  # the host dies after the login and comes back in the night
        host.now = vienna("2026-12-23 06:30")
        host.run_until(vienna("2026-12-23 09:00"), coarse=True)
        self.assertEqual([local(at) for at in host.starts][1:], ["Wed 2026-12-23 08:00"])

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
        self.assertEqual(host.summary["phase"], "starting")

    def test_start_by_hand_that_waits_for_the_lock_until_2245_is_refused(self) -> None:
        self.host = host = Host(self, vienna("2026-12-22 22:44:50"))
        with self.waiting(20):
            host.tick(manual=True)
        self.assertEqual((host.starts, host.state().manual_day, host.codes), ([], None, [RED]))
        self.assertIn("22:45 Vienna", host.summary["reason"])

    def test_no_automatic_start_when_the_lock_is_free_only_after_noon(self) -> None:
        self.host = host = Host(self, vienna("2026-12-22 17:59:50"))
        with self.waiting(20):
            host.tick()
        self.assertEqual((host.starts, host.state().auto_day), ([], None))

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

    def test_no_start_without_state_clock_zone_data_or_image(self) -> None:
        def missing(host):
            Path(host.config.state_path).unlink()

        def corrupt(host):
            Path(host.config.state_path).write_text('{"version": 2, "auto_day": null}')

        def old_schema(host):
            Path(host.config.state_path).write_text('{"phase": "api_ready", "restarts_this_outage": 0}')

        def clock(host):
            host.clock_ok = False

        def image(host):
            host.image_ok = False

        def zone(_host):
            patch = mock.patch.object(sup, "ZoneInfo", side_effect=ZoneInfoNotFoundError("none"))
            patch.start()
            self.addCleanup(patch.stop)

        for breaks in (missing, corrupt, old_schema, clock, image, zone):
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
            {"attempt_open": True}, {"attempt_open": 1}, {"auto_day": "22.12.2026"}, {"logs_from": "1"},
            {"last_login_at": 1e300}, {"version": 1}, {"extra": 1}, {"relogins": None}, {"relogins": ["1"]},
        ):
            with self.subTest(change=change):
                self.assertTrue(sup.SupervisorState.from_dict({**good, **change}).corrupt)

    def test_halt_of_the_version_before_is_carried_over(self) -> None:
        # Codex round 3, 4: its reason says who may clear it, and must not be overwritten.
        reason = "paper login rejected without reset re-login signature; operator action required"
        for old, expected in (
            ({"halt_reason": reason, "operator_clear_required": True}, f"halted before: {reason}"),
            ({"halt_reason": None, "operator_clear_required": True}, "halted before: no reason recorded"),
            ({"halt_reason": None, "operator_clear_required": False}, sup.CORRUPT_REASON),
        ):
            with self.subTest(expected=expected):
                host = Host(self, vienna("2026-12-21 21:31"))
                Path(host.config.state_path).write_text(json.dumps({"phase": "halted", "restarts_this_outage": 1, **old}))
                host.run_until(vienna("2026-12-22 12:00"), coarse=True)
                self.assertEqual((host.starts, host.summary["phase"], len(host.mails)), ([], "halted", 1))
                self.assertIn(expected, host.mails[0])
                self.assertEqual(host.state().halt_reason, expected)

    def test_first_morning_after_the_switch(self) -> None:
        # The runbook removes the old container, so a look at its saved log takes the place of the log.
        host = Host(self, vienna("2026-12-21 23:31"))
        Path(host.config.state_path).write_text(json.dumps({"phase": "api_ready", "restarts_this_outage": 0}))
        host.tick()
        self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 1))
        host.clear()
        self.assertEqual((host.summary["phase"], host.codes[-1]), ("halted", RED))
        host.clear(sup.LOG_CHECKED)
        self.assertEqual((host.summary["phase"], host.codes[-1], len(host.mails)), ("planned_off", 0, 2))
        host.run_until(vienna("2026-12-22 09:00"), coarse=True)
        self.assertEqual([local(at) for at in host.starts], ["Tue 2026-12-22 08:00"])
        self.assertEqual(host.summary["phase"], "api_ready")

    def test_state_whose_days_contradict_its_last_start(self) -> None:
        # Codex round 2, 5: auto_day is two days old, but the last start was today.
        for change in ({"last_login_at": vienna("2026-12-22 06:10")}, {"manual_day": "2026-12-22"}):
            with self.subTest(change=change):
                host = Host(self, vienna("2026-12-22 07:31"))
                sup.save_supervisor_state(host.config.state_path, sup.SupervisorState(auto_day="2026-12-20", **change))
                host.run_until(vienna("2026-12-22 12:00"), coarse=True)
                self.assertEqual((host.starts, host.summary["phase"], len(host.mails)), ([], "halted", 1))
                self.assertIn(sup.CORRUPT_REASON, host.mails[0])
                self.assertEqual(host.codes[-1], RED)
                host.clear(sup.LOG_CHECKED)
                host.run_until(vienna("2026-12-23 09:00"), coarse=True)
                self.assertEqual([local(at) for at in host.starts], ["Wed 2026-12-23 08:00"])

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

    def test_lost_state_leaves_no_login_that_day(self) -> None:
        # Codex round 5, 1: both starts were used, and the log of the last one shows a success.
        def missing(host):
            Path(host.config.state_path).unlink()

        def unreadable(host):
            Path(host.config.state_path).write_text("{")

        def contradictory(host):
            sup.save_supervisor_state(host.config.state_path, sup.SupervisorState(last_login_at=host.now))

        for breaks in (missing, unreadable, contradictory):
            for checked in ("", sup.LOG_CHECKED):
                with self.subTest(breaks=breaks.__name__, checked=checked):
                    host = self.opened()
                    host.running = False
                    host.now = vienna("2026-12-22 10:01")
                    host.login_run(manual=True)
                    self.assertEqual((len(host.starts), host.summary["phase"]), (2, "api_ready"))
                    host.running = False
                    breaks(host)
                    host.run_until(host.now + 300)
                    self.assertEqual((host.summary["phase"], host.summary["relogins"]), ("halted", 2))
                    host.clear(checked)
                    self.assertEqual((host.summary["phase"], host.codes[-1]), ("outage", 0))
                    host.tick(manual=True)
                    self.assertEqual((len(host.starts), host.codes[-1]), (2, RED))
                    self.assertIn("lost state file", host.summary["reason"])
                    host.run_until(vienna("2026-12-23 09:00"), coarse=True)
                    self.assertEqual([local(at) for at in host.starts][2:], ["Wed 2026-12-23 08:00"])

    def test_day_after_a_lost_state_has_its_own_budget(self) -> None:
        # Found before 06:00, so all of the day before is used. The clear at 07:31 uses up the
        # automatic start, the one by hand is left.
        host = Host(self, vienna("2026-12-22 05:51"))
        Path(host.config.state_path).unlink()
        host.tick()
        host.now = vienna("2026-12-22 07:31")
        host.clear(sup.LOG_CHECKED)
        host.run_until(vienna("2026-12-22 09:00"))
        self.assertEqual(host.starts, [])
        host.login_run(manual=True)
        self.assertEqual((len(host.starts), host.summary["phase"], host.summary["relogins"]), (1, "api_ready", 0))

    def test_switch_after_six_leaves_no_login_that_day(self) -> None:
        host = Host(self, vienna("2026-12-22 06:01"))
        Path(host.config.state_path).write_text(json.dumps({"phase": "api_ready", "restarts_this_outage": 0}))
        host.tick()
        host.clear(sup.LOG_CHECKED)
        host.run_until(vienna("2026-12-22 09:00"))
        host.tick(manual=True)
        self.assertEqual((host.starts, host.codes[-1]), ([], RED))
        host.run_until(vienna("2026-12-23 09:00"), coarse=True)
        self.assertEqual([local(at) for at in host.starts], ["Wed 2026-12-23 08:00"])

    def test_corrupt_state_leaves_a_running_gateway_alone_until_the_off_time(self) -> None:
        host = self.opened()
        Path(host.config.state_path).write_text("{")
        host.run_until(vienna("2026-12-22 22:50"), coarse=True)
        self.assertTrue(host.running)
        host.run_until(vienna("2026-12-22 23:00"))
        self.assertFalse(host.running)
        host.run_until(vienna("2026-12-23 12:00"), coarse=True)
        self.assertEqual(len(host.starts), 1)



class ManualStartTests(HostTest):
    def test_one_manual_start_outside_the_schedule_until_the_next_stop(self) -> None:
        host = Host(self, vienna("2026-12-19 10:01"))  # Saturday
        host.login_run(manual=True)
        self.assertEqual((host.summary["phase"], host.codes), ("api_ready", [0, 0]))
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

    def test_no_start_by_hand_between_2245_and_the_opening(self) -> None:
        for text in ("2026-12-22 22:46", "2026-12-22 23:11", "2026-12-23 03:01", "2026-12-23 06:31", "2026-12-23 07:59"):
            with self.subTest(text):
                host = Host(self, vienna(text))
                host.tick(manual=True)
                self.assertEqual((host.starts, host.codes, host.summary["phase"]), ([], [RED], "planned_off" if text[-5:] != "22:46" else "outage"))
                self.assertIn("22:45 Vienna", host.summary["reason"])
                host.run_until(vienna("2026-12-23 09:00"), coarse=True)
                self.assertEqual([local(at) for at in host.starts], ["Wed 2026-12-23 08:00"])

    def test_second_login_of_a_day_is_the_last_one(self) -> None:
        host = self.opened()
        host.running = False
        host.login_run(manual=True)
        self.assertEqual((host.summary["phase"], len(host.starts)), ("api_ready", 2))
        self.assertEqual((host.summary["auto_day"], host.summary["manual_day"]), ("2026-12-22", "2026-12-22"))
        host.running = False
        host.tick(manual=True)
        host.run_until(vienna("2026-12-22 22:30"), coarse=True)
        self.assertEqual(len(host.submissions), 2)

    def test_manual_start_is_refused_while_running(self) -> None:
        host = self.opened()
        host.tick(manual=True)
        self.assertEqual((len(host.starts), host.codes[-1]), (1, RED))
        self.assertFalse(Path(host.config.manual_start_path).exists())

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
        "login failed dialog": ((30, "IBC: Login failed"), (30, "IBC: Cold restart in progress"), (33, ENDS)),
        "login error dialog": ((30, "IBC: Login error message:"), (33, ENDS)),
        "locked": ((30, "IBC: Too many failed login attempts. Please wait 4 minutes & 47 seconds"),),
        "account locked": ((30, "Your account has been locked"), (33, ENDS)),
        "second factor": ((30, "IBC: Second Factor Authentication initiated"), (600, ENDS)),
    }

    def assertHalted(self, host: Host, until: str = "2026-12-23 08:10") -> None:
        """Stopped, paged once, green, and nothing starts until a clear."""
        host.run_until(vienna("2026-12-22 08:05"))
        self.assertFalse(host.running)
        self.assertEqual((host.summary["phase"], host.codes[-1], len(host.mails)), ("halted", 0, 1))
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
                self.assertEqual(len(host.submissions), 1)

    def test_evidence_outranks_health_and_later_success_lines(self) -> None:
        for name, lines in self.EVIDENCE.items():
            with self.subTest(name):
                host = Host(self, vienna("2026-12-22 08:00"))
                host.login_run()
                self.assertEqual(host.summary["phase"], "api_ready")
                for _, text in lines:
                    if text != ENDS:  # so that the later line and the healthy API are there to see
                        host.log(text)
                host.log("IBC: Login has completed")
                host.run_until(vienna("2026-12-22 08:10"))
                self.assertFalse(host.running)
                self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 1))

    def test_supervisor_killed_during_the_login(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login = REJECTED_LOGIN

        def crash() -> int:
            host.boot_container()
            raise Crash

        host.start_effect = crash
        with self.assertRaises(Crash):
            host.tick()
        self.assertHalted(host)

    def test_compose_error_although_the_container_started(self) -> None:
        # The login is judged whatever Compose reports.
        for login, phase in ((REJECTED_LOGIN, "halted"), (GOOD_LOGIN, "api_ready")):
            with self.subTest(phase=phase):
                host = Host(self, vienna("2026-12-22 08:00"))
                host.login = login
                host.start_effect = lambda host=host: host.boot_container() or 1
                host.login_run()
                self.assertEqual((host.summary["phase"], len(host.submissions)), (phase, 1))

    def test_start_command_that_starts_nothing_ends_unclear(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.start_effect = lambda: 1
        host.login_run()
        self.assertEqual((host.summary["phase"], len(host.mails), host.codes), ("halted", 1, [0, 0]))
        self.assertIn(sup.UNCLEAR_REASON, host.mails[0])
        host.start_effect = None
        host.clear(sup.LOG_CHECKED)
        self.assertEqual(len(host.starts), 1, "no automatic second start")
        host.login_run(manual=True)
        self.assertEqual((host.summary["phase"], len(host.starts)), ("api_ready", 2))

    def test_lost_container_and_log_of_an_open_attempt(self) -> None:
        # Supervisor killed, rejection, then a cleanup deletes container and log.
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login = REJECTED_LOGIN

        def crash() -> int:
            host.boot_container()
            raise Crash

        host.start_effect = crash
        with self.assertRaises(Crash):
            host.tick()
        host.now = vienna("2026-12-22 08:03")
        host.running, host.exists, host.lines = False, False, []
        host.run_until(vienna("2026-12-22 09:00"))
        self.assertNoLoginAfter(host)
        self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 1))
        self.assertIn(sup.UNCLEAR_REASON, host.mails[0])

    def test_full_disk(self) -> None:
        # Nothing that has to be written may come before the stop or the page.
        host = self.opened()
        host.disk_full = True
        host.now = vienna("2026-12-22 14:04:55")
        host.log(REJECTED)
        host.run_until(vienna("2026-12-22 15:00"))
        self.assertFalse(host.running)
        self.assertEqual((host.summary["phase"], host.codes[-1], len(host.mails)), ("halted", RED, 1))
        self.assertIn("the login was rejected", host.mails[0])
        self.assertIn("cannot be written", host.mails[0])
        self.assertEqual(host.published()["state"], "halted")
        host.disk_full = False
        host.run_until(vienna("2026-12-23 09:00"), coarse=True)
        self.assertEqual((host.summary["phase"], host.codes[-1], len(host.mails)), ("halted", 0, 1))
        self.assertNoLoginAfter(host)

    def test_corrupt_state_on_a_full_disk_pages_once_and_hides_no_rejection(self) -> None:
        host = self.opened()
        Path(host.config.state_path).write_text("{")
        host.disk_full = True
        host.run_until(vienna("2026-12-22 09:30"))
        self.assertEqual((host.running, len(host.mails)), (True, 1))
        host.log(REJECTED)
        host.run_until(vienna("2026-12-22 09:45"))
        self.assertEqual((host.running, len(host.mails)), (False, 2))
        self.assertIn("the login was rejected", host.mails[1])

    def test_halt_line_counts_although_the_rest_of_the_log_is_lost(self) -> None:
        # Codex 8: a flood after the rejection.
        host = self.opened()
        host.logs_ok = False
        host.log(REJECTED)
        host.run_until(vienna("2026-12-22 08:35"))
        self.assertEqual((host.running, host.summary["phase"]), (False, "halted"))

    def test_rejection_missed_by_a_dead_supervisor_blocks_the_next_morning(self) -> None:
        host = self.opened()
        host.now = vienna("2026-12-22 14:00")
        host.log(REJECTED)
        host.now = vienna("2026-12-23 07:59")
        host.running = False
        host.run_until(vienna("2026-12-23 09:00"), coarse=True)
        self.assertEqual(host.summary["phase"], "halted")
        host.clear()
        self.assertIn("operator-clear", host.summary["notes"])
        host.run_until(vienna("2026-12-23 12:00"), coarse=True)
        self.assertNoLoginAfter(host)

    def test_container_that_vanished_while_it_ran_blocks_the_next_morning(self) -> None:
        # The last minutes of its log were never read.
        host = self.opened()
        host.now = vienna("2026-12-22 14:03")
        host.running, host.exists, host.lines = False, False, []
        host.run_until(vienna("2026-12-23 12:00"), coarse=True)
        self.assertEqual((host.summary["phase"], len(host.starts), len(host.mails)), ("halted", 1, 1))
        self.assertIn(sup.GONE_REASON, host.mails[0])

    def test_container_that_vanished_before_its_last_lines_were_read_is_a_halt(self) -> None:
        # Seen stopped once, but without its log; then it is gone.
        host = self.opened()
        host.now = vienna("2026-12-22 14:03")
        host.log(REJECTED)
        host.running = False
        text, host.lines, host.logs_ok = host.lines, [], False
        self.assertTrue(text)
        host.run_until(vienna("2026-12-22 14:05"))
        self.assertEqual(host.summary["phase"], "outage")
        host.exists, host.logs_ok = False, True
        host.run_until(vienna("2026-12-22 14:10"))
        self.assertEqual(host.summary["phase"], "halted")
        self.assertIn(sup.GONE_REASON, host.mails[-1])
        # One clear by a person who checked is enough.
        host.clear(sup.LOG_CHECKED)
        host.run_until(vienna("2026-12-23 08:30"), coarse=True)
        self.assertEqual((len(host.starts), host.summary["phase"]), (2, "api_ready"))

    def test_container_removed_after_the_evening_stop_is_no_halt(self) -> None:
        host = self.opened()
        host.run_until(vienna("2026-12-22 23:30"), coarse=True)
        host.exists, host.lines = False, []
        host.run_until(vienna("2026-12-23 08:30"), coarse=True)
        self.assertEqual((host.summary["phase"], len(host.starts), host.mails), ("api_ready", 2, []))

    def test_network_fault_at_the_login_is_no_refusal(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login = NO_NETWORK
        host.login_run()
        self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 1))
        self.assertIn(sup.UNCLEAR_REASON, host.mails[0])
        self.assertNotIn("rejected", host.mails[0])

    def test_unfinished_login_is_a_halt_of_its_own_kind(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login, host.api_after = ((2, FULL_LOGIN), (20, "IBC: Login attempt: 1")), None
        host.tick()
        host.run_until(vienna("2026-12-22 08:10"))
        self.assertTrue(host.running, "inside the startup time")
        host.run_until(vienna("2026-12-22 08:15"))
        self.assertEqual((host.running, len(host.stops), len(host.mails)), (False, 1, 1))
        self.assertIn(sup.UNFINISHED_REASON, host.mails[0])

    def test_new_halt_is_mailed_whatever_was_mailed_before(self) -> None:
        # Codex round 2, 7: an old outage, or a recovery that was never delivered, hid the next halt.
        for undelivered_recovery in (False, True):
            with self.subTest(undelivered_recovery=undelivered_recovery):
                host = self.opened()
                host.api_after = None
                host.run_until(vienna("2026-12-22 09:00"))
                self.assertEqual(len(host.mails), 1)
                if undelivered_recovery:
                    host.api_after, host.mail_ok = 1, False
                    host.run_until(vienna("2026-12-22 09:05"))
                    host.mail_ok = True
                host.log(REJECTED)
                host.run_until(vienna("2026-12-22 09:10"))
                self.assertEqual(len(host.mails), 2)
                self.assertIn("the login was rejected", host.mails[1])

    def test_real_reason_replaces_an_unclear_end(self) -> None:
        # The log was unreadable at first; the unclear halt must not hide a rejection.
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login = ()
        host.tick()
        host.now += 60
        host.running, host.logs_ok = False, False
        host.run_until(vienna("2026-12-22 08:10"))
        self.assertEqual(host.summary["phase"], "outage", "nothing is judged without the log")
        host.logs_ok = True
        host.run_until(vienna("2026-12-22 08:15"))
        unclear = host.published()["incident"]
        self.assertIn(sup.UNCLEAR_REASON, host.mails[-1])
        mails = len(host.mails)
        host.log(REJECTED)
        host.tick(clear=unclear)
        self.assertEqual((host.summary["phase"], host.codes[-1]), ("halted", RED))
        self.assertIn("the login was rejected", host.mails[-1])
        self.assertEqual(len(host.mails), mails + 1)

    def test_halted_gateway_that_does_not_stop_fails_the_unit(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login, host.stop_works = REJECTED_LOGIN, False
        host.login_run()
        self.assertEqual((host.summary["phase"], host.codes[-1]), ("halted", RED))
        self.assertIn("STILL RUNNING", host.mails[0])
        host.stop_works = True
        host.run_until(vienna("2026-12-22 08:10"))
        self.assertEqual((host.running, host.codes[-1]), (False, 0))

    def test_harmless_lines_do_not_halt(self) -> None:
        for text in (
            ".>\t\ton2fatimeout: exit", "IBC: Auto logoff time set to 11:00 PM",
            "IBC: Configuration tasks completed: Lock and Exit", "IBC: Login dialog WINDOW_OPENED: LoginState is LOGGED_OUT",
            "socat[4711] N opening connection to AF=2 127.0.0.1:4002", FULL_LOGIN, "IBC: Re-login to session",
        ):
            self.assertFalse(halts(text), text)


class ReloginTests(HostTest):
    """IBC answers IB's "Re-login is required" by itself, without a setting."""

    def test_two_relogins_that_complete_change_nothing(self) -> None:
        # Seen by the broker's answer to the pusher, or by IBC's line alone.
        for evidence in ("session", "line"):
            with self.subTest(evidence):
                host = self.opened()
                for text in ("2026-12-22 10:04:30", "2026-12-22 13:01:00"):
                    host.now = vienna(text)
                    host.relogin(40) if evidence == "session" else host.relogin(None, ((40, "IBC: Login has completed"),))
                    host.run_until(host.now + 600)
                    self.assertFalse(host.summary["login_open"])
                    host.gaps.clear()
                host.run_until(vienna("2026-12-22 22:50"), coarse=True)
                self.assertEqual((host.running, host.stops, host.summary["relogins"]), (True, [], 2))
                self.assertEqual((host.summary["phase"], host.mails, set(host.codes)), ("api_ready", [], {0}))
                host.run_until(vienna("2026-12-23 09:00"), coarse=True)
                self.assertEqual((len(host.starts), host.summary["relogins"], host.mails), (2, 0, []))

    def test_third_relogin_ends_the_day_with_one_page(self) -> None:
        # Spread over the day, or five within one timer interval.
        for times in (("10:04:30", "10:09:30", "19:33"), ("10:01", "10:01:30", "10:02", "10:02:30", "10:03")):
            with self.subTest(times=times):
                host = self.opened()
                for text in times:
                    self.assertTrue(host.running)
                    host.run_until(vienna("2026-12-22 " + text))
                    host.relogin(5 if text != times[-1] else None)  # how the last one ends is not asked
                host.run_until(host.now + 300)
                self.assertEqual((host.running, len(host.stops), len(host.mails)), (False, 1, 1))
                self.assertIn(sup.RELOGINS_REASON, host.mails[0])
                self.assertEqual((host.published()["state"], host.published()["incident"]), ("outage", None))
                host.run_until(vienna("2026-12-22 20:01"), coarse=True)
                self.assertEqual(set(host.codes), {0})
                host.tick(manual=True)
                self.assertEqual((host.codes[-1], len(host.starts)), (RED, 1))
                self.assertIn("2 re-logins", host.summary["reason"])
                host.run_until(vienna("2026-12-23 07:55"), coarse=True)
                self.assertEqual(len(host.mails), 1)
                host.run_until(vienna("2026-12-23 09:00"))
                self.assertEqual([local(at) for at in host.starts][1:], ["Wed 2026-12-23 08:00"])
                self.assertEqual((host.summary["phase"], len(host.mails)), ("api_ready", 2))
                self.assertIn("recovered", host.mails[1])

    def test_relogins_count_across_the_containers_of_a_day(self) -> None:
        host = self.opened()
        for _ in range(2):
            host.run_until(host.now + 1000)
            host.relogin()
        host.run_until(host.now + 600)
        host.running = False
        host.login_run(manual=True)
        host.run_until(host.now + 300)
        self.assertEqual((host.summary["phase"], len(host.starts), host.summary["relogins"]), ("api_ready", 2, 2))
        host.relogin()
        host.run_until(host.now + 300)
        self.assertEqual((host.running, len(host.mails)), (False, 1))

    def test_third_relogin_after_a_start_by_hand_at_the_weekend(self) -> None:
        host = Host(self, vienna("2026-12-19 10:01"))
        host.login_run(manual=True)
        for _ in range(3):
            host.now += 1
            host.relogin()
        host.run_until(vienna("2026-12-21 09:00"), coarse=True)
        self.assertEqual([local(at) for at in host.starts][1:], ["Mon 2026-12-21 08:00"])
        self.assertEqual([sup.RELOGINS_REASON in text for text in host.mails], [True, False])

    def test_third_relogin_holds_at_the_weekend_also_without_the_state_file(self) -> None:
        host = Host(self, vienna("2026-12-19 10:01"))
        backup = Path(host.config.state_path).read_text()
        host.login_run(manual=True)
        for _ in range(3):
            host.now += 1
            host.relogin()
        host.run_until(host.now + 300)
        self.assertFalse(host.running)
        Path(host.config.state_path).write_text(backup)
        host.tick(manual=True)
        self.assertEqual((len(host.starts), host.codes[-1]), (1, RED))

    def test_any_relogin_ends_a_session_whose_state_was_lost(self) -> None:
        for in_log in (0, 1):
            with self.subTest(in_log=in_log):
                host = self.opened()
                if in_log:
                    host.relogin()
                    host.run_until(host.now + 600)
                Path(host.config.state_path).write_text("{")
                host.run_until(host.now + 300)
                self.assertEqual((host.running, host.summary["relogins"]), (True, 2))
                host.now += 1
                host.relogin()
                host.run_until(host.now + 300)
                self.assertEqual((host.running, host.summary["phase"], len(host.mails)), (False, "halted", 1))

    def test_third_relogin_whose_stop_fails(self) -> None:
        host = self.opened()
        host.stop_works = False
        for _ in range(3):
            host.now += 1
            host.relogin()
        host.run_until(host.now + 300)
        self.assertEqual((host.codes[-1], len(host.mails)), (RED, 1))
        self.assertIn("STILL RUNNING", host.mails[0])
        host.stop_works = True
        host.run_until(host.now + 300)
        self.assertEqual((host.running, host.codes[-1]), (False, 0))

    def assertUnfinished(self, host: Host, reason: str, relogins: int = 1) -> None:
        self.assertEqual((host.running, host.summary["phase"], len(host.mails)), (False, "halted", 1))
        self.assertEqual((host.state().halt_reason, host.summary["relogins"]), (reason, relogins))
        self.assertIn(reason, host.mails[0])

    def test_relogin_that_does_not_complete_is_an_unfinished_login(self) -> None:
        # The API port and the success line from before it prove nothing.
        host = self.opened()
        host.now = vienna("2026-12-22 10:04:59")
        host.log("IBC: Login has completed")
        host.now += 0.9
        host.relogin(None)
        host.run_until(vienna("2026-12-22 10:15"), lambda: self.assertEqual(host.summary["phase"], "starting"))
        self.assertEqual((host.running, host.mails), (True, []))
        host.run_until(vienna("2026-12-22 10:20"))
        self.assertUnfinished(host, sup.UNFINISHED_REASON)
        host.clear()
        host.login_run(manual=True)
        self.assertEqual(host.summary["phase"], "api_ready")

    def test_publish_proves_a_relogin_only_with_a_later_answer_of_the_broker(self) -> None:
        # Codex round 4, 2. At 10:05 the newest post is from after the click and says gateway
        # true: first with a snapshot from before the click, then with one that is newer, but
        # may rest on an answer from before it.
        for click in ("10:04:40", "10:04:10"):
            with self.subTest(click=click):
                host = self.opened()
                host.now = vienna("2026-12-22 " + click)
                host.relogin(None)
                host.run_until(vienna("2026-12-22 10:05"))
                self.assertIs(host.summary["pusher_gateway"], True)
                self.assertEqual((host.summary["phase"], host.summary["login_open"]), ("starting", True))

    def test_relogin_while_the_pusher_is_silent_says_so(self) -> None:
        # Nobody shall look for a password problem.
        for silence in ("no post", "no post after six minutes", "no log"):
            with self.subTest(silence):
                host = self.opened()
                host.now = vienna("2026-12-22 10:03")
                if silence == "no log":
                    host.posts = lambda: ""
                else:
                    host.last_post = host.now + (0 if silence == "no post" else 360)
                host.relogin(None if silence == "no post after six minutes" else 40)
                host.run_until(vienna("2026-12-22 10:20"))
                self.assertUnfinished(host, "re-login not confirmed, results pusher silent")

    def test_login_that_completes_after_its_time_is_unfinished(self) -> None:
        # Codex round 4, 1: click 10:00:05, through at 10:13:24, look at 10:15.
        late = 13 * 60 + 19
        for name, back, then in (
            ("answer", late, ()), ("line", None, ((late, "IBC: Login has completed"),)),
        ):
            with self.subTest(name):
                host = self.opened()
                host.now = vienna("2026-12-22 10:00:05")
                host.relogin(back, then)
                host.run_until(vienna("2026-12-22 10:15"))
                self.assertUnfinished(host, sup.UNFINISHED_REASON)
        host = Host(self, vienna("2026-12-22 07:58"))
        host.login, host.api_after = ((2, FULL_LOGIN), (late, "IBC: Login has completed")), late
        host.run_until(vienna("2026-12-22 08:15"))
        self.assertUnfinished(host, sup.UNFINISHED_REASON, relogins=0)

    def test_login_that_completes_in_time_counts_although_it_is_seen_later(self) -> None:
        # It has until 10:14:20, the look is at 10:15: the newest post is too late, not the one before.
        host = self.opened()
        host.now = vienna("2026-12-22 10:02:20")
        host.relogin(640)
        host.run_until(vienna("2026-12-22 10:20"))
        self.assertEqual((host.running, host.summary["phase"], host.mails), (True, "api_ready", []))

    def test_second_relogin_gives_the_first_no_more_time(self) -> None:
        # The first at 10:00:05 has until 10:12:05. Both are through 60 s after the second.
        for second, in_time in (("10:09", True), ("10:12", False)):
            with self.subTest(second=second):
                host = self.opened()
                host.now = vienna("2026-12-22 10:00:05")
                host.relogin(None)
                host.run_until(vienna(f"2026-12-22 {second}"))
                host.relogin(60, ((60, "IBC: Login has completed"),))
                host.run_until(vienna("2026-12-22 10:15"))
                if in_time:
                    self.assertEqual((host.summary["phase"], host.summary["relogins"]), ("api_ready", 2))
                else:
                    self.assertUnfinished(host, sup.UNFINISHED_REASON, relogins=2)

    def test_answer_from_between_two_relogins_proves_only_the_first(self) -> None:
        # The second is already counted when a post about the time before it arrives. Its line is
        # read again at the next look and does not count again.
        host = self.opened()
        host.now = vienna("2026-12-22 10:03:40")
        host.relogin(5)
        host.now = vienna("2026-12-22 10:04:55")
        host.relogin(None)
        host.run_until(vienna("2026-12-22 10:10"))
        self.assertEqual((host.summary["login_open"], host.summary["relogins"]), (True, 2))

    def test_relogin_that_ends_the_container_is_an_unclear_login(self) -> None:
        host = self.opened()
        host.now = vienna("2026-12-22 10:01")
        host.relogin(None, NO_NETWORK)
        host.run_until(vienna("2026-12-22 10:05"))
        self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 1))
        self.assertIn(sup.UNCLEAR_REASON, host.mails[0])

    def test_refusal_after_any_relogin_is_a_halt(self) -> None:
        # Also after the third, when the refusal comes between the last look and the stop.
        for count in (1, 3):
            with self.subTest(count=count):
                host = self.opened()
                host.now = vienna("2026-12-22 10:04:30")
                for _ in range(count - 1):
                    host.relogin()
                    host.now += 1
                host.relogin(None, ((35, REJECTED),))
                host.run_until(vienna("2026-12-22 10:10"))
                self.assertEqual((host.running, host.summary["phase"]), (False, "halted"))
                self.assertIn("the login was rejected", host.mails[-1])
                host.run_until(vienna("2026-12-23 12:00"), coarse=True)
                self.assertNoLoginAfter(host)

    def test_relogin_does_not_replace_a_refusal(self) -> None:
        # The stop fails, IBC goes on, and then the container ends: Markus still has to look.
        host = self.opened()
        host.stop_works = False
        host.log(REJECTED)
        host.run_until(host.now + 300)
        host.relogin(None)
        host.stop_works = True
        host.run_until(host.now + 600)
        self.assertEqual((host.running, host.summary["phase"]), (False, "halted"))
        self.assertIn("the login was rejected", host.summary["reason"])
        host.clear()
        host.run_until(host.now + 300)
        self.assertEqual(host.summary["phase"], "outage", "the clear covers what came with the refusal")

    def test_relogin_that_the_evening_stop_cuts_off_is_unclear(self) -> None:
        host = self.opened()
        host.run_until(vienna("2026-12-22 22:54:30"), coarse=True)
        host.relogin(None)
        host.run_until(vienna("2026-12-22 23:00"))
        self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 1))
        self.assertIn(sup.UNCLEAR_REASON, host.mails[0])


class ClearTests(HostTest):
    def halted(self) -> Host:
        host = Host(self, vienna("2026-12-22 08:00"))
        host.login = REJECTED_LOGIN
        host.login_run()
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
        host.login_run(manual=True)
        self.assertEqual((host.summary["phase"], len(host.starts)), ("api_ready", 2))
        host.run_until(vienna("2026-12-23 09:00"), coarse=True)
        self.assertEqual([local(at) for at in host.starts][2:], ["Wed 2026-12-23 08:00"])

    def test_run_that_takes_a_clear_starts_nothing(self) -> None:
        # Codex round 4, 5: a start by hand that was still waiting came with the clear.
        host = self.halted()
        host.login = GOOD_LOGIN
        host.tick(clear=host.published()["incident"], manual=True)
        self.assertEqual((len(host.starts), host.codes[-1], host.summary["phase"]), (1, RED, "outage"))
        self.assertIn("operator-clear", host.summary["notes"])
        self.assertIn("manual start dropped", host.summary["reason"])
        host.run_until(host.now + 600)
        self.assertEqual(len(host.starts), 1, "the request does not wait")
        host.login_run(manual=True)
        self.assertEqual((len(host.starts), host.summary["phase"]), (2, "api_ready"))
        # A refused clear when the automatic start is due: the next run makes it.
        host = Host(self, vienna("2026-12-22 08:00"))
        host.tick(clear="20260101T000000Z", manual=True)
        self.assertEqual((host.starts, host.codes), ([], [RED]))
        self.assertIn("there is no halt", host.summary["reason"])
        self.assertIn("manual start dropped", host.summary["reason"])
        host.run_until(vienna("2026-12-22 08:10"))
        self.assertEqual([local(at) for at in host.starts], ["Tue 2026-12-22 08:05"])
        self.assertEqual((host.state().manual_day, host.mails), (None, []))

    def test_rejection_after_a_clear_pages_again(self) -> None:
        host = self.halted()
        host.run_until(vienna("2026-12-23 07:51"), coarse=True)
        host.clear()  # In the morning before the opening: also then nothing starts by itself.
        self.assertEqual(host.published()["next_opening"], "2026-12-24T08:00:00+01:00")
        host.run_until(vienna("2026-12-23 12:00"), coarse=True)
        self.assertEqual(len(host.starts), 1)
        mails = len(host.mails)
        host.now += 1
        host.login_run(manual=True)
        self.assertEqual((len(host.starts), len(host.mails)), (2, mails + 1))
        self.assertEqual(host.summary["phase"], "halted")
        self.assertIn("the login was rejected", host.mails[-1])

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
        host.login, host.stop_works = REJECTED_LOGIN, False
        host.login_run()
        host.now = vienna("2026-12-22 08:40")  # the rejection is older than any look back
        host.clear()
        self.refused(host, "not confirmed stopped")
        host.stop_works = True
        host.tick()
        host.logs_ok = False
        host.clear()
        self.refused(host, "cannot be read")
        self.assertEqual(host.summary["phase"], "halted")

    def test_clear_without_the_log_needs_the_flag_and_starts_nothing(self) -> None:
        # Codex round 3, 3: the container is gone, so nothing shows whether the login was rejected.
        def gone(host):
            host.exists, host.lines = False, []

        def unreadable(host):
            host.logs_ok = False

        for breaks in (gone, unreadable):
            with self.subTest(breaks=breaks.__name__):
                host = self.halted()
                host.run_until(vienna("2026-12-23 07:51"), coarse=True)
                breaks(host)
                incident, mails = host.published()["incident"], len(host.mails)
                for flag in ("", " checked"):
                    host.clear(flag)
                    self.assertEqual((host.published()["incident"], host.codes[-1]), (incident, RED))
                host.clear(sup.LOG_CHECKED)
                self.assertEqual((host.published()["incident"], host.codes[-1]), (None, 0))
                self.assertIn(sup.CLEARED_BLIND, host.summary["notes"])
                self.assertTrue(host.state().cleared_without_log)
                self.assertEqual(len(host.mails), mails + 1)
                self.assertIn("cleared by hand without the log", host.mails[-1])
                host.logs_ok = True
                host.run_until(vienna("2026-12-23 22:30"), coarse=True)
                self.assertEqual(len(host.starts), 1)
                self.assertNotEqual(host.summary["phase"], "halted", "the old rejection is dealt with")
                host.login = GOOD_LOGIN
                host.run_until(vienna("2026-12-24 08:30"), coarse=True)
                self.assertEqual([local(at) for at in host.starts][1:], ["Thu 2026-12-24 08:00"])

    def test_flag_changes_nothing_when_the_log_is_there(self) -> None:
        host = self.halted()
        mails = len(host.mails)
        host.clear(sup.LOG_CHECKED)
        self.assertIn("operator-clear", host.summary["notes"])
        self.assertEqual((host.state().cleared_without_log, len(host.mails)), (False, mails))

    def test_clear_needs_a_synchronised_clock(self) -> None:
        # The time of the clear decides which halt lines count afterwards.
        host = self.halted()
        host.clock_ok = False
        host.clear()
        self.refused(host, "clock")

    def test_rejection_from_before_the_clear_does_not_count_again(self) -> None:
        # Codex round 3, 6: rejected 5 seconds before a run, cleared 30 seconds after it.
        host = self.opened()
        host.now = vienna("2026-12-22 08:34:55")
        host.log(REJECTED)
        host.run_until(vienna("2026-12-22 08:35"))
        self.assertEqual(host.summary["phase"], "halted")
        host.now = vienna("2026-12-22 08:35:30")
        host.clear()
        self.assertIn("operator-clear", host.summary["notes"])
        mails = len(host.mails)
        host.run_until(vienna("2026-12-22 08:40"))
        self.assertEqual((host.summary["phase"], len(host.mails)), ("outage", mails))
        host.login = REJECTED_LOGIN
        host.login_run(manual=True)
        self.assertEqual(host.summary["phase"], "halted", "a later rejection counts")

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

    def test_failed_evening_stop_is_not_absorbed_by_an_announced_halt(self) -> None:
        # Codex round 3, 7: with a corrupt state the session goes on until the evening.
        host = self.opened()
        Path(host.config.state_path).write_text("{")
        host.run_until(vienna("2026-12-22 22:50"), coarse=True)
        self.assertEqual((host.running, host.summary["phase"], len(host.mails)), (True, "halted", 1))
        host.stop_works = False
        host.run_until(vienna("2026-12-22 23:10"))
        self.assertEqual((host.summary["phase"], host.codes[-1], len(host.mails)), ("halted", RED, 2))
        self.assertIn("STILL RUNNING", host.mails[1])

    def test_failed_evening_stop_is_not_absorbed_by_a_failed_stop_at_daytime(self) -> None:
        host = self.opened()
        host.stop_works = False
        host.log(REJECTED)
        host.run_until(vienna("2026-12-22 22:50"), coarse=True)
        self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 1))
        host.run_until(vienna("2026-12-23 07:55"), coarse=True)
        self.assertEqual((host.summary["phase"], len(host.mails)), ("halted", 2))
        # The same after a start by hand at the weekend, when the schedule itself is closed all day.
        host = Host(self, vienna("2026-12-19 10:00"))
        host.login, host.stop_works = REJECTED_LOGIN, False
        host.login_run(manual=True)
        host.run_until(vienna("2026-12-19 22:50"), coarse=True)
        self.assertEqual(len(host.mails), 1)
        host.run_until(vienna("2026-12-19 23:30"), coarse=True)
        self.assertEqual(len(host.mails), 2)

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
        self.assertEqual((len(host.mails), host.summary["phase"]), (2, "api_ready"))
        self.assertIn("recovered", host.mails[1])

    def test_silent_docker_later_at_night_pages_only_when_it_lasts(self) -> None:
        for since in ("2026-12-22 22:58", "2026-12-23 02:00"):
            with self.subTest(since=since):
                host = self.evening()
                host.run_until(vienna(since), coarse=True)
                self.assertFalse(host.running)
                host.docker_ok = False
                host.tick()
                self.assertEqual((host.summary["phase"], host.mails), ("outage", []))
                host.run_until(vienna(since) + 1200)
                self.assertEqual(len(host.mails), 1)

    def test_silent_docker_since_a_late_start_pages_at_the_stop(self) -> None:
        host = Host(self, vienna("2026-12-22 22:31"))

        def start() -> int:
            host.boot_container()
            host.docker_ok = False
            return 0

        host.start_effect = start
        host.tick(manual=True)
        host.run_until(vienna("2026-12-22 22:52"))
        mails = len(host.mails)
        host.run_until(vienna("2026-12-22 22:59"))
        self.assertEqual(len(host.mails), mails + 1)
        self.assertIn("could not be confirmed", host.mails[-1])

    def test_gateway_started_by_anything_else_at_night_is_stopped(self) -> None:
        host = self.evening()
        host.run_until(vienna("2026-12-23 02:00"), coarse=True)
        host.boot_container()
        host.run_until(vienna("2026-12-23 02:05"))
        self.assertEqual((host.running, host.mails), (False, []))

    def test_stop_command_is_bounded_and_confirmed_by_docker(self) -> None:
        config = fixture.cfg(Path("/nonexistent"))
        for status, result in (("Exited (143) 1 second ago", True), ("Up 15 hours", False), ("", True), (None, None)):
            calls = []

            def docker(_config, args, timeout=15, status=status, calls=calls):
                calls.append((args, timeout))
                if args[0] == "ps" and status is None:
                    return sup.DockerResult(kind="timeout")
                return sup.DockerResult(kind="ok", stdout=f"{status}\n" if status else "")

            with mock.patch.object(sup, "docker_command", docker):
                self.assertIs(sup.stop_gateway(config), result)
            self.assertEqual(calls[0], (["stop", "-t", "90", "ib-gateway"], 120))


FAKE_COMMAND = """#!{python}
import pathlib, sys
here, name, args = pathlib.Path({here!r}), pathlib.Path(sys.argv[0]).name, sys.argv[1:]
if name in ("sudo", "flock"):  # flock -w 900 LOCK COMMAND
    import os
    command = args if name == "sudo" else args[3:]
    os.execvp(command[0], command)
with open(here / "calls", "a") as calls:
    calls.write(" ".join([name, *args]) + chr(10))
if args[0] == "is-active":
    states = (here / "states").read_text().splitlines()
    print(states[0])
    (here / "states").write_text(chr(10).join(states[1:]))
if args[0] == {broken!r} and name == "docker":
    sys.exit({fails})
if args[0] == "ps":
    print("ib-gateway Exited (143) 1 second ago")
"""


class FirstStepTests(unittest.TestCase):
    """The first step of a switch, a rollback and parking is run as it stands in the runbook."""

    def first_step(self, states: list[str], code: int = 0) -> tuple[list[str], str]:
        return self.run_block("### First step", "sudo flock", states, broken="stop", fails=code, code=code)

    def run_block(
        self, heading: str, begin: str, states: list[str] = (), broken: str = "", fails: int = 0, code: int = 0,
        marker: bool = False,
    ) -> tuple[list[str], str]:
        """`fails` is the result of the docker command `broken`, `code` that of the whole block."""
        runbook = (fixture.REPO / "hosts/hsb0/docs/IB-GATEWAY.md").read_text()
        section = runbook[runbook.index(heading):]
        script = section[section.index(begin):]
        script = script[:script.index("```")]
        with tempfile.TemporaryDirectory() as directory:
            here = Path(directory)
            (here / "states").write_text("\n".join(states))
            if marker:
                (here / "old-generation-gone").touch()
            for name in ("sudo", "flock", "systemctl", "docker", "sleep", "just"):
                (here / name).write_text(
                    FAKE_COMMAND.format(python=sys.executable, here=directory, broken=broken, fails=fails)
                )
                (here / name).chmod(0o700)
            for path in ("/root/", "/run/old-generation-gone"):
                script = script.replace(path, path.replace(path[:path.rindex("/")], directory))
            result = subprocess.run(
                ["bash", "-c", script], capture_output=True, text=True, check=False,
                env={"PATH": f"{directory}:{os.environ['PATH']}"},
            )
            self.assertEqual(result.returncode, code, result.stderr)
            return (here / "calls").read_text().splitlines(), result.stdout

    def test_waits_for_active_runs_and_stops_the_gateway_last(self) -> None:
        # Codex round 3, 1: on Saturday at 05:00 the weekly update can be active.
        calls, output = self.first_step(["activating", "activating", "inactive", "deactivating", "inactive"])
        update, supervisor = "systemctl is-active compose-hsb0-update compose-hsb0", "systemctl is-active ib-gateway-session"
        self.assertEqual(calls, [
            "systemctl stop compose-hsb0-update.timer", update, "sleep 5", update, "sleep 5", update,
            "systemctl stop ib-gateway-session.timer", supervisor, "sleep 5", supervisor,
            "docker stop -t 90 ib-gateway",
            "docker ps -a --filter name=^ib-gateway$ --format {{.Names}} {{.Status}}",
        ])
        self.assertIn("ib-gateway Exited", output)

    def test_switch_saves_the_log_and_removes_the_old_container_first(self) -> None:
        # Codex round 4, 6: a container from before OPS-1127 still has IBC's restart loop.
        look = "systemctl list-timers ib-gateway-session.timer compose-hsb0-update.timer"
        for broken, calls in (
            ("", ["docker logs --timestamps ib-gateway", "docker rm ib-gateway", "just switch", look]),
            ("logs", ["docker logs --timestamps ib-gateway", look]),
            ("rm", ["docker logs --timestamps ib-gateway", "docker rm ib-gateway", look]),
        ):
            with self.subTest(broken=broken):
                done, _ = self.run_block("### Switching to this version", "sudo bash", broken=broken, fails=1)
                self.assertEqual(done, calls)

    def test_second_rollback_in_the_same_boot_is_blocked_too(self) -> None:
        # Codex round 5, 3: parking after the first one left the marker that lifts the block.
        for marker in (False, True):
            with self.subTest(marker=marker):
                calls, output = self.run_block("### Rollback to a generation", "sudo bash", marker=marker)
                self.assertEqual([call.split()[1] for call in calls], ["edit", "show"])
                self.assertEqual(output.splitlines()[-1], "no marker")

    def test_failed_stop_does_not_look_like_success(self) -> None:
        self.assertNotIn("Exited", self.first_step(["inactive", "inactive"], code=1)[1])


class PrerequisiteTests(HostTest):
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
            host.run_until(vienna("2026-12-22 08:05"))
        self.assertEqual(list(dict.fromkeys(states)), ["planned_off", "starting", "api_ready"])
        self.assertEqual(host.published()["next_opening"], "2026-12-23T08:00:00+01:00")

    def test_unwritable_status_does_not_hide_a_halt(self) -> None:
        host = Host(self, vienna("2026-12-22 08:00"), status_path="/nonexistent/status.json")
        host.login = REJECTED_LOGIN
        host.login_run()
        self.assertEqual((host.summary["phase"], len(host.mails), host.running), ("halted", 1, False))
        self.assertEqual(host.codes[-1], RED)


if __name__ == "__main__":
    unittest.main()
