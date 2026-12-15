#!/usr/bin/env python3
"""Synthetic stdio server. Reject anything outside the read-only protocol."""

import json
import os
from pathlib import Path
import signal
import sys
import time


NAMES = ("agentone", "markus", "admin", "default")


def expected_home(name):
    if name == "default":
        return Path.home() / ".codex"
    return Path.home() / ".local/share/inspr/codex" / name


assert sys.argv[1:] == ["app-server"]
states = json.loads(os.environ["FIXTURE_STATES"])
# Environment values can select a fixture, never supply a filename.
name = next(n for n in NAMES if str(expected_home(n)) == os.environ["CODEX_HOME"])
expected = [n for n in NAMES if n in states]
log = Path("calls-" + name)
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
# Arm the handlers before the parent sees the readiness marker.
if state == "stubborn-timeout":
    signal.signal(signal.SIGINT, signal.SIG_IGN)
if state in ("stubborn", "stubborn-timeout"):
    signal.signal(signal.SIGTERM, lambda *_: Path("term-" + name).touch())
# Hold replies until every parallel read is in flight, even for an early pick.
starting = Path("starting-" + name)
starting.write_text(str(os.getpid()))
starting.rename("pid-" + name)
while not all(Path("pid-" + n).exists() for n in expected):
    time.sleep(0.01)
if state == "slow-allowed":
    time.sleep(0.2)  # Let a lower-priority home qualify first.
    state = True
if state in ("timeout", "stubborn-timeout"):
    sys.stdout.write('{"partial":')
    sys.stdout.flush()
    time.sleep(30)  # Ignore stdin EOF.
elif state == "stubborn":
    reply(request, error={"message": marker})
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
    if name == "markus":
        usage["rateLimits"]["secondary"] = {
            "usedPercent": 100, "resetsAt": 1700086400, "private": marker,
        }
    reply(request, result=usage)
for line in sys.stdin:
    with log.open("a") as output:
        print("unexpected request", file=output)
