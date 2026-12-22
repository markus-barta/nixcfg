"""Offline polls through urllib's real request, redirect and HTTP error handlers."""

from contextlib import redirect_stdout
from email.message import Message
from email.utils import formatdate
import importlib.util
import io
import json
import os
import signal
from pathlib import Path
import tempfile
import time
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
RUN_QUERY = "/actions/runs?per_page=30&head_sha="
MAIN = API + "/joedesk/actions/runs?per_page=30&branch=main&created=%3E%3D1970-01-02T00:00:00Z"
NIX_PULLS = API + "/nixcfg/pulls?state=open&per_page=50"
MAILBOX = "http://100.64.0.6:8471/v1/messages"
RECEIPT = {"id": "1234567890123-" + "a" * 32}
NEXT = {"Link": '<https://example.org/untrusted>; rel="next"'}
A, B, C = ("a" * 40, "b" * 40, "c" * 40)
RUNS = API + "/joedesk" + RUN_QUERY + A
NIX_RUNS = API + "/nixcfg" + RUN_QUERY + A
DEST = MAILBOX + "|amy|JOED-149"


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
            NIX_PULLS: [], NIX_RUNS: {"workflow_runs": []}, MAIN: {"workflow_runs": []},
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
            since = time.strftime("%Y-%m-%dT%H:00:00Z", time.gmtime(self.now - 86400))
            if url == MAIN.replace("1970-01-02T00:00:00Z", since):
                self.pages.setdefault(url, {"workflow_runs": []})
            if RUN_QUERY in url and "&page=" not in url:
                repo, sha = url.split(RUN_QUERY)
                self.assertIn(repo, [API + "/joedesk", API + "/nixcfg"])
                self.assertRegex(sha, r"^[a-f0-9]{40}$")
                self.pages.setdefault(url, {"workflow_runs": []})
            self.assertIn(url, self.pages)
            self.gets.append(request)
            default = (200, {"ETag": f'W/"page-{list(self.pages).index(url)}"'})
            content = self.pages[url]
        else:
            self.assertEqual((request.get_method(), url), ("POST", MAILBOX))
            self.assertEqual(request.get_header("Content-type"), "application/json")
            key = request.get_header("Idempotency-key")
            self.assertRegex(key, r"^[a-f0-9]{64}$")
            payload = json.loads(request.data)
            destination = f"{url}|{payload['to']}|{payload['ticket']}"
            persisted = self.state()
            self.assertEqual(persisted["attempts"][destination]["key"], key)
            self.assertEqual(persisted["last_attempt"][destination], self.now)
            self.keys.append(key)
            self.posts.append(payload)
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
        before = len(self.gets)
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(watcher.main(state_file=self.path), exit_code, output.getvalue())
        self.assertLessEqual(len(self.gets) - before, watcher.MAX_REQUESTS)
        self.now += 1
        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 1, lines)
        event = json.loads(lines[0])
        self.assertEqual(event["status"], expected, event)
        return event

    def state(self):
        return json.loads(self.path.read_bytes())

    def cached(self):
        self.responses = {req.full_url: (304, {}) for req in self.gets}

    def test_opus3_low_1_deadline_caps_gets_and_backs_off_partial_pulls(self):
        self.tick("baseline")
        previous = self.state()["endpoints"]["nixcfg/pulls"]
        self.gets.clear()
        for base, count in ((PULLS, 4), (NIX_PULLS, 3)):
            for page in range(1, count + 1):
                url = base + (f"&page={page}" if page > 1 else "")
                self.pages[url] = [pr(page, A, "JOED-149")]
                if page < count:
                    self.responses[url] = (200, NEXT)

        # Six GETs at 12.5s each reach the deadline before the last nixcfg page.
        with patch.object(watcher.time, "monotonic", lambda: 100 + 12.5 * len(self.gets)):
            self.assertTrue(self.tick("changed")["incomplete"])
        self.assertEqual([r.timeout for r in self.gets], [watcher.TIMEOUT] * 5 + [12.5])
        self.assertEqual(self.gets[-1].full_url, NIX_PULLS + "&page=2")
        saved = self.state()
        self.assertTrue(saved["incomplete"])
        self.assertEqual(saved["endpoints"]["nixcfg/pulls"], previous)
        self.assertEqual(saved["failures"]["nixcfg/pulls"]["backoff"], 60)
        self.assertIn("Changed joedesk PR #4", self.posts[-1]["body"])
        self.assertNotIn("nixcfg PR", self.posts[-1]["body"])
        self.now = saved["failures"]["nixcfg/pulls"]["retry_at"]
        self.tick("changed")
        self.assertIn("Changed nixcfg PR #3", self.posts[-1]["body"])
        self.assertFalse(self.state()["incomplete"])

    def test_opus3_low_1_deadline_resumes_at_interrupted_ci_head(self):
        self.pages[PULLS] = [pr(), pr(2, B)]
        state = watcher.load_state(self.path)
        # The deadline passes after head A and main, before head B.
        poller = watcher.Poller(state, monotonic=lambda: 0 if len(self.gets) < 4 else 76)
        self.assertEqual(poller.refresh()["status"], "incomplete")
        self.assertEqual([r.full_url for r in self.gets], [PULLS, NIX_PULLS, RUNS, MAIN])
        self.assertEqual(state["cursors"]["joedesk"], "joedesk/runs/" + B)
        watcher.save_state(self.path, state)
        self.gets.clear()
        self.tick("changed")
        self.assertEqual(self.gets[2].full_url, RUNS[:-40] + B)
        self.assertFalse(self.state()["incomplete"])

    def test_opus3_low_2_zero_quota_delivers_last_complete_page_before_reset(self):
        self.pages[PULLS] = [pr()]
        until = self.now + 180
        self.responses[PULLS] = (200, {
            "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(until),
        })
        self.assertTrue(self.tick("changed")["incomplete"])
        self.assertEqual(self.state()["retry_at"], until)
        self.assertIn("Changed joedesk PR #1", self.posts[-1]["body"])
        self.tick("rate_limited")
        self.assertEqual([r.full_url for r in self.gets], [PULLS])
        self.now = until
        self.responses.clear()
        self.tick("unchanged")
        self.assertEqual(len(self.posts), 1)

    def test_opus3_low_3_deleted_unfinished_runs_are_not_retried(self):
        self.pages[MAIN]["workflow_runs"] = [
            dict(run(i, C, "main"), status="in_progress", conclusion=None) for i in (91, 92)
        ]
        self.tick("baseline")
        self.now += 25 * 3600
        for number, code in ((91, 404), (92, 410)):
            url = API + f"/joedesk/actions/runs/{number}"
            self.pages[url] = {}
            self.responses[url] = (code, {})
        self.tick("unchanged")
        self.assertTrue(self.responses.keys() <= {r.full_url for r in self.gets})
        saved = self.state()
        self.assertFalse(saved["older_runs"])
        self.assertFalse(saved["observed_items"])
        self.assertFalse(saved["failures"])
        self.gets.clear()
        self.now += 3600
        self.tick("unchanged")
        self.assertTrue(self.responses.keys().isdisjoint(r.full_url for r in self.gets))
        self.assertFalse(self.posts)

    def test_opus3_low_3_unfinished_run_expires_even_after_transient_error(self):
        self.pages[MAIN]["workflow_runs"] = [dict(run(91, C, "main"), status="queued", conclusion=None)]
        self.tick("baseline")
        self.now += 25 * 3600
        url = API + "/joedesk/actions/runs/91"
        self.pages[url] = {}
        self.responses[url] = (503, {})
        until = self.now + watcher.RERUN_WINDOW
        self.tick("fetch_failed")
        self.assertEqual(self.state()["older_runs"]["joedesk/runs/91"]["until"], until)
        self.now = until
        self.gets.clear()
        self.tick("unchanged")
        self.assertNotIn(url, [r.full_url for r in self.gets])
        self.assertFalse(self.state()["older_runs"])
        self.assertFalse(self.state()["failures"])
        self.assertFalse(self.state()["observed_items"])

    def test_finding_1_busy_repo_151_prs_and_91_unrelated_runs_use_targeted_ci(self):
        for page in range(4):
            url = NIX_PULLS + (f"&page={page + 1}" if page else "")
            self.pages[url] = [pr(50 * page + i, B) for i in range(1, 51)]
            if page < 3:
                self.responses[url] = (200, NEXT)
            else:
                self.pages[url] = [pr(151, A, "JOED-149")]
        unrelated = API + "/nixcfg/actions/runs?per_page=30&created=%3E%3D1970-01-02T00:00:00Z"
        self.pages[unrelated] = {"workflow_runs": [run(i, B) for i in range(30)], "total_count": 91}
        self.pages[NIX_RUNS]["workflow_runs"] = [run(999)]
        self.pages[PULLS] = [pr()]
        self.tick("changed")
        self.assertIn("nixcfg PR #151", self.posts[-1]["body"])
        self.assertIn("nixcfg CI 999", self.posts[-1]["body"])
        self.pages[PULLS][0]["draft"] = True
        self.tick("changed")
        self.assertIn("Changed joedesk PR #1", self.posts[-1]["body"])
        self.assertEqual({r.full_url for r in self.gets if "nixcfg/actions" in r.full_url}, {NIX_RUNS})

    def test_finding_1_large_head_queue_cannot_starve_other_repo_or_main(self):
        self.pages[PULLS] = [pr(i, f"{i:040x}") for i in range(1, 41)]
        self.pages[NIX_PULLS] = [pr(41, A, "JOED-149")]
        self.pages[NIX_RUNS]["workflow_runs"] = [run(10)]
        self.pages[MAIN]["workflow_runs"] = [run(11, C, "main")]
        self.tick("changed")
        self.gets.clear()
        for url in (MAIN, NIX_RUNS):
            self.pages[url]["workflow_runs"][0]["conclusion"] = "failure"
        self.assertTrue(self.tick("changed")["incomplete"])
        self.assertIn("Changed joedesk CI 11", self.posts[-1]["body"])
        self.assertIn("Changed nixcfg CI 10", self.posts[-1]["body"])
        self.assertIn(RUNS[:-40] + f"{9:040x}", [req.full_url for req in self.gets])

    def test_finding_1_fourth_targeted_page_includes_run_91(self):
        self.pages[PULLS] = [pr()]
        for i in range(4):
            url = RUNS + (f"&page={i + 1}" if i else "")
            rows = [run(i * 30 + n) for n in range(1, 31)] if i < 3 else [run(91)]
            self.pages[url] = {"workflow_runs": rows, "total_count": 91}
        self.assertEqual(self.tick("changed")["runs"], 91)
        self.pages[RUNS + "&page=4"]["workflow_runs"][0]["conclusion"] = "failure"
        self.tick("changed")
        self.assertIn("Changed joedesk CI 91", self.posts[-1]["body"].splitlines()[2])

    def test_finding_1_persistent_incomplete_endpoint_backs_off_independently(self):
        self.pages[PULLS] = [pr()]
        self.pages[NIX_PULLS] = [pr(2, A, "JOED-149")]
        self.pages[NIX_RUNS]["workflow_runs"] = [run(12)]
        self.tick("changed")
        old = self.state()["endpoints"]["nixcfg/pulls"]
        for page in range(watcher.MAX_PULL_PAGES):
            url = NIX_PULLS + (f"&page={page + 1}" if page else "")
            self.pages[url] = [pr(page * 50 + n) for n in range(1, 51)]
            self.responses[url] = (200, NEXT)
        for delay in (60, 120, 240, 480, 960, 1920, 3600, 3600):
            until = self.now + delay
            self.assertEqual(self.tick("incomplete")["retry_at"], until)
            self.assertEqual(self.state()["endpoints"]["nixcfg/pulls"], old)
            self.gets.clear()
            self.pages[PULLS][0]["draft"] = not self.pages[PULLS][0]["draft"]
            self.pages[NIX_RUNS]["workflow_runs"][0]["run_attempt"] += 1
            self.assertTrue(self.tick("changed")["incomplete"])
            self.assertNotIn(NIX_PULLS, [r.full_url for r in self.gets])
            self.assertIn("Changed joedesk PR #1", self.posts[-1]["body"])
            self.assertIn("Changed nixcfg CI 12", self.posts[-1]["body"])
            self.assertNotIn("no longer tracked", self.posts[-1]["body"])
            self.now = until
        self.pages[NIX_PULLS] = [pr(2, A, "JOED-149")]
        self.responses.clear()
        self.tick("unchanged")
        self.assertFalse(self.state()["failures"])

    def test_finding_1_incomplete_ci_target_still_allows_other_head_and_pr(self):
        self.pages[PULLS] = [pr(), pr(2, B)]
        for page in range(watcher.MAX_RUN_PAGES):
            url = RUNS + (f"&page={page + 1}" if page else "")
            self.pages[url] = {"workflow_runs": [run(page * 30 + i) for i in range(1, 31)], "total_count": watcher.MAX_RUN_PAGES * 30 + 1}
        self.pages[RUNS[:-40] + B] = {"workflow_runs": [run(100, B)]}
        self.assertTrue(self.tick("changed")["incomplete"])
        self.assertIn("CI 100", self.posts[-1]["body"])
        self.assertNotIn("joedesk/runs/" + A, self.state()["endpoints"])
        self.gets.clear()
        self.pages[PULLS][0]["draft"] = True
        self.assertTrue(self.tick("changed")["incomplete"])
        self.assertFalse(any(req.full_url.startswith(RUNS) for req in self.gets))
        self.assertIn("draft", self.posts[-1]["body"])

    def test_finding_2_timeout_then_unrelated_expiry_replays_exact_attempt(self):
        self.pages[PULLS] = [pr()]
        self.pages[MAIN]["workflow_runs"] = [run(99, C, "main")]
        self.tick("changed")
        self.pages[PULLS][0]["draft"] = True
        self.responses[MAILBOX] = TimeoutError()
        self.tick("mailbox_failed")
        failed = self.state()["attempts"][DEST]
        self.assertNotIn("pending_delivery", self.state())
        self.now += 3600
        self.responses.clear()
        self.tick("changed")
        self.assertEqual(self.keys[-2:], [failed["key"]] * 2)
        self.assertEqual(self.posts[-2], self.posts[-1])
        self.assertEqual(self.state()["delivered"][DEST]["items"], failed["items"])
        self.assertNotEqual(self.state()["observed_digest"], failed["digest"])
        self.tick("unchanged")
        self.assertEqual(len(self.posts), 3)

    def test_finding_2_reversion_and_later_change_preserve_attempt_and_hour(self):
        os.environ["JD_WATCHER_MIN_INTERVAL_SEC"] = "3600"
        self.pages[PULLS] = [pr()]
        self.tick("changed")
        self.now += 3600
        attempted = self.now
        self.pages[PULLS] = [pr(1, B)]
        self.responses[MAILBOX] = TimeoutError()
        self.tick("mailbox_failed")
        failed = self.state()["attempts"][DEST]
        self.responses.clear()
        self.pages[PULLS] = [pr()]
        self.tick("coalesced")
        self.assertEqual(self.state()["attempts"][DEST], failed)
        self.assertEqual(self.state()["last_attempt"][DEST], attempted)
        self.assertIn(A[:12], self.state()["pending_delivery"]["body"])
        self.pages[PULLS] = [pr(1, C)]
        self.now = attempted + 1800
        self.tick("coalesced")
        self.assertEqual(len(self.posts), 2)
        self.now = attempted + 3600
        self.tick("changed")
        self.assertEqual(self.posts[1], self.posts[2])
        self.assertEqual(self.keys[1], self.keys[2])
        self.assertIn(C[:12], self.state()["pending_delivery"]["body"])
        self.assertEqual(self.state()["last_attempt"][DEST], attempted + 3600)
        self.now = attempted + 7199
        self.tick("coalesced")
        self.tick("changed")
        self.assertEqual(len(self.posts), 4)
        self.assertIn(C[:12], self.posts[-1]["body"])
        self.assertNotEqual(self.keys[2], self.keys[3])

    def test_finding_2_legacy_attempt_survives_route_switch(self):
        self.pages[PULLS] = [pr()]
        self.responses[MAILBOX] = TimeoutError()
        self.tick("mailbox_failed")
        saved = self.state()
        legacy = saved.pop("attempts")[DEST]
        legacy.pop("items")
        saved["pending_delivery"] = dict(legacy, attempted_at=saved.pop("last_attempt")[DEST])
        self.path.write_bytes(watcher.seal(saved))
        self.responses.clear()
        with patch.dict(os.environ, {"JD_WATCHER_MAILBOX_TO": "ops"}):
            self.tick("changed")
        self.pages[PULLS][0]["draft"] = True
        self.tick("changed")
        self.assertEqual(self.keys[0], self.keys[2])
        self.assertNotEqual(self.keys[0], self.keys[1])
        self.assertEqual(self.posts[0], self.posts[2])
        self.tick("changed")
        self.assertIn("draft", self.posts[-1]["body"])

    def test_finding_3_shifted_open_pr_is_confirmed_before_removal(self):
        second = NIX_PULLS + "&page=2"
        check = API + "/nixcfg/pulls/51"
        self.pages[NIX_PULLS] = [pr(i) for i in range(1, 51)]
        self.responses[NIX_PULLS] = (200, NEXT)
        tracked = pr(51, A, "JOED-149")
        self.pages[second] = [tracked, pr(52)]
        self.tick("changed")
        before = self.state()["observed_digest"]
        self.pages[second] = [pr(52)]
        self.pages[check] = dict(tracked, state="open")
        self.now = self.tick("incomplete")["retry_at"]
        self.assertEqual(self.state()["observed_digest"], before)
        self.assertIn(check, [r.full_url for r in self.gets])
        self.pages[NIX_PULLS] = self.pages[NIX_PULLS][1:] + [tracked]
        self.tick("unchanged")
        self.assertEqual(len(self.posts), 1)
        self.pages[NIX_PULLS][-1] = pr(53)
        self.pages[check]["state"] = "closed"
        self.tick("changed")
        self.assertIn("PR #51 no longer tracked", self.posts[-1]["body"])

    def test_finding_3_duplicate_filtered_out_pr_invalidates_page_even_on_304(self):
        self.pages[NIX_PULLS] = [pr(1), pr(2, A, "JOED-149")]
        self.responses[NIX_PULLS] = (200, {**NEXT, "ETag": '"p1"'})
        second = NIX_PULLS + "&page=2"
        self.pages[second] = [pr(3)]
        self.tick("changed")
        previous = self.state()["endpoints"]["nixcfg/pulls"]
        self.responses[NIX_PULLS] = (304, {})
        self.pages[second] = [pr(1), pr(4, B, "JOED-149")]
        self.tick("incomplete")
        self.assertEqual(self.state()["endpoints"]["nixcfg/pulls"], previous)
        self.assertEqual(len(self.posts), 1)

    def test_finding_3_bulk_closures_recheck_earlier_page_boundaries(self):
        self.pages[PULLS] = [pr(1), pr(2)]
        self.responses[PULLS] = (200, NEXT)
        self.pages[PULLS + "&page=2"] = [pr(3), pr(4)]
        self.tick("changed")
        self.pages[PULLS + "&page=2"] = [pr(5)]
        self.gets.clear()
        self.tick("changed")
        self.assertEqual(sum(r.full_url == PULLS for r in self.gets), 2)
        self.assertIn("PR #3 no longer tracked", self.posts[-1]["body"])
        self.assertIn("PR #4 no longer tracked", self.posts[-1]["body"])

    def test_finding_4_old_main_run_failure_and_rerun_by_id(self):
        job = dict(run(91, C, "main"), status="in_progress", conclusion=None)
        self.pages[PULLS] = [pr()]
        self.pages[MAIN]["workflow_runs"] = [job]
        self.tick("changed")
        self.now += 25 * 3600
        url = API + "/joedesk/actions/runs/91"
        self.pages[url] = job
        self.tick("unchanged")
        self.assertIn("joedesk/runs/91", self.state()["older_runs"])
        job.update(status="completed", conclusion="failure")
        self.tick("changed")
        self.assertIn("CI 91 attempt 1", self.posts[-1]["body"])
        self.assertIn("failure", self.posts[-1]["body"])
        job.update(run_attempt=2, conclusion="success")
        self.tick("changed")
        self.assertIn("CI 91 attempt 2", self.posts[-1]["body"])
        self.now += watcher.RERUN_WINDOW
        self.gets.clear()
        self.tick("unchanged")
        self.assertNotIn(url, [r.full_url for r in self.gets])

    def test_finding_4_old_pr_head_and_many_older_runs_share_rotating_budget(self):
        self.pages[PULLS] = [pr()]
        job = dict(run(1), status="in_progress", conclusion=None)
        self.pages[RUNS]["workflow_runs"] = [job]
        old = [dict(run(100 + i, B, "main"), status="queued", conclusion=None) for i in range(25)]
        self.pages[MAIN]["workflow_runs"] = old
        self.tick("changed")
        self.now += 25 * 3600
        job.update(status="completed", conclusion="failure")
        urls = {API + f"/joedesk/actions/runs/{row['id']}": row for row in old}
        self.pages.update(urls)
        self.gets.clear()
        self.tick("changed")
        self.assertIn("CI 1 attempt 1", self.posts[-1]["body"])
        self.assertIn("failure", self.posts[-1]["body"])
        self.assertEqual(len(self.state()["older_runs"]), 25)
        for _ in range(3):
            self.tick("incomplete")
        self.assertTrue(urls.keys() <= {r.full_url for r in self.gets})
        self.assertTrue(all("created=" not in r.full_url for r in self.gets if "head_sha=" in r.full_url))

    def test_finding_5_page_tampering_refetches_only_invalid_page_keeps_receipt(self):
        second = PULLS + "&page=2"
        self.pages[PULLS] = [pr()]
        self.responses[PULLS] = (200, {**NEXT, "ETag": '"one"'})
        self.pages[second] = [pr(2)]
        self.tick("changed")
        original = self.state()
        for field in ("number", "etag", "next", "total", "ids", "digest", "query"):
            with self.subTest(field=field):
                state = self.state()
                entry = state["endpoints"]["joedesk/pulls"]
                page = entry["pages"][1]
                if field == "number":
                    page["snapshot"][0]["number"] = 42
                elif field == "query":
                    entry["query"] = "&page=3"
                else:
                    page[field] = dict(etag='"wrong"', next=True, total=17, ids=[42], digest="a" * 64)[field]
                self.path.write_bytes(watcher.seal(state))
                self.responses = {r.full_url: (304, {}) for r in self.gets}
                del self.responses[second]
                if field == "query":
                    self.responses[PULLS] = (200, {**NEXT, "ETag": '"one"'})
                self.gets.clear()
                self.tick("unchanged")
                for req in self.gets:
                    invalid = req.full_url == second or (field == "query" and req.full_url == PULLS)
                    self.assertEqual(req.has_header("If-none-match"), not invalid)
                self.assertEqual(self.state()["delivered"], original["delivered"])
                self.assertEqual(self.state()["endpoints"], original["endpoints"])
                self.assertEqual(len(self.posts), 1)

    def test_finding_5_failed_refetch_keeps_receipt_and_independent_main_change(self):
        self.pages[PULLS] = [pr()]
        self.pages[MAIN]["workflow_runs"] = [run(9, C, "main")]
        self.tick("changed")
        saved = self.state()
        saved["endpoints"]["joedesk/pulls"]["pages"][0]["snapshot"][0]["number"] = 2
        self.path.write_bytes(watcher.seal(saved))
        self.responses[PULLS] = (502, {})
        self.tick("fetch_failed")
        self.assertEqual(self.state()["delivered"], saved["delivered"])
        self.pages[MAIN]["workflow_runs"][0]["conclusion"] = "failure"
        self.tick("changed")
        self.assertIn("Changed joedesk CI 9", self.posts[-1]["body"])
        self.assertNotIn("no longer tracked", self.posts[-1]["body"])
        self.responses.clear()
        self.now = self.state()["failures"]["joedesk/pulls"]["retry_at"]
        self.tick("unchanged")
        self.assertEqual(len(self.posts), 2)

    def test_finding_6_final_200_and_304_at_zero_quota_finish_and_persist_reset(self):
        self.pages[PULLS] = [pr()]
        self.tick("changed")
        for code in (200, 304):
            with self.subTest(code=code):
                self.gets.clear()
                self.pages[PULLS][0]["draft"] = not self.pages[PULLS][0]["draft"]
                until = self.now + 180
                self.responses[MAIN] = (code, {
                    "ETag": '"last"', "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(until),
                })
                self.pages[MAIN]["workflow_runs"] = [run(10, C, "main")]
                self.tick("changed")
                self.assertEqual(self.gets[-1].full_url, MAIN)
                self.assertIn("CI 10", self.posts[-1]["body"])
                self.assertEqual(self.state()["retry_at"], until)
                self.assertFalse(self.state()["incomplete"])
                self.gets.clear()
                self.now = until - 1
                self.tick("rate_limited")
                self.assertFalse(self.gets)
                self.responses.clear()
                self.tick("unchanged")
                self.assertTrue(self.gets)
                self.assertNotIn("retry_at", self.state())

    def test_finding_7_crash_temps_cleaned_aggregate_bounded_and_unrelated_untouched(self):
        self.tick("baseline")
        unrelated = self.directory / "another.tmp"
        unrelated.write_bytes(b"keep")
        link = self.directory / (watcher.TEMP_PREFIX + "link.tmp")
        link.symlink_to(unrelated)
        for i in range(4):
            (self.directory / f"{watcher.TEMP_PREFIX}lost{i}.tmp").write_bytes(b"x" * watcher.MAX_STATE)
        with patch.object(os, "replace", wraps=os.replace) as replace:
            self.tick("unchanged")
            self.assertTrue(Path(replace.call_args.args[0]).name.startswith(watcher.TEMP_PREFIX))
        self.assertEqual(set(self.directory.iterdir()), {self.path, unrelated, link})
        self.assertTrue(link.is_symlink())
        self.assertEqual(unrelated.read_bytes(), b"keep")
        previous = self.path.read_bytes()
        unrelated.write_bytes(b"x" * watcher.MAX_DIRECTORY)
        self.tick("state_error", exit_code=1)
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(unrelated.stat().st_size, watcher.MAX_DIRECTORY)

    def test_finding_7_distinct_head_caches_compact_and_recover_with_receipts(self):
        for pulls, runs in [(PULLS, RUNS), (NIX_PULLS, NIX_RUNS)]:
            for i in range(4):
                url = pulls + (f"&page={i + 1}" if i else "")
                self.pages[url] = []
                for n in range(i * 50 + 1, i * 50 + 51):
                    sha = watcher.digest([pulls, n])[:40]
                    self.pages[url].append(pr(n, sha, "JOED-149"))
                    self.pages[runs[:-40] + sha] = {"workflow_runs": [run(n, sha)]}
                if i < 3:
                    self.responses[url] = (200, NEXT)
        self.tick("changed")
        with patch.dict(os.environ, {"JD_WATCHER_MAILBOX_URL": ""}):
            # After eight pull pages and main, three heads fit per poll.
            for _ in range(133):
                self.tick("changed")
        self.tick("changed")
        self.assertIsInstance(self.state()["endpoints"], str)
        self.assertLessEqual(self.path.stat().st_size, watcher.MAX_STATE)
        saved = watcher.load_state(self.path)
        self.assertEqual(len(saved["observed_items"]), 800)
        self.assertEqual(len(saved["endpoints"]), 403)
        self.tick("incomplete")
        damaged = self.state()
        damaged["endpoints"] = "invalid"
        self.path.write_bytes(watcher.seal(damaged))
        recovered = watcher.load_state(self.path)
        self.assertEqual(recovered["endpoints"], {})
        self.assertEqual(recovered["delivered"], saved["delivered"])

    def test_finding_8_empty_unit_override_prevents_inherited_mailbox_post(self):
        self.pages[PULLS] = [pr()]
        self.assertEqual(os.environ["JD_WATCHER_MAILBOX_URL"], MAILBOX)
        with patch.dict(os.environ, {"JD_WATCHER_MAILBOX_URL": ""}):
            self.assertFalse(self.tick("changed")["delivered"])
            self.assertFalse(self.posts)
        self.tick("changed")
        self.assertEqual(len(self.posts), 1)

    def test_anonymous_gets_and_304_reuse_normalized_snapshots(self):
        self.pages[PULLS] = [dict(pr(), body="not cached")]
        self.tick("changed")
        saved = self.state()
        self.assertNotIn("not cached", self.path.read_text())
        self.assertCountEqual([req.full_url for req in self.gets], [PULLS, NIX_PULLS, RUNS, MAIN])
        for req in self.gets:
            self.assertEqual(req.get_header("User-agent"), "nixcfg-joedesk-watcher/1")
            self.assertEqual(req.get_header("Accept"), "application/vnd.github+json")
            self.assertEqual(req.get_header("X-github-api-version"), "2022-11-28")
            self.assertFalse(req.has_header("If-none-match"))
        self.cached()
        self.gets.clear()
        self.pages[PULLS] = b"no response body expected"
        self.tick("unchanged")
        self.assertEqual(len(self.gets), 4)
        for req in self.gets:
            index = list(self.pages).index(req.full_url)
            self.assertEqual(req.get_header("If-none-match"), f'W/"page-{index}"')
        self.assertEqual(self.state(), saved)
        self.assertEqual(len(self.posts), 1)

    def test_empty_baseline_then_one_post_per_change(self):
        self.pages[MAIN]["workflow_runs"] = [run(11, C, "main")]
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
        self.pages[MAIN]["workflow_runs"][0]["conclusion"] = "failure"
        self.tick("changed")
        self.tick("unchanged")
        self.assertEqual(len(self.posts), 3)
        self.assertIn("failure", self.posts[-1]["body"])
        self.pages[PULLS].clear()
        self.tick("changed")
        self.assertEqual(len(self.posts), 4)

    def test_initial_active_nixcfg_and_cached_run_filtering(self):
        self.pages[NIX_PULLS] = [pr(1, A, "JOED-149"), pr(2, B, ref="pin/JoeDesk"), pr(3, C)]
        self.pages[NIX_RUNS]["workflow_runs"] = [run(10, A)]
        self.pages[NIX_RUNS[:-40] + C] = {"workflow_runs": [run(11, C)]}
        self.pages[RUNS]["workflow_runs"] = [run(12, A)]
        self.tick("changed")
        message = self.posts[0]
        self.assertEqual(message, {"to": "amy", "ticket": "JOED-149", "body": message["body"]})
        for item in ["#1", "#2", "CI 10"]:
            self.assertIn(item, message["body"])
        for item in ["#3", "CI 11", "CI 12"]:
            self.assertNotIn(item, message["body"])
        self.pages[NIX_PULLS][2]["draft"] = True
        self.assertFalse(any(req.full_url.endswith(C) for req in self.gets))
        self.pages[NIX_RUNS[:-40] + C]["workflow_runs"][0]["conclusion"] = "failure"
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
        self.pages[MAIN]["workflow_runs"] = [run(10, A, "main")]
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
        self.path.write_bytes(watcher.seal({"endpoints": {}, "last_notified_digest": "a" * 64}))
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
                self.assertEqual(self.state()["attempts"][DEST]["key"], self.keys[0])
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
        pending = self.state()["attempts"][DEST]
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

    def test_finding_1_failed_head_does_not_block_first_pr_or_advance_ci(self):
        self.pages[PULLS] = [pr()]
        self.responses[RUNS] = (304, {})
        self.assertTrue(self.tick("changed")["incomplete"])
        self.assertIn("PR #1", self.posts[-1]["body"])
        self.assertNotIn("joedesk/runs/" + A, self.state()["endpoints"])
        self.now = self.state()["failures"]["joedesk/runs/" + A]["retry_at"]
        self.responses = {PULLS: (304, {})}
        self.pages[RUNS] = {"workflow_runs": {}}
        self.tick("fetch_failed")
        self.assertNotIn("joedesk/runs/" + A, self.state()["endpoints"])
        self.now = self.state()["failures"]["joedesk/runs/" + A]["retry_at"]
        self.pages[RUNS] = {"workflow_runs": [run()]}
        self.tick("changed")
        self.assertIn("CI 10", self.posts[-1]["body"])
        self.assertEqual(len(self.posts), 2)

    def test_paginated_pr_and_ci_do_not_wake_on_unrelated_run_churn(self):
        target = NIX_RUNS[:-40] + B
        self.pages[NIX_PULLS] = [pr(i) for i in range(1, 51)]
        self.responses[NIX_PULLS] = (200, {**NEXT, "ETag": '"p1"'})
        self.pages[NIX_PULLS + "&page=2"] = [pr(51, B, "JOED-1")]
        self.pages[target] = {"workflow_runs": [run(15, B)]}
        self.tick("changed")
        self.assertIn("nixcfg PR #51", self.posts[0]["body"])
        self.assertIn("CI 15", self.posts[0]["body"])
        self.pages[target] = {"workflow_runs": [run(i, A) for i in range(16, 46)], "total_count": 31}
        self.responses[target] = (200, {**NEXT, "ETag": '"r1"'})
        self.pages[target + "&page=2"] = {"workflow_runs": [run(15, B)], "total_count": 31}
        self.tick("unchanged")
        self.cached()
        self.gets.clear()
        self.tick("unchanged")
        self.assertCountEqual([req.full_url for req in self.gets], self.responses)
        self.assertTrue(all(req.has_header("If-none-match") for req in self.gets))
        del self.responses[target + "&page=2"]
        self.pages[target + "&page=2"]["workflow_runs"][0]["conclusion"] = "failure"
        self.tick("changed")
        self.assertIn("failure", self.posts[-1]["body"])
        self.assertEqual(len(self.posts), 2)

    def test_page_limit_duplicate_and_page_error_preserve_complete_digest(self):
        self.pages[PULLS] = [pr()]
        self.tick("changed")
        previous = self.state()
        for endpoint, limit in ((PULLS, watcher.MAX_PULL_PAGES), (RUNS, watcher.MAX_RUN_PAGES)):
            with self.subTest(endpoint=endpoint):
                self.gets.clear()
                for i in range(1, limit + 1):
                    page = endpoint + (f"&page={i}" if i > 1 else "")
                    self.responses[page] = (200, NEXT)
                    self.pages[page] = [pr(i, B)] if endpoint == PULLS else {"workflow_runs": [run(i, B)]}
                self.assertTrue(self.tick("incomplete")["incomplete"])
                self.assertEqual(sum(r.full_url.startswith(endpoint) for r in self.gets), limit)
                self.assertEqual(self.state()["observed_digest"], previous["observed_digest"])
                self.assertTrue(self.state()["incomplete"])
                self.responses.clear()
                self.pages[PULLS] = [pr()]
                self.now += 60
        self.pages[RUNS] = {"workflow_runs": []}
        self.responses[PULLS] = (200, NEXT)
        self.pages[PULLS + "&page=2"] = self.pages[PULLS]
        self.now = self.tick("incomplete")["retry_at"]
        self.responses[PULLS + "&page=2"] = (502, {})
        self.tick("fetch_failed")
        self.assertEqual(self.state()["delivered"], previous["delivered"])
        self.assertEqual(len(self.posts), 1)
        self.responses.clear()
        self.pages[PULLS] = [pr(1, B)]
        self.now = self.state()["failures"]["joedesk/pulls"]["retry_at"]
        self.tick("changed")
        self.assertFalse(self.state()["incomplete"])

    def test_run_window_rolls_without_false_wake_or_reuse_of_stale_etag(self):
        self.pages[PULLS] = [pr()]
        self.pages[MAIN]["workflow_runs"] = [run(10, B, "main")]
        self.tick("changed")
        self.now += 3600
        self.gets.clear()
        self.tick("unchanged")
        for request in self.gets:
            if "branch=main" in request.full_url:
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
                before = len(self.posts)
                self.pages[PULLS][0]["draft"] = not self.pages[PULLS][0]["draft"]
                self.responses[NIX_PULLS] = (code, headers)
                self.assertTrue(self.tick("changed")["incomplete"])
                self.assertIn("Changed joedesk PR #1", self.posts[-1]["body"])
                self.assertEqual(self.tick("rate_limited")["retry_at"], now + 300)
                self.assertEqual(len(self.gets), 2)
                current = self.state()
                self.assertEqual(current["retry_at"], now + 300)
                self.assertEqual(current["observed_digest"], current["delivered"][DEST]["digest"])
                self.assertEqual(current["endpoints"]["joedesk/pulls"]["pages"][0]["etag"], '"new"')
                self.assertEqual(current["endpoints"]["joedesk/runs/main"], previous["endpoints"]["joedesk/runs/main"])
                self.assertEqual(len(self.posts), before + 1)
        self.now = self.state()["retry_at"]
        self.cached()
        self.tick("unchanged")
        self.assertEqual(len(self.posts), 2)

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
                self.tick("incomplete" if status == 503 else "rate_limited")
                self.assertEqual(sum(r.full_url == PULLS for r in self.gets), 1)
        self.now = until
        self.responses[PULLS] = (429, {"Retry-After": "9999999999"})
        until = self.now + 6 * 3600
        self.assertEqual(self.tick("rate_limited")["retry_at"], until)

    def test_exponential_backoff_persists_caps_and_resets_after_success(self):
        self.responses[PULLS] = (503, {})
        for delay in (60, 120, 240, 480, 960, 1920, 3600, 3600):
            until = self.now + delay
            self.assertEqual(self.tick("fetch_failed")["retry_at"], until)
            self.assertEqual(self.state()["failures"]["joedesk/pulls"]["backoff"], delay)
            self.now = until
        self.responses.clear()
        self.tick("baseline")
        self.assertNotIn("retry_at", self.state())
        self.assertEqual(self.state()["failures"], {})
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
                self.path.write_bytes(watcher.seal(dict(saved, retry_at=deadline)))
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
                self.now = self.state()["failures"]["joedesk/pulls"]["retry_at"]
                self.assertEqual(len(self.posts), 1)

    def test_redirects_are_never_followed(self):
        redirect = (302, {"Location": "https://example.org/"})
        self.responses[PULLS] = redirect
        self.tick("fetch_failed")
        self.assertIsNone(self.state()["observed_digest"])
        self.now = self.state()["failures"]["joedesk/pulls"]["retry_at"]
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

    def test_devops3_a_tampered_or_unsealed_state_rebaselines_without_post(self):
        self.pages[PULLS] = [pr()]
        self.tick("changed")
        self.assertEqual(len(self.posts), 1)
        sealed = self.state()
        self.assertRegex(sealed[watcher.INTEGRITY_KEY], r"^[a-f0-9]{64}$")
        self.pages[PULLS] = [pr(title="Changed")]
        tampered = dict(sealed, observed_items={"joedesk/pulls/1": "0" * 32})
        missing = {k: v for k, v in sealed.items() if k != watcher.INTEGRITY_KEY}
        for bad in (watcher.encode(tampered), watcher.encode(missing),
                    watcher.encode(dict(sealed, **{watcher.INTEGRITY_KEY: "zz"}))):
            self.path.write_bytes(bad)
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(watcher.main(state_file=self.path), 0)
            lines = [json.loads(line)["status"] for line in output.getvalue().splitlines()]
            self.assertEqual(lines, ["invalid_state", "baseline"])
            self.assertEqual(len(self.posts), 1)
            saved = self.state()
            self.assertEqual(saved[watcher.INTEGRITY_KEY], watcher.digest(
                {k: v for k, v in saved.items() if k != watcher.INTEGRITY_KEY}))
            self.assertNotIn("fresh_baseline", saved)
            self.assertFalse(saved["delivered"])
        # Receipts were discarded with the damaged file, so the next poll
        # resynchronizes once, like a fresh install, and then stays quiet.
        self.tick("changed")
        self.assertEqual(len(self.posts), 2)
        self.tick("unchanged")
        self.assertEqual(len(self.posts), 2)

    def test_devops3_b_hard_alarm_interrupts_dripping_request_saves_and_exits_0(self):
        self.tick("baseline")
        self.pages[PULLS] = [pr()]
        real = self.transport

        def stall(handler, connection, request, **kwargs):
            if request.full_url == NIX_PULLS:
                time.sleep(5)  # Far beyond the alarm; only SIGALRM can end it.
            return real(connection, request, **kwargs)

        original = watcher.Poller.bounded_refresh
        with patch.object(urllib.request.AbstractHTTPHandler, "do_open", stall), patch.object(
            watcher.Poller, "bounded_refresh", lambda self: original(self, 0.3)
        ):
            started = time.monotonic()
            event = self.tick("changed")
            self.assertLess(time.monotonic() - started, 3)
        self.assertTrue(event["incomplete"])
        self.assertEqual(len(self.posts), 1)
        self.assertNotEqual(self.gets[-1].full_url, NIX_PULLS)
        saved = self.state()
        self.assertIn("joedesk/pulls/1", saved["observed_items"])
        self.assertIn("nixcfg/pulls", saved["failures"])
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))

    def test_atomic_private_bounded_state_and_recovery(self):
        invalid_cache = {
            "observed_digest": None, "observed_items": [], "delivered": {}, "endpoints": {},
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
            for i in range(watcher.MAX_PULL_PAGES):
                suffix = f"&page={i + 1}" if i else ""
                first = 2**64 - 1000 + i * 50
                self.pages[pulls + suffix] = [
                    pr(first + j, title="JOED-1" + "\x1b" * 250) for j in range(50)
                ]
                self.pages[runs + suffix] = {"workflow_runs": [
                    dict(run(first + j), status="s" * 40, conclusion="a" * 40, run_attempt=2**32 - 1)
                    for j in range(30)
                ]}
                for url, limit in ((pulls + suffix, watcher.MAX_PULL_PAGES), (runs + suffix, watcher.MAX_RUN_PAGES)):
                    headers = {**NEXT} if i + 1 < limit else {}
                    self.responses[url] = (200, dict(headers, ETag="x" * 256))
        self.tick("changed")
        os.environ["JD_WATCHER_MAILBOX_TO"] = "ops"
        self.tick("changed")
        # Finish the other repo's deferred CI query on the next turn.
        self.tick("changed")
        self.assertEqual(len(self.state()["delivered"]), 2)
        self.assertEqual(len(watcher.load_state(self.path)["observed_items"]), 640)
        self.assertLessEqual(self.path.stat().st_size, 256 * 1024)
        self.cached()
        self.tick("incomplete")
        self.assertEqual(len(self.posts), 3)


if __name__ == "__main__":
    unittest.main()
