"""OPS-454: T75 removes what it created, and fails when something stays behind. No Docker is contacted."""

import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("T75-csb1-traefik-3713-isolated.sh")
# Everything between the cleanup function and the line that arms it, run with a docker that removes nothing.
BLOCK = re.search(r"^cleanup\(\) \{$.*?^trap \S+ EXIT$", SCRIPT.read_text(), re.M | re.S)[0]
DOCKER = """#!/bin/sh
case "$1" in
ps) [ -z "$DOCKER_DOWN" ] || exit 1; [ -z "$LEFT" ] || echo "$LEFT" ;;
rm) exit 1 ;;
image | network) [ "$2" = ls ] ;;
esac
"""


class CleanupTests(unittest.TestCase):
    def finish(self, status, *, left="", down="", locked=False):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "docker").write_text(DOCKER)
            (root / "docker").chmod(0o755)
            work = root / "work"
            (work / "acme").mkdir(parents=True)
            (work / "acme/acme.json").touch()
            if locked:
                (work / "acme").chmod(0o500)
            program = (f"set -euo pipefail\nPREFIX=t75-fixture NET=n PROXY=p EDGE=e BACKEND=b BACKEND_IMAGE=b:fixture work='{work}'\n"
                       f"report_failure() {{ :; }}\n{BLOCK}\nexit {status}\n")
            result = subprocess.run(["bash", "-c", program], capture_output=True, text=True, timeout=30,
                                    env={"PATH": f"{root}:{os.environ['PATH']}", "LEFT": left, "DOCKER_DOWN": down})
            present = work.exists()
            if locked:
                (work / "acme").chmod(0o700)
            return result.returncode, result.stderr, present

    def test_a_clean_end_keeps_the_result_and_removes_the_work_directory(self):
        self.assertEqual(self.finish(0), (0, "", False))
        self.assertEqual(self.finish(7), (7, "", False))

    def test_a_leftover_is_named_and_fails_a_passed_proof(self):
        status, message, present = self.finish(0, left="t75-fixture-traefik")
        self.assertEqual((status, present), (1, False))
        self.assertIn("cleanup left behind: t75-fixture-traefik", message)
        status, message, _ = self.finish(7, left="t75-fixture-traefik")
        self.assertEqual(status, 7)
        self.assertIn("t75-fixture-traefik", message)

    def test_a_silent_docker_is_no_clean_end(self):
        status, message, _ = self.finish(0, down="1")
        self.assertEqual(status, 1)
        self.assertIn("docker does not answer", message)

    @unittest.skipIf(os.geteuid() == 0, "root removes a locked directory too")
    def test_a_work_directory_that_stays_is_named(self):
        status, message, present = self.finish(0, locked=True)
        self.assertEqual((status, present), (1, True))
        self.assertIn("/work", message)


if __name__ == "__main__":
    unittest.main()
