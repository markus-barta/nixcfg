"""OPS-1055. T37 needs jq only. Run standalone as a non-root user for real snapshots."""

import argparse
import configparser
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile


SCRIPTS = Path(__file__).resolve().parents[1] / "hosts/hsb1/docker/restic-cron/hetzner"
PARTIAL = "snapshot saved; some files changed or were unreadable during backup"


def fixture(work, contract_only):
    supervisor = configparser.ConfigParser()
    supervisor.read(SCRIPTS / "supervisor_restic.ini")
    for job in ("restic_backup", "restic_cleanup", "restic_check"):
        assert supervisor[f"program:{job}"]["autorestart"] == "false"

    root = work / "backup"
    status = work / "status.json"
    backup = (SCRIPTS / "run_backup.sh").read_text().replace("/backup/", f"{root}/")
    check = (SCRIPTS / "run_check.sh").read_text()
    env = {"PATH": os.environ["PATH"], "HOME": str(work), "PHAROS_BACKUP_STATUS_FILE": str(status)}

    def run(*cmd, code=0, **extra):
        result = subprocess.run(cmd, cwd=work, env={**env, **extra}, text=True, capture_output=True)
        assert result.returncode == code, (result.returncode, result.stdout, result.stderr)
        return result.stdout

    plex = "var/lib/docker/volumes/plex-config/Library/Application Support/Plex Media Server"
    keep = {
        "etc/settings", "home/x.logo.svg", "root/x.login.json", "home/unrelated.tmp",
        "var/lib/baustellenspiel/state", "var/lib/funkeykid-sounds/test.wav",
        "var/lib/child-keyboard-sounds/test.wav", "var/lib/private/farbspiel/state",
        "var/lib/private/another-service/data", "var/lib/docker/volumes/app/_data/db",
        f"{plex}/Metadata/art", f"{plex}/Plug-in Support/Databases/library.db",
        "var/lib/aqara-nightlight/settings.json", "var/lib/private/aqara-nightlight/settings.json",
    }
    skip = {
        "var/lib/docker/overlay2/file", "var/lib/docker/.hidden/file", "var/lib/docker/new driver/data",
        "var/lib/containerd/data", "var/lib/systemd/coredump/core", "var/lib/ncps/data", "var/lib/ncps-db/db",
        "var/lib/app/cache/nested/file", "home/app.log", "root/app.log.1.gz", "etc/app.log.gz",
        f"{plex}/Cache/art", f"{plex}/Logs/debug", "var/lib/aqara-nightlight/desk-keys/fixture",
        "var/lib/private/aqara-nightlight/desk-keys/fixture",
    }
    caches = (".cache", ".npm", ".cargo/registry", "node_modules", ".local/share/Trash", "go/pkg/mod")
    for base in ("home", "root"):
        skip.update(f"{base}/project/{cache}/data" for cache in caches)
    for name in keep | skip:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")

    capture = 'capture() { printf "%s\\n" "$@" > args; }\n'
    run("sh", "-c", capture + backup, RESTIC_BIN="capture")
    args = (work / "args").read_text().splitlines()
    assert args[:3] == ["backup", "--host", "hsb1"]
    assert args[-4:] == [str(root / name) for name in ("etc", "var/lib", "home", "root")]
    excludes = {args[i+1] for i, arg in enumerate(args) if arg == "--exclude"}
    assert "*/aqara-nightlight/desk-keys" in excludes
    for name in ("docker/.*", "docker/overlay2", "docker/new driver", "ncps", "ncps-db",
                 "systemd/coredump", "containerd"):
        assert str(root / "var/lib" / name) in excludes
    for name in ("docker", "docker/volumes", "private"):
        assert str(root / "var/lib" / name) not in excludes
    for base in ("home", "root"):
        for cache in caches:
            assert f"{root}/{base}/**/{cache}" in excludes
    assert {f"{root}/{plex}/Cache", f"{root}/{plex}/Logs", f"{root}/**/cache/*",
            f"{root}/**/*.log", f"{root}/**/*.log.[0-9]*", f"{root}/**/*.log.gz"} <= excludes

    simulate = 'simulate() { printf "%s\\n" "$MSG"; return "$CODE"; }\n'
    diagnostic = "error: open /backup/var/lib/private/block/password.lock: permission denied"
    for code, message, state, summary in [
        (0, "", "healthy", "last backup succeeded"),
        (1, "Fatal: unable to create lock in backend: repository is already locked by PID 7",
         "warning", "restic repository locked"),
        (1, "repository is already locked exclusively by PID 7", "warning", "restic repository locked"),
        (1, "Fatal: unable to create lock in backend: no space left on device", "failed", "restic backup failed"),
        (1, "Fatal: wrong password or no key found", "failed", "restic authentication failed"),
        (1, "Fatal: unable to open config file: missing", "missing", "restic repository missing"),
        (1, diagnostic, "failed", "restic backup failed"),
        (3, "repository is already locked\n" + diagnostic, "warning", PARTIAL),
    ]:
        status.write_text('{"last_success_at":1}')
        report = run("sh", "-c", simulate + backup, RESTIC_BIN="simulate", MSG=message, CODE=str(code), code=code)
        record = json.loads(status.read_text())
        assert (record["state"], record["summary"]) == (state, summary), record
        saved = code in (0, 3)
        assert record["last_attempt_state"] == ("succeeded" if saved else "failed")
        assert record["last_success_at"] == (record["last_attempt_at"] if saved else 1)
        if code == 3:
            assert diagnostic in report and PARTIAL in report and "repository is already locked" not in report
            run("sh", "-c", check, RESTIC_BIN="true")
            checked = json.loads(status.read_text())
            assert checked["last_check_state"] == "passed"
            assert checked["state"] == "warning" and checked["summary"] == PARTIAL
            run("sh", "-c", check, RESTIC_BIN="false", code=1)
            run("sh", "-c", capture + backup, RESTIC_BIN="capture")
            assert json.loads(status.read_text())["summary"] == "repository check failed"

    if contract_only:
        return

    env.update(RESTIC_BIN="restic", RESTIC_REPOSITORY=str(work / "repo"), RESTIC_PASSWORD=secrets.token_urlsafe())
    run("restic", "init")
    status.write_text("{}")
    for code in (0, 3):
        if code == 3:
            unreadable = root / "home/block.lock"
            unreadable.write_text("fixture")
            unreadable.chmod(0)
            status.write_text('{"last_success_at":1}')
        report = run("sh", "-c", backup, code=code)
        entries = map(json.loads, run("restic", "ls", "--json", "latest").splitlines())
        saved = {str(Path(item["path"]).relative_to(root)) for item in entries if item.get("type") == "file"}
        assert saved == keep, saved ^ keep
        record = json.loads(status.read_text())
        assert record["state"] == ("warning" if code else "healthy"), record
        assert record["last_attempt_state"] == "succeeded"
        assert record["last_success_at"] == record["last_attempt_at"] > 1
        if code == 3:
            assert record["summary"] == PARTIAL and str(unreadable) in report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--contract-only", action="store_true", help="skip local Restic snapshots")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        fixture(Path(directory).resolve(), args.contract_only)
    print("hsb1 Restic contract OK" if args.contract_only else "hsb1 Restic contract, snapshots and exit 3 OK")
