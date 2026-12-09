#!/usr/bin/env python3
"""One read-only Darwin sample; launchd schedules this without overlapping jobs."""

import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time


HOST_LOAD_DIR = "@hostLoadDir@"
HOST_LOAD_STATUS = "@hostLoadStatus@"
SYSCTL = "/usr/sbin/sysctl"
PMSET = "/usr/bin/pmset"


def read_command(*args):
    # Two bounded calls keep a failed sample below the 15-second interval.
    # Never forward command output (including errors) to the agent log.
    return subprocess.run(
        args, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, timeout=3,
        env={"LC_ALL": "C", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
    ).stdout


def parse_therm(text):
    # All fields are best-effort: null unless exactly one unambiguous standalone
    # label/value line is found. Full-line matching excludes leading timestamps.
    # These parser labels are not a guarantee of any Intel pmset output format.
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


class SampleError(Exception):
    """Only a fixed stage name may reach the log, never a command value."""


def sample():
    try:
        loads = os.getloadavg()
        if len(loads) != 3 or not all(math.isfinite(value) and value >= 0 for value in loads):
            raise ValueError("invalid load average")
    except (OSError, ValueError):
        raise SampleError("load") from None
    try:
        # Preserve hw.ncpu semantics rather than depending on Python's CPU policy.
        ncpu_text = read_command(SYSCTL, "-n", "hw.ncpu").strip()
        if re.fullmatch(r"[0-9]+", ncpu_text) is None or int(ncpu_text) < 1:
            raise ValueError("invalid CPU count")
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SampleError("ncpu") from None
    try:
        therm = parse_therm(read_command(PMSET, "-g", "therm"))
    except (OSError, ValueError, subprocess.SubprocessError):
        therm = parse_therm("")
    return {
        "v": 1, "atMs": time.time_ns() // 1_000_000,
        "load1": loads[0], "load5": loads[1], "load15": loads[2],
        "ncpu": int(ncpu_text), "therm": therm,
    }


def prepare_directory(directory):
    try:
        info = directory.lstat()
    except FileNotFoundError:
        directory.mkdir(mode=0o755, parents=True, exist_ok=True)
        info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise OSError("unsafe sample directory")
    # Open without following a swapped symlink; chmod only the checked directory.
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(descriptor).st_uid != os.getuid():
            raise OSError("foreign sample directory")
        os.fchmod(descriptor, 0o755)
    finally:
        os.close(descriptor)


def publish(directory, data):
    # Serialize before touching the destination. Readers see either the entire
    # previous object or the entire new one, including during I/O failure.
    payload = json.dumps(data, allow_nan=False, separators=(",", ":")) + "\n"
    prepare_directory(directory)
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


def report_state(state):
    # launchd starts a fresh process each tick. Keep only a fixed state/reason
    # in the private ci-vm tree so persistent failures do not grow the log.
    status = Path(HOST_LOAD_STATUS)
    try:
        parent = os.open(status.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if os.fstat(parent).st_uid != os.getuid():
                return
            descriptor = os.open(status.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
                                 0o600, dir_fd=parent)
        finally:
            os.close(parent)
        with os.fdopen(descriptor, "r+", encoding="ascii") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                return
            previous = stream.read(32).strip()
            if previous == state:
                return
            stream.seek(0)
            stream.write(state + "\n")
            stream.truncate()
        if state != "ok":
            print(f"ci-host-load: sample failed ({state}); previous file retained", file=sys.stderr)
        elif previous:
            print("ci-host-load: sample recovered", file=sys.stderr)
    except (OSError, UnicodeError):
        # Without writable private state, stay silent rather than log each tick.
        pass


def terminate(signum, _frame):
    # SystemExit unwinds publish's finally block, removing an interrupted temp.
    raise SystemExit(128 + signum)


def main():
    previous_handler = signal.signal(signal.SIGTERM, terminate)
    reason = "directory"
    try:
        prepare_directory(Path(HOST_LOAD_DIR))
        data = sample()
        reason = "publish"
        publish(Path(HOST_LOAD_DIR), data)
    except SampleError as error:
        report_state(str(error))
        return 1
    except (OSError, ValueError):
        report_state(reason)
        return 1
    else:
        report_state("ok")
        return 0
    finally:
        signal.signal(signal.SIGTERM, previous_handler)


if __name__ == "__main__":
    sys.exit(main())
