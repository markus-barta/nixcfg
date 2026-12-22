"""CI guest boundary: only a local bundle supplies the trusted checker."""

import fcntl
from contextlib import redirect_stdout
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from process_groups import group_record, kill_group, parse_group_record


HOME = Path("/var/lib/ci-runners/hausnetz")
PATH = "/nix/var/nix/profiles/default/bin:/usr/bin:/bin"
SCHEMA = "hausnetz.acceptance.v1"
SCHEMA_V2 = "hausnetz.acceptance.v2"
EXIT_NOT_REACHED = 69  # v2 only: nothing accepted a connection on the origin
ADAPTER_SCHEMA = "hausnetz-cd.acceptance-adapter.v1"
# Protocol maximum: 10 minutes, including setup and checker exit grace.
# This also refuses obsolete absolute Unix timestamps from the old protocol.
MAX_REMAINING_SECONDS = 600


class BudgetRefused(RuntimeError):
    pass


def parse_json(data):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate_json_key")
            value[key] = item
        return value
    def invalid(_value):
        raise ValueError("invalid_json_constant")
    return json.loads(data, object_pairs_hook=unique, parse_constant=invalid)


def error(reason):
    return {"schema": ADAPTER_SCHEMA, "ok": False, "infra": "unavailable", "reason": reason}


def checker_status(schema, code, value):
    """FAIL is 1. Exit 0 or 69 of a v2 checker counts only with its own words."""
    if value is None:
        return 1
    if schema == SCHEMA_V2:
        ok, outcome = value.get("ok"), value.get("outcome")
        if code == EXIT_NOT_REACHED and ok is False and outcome == "not-reached":
            return EXIT_NOT_REACHED
        return 0 if code == 0 and ok is True and outcome == "pass" else 1
    return 0 if code == 0 else 1


def atomic(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        output.write(value)
    temporary.replace(path)


def prune(root):
    # Only this adapter's run names, never symlinks or unrelated files. Active
    # runs hold their lock; a killed wrapper leaves an inspectable directory.
    owned = sorted((p for p in root.iterdir() if re.fullmatch(r"run-[0-9a-f]{32}", p.name)
                    and p.is_dir() and not p.is_symlink()), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in owned[3:]:
        lock = path / "control.lock"
        if lock.is_symlink():
            continue
        with lock.open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            # A live checker may outlast its SSH wrapper. Do not prune it.
            pidfile = path / "pgid"
            if pidfile.is_symlink():
                continue
            if pidfile.exists():
                try:
                    value = pidfile.read_text()
                    record = parse_group_record(value)
                    # Recover a probe-only PGID from legacy or damaged v1
                    # records. Never use this recovery for cancellation.
                    fields = value.split()
                    candidate = (fields[1] if len(fields) > 1 and
                                 fields[0] == "hausnetz-cd.pgid.v1" else value.strip())
                    try:
                        pgid = record[0] if record else (
                            int(candidate) if re.fullmatch(r"[0-9]+", candidate) else None)
                    except ValueError:
                        pgid = None
                    if type(pgid) is int and pgid > 1:
                        # Signal zero delivers nothing; identity is unnecessary
                        # to prove ESRCH, and would reject already-dead leaders.
                        kill_group(pgid, 0)
                        continue
                    # Unprobeable records have a count bound: only the newest
                    # three owned directories are retained (above). Locked
                    # runs and safely probeable live groups are always kept.
                except ProcessLookupError:
                    pass
                except (UnicodeError, OverflowError):
                    pass  # Unparseable/unrepresentable: same directory bound.
                except OSError:
                    continue
            shutil.rmtree(path)


def main():
    os.environ.update(HOME=str(HOME), PATH=PATH, GIT_TERMINAL_PROMPT="0",
                      GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    os.umask(0o077)
    mode, token, *args = sys.argv[1:]
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        return 75
    root = HOME / "cd-acceptance"
    if root.is_symlink():
        return 75
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    resolved = os.path.normpath(root / ("run-" + token))
    if not resolved.startswith(os.path.normpath(root) + os.sep):
        return 75
    work = Path(resolved)
    if mode == "kill":
        # mkdir covers cancellation before the main SSH command arrives.
        work.mkdir(mode=0o700, exist_ok=True)
        if work.is_symlink():
            return 75
        with (work / "spawn.lock").open("a") as spawn:
            fcntl.flock(spawn, fcntl.LOCK_EX)
            atomic(work / "cancelled", "yes")
            pid = work / "pgid"
            if pid.is_file() and not pid.is_symlink():
                try:
                    record = parse_group_record(pid.read_text())
                    if record is None:
                        print("process_group: invalid_group_record", file=sys.stderr)
                    else:
                        kill_group(record[0], signal.SIGKILL, identity=record[1])
                except (OSError, UnicodeError):
                    print("process_group: cancellation_unverifiable", file=sys.stderr)
        return 0
    if mode != "run" or len(args) != 6:
        return 75
    rev, url, version, caps, timeout, deadline = args
    # Transfer remaining seconds; each side uses its own monotonic clock.
    # Transport time is charged only by the adapter's outer timeout, in the
    # safe direction: it can shorten, never extend, the overall budget.
    try:
        remaining = float(deadline)
        if not math.isfinite(remaining) or not 0 < remaining <= MAX_REMAINING_SECONDS:
            raise ValueError("invalid_budget")
    except ValueError:
        print(json.dumps(error("budget_refused")))
        return 75
    timeout = float(timeout)
    deadline = time.monotonic() + remaining
    prune(root)
    work.mkdir(mode=0o700, exist_ok=True)
    if work.is_symlink():
        return 75
    child = None
    try:
        with (work / "control.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if (work / "cancelled").exists():
                raise RuntimeError("cancelled")
            bundle = work / "trusted.bundle"
            with bundle.open("xb") as output:
                shutil.copyfileobj(sys.stdin.buffer, output)
            def git(*argv):
                return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *map(str, argv)], stderr=sys.stderr,
                                               timeout=30, text=True).strip()
            heads = git("bundle", "list-heads", bundle).splitlines()
            if heads != [rev + " refs/heads/trusted"]:
                raise RuntimeError("bundle_identity")
            checkout = work / "checkout"
            git("clone", "--quiet", "--no-checkout", bundle, checkout)
            git("-C", checkout, "checkout", "--quiet", "--detach", rev)
            if git("-C", checkout, "rev-parse", "HEAD") != rev:
                raise RuntimeError("head_mismatch")
            if git("-C", checkout, "status", "--porcelain"):
                raise RuntimeError("worktree_dirty")
            # The trusted revision itself says whether its checker speaks v2.
            listed = checkout / "scripts/qa-acceptance-schemas"
            schema = (SCHEMA_V2 if listed.is_file() and SCHEMA_V2.encode() in listed.read_bytes().split(b"\n")
                      else SCHEMA)
            flags = ["--schema", schema] if schema != SCHEMA else []
            # Serialize PID publication and cancellation, so the cancellation
            # command cannot miss a child in the spawn/publication window.
            with (work / "spawn.lock").open("a") as spawn:
                fcntl.flock(spawn, fcntl.LOCK_EX)
                if (work / "cancelled").exists():
                    raise RuntimeError("cancelled")
                if deadline - time.monotonic() < timeout + 5:
                    raise BudgetRefused("checker_budget_insufficient")
                child = subprocess.Popen(["nix", "develop", "-c", "just", "acceptance", url, version, caps, *flags],
                                         cwd=checkout, stdout=subprocess.PIPE, stderr=sys.stderr,
                                         start_new_session=True, text=True)
                atomic(work / "pgid", group_record(child.pid))
            try:
                print(json.dumps({"schema": "hausnetz-cd.checker-started.v1"}),
                      file=sys.__stdout__, flush=True)
                stdout, _ = child.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    kill_group(child.pid, signal.SIGKILL)
                    child.communicate(timeout=1)
                except (OSError, subprocess.SubprocessError):
                    print("acceptance: timeout cleanup failed", file=sys.stderr)
                print(json.dumps({"schema": ADAPTER_SCHEMA, "ok": False, "reason": "checker_timeout"}))
                return 1
            # The last result decides. One in another schema, or one that cannot be
            # read, must not leave an earlier PASS in force. A result names its
            # schema; other output, also JSON over several lines, is chatter.
            value = None
            for line in stdout.splitlines():
                try:
                    candidate = parse_json(line)
                except ValueError:
                    head = line.lstrip()
                    names_schema = head.startswith(("{", '"schema"')) and '"schema"' in head
                    candidate = {"schema": None} if names_schema else None
                if isinstance(candidate, dict) and "schema" in candidate:
                    if value is not None:
                        print(json.dumps(value), file=sys.stderr)
                    value = candidate
                else:
                    print(line, file=sys.stderr)
            if value is not None and value["schema"] != schema:
                print(json.dumps(value), file=sys.stderr)
                value = None
            print(json.dumps(value if value is not None else
                             {"schema": ADAPTER_SCHEMA, "ok": False, "reason": "checker_json_missing"}))
            return checker_status(schema, child.returncode, value)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        # Once spawned, any checker/protocol error is FAIL, including exit 75.
        reason = "budget_refused" if isinstance(exc, BudgetRefused) else "materialize_failed"
        print(json.dumps(error(reason) if child is None else
                         {"schema": ADAPTER_SCHEMA, "ok": False, "reason": "checker_failed"}))
        return 75 if child is None else 1
    finally:
        if child is not None:
            try:
                try:
                    kill_group(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait(timeout=1)
            except (OSError, subprocess.SubprocessError):
                print("acceptance: child cleanup failed", file=sys.stderr)
        try:
            shutil.rmtree(work)
        except OSError:
            print("acceptance: directory cleanup failed", file=sys.stderr)


if __name__ == "__main__":
    if sys.argv[1:2] == ["kill"]:
        raise SystemExit(main())
    # Colima collapses nonzero SSH exits to 1. A zero-exit transport envelope
    # preserves the guest/checker status without confusing it with SSH failure.
    captured = io.StringIO()
    try:
        with redirect_stdout(captured):
            status = main()
        value = parse_json(captured.getvalue())
    except Exception:
        status, value = 75, error("guest_wrapper_failed")
    status = status if status >= 0 else 128 - status
    print(json.dumps({"schema": "hausnetz-cd.acceptance-transport.v1",
                      "exit_status": status, "result": value}))
