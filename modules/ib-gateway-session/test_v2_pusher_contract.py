"""HOSTD-77: actual v2 publisher lines satisfy the HOSTD-58 parser contract."""

import dataclasses
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "modules" / "shared" / "fleet-alerts"))
SPEC = importlib.util.spec_from_file_location(
    "ib_gateway_session_v2_contract", Path(__file__).with_name("supervisor.py")
)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("unable to load ib-gateway session supervisor")
sup = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = sup
SPEC.loader.exec_module(sup)


class V2PusherContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        emitted = subprocess.run(
            ["node", "--input-type=module", "-e", """
import { createV2Publisher } from './v2-publisher.mjs';
import { buildCandidate } from './v2-stage-worker.mjs';
const at = '2026-10-22T04:24:00.000Z';
for (const gateway of [
  { apiSessionReady: true, checkedAt: at },
  { apiSessionReady: false, checkedAt: at, reason: 'clock_regressed' },
  undefined,
  { apiSessionReady: true, checkedAt: '2026-10-22T04:23:00.001Z' },
  { apiSessionReady: true, checkedAt: '2026-10-22T04:23:00.000Z' },
]) {
  const snapshot = buildCandidate(7, at, { apiReplyCheckedAt: at });
  snapshot.safety.gateway = gateway;
  const bytes = Buffer.from(JSON.stringify(snapshot));
  const publisher = createV2Publisher({
    reader: { contracts: async () => {}, readCommittedPair: () => ({ bytes, seq: 7, generatedAt: at }) },
    stateStore: { load: () => ({ lastPosted: null, pending: null, outcomes: [] }), save() {} },
    send: async () => ({ ok: true, status: 200, text: async () => JSON.stringify({ receivedAt: at }) }),
    now: () => at,
  });
  await publisher.push({ url: 'http://fixture.invalid/joe/inbox', token: 'synthetic-contract-token' });
}
"""],
            cwd=REPO / "hosts" / "hsb0" / "docker" / "joe-board-pusher",
            check=True, capture_output=True, text=True, timeout=30,
        )
        cls.lines = emitted.stdout.splitlines()

    def test_timestamped_v2_post_carries_gateway_and_rejects_history(self):
        self.assertEqual(len(self.lines), 5)
        timestamp = "2026-10-22T04:24:01.123456Z"
        for line, gateway, last_error in zip(
            self.lines[:2], (True, False), (None, "clock_regressed")
        ):
            with self.subTest(gateway=gateway, last_error=last_error):
                event = json.loads(line)
                self.assertEqual(event["event"], "v2_post")
                self.assertEqual(set(event), {
                    "event", "status", "seq", "generatedAt", "receivedAt",
                    "recordedAt", "bodySha256", "outcome", "gateway",
                } | ({"lastError"} if last_error else set()))
                (view,), _posted_at = sup.parse_pusher_log(timestamp + " " + line)
                self.assertIs(view.gateway, gateway)
                self.assertEqual(view.generated_at_raw, event["generatedAt"])
                self.assertEqual(view.generated_at, sup.parse_iso_seconds(event["generatedAt"]))
                self.assertEqual(view.observed_at_raw, timestamp)
                self.assertEqual(view.observed_at, sup.parse_iso_seconds(timestamp))
                for marker in sup.HISTORY_MARKERS:
                    history = {**event, marker: {}}
                    self.assertEqual(sup.parse_pusher_log(timestamp + " " + json.dumps(history)), ([], None))
        skipped = {"event": "v2_post_skipped", "reason": "committed_pair_or_post_state_unavailable"}
        self.assertEqual(sup.parse_pusher_log(timestamp + " " + json.dumps(skipped)), ([], None))

    def test_gateway_true_means_a_broker_answer_less_than_60_s_before(self):
        """OPS-1127: so a post proves a re-login only with a generatedAt 60 s or more after it."""
        self.assertEqual(sup.BROKER_REPLY_MAX_AGE_SEC, 60)
        self.assertEqual([json.loads(line)["gateway"] for line in self.lines[3:]], [True, False])

    def test_timestamped_v2_post_without_gateway_is_an_outage_without_action(self):
        self.assertEqual(len(self.lines), 5)
        line = self.lines[2]
        event = json.loads(line)
        self.assertEqual(event["event"], "v2_post")
        self.assertEqual(set(event), {
            "event", "status", "seq", "generatedAt", "receivedAt",
            "recordedAt", "bodySha256", "outcome",
        })
        timestamp = "2026-10-22T04:24:01.123456Z"
        views, posted_at = sup.parse_pusher_log(timestamp + " " + line)
        now = sup.parse_iso_seconds(timestamp)
        self.assertEqual((views, posted_at), ([], now))
        self.assertIsNotNone(now)
        observation = sup.Observation(
            now=now,
            container_running=True,
            container_started_at=now - 3 * 3600,
            relay_open=True,
            api_listening=True,
            pusher=None,
            clock_ok=True,
            logs_until=now,
        )
        cfg = sup.Config()
        self.assertGreater(now - observation.container_started_at, cfg.startup_grace_sec)
        self.assertTrue(sup.schedule_at(now, True).open is False)
        # 2026-10-22 06:24 Vienna is planned off time; look at the same line during the day.
        day = now + 6 * 3600
        observation = dataclasses.replace(
            observation, now=day, container_started_at=day - 3 * 3600,
        )
        decision = sup.decide(observation, sup.SupervisorState(auto_day="2026-10-22"), cfg)
        self.assertEqual((decision.phase, decision.action), (sup.PHASE_OUTAGE, sup.ACTION_NONE))
        self.assertIn("without a recent pusher publish", decision.reason)


if __name__ == "__main__":
    unittest.main()
