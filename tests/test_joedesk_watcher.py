"""Offline polls through urllib's real request, redirect and HTTP error handlers."""

from contextlib import redirect_stdout
from email.message import Message
from email.utils import formatdate
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from urllib.response import addinfourl

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "joedesk_watcher", ROOT / "modules/joedesk-watcher/bin/joedesk_watcher.py"
)
watcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watcher)

API = "https://api.github.com/repos/markus-barta"
PULLS = API + "/joedesk/pulls?state=open&per_page=50"
RUN_QUERY = "/actions/runs?per_page=30&created=%3E%3D1970-01-02T00:00:00Z"
RUNS = API + "/joedesk" + RUN_QUERY
NIX_PULLS = API + "/nixcfg/pulls?state=open&per_page=50"
NIX_RUNS = API + "/nixcfg" + RUN_QUERY
MAILBOX = "http://100.64.0.6:8471/v1/messages"
RECEIPT = {"id": "1234567890123-" + "a" * 32}
NEXT = {"Link": '<https://example.org/untrusted>; rel="next"'}
A, B, C = ("a" * 40, "b" * 40, "c" * 40)


def pr(number=1, sha=A, title="Update", ref="feature"):
    return {"number": number, "head": {"sha": sha, "ref": ref}, "title": title, "draft": False}


def run(number=10, sha=A, branch="feature"):
    return {"id": number, "head_sha": sha, "head_branch": branch,
            "status": "completed", "conclusion": "success", "run_attempt": 1}


class Watcher(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.directory / "state.json"
        self.now = 172800
        self.enterContext(patch.object(watcher.time, "time", side_effect=lambda: self.now))
        self.enterContext(patch.dict(os.environ, {
            "JD_WATCHER_MAILBOX_URL": MAILBOX, "JD_WATCHER_MIN_INTERVAL_SEC": "1",
        }, clear=True))
        self.pages = {
            PULLS: [], RUNS: {"workflow_runs": []},
            NIX_PULLS: [], NIX_RUNS: {"workflow_runs": []},
        }
        self.responses = {}
        self.gets = []
        self.posts = []
        self.keys = []
        self.receipt = RECEIPT
        self.enterContext(patch.object(urllib.request.AbstractHTTPHandler, "do_open", self.transport))

    def transport(self, connection, request, **kwargs):
        self.assertGreater(request.timeout, 0)
        self.assertLessEqual(request.timeout, 20)
        self.assertFalse(request.has_proxy())
        self.assertFalse(request.has_header("Authorization"))
        url = request.full_url
        if request.get_method() == "GET":
            self.assertIn(url, self.pages)
            self.gets.append(request)
            default = (200, {"ETag": f'W/"page-{list(self.pages).index(url)}"'})
            content = self.pages[url]
        else:
            self.assertEqual((request.get_method(), url), ("POST", MAILBOX))
            self.assertEqual(request.get_header("Content-type"), "application/json")
            key = request.get_header("Idempotency-key")
            self.assertRegex(key, r"^[a-f0-9]{64}$")
            self.assertEqual(self.state()["pending_delivery"]["key"], key)
            self.keys.append(key)
            self.posts.append(json.loads(request.data))
            default = (201, {})
            content = self.receipt
        result = self.responses.get(url, default)
        if isinstance(result, Exception):
            raise result
        code, headers = result
        message = Message()
        for key, value in headers.items():
            message[key] = value
        data = content if isinstance(content, bytes) else json.dumps(content).encode()
        response = addinfourl(io.BytesIO(data), message, url, code)
        response.msg = "test"
        return response

    def tick(self, expected, exit_code=0):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(watcher.main(state_file=self.path), exit_code)
        self.now += 1
        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 1, lines)
        event = json.loads(lines[0])
        self.assertEqual(event["status"], expected, event)
        return event

    def state(self):
        return json.loads(self.path.read_bytes())

    def cached(self):
        self.responses = {url: (304, {}) for url in self.pages}

    def test_anonymous_gets_and_304_reuse_normalized_snapshots(self):
        self.pages[PULLS] = [dict(pr(), body="not cached")]
        self.tick("changed")
        saved = self.state()
        self.assertNotIn("not cached", self.path.read_text())
        self.assertCountEqual([req.full_url for req in self.gets], self.pages)
        for req in self.gets:
            self.assertEqual(req.get_header("User-agent"), "nixcfg-joedesk-watcher/1")
            self.assertEqual(req.get_header("Accept"), "application/vnd.github+json")
            self.assertEqual(req.get_header("X-github-api-version"), "2022-11-28")
            self.assertFalse(req.has_header("If-none-match"))
        self.gets.clear()
        self.cached()
        self.pages[PULLS] = b"no response body expected"
        self.tick("unchanged")
        self.assertEqual(len(self.gets), 4)
        for req in self.gets:
            index = list(self.pages).index(req.full_url)
            self.assertEqual(req.get_header("If-none-match"), f'W/"page-{index}"')
        self.assertEqual(self.state(), saved)
        self.assertEqual(len(self.posts), 1)

    def test_empty_baseline_then_one_post_per_change(self):
        self.pages[RUNS]["workflow_runs"] = [run(11, C, "main")]
        self.tick("baseline")
        self.assertTrue(self.state()["observed_digest"])
        self.assertFalse(self.state()["delivered"])
        self.assertEqual(self.posts, [])
        self.pages[PULLS] = [pr(), pr(2, B)]
        self.tick("changed")
        self.pages[PULLS].reverse()
        self.tick("unchanged")
        self.assertEqual(len(self.posts), 1)
        self.pages[PULLS][0]["head"]["sha"] = C
        self.tick("changed")
        self.tick("unchanged")
        self.assertEqual(len(self.posts), 2)
        self.pages[RUNS]["workflow_runs"][0]["conclusion"] = "failure"
        self.tick("changed")
        self.tick("unchanged")
        self.assertEqual(len(self.posts), 3)
        self.assertIn("failure", self.posts[-1]["body"])
        self.pages[PULLS].clear()
        self.tick("changed")
        self.assertEqual(len(self.posts), 4)

    def test_initial_active_nixcfg_and_cached_run_filtering(self):
        self.pages[NIX_PULLS] = [pr(1, A, "JOED-149"), pr(2, B, ref="pin/JoeDesk"), pr(3, C)]
        self.pages[NIX_RUNS]["workflow_runs"] = [run(10, A), run(11, C)]
        self.pages[RUNS]["workflow_runs"] = [run(12, A)]
        self.tick("changed")
        message = self.posts[0]
        self.assertEqual(message, {"to": "amy", "ticket": "JOED-149", "body": message["body"]})
        for item in ["#1", "#2", "CI 10"]:
            self.assertIn(item, message["body"])
        for item in ["#3", "CI 11", "CI 12"]:
            self.assertNotIn(item, message["body"])
        self.pages[NIX_PULLS][2]["draft"] = True
        self.pages[NIX_RUNS]["workflow_runs"][1]["conclusion"] = "failure"
        self.pages[RUNS]["workflow_runs"] = []
        self.tick("unchanged")
        self.cached()
        del self.responses[NIX_PULLS]
        self.pages[NIX_PULLS][0]["head"]["sha"] = C
        self.tick("changed")
        self.assertIn("CI 11", self.posts[-1]["body"])
        self.assertIn("failure", self.posts[-1]["body"])
        self.assertEqual(len(self.posts), 2)

    def test_log_only_and_main_runs(self):
        del os.environ["JD_WATCHER_MAILBOX_URL"]
        self.tick("baseline")
        self.pages[RUNS]["workflow_runs"] = [run(10, A, "main")]
        event = self.tick("changed")
        self.assertIn("main", event["summary"])
        self.assertFalse(event["delivered"])
        self.tick("unchanged")
        self.assertEqual(self.posts, [])

    def test_log_only_then_enable_and_change_destination_on_304(self):
        self.pages[PULLS] = [pr()]
        del os.environ["JD_WATCHER_MAILBOX_URL"]
        self.assertIn("PR #1", self.tick("changed")["summary"])
        observed = self.state()["observed_digest"]
        self.assertEqual(self.state()["delivered"], {})
        self.cached()
        os.environ["JD_WATCHER_MAILBOX_URL"] = MAILBOX
        self.tick("changed")
        self.tick("unchanged")
        os.environ["JD_WATCHER_MAILBOX_TO"] = "ops"
        self.tick("changed")
        os.environ["JD_WATCHER_MAILBOX_TO"] = "amy"
        self.tick("unchanged")
        os.environ["JD_WATCHER_TICKET"] = "OPS-272"
        self.tick("changed")
        self.assertEqual([p["to"] for p in self.posts], ["amy", "ops", "amy"])
        self.assertEqual(len(set(self.keys)), 3)
        self.assertEqual(self.state()["observed_digest"], observed)
        self.assertTrue(all(d["digest"] == observed for d in self.state()["delivered"].values()))

    def test_legacy_log_digest_is_not_proof_of_delivery(self):
        self.pages[PULLS] = [pr()]
        self.path.write_text(json.dumps({"endpoints": {}, "last_notified_digest": "a" * 64}))
        self.tick("changed")
        self.assertNotIn("last_notified_digest", self.state())
        self.assertEqual(len(self.posts), 1)

    def test_delivery_logs_only_status_counts_and_digest(self):
        self.pages[PULLS] = [pr(12345, title="untrusted")]
        self.pages[RUNS]["workflow_runs"] = [dict(run(), conclusion="failure")]
        self.assertEqual(self.tick("changed"), {
            "status": "changed", "delivered": True, "pulls": 1, "runs": 1,
            "digest": self.state()["observed_digest"],
        })
        self.assertIn("#12345", self.posts[0]["body"])
        self.assertIn("failure", self.posts[0]["body"])
        self.assertNotIn("untrusted", self.posts[0]["body"])

    def test_only_created_with_valid_receipt_advances_delivery(self):
        self.pages[PULLS] = [pr()]
        for status, body in [
            (200, RECEIPT), (202, RECEIPT), (204, b""), (201, b""),
            (201, {}), (201, None), (201, {"id": 42}), (201, {"id": "bad"}),
            (201, b" " * 4097), (201, b"{"),
        ]:
            with self.subTest(status=status, body=str(body)[:30]):
                self.responses[MAILBOX] = (status, {})
                self.receipt = body
                self.tick("mailbox_failed")
                self.assertEqual(self.state()["delivered"], {})
                self.assertEqual(self.state()["pending_delivery"]["key"], self.keys[0])
        self.receipt = RECEIPT
        self.tick("changed")
        self.assertEqual(len(set(self.keys)), 1)
        self.assertNotIn("pending_delivery", self.state())

    def test_save_failure_before_post_blocks_it_and_after_post_replays_one_key(self):
        self.pages[PULLS] = [pr()]
        with patch.object(watcher, "save_state", side_effect=OSError("cannot persist pending")):
            self.tick("state_error", exit_code=1)
        self.assertFalse(self.posts)
        save = watcher.save_state

        def fail_final_save(path, state):
            if state["delivered"]:
                raise OSError("cannot persist receipt")
            save(path, state)

        with patch.object(watcher, "save_state", side_effect=fail_final_save):
            self.tick("state_error", exit_code=1)
        pending = self.state()["pending_delivery"]
        self.assertFalse(self.state()["delivered"])
        self.cached()
        self.tick("changed")
        self.tick("unchanged")
        self.assertEqual(self.keys, [pending["key"]] * 2)
        self.assertEqual(self.posts[0], self.posts[1])
        self.assertEqual(self.state()["observed_digest"], pending["digest"])
        self.assertNotIn("pending_delivery", self.state())

    def test_pending_replay_preserves_removed_pr_and_throttles_ambiguous_post(self):
        os.environ["JD_WATCHER_MIN_INTERVAL_SEC"] = "60"
        self.pages[PULLS] = [pr(123)]
        with patch.dict(os.environ, {"JD_WATCHER_MAILBOX_URL": ""}):
            self.tick("changed")
        self.pages[PULLS] = []
        self.responses[MAILBOX] = TimeoutError()
        attempted = self.now
        self.tick("mailbox_failed")
        self.assertIn("PR #123 no longer tracked", self.posts[0]["body"])
        self.cached()
        self.tick("coalesced")
        self.assertEqual(len(self.posts), 1)
        self.now = attempted + 60
        self.tick("changed")
        self.assertEqual(self.posts[0], self.posts[1])
        self.assertEqual(self.keys[0], self.keys[1])

    def test_return_to_previously_delivered_state_starts_a_new_delivery(self):
        for sha in (A, B, A):
            self.pages[PULLS] = [pr(1, sha)]
            self.tick("changed")
        self.assertEqual(self.posts[0], self.posts[2])
        self.assertEqual(len(set(self.keys)), 3)

    def test_coalesce_latest_complete_snapshot_and_cancel_reverted_change(self):
        os.environ["JD_WATCHER_MIN_INTERVAL_SEC"] = "60"
        start = self.now
        self.pages[PULLS] = [pr()]
        self.tick("changed")
        self.pages[PULLS] = [pr(1, B)]
        self.tick("coalesced")
        self.pages[PULLS] = [pr()]
        self.tick("unchanged")
        self.assertNotIn("pending_delivery", self.state())
        self.pages[PULLS] = [pr(1, B)]
        self.tick("coalesced")
        old = self.state()["pending_delivery"]
        self.pages[PULLS] = [pr(1, C)]
        self.tick("coalesced")
        latest = self.state()["pending_delivery"]
        self.assertNotEqual(latest["digest"], old["digest"])
        self.assertEqual(latest["digest"], self.state()["observed_digest"])
        self.cached()
        self.now = start + 59
        self.tick("coalesced")
        self.assertEqual(len(self.posts), 1)
        self.tick("changed")
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(self.keys[-1], latest["key"])
        self.assertIn(C[:12], self.posts[-1]["body"])
        self.assertNotIn(B[:12], self.posts[-1]["body"])
        self.assertNotIn("pending_delivery", self.state())
        self.tick("unchanged")

    def test_rerun_with_same_id_and_conclusion_and_invalid_attempts(self):
        self.pages[PULLS] = [pr()]
        job = run()
        self.pages[RUNS]["workflow_runs"] = [job]
        self.tick("changed")
        previous = self.state()["observed_digest"]
        job["run_attempt"] = 2
        self.tick("changed")
        self.assertNotEqual(self.state()["observed_digest"], previous)
        self.assertIn("CI 10 attempt 2", self.posts[-1]["body"])
        for value in (0, -1, True, 2**32, "2", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                watcher.normalize("joedesk/runs", {"workflow_runs": [dict(job, run_attempt=value)]})
        del job["run_attempt"]
        self.tick("fetch_failed")
        self.assertEqual(len(self.posts), 2)

    def test_digest_tracks_pr_metadata_and_ci_status_but_ignores_order(self):
        pull = pr()
        runs = [run(10), run(11)]
        self.pages[PULLS] = [pull]
        self.pages[RUNS]["workflow_runs"] = runs
        self.tick("changed")
        runs.reverse()
        pull["updated_at"] = "2026-12-01"
        self.tick("unchanged")
        pull["title"] = "Updated title"
        self.tick("changed")
        pull["draft"] = True
        self.tick("changed")
        runs[0].update(status="queued", conclusion=None)
        self.tick("changed")
        runs[0]["status"] = "in_progress"
        self.tick("changed")
        self.assertIn("in_progress", self.posts[-1]["body"])
        self.assertEqual(len(self.posts), 5)

    def test_incomplete_first_poll_cannot_establish_a_baseline(self):
        self.pages[PULLS] = [pr()]
        self.responses[RUNS] = (304, {})
        self.tick("fetch_failed")
        self.assertNotIn("joedesk/runs", self.state()["endpoints"])
        self.assertIsNone(self.state()["observed_digest"])
        self.assertEqual(self.posts, [])
        self.now = self.state()["retry_at"]
        self.responses = {PULLS: (304, {})}
        self.pages[RUNS] = {"workflow_runs": {}}
        self.tick("fetch_failed")
        self.assertIsNone(self.state()["observed_digest"])
        self.assertEqual(self.posts, [])
        self.now = self.state()["retry_at"]
        self.pages[RUNS] = {"workflow_runs": [run()]}
        self.tick("changed")
        self.assertEqual(len(self.posts), 1)

    def test_paginated_pr_and_ci_do_not_wake_on_unrelated_run_churn(self):
        self.pages[NIX_PULLS] = [pr(i) for i in range(1, 51)]
        self.responses[NIX_PULLS] = (200, {**NEXT, "ETag": '"p1"'})
        self.pages[NIX_PULLS + "&page=2"] = [pr(51, B, "JOED-1")]
        self.pages[NIX_RUNS]["workflow_runs"] = [run(15, B)]
        self.tick("changed")
        self.assertIn("nixcfg PR #51", self.posts[0]["body"])
        self.assertIn("CI 15", self.posts[0]["body"])
        self.pages[NIX_RUNS] = {"workflow_runs": [run(i, A) for i in range(16, 46)], "total_count": 31}
        self.responses[NIX_RUNS] = (200, {**NEXT, "ETag": '"r1"'})
        self.pages[NIX_RUNS + "&page=2"] = {"workflow_runs": [run(15, B)], "total_count": 31}
        self.tick("unchanged")
        self.cached()
        self.gets.clear()
        self.tick("unchanged")
        self.assertCountEqual([req.full_url for req in self.gets], self.pages)
        self.assertTrue(all(req.has_header("If-none-match") for req in self.gets))
        del self.responses[NIX_RUNS + "&page=2"]
        self.pages[NIX_RUNS + "&page=2"]["workflow_runs"][0]["conclusion"] = "failure"
        self.tick("changed")
        self.assertIn("failure", self.posts[-1]["body"])
        self.assertEqual(len(self.posts), 2)

    def test_page_limit_duplicate_and_page_error_preserve_complete_digest(self):
        self.pages[PULLS] = [pr()]
        self.tick("changed")
        previous = self.state()
        for endpoint in (PULLS, RUNS):
            with self.subTest(endpoint=endpoint):
                self.gets.clear()
                for i in range(1, watcher.MAX_PAGES + 1):
                    page = endpoint + (f"&page={i}" if i > 1 else "")
                    self.responses[page] = (200, NEXT)
                    self.pages[page] = [pr(i, B)] if endpoint == PULLS else {"workflow_runs": [run(i, B)]}
                self.assertTrue(self.tick("incomplete")["incomplete"])
                self.assertEqual(sum(r.full_url.startswith(endpoint) for r in self.gets), watcher.MAX_PAGES)
                self.assertEqual(self.state()["observed_digest"], previous["observed_digest"])
                self.assertTrue(self.state()["incomplete"])
                self.responses.clear()
        self.responses[PULLS] = (200, NEXT)
        self.pages[PULLS + "&page=2"] = self.pages[PULLS]
        self.tick("incomplete")
        self.responses[PULLS + "&page=2"] = (502, {})
        self.tick("fetch_failed")
        self.assertEqual(self.state()["delivered"], previous["delivered"])
        self.assertEqual(len(self.posts), 1)
        self.responses.clear()
        self.now = self.state()["retry_at"]
        self.tick("changed")
        self.assertFalse(self.state()["incomplete"])

    def test_run_window_rolls_without_false_wake_or_reuse_of_stale_etag(self):
        self.pages[PULLS] = [pr()]
        self.pages[RUNS]["workflow_runs"] = [run()]
        self.tick("changed")
        self.now += 3600
        self.gets.clear()
        for endpoint in (RUNS, NIX_RUNS):
            self.pages[endpoint.replace("T00:", "T01:")] = {"workflow_runs": []}
        self.tick("unchanged")
        for request in self.gets:
            if "/runs?" in request.full_url:
                self.assertIn("T01:", request.full_url)
                self.assertFalse(request.has_header("If-none-match"))
        self.assertEqual(len(self.posts), 1)

    def test_post_failure_retries_identical_change_even_on_304(self):
        self.tick("baseline")
        previous = self.state()["observed_digest"]
        self.pages[PULLS] = [pr()]
        self.responses[MAILBOX] = (503, {})
        self.tick("mailbox_failed")
        self.assertNotEqual(self.state()["observed_digest"], previous)
        self.assertFalse(self.state()["delivered"])
        self.cached()
        self.tick("changed")
        self.assertTrue(self.state()["delivered"])
        self.assertNotIn("pending_delivery", self.state())
        self.assertEqual(self.keys[0], self.keys[1])
        self.assertEqual(self.posts, [self.posts[0]] * 2)
        self.tick("unchanged")
        self.assertEqual(len(self.posts), 2)

    def test_rate_limits_save_partial_cache_and_defer(self):
        self.tick("baseline")
        previous = self.state()
        self.pages[PULLS] = [pr()]
        self.responses[PULLS] = (200, {"ETag": '"new"'})
        for code, headers, now in [
            (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "173200"}, 172900),
            (429, {"Retry-After": "300"}, 173400),
        ]:
            with self.subTest(code=code):
                self.now = now
                self.gets.clear()
                self.responses[RUNS] = (code, headers)
                self.assertEqual(self.tick("rate_limited")["retry_at"], now + 300)
                self.tick("rate_limited")
                self.assertEqual(len(self.gets), 2)
                current = self.state()
                self.assertEqual(current["observed_digest"], previous["observed_digest"])
                self.assertEqual(current["endpoints"]["joedesk/pulls"]["pages"][0]["etag"], '"new"')
                self.assertEqual(current["endpoints"]["joedesk/runs"], previous["endpoints"]["joedesk/runs"])
                self.assertEqual(self.posts, [])
        self.now = self.state()["retry_at"]
        self.cached()
        self.tick("changed")
        self.assertEqual(len(self.posts), 1)

    def test_secondary_limit_and_exhausted_success_or_304_stop_immediately(self):
        self.tick("baseline")
        for status, headers in [
            (403, {}), (403, {"X-RateLimit-Remaining": "25"}),
            (200, {"X-RateLimit-Remaining": "0"}), (304, {"X-RateLimit-Remaining": "0"}),
        ]:
            with self.subTest(status=status):
                self.gets.clear()
                self.responses[PULLS] = (status, headers)
                event = self.tick("rate_limited")
                self.assertTrue(event["incomplete"])
                self.tick("rate_limited")
                self.assertEqual(len(self.gets), 1)
                self.now = event["retry_at"]

    def test_retry_after_seconds_or_http_date_and_horizon(self):
        for status, delay in [(403, 180), (429, 240), (503, 360)]:
            with self.subTest(status=status):
                self.gets.clear()
                until = self.now + delay
                retry = formatdate(until, usegmt=True) if status == 503 else str(delay)
                self.responses[PULLS] = (status, {"Retry-After": retry})
                event = self.tick("fetch_failed" if status == 503 else "rate_limited")
                self.assertEqual(event["retry_at"], until)
                self.now = until - 1
                self.tick("rate_limited")
                self.assertEqual(len(self.gets), 1)
        self.responses[PULLS] = (429, {"Retry-After": "9999999999"})
        until = self.now + 6 * 3600
        self.assertEqual(self.tick("rate_limited")["retry_at"], until)

    def test_exponential_backoff_persists_caps_and_resets_after_success(self):
        self.responses[PULLS] = (503, {})
        for delay in (60, 120, 240, 480, 960, 1920, 3600, 3600):
            until = self.now + delay
            self.assertEqual(self.tick("fetch_failed")["retry_at"], until)
            self.assertEqual(self.state()["backoff"], delay)
            self.now = until
        self.responses.clear()
        hour = (self.now - 172800) // 3600
        for endpoint in (RUNS, NIX_RUNS):
            self.pages[endpoint.replace("T00:", f"T{hour:02}:")] = {"workflow_runs": []}
        self.tick("baseline")
        self.assertNotIn("retry_at", self.state())
        self.assertNotIn("backoff", self.state())
        self.responses[PULLS] = (403, {})
        until = self.now + 60
        self.assertEqual(self.tick("rate_limited")["retry_at"], until)

    def test_corrupted_future_deadline_does_not_discard_cache_or_delivery(self):
        self.pages[PULLS] = [pr()]
        self.tick("changed")
        saved = self.state()
        self.cached()
        for deadline in (9999999999, self.now + 6 * 3600 + 100, -1, True, "bad"):
            with self.subTest(deadline=deadline):
                self.path.write_text(json.dumps(dict(saved, retry_at=deadline)))
                self.tick("unchanged")
                self.assertEqual(self.state(), saved)
        self.assertEqual(len(self.posts), 1)

    def test_transient_failures_and_bad_pages_preserve_previous_snapshot(self):
        self.pages[PULLS] = [pr()]
        self.tick("changed")
        saved = self.state()
        for result, content in [
            (urllib.error.URLError("offline"), []),
            (TimeoutError(), []),
            ((502, {}), []),
            ((200, {}), b"{"),
            ((200, {}), b"[]" + b" " * watcher.MAX_RESPONSE),
            ((200, {}), [{"number": 7}]),
        ]:
            with self.subTest(result=result):
                self.responses[PULLS] = result
                self.pages[PULLS] = content
                self.tick("fetch_failed")
                self.assertEqual(self.state()["endpoints"], saved["endpoints"])
                self.assertEqual(self.state()["delivered"], saved["delivered"])
                self.assertTrue(self.state()["incomplete"])
                self.now = self.state()["retry_at"]
                self.assertEqual(len(self.posts), 1)

    def test_redirects_are_never_followed(self):
        redirect = (302, {"Location": "https://example.org/"})
        self.responses[PULLS] = redirect
        self.tick("fetch_failed")
        self.assertIsNone(self.state()["observed_digest"])
        self.now = self.state()["retry_at"]
        self.pages[PULLS] = [pr()]
        self.responses = {MAILBOX: redirect}
        self.tick("mailbox_failed")
        self.assertFalse(self.state()["delivered"])

    def test_configuration_rejected_before_io(self):
        for key, values in {
            "JD_WATCHER_MAILBOX_URL": [
                MAILBOX + "/", MAILBOX + "?query", MAILBOX + "#fragment", MAILBOX + "\n",
                MAILBOX.replace("http:", "https:"), MAILBOX.replace("8471", "8472"),
                MAILBOX.replace("100.64.0.6", "user@100.64.0.6"), "file:///tmp/messages",
                "http://100.64.0.7:8471/v1/messages",
            ],
            "JD_WATCHER_MAILBOX_TO": ["", "other"],
            "JD_WATCHER_TICKET": ["joed-149", "A-1", "JOED-1234567", "JOED-1\n"],
            "JD_WATCHER_MIN_INTERVAL_SEC": ["", "0", "86401", "30s", "-1"],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), patch.dict(os.environ, {key: value}):
                    self.tick("invalid_config", exit_code=1)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.gets + self.posts, [])

    def test_atomic_private_bounded_state_and_recovery(self):
        invalid_cache = {
            "observed_digest": None, "observed_items": {}, "delivered": {},
            "endpoints": {"joedesk/pulls": {"pages": [{"etag": "unsafe\nheader", "snapshot": []}]}},
        }
        for bad in (b"{", b"[]", json.dumps(invalid_cache).encode(), b"x" * (watcher.MAX_STATE + 1)):
            self.path.write_bytes(bad)
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(watcher.main(state_file=self.path), 0)
            self.assertEqual(json.loads(output.getvalue().splitlines()[0])["status"], "invalid_state")
            self.assertTrue(self.state()["observed_digest"])
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        saved = self.path.read_bytes()
        with patch.object(os, "fsync", wraps=os.fsync) as sync, patch.object(
            os, "replace", side_effect=OSError("interrupted")
        ) as replace:
            self.tick("state_error", exit_code=1)
            sync.assert_called_once()
            source, dest = replace.call_args.args
            self.assertEqual(Path(source).parent, self.directory)
            self.assertEqual(dest, self.path)
        with self.assertRaises(ValueError):
            watcher.save_state(self.path, {"data": "x" * watcher.MAX_STATE})
        self.assertEqual(list(self.directory.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), saved)

    def test_bounded_summary_and_large_pages(self):
        os.environ.update(JD_WATCHER_MAILBOX_TO="ops", JD_WATCHER_TICKET="OPS-272")
        for pulls, runs in [(PULLS, RUNS), (NIX_PULLS, NIX_RUNS)]:
            self.pages[pulls] = [pr(i, title="JOED-1" + "\x1b" * 250) for i in range(1, 51)]
            self.pages[runs]["workflow_runs"] = [run(i) for i in range(1, 31)]
        self.tick("changed")
        message = self.posts[0]
        self.assertEqual((message["to"], message["ticket"]), ("ops", "OPS-272"))
        self.assertLessEqual(len(message["body"].encode()), 3500)
        self.assertNotRegex(message["body"], r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
        self.assertLessEqual(self.path.stat().st_size, 256 * 1024)
        self.pages[NIX_RUNS]["workflow_runs"][0]["conclusion"] = "failure"
        self.pages[NIX_PULLS][-1]["draft"] = True
        self.tick("changed")
        body = self.posts[-1]["body"]
        self.assertNotEqual(message["body"], body)
        self.assertLessEqual(len(body.encode()), 3500)
        lines = body.splitlines()
        self.assertRegex(lines[2], r"Changed nixcfg CI 1 .* failure$")
        self.assertIn("Changed nixcfg PR #50", lines[3])
        self.assertEqual(lines[-1], f"{160 - len(lines[2:-1])} items omitted")
        self.pages[NIX_PULLS].pop()
        self.tick("changed")
        lines = self.posts[-1]["body"].splitlines()
        self.assertIn("nixcfg PR #50 no longer tracked", lines[2])
        self.assertIn("failure", lines[3])

    def test_maximum_pages_and_two_deliveries_fit_private_state_budget(self):
        for pulls, runs in [(PULLS, RUNS), (NIX_PULLS, NIX_RUNS)]:
            for i in range(watcher.MAX_PAGES):
                suffix = f"&page={i + 1}" if i else ""
                first = 2**64 - 1000 + i * 50
                self.pages[pulls + suffix] = [
                    pr(first + j, title="JOED-1" + "\x1b" * 250) for j in range(50)
                ]
                self.pages[runs + suffix] = {"workflow_runs": [
                    dict(run(first + j), status="s" * 40, conclusion="a" * 40, run_attempt=2**32 - 1)
                    for j in range(30)
                ]}
                for url in (pulls + suffix, runs + suffix):
                    headers = {**NEXT} if i + 1 < watcher.MAX_PAGES else {}
                    self.responses[url] = (200, dict(headers, ETag="x" * 256))
        self.tick("changed")
        os.environ["JD_WATCHER_MAILBOX_TO"] = "ops"
        self.tick("changed")
        self.assertEqual(len(self.state()["delivered"]), 2)
        self.assertLessEqual(self.path.stat().st_size, 256 * 1024)
        self.cached()
        self.tick("unchanged")


if __name__ == "__main__":
    unittest.main()
