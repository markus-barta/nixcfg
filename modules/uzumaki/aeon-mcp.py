"""Reconcile only owned Aeon MCP entries, using the clients as sole writers."""
import json
import os
import signal
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib

TIMEOUT = 30


def warn(label, reason):
    # Configs and CLI diagnostics can contain credentials: never render either.
    print(f"WARNING: aeon-mcp: {label}: {reason}", file=sys.stderr)


def relative(home, name):
    path = home / name
    if Path(name).is_absolute() or ".." in Path(name).parts or path.resolve() == home:
        raise ValueError("invalid home-relative path")
    # Containment is checked here; independent filesystem writers are not locked.
    if not path.resolve().is_relative_to(home):
        raise ValueError("path escapes home")
    return path


def entries(path, client):
    if not path.exists():
        return {}
    if client == "claude":
        data = json.loads(path.read_text()).get("mcpServers", {})
    else:
        data = tomllib.loads(path.read_text()).get("mcp_servers", {})
    if not isinstance(data, dict) or ("aeon" in data and not isinstance(data["aeon"], dict)):
        raise ValueError("invalid MCP table")
    return data


def without_empty_containers(value):
    # Codex drops empty containers when rewriting TOML. Preserve every scalar,
    # including false, zero and empty strings, and every non-empty container.
    if isinstance(value, dict):
        return {key: item for key, raw in value.items()
                if (item := without_empty_containers(raw)) not in ([], {})}
    if isinstance(value, list):
        return [item for raw in value
                if (item := without_empty_containers(raw)) not in ([], {})]
    return value


def others(values, client):
    unrelated = {key: value for key, value in values.items() if key != "aeon"}
    return without_empty_containers(unrelated) if client == "codex" else unrelated


def invoke(home, client, codex_home, desired, path):
    cli = home / ".npm-global/bin" / client
    if not cli.is_file() or not os.access(cli, os.X_OK):
        warn(client, "CLI missing; skipped")
        return False
    action = "remove" if desired is None else "add"
    argv = [str(cli), "mcp", action]
    if client == "claude":
        argv += ["--scope", "user"]
    argv += ["aeon"]
    if desired is not None:
        argv += ["--", desired["command"], *desired["args"]]
    # Configuration overrides and runtime injection must never cross profiles.
    child_env = {key: os.environ[key] for key in (
        "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE",
    ) if key in os.environ}
    child_env.update(HOME=str(home), PATH=path, TERM="dumb",
                     DISABLE_AUTOUPDATER="1", DISABLE_UPDATES="1")
    if client == "codex":
        child_env["CODEX_HOME"] = str(codex_home)
    print(f"aeon-mcp: {client}: {action}")
    try:
        process = subprocess.Popen(argv, env=child_env, cwd=home, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True)
    except OSError:
        warn(client, "CLI failed or timed out")
        return False
    try:
        with process:
            try:
                process.wait(timeout=TIMEOUT)
            except BaseException:
                # CLI helpers inherit this session; terminate them before reporting.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
                raise
    except subprocess.TimeoutExpired:
        warn(client, "CLI failed or timed out")
        return False
    if process.returncode:
        warn(client, "CLI failed")
        return False
    return True


def reconcile(home, client, codex_home, desired, recorded, path):
    config = home / ".claude.json" if client == "claude" else codex_home / "config.toml"
    # Claude's own CLI includes these transport defaults even without --env.
    if desired is not None and client == "claude":
        desired = {"type": "stdio", **desired, "env": {}}
    relative(home, str(config.relative_to(home)))
    before = entries(config, client)
    present = before.get("aeon")
    if present == desired:
        # Equality alone never claims a pre-existing user's entry.
        return desired if recorded == present else None
    # An edited owned entry is deliberately treated as foreign.
    if present is not None and present != recorded:  # ownership guard
        warn(client, "foreign aeon entry preserved")
        return None
    for attempt in range(2):
        # Best-effort race check: client CLIs offer no compare-and-swap operation.
        # Check again before each mutation; a running session may have changed it.
        current = entries(config, client)
        if others(current, client) != others(before, client):  # unrelated entries guard
            warn(client, "other MCP entries changed; skipped")
            return recorded
        if current.get("aeon") not in (present, desired, None):
            warn(client, "concurrent aeon entry preserved")
            return recorded
        if current.get("aeon") != desired:
            # Client add does not consistently replace an existing name.
            if current.get("aeon") is not None:
                if not invoke(home, client, codex_home, None, path):
                    return recorded
                removed = entries(config, client)
                if others(removed, client) != others(before, client) or removed.get("aeon") is not None:
                    if attempt == 0:
                        warn(client, "removal verification failed; retrying once")
                        continue
                    break
            if desired is not None and not invoke(home, client, codex_home, desired, path):
                return recorded
        # Verify unrelated entries, but never roll back over another writer.
        after = entries(config, client)
        if others(after, client) == others(before, client) and after.get("aeon") == desired:
            return desired
        if attempt == 0:
            warn(client, "verification failed; retrying once")
    warn(client, "verification failed after retry")
    return recorded


def save_state(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".aeon-mcp-", delete=False) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), 0o600)
            stream.write((json.dumps(records, sort_keys=True) + "\n").encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def main(home, manifest):
    if "DRY_RUN" in os.environ:
        print("aeon-mcp: dry run")
        return
    home = Path(home).resolve()
    cfg = json.loads(Path(manifest).read_text())
    state = relative(home, ".local/state/inspr/aeon-mcp.json")
    # This local journal records ownership, not an authoritative config snapshot.
    records = json.loads(state.read_text()) if state.exists() else {}
    if not cfg["enable"] and not state.exists():
        return
    desired = {"command": cfg["command"], "args": ["--instance", cfg["instance"], "mcp", "--audience", cfg["audience"]]}
    targets = {"claude": None}
    for name in cfg["codexHomes"]:
        targets["codex:" + name] = relative(home, name)
    # Retire homes dropped from the option, using only recorded ownership.
    for key in records:
        if key.startswith("codex:"):
            targets.setdefault(key, relative(home, key.removeprefix("codex:")))
    result = dict(records)
    for key, codex_home in targets.items():
        client = "claude" if key == "claude" else "codex"
        if codex_home is not None and not codex_home.is_dir():
            warn(client, "home missing; skipped")
            continue
        wanted = desired if cfg["enable"] and (client == "claude" or key[6:] in cfg["codexHomes"]) else None
        if wanted is None and key not in records:
            continue
        try:
            owned = reconcile(home, client, codex_home, wanted, records.get(key), cfg["path"])
            if owned is None:
                result.pop(key, None)
            else:
                result[key] = owned
        except Exception:
            warn(client, "invalid config or reconciliation failure; skipped")
    if result:
        if result != records or not state.exists() or state.stat().st_mode & 0o777 != 0o600:
            save_state(state, result)
    elif state.exists():
        state.unlink()


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Exception:
        warn("activation", "registration failed; continuing")
