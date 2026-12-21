"""One anonymous JoeDesk GitHub poll. Only the optional local mailbox can receive a POST."""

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
MAX_RESPONSE = 2 * 1024 * 1024
MAX_STATE = 256 * 1024
MAX_BODY = 3500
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
            title = row["title"]
            if not isinstance(row["draft"], bool) or not isinstance(title, str) or len(title) > 256:
                raise ValueError("invalid pull request")
            title.encode("utf-8")
        else:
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
        rows = [
            {
                "number": pr["number"],
                "head_sha": pr["head"]["sha"],
                "draft": pr["draft"],
                "title": pr["title"],
            }
            for pr in data
            if endpoint == "joedesk/pulls"
            or re.search(r"joedesk|(?<![a-z])joed(?![a-z])", pr["head"]["ref"] + " " + pr["title"], re.I)
        ]
    else:
        # Keep all runs in the endpoint cache. A new PR head can match an
        # existing run even when GitHub returns 304 for the runs endpoint.
        runs = data["workflow_runs"]
        if not isinstance(runs, list) or len(runs) > 30:
            raise ValueError("invalid workflow runs")
        rows = [
            {
                "id": run["id"],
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


def fetch(endpoint, cached):
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "nixcfg-joedesk-watcher/1",
    }
    if cached and cached["etag"]:
        headers["If-None-Match"] = cached["etag"]
    request = urllib.request.Request(ENDPOINTS[endpoint], headers=headers, method="GET")
    try:
        response = HTTP.open(request, timeout=TIMEOUT)
    except urllib.error.HTTPError as error:
        # urllib reports 304 as an HTTPError.
        if error.code == 304 and "If-None-Match" in headers:
            error.close()
            return cached
        raise
    with response:
        if response.status != 200:
            raise ValueError("unexpected GitHub response")
        rows = normalize(endpoint, read_json(response, MAX_RESPONSE))
        etag = response.headers.get("ETag")
        return {"etag": etag if valid_etag(etag) else None, "snapshot": rows}


def load_state(path):
    empty = {"endpoints": {}, "last_notified_digest": None}
    try:
        with path.open("rb") as stream:
            state = read_json(stream, MAX_STATE)
        digest = state["last_notified_digest"]
        if digest is not None and not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("invalid digest")
        if type(state.get("retry_at", 0)) is not int:
            raise ValueError("invalid retry time")
        for key, entry in state["endpoints"].items():
            if key not in ENDPOINTS or (entry["etag"] is not None and not valid_etag(entry["etag"])):
                raise ValueError("invalid cache entry")
            validate_snapshot(key, entry["snapshot"])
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
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def relevant_state(cache):
    result = {}
    for repo in REPOS:
        pulls = cache[f"{repo}/pulls"]["snapshot"]
        heads = {pr["head_sha"] for pr in pulls}
        runs = [
            run for run in cache[f"{repo}/runs"]["snapshot"]
            if run["head_sha"] in heads or (repo == "joedesk" and run["main"])
        ]
        result[repo] = {
            "pulls": sorted(pulls, key=lambda pr: pr["number"]),
            "runs": sorted(runs, key=lambda run: run["id"]),
        }
    return result


def summary(observed):
    # Include titles in the digest, but keep untrusted free text out of wakes and logs.
    lines = ["JoeDesk GitHub state changed"]
    for repo, data in observed.items():
        lines.append(f"{repo} ({len(data['pulls'])} open PRs, {len(data['runs'])} recent runs)")
        for pr in data["pulls"]:
            draft = " draft" if pr["draft"] else ""
            lines.append(f"PR #{pr['number']} {pr['head_sha'][:12]}{draft}")
        for run in reversed(data["runs"]):
            branch = "main " if run["main"] else ""
            result = run["conclusion"] or run["status"]
            lines.append(f"CI {run['id']} {branch}{run['head_sha'][:12]} {result}")
    return "\n".join(lines)[:MAX_BODY]


def deliver(recipient, ticket, body):
    payload = encode({"to": recipient, "ticket": ticket, "body": body})
    request = urllib.request.Request(
        MAILBOX, data=payload, headers={"Content-Type": "application/json"}, method="POST"
    )
    with HTTP.open(request, timeout=TIMEOUT) as response:
        if not 200 <= response.status < 300:
            raise ValueError("unexpected mailbox response")


def retry_time(error):
    remaining = error.headers.get("X-RateLimit-Remaining")
    delay = error.headers.get("Retry-After", "")
    if error.code != 429 and not (error.code == 403 and (remaining == "0" or delay)):
        return None
    reset = error.headers.get("X-RateLimit-Reset", "") if remaining == "0" else ""
    seconds = int(delay) if re.fullmatch("[0-9]{1,9}", delay) else 60
    retry_at = int(reset) if re.fullmatch("[0-9]{1,10}", reset) else 0
    return max(retry_at, int(time.time()) + seconds)


def poll(state, mailbox, recipient, ticket):
    if state.get("retry_at", 0) > time.time():
        return dict(status="rate_limited", retry_at=state["retry_at"])
    state.pop("retry_at", None)
    cache = state["endpoints"]
    failures = {}
    for endpoint in ENDPOINTS:
        try:
            cache[endpoint] = fetch(endpoint, cache.get(endpoint))
        except urllib.error.HTTPError as error:
            error.close()
            retry_at = retry_time(error)
            if retry_at is not None:
                state["retry_at"] = retry_at
                return dict(status="rate_limited", endpoint=endpoint, code=error.code, retry_at=retry_at)
            failures[endpoint] = error.code
        except (*HTTP_ERRORS, KeyError, TypeError, RecursionError) as error:
            failures[endpoint] = type(error).__name__
    if failures:
        return dict(status="fetch_failed", failures=failures)

    observed = relevant_state(cache)
    digest = hashlib.sha256(encode(observed)).hexdigest()
    previous = state["last_notified_digest"]
    if previous == digest:
        return dict(status="unchanged")
    if previous is None and not any(data["pulls"] for data in observed.values()):
        event = dict(status="baseline")
    else:
        body = summary(observed)
        if mailbox:
            try:
                deliver(recipient, ticket, body)
            except urllib.error.HTTPError as error:
                error.close()
                return dict(status="mailbox_failed", code=error.code)
            except HTTP_ERRORS as error:
                return dict(status="mailbox_failed", error=type(error).__name__)
        event = dict(status="changed", summary=body, delivered=bool(mailbox))
    state["last_notified_digest"] = digest
    return event


def main():
    mailbox = os.getenv("JD_WATCHER_MAILBOX_URL", "")
    recipient = os.getenv("JD_WATCHER_MAILBOX_TO", "amy")
    ticket = os.getenv("JD_WATCHER_TICKET", "JOED-149")
    if (
        mailbox not in ("", MAILBOX)
        or recipient not in ("amy", "ops")
        or not re.fullmatch(r"[A-Z][A-Z0-9]{1,9}-[0-9]{1,6}", ticket)
    ):
        log("invalid_config")
        return 1
    path = Path(os.getenv("JD_WATCHER_STATE_FILE", "/var/lib/joedesk-watcher/state.json"))
    try:
        state = load_state(path)
        event = poll(state, mailbox, recipient, ticket)
        save_state(path, state)
    except (OSError, ValueError) as error:
        log("state_error", error=type(error).__name__)
        return 1
    log(**event)
    return 0


if __name__ == "__main__":
    sys.exit(main())
