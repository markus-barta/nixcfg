#!/usr/bin/env python3
"""Fleet backup watch — OPS-485.

The backup dead-man's switch. Every host's restic job writes a status file that
its Pharos beacon reports as-is (PHAROS_BACKUP_MODE=status-file, OPS-53). Pharos 2
sends no alerts (PHAROS-345), so the only page for a backup comes from here.
Nothing ages that file: if the nightly job never runs again (cron dead,
container stopped, image broken before the script starts), the file keeps its
last "healthy" verdict and Pharos shows a green backup forever. On hsb8/hsb9
the job's own failure mail cannot leave the box either (no relay there; OPS-137
chose "no mail on family servers"), so before this unit nobody would notice.

This reads pharosd's persisted store on csb1 (root, read-only, the same data the
UI renders; `/hosts.json` needs an OIDC session even on localhost) and pages per
backup observation, for every host that reports one:

  * `age`   -- no successful run within the schedule's limit (26 h for daily),
               whatever the reported state says. A failed nightly also lands
               here ~2 h after its `state` page, as the reminder that it is still
               not fixed.
  * `state` -- any reported state but healthy.

No host list: Pharos is the inventory. One rule guards recovery (collect()):
an announced problem clears only when this run re-judged exactly its evidence.
Missing or malformed evidence keeps it open next to a loud "unwatched" problem.

OPS-936 adds csb1's nightly AEON database dump, which Pharos does not report
(aeon_dump()): restic succeeds with an old dump, so its status hides a missing one.
"""

from __future__ import annotations

import json
import subprocess
import time
from datetime import datetime
from pathlib import Path

import engine
from engine import Problem

STATE_PATH = "/var/lib/fleet-backup-watch/state.json"
NOTIFICATION_ENV = "@NOTIFICATION_ENV@"
STORE_PATH = "@STORE_PATH@"
SYSTEMCTL = "@SYSTEMCTL_BIN@"
AEON_DUMP_UNIT = "aeon-postgres-backup-snapshot.service"
AEON_DUMP_STAMP = "/var/lib/csb1-docker/aeon-postgres-backup-snapshot/SNAPSHOT-CREATED-UTC"
# A nightly job plus two hours of slack for a slow run or a late cron.
DEFAULT_MAX_AGE_HOURS = 26
MAX_AGE_HOURS = {"daily": 26, "weekly": 8 * 24}
QUIET_STATES = {"healthy"}
# Beacon silence beyond this makes the reported status itself old news.
STALE_SECONDS = 30 * 60


def load_store(path: str) -> list:
    """The host list. Any other shape raises: it must never read as an empty fleet."""
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if isinstance(data, dict):
        data = data.get("hosts")
    if not isinstance(data, list):
        raise ValueError("store is not a host list")
    return data


def epoch(value: object) -> float | None:
    """A positive unix time, or None. bool is an int in Python and is rejected."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return float(value)


def announced() -> dict[str, str]:
    """Problems this unit has already announced (engine state), key -> text."""
    seen = engine.load_state(STATE_PATH).get("seen", {})
    return {key: str(entry.get("text") or key) for key, entry in seen.items()
            if isinstance(entry, dict) and entry.get("alerted")}


def valid_name(value: object) -> bool:
    return isinstance(value, str) and bool(value) and ":" not in value


def judge(host: dict, now: float) -> tuple[list[Problem], set[str]]:
    """One well-named host entry: its problems, and the exact keys it re-judged.

    A key is "re-judged" only when this run evaluated the evidence that produces
    it: `<id>:state` and `<id>:age` for each well-formed, configured observation,
    and `malformed` only when an observation list is actually present (absent or
    null evidence judges nothing, gate r3).
    """
    name = host["name"]
    malformed_key = f"backup:{name}:malformed"
    observations = host.get("backup_observations")
    if observations is None:
        return [], set()
    if not isinstance(observations, list):
        return [Problem(malformed_key, f"{name}: Pharos reports its backups in an unexpected shape; "
                                       f"they are unwatched.")], set()
    seen = epoch(host.get("last_seen"))
    silent = seen is None or now - seen > STALE_SECONDS
    found: list[Problem] = []
    judged = {malformed_key}
    unreadable = 0
    for observation in observations:
        ident = observation.get("id") if isinstance(observation, dict) else None
        if not valid_name(ident):
            unreadable += 1
            continue
        state = observation.get("state")
        state = state if isinstance(state, str) and state else "unknown"
        # Deliberately unconfigured: nothing to judge, so an open alert stays open.
        if state == "not-configured" or observation.get("configured") == "disabled":
            continue
        key = f"backup:{name}:{ident}"
        judged |= {f"{key}:state", f"{key}:age"}
        label = str(observation.get("label") or ident)
        summary = str(observation.get("summary") or "no summary")

        # Same rule as Pharos 1's backup alert. The age check below still applies.
        suppressed = ((host.get("preferences") or {}).get("alerts") or {}).get("suppress_backup")
        if state not in QUIET_STATES and not suppressed:
            found.append(Problem(f"{key}:state", f"{name}: {label} reports {state} ({summary})."))

        limit_hours = MAX_AGE_HOURS.get(str(observation.get("schedule") or ""), DEFAULT_MAX_AGE_HOURS)
        last = epoch(observation.get("last_success_at"))
        if last is None:
            found.append(Problem(f"{key}:age", f"{name}: {label} has never recorded a successful run."))
            continue
        age_hours = (now - last) / 3600.0
        if age_hours <= limit_hours:
            continue
        text = (f"{name}: {label} last succeeded {age_hours:.1f} h ago (limit {limit_hours} h). "
                f"Check the {ident} job on {name}.")
        if silent:
            heard = f"has not heard from {name} for {int((now - seen) // 60)} min" if seen else f"has no last-seen time for {name}"
            text += f" Pharos {heard}, so this status may be older still."
        found.append(Problem(f"{key}:age", text))
    if unreadable:
        found.append(Problem(malformed_key, f"{name}: {unreadable} backup observation(s) in an unexpected shape; "
                                            f"those backups are unwatched."))
    return found, judged


def collect() -> list[Problem]:
    """This run's problems, plus every announced problem it could not re-judge.

    The one rule: an announced problem clears only when this run evaluated
    exactly its evidence and found it clean. Any missing or malformed evidence
    (unusable store, unnamed entry, host gone from Pharos, broken observation)
    therefore keeps the alert open instead of reading as a recovery. The store
    problem is evaluated on every run; the entry check only when the list was read.
    """
    found: list[Problem] = []
    judged = {"backup:store"}
    try:
        hosts = load_store(STORE_PATH)
    except Exception as error:  # noqa: BLE001
        hosts = []
        found.append(Problem("backup:store", f"pharosd store unusable at {STORE_PATH} ({type(error).__name__}); "
                                             f"fleet backups are currently unwatched."))
    else:
        # The entry check is evidence only once the host list was read (gate r3).
        judged.add("backup:store:entry")
        named = [h for h in hosts if isinstance(h, dict) and valid_name(h.get("name"))]
        if len(named) < len(hosts):
            found.append(Problem("backup:store:entry", f"pharosd store holds {len(hosts) - len(named)} host "
                                                       f"entr(y/ies) without a usable name; their backups are unwatched."))
        now = time.time()
        for host in sorted(named, key=lambda h: h["name"]):
            try:
                problems, host_judged = judge(host, now)
            except Exception as error:  # noqa: BLE001
                problems, host_judged = [Problem(f"backup:{host['name']}:malformed",
                                                 f"{host['name']}: Pharos backup data could not be judged "
                                                 f"({type(error).__name__}); its backups are unwatched.")], set()
            found.extend(problems)
            judged |= host_judged
        if not any(key.endswith(":age") for key in judged):
            found.append(Problem("backup:store", "pharosd store lists no backup observations; "
                                                 "fleet backups are currently unwatched."))
    current = {problem.key for problem in found}
    found += [Problem(key, text) for key, text in announced().items()
              if key.startswith("backup:") and key not in judged and key not in current]
    return found


def aeon_dump() -> list[Problem]:
    """csb1's AEON dump: `run` is the last run's result, `age` the published dump.

    Unreadable evidence is a problem under the same key, so it never reads as a
    recovery. While a run is in progress, systemd has already reset the last
    result: an announced `run` problem stays open until the new run ends.
    """
    found: list[Problem] = []
    key = "aeon-dump:run"
    try:
        shown = subprocess.run([SYSTEMCTL, "show", "--property=ActiveState,Result", AEON_DUMP_UNIT],
                               capture_output=True, text=True, timeout=10, check=True).stdout
        unit = dict(line.split("=", 1) for line in shown.splitlines())
        active, result = unit["ActiveState"], unit["Result"]
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        found.append(Problem(key, f"csb1: the state of {AEON_DUMP_UNIT} is unreadable ({type(error).__name__})."))
    else:
        if active in ("activating", "deactivating"):
            found += [Problem(key, text) for open_key, text in announced().items() if open_key == key]
        elif result != "success":
            found.append(Problem(key, f"csb1: the nightly AEON database dump failed ({result}); the previous dump "
                                      f"is kept. Check: journalctl -u {AEON_DUMP_UNIT}"))
    key = "aeon-dump:age"
    try:
        made = datetime.strptime(Path(AEON_DUMP_STAMP).read_text().strip(), "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except (OSError, ValueError) as error:
        found.append(Problem(key, f"csb1: the AEON database dump has no readable timestamp ({type(error).__name__})."))
    else:
        age_hours = (time.time() - made) / 3600.0
        if age_hours > DEFAULT_MAX_AGE_HOURS:
            found.append(Problem(key, f"csb1: the newest AEON database dump is {age_hours:.1f} h old "
                                      f"(limit {DEFAULT_MAX_AGE_HOURS} h). Check: systemctl status {AEON_DUMP_UNIT}"))
    return found


def render(announced: list[str], cleared: list[str]) -> str:
    lines: list[str] = []
    if announced:
        lines += ["\U0001f4be Fleet backups:"] + [f"• {item}" for item in announced]
    if cleared:
        lines += ["✅ Cleared — no longer failing:"] + [f"• {item}" for item in cleared]
    return "\n".join(lines)


def main() -> int:
    target = engine.env_file_value(NOTIFICATION_ENV, "WATCHTOWER_NOTIFICATION_URL")
    if not target:
        print("notification target missing")
        return engine.EXIT_UNDELIVERED
    try:
        sender = engine.shoutrrr_telegram_sender(target)
    except ValueError as error:
        print(f"notification target unusable: {error}")
        return engine.EXIT_UNDELIVERED
    return engine.run_cycle(STATE_PATH, time.time(), lambda: collect() + aeon_dump(), render, sender)


if __name__ == "__main__":
    raise SystemExit(main())
