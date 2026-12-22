#!/usr/bin/env python3
"""grok-gate BRIEF OUT [--cwd DIR] [--base REF]: one read-only Grok review (OPS-1137).

Only the brief and a clean export of DIR's HEAD leave this machine. The grok CLI
would add ~/.grok/AGENTS.md, ~/.claude/CLAUDE.md, skills, hooks, MCP servers and
the project's own instruction files by itself, so it runs here
- in an empty, temporary home, with every such source switched off;
- in a macOS sandbox that cannot read the real home, /nix, /opt or other
  temporary folders. The sign-in file stays where it is (GROK_AUTH_PATH);
- with file reading as its only ability: no shell, no edits, no web.
`grok inspect` has to confirm the empty discovery before each run.

DIR's export has no Git history, no submodules and none of the files in PERSONAL,
so put a changed AGENTS.md into the brief if it needs a review. The change since
the merge base with REF (default: origin's main, else the parent commit) is in
GROK-GATE.diff. Uncommitted work is not reviewed.

Exit: 0 answered, 2 usage, 3 refused before anything was sent, 4 Grok failed.
The first line of OUT names the model, the options and what was left out.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

MODEL, EFFORT, TOOLS = "grok-4.7", "xhigh", "read_file,grep,list_dir"
LIMIT = 3600  # seconds for the review; the lock is stale after 90 min
LOCK = Path("/tmp/grok-review.lock")  # shared with grok-run.sh and other sessions
SANDBOX = "/usr/bin/sandbox-exec"
DIFF = "GROK-GATE.diff"
# Names that grok loads as instructions, rules, skills, hooks or MCP servers.
PERSONAL = re.compile(
    r"(^|/)((agents?|claude|claude\.local)\.md|\.cursorrules|\.mcp\.json"
    r"|\.(agents|claude|cursor|grok)(/.*)?)$", re.I)
PROFILE = """(version 1)
(allow default)
(deny file-read-data file-write* (subpath "/Users") (subpath "/nix") (subpath "/opt")
  (subpath "/Volumes") (subpath "/private/tmp") (subpath "/private/var/folders"))
(deny process-exec (literal "/usr/bin/open"))
(allow file-read-data file-write* (subpath (param "ROOT")))
(allow file-read-data (literal (param "GROK")))
; A token refresh replaces the sign-in file through a neighbouring temporary file.
(allow file-read-data (literal (param "AUTHDIR")) (regex (param "AUTHFILE")))
(allow file-write* (regex (param "AUTHNEIGHBOUR")))
"""


class Stop(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


def refuse(text):
    raise Stop(3, text)


def export(cwd, base, target):
    """Write HEAD without PERSONAL files plus the equally filtered diff to target."""
    def git(*args, index=None, stdin=None, check=True):
        extra = {"GIT_INDEX_FILE": str(index)} if index else {}
        done = subprocess.run(["git", "-C", str(cwd), *args], input=stdin, capture_output=True,
                              env={**os.environ, **objects, **extra})
        if check and done.returncode:
            refuse(f"git {args[0]}: {done.stderr.decode(errors='replace').strip()}")
        return done.stdout.decode(errors="surrogateescape").strip("\n") if done.returncode == 0 else None

    objects = {}
    top = git("rev-parse", "--show-toplevel")
    store = git("rev-parse", "--path-format=absolute", "--git-path", "objects")
    head = git("rev-parse", "HEAD")
    start = None
    for ref in [base] if base else ["origin/HEAD", "origin/main"]:
        found = git("merge-base", ref, "HEAD", check=bool(base))
        if found and found != head:
            start = found
            break
    if base and not start:
        refuse(f"--base {base} is HEAD itself, nothing to review")
    start = start or git("rev-parse", "-q", "--verify", "HEAD^", check=False)
    dirty = bool(git("status", "--porcelain", "--untracked-files=no"))

    # Filter both trees with one rule; new objects stay in the temporary folder.
    cwd = top
    scratch = target.parent / "git"
    scratch.mkdir()
    objects = {"GIT_OBJECT_DIRECTORY": str(scratch), "GIT_ALTERNATE_OBJECT_DIRECTORIES": store}
    trees, removed = [], set()
    for name, commit in (("base", start), ("head", head)):
        index = target.parent / f"{name}.index"
        git("read-tree", *([commit] if commit else ["--empty"]), index=index)
        out = [p for p in git("ls-files", "-z", index=index).split("\0") if PERSONAL.search(p)]
        git("update-index", "--force-remove", "-z", "--stdin", index=index,
            stdin="".join(p + "\0" for p in out).encode(errors="surrogateescape"))
        removed.update(out)
        trees.append(git("write-tree", index=index))
    git("checkout-index", "-a", f"--prefix={target}/", index=target.parent / "head.index")
    diff = git("diff", "--no-color", "--no-ext-diff", "--no-textconv", *trees)
    (target / DIFF).write_bytes((diff + "\n").encode(errors="surrogateescape"))
    left = [p for p in target.rglob("*") if PERSONAL.search(p.relative_to(target).as_posix())]
    if left:
        refuse(f"the export still holds {left[0].relative_to(target)}")
    return {"head": head[:12], "base": (start or "empty")[:12], "dirty": dirty, "removed": sorted(removed)}


def command(root, auth, binary, *args, run=None):
    """The sandboxed call of grok (or of the program run) and its whole environment."""
    switches = {f"GROK_{vendor}_{kind}_ENABLED": "false" for vendor in ("CLAUDE", "CURSOR")
                for kind in ("AGENTS", "RULES", "SKILLS", "HOOKS", "MCPS")}
    env = {
        **switches, "HOME": f"{root}/home", "GROK_HOME": f"{root}/home/.grok", "TMPDIR": f"{root}/tmp",
        "GROK_AUTH_PATH": str(auth), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "USER": "gate", "LOGNAME": "gate",
        "LANG": "en_US.UTF-8", "GROK_MEMORY": "0", "GROK_SUBAGENTS": "0", "GROK_WORKFLOWS": "0",
        "GROK_WEB_FETCH": "0", "GROK_MANAGED_MCPS_ENABLED": "0", "GROK_CAMPAIGNS": "0",
        "GROK_DISABLE_EXPERIMENTS": "1", "GROK_DISABLE_AUTOUPDATER": "1", "GROK_FEEDBACK_ENABLED": "false",
        "GROK_TELEMETRY_ENABLED": "false", "GROK_TELEMETRY_TRACE_UPLOAD": "false",
        "DISABLE_TELEMETRY": "1", "DISABLE_ERROR_REPORTING": "1",
    }
    folder = re.escape(str(auth.parent))
    parameters = {"ROOT": root, "GROK": binary, "AUTHDIR": auth.parent,
                  "AUTHFILE": f"^{folder}/{re.escape(auth.name)}", "AUTHNEIGHBOUR": f"^{folder}/[^/]+$"}
    return ([SANDBOX, *(x for k, v in parameters.items() for x in ("-D", f"{k}={v}")), "-p", PROFILE,
             str(run or binary), *args], env)


def preflight(root, auth, binary):
    """Refuse unless the sandbox hides the personal files and grok itself found nothing of ours."""
    for path in (Path.home() / ".grok/AGENTS.md", Path.home() / ".claude/CLAUDE.md"):
        argv, env = command(root, auth, binary, str(path), run="/bin/cat")
        if path.exists() and subprocess.run(argv, env=env, capture_output=True).stdout:
            refuse(f"the sandbox does not hide {path}")
    argv, env = command(root, auth, binary, "inspect", "--json")
    try:
        done = subprocess.run(argv, cwd=root / "work", env=env, capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)
        seen = json.loads(done.stdout)
        found = [key for key in ("projectInstructions", "hooks", "plugins", "mcpServers", "lspServers") if seen[key]]
        found += ["permissions"] if seen["permissions"]["sources"] else []
        found += [f"{key}:{item['name']}" for key in ("skills", "agents") for item in seen[key]
                  if item["source"]["type"] not in ("builtin", "bundled")]
        version = seen["grokVersion"]
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as error:
        refuse(f"grok inspect gave no usable answer ({type(error).__name__}: {error}); "
               "a sandboxed caller cannot start the macOS sandbox")
    if found:
        refuse("grok would load more than the brief: " + ", ".join(found))
    return version


def review(root, auth, binary, brief):
    prompt = root / "brief.txt"
    prompt.write_text(brief)
    argv, env = command(
        root, auth, binary, "--model", MODEL, "--reasoning-effort", EFFORT, "--permission-mode", "plan",
        "--tools", TOOLS, "--deny", f"Read({auth.parent}/**)", "--deny", f"Grep({auth.parent}/**)", "--no-memory",
        "--no-subagents", "--disable-web-search", "--no-auto-update", "--output-format", "json",
        "--cwd", str(root / "work"), "--prompt-file", str(prompt))
    process = subprocess.Popen(argv, cwd=root / "work", env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True)
    try:
        out, err = process.communicate(timeout=LIMIT)
    except subprocess.TimeoutExpired:
        raise Stop(4, f"no answer within {LIMIT} s")
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        answer = json.loads(out)
        text, models = answer.get("text", "").strip(), sorted(answer.get("modelUsage") or {})
        good = process.returncode == 0 and answer.get("subtype") == "success" and answer.get("stopReason") == "end_turn"
        good = good and all(name.startswith(MODEL) for name in models)
    except (ValueError, AttributeError):
        text, models, good = "", [], False
    if not good or not text:
        raise Stop(4, f"exit {process.returncode}: " + ("\n".join(filter(None, (err.strip(), out.strip()))) or "no text"))
    return text, models


def take_lock(label):
    while True:
        try:
            LOCK.mkdir()
            break
        except FileExistsError:
            pass
        try:
            if time.time() - LOCK.stat().st_mtime > 90 * 60:
                print("grok-gate: stale lock, taking it", file=sys.stderr)
                (LOCK / "owner").unlink(missing_ok=True)
                LOCK.rmdir()
                continue
        except OSError:
            pass
        time.sleep(30)
    (LOCK / "owner").write_text(f"grok-gate {datetime.now(timezone.utc):%FT%TZ} {label} pid {os.getpid()}\n")


def drop_lock():
    (LOCK / "owner").unlink(missing_ok=True)
    LOCK.rmdir()


def main():
    parser = argparse.ArgumentParser(prog="grok-gate", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("brief", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--cwd", type=Path, metavar="DIR")
    parser.add_argument("--base", metavar="REF")
    args = parser.parse_args()
    try:
        brief = args.brief.read_text()
        args.out.write_text("grok-gate: no answer yet\n")  # an old answer must not survive a failed run
    except (OSError, UnicodeDecodeError) as error:
        parser.error(str(error))
    if not brief.strip() or (args.base and not args.cwd) or (args.cwd and not args.cwd.is_dir()):
        parser.error("empty brief, --base without --cwd, or --cwd is no folder")

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(4))
    head = f"grok-gate: model {MODEL}, effort {EFFORT}, plan mode, tools {TOOLS}"
    locked = False
    try:
        binary = Path(os.environ.get("GROK_GATE_BIN") or Path.home() / ".npm-global/bin/grok").resolve()
        auth = Path(os.environ.get("GROK_AUTH_PATH") or Path.home() / ".grok/auth.json").resolve()
        for what, path in (("the macOS sandbox", Path(SANDBOX)), ("grok", binary), ("the grok sign-in", auth)):
            if not path.is_file():
                refuse(f"{what} is missing: {path}")
        take_lock(args.brief.name)
        locked = True
        with tempfile.TemporaryDirectory(prefix="grok-gate.", dir="/tmp", ignore_cleanup_errors=True) as folder:
            root = Path(folder).resolve()
            for name in ("home/.grok", "tmp", "work"):
                (root / name).mkdir(parents=True)
            vendor = json.dumps(str(root / "home/.grok/bundled"))  # unpacked by grok on its first run
            (root / "home/.grok/config.toml").write_text(f"[skills]\nignore = [{vendor}]\n")
            head += "; package: brief"
            if args.cwd:
                facts = export(args.cwd, args.base, root / "work")
                left_out = ", ".join(facts["removed"]) or "none"
                head += (f" + export of {facts['head']}, diff since {facts['base']}; left out: {left_out}"
                         + ("; WARNING: uncommitted changes in the worktree are not part of this review"
                            if facts["dirty"] else ""))
                brief = (f"[Working folder: a clean export of commit {facts['head']} without Git history. The complete "
                         f"change since {facts['base']} is in {DIFF}. You can only read, list and search files here, so "
                         f"use {DIFF} and the files wherever the text below names Git commands. "
                         f"Left out on purpose: {left_out}.]\n\n{brief}")
            head = head.replace("plan mode", f"plan mode, grok {preflight(root, auth, binary)}", 1)
            text, models = review(root, auth, binary, brief)
            args.out.write_text(f"{head}; answered by: {', '.join(models) or 'not reported'}\n{text}\n")
            return 0
    except Stop as stop:
        word = "REFUSED, nothing was sent" if stop.code == 3 else "GROK FAILED"
        args.out.write_text(f"{head}\n{word}: {stop}\n")
        print(f"grok-gate: {word}: {str(stop).splitlines()[0]}", file=sys.stderr)
        return stop.code
    finally:
        if locked:
            drop_lock()


if __name__ == "__main__":
    sys.exit(main())
