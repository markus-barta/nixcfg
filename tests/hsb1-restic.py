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
    portainer = "var/lib/docker/volumes/docker_portainer_data/_data"
    mounts = "home/mba/docker/mounts"
    ha = f"{mounts}/homeassistant"
    keep = {
        "etc/settings", "root/.cache/file", "home/unrelated.tmp",
        "var/lib/baustellenspiel/state", "var/lib/funkeykid-sounds/test.wav",
        "var/lib/child-keyboard-sounds/test.wav", "var/lib/private/farbspiel/state",
        "var/lib/private/another-service/data", "var/lib/docker/volumes/app/_data/db",
        f"{plex}/Metadata/art", f"{plex}/Media/preview", f"{plex}/Plug-in Support/Databases/library.db",
        f"{portainer}/portainer.pub", f"{portainer}/certs/cert.pem",
        "var/lib/samba/registry.tdb", "var/lib/systemd/timers/stamp", "home/mba/project/Preferences.xml",
        f"{ha}/automations.yaml", f"{ha}/.storage/core.entity_registry", f"{ha}/home-assistant_v2.db",
        f"{mounts}/nodered/data/flows.json", f"{mounts}/nodered/data/settings.json", f"{mounts}/zigbee2mqtt/database.db",
        "home/mba/home-config/nodered/settings.js", "home/mba/project/.ssh/config",
        "var/lib/aqara-nightlight/settings.json", "var/lib/private/aqara-nightlight/settings.json",
        "var/lib/systemd/random-seed", "var/lib/app/x.logo.svg", "var/lib/app/x.login.json",
        "var/lib/NetworkManager/secret_key", "var/lib/bluetooth/adapter/device/info",
        "var/lib/lightdm/.Xauthority", "var/lib/archive/merlin-home-original-date/.ssh/id_rsa",
        "var/lib/archive/merlin-home-date.tar.zst", "var/lib/ops517-backup/ha-date.tgz",
        f"{plex}/Preferences.json", f"{plex}/.LocalAdminToken",
        f"{portainer}/portainer.key", f"{portainer}/portainer.db", f"{portainer}/certs/key.pem",
        f"{portainer}/chisel/private-key.pem", f"{portainer}/docker_config/config.json",
        "home/mba/.secrets/login", "home/kiosk/secrets/login", "home/kiosk/.Xauthority",
        "home/mba/.config/pulse/cookie", "home/mba/.config/vdirsyncer/config", "home/mba/.local/share/atuin/key",
        "home/mba/.docker/.token_seed", "home/mba/local_backup/app.env",
        "home/mba/ha-config-backup-date.tgz", "home/mba/backups/old/core.config_entries",
        f"{ha}/secrets.yaml", f"{ha}/secrets.yaml.bak", f"{ha}/tesla_fleet.key", f"{ha}/.cloud/login",
        f"{ha}/backups/automatic.tar", f"{ha}/!archiv/core (old).config_entries",
        f"{mounts}/apprise/config/ab/endpoint.yaml", f"{mounts}/mosquitto/config/mosquitto_passwd",
        f"{mounts}/pihole/etc/pihole/tls.pem", f"{mounts}/pihole/etc/pihole/pihole.toml",
        f"{mounts}/scrypted/volume/scrypted.db/data", f"{mounts}/scrypted/volume/scrypted.db.bak/data",
        f"{mounts}/matter-server/chip.json", f"{mounts}/matter-server/chip_config.ini",
        f"{mounts}/matter-server/chip_factory.ini", f"{mounts}/zigbee2mqtt/configuration.yaml",
        f"{mounts}/zigbee2mqtt/coordinator_backup.json", f"{mounts}/zigbee2mqtt/archive/coordinator_backup (old).json",
        f"{mounts}/nodered/archive/settings.js.old.000",
    }
    for base in ("var/lib", "var/lib/private"):
        keep.add(f"{base}/AdGuardHome/data/leases.json")
        keep.add(f"{base}/AdGuardHome/AdGuardHome.yaml")
        for name in (".credentials", ".credentials_rsaparams", ".current-token"):
            keep.add(f"{base}/github-runner/runner/{name}")
    for account in ("home/mba", "home/other", "root"):
        keep.add(f"{account}/.docker/config.json")
        for name in ("id_ed25519.pub", "id_work.pub", "deploy_rsa.pub", "known_hosts", "config", "authorized_keys",
                     "id_ed25519", "id_work", "deploy_rsa", "deploy_ed25519", "work_ecdsa", "custom.pem", "custom"):
            keep.add(f"{account}/.ssh/{name}")
    for name in ("auth", "auth.session", "auth_provider.homeassistant", "http.auth", "application_credentials",
                 "core.config_entries", "core.config_entries.bak", "androidtv_remote_key.pem", "homekit.test.state",
                 "icloud", "mobile_app", "roborock", "smartthings", "sonoff"):
        keep.add(f"{ha}/.storage/{name}")
    for name in ("flows_cred.json", ".flows_cred.json.backup", ".config.users.json", ".config.runtime.json.backup",
                 "settings.js", "homekit-persist/AccessoryInfo.fixture.json"):
        keep.add(f"{mounts}/nodered/data/{name}")
    caches = (".cache", ".npm", ".cargo/registry", "node_modules", ".local/share/Trash", "go/pkg/mod")
    for base in ("home", "root"):
        keep.update(f"{base}/project/{cache}/data" for cache in caches)
    skip = {
        "home/x.logo.svg", "root/x.login.json", "home/app.log", "root/app.log.1.gz", "etc/app.log.gz",
        "home/mba/cache/file", "root/cache/file", "etc/cache/file",
        "var/lib/docker/overlay2/file", "var/lib/docker/.hidden/file", "var/lib/docker/new driver/data",
        "var/lib/containerd/data", "var/lib/systemd/coredump/core", "var/lib/ncps/data", "var/lib/ncps-db/db",
        "var/lib/app/cache/nested/file", "var/lib/app.log", "var/lib/app.log.1.gz", "var/lib/app.log.gz",
        f"{plex}/Cache/art", f"{plex}/Logs/debug", f"{plex}/Preferences.xml",
        "var/lib/aqara-nightlight/desk-keys/fixture", "var/lib/private/aqara-nightlight/desk-keys/fixture",
        "var/lib/nixcfg-secrets-access/deploy_ed25519", "var/lib/tailscale/tailscaled.state",
        "var/lib/systemd/credential.secret", "var/lib/samba/private/passdb.tdb", "var/lib/samba/private/secrets.tdb",
    }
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
    # Pin the complete filter set so a new exclusion cannot silently narrow coverage.
    expected = {"*/aqara-nightlight/desk-keys"}
    for base in ("home", "root", "etc"):
        expected.update({f"{root}/{base}/**/cache/*", f"{root}/{base}/**/*.log*"})
    expected.update(f"{root}/var/lib/{name}" for name in (
        "docker/.*", "docker/overlay2", "docker/new driver", "ncps", "ncps-db",
        "systemd/coredump", "containerd", "nixcfg-secrets-access", "tailscale",
        "samba/private", "systemd/credential.secret", "**/cache/*", "**/*.log",
        "**/*.log.[0-9]*", "**/*.log.gz",
    ))
    expected.update(f"{root}/{plex}/{name}" for name in ("Cache", "Logs", "Preferences.xml"))
    assert excludes == expected, excludes ^ expected

    simulate = 'simulate() { echo "progress: error: unrelated output"; echo "$MSG" >&2; return "$CODE"; }\n'
    diagnostic = "error: open /backup/var/lib/private/block/password.lock: permission denied"
    diagnostics = diagnostic + "\nWarning: /backup/home/file changed"
    for code, message, state, summary in [
        (0, "", "healthy", "last backup succeeded"),
        (1, "Fatal: unable to create lock in backend: repository is already locked by PID 7",
         "warning", "restic repository locked"),
        (1, "repository is already locked exclusively by PID 7", "warning", "restic repository locked"),
        (1, "Fatal: unable to create lock in backend: no space left on device", "failed", "restic backup failed"),
        (1, "Fatal: wrong password or no key found", "failed", "restic authentication failed"),
        (1, "Fatal: unable to open config file: missing", "missing", "restic repository missing"),
        (1, diagnostic, "failed", "restic backup failed"),
        (1, "Warning: retrying", "failed", "restic backup failed"),
        (12, "ERROR: backend unavailable\nFatal: upload failed", "failed", "restic backup failed"),
        (3, "Fatal: repository is already locked\n" + diagnostics, "warning", PARTIAL),
    ]:
        status.write_text('{"last_success_at":1}')
        report = run("sh", "-c", simulate + backup, RESTIC_BIN="simulate", MSG=message, CODE=str(code), code=code)
        assert "unrelated output" not in report
        record = json.loads(status.read_text())
        assert (record["state"], record["summary"]) == (state, summary), record
        saved = code in (0, 3)
        assert record["last_attempt_state"] == ("succeeded" if saved else "failed")
        assert record["last_success_at"] == (record["last_attempt_at"] if saved else 1)
        if code == 3:
            assert diagnostics in report and PARTIAL in report and "repository is already locked" not in report
            run("sh", "-c", check, RESTIC_BIN="true")
            checked = json.loads(status.read_text())
            assert checked["last_check_state"] == "passed"
            assert checked["state"] == "warning" and checked["summary"] == PARTIAL
            run("sh", "-c", check, RESTIC_BIN="false", code=1)
            run("sh", "-c", capture + backup, RESTIC_BIN="capture")
            assert json.loads(status.read_text())["summary"] == "repository check failed"
        elif code == 0:
            assert "Backup completed successfully." in report
        elif message.startswith(("Fatal:", "error:", "ERROR:")):
            assert message in report, code
        else:
            assert message not in report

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
