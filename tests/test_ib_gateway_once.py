"""OPS-1127: at most one Java start, and with it the typed password, per ib-gateway container.

Runs the real ibcstart.sh of IBC 3.24.2 (the same file as in the pinned image) through
the container's entry script, with a fake java that ends in each way that makes IBC
start it again. Nix fetches the file, by the hash that the entry script demands.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ENTRY = Path(__file__).resolve().parents[1] / "modules" / "ib-gateway-session" / "ib-gateway-once.sh"
FETCH = """let
  known = builtins.match ".*\nknown ([0-9a-f]{64})\n.*\nknown .*" (builtins.readFile ./ib-gateway-once.sh);
in builtins.readFile (builtins.fetchurl {
  url = "https://raw.githubusercontent.com/IbcAlpha/IBC/3.24.2/resources/scripts/ibcstart.sh";
  sha256 = builtins.head known;
})"""
# What one run of Java leaves behind; the third one always ends for good.
FAKE_JAVA = """#!/bin/bash
case "$*" in *XshowSettings*) echo '    java.runtime.version = 17' >&2; exit 0 ;; esac
echo "$*" >>"$FAKE/starts"
rm -f "$TWS_SETTINGS_PATH/abc/autorestart" # used up
[ "$(wc -l <"$FAKE/starts")" -ge 3 ] && exit 0
for arg; do case "$arg" in -Dibcsessionid=*) id="${arg#*=}" ;; esac; done
"""
ENDINGS = {
    "refused login: cold restart": 'touch "$TWS_SETTINGS_PATH/COLDRESTART$id"; exit 0',
    "own restart: saved token": 'mkdir -p "$TWS_SETTINGS_PATH/abc"; touch "$TWS_SETTINGS_PATH/abc/autorestart"; exit 0',
    "second factor timeout": "exit 1111",
    "login dialog timeout": "exit 1112",
}
# Like the image's run.sh: ibcstart.sh in the background, and its end is the end of the container.
RUN = """#!/bin/bash
"$IBC_PATH/scripts/ibcstart.sh" 10.50 -g "--tws-path=$FAKE/Jts" "--ibc-path=$IBC_PATH" \\
  "--ibc-ini=$IBC_PATH/config.ini" --on2fatimeout=restart "--tws-settings-path=$TWS_SETTINGS_PATH" &
wait $!
"""


@unittest.skipUnless(shutil.which("nix-instantiate"), "only Nix can fetch the real ibcstart.sh")
class OneLoginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        fetched = subprocess.run(
            ["nix-instantiate", "--eval", "--json", "--expr", FETCH],
            cwd=ENTRY.parent, capture_output=True, text=True, check=False,
        )
        if fetched.returncode:
            raise AssertionError(fetched.stderr)
        cls.ibcstart = json.loads(fetched.stdout)

    def container(self, ending: str) -> dict[str, str]:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        program = root / "Jts" / "ibgateway" / "10.50"
        for path in ("ibc/scripts", "scripts", "settings", "Jts/ibgateway/10.50/jars", "Jts/ibgateway/10.50/.install4j"):
            (root / path).mkdir(parents=True)
        (root / "ibc" / "config.ini").touch()
        (program / "ibgateway.vmoptions").write_text("-Xmx768m\n")
        (program / ".install4j" / "i4jparams.conf").write_text('<variable name="javaOptions" value="" />\n')
        (program / ".install4j" / "inst_jre.cfg").write_text(f"{root}/jre\n")
        (root / "ibc" / "scripts" / "ibcstart.sh").write_text(self.ibcstart)
        for path, text in (("scripts/run.sh", RUN), ("jre/bin/java", FAKE_JAVA + ending + "\n")):
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
        for path in ("ibc/scripts/ibcstart.sh", "scripts/run.sh", "jre/bin/java"):
            (root / path).chmod(0o755)
        return {
            "PATH": os.environ["PATH"], "HOME": str(root), "FAKE": str(root), "OSTYPE": "linux-gnu",
            "IBC_PATH": str(root / "ibc"), "SCRIPT_PATH": str(root / "scripts"),
            "TWS_SETTINGS_PATH": str(root / "settings"),
        }

    def start(self, env: dict[str, str], entry: str = str(ENTRY)) -> tuple[int, list[str], str]:
        """Start the container; return its exit code, every start of Java so far and the log."""
        result = subprocess.run(["bash", entry], env=env, capture_output=True, text=True, timeout=60, check=False)
        starts = Path(env["FAKE"], "starts")
        return result.returncode, starts.read_text().splitlines() if starts.exists() else [], result.stdout

    def test_one_start_however_java_ends(self) -> None:
        for name, ending in ENDINGS.items():
            with self.subTest(name):
                env = self.container(ending)
                self.assertEqual(len(self.start(env, env["SCRIPT_PATH"] + "/run.sh")[1]), 3, "the image alone repeats")
                env = self.container(ending)
                _, starts, log = self.start(env)
                self.assertEqual(len(starts), 1)
                self.assertIn("ibcalpha.ibc.IbcGateway", starts[0])
                self.assertIn("Gateway finished", log)

    def test_second_start_of_the_same_container_starts_nothing(self) -> None:
        env = self.container("exit 0")
        self.assertEqual((self.start(env)[0], len(self.start(env)[1])), (0, 1))
        self.assertEqual(self.start(env)[0], 1)

    def test_any_other_ibcstart_starts_nothing(self) -> None:
        for change in ("\n", None):
            env = self.container("exit 0")
            script = Path(env["IBC_PATH"], "scripts", "ibcstart.sh")
            if change:
                script.write_text(script.read_text() + change)
            else:
                script.unlink()
            code, starts, log = self.start(env)
            self.assertEqual((code, starts), (1, []))
            self.assertNotIn("Starting", log)

    def test_saved_token_never_replaces_the_password_login(self) -> None:
        env = self.container("exit 0")
        settings = Path(env["TWS_SETTINGS_PATH"])
        outside = Path(env["FAKE"], "outside")
        for directory in (settings / "abc", outside):
            directory.mkdir()
            (directory / "autorestart").touch()
        (settings / "abc" / "ibg.xml").touch()
        (settings / "link").symlink_to(outside)
        _, starts, log = self.start(env)
        self.assertIn("autorestart file not found: full authentication will be required", log)
        self.assertNotIn("-Drestart", starts[0])
        self.assertTrue((settings / "abc" / "ibg.xml").exists() and (outside / "autorestart").exists())
        # A token that cannot be removed: no login at all.
        env = self.container("exit 0")
        token = Path(env["TWS_SETTINGS_PATH"], "abc", "autorestart")
        token.parent.mkdir()
        token.touch()
        token.parent.chmod(0o500)
        self.addCleanup(token.parent.chmod, 0o700)
        if os.geteuid():
            code, starts, _ = self.start(env)
            self.assertEqual((code != 0, starts), (True, []))


if __name__ == "__main__":
    unittest.main()
