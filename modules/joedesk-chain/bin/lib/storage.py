"""Run under the chain lock as joedesk-chain, before start and after stop."""

from contextlib import contextmanager
import os
import re
import stat
import sys


HOME = "/var/lib/joedesk-chain"
GIB = 1024**3


@contextmanager
def directory(name, parent=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid():
            raise ValueError("directory not owned by the service")
        if parent is not None and info.st_dev != os.fstat(parent).st_dev:
            raise ValueError("unexpected nested filesystem")
        yield fd
    finally:
        os.close(fd)


def discard(parent, name):
    # Pin every directory before changing its mode. Nix stores have 0555
    # directories. Unlinking files needs write access only on the parent,
    # so even a hard-linked file outside scratch cannot have its mode changed.
    with directory(name, parent) as fd:
        info = os.fstat(fd)
        if not info.st_mode & stat.S_IWUSR:
            os.fchmod(fd, stat.S_IMODE(info.st_mode) | stat.S_IWUSR)
        with os.scandir(fd) as entries:
            for entry in entries:
                child = entry.stat(follow_symlinks=False)
                if child.st_uid != os.geteuid() or child.st_dev != info.st_dev:
                    raise ValueError("unexpected owner or filesystem in scratch")
                if stat.S_ISDIR(child.st_mode):
                    discard(fd, entry.name)
                else:
                    os.unlink(entry.name, dir_fd=fd)
    os.rmdir(name, dir_fd=parent)


def sweep(home):
    with directory("tmp", home) as tmp, os.scandir(tmp) as entries:
        for entry in entries:
            if re.fullmatch(r"jd-bin-scratch-[A-Za-z0-9]{8}", entry.name) and entry.is_dir(
                follow_symlinks=False
            ):
                discard(tmp, entry.name)


def maintain(*, starting):
    with directory(HOME) as home:
        if os.fstat(home).st_dev == os.stat("..", dir_fd=home).st_dev:
            raise ValueError("service state requires a separate filesystem")
        sweep(home)
        if starting:
            # Check the effective filesystem limits after reclaiming abandoned
            # stores. The persistent hard limit is the dataset's ZFS quota.
            space = os.fstatvfs(home)
            if space.f_blocks * space.f_frsize > 20 * GIB:
                raise ValueError("filesystem exceeds 20 GiB, check the dataset quota")
            if space.f_bavail * space.f_frsize < 4 * GIB:
                raise ValueError("less than 4 GiB available after scratch cleanup")


if __name__ == "__main__":
    if sys.argv[1:] not in (["prepare"], ["cleanup"]):
        sys.exit("Expected prepare or cleanup")
    try:
        maintain(starting=sys.argv[1] == "prepare")
    except (OSError, ValueError) as error:
        sys.exit(f"JoeDesk storage check failed: {error}")
