#!/usr/bin/env bash
#
# codex-doctor.sh — Detect and repair Codex CLI ↔ app-server daemon version drift
#
# Usage:
#   ./scripts/codex-doctor.sh           # Report. On drift, ask "[y/N]" before the repair.
#   ./scripts/codex-doctor.sh --check   # Report only; never prompts; exit 1 on drift.
#   ./scripts/codex-doctor.sh --fix     # Repair without the question. Still refuses while
#                                       # a daemon-attached Codex session is running.
#   ./scripts/codex-doctor.sh --after-update # Repair without asking when no daemon-attached
#                                            # session runs; defer successfully otherwise.
#                                            # Home Manager on macOS retries deferred
#                                            # repairs after 15 min, then hourly (6 tries).
#
# Why (NIX-435, 2026-09-06): `just update-ai-clis` bumps the npm CLI, but every
# Codex TUI attaches to a long-running app-server daemon. Per the upstream
# daemon docs that daemon keeps its old binary until it is replaced and
# restarted — and it is the process that refreshes ~/.codex/models_cache.json,
# as ITS version. Seen on mbp2607: CLI 0.153.4, daemon 0.150.1, a catalog
# without gpt-6-astra, and the backend answering "requires a newer version of
# Codex" to the newest CLI. Upstream: openai/codex #31826, #42853.
#
# NIX-609 (2026-10-10): the daemon still ran 0.158.0 from the legacy standalone
# package twelve days after the CLI moved on, and the backend refused
# gpt-6.1-sol to it as "not supported when using Codex with a ChatGPT account".
# The repair never ran: every `codex exec` worker counted as a live session,
# and agents' non-interactive updates always deferred.
#
# Daemon package: `codex app-server daemon version` names it (managedCodexPath,
# managedCodexVersion). Since 0.162, `daemon update` moves it into a dedicated
# package (~/.codex/packages/app-server-daemon). Unless pinned, that package
# keeps itself current with its own update loop, so the daemon may run NEWER
# than the CLI; only older is drift. The doctor's repair pins it to the CLI
# (see Repair), after which the next CLI bump shows up here as drift. The legacy
# standalone package (~/.codex/packages/standalone) has no working update loop:
# a daemon still managed from there is drift even at the CLI version. After the
# move the standalone package stays behind, unused.
#
# Drift = any of:
#   - the daemon runs a version older than the CLI
#   - the daemon package (what the next `daemon start` runs) is older than the
#     CLI, or is the legacy standalone package
#   - the models cache was written by a client version older than the CLI
# Missing configured models are warnings: availability may depend on the account
# or provider, so a missing model alone must never trigger a repair.
# Reports never refresh the cache; only a repair does.
#
# Repair (only with no daemon-attached Codex client — `daemon update` restarts
# the daemon, which ends their in-flight turns; `codex exec` runs its own
# app-server in-process and is never touched). Attached = a process connected
# to the daemon's control socket (lsof: TUIs, `app-server proxy` for SSH
# clients, whatever the prompt says), or a codex process that looks like a
# client (anything but the daemon and `exec`), or remote control / a TCP
# listener on the daemon (remote clients cannot be ruled out; remote control
# is a persistent setting and blocks until it is disabled). A daemon status
# that cannot be established refuses the repair. The window between the last
# check and the restart stays, as before.
#   1. `codex app-server daemon update --from-cli --yes` — upstream copies this
#      CLI's complete package into the dedicated package, pins it there and
#      restarts a running daemon (a stopped one stays stopped). OPS-586
#      (2026-11-10): 0.167.0 requires `--from-cli`; plain `--yes` failed with
#      "required arguments were not provided: --from-cli". An explicit
#      replacement turns off automatic package updates (openai/codex #45580), so
#      the daemon then follows the CLI that `just update-ai-clis` installs.
#      Cache-only drift skips this step, even after a failed refresh.
#   2. `codex debug models` refreshes the models cache; then report again
#
# Never: kills a process, edits config.toml, touches auth.json.
#
# Exit codes:
#   0 — no drift, repair succeeded/declined, or --after-update repair deferred
#   1 — drift with --check, repair refused (live sessions), or repair failed
#   2 — usage / environment error
#
set -euo pipefail

MODE=ask
[ "$#" -le 1 ] || {
  echo "codex-doctor: expected at most one option" >&2
  exit 2
}
case "${1:-}" in
"") ;;
--check) MODE=check ;;
--fix) MODE=fix ;;
--after-update) MODE=after-update ;;
--retry) MODE=retry ;; # Internal launchd entry point.
-h | --help)
  sed -n '/^# codex-doctor.sh/,/^set -euo pipefail/{ /^#/s/^# \{0,1\}//p; }' "$0"
  exit 0
  ;;
*)
  echo "codex-doctor: unknown argument: $1" >&2
  exit 2
  ;;
esac

STATE="$HOME/.local/state/codex-doctor"
PENDING="$STATE/repair-pending"
MAX_ATTEMPTS=6
# One atomic record: absolute CODEX_HOME, then state / attempts / next Unix
# time, then an optional failure message. A legacy path alone is due now.
marker=""
target=""
status=""
attempts=0
due=0
failure=""
if [ -f "$PENDING" ]; then
  marker="$(<"$PENDING")"
  {
    IFS= read -r target
    read -r status attempts due || {
      status=pending
      attempts=0
      due=0
    }
    IFS= read -r failure || true
  } <<<"$marker"
fi

write_marker() {
  local tmp
  (umask 077 && mkdir -p "$STATE")
  tmp="$(mktemp "$PENDING.XXXXXX")"
  marker="$(printf '%s\n%s %s %s\n%s' "$CODEX_HOME_DIR" "$1" "$attempts" "$2" "${3:-}")"
  printf '%s\n' "$marker" >"$tmp"
  mv -f "$tmp" "$PENDING"
}

# Do not clear or fail another profile's newly queued repair.
same_marker() {
  [ -f "$PENDING" ] && [ "$(<"$PENDING")" = "$marker" ]
}

give_up() {
  write_marker failed 0 "gave up: $reason"
  echo "Codex automatic repair gave up: $reason" >&2
}

if [ "$MODE" = retry ]; then
  [ "$status" = pending ] || exit 0
  [[ "$target" = /* && "$attempts" =~ ^[0-9]+$ && "$due" =~ ^[0-9]+$ ]] || exit 2
  now="$(date +%s)"
  [ "$now" -ge "$due" ] || exit 0
  export CODEX_HOME="$target"
elif [ "$status" = failed ]; then
  printf '\033[1;31mWARNING: Codex automatic repair %s (%s). See %s/retry.log\033[0m\n' \
    "$failure" "$target" "$STATE" >&2
fi

CODEX_HOME_DIR="${CODEX_HOME:-$HOME/.codex}"
[[ "$CODEX_HOME_DIR" = /* ]] || CODEX_HOME_DIR="$PWD/$CODEX_HOME_DIR"
CACHE="$CODEX_HOME_DIR/models_cache.json"
CONFIG="$CODEX_HOME_DIR/config.toml"
DEDICATED="$CODEX_HOME_DIR/packages/app-server-daemon/current"
STANDALONE="$CODEX_HOME_DIR/packages/standalone/current"

TMP=""
finish() {
  local file
  if [ -n "$TMP" ]; then
    for file in "$TMP"/*; do
      [ ! -f "$file" ] || unlink "$file"
    done
    rmdir "$TMP"
  fi
  if [ "$MODE" = retry ] && [ "$attempts" -ge "$MAX_ATTEMPTS" ] && same_marker; then
    give_up
  fi
}

if [ "$MODE" = retry ]; then
  same_marker || exit 0
  # Keep the log private without changing the restarted daemon's umask.
  caller_umask="$(umask)"
  umask 077
  exec >"$STATE/retry.log" 2>&1
  umask "$caller_umask"
  date
  reason="previous attempt interrupted"
  if [ "$attempts" -ge "$MAX_ATTEMPTS" ]; then
    give_up
    exit 1
  fi
  # Charge even a failed probe or interrupted job. Early ticks don't touch
  # the log, run Codex or reset the budget.
  attempts=$((attempts + 1))
  write_marker pending "$((now + 3600))"
  reason="could not inspect CLI or daemon status"
  echo "Automatic attempt $attempts of $MAX_ATTEMPTS"
fi
trap finish EXIT

for tool in codex node ps; do
  command -v "$tool" >/dev/null 2>&1 || {
    echo "codex-doctor: '$tool' not on PATH" >&2
    exit 2
  }
done

TMP="$(mktemp -d "${TMPDIR:-/tmp}/codex-doctor.XXXXXX")"

DRIFT=0
ok() { printf '  \033[32m✓\033[0m %s\n' "$*"; }
bad() {
  printf '  \033[31m✗\033[0m %s\n' "$*"
  DRIFT=1
}
warn() { printf '  \033[33m⚠\033[0m %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }

# json_get FILE DOTTED.PATH → value or empty. Reads the file (catalogs are ~1 MB,
# too big for argv). Tolerates leading junk before the first "{".
json_get() {
  node -e '
    const [file, path] = process.argv.slice(1);
    const s = require("fs").readFileSync(file, "utf8");
    let v;
    try { v = JSON.parse(s.slice(s.indexOf("{"))); } catch { process.exit(0); }
    for (const k of path.split(".")) v = v == null ? undefined : v[k];
    if (v !== undefined && v !== null) process.stdout.write(String(v));
  ' "$1" "$2" 2>/dev/null || true
}

# catalog_has FILE SLUG → exit 0 when the "models" array contains SLUG.
catalog_has() {
  node -e '
    const [file, slug] = process.argv.slice(1);
    const s = require("fs").readFileSync(file, "utf8");
    let j;
    try { j = JSON.parse(s.slice(s.indexOf("{"))); } catch { process.exit(1); }
    process.exit((j.models || []).some((m) => m.slug === slug) ? 0 : 1);
  ' "$1" "$2" 2>/dev/null
}

version_of() { # version_of BINARY → "0.153.4" or empty
  "$1" --version 2>/dev/null | awk '{print $NF}' || true
}

# version_cmp A B → prints -1, 0 or 1 (semver precedence: numeric dotted core,
# then pre-release identifiers; a release sorts after its pre-releases; build
# metadata is ignored). Prints "invalid" when either side does not parse.
version_cmp() {
  node -e '
    const id = "[0-9A-Za-z-]+(?:\\.[0-9A-Za-z-]+)*";
    const re = new RegExp("^(\\d+(?:\\.\\d+)*)(?:-(" + id + "))?(?:\\+" + id + ")?$");
    const parse = (v) => { const m = re.exec(v); return m &&
      { core: m[1].split(".").map(Number), pre: m[2] ? m[2].split(".") : null }; };
    const [a, b] = process.argv.slice(1).map(parse);
    const out = (n) => { process.stdout.write(String(n)); process.exit(0); };
    if (!a || !b) { process.stdout.write("invalid"); process.exit(0); }
    for (let i = 0; i < Math.max(a.core.length, b.core.length); i++) {
      const x = a.core[i] || 0, y = b.core[i] || 0;
      if (x !== y) out(x < y ? -1 : 1);
    }
    if (!a.pre || !b.pre) out(a.pre ? -1 : b.pre ? 1 : 0);
    const num = (s) => /^\d+$/.test(s);
    for (let i = 0; i < Math.max(a.pre.length, b.pre.length); i++) {
      const x = a.pre[i], y = b.pre[i];
      if (x === undefined) out(-1);
      if (y === undefined) out(1);
      if (x === y) continue;
      if (num(x) && num(y)) out(Number(x) < Number(y) ? -1 : 1);
      if (num(x) !== num(y)) out(num(x) ? -1 : 1);
      out(x < y ? -1 : 1);
    }
    out(0);
  ' "$1" "$2"
}

# older_than_cli VERSION → exit 0 when VERSION is older than $CLI_VER. An empty
# or unparseable version counts as older, so it can never hide drift.
older_than_cli() {
  local order
  order="$(version_cmp "$1" "$CLI_VER")"
  [ "$order" = -1 ] || [ "$order" = invalid ]
}

standalone_bin() {
  if [ -x "$STANDALONE/bin/codex" ]; then
    echo "$STANDALONE/bin/codex"
  elif [ -x "$STANDALONE/codex" ]; then
    echo "$STANDALONE/codex" # legacy flat layout
  fi
}

daemon_json() { # → JSON from `daemon version`, written to $TMP/daemon.json
  codex app-server daemon version >"$TMP/daemon.json" 2>/dev/null || echo '{}' >"$TMP/daemon.json"
}

# codex_processes clients|servers — classify `ps` lines by executable and
# subcommand, skipping the CLI's global options (and their values) first.
#   clients: client-looking codex processes — the TUI (with or without a
#     prompt), resume, fork, agents, queue, … — every codex command except
#     `app-server …`, `debug`, `--help`/`--version` and `exec`/`e`. exec runs
#     its own in-process app-server and never attaches (NIX-609: no
#     daemon-socket descriptor on live exec workers; a daemon update left them
#     running); a `--remote` anywhere makes it count. Unknown subcommands count:
#     a new client type blocks the repair rather than losing a turn. `ps`
#     flattens arguments, so a TUI whose prompt starts with "exec" passes here;
#     the socket check in daemon_clients is what catches it.
#   servers: PIDs of app-server server processes (the daemon, or an embedded
#     one), i.e. `app-server` not followed by daemon/proxy/generate-*/help.
#     ChatGPT.app runs its own bundled codex this way; it is never the CLI
#     daemon and a repair does not restart it (OPS-639).
codex_processes() {
  # pipefail preserves a ps failure without storing its output on disk.
  if ! ps -eo pid=,command= | awk -v mode="$1" '
    function basename(path) { sub(/^.*\//, "", path); return path }
    function takes_value(o) {
      return o ~ /^(-c|--config|--enable|--disable|--remote|--remote-auth-token-env|-i|--image|-m|--model|--local-provider|-p|--profile|-s|--sandbox|-C|--cd|--add-dir|-a|--ask-for-approval)$/
    }
    {
      executable = 2
      if (basename($executable) == "node") executable++
      if (basename($executable) != "codex") next
      if (mode == "servers" && $executable ~ /\/ChatGPT\.app\/Contents\//) next
      info = 0
      for (i = executable + 1; i <= NF && $i ~ /^-/; i++) {
        if ($i ~ /^(-h|--help|-V|--version)$/) info = 1
        if ($i !~ /=/ && takes_value($i)) i++
      }
      subcommand = i <= NF ? $i : ""
      if (mode == "servers") {
        if (subcommand == "app-server" && $(i + 1) !~ /^(daemon|proxy|generate-ts|generate-json-schema|help)$/)
          print $1
        next
      }
      if (info || subcommand == "app-server" || subcommand == "debug") next
      if (subcommand == "exec" || subcommand == "e") {
        remote = 0
        for (j = executable + 1; j <= NF; j++)
          if ($j == "--remote" || $j ~ /^--remote=/) remote = 1
        if (!remote) next
      }
      print $1, "codex session"
    }
  '; then
    echo "codex-doctor: cannot inspect live sessions; refusing repair" >&2
    return 2
  fi
}

# Processes connected to the running daemon's control socket. On macOS the
# daemon's accepted connections carry the socket path as their name and each
# client's socket names its peer ("->0x…"), so the match is exact. Remote
# control or a TCP listener means remote clients cannot be ruled out. The
# socket check is skipped only when no app-server process runs at all; an
# unknown or failed `daemon version` with one running cannot be judged.
daemon_clients() {
  local sock real pid status servers
  daemon_json
  status="$(json_get "$TMP/daemon.json" status)"
  if [ "$status" != running ]; then
    servers="$(codex_processes servers)" || return 2
    [ -n "$servers" ] || return 0
    echo "codex-doctor: daemon status '${status:-unknown}' while an app-server runs; refusing repair" >&2
    return 2
  fi
  sock="$(json_get "$TMP/daemon.json" socketPath)"
  if [ -z "$sock" ] || ! real="$(node -e 'process.stdout.write(require("fs").realpathSync(process.argv[1]))' "$sock" 2>/dev/null)"; then
    echo "codex-doctor: cannot resolve the daemon control socket; refusing repair" >&2
    return 2
  fi
  if ! command -v lsof >/dev/null 2>&1 || ! lsof -nP -U -F pdn >"$TMP/sockets" 2>/dev/null ||
    ! grep -qxF "n$real" "$TMP/sockets"; then
    echo "codex-doctor: cannot inspect daemon connections; refusing repair" >&2
    return 2
  fi
  : >"$TMP/daemon-pids"
  awk -v path="$real" -v daemon_pids="$TMP/daemon-pids" '
    /^p/ { pid = substr($0, 2) }
    /^d/ { dev = substr($0, 2) }
    /^n/ {
      name = substr($0, 2)
      if (name == path) { server[dev] = 1; daemon[pid] = 1 }
      else if (name ~ /^->/) { n++; peer_pid[n] = pid; peer_dev[n] = substr(name, 3) }
    }
    END {
      for (i = 1; i <= n; i++)
        if ((peer_dev[i] in server) && !(peer_pid[i] in daemon) && !seen[peer_pid[i]]++)
          print peer_pid[i], "attached to the daemon"
      for (p in daemon) print p > daemon_pids
    }
  ' "$TMP/sockets"
  if [ "$(json_get "$CODEX_HOME_DIR/app-server-daemon/settings.json" remoteControlEnabled)" = true ]; then
    echo "remote control enabled (remote clients cannot be ruled out)"
  fi
  while IFS= read -r pid; do
    if [ -n "$(lsof -nP -a -p "$pid" -iTCP -sTCP:LISTEN -t 2>/dev/null || true)" ]; then
      echo "$pid daemon listens on TCP (remote clients cannot be ruled out)"
    fi
  done <"$TMP/daemon-pids"
}

# Everything that blocks a repair, one line each; exit 2 when unknown.
live_sessions() {
  local procs clients
  procs="$(codex_processes clients)" || return 2
  clients="$(daemon_clients)" || return 2
  printf '%s\n%s\n' "$procs" "$clients" | awk 'NF && !seen[$0]++'
}

# ── Report ───────────────────────────────────────────────────────────────────
report() {
  DRIFT=0
  DAEMON_DRIFT=0
  CACHE_DRIFT=0
  CLI_BIN="$(command -v codex)"
  CLI_VER="$(version_of "$CLI_BIN")"
  [ -n "$CLI_VER" ] || {
    echo "codex-doctor: cannot read 'codex --version'" >&2
    exit 2
  }
  [ "$(version_cmp "$CLI_VER" "$CLI_VER")" = 0 ] || {
    echo "codex-doctor: cannot parse the CLI version '$CLI_VER'" >&2
    exit 2
  }
  printf '\n\033[1mCodex doctor\033[0m  CLI %s  (%s)\n' "$CLI_VER" "$CLI_BIN"

  # Every `codex` on PATH — a second install that shadows the npm one drifts silently.
  local other_paths other_ver
  other_paths="$(which -a codex 2>/dev/null | grep -vx "$CLI_BIN" | sort -u || true)"
  if [ -n "$other_paths" ]; then
    while IFS= read -r p; do
      other_ver="$(version_of "$p")"
      if [ "$other_ver" != "$CLI_VER" ]; then
        bad "another codex on PATH: $p (${other_ver:-unreadable}) ≠ CLI $CLI_VER"
      elif [[ "$CLI_BIN" == */*-inspr-agent-guard-shadow-bin/bin/codex ]] &&
        [ "$p" = "$HOME/.npm-global/bin/codex" ] &&
        grep -Fxq "exec $p \"\$@\"" "$CLI_BIN"; then
        info "guard launcher uses $p"
      else
        warn "another codex on PATH: $p ($other_ver) — same version today, will drift"
      fi
    done <<<"$other_paths"
  else
    ok "single codex on PATH"
  fi

  # Daemon package = what `daemon start` will run. The daemon names it; older
  # CLIs do not, so fall back to the dedicated, then the legacy location.
  daemon_json
  local pkg_path pkg_ver legacy_bin
  pkg_path="$(json_get "$TMP/daemon.json" managedCodexPath)"
  pkg_ver="$(json_get "$TMP/daemon.json" managedCodexVersion)"
  legacy_bin="$(standalone_bin)"
  if [ -z "$pkg_path" ]; then
    if [ -x "$DEDICATED/bin/codex" ]; then
      pkg_path="$DEDICATED/bin/codex"
    else
      pkg_path="$legacy_bin"
    fi
    [ -z "$pkg_path" ] || pkg_ver="$(version_of "$pkg_path")"
  fi
  if [ -z "$pkg_path" ]; then
    info "no daemon package (daemon cannot be started; TUI runs embedded)"
  else
    case "$pkg_path" in
    */packages/standalone/*)
      DAEMON_DRIFT=1
      bad "daemon package is the legacy standalone package ${pkg_ver:-unreadable} (no update loop; the repair moves it to the dedicated package)"
      ;;
    *)
      if older_than_cli "$pkg_ver"; then
        DAEMON_DRIFT=1
        bad "daemon package ${pkg_ver:-unreadable} older than CLI $CLI_VER ($pkg_path)"
      elif [ "$(version_cmp "$pkg_ver" "$CLI_VER")" = 0 ]; then
        ok "daemon package $pkg_ver matches CLI"
      else
        ok "daemon package $pkg_ver newer than CLI (upstream update loop)"
      fi
      if [ -n "$legacy_bin" ]; then
        info "legacy standalone package $(version_of "$legacy_bin") left behind by the move; unused"
      fi
      ;;
    esac
  fi

  # Running daemon.
  DAEMON_STATUS="$(json_get "$TMP/daemon.json" status)"
  DAEMON_VER="$(json_get "$TMP/daemon.json" appServerVersion)"
  if [ "$DAEMON_STATUS" = "running" ]; then
    if older_than_cli "$DAEMON_VER"; then
      DAEMON_DRIFT=1
      bad "app-server daemon running on ${DAEMON_VER:-?}, older than CLI $CLI_VER (serves the model catalog to every TUI)"
    else
      ok "app-server daemon running on $DAEMON_VER"
    fi
  else
    info "app-server daemon not running (status: ${DAEMON_STATUS:-unknown})"
  fi

  # Models cache = the catalog the TUI trusts at startup.
  CACHE_VER=""
  if [ -f "$CACHE" ]; then
    CACHE_VER="$(json_get "$CACHE" client_version)"
    if older_than_cli "$CACHE_VER"; then
      CACHE_DRIFT=1
      bad "models cache written by client ${CACHE_VER:-?}, older than CLI $CLI_VER ($CACHE)"
    else
      ok "models cache written by client $CACHE_VER"
    fi
  else
    info "no models cache yet (first run writes it)"
  fi

  # Check the existing cache only. `codex debug models` rewrites it, which
  # would mask drift and mutate state even in --check or a deferred update.
  CFG_MODEL="$(sed -n 's/^model[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' "$CONFIG" 2>/dev/null | head -1 || true)"
  if [ -n "$CFG_MODEL" ]; then
    if [ ! -f "$CACHE" ]; then
      info "configured model '$CFG_MODEL' (no cache to check yet)"
    elif catalog_has "$CACHE" "$CFG_MODEL"; then
      ok "configured model '$CFG_MODEL' in cache"
    else
      warn "configured model '$CFG_MODEL' missing from cache (account/provider availability not verified; no repair for this alone)"
    fi
  else
    info "no top-level model in $CONFIG (bundled default applies)"
  fi
  echo
}

# ── Repair ───────────────────────────────────────────────────────────────────
repair() {
  echo "Repair:"
  info "codex app-server daemon update --from-cli --yes"
  if ! codex app-server daemon update --from-cli --yes >"$TMP/update.log" 2>&1; then
    cp "$TMP/update.log" "${TMPDIR:-/tmp}/codex-doctor-update.log"
    bad "daemon update failed — log: ${TMPDIR:-/tmp}/codex-doctor-update.log"
    tail -5 "$TMP/update.log"
    return 1
  fi
  ok "daemon package updated"
}

manual_steps() {
  cat <<STEPS
After closing Codex TUI sessions (exec workers may keep running), run from a regular terminal in nixcfg:
  just codex-doctor --fix
  just codex-doctor --check
STEPS
}

schedule_retry() {
  if [ "$(uname -s)" != Darwin ]; then
    manual_steps
    return
  fi
  if [ "$target" = "$CODEX_HOME_DIR" ] && [ "$status" = failed ]; then
    manual_steps
    return
  fi
  if [ "$target" != "$CODEX_HOME_DIR" ]; then
    attempts=0
    write_marker pending "$(($(date +%s) + 900))"
  fi
  echo "Home Manager will retry automatically on macOS (15 min, then hourly, up to $MAX_ATTEMPTS attempts)."
  echo "Check with: just codex-doctor --check"
}

defer_repair() {
  reason="$1"
  warn "AI CLI update completed; Codex repair deferred: $reason."
  if [ "$MODE" = after-update ]; then
    schedule_retry
  fi
  exit 0
}

clear_pending() {
  if [ "$MODE" != check ] && [ "$target" = "$CODEX_HOME_DIR" ] && same_marker; then
    # A failed daemon query can hide drift when the cache is already current.
    if [ -z "$DAEMON_STATUS" ]; then
      reason="unknown daemon status"
      echo "codex-doctor: unknown daemon status, keeping repair pending" >&2
      exit 2
    fi
    unlink "$PENDING"
  fi
}

# ── Main ─────────────────────────────────────────────────────────────────────
report
if [ "$DRIFT" -eq 0 ]; then
  clear_pending
  echo "No drift."
  exit 0
fi

if [ "$DAEMON_DRIFT" = 0 ] && [ "$CACHE_DRIFT" = 0 ]; then
  reason="conflicting Codex installations on PATH"
  echo "Resolve $reason before retrying."
  exit 1
fi

if [ "$MODE" = check ]; then
  echo "Drift detected (--check: not fixing)."
  manual_steps
  exit 1
fi

reason="cannot verify whether clients are attached"
LIVE="$(live_sessions)"
if [ -n "$LIVE" ]; then
  if [ "$MODE" = after-update ] || [ "$MODE" = retry ]; then
    defer_repair "Codex sessions are attached to the daemon"
  fi
  printf '\033[31mRefusing the repair: daemon-attached Codex clients are running.\033[0m\n'
  echo "Updating the daemon would end their in-flight turns. Finish or quit them, then rerun."
  echo "$LIVE" | sed 's/^/  /' | cut -c1-140
  exit 1
fi

if [ "$MODE" = ask ]; then
  if [ ! -t 0 ]; then
    echo "stdin is not a terminal — not asking. Rerun with --fix to apply."
    manual_steps
    exit 1
  fi
  if [ "$DAEMON_DRIFT" = 1 ]; then
    printf 'Pin the daemon to this CLI and refresh the models cache [y/N] '
  else
    printf 'Refresh the models cache only [y/N] '
  fi
  IFS= read -r -n 1 ANSWER || ANSWER=""
  echo
  case "$ANSWER" in
  y | Y) ;;
  *)
    echo "Declined (nothing changed)."
    manual_steps
    exit 0
    ;;
  esac
fi

# A session may have started while the user was reading the prompt.
LIVE="$(live_sessions)"
if [ -n "$LIVE" ]; then
  if [ "$MODE" = after-update ] || [ "$MODE" = retry ]; then
    defer_repair "a Codex session attached before the repair"
  fi
  echo "Refusing the repair: a Codex session attached before the repair." >&2
  exit 1
fi

if [ "$DAEMON_DRIFT" = 1 ]; then
  reason="daemon update failed"
  if ! repair; then
    echo "Repair failed — see ✗ lines above."
    exit 1
  fi
fi
reason="models cache refresh failed"
if ! codex debug models >"$TMP/catalog.json" 2>/dev/null; then
  warn "could not refresh model catalog; check connectivity and Codex login"
fi
echo
report
if [ "$DRIFT" -ne 0 ]; then
  if [ "$DAEMON_DRIFT" = 1 ]; then
    reason="daemon or package still outdated after update"
  elif [ "$CACHE_DRIFT" = 0 ]; then
    reason="conflicting Codex installations on PATH"
  elif [ "$MODE" = after-update ]; then
    schedule_retry
  fi
  echo "Repair ran but drift remains — see ✗ lines above."
  exit 1
fi
clear_pending
echo "Fixed."
