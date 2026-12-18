"""OPS-465 / OPS-915: IB Gateway 10.50.1k logs the nightly-reset rejection
without "Re-login is required". It earns the same ONE delayed cold restart only
inside the New York reset window, after a healthy cycle in the same generation,
and with no restart yet in this outage. Discovered by T77; no broker calls.
"""

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from test_ib_gateway_session_supervisor import cfg, obs, pusher, sup

# 2026-12-18 05:19:16Z = 00:19:16 New York (EST): the first live 10.50.1k reset.
REJ = datetime(2026, 12, 18, 5, 19, 16, tzinfo=timezone.utc).timestamp()
GEN = "fixture:100"
START = REJ - 20 * 3600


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
        login_generation=GEN, last_healthy_generation=GEN,
        last_healthy_at=rejected_at - 290,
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
    prefixless, prefixless_recovered_from = sup.classify_prefixless_reset_rejection(
        collected.text, values["container_started_at"], values["now"],
    )
    return obs(
        **values, login_state=login, manual_action=manual, twofa_evidence=twofa,
        auth_failure_class=collected.auth_failure_class,
        reset_relogin_rejected_at=reset, login_rejected_at=rejected,
        reset_relogin_recovered=recovered, prefixless_reset_rejected_at=prefixless,
        prefixless_reset_recovered_from=prefixless_recovered_from,
    )


def classify(lines, now=REJ + 300):
    return sup.classify_prefixless_reset_rejection("\n".join(lines), START, now)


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
        self.assertEqual(classify(old_log()), (None, None))
        self.assertEqual(classify(new_log()), (REJ, None))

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
            healthy_before(last_healthy_generation=None),
            healthy_before(last_healthy_generation="fixture:099"),
            healthy_before(last_healthy_at=REJ + 1),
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
        self.assertEqual(classify(new_log() + [line(REJ + 30, "IBC: Login has completed")]), (None, REJ))
        self.assertEqual(classify([line(REJ - 600, "IBC: Re-login is required")] + new_log()), (None, None))
        self.assertEqual(classify([line(REJ - 900, "IBC: Login has completed")] + new_log()), (REJ, None))
        # A prefix and a completed login without any rejection is not a recovery.
        self.assertEqual(classify([line(REJ, "IBC: Re-login is required"), line(REJ + 20, "IBC: Login has completed")]), (None, None))
        self.assertEqual(self.decide([line(REJ - 600, "IBC: Re-login is required")] + new_log()).action, sup.ACTION_HALT)

    def test_missing_zone_data_fails_closed(self):
        with mock.patch("zoneinfo.ZoneInfo", side_effect=KeyError("America/New_York")):
            self.assertFalse(sup.in_nightly_reset_window(REJ))
            self.assertEqual(self.decide(new_log()).action, sup.ACTION_HALT)


    # Review round 1, H1: health of an earlier generation never authorizes a restart.
    def test_previous_generation_health_does_not_count(self):
        state = healthy_before(last_healthy_generation="fixture:099", login_generation=GEN)
        self.assertEqual(self.decide(new_log(), state=state).action, sup.ACTION_HALT)

    # H2 (rounds 1-2): an accepted rejection that leaves the lookback, or whose
    # generation cannot be read, or whose container is stopped, halts: the
    # persisted record never authorizes a restart by any branch.
    def accepted(self):
        self.cycle(observation(new_log(), REJ + 1), healthy_before())
        state = sup.load_supervisor_state(self.config.state_path)
        self.assertEqual((state.prefixless_reset_at, state.prefixless_reset_generation), (REJ, GEN))
        return state

    def test_aged_out_rejection_halts_and_never_restarts(self):
        state = self.accepted()
        for now in (REJ + 301, REJ + 601):
            self.cycle(observation(new_log(), now, container_healthy=False, api_listening=False), state)
            state = sup.load_supervisor_state(self.config.state_path)
        aged = self.cycle(observation([], REJ + 1201, container_healthy=False, api_listening=False), state)
        self.assertEqual(aged.action, sup.ACTION_HALT)
        self.assertIn("prefixless-reset-evidence-lost", aged.notes)
        later = self.cycle(observation([], REJ + 1500), sup.load_supervisor_state(self.config.state_path))
        self.assertNotEqual(later.action, sup.ACTION_RESTART)
        self.assertEqual(self.restarts, [])

    def test_unknown_generation_or_stopped_container_with_record_halts(self):
        state = self.accepted()
        for overrides in (
            dict(container_generation=None, api_listening=False),
            dict(container_running=False, container_healthy=False, api_listening=False),
            dict(container_generation="fixture:101", api_listening=False),
        ):
            with self.subTest(**{k: str(v) for k, v in overrides.items()}):
                decision = sup.decide(observation(new_log(), REJ + 301, **overrides), state, self.config)
                self.assertEqual(decision.action, sup.ACTION_HALT)

    # Round 2, H1: a second rejection (here with the old prefix) while one is
    # outstanding halts instead of starting a new reset path.
    def test_second_prefixed_rejection_while_outstanding_halts(self):
        state = self.accepted()
        later = REJ + 1300
        lines = [line(later - 60, "IBC: Re-login is required"), line(later, "IBC: Unrecognized Username or Password")]
        decision = sup.decide(observation(lines, later + 300), state, self.config)
        self.assertEqual(decision.action, sup.ACTION_HALT)

    # Round 2, M (corrupt record): inconsistent persisted evidence halts as corrupt.
    def test_corrupt_or_inconsistent_record_is_corrupt_state(self):
        base = healthy_before().to_dict()
        for record, generation in (("x", GEN), (REJ, None), (None, GEN), (REJ - 12 * 3600, GEN), (float("nan"), GEN)):
            with self.subTest(record=record, generation=generation):
                raw = dict(base, prefixless_reset_at=record, prefixless_reset_generation=generation)
                self.assertTrue(sup.SupervisorState.from_dict(raw).corrupt)
        self.assertTrue(sup.SupervisorState.from_dict(dict(base, last_healthy_generation=7)).corrupt)
        self.assertFalse(sup.SupervisorState.from_dict(dict(base, prefixless_reset_at=REJ, prefixless_reset_generation=GEN)).corrupt)

    # M1: a completed login during the delay is recovery, never a restart.
    def test_login_during_delay_waits_for_ready_instead_of_restarting(self):
        self.cycle(observation(new_log(), REJ + 1), healthy_before())
        state = sup.load_supervisor_state(self.config.state_path)
        lines = new_log() + [line(REJ + 295, "IBC: Login has completed")]
        decision = self.cycle(observation(
            lines, REJ + 301, pusher=pusher(gateway=False, observed_at=REJ + 200),
        ), state)
        self.assertNotEqual(decision.action, sup.ACTION_RESTART)
        self.assertIn("prefixless-reset-recovered", decision.notes)
        self.assertEqual(self.restarts, [])

    def test_recovered_then_aged_out_halts_instead_of_restarting(self):
        state = self.accepted()
        lines = new_log() + [line(REJ + 100, "IBC: Login has completed")]
        self.cycle(observation(lines, REJ + 301, pusher=pusher(gateway=False, observed_at=REJ + 200)), state)
        state = sup.load_supervisor_state(self.config.state_path)
        aged = self.cycle(observation([], REJ + 1500, api_listening=False), state)
        self.assertNotEqual(aged.action, sup.ACTION_RESTART)
        self.assertEqual(self.restarts, [])

    # M2: the healthy cycle must have been logged in, and recent.
    def test_prefix_before_lookback_cannot_be_hidden_by_a_stale_healthy_cycle(self):
        stale = healthy_before(last_healthy_at=REJ - 720)
        self.assertEqual(self.decide(new_log(), state=stale).action, sup.ACTION_HALT)
        logged_out = healthy_before(last_healthy_generation=None, login_state=sup.LOGIN_LOGGED_OUT)
        for phase in (sup.PHASE_UPSTREAM_UNAVAILABLE, sup.PHASE_UNKNOWN, sup.PHASE_AUTHENTICATING):
            self.assertEqual(self.decide(new_log(), state=healthy_before(phase=phase)).action, sup.ACTION_HALT)
        self.assertEqual(self.decide(new_log(), state=logged_out).action, sup.ACTION_HALT)

    # M3: a halt starts the outage clock so the page is not postponed.
    def test_halt_starts_outage_clock(self):
        lines = new_log() + [line(REJ + 20, "Unrecognized Username or Password")]
        decision = self.decide(lines, now=REJ + 60)
        self.assertEqual(decision.action, sup.ACTION_HALT)
        self.assertEqual(decision.persist.unhealthy_since, REJ + 60)

    # M4: a failed operator-authentication probe never permits a restart.
    def test_failed_auth_probe_never_restarts(self):
        self.assertEqual(self.decide(new_log(), auth_probe_ok=False).action, sup.ACTION_HALT)
        self.cycle(observation(new_log(), REJ + 1), healthy_before())
        state = sup.load_supervisor_state(self.config.state_path)
        decision = self.cycle(observation(new_log(), REJ + 300, auth_probe_ok=False), state)
        self.assertNotEqual(decision.action, sup.ACTION_RESTART)
        self.assertEqual(self.restarts, [])

    def test_state_round_trip_keeps_new_fields(self):
        state = healthy_before(prefixless_reset_at=REJ, prefixless_reset_generation=GEN)
        again = sup.SupervisorState.from_dict(state.to_dict())
        self.assertEqual(again.last_healthy_generation, GEN)
        self.assertEqual((again.prefixless_reset_at, again.prefixless_reset_generation), (REJ, GEN))
        legacy = state.to_dict()
        for key in ("last_healthy_generation", "prefixless_reset_at", "prefixless_reset_generation"):
            legacy.pop(key)
        self.assertIsNone(sup.SupervisorState.from_dict(legacy).last_healthy_generation)
        self.assertEqual(self.decide(new_log(), state=sup.SupervisorState.from_dict(legacy)).action, sup.ACTION_HALT)


    # Round 3, H1: a second rejection after a completed login without API-ready
    # disqualifies the path (main halts too).
    def test_second_rejection_after_unverified_login_halts(self):
        lines = new_log() + [
            line(REJ + 20, "IBC: Login has completed"),
            line(REJ + 50, "IBC: Unrecognized Username or Password"),
        ]
        self.assertEqual(classify(lines, REJ + 60), (None, None))
        decision = self.cycle(observation(lines, REJ + 60, api_listening=False), healthy_before())
        self.assertEqual(decision.action, sup.ACTION_HALT)
        self.assertEqual(self.restarts, [])

    # Round 3, M2: an unknown probe while a rejection is recorded halts.
    def test_unknown_probe_with_record_halts(self):
        state = self.accepted()
        unknown = self.cycle(observation(new_log(), REJ + 301, probe_unknown=True, probe_reason="listen table timeout"), state)
        self.assertEqual(unknown.action, sup.ACTION_HALT)
        again = self.cycle(observation(new_log(), REJ + 601), sup.load_supervisor_state(self.config.state_path))
        self.assertNotEqual(again.action, sup.ACTION_RESTART)
        self.assertEqual(self.restarts, [])

    # Round 3, M3: outside the reset window a completed login changes nothing
    # versus main (no recovered wait, no record).
    def test_recovered_branch_only_inside_the_window(self):
        day = datetime(2026, 12, 18, 19, 0, tzinfo=timezone.utc).timestamp()  # 14:00 New York
        lines = new_log(day) + [line(day + 20, "IBC: Login has completed")]
        decision = sup.decide(observation(lines, day + 60, api_listening=False), healthy_before(day), self.config)
        self.assertNotIn("prefixless-reset-recovered", decision.notes)
        self.assertIsNone(decision.persist.prefixless_reset_at)


    def main_view(self, current):
        return sup.decide(current.__class__(**{
            **current.__dict__, "prefixless_reset_rejected_at": None, "prefixless_reset_recovered_from": None,
        }), healthy_before(), self.config).action

    # Round 4: without an accepted rejection (no record) a completed login
    # before the first poll behaves exactly like main.
    def test_login_before_first_poll_without_record_matches_main(self):
        lines = new_log() + [line(REJ + 20, "IBC: Login has completed")]
        current = observation(lines, REJ + 60, pusher=pusher(gateway=False, observed_at=REJ + 40))
        decision = sup.decide(current, healthy_before(), self.config)
        self.assertEqual(decision.action, self.main_view(current))
        self.assertIsNone(decision.persist.prefixless_reset_at)

    # Round 4, M1: after verified recovery the record is gone; a new outage
    # with the old events still visible takes the ordinary path, like main.
    def test_new_outage_after_verified_recovery_is_ordinary(self):
        state = self.accepted()
        lines = new_log() + [line(REJ + 100, "IBC: Login has completed")]
        healthy = self.cycle(observation(lines, REJ + 301, pusher=pusher(gateway=True, observed_at=REJ + 290)), state)
        self.assertEqual(healthy.phase, sup.PHASE_API_READY)
        state = sup.load_supervisor_state(self.config.state_path)
        self.assertIsNone(state.prefixless_reset_at)
        current = observation(lines, REJ + 601, pusher=pusher(gateway=False, observed_at=REJ + 590))
        decision = sup.decide(current, state, self.config)
        self.assertNotIn("prefixless-reset-recovered", decision.notes)
        self.assertNotIn("prefixless-reset-evidence-lost", decision.notes)
        self.assertIsNone(decision.persist.prefixless_reset_at)

    # Round 4, M2: a failed pusher probe never permits the prefixless restart.
    def test_failed_pusher_probe_never_restarts(self):
        self.assertEqual(self.decide(new_log(), pusher_probe_ok=False).action, sup.ACTION_HALT)
        state = self.accepted()
        decision = self.cycle(observation(new_log(), REJ + 301, pusher_probe_ok=False), state)
        self.assertNotEqual(decision.action, sup.ACTION_RESTART)
        self.assertEqual(self.restarts, [])

    # Rounds 5-6: right before a reset restart, under the lock, the supervisor
    # takes a fresh observation and must decide the very same restart again;
    # otherwise it halts without consuming the budget.
    def cycle_with_reobserve(self, current, state, fresh, final=None):
        calls = []

        def reobserve(config):
            calls.append(config.container_name)
            if isinstance(fresh, Exception):
                raise fresh
            return fresh

        with mock.patch("builtins.print"):
            decision = sup.run_cycle(
                current, self.config, state, restarter=self.restart,
                locker=lambda: True, unlocker=lambda _held: None, reobserve=reobserve,
                final=final,
            )[0]
        return decision, calls

    def assert_halted_without_budget(self, decision):
        self.assertEqual(decision.action, sup.ACTION_HALT)
        self.assertIn(sup.NOTE_CONFIRM_CHANGED, decision.notes)
        self.assertEqual(self.restarts, [])
        saved = sup.load_supervisor_state(self.config.state_path)
        self.assertEqual(saved.restarts_this_outage, 0)
        self.assertTrue(saved.operator_clear_required)

    def test_same_fresh_observation_restarts_once(self):
        state = self.accepted()
        current = observation(new_log(), REJ + 300)
        decision, calls = self.cycle_with_reobserve(current, state, observation(new_log(), REJ + 302))
        self.assertEqual(calls, ["ib-gateway"])
        self.assertEqual(decision.action, sup.ACTION_RESTART)
        self.assertEqual(self.restarts, ["ib-gateway"])

    def test_changed_fresh_observation_halts_without_budget(self):
        fresh_cases = {
            "new generation": observation([], REJ + 302, container_generation="fixture:101", container_started_at=REJ + 290),
            "late login": observation(new_log() + [line(REJ + 301, "IBC: Login has completed")], REJ + 302),
            "late rejection": observation(new_log() + [line(REJ + 301, "IBC: Unrecognized Username or Password")], REJ + 302),
            "late marker": replace(observation(new_log(), REJ + 302), manual_action=sup.MANUAL_FULLAUTH),
            "marker probe failed": observation(new_log(), REJ + 302, auth_probe_ok=False),
            "observation failed": RuntimeError("probe"),
        }
        for name, fresh in fresh_cases.items():
            with self.subTest(name=name):
                directory = tempfile.TemporaryDirectory()
                self.addCleanup(directory.cleanup)
                self.config = cfg(Path(directory.name))
                self.restarts = []
                state = self.accepted()
                decision, _calls = self.cycle_with_reobserve(observation(new_log(), REJ + 300), state, fresh)
                self.assert_halted_without_budget(decision)

    def test_old_prefixed_path_is_confirmed_too(self):
        decision, calls = self.cycle_with_reobserve(
            observation(old_log(), REJ + 300), healthy_before(),
            observation(old_log() + [line(REJ + 301, "IBC: Login has completed")], REJ + 302),
        )
        self.assertEqual(len(calls), 1)
        self.assert_halted_without_budget(decision)

    def test_main_wires_the_fresh_observation(self):
        import inspect
        source = inspect.getsource(sup.main)
        self.assertIn("reobserve=observe_runtime", source)
        self.assertIn("final=final_evidence_changed", source)

    # Round 7, H1: an auth line logged while the locked probes ran halts.
    def test_auth_line_during_locked_probes_halts(self):
        state = self.accepted()
        fresh = replace(observation(new_log(), REJ + 302), auth_events_after_stamp=True)
        decision, _calls = self.cycle_with_reobserve(observation(new_log(), REJ + 300), state, fresh)
        self.assert_halted_without_budget(decision)

    # Rounds 7-8: markers, gateway log and identity are read last; any change halts.
    def test_final_checks_gate_the_restart(self):
        for name, answer, expect_restart in (
            ("unchanged", False, True),
            ("changed", True, False),
            ("raises", RuntimeError("ps"), False),
        ):
            with self.subTest(name=name):
                directory = tempfile.TemporaryDirectory()
                self.addCleanup(directory.cleanup)
                self.config = cfg(Path(directory.name))
                self.restarts = []
                state = self.accepted()

                def final(_config, _fresh, answer=answer):
                    if isinstance(answer, Exception):
                        raise answer
                    return answer

                decision, _calls = self.cycle_with_reobserve(
                    observation(new_log(), REJ + 300), state, observation(new_log(), REJ + 302), final,
                )
                if expect_restart:
                    self.assertEqual(decision.action, sup.ACTION_RESTART)
                else:
                    self.assert_halted_without_budget(decision)

    def test_final_evidence_changed_reads_markers_log_and_identity(self):
        fresh = observation(new_log(), REJ + 302)
        ok_logs = sup.LogCollectResult(kind="ok", text="\n".join(new_log()))
        cases = (
            ("all unchanged", ([], True), ok_logs, (GEN, True), False),
            ("marker probe failed", ([], False), ok_logs, (GEN, True), True),
            ("marker found", (["fullauthrequired"], True), ok_logs, (GEN, True), True),
            ("2fa marker", (["twofa.flag"], True), ok_logs, (GEN, True), True),
            ("late log line", ([], True), sup.LogCollectResult(kind="ok", text=line(REJ + 302.4, "IBC: Login has completed")), (GEN, True), True),
            ("log unreadable", ([], True), sup.LogCollectResult(kind="timeout"), (GEN, True), True),
            ("new generation", ([], True), ok_logs, ("fixture:101", True), True),
            ("unhealthy", ([], True), ok_logs, (GEN, False), True),
        )
        for name, markers, logs, ident, expected in cases:
            with self.subTest(name=name):
                with mock.patch.object(sup, "probe_markers", return_value=markers), \
                        mock.patch.object(sup, "observe_login_logs", return_value=logs), \
                        mock.patch.object(sup, "probe_identity", return_value=ident):
                    self.assertEqual(sup.final_evidence_changed(self.config, fresh), expected)

    def test_probe_identity_reads_ps_and_proc1(self):
        from test_ib_gateway_session_supervisor import fake_proc1_stat
        results = {
            "ps": sup.DockerResult(kind="ok", stdout="abc123\tUp 20 hours (healthy)\n"),
            "exec": sup.DockerResult(kind="ok", stdout=fake_proc1_stat(424242)),
        }
        with mock.patch.object(sup, "docker_command", side_effect=lambda _c, argv: results[argv[0]]):
            self.assertEqual(sup.probe_identity(self.config), (sup.format_container_generation("abc123", 424242), True))
        results["ps"] = sup.DockerResult(kind="timeout")
        with mock.patch.object(sup, "docker_command", side_effect=lambda _c, argv: results[argv[0]]):
            self.assertEqual(sup.probe_identity(self.config), (None, None))

    # Round 7, M: disqualifying wording is checked independently of the login
    # and rejection patterns.
    def test_overlapping_patterns_still_disqualify(self):
        conflict = [line(REJ - 20, "IBC: TWS is already logged in from another computer")] + new_log()
        self.assertEqual(classify(conflict), (None, None))
        combined = [line(REJ, "IBC: Unrecognized Username or Password - session conflict")]
        self.assertEqual(classify(combined), (None, None))
        self.assertEqual(classify(new_log()), (REJ, None))

    # Round 6, M: another credential-failure wording is a second failure.
    # Round 8: the shared login pattern is main's (the old path is unchanged);
    # the prefixless proof does not depend on login wording at all.
    def test_login_pattern_is_mains_and_proof_is_the_healthy_branch(self):
        self.assertEqual(
            sup.LOGGED_IN_RE.pattern,
            r"Login has completed|Login completed|Logged in successfully|IBC:\s*TWS.*logged in",
        )
        decision = sup.decide(
            observation([], REJ - 290, pusher=pusher(gateway=True, observed_at=REJ - 300)),
            sup.SupervisorState(login_generation=GEN), self.config,
        )
        self.assertEqual(decision.phase, sup.PHASE_API_READY)
        self.assertEqual(decision.persist.last_healthy_generation, GEN)

    # Round 8, M: a line that reads as more than one of login, prefix and
    # rejection is ambiguous and disqualifies.
    def test_ambiguous_lines_disqualify(self):
        lines = [line(REJ - 170, "IBC: Login has completed - Re-login is required")] + new_log()
        self.assertEqual(classify(lines), (None, None))
        lines = new_log() + [line(REJ + 30, "IBC: Login has completed - Unrecognized Username or Password")]
        self.assertEqual(classify(lines), (None, None))

    # Round 6, M: another credential-failure wording is a second failure.
    def test_other_credential_failure_wording_disqualifies(self):
        lines = new_log() + [
            line(REJ + 60, "IBC: Attempt 2 Authenticating"),
            line(REJ + 90, "IBC: invalid username or password"),
        ]
        self.assertEqual(classify(lines), (None, None))
        self.assertEqual(self.decide(lines, now=REJ + 310).action, sup.ACTION_HALT)
        upstream = new_log() + [line(REJ + 2, "IBC: connectivity between IB and TWS has been lost (1100)")]
        self.assertEqual(classify(upstream), (REJ, None))


    # Round 9, H1: an authentication attempt between two rejections makes the
    # second one a separate failure, even within five seconds.
    def test_attempt_between_rejections_disqualifies(self):
        lines = [
            line(REJ, "IBC: Unrecognized Username or Password"),
            line(REJ + 1, "IBC: Attempt 2 Authenticating"),
            line(REJ + 4, "IBC: Unrecognized Username or Password"),
        ]
        self.assertEqual(classify(lines), (None, None))
        self.assertEqual(self.decide(lines).action, sup.ACTION_HALT)

    # Round 9, M: the final log read must show the same rejection again.
    def test_final_log_must_confirm_the_rejection(self):
        fresh = observation(new_log(), REJ + 302)
        with mock.patch.object(sup, "probe_markers", return_value=([], True)), \
                mock.patch.object(sup, "observe_login_logs", return_value=sup.LogCollectResult(kind="ok", text="")), \
                mock.patch.object(sup, "probe_identity", return_value=(GEN, True)):
            self.assertTrue(sup.final_evidence_changed(self.config, fresh))


    # Round 10, H: an attempt and a rejection on one line are ambiguous.
    def test_combined_attempt_and_rejection_lines_disqualify(self):
        lines = [
            line(REJ, "IBC: Attempt 1 Authenticating - Unrecognized Username or Password"),
            line(REJ + 4, "IBC: Attempt 2 Authenticating - Unrecognized Username or Password"),
        ]
        self.assertEqual(classify(lines), (None, None))
        self.assertEqual(self.decide(lines).action, sup.ACTION_HALT)
        self.assertEqual(classify(lines[:1]), (None, None))


if __name__ == "__main__":
    unittest.main()
