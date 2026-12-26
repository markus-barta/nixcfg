"""OPS-284: what a server answers when it is asked for its free space.

The script is the real one. Stand-ins: `zfs` and `df` (their documented output).
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "modules/shared/free-space.sh"

ZFS = """#!/usr/bin/env bash
[ "$*" = "list -Hp -d0 -o name,used,avail" ] || exit 64
printf '%s' "$POOLS"
exit "${ZFS_STATUS:-0}"
"""
# --output=target,used,avail; an unknown path is an error, an unmounted one answers with the disk below.
DF = """#!/usr/bin/env bash
[ "$1 $2 $3" = "--output=target,used,avail -B1 --" ] || exit 64
echo "Mounted on         Used     Avail"
case "$4" in
/) echo "/ 100 300" ;;
/boot) echo "/boot 90 10" ;;
/mnt/unplugged) echo "/ 100 300" ;;
*) echo "df: $4: No such file or directory" >&2; exit 1 ;;
esac
"""


class FreeSpace(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name, text in (("zfs", ZFS), ("df", DF)):
            (self.root / name).write_text(text)
            (self.root / name).chmod(0o755)
        self.device = self.root / "device"
        self.device.touch()

    def report(self, *mounts: str, **environment: str) -> list[str]:
        run = subprocess.run(
            ["bash", str(SCRIPT), *mounts],
            env={
                "PATH": f"{self.root}:{os.environ['PATH']}",
                "FREE_SPACE_ZFS_DEVICE": str(self.device),
                "POOLS": "",
                **environment,
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        return run.stdout.splitlines()

    def test_pools_and_disks(self):
        self.assertEqual(
            self.report("/", "/boot", POOLS="media\t60\t40\nzroot\t10\t90\n"),
            ["media\t40\t100", "zroot\t90\t100", "/\t300\t400", "/boot\t10\t100", "ok"],
        )

    def test_a_server_without_zfs(self):
        self.device.unlink()
        self.assertEqual(self.report("/", ZFS_STATUS="1"), ["/\t300\t400", "ok"])

    def test_zfs_without_a_pool(self):
        self.assertEqual(self.report("/"), ["/\t300\t400", "ok"])

    def test_a_disk_that_is_not_mounted_is_not_reported_with_the_numbers_of_another(self):
        self.assertEqual(self.report("/mnt/unplugged", "/"), ["/\t300\t400", "ok"])

    def test_no_ok_when_something_cannot_be_read(self):
        self.assertNotIn("ok", self.report("/", POOLS="zroot\t10\t90\n", ZFS_STATUS="1"))
        self.assertNotIn("ok", self.report("/", "/gone"))

    def test_no_ok_after_a_measurement_that_is_no_number(self):
        for pools in ("zroot\t-\t90\n", "zroot\t10\t-\n", "zroot\t10\n", "zroot\t10\tused\nmedia\t1\t1\n"):
            self.assertEqual(self.report("/", POOLS=pools), [], pools)

    def test_a_hanging_measurement_is_not_joined_by_more(self):
        hanging = self.root / "hanging"
        zfs = (self.root / "zfs").read_text()
        (self.root / "zfs").write_text(f"#!/usr/bin/env bash\necho x >>'{hanging}'\nexec sleep 30\n")
        first = subprocess.Popen(
            ["bash", str(SCRIPT)],
            env={"PATH": f"{self.root}:{os.environ['PATH']}", "FREE_SPACE_ZFS_DEVICE": str(self.device)},
            stdout=subprocess.DEVNULL,
            start_new_session=True,
        )
        def end() -> None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(first.pid, signal.SIGKILL)
            first.wait()

        self.addCleanup(end)
        for _ in range(200):
            if hanging.exists():
                break
            time.sleep(0.05)
        else:
            self.fail("the measurement did not start")
        first.kill()  # systemd ends the script, but `zfs` stays
        self.assertEqual(self.report("/"), [])
        self.assertEqual(hanging.read_text(), "x\n")
        end()
        (self.root / "zfs").write_text(zfs)
        self.assertEqual(self.report("/"), ["/\t300\t400", "ok"])

    def test_service(self):
        """The service measures the local disks and pools of its server and answers only the tailnet."""
        expression = """
{ zfs }:
let
  # The few functions of nixpkgs' lib that the module uses.
  lib = {
    inherit (builtins) attrNames elem;
    filterAttrs = keep: set: removeAttrs set (builtins.filter (n: !(keep n set.${n})) (builtins.attrNames set));
    optional = yes: value: if yes then [ value ] else [ ];
    escapeShellArgs = toString;
  };
  m = import ./modules/shared/free-space.nix {
    inherit lib;
    pkgs = { coreutils = "coreutils"; util-linux = "util-linux"; writeShellApplication = a: "/" + toString a.runtimeInputs; };
    config = {
      nixcfg.emergencyLogin.tailnetAddress = "100.64.0.99";
      boot.zfs = { enabled = zfs; package = "zfs"; };
      fileSystems = {
        "/" = { fsType = if zfs then "zfs" else "ext4"; };
        "/boot" = { fsType = "vfat"; };
        "/mnt/nas" = { fsType = "cifs"; };
        "/tmp" = { fsType = "tmpfs"; };
      };
    };
  };
in {
  service = m.systemd.services."free-space@".serviceConfig;
  socket = m.systemd.sockets.free-space.socketConfig;
  ports = m.networking.firewall.interfaces.tailscale0.allowedTCPPorts;
}
"""
        for zfs, start, devices in (
            ("true", "/coreutils util-linux zfs/bin/free-space /boot", ["/dev/zfs rw"]),
            ("false", "/coreutils util-linux/bin/free-space / /boot", []),
        ):
            module = json.loads(
                subprocess.check_output(
                    ["nix-instantiate", "--eval", "--strict", "--json", "--arg", "zfs", zfs, "--expr", expression],
                    cwd=REPO,
                    text=True,
                )
            )
            self.assertEqual(module["service"]["ExecStart"], start)
            self.assertEqual(module["service"]["DeviceAllow"], devices)
            self.assertEqual(module["socket"]["ListenStream"], f"100.64.0.99:{module['ports'][0]}")
            self.assertEqual(module["socket"]["IPAddressDeny"], "any")
            self.assertEqual(module["socket"]["IPAddressAllow"], ["100.64.0.0/10", "fd7a:115c:a1e0::/48"])


if __name__ == "__main__":
    unittest.main()
