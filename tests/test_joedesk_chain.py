"""Exercise the chain's filesystem boundaries without provisioning a host."""

import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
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
        self.tmp = self.home / "tmp"
        self.scratch = self.tmp / "jd-bin-scratch-0123aBcD"
        self.scratch.mkdir(parents=True)
        self.outside = self.home / "jobs"
        self.outside.mkdir()
        self.evidence = self.outside / "r70-chain.status"
        self.evidence.write_text("keep")

    def mounted(self):
        # Simulate a distinct parent device. All opens and deletes remain real.
        original = os.stat

        def lookup(path, *args, **kwargs):
            if path == ".." and "dir_fd" in kwargs:
                return SimpleNamespace(st_dev=-1)
            return original(path, *args, **kwargs)

        self.enterContext(patch.object(os, "stat", lookup))
        return self.enterContext(patch.object(os, "fstatvfs"))

    def test_same_filesystem_refused_before_any_sweep(self):
        for reserve in (20 * storage.GIB, None):
            with self.assertRaisesRegex(ValueError, "separate filesystem"):
                storage.maintain(reserve_bytes=reserve)
            self.assertTrue(self.scratch.exists())

    @patch.object(storage, "check_pool")
    def test_space_checked_after_sweep_only_at_start(self, check_pool):
        space = self.mounted()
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
        dataset = f"tank/apps/chain\t{20 * gib}\t{7 * gib}\n"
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
                self.assertEqual(
                    query.call_args_list,
                    [
                        call(command + ["name,quota,used", storage.HOME], encoding="ascii"),
                        call(command + ["available", "tank"], encoding="ascii"),
                    ],
                )

    def test_invalid_zfs_properties_fail_closed(self):
        for dataset, available in (
            ("tank\t200\t70", "300"),
            ("-x/chain\t200\t70", "300"),
            ("tank/chain\tnone\t70", "300"),
            ("tank/chain\t0\t0", "300"),
            ("tank/chain\t200\t201", "300"),
            ("tank/chain\t200\t70", "123G"),
            ("tank/chain\t200\t70", "300\n301"),
        ):
            with (
                self.subTest(dataset=dataset, available=available),
                patch.object(storage.subprocess, "check_output", side_effect=[dataset, available]),
                self.assertRaises(ValueError),
            ):
                storage.check_pool(0)

    def test_discard_private_archive_and_read_only_store_without_following_links(self):
        self.mounted()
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
        self.mounted()
        original = os.open

        def swap(path, flags, *, dir_fd):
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
        self.mounted()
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
