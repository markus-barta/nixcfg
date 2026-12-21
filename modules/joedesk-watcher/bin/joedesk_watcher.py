"""One anonymous JoeDesk GitHub poll. Only the optional local mailbox can receive a POST."""

from email.utils import parsedate_to_datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import urllib.request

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
MAX_PAGES = 3  # At most 12 anonymous requests per poll, including conditional GETs.
MAX_RETRY = 6 * 3600
MAX_BACKOFF = 3600
DEFAULT_INTERVAL = 3600
TIMEOUT = 15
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
        # Keep all runs in the endpoint cache. A new PR head can match an
        # existing run even when GitHub returns 304 for the runs endpoint.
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


def open_page(url, cached):
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "nixcfg-joedesk-watcher/1",
    }
    if cached and cached["etag"]:
        headers["If-None-Match"] = cached["etag"]
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        return HTTP.open(request, timeout=TIMEOUT)
    except urllib.error.HTTPError as error:
        # urllib reports 304 as an HTTPError.
        if error.code == 304 and "If-None-Match" in headers:
            return error
        raise


def read_page(endpoint, response, cached):
    if response.status == 304:
        return cached
    if response.status != 200:
        raise ValueError("unexpected GitHub response")
    data = read_json(response, MAX_RESPONSE)
    rows = normalize(endpoint, data)
    total = data.get("total_count") if endpoint.endswith("/runs") else None
    if total is not None and (type(total) is not int or total < 0):
        raise ValueError("invalid run count")
    etag = response.headers.get("ETag")
    # A Link is only a continuation signal. Never fetch a server-supplied URL.
    more = bool(re.search(r'\brel\s*=\s*"?next\b', response.headers.get("Link", ""), re.I))
    return {"etag": etag if valid_etag(etag) else None, "snapshot": rows, "next": more, "total": total}


def validate_items(items):
    for key, value in items.items():
        if not re.fullmatch(r"(joedesk|nixcfg)/(pulls|runs)/[0-9]{1,20}", key):
            raise ValueError("invalid item")
        if not re.fullmatch(r"[0-9a-f]{32}", value):
            raise ValueError("invalid fingerprint")


def delivery_key(destination, current, body, prior):
    # Chaining the last successful key lets A -> B -> A wake again.
    return digest([destination, current, body, prior["key"] if prior else None])


def load_state(path):
    empty = {"endpoints": {}, "observed_digest": None, "observed_items": {}, "delivered": {}}
    try:
        with path.open("rb") as stream:
            state = read_json(stream, MAX_STATE)
        # A legacy last_notified_digest could be log-only. Re-fetch its
        # single-page caches, which also lack workflow attempt numbers.
        if "last_notified_digest" in state and "observed_digest" not in state:
            state = {**empty, "retry_at": state.get("retry_at", 0)}
        now = int(time.time())
        if state["observed_digest"] is not None and not re.fullmatch(r"[0-9a-f]{64}", state["observed_digest"]):
            raise ValueError("invalid digest")
        validate_items(state["observed_items"])
        for receipt in state["delivered"].values():
            if not all(re.fullmatch(r"[0-9a-f]{64}", receipt[k]) for k in ("digest", "key")):
                raise ValueError("invalid receipt")
            validate_items(receipt["items"])
            if type(receipt["at"]) is not int or not 0 <= receipt["at"] <= now:
                receipt["at"] = 0
        if "pending_delivery" in state:
            pending = state["pending_delivery"]
            destination = pending["destination"]
            body = pending["body"]
            prior = state["delivered"].get(destination)
            if (
                not isinstance(destination, str)
                or pending["digest"] != state["observed_digest"]
                or not 0 < len(body) <= MAX_BODY
                or not re.fullmatch(r"[ -~\n]+", body)
                or pending["key"] != delivery_key(destination, pending["digest"], body, prior)
            ):
                raise ValueError("invalid pending delivery")
            if type(pending["attempted_at"]) is not int or not 0 <= pending["attempted_at"] <= now:
                pending["attempted_at"] = 0
        retry = state.get("retry_at", 0)
        if type(retry) is not int or not 0 <= retry <= now + MAX_RETRY:
            state.pop("retry_at", None)
        backoff = state.get("backoff", 0)
        if type(backoff) is not int or not 0 <= backoff <= MAX_BACKOFF:
            state.pop("backoff", None)
        for key, entry in state["endpoints"].items():
            if key not in ENDPOINTS or not 1 <= len(entry["pages"]) <= MAX_PAGES:
                raise ValueError("invalid cache entry")
            for page in entry["pages"]:
                if page["etag"] is not None and not valid_etag(page["etag"]):
                    raise ValueError("invalid ETag")
                if type(page["next"]) is not bool or (page["total"] is not None and type(page["total"]) is not int):
                    raise ValueError("invalid pagination")
                validate_snapshot(key, page["snapshot"])
        return state
    except FileNotFoundError:
        return empty
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        log("invalid_state")
        return empty


def save_state(path, state):
    data = encode(state)
    if len(data) > MAX_STATE:
        raise ValueError("state too large")
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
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


def defer(state, endpoint, code, headers):
    now = int(time.time())
    backoff = min(MAX_BACKOFF, max(60, 2 * state.get("backoff", 0)))
    retry = max(now + backoff, retry_deadline(headers, now))
    state.update(backoff=backoff, retry_at=retry)
    limited = code in (403, 429) or headers.get("X-RateLimit-Remaining") == "0"
    return dict(status="rate_limited" if limited else "fetch_failed", endpoint=endpoint,
                code=code, incomplete=True, retry_at=retry)


def refresh(state):
    now = int(time.time())
    if state.get("retry_at", 0) > now:
        return dict(status="rate_limited", incomplete=True, retry_at=state["retry_at"])
    state.pop("retry_at", None)
    state["incomplete"] = True
    cache = state["endpoints"]
    # Bound history as well as requests. Round down to the hour so conditional
    # requests can reuse exactly the same recent-run query between polls.
    since = time.strftime("%Y-%m-%dT%H:00:00Z", time.gmtime(now - 86400))
    for endpoint, base in ENDPOINTS.items():
        pulls = endpoint.endswith("/pulls")
        query = "" if pulls else "&created=%3E%3D" + since
        entry = cache.get(endpoint, {})
        cached = entry["pages"] if entry.get("query") == query else []
        pages = []
        seen = set()
        for index in range(MAX_PAGES):
            url = base + query + (f"&page={index + 1}" if index else "")
            prior = cached[index] if index < len(cached) else None
            try:
                with open_page(url, prior) as response:
                    # Even a successful anonymous GET or 304 can use the last request.
                    if response.headers.get("X-RateLimit-Remaining") == "0":
                        return defer(state, endpoint, response.status, response.headers)
                    page = read_page(endpoint, response, prior)
            except urllib.error.HTTPError as error:
                error.close()
                return defer(state, endpoint, error.code, error.headers or {})
            except (*HTTP_ERRORS, KeyError, TypeError, RecursionError) as error:
                return defer(state, endpoint, type(error).__name__, {})
            pages.append(page)
            # Duplicate rows or shifting totals indicate a page boundary moved
            # while we read it. Keep the prior complete cache for this endpoint.
            for row in page["snapshot"]:
                number = row["number" if pulls else "id"]
                if number in seen:
                    return dict(status="incomplete", incomplete=True, endpoint=endpoint)
                seen.add(number)
            total = pages[0]["total"]
            if page["total"] != total or (total is not None and len(seen) > total):
                return dict(status="incomplete", incomplete=True, endpoint=endpoint)
            if not page["next"] and (total is None or total == len(seen)):
                break
        else:
            return dict(status="incomplete", incomplete=True, endpoint=endpoint)
        cache[endpoint] = {"query": query, "pages": pages}
    state["incomplete"] = False
    state.pop("backoff", None)


def relevant_state(cache):
    def rows(endpoint):
        return [row for page in cache[endpoint]["pages"] for row in page["snapshot"]]

    result = {}
    for repo in REPOS:
        pulls = rows(f"{repo}/pulls")
        heads = {pr["head_sha"] for pr in pulls}
        runs = [
            run for run in rows(f"{repo}/runs")
            if run["head_sha"] in heads or (repo == "joedesk" and run["main"])
        ]
        for pr in sorted(pulls, key=lambda pr: pr["number"]):
            result[f"{repo}/pulls/{pr['number']}"] = pr
        for run in sorted(runs, key=lambda run: run["id"], reverse=True):
            result[f"{repo}/runs/{run['id']}"] = run
    return result


def changes(items, previous):
    # Expiry from the CI lookback alone is not a wake. Removed PRs matter.
    changed = {key for key, value in items.items() if previous.get(key) != value}
    return changed | {key for key in previous.keys() - items.keys() if "/pulls/" in key}


def summary(observed, changed, counts):
    lines = [
        "JoeDesk GitHub state changed",
        f"{counts['pulls']} open PRs, {counts['runs']} recent runs",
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


def poll(state, state_file, mailbox, recipient, ticket, interval):
    error = refresh(state)
    if error:
        return error

    observed = relevant_state(state["endpoints"])
    current = digest(observed)
    # Compact per-item fingerprints support diffs against the last successful
    # delivery even across partial polls and several coalesced changes.
    items = {key: digest(row)[:32] for key, row in observed.items()}
    pulls = sum("number" in row for row in observed.values())
    counts = dict(pulls=pulls, runs=len(observed) - pulls)
    first = state["observed_digest"] is None
    changed = changes(items, state["observed_items"])
    state.update(observed_digest=current, observed_items=items)
    pending = state.pop("pending_delivery", None)
    if first and not pulls:
        return dict(status="baseline")
    if not mailbox:
        if not changed:
            return dict(status="unchanged")
        return dict(status="changed", delivered=False, summary=summary(observed, changed, counts))

    destination = f"{mailbox}|{recipient}|{ticket}"
    delivered = state["delivered"]
    prior = delivered.get(destination)
    if pending and pending["destination"] != destination:
        pending = None
    if prior:
        changed = changes(items, prior["items"])
        if prior["digest"] == current or not changed:
            return dict(status="unchanged")
    elif not pulls and not changed and not pending:
        return dict(status="unchanged")
    else:
        changed = set(items) | changed

    # Replace queued changes with the latest complete state. For retries keep
    # exactly the same payload even if the previous observation has advanced.
    last_post = pending["attempted_at"] if pending else 0
    if not pending or pending["digest"] != current:
        body = summary(observed, changed, counts)
        pending = dict(destination=destination, digest=current, body=body, attempted_at=last_post,
                       key=delivery_key(destination, current, body, prior))
    state["pending_delivery"] = pending
    now = int(time.time())
    if (prior and now < prior["at"] + interval) or (last_post and now < last_post + interval):
        return dict(status="coalesced", delivered=False, digest=current, **counts)

    pending["attempted_at"] = now
    save_state(state_file, state)
    try:
        deliver(recipient, ticket, pending["body"], pending["key"])
    except urllib.error.HTTPError as error:
        error.close()
        return dict(status="mailbox_failed", code=error.code)
    except (*HTTP_ERRORS, TypeError, RecursionError) as error:
        return dict(status="mailbox_failed", error=type(error).__name__)

    state.pop("pending_delivery")
    # Keep a bounded history for the two supported routes.
    if not prior and len(delivered) >= 2:
        del delivered[min(delivered, key=lambda dest: delivered[dest]["at"])]
    delivered[destination] = dict(digest=current, key=pending["key"], at=int(time.time()), items=items)
    return dict(status="changed", delivered=True, digest=current, **counts)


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
        state = load_state(state_file)
        event = poll(state, state_file, mailbox, recipient, ticket, int(interval))
        save_state(state_file, state)
    except (OSError, ValueError) as error:
        log("state_error", error=type(error).__name__)
        return 1
    log(**event)
    return 0


if __name__ == "__main__":
    sys.exit(main())
