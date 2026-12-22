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
case "$1 $2" in
"ps --all") kind=container ;;
"image ls") kind=image ;;
"network ls") kind=network ;;
*) exit 1 ;;
esac
[ "$DOWN" != "$kind" ] || exit 1
[ "$LEFT" != "$kind" ] || echo "t75-fixture-$kind"
"""
END = SCRIPT.read_text().splitlines()[-1]  # It only sets the message; the cleanup prints it.
PASSED = "csb1_traefik_3713_isolated=passed"


class CleanupTests(unittest.TestCase):
    def finish(self, status, *, left="", down="", locked=False, reached=True):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "docker").write_text(DOCKER)
            (root / "docker").chmod(0o755)
            work = root / "work"
            (work / "acme").mkdir(parents=True)
            (work / "acme/acme.json").touch()
            if locked:
                (work / "acme").chmod(0o500)
            program = (f"set -euo pipefail\nPREFIX=t75-fixture NET=n PROXY=p EDGE=e BACKEND=b BACKEND_IMAGE=b:fixture TRAEFIK_INDEX_DIGEST=d work='{work}'\n"
                       f"report_failure() {{ :; }}\n{BLOCK}\n[ {status} -eq 0 ] || exit {status}\n{END if reached else ':'}\n")
            result = subprocess.run(["bash", "-c", program], capture_output=True, text=True, timeout=30,
                                    env={"PATH": f"{root}:{os.environ['PATH']}", "LEFT": left, "DOWN": down})
            present = work.exists()
            if locked:
                (work / "acme").chmod(0o700)
            # The proof may only be reported as passed when all of it, with the cleanup, succeeded.
            self.assertEqual(PASSED in result.stdout, reached and result.returncode == 0, result.stdout)
            return result.returncode, result.stderr, present

    def test_a_clean_end_keeps_the_result_and_removes_the_work_directory(self):
        self.assertEqual(self.finish(0), (0, "", False))
        self.assertEqual(self.finish(7), (7, "", False))

    def test_each_leftover_is_named_and_fails_a_passed_proof(self):
        for kind in ("container", "image", "network"):
            with self.subTest(kind=kind):
                status, message, present = self.finish(0, left=kind)
                self.assertEqual((status, present), (1, False))
                self.assertIn(f"cleanup left behind: t75-fixture-{kind}\n", message)
                status, message, _ = self.finish(7, left=kind)
                self.assertEqual(status, 7)
                self.assertIn(f"t75-fixture-{kind}", message)

    def test_a_silent_docker_is_no_clean_end(self):
        for kind in ("container", "image", "network"):
            with self.subTest(kind=kind):
                status, message, _ = self.finish(0, down=kind)
                self.assertEqual(status, 1)
                self.assertIn("docker does not answer", message)

    def test_a_proof_that_never_reached_its_end_reports_no_pass(self):
        self.finish(0, reached=False)

    @unittest.skipIf(os.geteuid() == 0, "root removes a locked directory too")
    def test_a_work_directory_that_stays_is_named(self):
        status, message, present = self.finish(0, locked=True)
        self.assertEqual((status, present), (1, True))
        self.assertIn("/work", message)


if __name__ == "__main__":
    unittest.main()
