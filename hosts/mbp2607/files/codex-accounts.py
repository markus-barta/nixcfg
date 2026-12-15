"""Read Codex usage or pick a launcher with ordinary usage available."""

import argparse
import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys


TIMEOUT = 45
NAMES = ("agentone", "markus", "admin")


async def exchange(proc):
    async def send(method, params=None, request_id=None):
        message = {"jsonrpc": "2.0", "method": method}
        if request_id is not None:
            message.update(id=request_id, params=params)
        proc.stdin.write(json.dumps(message).encode() + b"\n")
        await proc.stdin.drain()
        if request_id is None:
            return
        while line := await proc.stdout.readline():
            reply = json.loads(line)
            if "method" in reply or reply.get("id") != request_id:
                continue
            if "error" in reply or not isinstance(reply.get("result"), dict):
                raise ValueError
            return reply["result"]
        raise EOFError

    client = {"name": "codex-accounts", "version": "1"}
    await send("initialize", {"clientInfo": client}, 1)
    await send("initialized")
    info = await send("account/read", {"refreshToken": False}, 2)
    usage = await send("account/rateLimits/read", {}, 3)
    return project(info["account"], usage)


def short_text(value, pattern):
    if isinstance(value, str) and len(value) <= 40 and re.fullmatch(
        pattern, value, re.ASCII
    ):
        return value


def project(account, usage):
    # Allowlist scalars only. Never pass through RPC objects or diagnostics.
    if not isinstance(account, dict):
        raise ValueError
    limits = usage["rateLimits"]
    primary = limits.get("primary") or {}
    credits = (limits.get("credits") or {}).get("hasCredits")
    allowed = usage["ordinaryUsageAllowed"]
    if type(allowed) is not bool:
        raise ValueError
    used = primary.get("usedPercent")
    reset = primary.get("resetsAt")
    plan = limits.get("planType") or account.get("planType")
    return {
        "email": short_text(account.get("email"), r"[\w.+%-]+@[\w.-]+"),
        "plan": short_text(plan, r"[a-zA-Z][a-zA-Z0-9_-]*"),
        "usedPercent": used if type(used) in (int, float)
        and 0 <= used <= 100 else None,
        "resetsAt": datetime.fromtimestamp(reset).strftime("%Y-%m-%d %H:%M")
        if type(reset) is int else None,
        "ordinaryUsageAllowed": allowed,
        "hasCredits": credits if type(credits) is bool else None,
    }


async def read_home(name, home):
    try:
        proc = await asyncio.create_subprocess_exec(
            "codex", "app-server",
            env=dict(os.environ, CODEX_HOME=str(home)),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            fields = await asyncio.wait_for(exchange(proc), TIMEOUT)
            return {"name": name, **fields}
        finally:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 1)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
    except asyncio.TimeoutError:
        return {"name": name, "error": "timed out"}
    except (OSError, EOFError, ValueError, TypeError, KeyError,
            AttributeError, OverflowError, RecursionError):
        return {"name": name, "error": "read failed"}


def table(rows):
    lines = [("name", "email", "plan", "used", "reset (local)",
              "ordinaryUsageAllowed", "hasCredits")]
    for row in rows:
        used = row.get("usedPercent")
        email = ("error: " + row["error"] if "error" in row
                 else row["email"] or "-")
        lines.append((
            row["name"], email, row.get("plan") or "-",
            "-" if used is None else f"{used}%", row.get("resetsAt") or "-",
            *("-" if row.get(key) is None else str(row[key]).lower()
              for key in ("ordinaryUsageAllowed", "hasCredits")),
        ))
    widths = [max(map(len, column)) for column in zip(*lines)]
    for line in lines:
        print("  ".join(s.ljust(w) for s, w in zip(line, widths)).rstrip())


async def main():
    pick = Path(sys.argv[0]).name == "codex-pick"
    parser = argparse.ArgumentParser(description=__doc__)
    if pick:
        parser.add_argument("--home", action="store_true",
                            help="print CODEX_HOME instead of the launcher")
    else:
        parser.add_argument("--json", action="store_true",
                            help="print status rows as JSON")
    args = parser.parse_args()
    base = Path.home() / ".local/share/inspr/codex"
    homes = {name: base / name for name in NAMES}
    if not pick:
        homes["default"] = Path.home() / ".codex"
    rows = await asyncio.gather(*(read_home(n, h) for n, h in homes.items()))
    if pick:
        for row in rows:
            if row.get("ordinaryUsageAllowed") is True:
                name = row["name"]
                print(homes[name] if args.home else f"codex-{name}")
                return 0
        print("codex-pick: no named home confirmed ordinary usage available",
              file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(rows))
    else:
        table(rows)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
