"""OPS-284: what a Mac answers when it is asked for its free space. The script is the real one."""

from __future__ import annotations

import json
import re
import shutil
import socket
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "modules/uzumaki/free-space.pl"


def ask(volume: str, asker: str) -> list[str]:
    """One question, answered the way launchd starts the script: the connection is stdin, stdout and stderr."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        with socket.create_connection(server.getsockname(), timeout=10) as client:
            connection, _ = server.accept()
            with connection:
                subprocess.run(
                    ["perl", str(SCRIPT), volume, asker],
                    stdin=connection, stdout=connection, stderr=connection, check=False,
                )
            with client.makefile("r") as answer:
                return answer.read().splitlines()


class FreeSpaceMac(unittest.TestCase):
    def test_the_numbers_of_the_disk(self):
        line, end = ask("/", "127.0.0.1")
        name, free, total = line.split("\t")
        disk = shutil.disk_usage("/")
        self.assertEqual((name, end), ("Data", "ok"))
        self.assertEqual(int(total) // 1024, disk.total // 1024)
        self.assertAlmostEqual(int(free) / disk.total, disk.free / disk.total, delta=0.02)

    def test_only_csb0_gets_an_answer(self):
        self.assertEqual(ask("/", "100.64.0.8"), [])
        self.assertEqual(ask("/", "127.0.0.2"), [])

    def test_no_answer_for_a_volume_that_is_not_there(self):
        self.assertEqual(ask("/gone", "127.0.0.1"), [])
        self.assertEqual(ask(str(REPO), "127.0.0.1"), [])

    def test_agents_of_the_accounts(self):
        """One account per Mac listens, on the port csb0 asks, and hands over csb0 as the only asker."""
        agents = json.loads(
            subprocess.check_output(
                [
                    "nix", "eval", "--json", ".#homeConfigurations", "--apply",
                    """
homes: builtins.listToAttrs (map (name: {
  inherit name;
  value = let agent = homes.${name}.config.launchd.agents.free-space or { enable = false; }; in
    if agent.enable then {
      arguments = agent.config.ProgramArguments;
      listener = { inherit (agent.config.Sockets.Listeners) SockServiceName SockType SockFamily; };
      wait = agent.config.inetdCompatibility.Wait;
      script = builtins.readFile (builtins.elemAt agent.config.ProgramArguments 1);
    } else null;
}) [ "markus@mbp2607" "ci@mbp2606" "mba@mbp2606" "mailina@mbp2606" ])
""",
                ],
                cwd=REPO,
                text=True,
            )
        )
        self.assertEqual({name for name, agent in agents.items() if agent}, {"markus@mbp2607", "ci@mbp2606"})
        csb0 = re.search(r'tailnetAddress = "([\d.]+)";', (REPO / "hosts/csb0/configuration.nix").read_text())[1]
        for agent in filter(None, agents.values()):
            perl, _, *arguments = agent["arguments"]
            self.assertEqual([perl, *arguments], ["/usr/bin/perl", "/System/Volumes/Data", csb0])
            self.assertEqual(agent["script"], SCRIPT.read_text())
            self.assertEqual(agent["listener"], {"SockServiceName": "9110", "SockType": "stream", "SockFamily": "IPv4"})
            self.assertIs(agent["wait"], False)


if __name__ == "__main__":
    unittest.main()
