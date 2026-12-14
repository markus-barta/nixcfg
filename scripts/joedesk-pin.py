"""Recognize only a JoeDesk board pin PR. Any uncertainty selects full CI."""

import json
import os
import re
import subprocess
import sys


PIN_FILES = {
    b"flake.lock",
    b"flake.nix",
    b"hosts/csb0/docker/joe-board/README.md",
    b"hosts/csb0/docs/RUNBOOK.md",
    b"hosts/csb0/joedesk-release.json",
    b"scripts/rehearse-joedesk.mjs",
    # A watched filename, not a script invoked here (T113).
    b"tests/" + b"T100-joedesk-release.py",
}


def git(*args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", *args], stderr=subprocess.PIPE, timeout=30
    )


def pin_files(diff):
    # --raw -z gives metadata/path pairs. Reject additions, deletions, mode
    # changes and symlinks. --no-renames exposes both sides of any move.
    fields = diff.split(b"\0")
    return (
        len(fields) == 2 * len(PIN_FILES) + 1 and fields[-1] == b""
        and set(fields[1::2]) == PIN_FILES
        and all(row.startswith(b":100644 100644 ") and row.endswith(b" M")
                for row in fields[:-1:2])
    )


def pin_diff(base, head):
    diff = git("diff", "--raw", "--no-renames", "--no-ext-diff", "--no-textconv",
               "--ignore-submodules=none", "-z", base, head, "--")
    if not pin_files(diff):
        return False

    # These two files are shared by every host. A simultaneous nixpkgs
    # update or other flake edit must still exercise the entire fleet.
    before, after = (json.loads(git("show", f"{rev}:flake.lock")) for rev in (base, head))
    old, new = (lock["nodes"]["joedesk"] for lock in (before, after))
    old_rev, new_rev = old["locked"]["rev"], new["locked"]["rev"]
    if (old_rev == new_rev or not re.fullmatch("[0-9a-f]{40}", new_rev)
            or new["original"]["rev"] != new_rev):
        return False
    for field in ("rev", "lastModified", "narHash"):
        old["locked"][field] = new["locked"][field]
    old["original"]["rev"] = new_rev
    if json.dumps(before, sort_keys=True) != json.dumps(after, sort_keys=True):
        return False

    original = git("show", f"{base}:flake.nix")
    url = f'url = "github:markus-barta/joedesk/{old_rev}";'.encode()
    replacement = f'url = "github:markus-barta/joedesk/{new_rev}";'.encode()
    return (original.count(url) == 1
            and original.replace(url, replacement) == git("show", f"{head}:flake.nix"))


def classify(event, base, head, merge):
    if event != "pull_request" or not all(
        re.fullmatch("[0-9a-f]{40}", sha) and sha != "0" * 40 for sha in (base, head, merge)
    ):
        return False
    try:
        # Check both GitHub's PR diff and the actual tree tested in Actions.
        # A file already absorbed into main can disappear from the latter.
        ancestor = git("merge-base", "--all", base, head).decode().strip()
        return (bool(re.fullmatch("[0-9a-f]{40}", ancestor))
                and pin_diff(ancestor, head) and pin_diff(base, merge))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        print("JoeDesk pin diff unavailable or malformed, running full CI", file=sys.stderr)
        return False


if __name__ == "__main__":
    keys = ("EVENT_NAME", "BASE_SHA", "HEAD_SHA", "MERGE_SHA")
    pin = classify(*(os.environ.get(key, "") for key in keys))
    print("joedesk_only=" + str(pin).lower())
