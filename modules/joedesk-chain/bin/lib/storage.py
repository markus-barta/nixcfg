"""Pin and lock the chain dataset before setup, execution or cleanup."""

from contextlib import contextmanager
import fcntl
import os
import pwd
import re
import signal
import stat
import subprocess
import sys


HOME = "/var/lib/joedesk-chain"
DATASET = "zroot/joedesk-chain"
DRIVER = os.path.join(os.path.dirname(os.path.dirname(__file__)), "jd-chain-run")
ZFS = "@zfs@"
GIB = 1024**3
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return line.split()[1]
    raise ValueError("missing mount ID")


def verify_mount(home):
    # Match the open directory, not a covered mount with the same pathname.
    # ReadWritePaths can bind a subdirectory of the wrong filesystem here.
    mounted = mount_id(home)
    with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as mounts:
        for line in mounts:
            before, _, after = line.partition(" - ")
            fields = before.split()
            if fields[0] == mounted:
                if fields[3:5] == ["/", HOME] and after.split()[:2] == ["zfs", DATASET]:
                    return
                break
    raise ValueError(f"{HOME} must be the root of ZFS dataset {DATASET}")


@contextmanager
def locked_dataset(*, initializing=False):
    home = os.open(HOME, DIRECTORY)
    try:
        verify_mount(home)
        if not initializing and os.fstat(home).st_uid != os.geteuid():
            raise ValueError("dataset not owned by the service")
        # A lock file would itself need a safe parent before the first start.
        # All instances, including a failed contender's stop hook, lock this inode.
        fcntl.flock(home, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield home
    finally:
        os.close(home)


def initialize():
    # Only this step needs root. Never follow entries in service-writable state
    # with elevated privileges.
    with locked_dataset(initializing=True) as home:
        user = pwd.getpwnam("joedesk-chain")
        info = os.fstat(home)
        if stat.S_IMODE(info.st_mode) != 0o700:
            os.fchmod(home, 0o700)
        if (info.st_uid, info.st_gid) != (user.pw_uid, user.pw_gid):
            os.fchown(home, user.pw_uid, user.pw_gid)


@contextmanager
def directory(name, parent):
    fd = os.open(name, DIRECTORY, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid():
            raise ValueError("directory not owned by the service")
        if info.st_dev != os.fstat(parent).st_dev or mount_id(fd) != mount_id(parent):
            raise ValueError("unexpected nested filesystem")
        yield fd
    finally:
        os.close(fd)


def prepare_directories(home):
    for name in ("repos", "state", "tmp", "jobs"):
        try:
            os.mkdir(name, 0o700, dir_fd=home)
        except FileExistsError:
            pass
        with directory(name, home) as fd:
            info = os.fstat(fd)
            if info.st_gid != os.getegid():
                raise ValueError("unexpected directory group")
            if stat.S_IMODE(info.st_mode) != 0o700:
                os.fchmod(fd, 0o700)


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


def zfs_list(properties, target):
    return subprocess.check_output(
        [ZFS, "list", "-Hp", "-o", properties, target],
        encoding="ascii",
        close_fds=True,
        pass_fds=(),
    ).removesuffix("\n")


def zfs_bytes(value):
    if not value.isdecimal():
        raise ValueError("expected a ZFS byte count")
    return int(value)


def check_pool(reserve_bytes):
    # Resolve the mounted filesystem, including legacy mountpoints. Its own
    # available space is quota-limited, so query the pool root separately.
    dataset, quota, used = zfs_list("name,quota,used", HOME).split("\t")
    if dataset != DATASET:
        raise ValueError(f"expected ZFS dataset {DATASET}")
    pool = DATASET.split("/")[0]
    quota, used = zfs_bytes(quota), zfs_bytes(used)
    if not used < quota <= 20 * GIB:
        raise ValueError("invalid ZFS dataset quota or usage")
    available = zfs_bytes(zfs_list("available", pool))
    required = quota - used + reserve_bytes
    if available < required:
        raise ValueError(
            f"ZFS pool {pool} has {available} bytes available, need {required} including reserve"
        )


def maintain(*, reserve_bytes):
    with locked_dataset() as home:
        if reserve_bytes is not None:
            prepare_directories(home)
        sweep(home)
        if reserve_bytes is not None:
            # Check the effective filesystem limits after reclaiming abandoned
            # stores. The persistent hard limit is the dataset's ZFS quota.
            space = os.fstatvfs(home)
            if space.f_blocks * space.f_frsize > 20 * GIB:
                raise ValueError("filesystem exceeds 20 GiB, check the dataset quota")
            if space.f_bavail * space.f_frsize < 4 * GIB:
                raise ValueError("less than 4 GiB available after scratch cleanup")
            check_pool(reserve_bytes)


def run(release):
    child = None
    pending = []

    def forward(signum, _frame):
        if child is None:
            # A stop can arrive while Popen is still creating the session.
            pending.append(signum)
        elif child.returncode is None:
            try:
                os.killpg(child.pid, signum)
            except ProcessLookupError:
                pass  # The group exited while we were waiting.

    # Only the supervisor holds the lock. An inherited directory descriptor
    # would expose service state even inside the builder's mount namespace.
    with locked_dataset() as home, directory("jobs", home) as jobs:
        os.fchdir(jobs)
        previous = {}
        try:
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                previous[sig] = signal.signal(sig, forward)
            with subprocess.Popen(
                [DRIVER, release], close_fds=True, pass_fds=(), start_new_session=True
            ) as child:
                for sig in pending:
                    forward(sig, None)
                status = child.wait()
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
    return status if status >= 0 else 128 - status


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["init"]:
            initialize()
        elif sys.argv[1:] == ["cleanup"]:
            maintain(reserve_bytes=None)
        elif len(sys.argv) == 3 and sys.argv[1] == "prepare" and sys.argv[2].isdecimal():
            maintain(reserve_bytes=int(sys.argv[2]))
        elif len(sys.argv) == 3 and sys.argv[1] == "run" and re.fullmatch(r"[1-9][0-9]*", sys.argv[2]):
            sys.exit(run(sys.argv[2]))
        else:
            sys.exit("Expected init, prepare <reserve-bytes>, run <release> or cleanup")
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"JoeDesk storage check failed: {error}")
