"""One anonymous JoeDesk GitHub poll. Only the optional local mailbox can receive a POST.

Accepted limits (best effort):
- Reruns of finished main runs older than 24 h are not tracked.
- A pagination shift occurring alongside an HTTP 304 response is a known best-effort limit.
"""

import base64
from collections import deque
from email.utils import parsedate_to_datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import tempfile
import time
import urllib.request
import zlib

REPOS = ("joedesk", "nixcfg")
ENDPOINTS = {
    f"{repo}/{kind}": f"https://api.github.com/repos/markus-barta/{repo}/{path}"
    for repo in REPOS
    for kind, path in (
        ("pulls", "pulls?state=open&per_page=50"),
        ("runs", "actions/runs?per_page=30"),
    )
}
MAILBOX = "http://100.64.0.6:8471/v1/messages"
STATE_FILE = Path("/var/lib/joedesk-watcher/state.json")
MAX_RESPONSE = 2 * 1024 * 1024
MAX_STATE = 256 * 1024
MAX_BODY = 3500
MAX_REQUESTS = 12  # Includes conditional GETs, removal checks and old runs.
MAX_PULL_PAGES = 4
MAX_RUN_PAGES = 4
MAX_REPO_RUNS = 300  # Across all tracked heads and retained IDs in one repository.
RERUN_WINDOW = 30 * 86400
TEMP_PREFIX = ".joedesk-watcher-"
MAX_DIRECTORY = 2 * MAX_STATE
MAX_RETRY = 6 * 3600
MAX_BACKOFF = 3600
DEFAULT_INTERVAL = 3600
TIMEOUT = 15
POLL_TIMEOUT = 75  # GitHub plus one mailbox TIMEOUT leaves 30s of the unit's 2m default.
HARD_TIMEOUT = 100  # Wall-clock cap: interrupts a slowly dripping response before systemd's 120s.
INTEGRITY_KEY = "state_sha256"
HTTP_ERRORS = (OSError, ValueError, urllib.request.http.client.HTTPException)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


# Do not inherit proxy settings or let a redirect change either destination.
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def log(status, **fields):
    print(json.dumps({"status": status, **fields}, sort_keys=True))


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def seal(state):
    """Encode state with one SHA-256 over its whole canonical content."""
    body = {k: v for k, v in state.items() if k != INTEGRITY_KEY}
    return encode(dict(body, **{INTEGRITY_KEY: hashlib.sha256(encode(body)).hexdigest()}))


def unseal(state):
    if not isinstance(state, dict):
        raise ValueError("invalid state")
    expected = state.pop(INTEGRITY_KEY, None)
    if not isinstance(expected, str) or hashlib.sha256(encode(state)).hexdigest() != expected:
        raise ValueError("state integrity mismatch")
    return state


def read_json(stream, limit):
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("JSON too large")
    return json.loads(data.decode("utf-8"))


def validate_snapshot(endpoint, rows):
    pulls = endpoint.endswith("/pulls")
    if not isinstance(rows, list) or len(rows) > (50 if pulls else 30):
        raise ValueError("invalid page")
    for row in rows:
        number = row["number" if pulls else "id"]
        if type(number) is not int or not 0 < number < 2**64:
            raise ValueError("invalid identifier")
        if not re.fullmatch(r"[a-f0-9]{40}", row["head_sha"]):
            raise ValueError("invalid SHA")
        if pulls:
            if not isinstance(row["draft"], bool) or not re.fullmatch(r"[a-f0-9]{64}", row["title_digest"]):
                raise ValueError("invalid pull request")
        else:
            if type(row["run_attempt"]) is not int or not 0 < row["run_attempt"] < 2**32:
                raise ValueError("invalid run attempt")
            if not isinstance(row["main"], bool):
                raise ValueError("invalid branch")
            if not re.fullmatch(r"[a-z_]{1,40}", row["status"]):
                raise ValueError("invalid run status")
            if row["conclusion"] is not None and not re.fullmatch(r"[a-z_]{1,40}", row["conclusion"]):
                raise ValueError("invalid conclusion")


def normalize(endpoint, data):
    if endpoint.endswith("/pulls"):
        if not isinstance(data, list) or len(data) > 50:
            raise ValueError("invalid pulls")
        rows = []
        for pr in data:
            title = pr["title"]
            if not isinstance(title, str) or len(title) > 256:
                raise ValueError("invalid title")
            if endpoint == "nixcfg/pulls" and not re.search(
                r"joedesk|(?<![a-z])joed(?![a-z])", pr["head"]["ref"] + " " + title, re.I
            ):
                continue
            rows.append({
                "number": pr["number"],
                "head_sha": pr["head"]["sha"],
                "draft": pr["draft"],
                "title_digest": digest(title),
            })
    else:
        runs = data["workflow_runs"]
        if not isinstance(runs, list) or len(runs) > 30:
            raise ValueError("invalid workflow runs")
        rows = [
            {
                "id": run["id"],
                "run_attempt": run["run_attempt"],
                "head_sha": run["head_sha"],
                "main": run["head_branch"] == "main",
                "status": run["status"],
                "conclusion": run["conclusion"],
            }
            for run in runs
        ]
    validate_snapshot(endpoint, rows)
    return rows


def valid_etag(value):
    return isinstance(value, str) and re.fullmatch(r"[!-~]{1,256}", value)


def open_page(url, cached, timeout):
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "nixcfg-joedesk-watcher/1",
    }
    if cached and cached["etag"]:
        headers["If-None-Match"] = cached["etag"]
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        return HTTP.open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        # urllib reports 304 as an HTTPError.
        if error.code == 304 and "If-None-Match" in headers:
            return error
        raise


def page_digest(key, query, index, page):
    # Bind the validator to its exact target and page position, including
    # continuation information and IDs filtered out of the public summary.
    endpoint = "/".join(key.split("/")[:2])
    return digest([key, ENDPOINTS[endpoint], query, index, {k: v for k, v in page.items() if k != "digest"}])


def read_page(endpoint, response, cached):
    if response.status == 304 and cached:
        return cached
    if response.status != 200:
        raise ValueError("unexpected GitHub response")
    data = read_json(response, MAX_RESPONSE)
    rows = normalize(endpoint, data)
    pulls = endpoint.endswith("/pulls")
    ids = [row["number"] for row in data] if pulls else [row["id"] for row in rows]
    if any(type(n) is not int or not 0 < n < 2**64 for n in ids):
        raise ValueError("invalid identifier")
    total = None if pulls else data.get("total_count")
    if total is not None and (type(total) is not int or total < 0):
        raise ValueError("invalid run count")
    etag = response.headers.get("ETag")
    # A Link is only a continuation signal. Never fetch a server-supplied URL.
    more = bool(re.search(r'\brel\s*=\s*"?next\b', response.headers.get("Link", ""), re.I))
    return dict(etag=etag if valid_etag(etag) else None, snapshot=rows, ids=ids, next=more, total=total)


def validate_cache(cache):
    # Cache misses (including pre-digest pages) must never erase a receipt.
    for key, entry in list(cache.items()):
        if not re.fullmatch(r"(joedesk|nixcfg)/(pulls|runs/(main|[a-f0-9]{40}))", key):
            del cache[key]
            continue
        endpoint = "/".join(key.split("/")[:2])
        limit = MAX_PULL_PAGES if endpoint.endswith("/pulls") else MAX_RUN_PAGES
        pages = entry.get("pages") if isinstance(entry, dict) else None
        if not isinstance(pages, list) or not 1 <= len(pages) <= limit:
            del cache[key]
            continue
        for index, page in enumerate(pages):
            try:
                if page["digest"] != page_digest(key, entry["query"], index, page):
                    raise ValueError("invalid page digest")
                if page["etag"] is not None and not valid_etag(page["etag"]):
                    raise ValueError("invalid ETag")
                if type(page["next"]) is not bool or (page["total"] is not None and type(page["total"]) is not int):
                    raise ValueError("invalid pagination")
                validate_snapshot(endpoint, page["snapshot"])
            except (ValueError, KeyError, TypeError, AttributeError):
                pages[index] = None


def cached_rows(entry):
    pages = entry.get("pages", [])
    if not all(pages):
        return []
    return [row for page in pages for row in page["snapshot"]]


def validate_items(items):
    for key, value in items.items():
        if not re.fullmatch(r"(joedesk|nixcfg)/(pulls|runs)/[0-9]{1,20}", key):
            raise ValueError("invalid item")
        if not re.fullmatch(r"[0-9a-f]{32}", value):
            raise ValueError("invalid fingerprint")


def delivery_key(destination, current, body, prior):
    # Chaining the last successful key lets A -> B -> A wake again.
    return digest([destination, current, body, prior["key"] if prior else None])


def valid_delivery(record, destination, prior):
    body = record["body"]
    return (
        record["destination"] == destination
        and re.fullmatch(r"[a-f0-9]{64}", record["digest"])
        and 0 < len(body) <= MAX_BODY
        and re.fullmatch(r"[ -~\n]+", body)
        and record["key"] == delivery_key(destination, record["digest"], body, prior)
    )


def pack(value):
    return base64.b64encode(zlib.compress(encode(value))).decode("ascii")


def unpack(value):
    if not isinstance(value, str):
        return value
    reader = zlib.decompressobj()
    try:
        raw = reader.decompress(base64.b64decode(value, validate=True), 4 * MAX_STATE)
    except zlib.error as error:
        raise ValueError("invalid compressed data") from error
    if not reader.eof or reader.unused_data:
        raise ValueError("invalid compressed size")
    return json.loads(raw)


def serialize(state):
    # Hundreds of different PR heads can require hundreds of conditional
    # caches. Compact those first, independently of the delivery journal.
    data = seal(state)
    if len(data) > MAX_STATE and "endpoints" in state:
        compact = dict(state, endpoints=pack(state["endpoints"]))
        data = seal(compact)
        if len(data) > MAX_STATE:
            compact["observed_items"] = pack(state["observed_items"])
            for name in ("delivered", "attempts"):
                compact[name] = {k: dict(v, items=pack(v["items"])) for k, v in state[name].items()}
            data = seal(compact)
    if len(data) > MAX_STATE:
        raise ValueError("state too large")
    return data


def load_state(path):
    empty = dict(endpoints={}, observed_digest=None, observed_items={}, delivered={},
                 attempts={}, last_attempt={}, failures={}, older_runs={})
    try:
        with path.open("rb") as stream:
            # A missing, invalid or mismatched whole-state hash is treated
            # like a corrupt file: fresh baseline, nothing is sent.
            state = unseal(read_json(stream, MAX_STATE))
        # A legacy last_notified_digest could be log-only. Re-fetch its
        # single-page caches, which also lack workflow attempt numbers.
        if "last_notified_digest" in state and "observed_digest" not in state:
            state = {**empty, "retry_at": state.get("retry_at", 0)}
        now = int(time.time())
        if state["observed_digest"] is not None and not re.fullmatch(r"[0-9a-f]{64}", state["observed_digest"]):
            raise ValueError("invalid digest")
        state["observed_items"] = unpack(state["observed_items"])
        validate_items(state["observed_items"])
        for receipt in state["delivered"].values():
            if not all(re.fullmatch(r"[0-9a-f]{64}", receipt[k]) for k in ("digest", "key")):
                raise ValueError("invalid receipt")
            receipt["items"] = unpack(receipt["items"])
            validate_items(receipt["items"])
            if type(receipt["at"]) is not int or not 0 <= receipt["at"] <= now:
                receipt["at"] = 0
        attempts = state.setdefault("attempts", {})
        timestamps = state.setdefault("last_attempt", {})
        # Migrate an in-flight POST from the single pending record. Its items
        # were necessarily the last observation in that version.
        pending = state.get("pending_delivery")
        if pending and pending.get("attempted_at"):
            destination = pending["destination"]
            timestamps[destination] = pending.pop("attempted_at")
            attempts[destination] = dict(state.pop("pending_delivery"), items=state["observed_items"])
        for destination, stamp in list(timestamps.items()):
            if type(stamp) is not int or not now - 86400 < stamp <= now:
                del timestamps[destination]
        for destination, attempt in attempts.items():
            if not valid_delivery(attempt, destination, state["delivered"].get(destination)):
                raise ValueError("invalid attempted delivery")
            attempt["items"] = unpack(attempt["items"])
            validate_items(attempt["items"])
        for key, failure in list(state.setdefault("failures", {}).items()):
            if (
                not isinstance(failure, dict)
                or type(failure.get("retry_at")) is not int
                or not 0 <= failure["retry_at"] <= now + MAX_RETRY
                or type(failure.get("backoff")) is not int
                or not 0 < failure["backoff"] <= MAX_BACKOFF
            ):
                del state["failures"][key]
        for key, old in list(state.setdefault("older_runs", {}).items()):
            try:
                validate_snapshot("joedesk/runs", [old["row"]])
                if key not in {f"{repo}/runs/{old['row']['id']}" for repo in REPOS} or type(old["until"]) is not int:
                    raise ValueError("invalid older run")
            except (ValueError, TypeError, KeyError):
                del state["older_runs"][key]
        retry = state.get("retry_at", 0)
        if type(retry) is not int or not 0 <= retry <= now + MAX_RETRY:
            state.pop("retry_at", None)
        backoff = state.get("backoff", 0)
        if type(backoff) is not int or not 0 <= backoff <= MAX_BACKOFF:
            state.pop("backoff", None)
        try:
            state["endpoints"] = unpack(state["endpoints"])
            validate_cache(state["endpoints"])
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            state["endpoints"] = {}
        return state
    except FileNotFoundError:
        return empty
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        log("invalid_state")
        return dict(empty, fresh_baseline=True)


def clean_temps(directory):
    # Called under the directory lock, before even trying to load state.json.
    with os.scandir(directory) as entries:
        for entry in entries:
            if entry.name.startswith(TEMP_PREFIX) and entry.name.endswith(".tmp"):
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid():
                    os.unlink(entry.path)


def save_state(path, state):
    data = serialize(state)
    # Reserve room for the old and new generations during atomic replacement.
    used = sum(entry.stat(follow_symlinks=False).st_size for entry in os.scandir(path.parent))
    if used + len(data) > MAX_DIRECTORY:
        raise ValueError("state directory too large")
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, prefix=TEMP_PREFIX, suffix=".tmp", delete=False)
    try:
        with tmp:
            os.fchmod(tmp.fileno(), 0o600)
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def retry_deadline(headers, now):
    delay = headers.get("Retry-After", "")
    deadline = 0
    if re.fullmatch(r"[0-9]{1,10}", delay):
        deadline = now + int(delay)
    elif delay:
        try:
            deadline = int(parsedate_to_datetime(delay).timestamp())
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    reset = headers.get("X-RateLimit-Reset", "")
    if headers.get("X-RateLimit-Remaining") == "0" and re.fullmatch(r"[0-9]{1,10}", reset):
        deadline = max(deadline, int(reset))
    return min(deadline, now + MAX_RETRY)


class Incomplete(Exception):
    """The endpoint did not yield one consistent snapshot."""


class StopPolling(Exception):
    """The shared quota, request count or time budget is exhausted."""


class HardTimeout(StopPolling):
    """The wall-clock alarm interrupted a slow or stalled request."""


class Poller:
    def __init__(self, state, *, monotonic=None):
        self.state = state
        self.cache = state["endpoints"]
        self.failures = state["failures"]
        self.older = state["older_runs"]
        self.now = int(time.time())
        self.monotonic = monotonic or time.monotonic
        self.deadline = self.monotonic() + POLL_TIMEOUT
        self.remaining = MAX_REQUESTS
        self.error = None
        self.expired = False

    def bounded_refresh(self, limit=None):
        # The deadline is only checked between requests; the alarm also
        # interrupts a response that drips in slower than the socket timeout.
        limit = HARD_TIMEOUT if limit is None else limit

        def expire(signum, frame):
            self.expired = True
            raise HardTimeout

        previous = signal.signal(signal.SIGALRM, expire)
        signal.setitimer(signal.ITIMER_REAL, limit)
        try:
            return self.refresh()
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)

    def defer(self, key, status, headers, code=None):
        # Only a shared rate limit pauses other repositories and endpoints.
        shared = status == "rate_limited"
        target = self.state if shared else self.failures.setdefault(key, {})
        now = int(time.time())
        delay = min(MAX_BACKOFF, max(60, 2 * target.get("backoff", 0)))
        until = max(now + delay, retry_deadline(headers, now))
        target.update(backoff=delay, retry_at=until)
        event = dict(status=status, endpoint=key, incomplete=True, retry_at=until)
        if code is not None:
            event["code"] = code
        if shared or not self.error:
            self.error = event

    def get(self, url, cached=None):
        time_left = self.deadline - self.monotonic()
        if self.expired or time_left <= 0 or not self.remaining or self.state.get("retry_at", 0) > self.now:
            raise StopPolling
        self.remaining -= 1
        response = open_page(url, cached, timeout=min(TIMEOUT, time_left))
        if response.headers.get("X-RateLimit-Remaining") == "0":
            # Consume this response. Only the *next* GET is forbidden.
            now = int(time.time())
            reset = retry_deadline(response.headers, now)
            self.state["retry_at"] = reset if reset > now else now + 60
        return response

    def confirm_removals(self, key, pages):
        # A single open-PR list is already atomic. In a paginated list, a
        # closure between GETs can shift an unseen row onto the previous page.
        if len(pages) == 1:
            return
        prefix = key + "/"
        missing = {int(k[len(prefix):]) for k in self.state["observed_items"] if k.startswith(prefix)}
        for page in pages:
            missing.difference_update(page["ids"])
        if not missing:
            return
        base = ENDPOINTS[key]
        if len(missing) == 1:
            number = missing.pop()
            with self.get(f"{base.split('?')[0]}/{number}") as response:
                pr = read_json(response, MAX_RESPONSE)
                if response.status != 200 or pr["number"] != number or pr["state"] != "closed":
                    raise Incomplete
            return
        # For bulk closures, recheck all earlier boundaries in bounded work.
        for index, page in enumerate(pages[:-1]):
            with self.get(base + (f"&page={index + 1}" if index else ""), page) as response:
                check = read_page(key, response, page)
                if check["ids"] != page["ids"] or not check["next"]:
                    raise Incomplete

    def refresh_pages(self, key):
        repo, kind, *target = key.split("/")
        endpoint = f"{repo}/{kind}"
        pulls = kind == "pulls"
        query = ""
        if not pulls:
            if target[0] == "main":
                since = time.strftime("%Y-%m-%dT%H:00:00Z", time.gmtime(self.now - 86400))
                query = "&branch=main&created=%3E%3D" + since
            else:
                # A tracked head stays relevant across the 24h boundary, even
                # for a rerun of an already completed workflow.
                query = "&head_sha=" + target[0]
        entry = self.cache.get(key, {})
        cached = entry["pages"] if entry.get("query") == query else []
        pages, seen = [], set()
        for index in range(MAX_PULL_PAGES if pulls else MAX_RUN_PAGES):
            url = ENDPOINTS[endpoint] + query + (f"&page={index + 1}" if index else "")
            prior = cached[index] if index < len(cached) else None
            with self.get(url, prior) as response:
                page = read_page(endpoint, response, prior)
            page["digest"] = page_digest(key, query, index, page)
            pages.append(page)
            for number in page["ids"]:
                if number in seen:
                    raise Incomplete
                seen.add(number)
            total = pages[0]["total"]
            if page["total"] != total or (total is not None and len(seen) > total):
                raise Incomplete
            if not page["next"] and (total is None or total == len(seen)):
                break
        else:
            raise Incomplete
        if pulls:
            self.confirm_removals(key, pages)
        else:
            unfinished = [row for row in cached_rows(entry)
                          if row["status"] != "completed" and row["id"] not in seen]
            # A large number of individually small head queries must not
            # exhaust the space for the other repo or for delivery receipts.
            others = sum(len(cached_rows(v)) for k, v in self.cache.items()
                         if k != key and k.startswith(endpoint + "/"))
            retained = sum(k.startswith(endpoint + "/") and v["row"]["id"] not in seen
                           for k, v in self.older.items())
            if others + retained + len(unfinished) + len(seen) > MAX_REPO_RUNS:
                raise Incomplete
            for row in unfinished:
                item = f"{endpoint}/{row['id']}"
                self.older[item] = dict(row=row, until=self.now + RERUN_WINDOW)
            for number in seen:
                self.older.pop(f"{endpoint}/{number}", None)
        self.cache[key] = dict(query=query, pages=pages)

    def drop_older(self, key):
        del self.older[key]
        self.failures.pop(key, None)

    def refresh_older(self, key):
        endpoint, number = key.rsplit("/", 1)
        url = ENDPOINTS[endpoint].split("?")[0] + "/" + number
        with self.get(url) as response:
            if response.status != 200:
                raise ValueError("unexpected run response")
            data = read_json(response, MAX_RESPONSE)
        row, = normalize(endpoint, {"workflow_runs": [data]})
        if row["id"] != int(number) or row["head_sha"] != self.older[key]["row"]["head_sha"]:
            raise Incomplete
        self.older[key]["row"] = row

    def refresh_one(self, key):
        failure = self.failures.get(key)
        if failure and failure["retry_at"] > self.now:
            if not self.error:
                self.error = dict(status="incomplete", endpoint=key, incomplete=True, retry_at=failure["retry_at"])
            return
        try:
            if key in self.older:
                self.refresh_older(key)
            else:
                self.refresh_pages(key)
        except StopPolling:
            if "retry_at" not in self.state:
                if key.endswith("/pulls"):
                    self.defer(key, "incomplete", {})
                self.error = self.error or dict(status="incomplete", incomplete=True, endpoint=key)
            raise
        except Incomplete:
            self.defer(key, "incomplete", {})
        except urllib.error.HTTPError as error:
            error.close()
            headers = error.headers or {}
            limited = error.code in (403, 429) or headers.get("X-RateLimit-Remaining") == "0"
            if key in self.older and error.code in (404, 410):
                self.drop_older(key)
                if not limited:
                    return
            self.defer(key, "rate_limited" if limited else "fetch_failed", headers, error.code)
            if limited:
                raise StopPolling
        except (*HTTP_ERRORS, KeyError, TypeError, RecursionError) as error:
            self.defer(key, "fetch_failed", {}, type(error).__name__)
        else:
            self.failures.pop(key, None)

    def refresh_ci(self, targets):
        # Give each repo, main, and retained runs turns even if another
        # queue is hundreds of heads long. Persist only the next key in
        # each queue and rebuild the work list from live targets each poll.
        queues = {}
        cursors = self.state.pop("cursors", {})
        for group, keys in (
            ("joedesk", sorted(k for k in targets if k.startswith("joedesk/") and not k.endswith("/main"))),
            ("main", ["joedesk/runs/main"]),
            ("nixcfg", sorted(k for k in targets if k.startswith("nixcfg/"))),
            ("older", sorted(self.older)),
        ):
            if keys:
                queue = deque(keys)
                if isinstance(cursors, dict) and cursors.get(group) in keys:
                    queue.rotate(-keys.index(cursors[group]))
                queues[group] = queue
        order = deque(queues)
        first = self.state.pop("next_group", None)
        if first in order:
            order.rotate(-order.index(first))
        old_ids = set(self.older)
        while order:
            group = order[0]
            queue = queues[group]
            key = queue[0]
            try:
                if key in targets or key in self.older:
                    self.refresh_one(key)
            except StopPolling:
                self.state["next_group"] = group
                self.state["cursors"] = {name: q[0] for name, q in queues.items() if q}
                raise
            queue.popleft()
            if queue:
                order.rotate(-1)
            else:
                order.popleft()
        # Newly expired unfinished runs can use any remaining requests.
        for key in sorted(self.older.keys() - old_ids):
            try:
                self.refresh_one(key)
            except StopPolling:
                self.state.update(next_group="older", cursors={"older": key})
                raise

    def refresh(self):
        for key, old in list(self.older.items()):
            if old["until"] <= self.now:
                self.drop_older(key)
        if self.state.get("retry_at", 0) > self.now:
            return dict(status="rate_limited", incomplete=True, retry_at=self.state["retry_at"])
        self.state.pop("retry_at", None)
        try:
            for repo in REPOS:
                self.refresh_one(f"{repo}/pulls")
            targets = {"joedesk/runs/main"}
            for repo in REPOS:
                pulls = self.cache.get(f"{repo}/pulls", {})
                targets.update(f"{repo}/runs/{pr['head_sha']}" for pr in cached_rows(pulls))
            for records in (self.cache, self.failures):
                for key in list(records):
                    if "/runs/" in key and key not in targets and key not in self.older:
                        del records[key]

            self.refresh_ci(targets)
        except StopPolling:
            if "retry_at" in self.state:
                self.error = dict(status="rate_limited", incomplete=True, retry_at=self.state["retry_at"])
        if "retry_at" not in self.state:
            self.state.pop("backoff", None)
        self.state["incomplete"] = bool(self.error)
        return self.error


def relevant_state(state):
    result = {key: old["row"] for key, old in state["older_runs"].items()}
    cache = state["endpoints"]
    for repo in REPOS:
        pulls = cached_rows(cache.get(f"{repo}/pulls", {}))
        for pr in sorted(pulls, key=lambda pr: pr["number"]):
            result[f"{repo}/pulls/{pr['number']}"] = pr
        heads = {pr["head_sha"] for pr in pulls}
        if repo == "joedesk":
            heads.add("main")
        for head in sorted(heads):
            for run in cached_rows(cache.get(f"{repo}/runs/{head}", {})):
                if run["head_sha"] == head or (head == "main" and run["main"]):
                    result[f"{repo}/runs/{run['id']}"] = run
    return result


def changes(items, previous):
    # Expiry from the CI lookback alone is not a wake. Removed PRs matter.
    changed = {key for key, value in items.items() if previous.get(key) != value}
    return changed | {key for key in previous.keys() - items.keys() if "/pulls/" in key}


def summary(observed, changed, counts):
    lines = [
        "JoeDesk GitHub state changed",
        f"{counts['pulls']} open PRs, {counts['runs']} tracked runs",
    ]
    entries = []
    for key in sorted(changed - observed.keys()):
        repo, _, number = key.split("/")
        entries.append((1, f"Changed {repo} PR #{number} no longer tracked"))
    for key, row in observed.items():
        repo = key.split("/")[0]
        sha = row["head_sha"][:12]
        failed = False
        if "number" in row:
            detail = f"PR #{row['number']} {sha}" + (" draft" if row["draft"] else "")
        else:
            result = row["conclusion"] or row["status"]
            failed = result in ("failure", "timed_out", "action_required", "startup_failure")
            branch = "main " if row["main"] else ""
            detail = f"CI {row['id']} attempt {row['run_attempt']} {branch}{sha} {result}"
        prefix = "Changed " if key in changed else ""
        priority = (0 if key in changed else 2) + (0 if failed else 1)
        entries.append((priority, f"{prefix}{repo} {detail}"))
    entries.sort(key=lambda entry: entry[0])
    # All fields are validated ASCII. Leave room for a complete omission line.
    remaining = MAX_BODY - len("\n".join(lines))
    for i, (_, line) in enumerate(entries):
        omitted = len(entries) - i
        footer = f"\n{omitted} items omitted"
        if len(line) + 1 + (len(footer) if omitted > 1 else 0) > remaining:
            lines.append(footer[1:])
            break
        lines.append(line)
        remaining -= len(line) + 1
    return "\n".join(lines)


def deliver(recipient, ticket, body, key):
    # TCP must durably deduplicate this header and return the original receipt
    # on retries before OPS enables the route. Its JSON schema is closed.
    request = urllib.request.Request(
        MAILBOX, data=encode({"to": recipient, "ticket": ticket, "body": body}),
        headers={"Content-Type": "application/json", "Idempotency-Key": key}, method="POST"
    )
    with HTTP.open(request, timeout=TIMEOUT) as response:
        if response.status != 201:
            raise ValueError("unexpected mailbox status")
        receipt = read_json(response, 4096)
        if not isinstance(receipt, dict) or not re.fullmatch(r"[0-9]{13}-[a-f0-9]{32}", receipt.get("id", "")):
            raise ValueError("invalid mailbox receipt")


def notify(state, state_file, mailbox, recipient, ticket, interval, observed, changed, counts):
    destination = f"{mailbox}|{recipient}|{ticket}"
    delivered = state["delivered"]
    prior = delivered.get(destination)
    attempt = state["attempts"].get(destination)
    current, items = state["observed_digest"], state["observed_items"]
    queued = state.pop("pending_delivery", None)

    # Coalesce *behind* an ambiguous POST. Even a reversion to the last
    # receipt is a change relative to the payload which might have arrived.
    base = attempt or prior
    if base:
        changed = changes(items, base["items"])
    elif counts["pulls"] or changed:
        changed.update(items)
    elif queued and queued["digest"] == current and valid_delivery(queued, destination, None):
        state["pending_delivery"] = queued
    changed.difference_update(items.keys() - observed.keys())
    if changed:
        body = summary(observed, changed, counts)
        state["pending_delivery"] = dict(destination=destination, digest=current, body=body,
                                         key=delivery_key(destination, current, body, base))
    if not attempt and "pending_delivery" not in state:
        return dict(status="unchanged")

    now = int(time.time())
    last = max(state["last_attempt"].get(destination, 0), prior["at"] if prior else 0)
    if last and now < last + interval:
        return dict(status="coalesced", delivered=False, digest=current, **counts)

    if not attempt:
        attempt = dict(state.pop("pending_delivery"), items=items)
        state["attempts"][destination] = attempt
    state["last_attempt"][destination] = now
    save_state(state_file, state)
    try:
        deliver(recipient, ticket, attempt["body"], attempt["key"])
    except urllib.error.HTTPError as error:
        error.close()
        return dict(status="mailbox_failed", code=error.code)
    except (*HTTP_ERRORS, TypeError, RecursionError) as error:
        return dict(status="mailbox_failed", error=type(error).__name__)

    del state["attempts"][destination]
    # Receipts describe exactly the snapshot acknowledged by the mailbox.
    delivered[destination] = dict(digest=attempt["digest"], key=attempt["key"],
                                  at=int(time.time()), items=attempt["items"])
    if len(delivered) > 2:
        removable = delivered.keys() - state["attempts"].keys() - {destination}
        if removable:
            del delivered[min(removable, key=lambda dest: delivered[dest]["at"])]
    pulls = sum("/pulls/" in key for key in attempt["items"])
    return dict(status="changed", delivered=True, digest=attempt["digest"],
                pulls=pulls, runs=len(attempt["items"]) - pulls)


def poll(state, state_file, mailbox, recipient, ticket, interval):
    corrupt = state.pop("fresh_baseline", False)
    error = Poller(state).bounded_refresh()
    # Even when GitHub stops us early, completed snapshots can still notify.
    observed = relevant_state(state)
    items = {key: digest(row)[:32] for key, row in observed.items()}
    for repo in REPOS:
        # If refetching a damaged page also failed, keep old fingerprints
        # until recovery. New rows from other endpoints still take priority.
        pages = state["endpoints"].get(f"{repo}/pulls", {}).get("pages", [])
        missing_prs = not pages or not all(pages)
        missing_runs = any(k.startswith(f"{repo}/runs/") and not all(v["pages"])
                           for k, v in state["endpoints"].items())
        if missing_prs or missing_runs:
            prefix = repo + ("/" if missing_prs else "/runs/")
            for key, fingerprint in state["observed_items"].items():
                if key.startswith(prefix):
                    items.setdefault(key, fingerprint)
    pulls = sum("/pulls/" in key for key in items)
    counts = dict(pulls=pulls, runs=len(items) - pulls)
    first = state["observed_digest"] is None
    changed = changes(items, state["observed_items"])
    if first and error and not items:
        return error
    state.update(observed_digest=digest(items), observed_items=items)
    if corrupt or (first and not pulls):
        return error or dict(status="baseline")
    if mailbox:
        event = notify(state, state_file, mailbox, recipient, ticket, interval, observed, changed, counts)
    elif changed:
        event = dict(status="changed", delivered=False, summary=summary(observed, changed, counts))
    else:
        event = dict(status="unchanged")
    if error:
        if event["status"] == "unchanged":
            return error
        event["incomplete"] = True
    return event


def main(state_file=STATE_FILE):
    mailbox = os.getenv("JD_WATCHER_MAILBOX_URL", "")
    recipient = os.getenv("JD_WATCHER_MAILBOX_TO", "amy")
    ticket = os.getenv("JD_WATCHER_TICKET", "JOED-149")
    interval = os.getenv("JD_WATCHER_MIN_INTERVAL_SEC", str(DEFAULT_INTERVAL))
    if (
        not re.fullmatch(r"[1-9][0-9]{0,4}", interval)
        or int(interval) > 86400
        or mailbox not in ("", MAILBOX)
        or recipient not in ("amy", "ops")
        or not re.fullmatch(r"[A-Z][A-Z0-9]{1,9}-[0-9]{1,6}", ticket)
    ):
        log("invalid_config")
        return 1
    try:
        directory = os.open(state_file.parent, os.O_DIRECTORY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            clean_temps(state_file.parent)
            state = load_state(state_file)
            event = poll(state, state_file, mailbox, recipient, ticket, int(interval))
            save_state(state_file, state)
        finally:
            os.close(directory)
    except (OSError, ValueError) as error:
        log("state_error", error=type(error).__name__)
        return 1
    log(**event)
    return 0


if __name__ == "__main__":
    sys.exit(main())
