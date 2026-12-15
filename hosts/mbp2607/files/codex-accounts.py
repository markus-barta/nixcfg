"""Read Codex usage or pick a launcher with ordinary usage available."""

import sys

# Cover startup until the event loop takes over and can reap children.
try:
    import signal
    if __name__ == "__main__":
        signal.signal(signal.SIGINT, lambda *_: sys.exit(130))
except KeyboardInterrupt:
    sys.exit(130)

import argparse
import asyncio
from contextlib import suppress
from datetime import datetime
import json
import os
from pathlib import Path
import re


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


def window_fields(window):
    used = window.get("usedPercent")
    reset = window.get("resetsAt")
    local = None
    if type(reset) is int:
        with suppress(OSError, OverflowError, ValueError):
            local = datetime.fromtimestamp(reset).strftime("%Y-%m-%d %H:%M")
    return {
        "usedPercent": used if type(used) in (int, float)
        and 0 <= used <= 100 else None,
        "resetsAt": local,
    }


def project(account, usage):
    # Allowlist scalars only. Never pass through RPC objects or diagnostics.
    if not isinstance(account, dict):
        raise ValueError
    limits = usage["rateLimits"]
    secondary = limits.get("secondary")
    credits = (limits.get("credits") or {}).get("hasCredits")
    allowed = usage["ordinaryUsageAllowed"]
    if type(allowed) is not bool:
        raise ValueError
    plan = limits.get("planType") or account.get("planType")
    fields = {
        "email": short_text(account.get("email"), r"[\w.+%-]+@[\w.-]+"),
        "plan": short_text(plan, r"[a-zA-Z][a-zA-Z0-9_-]*"),
        **window_fields(limits.get("primary") or {}),
        "ordinaryUsageAllowed": allowed,
        "hasCredits": credits if type(credits) is bool else None,
    }
    if isinstance(secondary, dict):
        fields["secondary"] = window_fields(secondary)
    return fields


def spawn(home):
    return asyncio.create_subprocess_exec(
        "codex", "app-server",
        env=dict(os.environ, CODEX_HOME=str(home)),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )


async def shutdown(child):
    try:
        proc = await child
    except OSError:
        return  # Spawn failed. There is no child to reap.
    with suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), 2)
    except asyncio.TimeoutError:
        with suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()


async def reap_all(children):
    # Finish every reap before propagating cancellation or a cleanup error.
    cleanup = asyncio.gather(*(shutdown(child) for child in children),
                             return_exceptions=True)
    cancelled = False
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    for result in cleanup.result():
        if isinstance(result, BaseException):
            raise result


async def read_home(name, child, stop):
    try:
        # A cancelled reader must not lose a spawn still in progress.
        proc = await asyncio.shield(child)
        rpc = asyncio.create_task(exchange(proc))
        try:
            done, _ = await asyncio.wait(
                (rpc, stop), timeout=TIMEOUT,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if rpc not in done:
                return {"name": name, "error": "timed out"}
            return {"name": name, **rpc.result()}
        finally:
            rpc.cancel()
            proc.stdin.close()
            await asyncio.gather(rpc, return_exceptions=True)
    except (OSError, EOFError, ValueError, TypeError, KeyError,
            AttributeError, OverflowError, RecursionError):
        return {"name": name, "error": "read failed"}


def window_columns(window):
    used = window.get("usedPercent")
    return ("-" if used is None else f"{used}%", window.get("resetsAt") or "-")


def table(rows):
    lines = [("name", "email", "plan", "primary", "reset (local)",
              "secondary", "reset (local)",
              "ordinaryUsageAllowed", "hasCredits")]
    for row in rows:
        email = ("error: " + row["error"] if "error" in row
                 else row["email"] or "-")
        lines.append((
            row["name"], email, row.get("plan") or "-",
            *window_columns(row), *window_columns(row.get("secondary", {})),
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
    loop = asyncio.get_running_loop()
    stop = loop.create_future()

    def interrupt(sig):
        if not stop.done():
            stop.set_result(sig)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        loop.add_signal_handler(sig, interrupt, sig)

    rows = []
    choice = None
    children = {}
    try:
        # Own the spawns outside the group so even an abort can reap them.
        for name, home in homes.items():
            children[name] = asyncio.create_task(spawn(home))
        async with asyncio.TaskGroup() as group:
            reads = [group.create_task(read_home(n, child, stop))
                     for n, child in children.items()]
            # Start together, consume in priority order.
            for read in reads:
                row = await read
                if stop.done():
                    break
                if pick and row.get("ordinaryUsageAllowed") is True:
                    name = row["name"]
                    choice = homes[name] if args.home else f"codex-{name}"
                    for pending in reads:
                        pending.cancel()
                    break
                rows.append(row)
    finally:
        await reap_all(children.values())
    if stop.done():
        return 128 + stop.result()
    if choice is not None:
        print(choice)
        return 0
    if pick:
        if sys.stderr is not None:
            print(
                "codex-pick: no named home confirmed ordinary usage available",
                file=sys.stderr,
            )
        return 1
    if args.json:
        print(json.dumps(rows))
    else:
        table(rows)
    return 0


if __name__ == "__main__":
    if sys.stdout is None:
        sys.exit(1)
    try:
        status = asyncio.run(main())
        sys.stdout.flush()
    except BrokenPipeError:
        # Prevent another flush of the broken pipe at interpreter shutdown.
        with open(os.devnull, "w") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        status = 1
    sys.exit(status)
