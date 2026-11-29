"""Single process-group signal boundary; persisted ownership is Linux-only."""

import os
from pathlib import Path
import re
import sys


def group_identity(pgid, *, proc_root=Path("/proc")):
    """Return the leader's kernel start tick, or None when unverifiable."""
    if type(pgid) is not int or pgid <= 1:
        return None
    try:
        stat = (Path(proc_root) / str(int(pgid)) / "stat").read_text()
        # comm is parenthesized and may itself contain spaces and ')'.
        pid, rest = stat.split(" (", 1)
        fields = rest.rsplit(") ", 1)[1].split()
        if (int(pid) != pgid or int(fields[2]) != pgid or int(fields[3]) != pgid):
            return None
        start = int(fields[19])  # /proc stat field 22; fields[0] is state.
        return start if start > 0 else None
    except (OSError, ValueError, IndexError):
        return None


def group_record(pgid):
    start = group_identity(pgid)
    if start is None:
        print("process_group: identity_unverifiable", file=sys.stderr)
        raise RuntimeError("group_identity_unverifiable")
    return f"hausnetz-cd.pgid.v1 {pgid} {start}\n"


def parse_group_record(value):
    match = re.fullmatch(r"hausnetz-cd\.pgid\.v1 ([1-9][0-9]*) ([1-9][0-9]*)\n", value)
    if match is None:
        return None
    try:
        pgid, start = map(int, match.groups())
    except ValueError:
        return None
    return (pgid, start) if pgid > 1 else None


def kill_group(pgid, sig, *, identity=None, proc_root=Path("/proc")):
    """Signal an owned group; return a closed refusal reason, or None.

    Live Popen handles need no persisted identity, including after the leader
    exits. File-derived groups MUST supply their recorded kernel start tick
    for delivered signals. Signal-zero liveness probes need no identity.
    Valid calls preserve killpg's exceptions (including signal-zero probes).
    """
    if type(pgid) is not int:
        reason = "invalid_group_type"
    elif pgid <= 1:
        reason = "invalid_group_id"
    elif identity is not None and (type(identity) is not int or identity <= 0
                                  or group_identity(pgid, proc_root=proc_root) != identity):
        reason = "group_identity_mismatch"
    else:
        os.killpg(pgid, sig)
        return None
    print("process_group: " + reason, file=sys.stderr)
    return reason
