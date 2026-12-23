"""OPS-1056. Evaluate csb1 and run its dump and Restic scripts on synthetic data.

OPS-936 adds the time slot of the AEON dump (AEON-73)."""

import configparser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
RESTIC = REPO / "hosts/csb1/docker/restic-cron"
DATABASES = {
    "docmost": ("csb1-docmost-db-1", "00:05"),
    "paperless": ("csb1-paperless-db-1", "00:20"),
    "zitadel": ("zitadel-postgres", "00:35"),
}
ROOTS = ["/var/lib/docker/volumes", "/var/lib/csb1-docker", "/home", "/root", "/etc"]

# Direct import supplies executable script bodies without realising derivations.
# Only project the relevant public fields, even on a developer workstation.
EVAL = r'''
let
  host = import ./hosts/csb1/configuration.nix {
    inputs = {};
    config = {};
    lib.optional = condition: item: if condition then [item] else [];
    pkgs = {
      writeShellScript = name: text: text;
      docker = ".";
      postgresql_16 = ".";
      postgresql_18 = ".";
      coreutils = ".";
    };
  };
  spec = import ./hosts/csb1/docker/compose-spec.nix;
  backup = spec.services.restic-cron-hetzner;
  snapshot = name:
    let
      unit = name + "-postgres-backup-snapshot";
      service = host.systemd.services.${unit};
      timer = host.systemd.timers.${unit};
      db = spec.services.${if name == "zitadel" then "zitadel-postgres" else name + "-db"};
    in
    assert builtins.match "postgres:16(\\.[0-9]+)?-alpine.*" db.image != null;
    assert builtins.elem "d /var/lib/csb1-docker/${unit} 0700 root root -" host.systemd.tmpfiles.rules;
    assert builtins.elem (unit + ".timer") host.services.hostdash.status.units;
    assert service.requires == [ "docker.service" ];
    assert service.after == [ "docker.service" "compose-csb1.service" ];
    assert service.serviceConfig.Type == "oneshot" && service.serviceConfig.TimeoutStartSec == "720";
    assert timer.wantedBy == [ "timers.target" ] && timer.timerConfig.Persistent;
    assert timer.timerConfig.Unit == unit + ".service";
    {
      inherit name;
      inherit (service.serviceConfig) ExecStart;
      inherit (timer.timerConfig) OnCalendar;
    };
in
assert backup.environment.CRON_BACKUP_EXPRESSION == "30 1 * * *";
assert backup.environment.PHAROS_BACKUP_STATUS_FILE == "/pharos-backup-status/restic-cron-hetzner.json";
assert builtins.elem "./restic-cron/hetzner/run_backup.sh:/usr/local/bin/run_backup.sh:ro" backup.volumes;
{
  mounts = builtins.filter (v: builtins.match ".+:/backup/.*" v != null) backup.volumes;
  jobs = map snapshot [ "docmost" "paperless" "zitadel" ];
  aeon = {
    service = host.systemd.services.aeon-postgres-backup-snapshot.serviceConfig;
    timer = host.systemd.timers.aeon-postgres-backup-snapshot.timerConfig;
    hausv = host.systemd.timers.hausv-postgres-backup-snapshot.timerConfig.OnCalendar;
  };
}
'''


class PostgresBackup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = json.loads(subprocess.check_output(
            ["nix", "eval", "--impure", "--json", "--expr", EVAL], cwd=REPO,
        ))

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.context = {"PATH": f"{self.bin}:{os.environ['PATH']}"}

    def helper(self, name, script):
        path = self.bin / name
        path.write_text("#!/bin/sh\nset -eu\n" + script)
        path.chmod(0o755)

    def test_publication(self):
        self.helper("docker", '''
[ "$1 $2 $3 $4" = "exec --user postgres $EXPECTED_CONTAINER" ]
shift 4
exec "$@"
''')
        self.helper("pg_isready", '''
[ "$*" = "-q -U fixture_role -d $EXPECTED_DB" ]
[ "$FAIL" != readiness ]
''')
        self.helper("pg_dump", '''
[ "$*" = "-U fixture_role -d $EXPECTED_DB -Fc" ]
[ "$FAIL" != empty ] || exit 0
echo archive
[ "$FAIL" != dump ]
''')
        self.helper("pg_restore", '''
[ "$1" = --list ] && [ "$(cat "$2")" = archive ] || exit 90
[ "$FAIL" != validation ]
''')
        self.helper("sync", "exit 0")
        for tool in ("install", "date"):
            (self.bin / tool).symlink_to(shutil.which(tool))
        # Use only private fixture directories, including on BSD mv without -T.
        self.helper("mv", '''
[ "$1" = -T ]
case "$2" in *.staging) [ "$FAIL" != publish ] || exit 1 ;; esac
python3 -c 'import os, sys; os.rename(*sys.argv[1:])' "$2" "$3"
''')
        self.helper("rm", '''
[ "$1" = -rf ] && [ "$(dirname "$2")" = ./data ] || exit 91
case "$2" in ./data/.*.staging|./data/.*.previous) ;; *) exit 92 ;; esac
python3 -c 'import shutil, sys; shutil.rmtree(sys.argv[1], ignore_errors=True)' "$2"
''')
        for job in self.contract["jobs"]:
            name = job["name"]
            container, time = DATABASES[name]
            self.assertEqual(job["OnCalendar"], f"*-*-* {time}:00")
            script = job["ExecStart"].replace("/var/lib/csb1-docker", "./data")
            folder = self.root / "data" / f"{name}-postgres-backup-snapshot"
            folder.mkdir(parents=True)
            dump = folder / f"{name}.dump"
            stamp = folder / "SNAPSHOT-CREATED-UTC"
            dump.write_text("previous")
            stamp.write_text("old")
            staging = folder.with_name(f".{folder.name}.staging")
            staging.mkdir()
            (staging / "stale").touch()
            for fail in ("readiness", "dump", "empty", "validation", "publish", ""):
                with self.subTest(name=name, fail=fail):
                    settings = dict(self.context, FAIL=fail, EXPECTED_CONTAINER=container,
                                    POSTGRES_USER="fixture_role", POSTGRES_DB="fixture_db",
                                    EXPECTED_DB="fixture_db")
                    result = subprocess.run(["sh", "-c", script], cwd=self.root, env=settings,
                                            capture_output=True, text=True)
                    if fail:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual((dump.read_text(), stamp.read_text()), ("previous", "old"))
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(dump.read_text(), "archive\n")
                        self.assertRegex(stamp.read_text(), r"^\d{4}-.*Z\n$")
                        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
                        self.assertEqual(dump.stat().st_mode & 0o777, 0o600)
                        self.assertFalse((folder / "stale").exists())
                        self.assertFalse(staging.exists())
                        self.assertFalse(folder.with_name(f".{folder.name}.previous").exists())

    def test_aeon_dump_ends_before_hausv(self):
        aeon = self.contract["aeon"]
        service = aeon["service"]
        # No AccuracySec or RandomizedDelaySec: systemd's default accuracy is one minute.
        self.assertEqual(set(aeon["timer"]), {"OnCalendar", "Persistent", "Unit"})

        def second(calendar):
            hours, minutes, seconds = re.fullmatch(r"\*-\*-\* (\d\d):(\d\d):(\d\d)", calendar).groups()
            return int(hours) * 3600 + int(minutes) * 60 + int(seconds)

        start_limit, stop_limit = int(service["TimeoutStartSec"]), int(service["TimeoutStopSec"])
        # Each stop phase has its own TimeoutStopSec: stop-sigterm, stop-sigkill,
        # stop-post, final-sigterm and final-sigkill.
        latest_end = second(aeon["timer"]["OnCalendar"]) + 60 + start_limit + 5 * stop_limit
        self.assertLess(latest_end, second(aeon["hausv"]))
        # The container ends pg_dump before systemd ends only its docker client.
        kill_after, limit = map(int, re.search(
            r"timeout --kill-after=(\d+) (\d+) \\\n\s+pg_dump ", service["ExecStart"]).groups())
        self.assertLess(limit + kill_after, start_limit)
        # The hook looks for the session name that the dump sets.
        name = re.search(r"--env PGAPPNAME=(\S+) ", service["ExecStart"]).group(1)
        self.assertIn(f"application_name = '{name}'", service["ExecStopPost"])

    def test_restic(self):
        self.assertCountEqual(self.contract["mounts"], [f"{p}:/backup{p}:ro" for p in ROOTS])
        supervisor = configparser.ConfigParser()
        supervisor.read(RESTIC / "target/supervisor_restic.ini")
        for job in ("backup", "cleanup", "check"):
            self.assertFalse(supervisor.getboolean("program:restic_" + job, "autorestart"))
        self.helper("simulate", '''printf '%s\\n' "$@" >args
echo "progress: error: unrelated output"
echo "$MSG" >&2
exit "$CODE"
''')
        script = (RESTIC / "hetzner/run_backup.sh").read_text()
        status = self.root / "status.json"
        for code, msg, state, summary in (
            (0, "", "healthy", "last backup succeeded"),
            (3, "repository is already locked", "warning",
             "snapshot saved; some files changed or were unreadable during backup"),
            (1, "Fatal: unable to create lock in backend: repository is already locked by PID 7",
             "warning", "restic repository locked"),
            (1, "Fatal: wrong password or no key found", "failed", "restic authentication failed"),
            (1, "Fatal: unable to open config file: missing", "missing", "restic repository missing"),
            (1, "error: open /backup/home/password.lock: permission denied", "failed", "restic backup failed"),
            (12, "ERROR: backend unavailable\nFatal: upload failed", "failed", "restic backup failed"),
        ):
            settings = dict(self.context, RESTIC_BIN="simulate", MSG=msg, CODE=str(code),
                            PHAROS_BACKUP_STATUS_FILE=str(status))
            result = subprocess.run(["sh", "-c", script], cwd=self.root, env=settings,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertNotIn("unrelated output", result.stdout)
            if code not in (0, 3):
                self.assertIn(msg, result.stdout)
            record = json.loads(status.read_text())
            self.assertEqual((record["state"], record["summary"]), (state, summary))
            self.assertEqual(record["last_attempt_state"], "succeeded" if code in (0, 3) else "failed")
            if code in (0, 3):
                self.assertEqual(record["last_success_at"], record["last_attempt_at"])
        args = (self.root / "args").read_text().splitlines()
        self.assertEqual(args[:3], ["--host", "csb1", "backup"])
        self.assertEqual(args[-5:], ["/backup" + p for p in ROOTS])
        self.assertEqual(args[3:-5:2], ["--exclude"] * 7)
        self.assertCountEqual(args[4:-5:2], ["*/cache/*", "*.log*"] + [
            f"/backup/var/lib/csb1-docker/.{name}-postgres-backup-snapshot.staging"
            for name in ("aeon", "hausv", *DATABASES)
        ])


if __name__ == "__main__":
    unittest.main()
