"""OPS-284: what a Mac answers when it is asked for its free space. The script is the real one."""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "modules/uzumaki/free-space.pl"


def ask(volume: str, network: str, length: str) -> list[str]:
    """One question, answered the way launchd starts the script: the connection is stdin and stdout."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        with socket.create_connection(server.getsockname(), timeout=10) as client:
            connection, _ = server.accept()
            with connection:
                subprocess.run(
                    ["perl", str(SCRIPT), volume, network, length],
                    stdin=connection, stdout=connection, stderr=connection, check=False,
                )
            with client.makefile("r") as answer:
                return answer.read().splitlines()


class FreeSpaceMac(unittest.TestCase):
    def test_the_numbers_of_the_disk(self):
        line, end = ask("/", "127.0.0.0", "8")
        name, free, total = line.split("\t")
        disk = shutil.disk_usage("/")
        self.assertEqual((name, end), ("Data", "ok"))
        self.assertEqual(int(total) // 1024, disk.total // 1024)
        self.assertAlmostEqual(int(free) / disk.total, disk.free / disk.total, delta=0.02)

    def test_only_the_tailnet_gets_an_answer(self):
        self.assertEqual(ask("/", "100.64.0.0", "10"), [])
        self.assertEqual(ask("/", "127.0.0.1", "32")[-1], "ok")
        self.assertEqual(ask("/", "127.0.0.2", "32"), [])

    def test_no_answer_for_a_volume_that_is_not_there(self):
        self.assertNotIn("ok", ask("/gone", "127.0.0.0", "8"))
        self.assertNotIn("ok", ask(str(REPO), "127.0.0.0", "8"))

    def test_agent(self):
        """launchd listens on the port csb0 asks and hands over the tailnet as the only network."""
        agent = json.loads(
            subprocess.check_output(
                [
                    "nix-instantiate", "--eval", "--strict", "--json", "--expr",
                    """
(import ./modules/uzumaki/free-space.nix {
  lib = { mkEnableOption = _: null; mkIf = _: value: value; };
  pkgs.stdenv.hostPlatform.isDarwin = true;
  config.uzumaki.freeSpace.enable = true;
}).config.launchd.agents.free-space.config
""",
                ],
                cwd=REPO,
                text=True,
            )
        )
        self.assertEqual(agent["ProgramArguments"][0], "/usr/bin/perl")
        self.assertEqual(agent["ProgramArguments"][2:], ["/System/Volumes/Data", "100.64.0.0", "10"])
        self.assertEqual(agent["Sockets"]["Listeners"]["SockServiceName"], "9110")
        self.assertEqual(agent["inetdCompatibility"], {"Wait": False})

    def test_one_user_per_mac(self):
        """Two listeners on one port do not work, and a second user would answer for the same disk."""
        having = sorted(
            str(path.relative_to(REPO))
            for path in (REPO / "hosts").glob("mbp*/*.nix")
            if "freeSpace.enable = true;" in path.read_text()
        )
        self.assertEqual(having, ["hosts/mbp2606/home-ci.nix", "hosts/mbp2607/home.nix"])
        # home-ci.nix imports single modules, the other one gets them all.
        for path in ("hosts/mbp2606/home-ci.nix", "modules/uzumaki/home-manager.nix"):
            self.assertRegex((REPO / path).read_text(), r"(?m)^ *\S*/free-space\.nix\b")


if __name__ == "__main__":
    unittest.main()
