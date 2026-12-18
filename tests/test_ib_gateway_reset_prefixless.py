"""OPS-465 / OPS-915: IB Gateway 10.50.1k logs the nightly-reset rejection
without "Re-login is required". It earns the same ONE delayed cold restart only
inside the New York reset window, after a healthy cycle in the same generation,
and with no restart yet in this outage. Discovered by T77; no broker calls.
"""

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from test_ib_gateway_session_supervisor import cfg, obs, sup

# 2026-12-18 05:19:16Z = 00:19:16 New York (EST): the first live 10.50.1k reset.
REJ = datetime(2026, 12, 18, 5, 19, 16, tzinfo=timezone.utc).timestamp()
GEN = "fixture:100"


def line(stamp, body):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace("+00:00", "Z") + " " + body


def new_log(rejected_at=REJ):
    # Live shape: one rejection logged three times in the same second.
    return [line(rejected_at, "IBC: Unrecognized Username or Password")] * 3


def old_log(rejected_at=REJ):
    return [
        line(rejected_at - 60, "IBC: Re-login is required"),
        line(rejected_at, "IBC: Unrecognized Username or Password"),
    ]


def healthy_before(rejected_at=REJ, **overrides):
    values = dict(
        phase=sup.PHASE_API_READY, login_state=sup.LOGIN_LOGGED_IN,
        login_generation=GEN, last_healthy_at=rejected_at - 290,
    )
    values.update(overrides)
    return sup.SupervisorState(**values)


def observation(lines, now, **overrides):
    values = dict(
        now=now, container_started_at=now - 20 * 3600,
        container_generation=GEN, container_healthy=True, api_listening=True,
    )
    values.update(overrides)
    collected = sup.collect_meaningful_events_from_lines(lines, values["container_started_at"])
    if collected.kind != "ok":
        raise AssertionError(collected.kind)
    login, manual, twofa = sup.classify_login(collected.text, [])
    reset, rejected, recovered = sup.classify_reset_relogin(
        collected.text, values["container_started_at"], values["now"],
    )
    prefixless = sup.classify_prefixless_reset_rejection(
        collected.text, values["container_started_at"], values["now"],
    )
    return obs(
        **values, login_state=login, manual_action=manual, twofa_evidence=twofa,
        auth_failure_class=collected.auth_failure_class,
        reset_relogin_rejected_at=reset, login_rejected_at=rejected,
        reset_relogin_recovered=recovered, prefixless_reset_rejected_at=prefixless,
    )


class PrefixlessResetTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = cfg(Path(directory.name))
        self.restarts = []

    def restart(self, config):
        reserved = sup.load_supervisor_state(config.state_path)
        self.assertEqual(reserved.restarts_this_outage, 1)
        self.assertTrue(reserved.reset_relogin_restart_pending)
        self.restarts.append(config.container_name)
        return 0

    def cycle(self, current, state):
        with mock.patch("builtins.print"):
            return sup.run_cycle(
                current, self.config, state, restarter=self.restart,
                locker=lambda: True, unlocker=lambda _held: None,
            )[0]

    def decide(self, lines, now=REJ + 300, state=None, **overrides):
        return sup.decide(
            observation(lines, now, **overrides),
            healthy_before() if state is None else state, self.config,
        )

    # 1. The new 10.50.1k log: wait five minutes, then exactly one cold restart.
    def test_new_log_waits_then_restarts_once(self):
        early = self.cycle(observation(new_log(), REJ + 5), healthy_before())
        self.assertEqual(early.action, sup.ACTION_NONE)
        self.assertIn(sup.NOTE_PREFIXLESS_RESET, early.notes)
        self.assertEqual(self.restarts, [])
        state = sup.load_supervisor_state(self.config.state_path)
        self.assertEqual(state.last_healthy_at, REJ - 290)
        first = self.cycle(observation(new_log(), REJ + 300), state)
        self.assertEqual(first.action, sup.ACTION_RESTART)
        self.assertIn("auth-class:reset_relogin_rejected", first.notes)
        self.assertEqual(self.restarts, ["ib-gateway"])
        again = self.cycle(
            observation(new_log(), REJ + 600), sup.load_supervisor_state(self.config.state_path),
        )
        self.assertNotEqual(again.action, sup.ACTION_RESTART)
        self.assertEqual(self.restarts, ["ib-gateway"])

    # 2. The old signature keeps its path and never gets the new note.
    def test_old_signature_unchanged(self):
        decision = self.decide(old_log())
        self.assertEqual(decision.action, sup.ACTION_RESTART)
        self.assertNotIn(sup.NOTE_PREFIXLESS_RESET, decision.notes)
        self.assertIsNone(sup.classify_prefixless_reset_rejection("\n".join(old_log()), None, REJ + 300))

    # 3. Outside the reset window it stays a halt; edges are New York time, DST-aware.
    def test_outside_window_halts(self):
        winter = lambda h, m, s=0: datetime(2026, 12, 18, h, m, s, tzinfo=timezone.utc).timestamp()
        summer = lambda h, m, s=0: datetime(2026, 7, 15, h, m, s, tzinfo=timezone.utc).timestamp()
        cases = (
            (winter(4, 44, 59), sup.ACTION_HALT),  # 23:44:59 EST
            (winter(4, 45), sup.ACTION_RESTART),  # 23:45 EST
            (winter(5, 59, 59), sup.ACTION_RESTART),  # 00:59:59 EST
            (winter(6, 0), sup.ACTION_HALT),  # 01:00 EST
            (winter(19, 0), sup.ACTION_HALT),  # 14:00 EST
            (summer(3, 45), sup.ACTION_RESTART),  # 23:45 EDT
            (summer(4, 59, 59), sup.ACTION_RESTART),  # 00:59:59 EDT
            (summer(5, 19), sup.ACTION_HALT),  # 01:19 EDT, the EST time in summer
        )
        for rejected_at, expected in cases:
            with self.subTest(at=rejected_at):
                decision = self.decide(
                    new_log(rejected_at), now=rejected_at + 300, state=healthy_before(rejected_at),
                )
                self.assertEqual(decision.action, expected)

    # 4. A second rejection halts and never retries.
    def test_second_rejection_halts(self):
        for offset in (6, 20, 290):
            with self.subTest(offset=offset):
                lines = new_log() + [line(REJ + offset, "Unrecognized Username or Password")]
                self.assertEqual(self.decide(lines).action, sup.ACTION_HALT)
        # After the one restart, a rejected cold login in the new generation halts.
        self.cycle(observation(new_log(), REJ + 300), healthy_before())
        self.assertEqual(self.restarts, ["ib-gateway"])
        state = sup.load_supervisor_state(self.config.state_path)
        cold = REJ + 330
        rejected = self.cycle(observation(
            [line(cold + 20, "IBC: Unrecognized Username or Password")], REJ + 900,
            container_started_at=cold, container_generation="fixture:101",
        ), state)
        self.assertEqual(rejected.action, sup.ACTION_HALT)
        self.assertEqual(self.restarts, ["ib-gateway"])

    def test_needs_logged_in_before_in_same_generation_and_no_restart_yet(self):
        states = (
            sup.SupervisorState(),
            healthy_before(last_healthy_at=None),
            healthy_before(last_healthy_at=REJ - sup.RESET_PRIOR_HEALTHY_MAX_SEC - 1),
            healthy_before(last_healthy_at=REJ + 1),
            healthy_before(login_generation="fixture:099"),
            healthy_before(restarts_this_outage=1),
            healthy_before(operator_clear_required=True),
            healthy_before(reset_relogin_restart_pending=True),
        )
        for state in states:
            with self.subTest(state=state.to_dict()):
                self.assertEqual(self.decide(new_log(), state=state).action, sup.ACTION_HALT)
        self.assertEqual(
            self.decide(new_log(), operator_clear=True).action, sup.ACTION_HALT,
        )
        self.assertEqual(
            self.decide(new_log(), state=healthy_before(last_healthy_at=REJ - sup.RESET_PRIOR_HEALTHY_MAX_SEC)).action,
            sup.ACTION_RESTART,
        )

    def test_twofa_evidence_and_unhealthy_container_never_restart(self):
        lines = new_log() + [line(REJ - 30, "IBC: Second Factor Authentication")]
        self.assertEqual(self.decide(lines).action, sup.ACTION_HALT)
        self.assertNotEqual(self.decide(new_log(), container_healthy=False).action, sup.ACTION_RESTART)

    def test_completed_login_clears_and_prefix_disqualifies(self):
        text = "\n".join(new_log() + [line(REJ + 30, "IBC: Login has completed")])
        self.assertIsNone(sup.classify_prefixless_reset_rejection(text, None, REJ + 300))
        text = "\n".join([line(REJ - 600, "IBC: Re-login is required")] + new_log())
        self.assertIsNone(sup.classify_prefixless_reset_rejection(text, None, REJ + 300))
        self.assertEqual(self.decide([line(REJ - 600, "IBC: Re-login is required")] + new_log()).action, sup.ACTION_HALT)

    def test_missing_zone_data_fails_closed(self):
        with mock.patch("zoneinfo.ZoneInfo", side_effect=KeyError("America/New_York")):
            self.assertFalse(sup.in_nightly_reset_window(REJ))
            self.assertEqual(self.decide(new_log()).action, sup.ACTION_HALT)


if __name__ == "__main__":
    unittest.main()
