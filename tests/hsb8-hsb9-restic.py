"""OPS-1057: check the family backup wrappers against a local Restic repository."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def verify(host, mounts, work):
    wrapper = Path(__file__).resolve().parents[1] / f"hosts/{host}/docker/restic-cron/hetzner/run_backup.sh"
    source = work / "backup"
    script = wrapper.read_text().replace("/backup/", "./backup/")
    restic = shutil.which("restic")
    assert restic, "restic is required"
    # Never inherit repository credentials, notification settings or status paths.
    env = {"PATH": os.environ["PATH"], "RESTIC_BIN": restic, "RESTIC_REPOSITORY": str(work / "repo"),
           "RESTIC_PASSWORD": os.urandom(24).hex(), "RESTIC_CACHE_DIR": str(work / "cache")}

    keep = {"etc/hostname", "home/gb/document", "root/.ssh/config", "home/gb/.ssh/key.pub",
            "var/lib/private/AdGuardHome/data/leases.json", "var/lib/strom/reading",
            f"{mounts}/mosquitto/data/mosquitto.db", f"{mounts}/mosquitto/config/mosquitto_passwd"}
    if host == "hsb8":  # OPS-1126: the picture page's own files, as pixdcon names them
        keep.update(f"var/lib/pixdcon/{name}" for name in (
            "config.json", "frames/clients.json", "frames/faces.json", "frames/album/source.json",
            "frames/album/index.json", "frames/album/photos/photo.jpg", "frames/render/frame/photo.png"))
    omit = {"var/lib/nixcfg-secrets-access/deploy", "var/lib/tailscale/tailscaled.state",
            "var/lib/systemd/credential.secret", "var/lib/samba/private/secrets.tdb",
            "var/lib/private/AdGuardHome/AdGuardHome.yaml", "var/lib/AdGuardHome/AdGuardHome.yaml",
            "home/gb/.ssh/key", "home/user/.ssh/custom", "root/.ssh/key",
            "home/gb/.config/gh/hosts.yml", "root/.codex/auth.json",
            "home/user/old/mounts/mosquitto/config/mosquitto_passwd",
            "root/old/mounts/mosquitto/config/mosquitto_passwd"}
    for ha in (f"{mounts}/homeassistant", "var/lib/homeassistant", "var/lib/private/homeassistant",
               "var/lib/docker/volumes/homeassistant/_data", "home/user/old/mounts/homeassistant"):
        keep.update(f"{ha}/{name}" for name in (
            "secrets.yaml", "tesla_fleet.key", "backups/full.tar", ".storage/backup",
            ".storage/auth", ".storage/auth_provider.homeassistant", ".storage/http.auth",
            ".storage/core.config_entries", ".storage/core.config_entries.bak",
            ".storage/application_credentials", ".storage/homekit.bridge.state",
        ))
    staged = "var/lib/private/hausnetz/.import-stage/data.json"
    for name in keep | omit | {staged}:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")

    subprocess.run([restic, "init"], cwd=work, env=env, check=True, stdout=subprocess.DEVNULL)

    def check_snapshot(expected, code):
        run = subprocess.run(["sh", "-c", script], cwd=work, env=env, text=True, capture_output=True)
        assert run.returncode == code, (host, run.returncode, run.stdout, run.stderr)
        listing = subprocess.check_output([restic, "ls", "--json", "latest"], cwd=work, env=env, text=True)
        files = {str(Path(node["path"]).relative_to("/backup")) for node in map(json.loads, listing.splitlines())
                 if node.get("type") == "file"}
        assert files == expected, (host, "missing", expected - files, "unexpected", files - expected)
        print(f"{host}: exit {code}, {len(files)} expected files saved, host secrets excluded")

    check_snapshot(keep, 0)
    # An interrupted import must survive even a partial backup. The new staged
    # file also proves that 'latest' is the second snapshot.
    marker = "var/lib/private/hausnetz/.import-commit"
    (source / marker).touch()
    blocked = source / "home/gb/unreadable"
    blocked.touch(mode=0)
    if os.access(blocked, os.R_OK):
        print(f"{host}: skipping unreadable-file check under elevated privileges")
        return
    check_snapshot(keep | {marker, staged}, 3)


if __name__ == "__main__":
    for host, mounts in (("hsb8", "srv/hsb8/mounts"), ("hsb9", "mounts")):
        with tempfile.TemporaryDirectory() as directory:
            verify(host, mounts, Path(directory).resolve())
