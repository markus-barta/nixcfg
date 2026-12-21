"""Read one root-controlled manifest. Emit three lines of data for Bash."""

import json
import os
from pathlib import Path
import re
import stat
import sys


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def validate(data, instance):
    if type(data) is not dict or set(data) != {"release", "prevRelease", "mergeSha", "summary"}:
        raise ValueError("unexpected manifest fields")
    release, previous = data["release"], data["prevRelease"]
    if type(release) is not int or release <= 0 or str(release) != instance:
        raise ValueError("release does not match instance")
    if type(previous) is not int or previous <= 0:
        raise ValueError("invalid prevRelease")
    sha, summary = data["mergeSha"], data["summary"]
    if not isinstance(sha, str) or not re.fullmatch(r"[a-fA-F0-9]{40}", sha):
        raise ValueError("invalid mergeSha")
    if not isinstance(summary, str) or not summary.strip() or re.search(
        r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]", summary
    ):
        raise ValueError("expected single-line summary")
    return previous, sha.lower(), summary


def read_manifest(directory, instance):
    # A writable parent could replace an otherwise read-only directory.
    if directory.resolve(strict=True) != directory or any(
        os.access(parent, os.W_OK) for parent in directory.parents
    ):
        raise ValueError("unsafe manifest path")
    info = directory.stat()
    if (info.st_uid, info.st_gid, info.st_mode) != (0, os.getegid(), stat.S_IFDIR | 0o750):
        raise ValueError("expected root-owned manifest directory mode 0750")
    path = directory / f"r{instance}.json"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as stream:
        info = os.fstat(fd)
        if (info.st_uid, info.st_gid, info.st_mode) != (0, os.getegid(), stat.S_IFREG | 0o640):
            raise ValueError("expected root-owned regular manifest mode 0640")
        return validate(json.load(stream, object_pairs_hook=unique_object), instance)


if __name__ == "__main__":
    try:
        print(*read_manifest(Path(sys.argv[1]), sys.argv[2]), sep="\n")
    except (OSError, ValueError) as error:
        sys.exit(f"Invalid JoeDesk manifest: {error}")
