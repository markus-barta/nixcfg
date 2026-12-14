"""OPS-1051/1057. Run as an ordinary user with restic and jq, using only synthetic data."""

import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile


def fixture(work, host):
    root = work / "backup"
    script = Path(__file__).resolve().parents[1] / f"hosts/{host}/docker/restic-cron/hetzner/run_backup.sh"
    # Use an absolute test root so Restic sees the same anchored patterns as in Docker.
    wrapper = script.read_text().replace("/backup/", f"{root}/")
    status = work / "status.json"
    env = {
        "PATH": os.environ["PATH"], "HOME": str(work),
        "RESTIC_BIN": "restic", "RESTIC_REPOSITORY": str(work / "repo"),
        "RESTIC_PASSWORD": secrets.token_urlsafe(), "PHAROS_BACKUP_STATUS_FILE": str(status),
    }

    def run(*cmd, code=0):
        result = subprocess.run(cmd, env=env, cwd=work, text=True, capture_output=True)
        assert result.returncode == code, (result.returncode, result.stdout, result.stderr)
        return result.stdout

    def snapshot_files():
        entries = map(json.loads, run("restic", "ls", "--json", "latest").splitlines())
        return {str(Path(item["path"]).relative_to(root)) for item in entries if item.get("type") == "file"}

    keep = {
        "etc/settings", "home/x.logo.svg", "root/x.login.json", "home/unrelated.tmp",
        "var/lib/docker/volumes/test/data", "var/lib/strom/state.json",
        "var/lib/private/hausnetz/energy/invoice.pdf", "var/lib/hausnetz/energy/invoice.pdf",
        "var/lib/other/node_modules/state",
    }
    skip = {
        "home/app.log", "root/app.log.1.gz", "etc/app.log.gz", "var/lib/app/cache/nested/data",
        "var/lib/docker/overlay2/file", "var/lib/docker/.hidden", "var/lib/docker/new-driver/file",
        "var/lib/containerd/content/data", "var/lib/systemd/coredump/core",
        "root/.cache/item", "home/user/.npm/cache.db", "home/user/src/node_modules/package/file",
        "home/user/.cargo/registry/file", "root/.local/share/Trash/item", "root/go/pkg/mod/pkg",
    }
    if host == "hsb0":
        keep.update({
            "var/lib/hausnetz-export/hausnetz-export-test.zip",
            "var/lib/joe-board-pusher/family-ledger.json", "var/lib/joe-board-pusher/v2/pair-5/data",
            "var/lib/joe-board-pusher/desk-equity-observations.json", "var/lib/joe-desk-equity-closes/outcomes.jsonl",
        })
        skip.update({
            "var/lib/hausnetz-export/.partial.123",
            "var/lib/joe-board-pusher/.family-ledger.json.21.tmp", "var/lib/joe-board-pusher/v2-post-state.json.tmp",
            "var/lib/joe-board-pusher/desk-equity-observations.json.abc.tmp",
            "var/lib/joe-board-pusher/v2/.sequence-state.tmp", "var/lib/joe-board-pusher/v2/.current.tmp",
            "var/lib/joe-board-pusher/v2/.next-6/data", "var/lib/joe-board-pusher/v2/.retired-4/data",
            "var/lib/joe-household-v2-stage-checkpoint/.receipts-checkpoint.tmp",
            "var/lib/joe-desk-equity-closes/outcomes.jsonl.abc.tmp",
            "var/lib/joe-results-producer/equity-close-diagnostics.json.abc.tmp",
            "var/lib/hausnetz-smarthome/automations.json.tmp", "var/lib/hausnetz-smarthome/automations.json.bak.tmp",
        })
    else:
        mounts = "srv/hsb8/mounts" if host == "hsb8" else "mounts"
        keep.update({f"{mounts}/homeassistant/state.db", f"{mounts}/mosquitto/data.db"})
        if host == "hsb9":
            keep.add("home/other/Code/nixcfg/hosts/hsb9/docker/mounts/homeassistant/independent.db")
    recovery = set()
    markers = set()
    for data in ("var/lib/hausnetz", "var/lib/private/hausnetz"):
        for subdir in ("", "nested/", ".import-stage/", ".import-prev/"):
            folder = f"{data}/{subdir}"
            (recovery if subdir.startswith(".import-") else keep).add(folder + "state.json")
            for name in ("fritzbox-source.json", "fritzbox-source.json.bak", ".fritzbox-source-123",
                         "ai-assist.json", "ai-assist.json.bak", ".ai-assist-456.tmp", "state.lock",
                         ".mesh-follow-123", ".leases-123", "state.json.tmp"):
                skip.add(folder + name)
        markers.add(data + "/.import-commit")

    run("restic", "init")
    for path in keep | skip | recovery:
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("fixture")

    run("sh", "-c", wrapper)
    saved = snapshot_files()
    assert saved == keep, saved ^ keep
    assert json.loads(status.read_text())["state"] == "healthy"

    for path in markers:
        (root / path).touch()
    # A real source read error forces exit 3 without racing a concurrent rename.
    unreadable = root / "home/block.lock"
    unreadable.write_text("fixture")
    unreadable.chmod(0)
    status.write_text('{"last_success_at":1}')
    report = run("sh", "-c", wrapper, code=3)
    saved = snapshot_files()
    expected = keep | recovery | markers
    assert saved == expected, saved ^ expected
    record = json.loads(status.read_text())
    assert record["state"] == "warning" and record["last_attempt_state"] == "succeeded", record
    assert record["summary"] == "snapshot saved; some files changed or were unreadable during backup"
    assert any(line.lower().startswith("error:") and str(unreadable) in line
               for line in report.splitlines()), report
    assert record["summary"] in report and record["last_success_at"] == record["last_attempt_at"] > 1


if __name__ == "__main__":
    for host in ("hsb0", "hsb8", "hsb9"):
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            fixture(Path(directory).resolve(), host)
        print(f"{host} Restic snapshot filtering, interrupted import and exit 3 OK")
