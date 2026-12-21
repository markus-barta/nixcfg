"""Exercise the service's manifest reader without provisioning a root-owned directory."""

import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "modules/joedesk-chain/bin/lib/manifest.py"
spec = importlib.util.spec_from_file_location("manifest", SOURCE)
manifest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manifest)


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
            opened.assert_not_called()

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
