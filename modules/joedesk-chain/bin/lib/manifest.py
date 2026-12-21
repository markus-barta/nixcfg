"""Read a root-controlled manifest or verify a release-specific OPS approval."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import stat
import sys

DEFAULT_MANIFEST_DIR = "@manifestDir@"


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def validate(data, instance):
    if type(data) is not dict or set(data) != {"release", "prevRelease", "mergeSha", "summary"}:
        raise ValueError("unexpected manifest fields")
    release, previous = data["release"], data["prevRelease"]
    if type(release) is not int or release <= 0 or release != instance:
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


def read_input(instance, *, approval):
    if not re.fullmatch(r"[1-9][0-9]*", instance):
        raise ValueError("expected a positive decimal release number")
    number = int(instance)
    directory = Path(DEFAULT_MANIFEST_DIR)
    if not directory.is_absolute() or ".." in directory.parts:
        raise ValueError("unsafe manifest path")

    # Pin each ancestor and reject service-writable parents before descending.
    with ExitStack() as stack:
        dir_fd = None
        for part in directory.parts:
            if dir_fd is not None and os.access(".", os.W_OK, dir_fd=dir_fd):
                raise ValueError("unsafe manifest path")
            dir_fd = os.open(part, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
            stack.callback(os.close, dir_fd)
        info = os.fstat(dir_fd)
        if (info.st_uid, info.st_gid, info.st_mode) != (0, os.getegid(), stat.S_IFDIR | 0o750):
            raise ValueError("expected root-owned manifest directory mode 0750")
        name = f"r{number}-nixcfg-main-free.flag" if approval else f"r{number}.json"
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            fd = os.open(name, flags, dir_fd=dir_fd)
        except FileNotFoundError:
            if approval:
                return False
            raise
        stack.callback(os.close, fd)
        info = os.fstat(fd)
        if (info.st_uid, info.st_gid, info.st_mode) != (0, os.getegid(), stat.S_IFREG | 0o640):
            raise ValueError("expected root-owned regular file mode 0640")
        if info.st_nlink != 1:
            raise ValueError("expected a single link")
        if approval:
            if info.st_size != 0:
                raise ValueError("approval flag must be empty")
            return True
        with os.fdopen(fd, encoding="utf-8", closefd=False) as stream:
            return validate(json.load(stream, object_pairs_hook=unique_object), number)


def read_manifest(instance):
    return read_input(instance, approval=False)


def approved(instance):
    return read_input(instance, approval=True)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--approval":
            # Missing approval is the only retryable condition.
            sys.exit(0 if approved(sys.argv[2]) else 75)
        if len(sys.argv) != 2:
            raise ValueError("expected one release number")
        print(*read_manifest(sys.argv[1]), sep="\n")
    except (OSError, ValueError) as error:
        sys.exit(f"Invalid JoeDesk input: {error}")
