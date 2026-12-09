#!/usr/bin/env python3
"""One read-only Darwin sample; launchd schedules this without overlapping jobs."""

import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


HOST_LOAD_DIR = "@hostLoadDir@"
SYSCTL = "/usr/sbin/sysctl"
PMSET = "/usr/bin/pmset"


def read_command(*args):
    # Three bounded calls keep a failed sample below the 15-second interval.
    # Never forward command output (including errors) to the agent log.
    return subprocess.run(
        args, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, timeout=3,
    ).stdout


def parse_therm(text):
    fields = {
        "cpuSpeedLimit": r"CPU_Speed_Limit",
        "cpuSchedulerLimit": r"CPU_Scheduler_Limit",
        "cpuAvailableCpus": r"CPU_Available_CPUs",
        "thermalWarningLevel": r"Thermal Warning Level",
    }
    result = {}
    for key, label in fields.items():
        matches = re.findall(
            rf"^[ \t]*{label}[ \t]*[:=][ \t]*([0-9]+)[ \t]*$", text,
            re.MULTILINE | re.IGNORECASE,
        )
        result[key] = int(matches[0]) if len(matches) == 1 else None
    # "No thermal warning level has been recorded" is absence, not measured 0.
    return result


def sample():
    at_ms = time.time_ns() // 1_000_000
    load_text = read_command(SYSCTL, "-n", "vm.loadavg").strip()
    number = r"([0-9]+(?:\.[0-9]+)?)"
    match = re.fullmatch(rf"\{{\s*{number}\s+{number}\s+{number}\s*\}}", load_text)
    if match is None:
        raise ValueError("invalid load average")
    loads = list(map(float, match.groups()))
    if not all(math.isfinite(value) for value in loads):
        raise ValueError("non-finite load average")
    ncpu_text = read_command(SYSCTL, "-n", "hw.ncpu").strip()
    if re.fullmatch(r"[0-9]+", ncpu_text) is None or int(ncpu_text) < 1:
        raise ValueError("invalid CPU count")
    therm = parse_therm(read_command(PMSET, "-g", "therm"))
    return {
        "v": 1, "atMs": at_ms,
        "load1": loads[0], "load5": loads[1], "load15": loads[2],
        "ncpu": int(ncpu_text), "therm": therm,
    }


def publish(directory, data):
    # Serialize before touching the destination. Readers see either the entire
    # previous object or the entire new one, including during I/O failure.
    payload = json.dumps(data, allow_nan=False, separators=(",", ":")) + "\n"
    directory.mkdir(mode=0o755, parents=True, exist_ok=True)
    directory.chmod(0o755)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=directory,
        prefix=".host-load-", suffix=".tmp", delete=False,
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), 0o644)
            os.replace(temporary, directory / "host-load.json")
        finally:
            temporary.unlink(missing_ok=True)


def main():
    try:
        publish(Path(HOST_LOAD_DIR), sample())
    except (OSError, ValueError, subprocess.SubprocessError):
        print("ci-host-load: sample failed; previous file retained", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
