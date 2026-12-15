#!/usr/bin/env python3
"""Synthetic stdio server. Reject anything outside the read-only protocol."""

import json
import os
from pathlib import Path
import sys
import time


assert sys.argv[1:] == ["app-server"]
states = json.loads(os.environ["FIXTURE_STATES"])
home = Path(os.environ["CODEX_HOME"])
name = "default" if home == Path.home() / ".codex" else home.name
if name != "default":
    assert home == Path.home() / ".local/share/inspr/codex" / name
log = Path("calls-" + name)
log.touch()
# A sequential reader would time out before all expected homes start.
while not all(Path("calls-" + key).exists() for key in states):
    time.sleep(0.01)
state = states[name]
marker = "OMIT_ME"
print(marker, file=sys.stderr)


def receive(method):
    request = json.loads(input())
    with log.open("a") as output:
        print(request["method"], file=output)
    assert request["method"] == method
    return request


def reply(request, **fields):
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], **fields}), flush=True)


reply(receive("initialize"), result={})
assert "id" not in receive("initialized")
request = receive("account/read")
assert request["params"]["refreshToken"] is False
email = ("x" * 50 if name == "agentone" else "fixture") + chr(64) + "example.invalid"
account = {"email": email, "accountId": marker, "planType": "free"}
for key in ("auth", "Token", "secret", "apiKey", "cookie", "session", "jwt", "password"):
    account[key] = marker
print(json.dumps({"method": "notice", "params": {"message": marker}}))
reply(request, result={"account": account})
request = receive("account/rateLimits/read")
assert request["params"] == {}
if state == "timeout":
    sys.stdout.write('{"partial":')
    sys.stdout.flush()
    time.sleep(30)
elif state == "error":
    reply(request, error={"message": marker})
else:
    usage = {
        "ordinaryUsageAllowed": state,
        "rateLimitResetCredits": {"available": 3},
        "rateLimits": {
            "planType": "p" * 41 if name == "agentone" else "plus",
            "primary": {"usedPercent": 25 if state is True else 100, "resetsAt": 1700000000},
            "credits": {"hasCredits": state is not True, "balance": marker},
        },
    }
    reply(request, result=usage)
for line in sys.stdin:
    with log.open("a") as output:
        print("unexpected request", file=output)
