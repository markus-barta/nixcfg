"""Exercise the chain's filesystem boundaries without provisioning a host."""

import importlib.util
import io
import json
import os
from pathlib import Path
import select
import signal
import stat
import subprocess
import sys
import tempfile
from textwrap import dedent
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch


def load_helper(name):
    source = Path(__file__).resolve().parents[1] / "modules/joedesk-chain/bin/lib" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


manifest = load_helper("manifest")
storage = load_helper("storage")


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(storage, "HOME", str(self.home)))
        self.mounts = f"42 1 0:80 / {self.home} rw - zfs zroot/joedesk-chain rw\n"
        self.enterContext(patch.object(storage, "open", self.proc_file, create=True))

    def proc_file(self, path, **kwargs):
        # Keep directory opens, permissions, locks and deletion real.
        if path == "/proc/self/mountinfo":
            return io.StringIO(self.mounts)
        self.assertRegex(path, r"^/proc/self/fdinfo/[0-9]+$")
        return io.StringIO("pos:\t0\nmnt_id:\t42\n")

    def seed_state(self):
        self.tmp = self.home / "tmp"
        self.scratch = self.tmp / "jd-bin-scratch-0123aBcD"
        self.scratch.mkdir(parents=True)
        self.outside = self.home / "jobs"
        self.outside.mkdir()
        self.evidence = self.outside / "r70-chain.status"
        self.evidence.write_text("keep")

    @patch.object(storage, "check_pool")
    @patch.object(os, "fstatvfs")
    def test_fresh_dataset_and_repeat_start(self, space, check_pool):
        self.home.chmod(0o755)
        service = SimpleNamespace(pw_uid=os.geteuid(), pw_gid=os.getegid())
        space.return_value = SimpleNamespace(f_blocks=20, f_bavail=4, f_frsize=storage.GIB)
        with patch.object(storage.pwd, "getpwnam", return_value=service):
            storage.initialize()
        storage.maintain(reserve_bytes=123)
        self.assertEqual({p.name for p in self.home.iterdir()}, {"repos", "state", "tmp", "jobs"})
        (self.home / "repos").chmod(0o755)
        storage.maintain(reserve_bytes=123)
        for path in [self.home, *self.home.iterdir()]:
            info = path.stat()
            self.assertTrue(stat.S_ISDIR(info.st_mode))
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o700)
            self.assertEqual((info.st_uid, info.st_gid), (service.pw_uid, service.pw_gid))
        check_pool.assert_called_with(123)

    def test_init_chowns_only_the_verified_dataset_root(self):
        self.seed_state()
        service = SimpleNamespace(pw_uid=os.geteuid() + 1, pw_gid=os.getegid() + 1)

        def verify_chown(fd, uid, gid):
            self.assertTrue(os.path.samestat(os.fstat(fd), self.home.stat()))
            self.assertEqual((uid, gid), (service.pw_uid, service.pw_gid))

        with (
            patch.object(storage.pwd, "getpwnam", return_value=service),
            patch.object(os, "fchown", side_effect=verify_chown) as chown,
        ):
            storage.initialize()
            chown.assert_called_once()
        self.assertTrue(self.scratch.exists())

    def invalid_mounts(self):
        good = self.mounts
        wrong = good.replace("zroot/joedesk-chain", "zroot/other")
        return (
            "42 1 0:80 / / rw - zfs zroot/root rw\n",
            wrong,
            good.replace(" - zfs ", " - ext4 "),
            good.replace(" / ", " /subdir "),
            good.replace("42 ", "41 ") + wrong,
        )

    @patch.object(os, "fchown")
    @patch.object(os, "fchmod")
    def test_refuse_initialization_and_creation_on_wrong_mount(self, chmod, chown):
        for mounts in self.invalid_mounts():
            with self.subTest(mounts=mounts), patch.object(self, "mounts", mounts):
                with self.assertRaisesRegex(ValueError, "ZFS dataset"):
                    storage.initialize()
                with self.assertRaisesRegex(ValueError, "ZFS dataset"):
                    storage.maintain(reserve_bytes=0)
                self.assertEqual(list(self.home.iterdir()), [])
        chmod.assert_not_called()
        chown.assert_not_called()

    def test_both_sweeps_refuse_wrong_mount_before_touching_state(self):
        self.seed_state()
        for mounts in self.invalid_mounts():
            for reserve in (20 * storage.GIB, None):
                with self.subTest(mounts=mounts, reserve=reserve), patch.object(self, "mounts", mounts):
                    with self.assertRaisesRegex(ValueError, "ZFS dataset"):
                        storage.maintain(reserve_bytes=reserve)
                    self.assertTrue(self.scratch.exists())
                    self.assertEqual(self.evidence.read_text(), "keep")
                    self.assertEqual(set(self.home.iterdir()), {self.tmp, self.outside})

    def test_refuse_nested_bind_mount_before_sweeping(self):
        self.seed_state()
        with patch.object(storage, "mount_id", side_effect=["42", "43", "42"]):
            with self.assertRaisesRegex(ValueError, "nested filesystem"):
                storage.maintain(reserve_bytes=None)
        self.assertTrue(self.scratch.exists())

    def start_driver(self, body):
        # Isolate the supervisor's signal handlers and cwd from the test runner.
        driver = self.home / "jd-chain-run"
        driver.write_text(f"#!{sys.executable} -I\n" + dedent(body))
        driver.chmod(0o700)
        bootstrap = dedent("""
            import os, storage, sys
            storage.HOME = sys.argv[1]
            storage.DRIVER = os.path.join(storage.HOME, "jd-chain-run")
            storage.verify_mount = lambda fd: None
            sys.exit(storage.run("70"))
        """)
        supervisor = subprocess.Popen(
            [sys.executable, "-EB", "-c", bootstrap, str(self.home)],
            cwd=Path(storage.__file__).parent,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.enterContext(supervisor)
        self.addCleanup(supervisor.kill)
        return supervisor

    def driver_line(self, supervisor):
        self.assertTrue(select.select([supervisor.stdout], [], [], 5)[0], "driver timed out")
        return supervisor.stdout.readline().strip()

    def test_driver_enters_jobs_without_inheriting_the_dataset_lock(self):
        self.seed_state()
        supervisor = self.start_driver("""
            import json, os, sys
            targets = []
            for name in os.listdir("/proc/self/fd"):
                try:
                    targets.append(os.readlink("/proc/self/fd/" + name))
                except FileNotFoundError:
                    pass  # listdir's own descriptor has already closed.
            print(json.dumps([os.getcwd(), sys.argv[1:], targets]), flush=True)
            input()
            sys.exit(75)
        """)
        cwd, args, targets = json.loads(self.driver_line(supervisor))
        self.assertEqual((Path(cwd), args), (self.outside, ["70"]))
        self.assertNotIn(str(self.home), targets)
        self.assertNotIn(str(self.outside), targets)
        for reserve in (0, None):
            with self.assertRaises(BlockingIOError):
                storage.maintain(reserve_bytes=reserve)
        self.assertTrue(self.scratch.exists())
        supervisor.communicate("\n", timeout=5)
        self.assertEqual(supervisor.returncode, 75)
        storage.maintain(reserve_bytes=None)
        self.assertFalse(self.scratch.exists())

    def test_driver_signal_exit_status(self):
        self.seed_state()
        supervisor = self.start_driver("""
            import signal
            signal.raise_signal(signal.SIGTERM)
        """)
        self.assertEqual(supervisor.wait(timeout=5), 128 + signal.SIGTERM)

    def test_supervisor_forwards_stop_and_keeps_lock_until_driver_exits(self):
        self.seed_state()
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with self.subTest(sig=sig):
                supervisor = self.start_driver("""
                    import os, signal
                    signals = {signal.SIGTERM, signal.SIGINT, signal.SIGHUP}
                    signal.pthread_sigmask(signal.SIG_BLOCK, signals)
                    assert os.getsid(0) == os.getpid()
                    print("ready", flush=True)
                    print(signal.sigtimedwait(signals, 5).si_signo, flush=True)
                    input()
                """)
                self.assertEqual(self.driver_line(supervisor), "ready")
                supervisor.send_signal(sig)
                self.assertEqual(int(self.driver_line(supervisor)), sig)
                with self.assertRaises(BlockingIOError):
                    storage.maintain(reserve_bytes=None)
                supervisor.communicate("\n", timeout=5)
                self.assertEqual(supervisor.returncode, 0)
                with storage.locked_dataset() as home:
                    self.assertFalse(os.get_inheritable(home))

    @patch.object(storage, "check_pool")
    @patch.object(os, "fstatvfs")
    def test_space_checked_after_sweep_only_at_start(self, space, check_pool):
        self.seed_state()
        blocks = storage.GIB // 4096
        space.return_value = SimpleNamespace(f_blocks=20 * blocks, f_bavail=4 * blocks - 1, f_frsize=4096)
        with self.assertRaisesRegex(ValueError, "less than 4 GiB"):
            storage.maintain(reserve_bytes=123)
        self.assertFalse(self.scratch.exists())
        space.return_value.f_bavail += 1
        storage.maintain(reserve_bytes=123)
        space.return_value.f_blocks += 1
        with self.assertRaisesRegex(ValueError, "exceeds 20 GiB"):
            storage.maintain(reserve_bytes=123)
        self.scratch.mkdir()
        space.reset_mock()
        storage.maintain(reserve_bytes=None)
        space.assert_not_called()
        check_pool.assert_called_once_with(123)
        self.assertFalse(self.scratch.exists())

    def test_pool_must_cover_unused_quota_and_reserve(self):
        gib = storage.GIB
        dataset = f"zroot/joedesk-chain\t{20 * gib}\t{7 * gib}\n"
        command = [storage.ZFS, "list", "-Hp", "-o"]
        for available, reserve, accepted in (
            (6 * gib, 20 * gib, False),
            (123 * gib, 20 * gib, True),
            (33 * gib - 1, 20 * gib, False),
            (33 * gib, 20 * gib, True),
            (33 * gib, 20 * gib + 1, False),
        ):
            with (
                self.subTest(available=available, reserve=reserve),
                patch.object(storage.subprocess, "check_output", side_effect=[dataset, f"{available}\n"]) as query,
            ):
                if accepted:
                    storage.check_pool(reserve)
                else:
                    with self.assertRaisesRegex(ValueError, "including reserve"):
                        storage.check_pool(reserve)
                options = dict(encoding="ascii", close_fds=True, pass_fds=())
                self.assertEqual(
                    query.call_args_list,
                    [
                        call(command + ["name,quota,used", storage.HOME], **options),
                        call(command + ["available", "zroot"], **options),
                    ],
                )

    def test_invalid_zfs_properties_fail_closed(self):
        for dataset, available in (
            ("tank\t200\t70", "300"),
            ("-x/chain\t200\t70", "300"),
            ("zroot/other\t200\t70", "300"),
            ("zroot/joedesk-chain\tnone\t70", "300"),
            ("zroot/joedesk-chain\t0\t0", "300"),
            ("zroot/joedesk-chain\t200\t201", "300"),
            ("zroot/joedesk-chain\t200\t70", "123G"),
            ("zroot/joedesk-chain\t200\t70", "300\n301"),
        ):
            with (
                self.subTest(dataset=dataset, available=available),
                patch.object(storage.subprocess, "check_output", side_effect=[dataset, available]),
                self.assertRaises(ValueError),
            ):
                storage.check_pool(0)

    def test_discard_private_archive_and_read_only_store_without_following_links(self):
        self.seed_state()
        (self.scratch / "source.tar.gz").write_bytes(b"fixture")
        store = self.scratch / "prefetch/nix/store"
        store.mkdir(parents=True)
        (store / "symlink").symlink_to(self.outside)
        (store / "hardlink").hardlink_to(self.evidence)
        self.evidence.chmod(0o400)
        store.chmod(0o555)
        store.parent.chmod(0o555)
        other = self.tmp / "jd-bin-scratch-other"
        other.mkdir()
        alias = self.tmp / "jd-bin-scratch-ABCDEFGH"
        alias.symlink_to(self.outside)
        (self.tmp / "jd-bin-scratch-12345678").mkdir()
        storage.maintain(reserve_bytes=None)
        self.assertEqual(set(self.tmp.iterdir()), {other, alias})
        self.assertTrue(alias.is_symlink())
        self.assertEqual(self.evidence.read_text(), "keep")
        self.assertEqual(stat.S_IMODE(self.evidence.stat().st_mode), 0o400)

    def test_refuse_redirected_tmp_and_swapped_scratch(self):
        self.seed_state()
        original = os.open

        def swap(path, flags, *, dir_fd=None):
            if path == self.scratch.name:
                self.scratch.rename(self.tmp / "moved")
                self.scratch.symlink_to(self.outside)
            return original(path, flags, dir_fd=dir_fd)

        with patch.object(os, "open", swap), self.assertRaises(OSError):
            storage.maintain(reserve_bytes=0)
        self.tmp.rename(self.home / "original")
        self.tmp.symlink_to("original")
        with self.assertRaises(OSError):
            storage.maintain(reserve_bytes=None)
        self.assertEqual(self.evidence.read_text(), "keep")

    def test_refuse_another_owners_store(self):
        self.seed_state()
        store = self.scratch / "prefetch"
        store.mkdir()
        inode = store.stat().st_ino
        original = os.fstat

        def wrong_owner(fd):
            fields = list(original(fd))
            if fields[stat.ST_INO] == inode:
                fields[stat.ST_UID] += 1
            return os.stat_result(fields)

        with patch.object(os, "fstat", wrong_owner), self.assertRaisesRegex(ValueError, "owned"):
            storage.maintain(reserve_bytes=0)
        self.assertTrue(store.exists())


class ManifestTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.directory = root / "manifests"
        self.directory.mkdir()
        self.directory.chmod(0o750)
        self.file = self.directory / "r70.json"
        self.data = dict(release=70, prevRelease=69, mergeSha="AB" * 20, summary="Paper trades")
        self.file.write_text(json.dumps(self.data))
        self.file.chmod(0o640)
        self.enterContext(patch.object(manifest, "DEFAULT_MANIFEST_DIR", str(self.directory)))
        # Model only root ownership and non-writable ancestors. Keep real file types,
        # modes, descriptor-relative lookup and symlink handling.
        fstat = os.fstat

        def root_owned(fd):
            fields = list(fstat(fd))
            fields[stat.ST_UID] = 0
            return os.stat_result(fields)

        self.enterContext(patch.object(os, "fstat", root_owned))
        self.access = self.enterContext(patch.object(os, "access", return_value=False))

    def test_instance_is_canonical_ascii_before_open(self):
        with patch.object(os, "open") as opened:
            for value in ("", "0", "070", "-70", "+70", "7_0", "７０", "70\n", "../70"):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    manifest.read_manifest(value)
                with self.subTest(value=value), self.assertRaises(ValueError):
                    manifest.approved(value)
            opened.assert_not_called()

    def test_approval_is_release_specific_and_revocable(self):
        flag = self.directory / "r70-nixcfg-main-free.flag"
        (self.directory / "nixcfg-main-free.flag").touch()
        self.assertFalse(manifest.approved("70"))
        flag.touch(mode=0o640)
        flag.chmod(0o640)
        self.assertFalse(manifest.approved("71"))
        self.assertTrue(manifest.approved("70"))
        flag.rename(self.directory / "withdrawn")
        self.assertFalse(manifest.approved("70"))

    def test_premerge_recheck_rejects_replaced_approval(self):
        flag = self.directory / "r70-nixcfg-main-free.flag"
        flag.touch()
        flag.chmod(0o640)
        self.assertTrue(manifest.approved("70"))
        # A replacement during the policy and remote main reads must pass
        # the same checks as the original flag that released the hold.
        flag.rename(self.directory / "withdrawn")
        flag.symlink_to("withdrawn")
        with self.assertRaises(OSError):
            manifest.approved("70")

    def test_nonempty_hold_note_is_not_approval(self):
        flag = self.directory / "r70-nixcfg-main-free.flag"
        flag.write_text("HOLD until OPS releases main\n")
        flag.chmod(0o640)
        with self.assertRaisesRegex(ValueError, "must be empty"):
            manifest.approved("70")

    def test_provisioned_inputs_require_the_service_group(self):
        flag = self.directory / "r70-nixcfg-main-free.flag"
        flag.touch()
        flag.chmod(0o640)
        root_owned = os.fstat

        def wrong_group(fd):
            fields = list(root_owned(fd))
            if stat.S_ISREG(fields[stat.ST_MODE]):
                fields[stat.ST_GID] = os.getegid() + 1
            return os.stat_result(fields)

        with patch.object(os, "fstat", wrong_group):
            for reader in (manifest.read_manifest, manifest.approved):
                with self.subTest(reader=reader), self.assertRaisesRegex(ValueError, "0640"):
                    reader("70")

    def test_approval_must_be_a_root_controlled_regular_file(self):
        flag = self.directory / "r70-nixcfg-main-free.flag"
        flag.symlink_to(self.file)
        with self.assertRaises(OSError):
            manifest.approved("70")
        flag.unlink()
        flag.hardlink_to(self.file)
        with self.assertRaisesRegex(ValueError, "single link"):
            manifest.approved("70")
        flag.unlink()
        flag.touch()
        flag.chmod(0o660)
        with self.assertRaisesRegex(ValueError, "0640"):
            manifest.approved("70")
        flag.chmod(0o640)
        root_owned = os.fstat

        def service_owned(fd):
            info = root_owned(fd)
            if stat.S_ISDIR(info.st_mode):
                return info
            fields = list(info)
            fields[stat.ST_UID] = 1000
            return os.stat_result(fields)

        with patch.object(os, "fstat", service_owned), self.assertRaisesRegex(ValueError, "root-owned"):
            manifest.approved("70")
        self.access.return_value = True
        with self.assertRaisesRegex(ValueError, "unsafe"):
            manifest.approved("70")

    def test_lookup_stays_in_checked_directory(self):
        original_open = os.open

        def swap(path, flags, *, dir_fd):
            if path == "r70.json":
                self.directory.rename(self.directory.with_name("original"))
                self.directory.mkdir()
            return original_open(path, flags, dir_fd=dir_fd)

        with patch.object(os, "open", swap):
            self.assertEqual(manifest.read_manifest("70"), (69, "ab" * 20, "Paper trades"))
            self.assertFalse(self.file.exists())

    def test_directory_and_file_checks(self):
        self.access.return_value = True
        with self.assertRaisesRegex(ValueError, "unsafe"):
            manifest.read_manifest("70")
        self.access.return_value = False
        self.directory.chmod(0o770)
        with self.assertRaisesRegex(ValueError, "0750"):
            manifest.read_manifest("70")
        self.directory.chmod(0o750)
        self.file.chmod(0o660)
        with self.assertRaisesRegex(ValueError, "0640"):
            manifest.read_manifest("70")

    def test_refuses_symlinks_to_otherwise_valid_inputs(self):
        alias = self.directory.with_name("alias")
        alias.symlink_to(self.directory)
        with patch.object(manifest, "DEFAULT_MANIFEST_DIR", str(alias)):
            with self.assertRaises(OSError):
                manifest.read_manifest("70")
        original = self.file.rename(self.directory / "other.json")
        self.file.symlink_to(original)
        with self.assertRaises(OSError):
            manifest.read_manifest("70")

    def test_rejects_mismatched_and_ambiguous_manifests(self):
        for change in (dict(release=71), dict(prevRelease=True), dict(summary="a\nb")):
            self.file.write_text(json.dumps(self.data | change))
            with self.assertRaises(ValueError):
                manifest.read_manifest("70")
        self.file.write_text('{"release":70,' + json.dumps(self.data)[1:])
        with self.assertRaisesRegex(ValueError, "duplicate key"):
            manifest.read_manifest("70")


if __name__ == "__main__":
    unittest.main()
