"""Offline polls through urllib's real request, redirect and HTTP error handlers."""

from contextlib import redirect_stdout
from email.message import Message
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
RUNS = API + "/joedesk/actions/runs?per_page=30"
NIX_PULLS = API + "/nixcfg/pulls?state=open&per_page=50"
NIX_RUNS = API + "/nixcfg/actions/runs?per_page=30"
MAILBOX = "http://100.64.0.6:8471/v1/messages"
A, B, C = ("a" * 40, "b" * 40, "c" * 40)


def pr(number=1, sha=A, title="Update", ref="feature"):
    return {"number": number, "head": {"sha": sha, "ref": ref}, "title": title, "draft": False}


def run(number=10, sha=A, branch="feature"):
    return {"id": number, "head_sha": sha, "head_branch": branch,
            "status": "completed", "conclusion": "success"}


class Watcher(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.directory / "state.json"
        self.enterContext(patch.dict(os.environ, {
            "JD_WATCHER_MAILBOX_URL": MAILBOX,
            "JD_WATCHER_STATE_FILE": str(self.path),
        }, clear=True))
        self.pages = {
            PULLS: [], RUNS: {"workflow_runs": []},
            NIX_PULLS: [], NIX_RUNS: {"workflow_runs": []},
        }
        self.responses = {}
        self.gets = []
        self.posts = []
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
            self.posts.append(json.loads(request.data))
            default = (201, {})
            content = {}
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
            self.assertEqual(watcher.main(), exit_code)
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
        self.assertTrue(self.state()["last_notified_digest"])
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
        self.assertIsNone(self.state()["last_notified_digest"])
        self.assertEqual(self.posts, [])
        self.cached()
        del self.responses[RUNS]
        self.pages[RUNS] = {"workflow_runs": {}}
        self.tick("fetch_failed")
        self.assertIsNone(self.state()["last_notified_digest"])
        self.assertEqual(self.posts, [])
        self.pages[RUNS] = {"workflow_runs": [run()]}
        self.tick("changed")
        self.assertEqual(len(self.posts), 1)

    def test_post_failure_retries_identical_change_even_on_304(self):
        self.tick("baseline")
        previous = self.state()["last_notified_digest"]
        self.pages[PULLS] = [pr()]
        self.responses[MAILBOX] = (503, {})
        self.tick("mailbox_failed")
        self.assertEqual(self.state()["last_notified_digest"], previous)
        self.cached()
        self.tick("changed")
        self.assertNotEqual(self.state()["last_notified_digest"], previous)
        self.assertEqual(self.posts, [self.posts[0]] * 2)
        self.tick("unchanged")
        self.assertEqual(len(self.posts), 2)

    def test_rate_limits_save_partial_cache_and_defer(self):
        self.tick("baseline")
        previous = self.state()
        self.pages[PULLS] = [pr()]
        self.responses[PULLS] = (200, {"ETag": '"new"'})
        for code, headers, now in [
            (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1300"}, 1000),
            (429, {"Retry-After": "300"}, 1500),
        ]:
            with self.subTest(code=code), patch.object(watcher.time, "time", return_value=now):
                self.gets.clear()
                self.responses[RUNS] = (code, headers)
                self.assertEqual(self.tick("rate_limited")["retry_at"], now + 300)
                self.tick("rate_limited")
                self.assertEqual(len(self.gets), 2)
                current = self.state()
                self.assertEqual(current["last_notified_digest"], previous["last_notified_digest"])
                self.assertEqual(current["endpoints"]["joedesk/pulls"]["etag"], '"new"')
                self.assertEqual(current["endpoints"]["joedesk/runs"], previous["endpoints"]["joedesk/runs"])
                self.assertEqual(self.posts, [])
        self.cached()
        self.tick("changed")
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
                self.assertEqual(self.state(), saved)
                self.assertEqual(len(self.posts), 1)

    def test_redirects_are_never_followed(self):
        redirect = (302, {"Location": "https://example.org/"})
        self.responses[PULLS] = redirect
        self.tick("fetch_failed")
        self.assertIsNone(self.state()["last_notified_digest"])
        self.pages[PULLS] = [pr()]
        self.responses = {MAILBOX: redirect}
        self.tick("mailbox_failed")
        self.assertIsNone(self.state()["last_notified_digest"])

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
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), patch.dict(os.environ, {key: value}):
                    self.tick("invalid_config", exit_code=1)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.gets + self.posts, [])

    def test_atomic_private_bounded_state_and_recovery(self):
        invalid_cache = {
            "last_notified_digest": None,
            "endpoints": {"joedesk/pulls": {"etag": "unsafe\nheader", "snapshot": []}},
        }
        for bad in (b"{", b"[]", json.dumps(invalid_cache).encode(), b"x" * (watcher.MAX_STATE + 1)):
            self.path.write_bytes(bad)
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(watcher.main(), 0)
            self.assertEqual(json.loads(output.getvalue().splitlines()[0])["status"], "invalid_state")
            self.assertTrue(self.state()["last_notified_digest"])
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


if __name__ == "__main__":
    unittest.main()
