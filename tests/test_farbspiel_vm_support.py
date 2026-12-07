"""Exercise synthetic Sky fixture transitions without a VM or real /run access."""

import errno
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "farbspiel_vm_support", Path(__file__).with_name("farbspiel-v3-vm-support.py"),
)
support = importlib.util.module_from_spec(spec)
spec.loader.exec_module(support)


class SkyTransitions(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ops967-vm-fixture-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for directory in ("run/agenix", "run/credstore", "var/lib/ops890"):
            (self.root / directory).mkdir(parents=True)
        original_rename = Path.rename

        def mapped_path(path):
            assert path.startswith(("/run/", "/var/lib/ops890/"))
            return self.root / path.lstrip("/")

        def rename(source, destination):
            # Model /run tmpfs vs /var without requiring privileged mounts.
            if source.relative_to(self.root).parts[0] != destination.relative_to(self.root).parts[0]:
                raise OSError(errno.EXDEV, "synthetic cross-device rename")
            return original_rename(source, destination)

        path_patch = patch.object(support, "Path", mapped_path)
        rename_patch = patch.object(Path, "rename", rename)
        path_patch.start()
        rename_patch.start()
        self.addCleanup(path_patch.stop)
        self.addCleanup(rename_patch.stop)

    def test_all_four_cases_and_removal_preserve_evidence(self):
        token = self.root / "run/agenix/hsb1-lightycon-lametric-sky-key"
        alias = self.root / "run/credstore/hsb1-lightycon-lametric-sky-key"
        for version, present in (("v1", False), ("v1", True), ("v2", False), ("v2", True)):
            with self.subTest(version=version, present=present):
                support.set_sky(present)
                self.assertEqual(token.exists(), present)
                self.assertEqual(alias.is_symlink(), present)
                self.assertEqual((self.root / "var/lib/ops890/sky-state").read_text(),
                                 "present" if present else "absent")
                if present:
                    self.assertEqual(alias.resolve(strict=True), token)
                    self.assertEqual(token.stat().st_mode & 0o777, 0o400)
        retired_token = self.root / "run/ops890-retired-sky-agenix"
        retired_alias = self.root / "run/ops890-retired-sky-credstore"
        self.assertEqual(retired_token.read_bytes(), token.read_bytes())
        self.assertTrue(retired_alias.is_symlink())
        self.assertEqual(retired_alias.readlink(), alias.readlink())

    def test_existing_retirement_evidence_is_never_overwritten(self):
        support.set_sky(True)
        retired = self.root / "run/ops890-retired-sky-credstore"
        retired.write_text("previous evidence")
        with self.assertRaises(AssertionError):
            support.set_sky(False)
        self.assertEqual(retired.read_text(), "previous evidence")

    def test_unexpected_alias_is_never_retired(self):
        other = self.root / "run/agenix/unexpected"
        other.write_text("synthetic")
        alias = self.root / "run/credstore/hsb1-lightycon-lametric-sky-key"
        alias.symlink_to(other)
        with self.assertRaises(AssertionError):
            support.set_sky(False)
        self.assertEqual(alias.resolve(strict=True), other)


if __name__ == "__main__":
    unittest.main()
