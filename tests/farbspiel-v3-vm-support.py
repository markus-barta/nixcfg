"""OPS-890 synthetic fixtures and value-free checks, never a fleet utility."""

import copy
import json
import os
from pathlib import Path
import selectors
import socket
import stat
import subprocess
import sys
import threading


def make_fixtures():
    """Use only the production pin's public example and its real v2 reader."""
    # The Nix builder supplies these fixed workspace entries. No CLI value is
    # used as a path or import root (CodeQL py/path-injection).
    source = Path("lightycon-source").resolve(strict=True)
    destination = Path("fixtures")
    sys.path.insert(0, str(source))
    from service import farbspiel, library

    destination.mkdir()
    rows = json.loads((source / "docs/v3-runtime.example.json").read_text())["lights"]
    devices = {
        "wz-hue-area": {"mac": rows[1]["devices"][0]["mac"]},
        "wz-canvas": {
            "mac": rows[2]["devices"][0]["mac"],
            "direct_endpoint": {"address": "127.0.0.1", "port": 80, "tls": False},
            "ha_entities": ["light.synthetic_canvas"],
        },
        "vr-sky": {
            "mac": rows[3]["devices"][0]["mac"],
            "direct_endpoint": {"address": "127.0.0.1", "port": 4343, "tls": False},
        },
        "ez-wz-wled-column": {"mac": rows[4]["devices"][0]["mac"]},
    }
    (destination / "lightycon-v3-devices.json").write_text(json.dumps(devices))
    # The v2 writer keeps settings/revisions as ints, but Controller._end uses
    # time.time() for last_end.at. Preserve its fractional seconds (OPS-948).
    timestamp = 1765051234.567891
    legacy = dict(
        settings=dict(program="rainbow", round=77, brightness=37, offset=90,
                      duration=30, end="warm"),
        last_end=dict(at=timestamp, reason="user", look="warm"),
    )
    # v1.1 cannot encode favourites or scenes: cover its exact two-key shape
    # first, then a v2 snapshot containing both kinds of user library data.
    favourites = library.default_favourites()
    favourites[0].update(name="VM amber", colour={"ct": 250})
    own = dict(
        id="mine-0000000000000001", names=dict(en="VM scene", de="VM scene"),
        group="mine", season=None, edited=False, targets=copy.deepcopy(library.TARGETS),
        kind="still", colours=[{"ct": 370}, {"hue": 30, "sat": 70}], tempo=None,
        bri=30, transition=0, plays="loop", direction="forward",
    )
    snapshot = dict(
        storage_version=2, library_revision=7,
        settings=dict(library.DEFAULT_SETTINGS, program=own["id"], brightness=37),
        last_end=dict(at=timestamp, reason="timer", look="off"),
        scenes=[own], builtin_overrides={}, hidden_builtins=[],
        favourites=favourites, chosen="6",
    )

    class ImportStore:
        writer = threading.Lock()

        def cleanup(self):
            pass

        def read(self):
            return self.value, json.dumps(self.value).encode()

    for name, value in (("v1", legacy), ("v2", snapshot)):
        store, messages = ImportStore(), []
        store.value = value
        reader = library.Library(
            store, farbspiel.catalogue, lock=threading.RLock(), capture=lambda: None,
            status=lambda *_: None, apply=lambda _: None, clock=lambda: timestamp,
            log=messages.append,
        )
        settings, _ = reader.load()
        assert not messages and settings["brightness"] == 37, "invalid synthetic seed"
        if name == "v2":
            assert reader.state["favourites"][0]["name"] == "VM amber"
            assert reader.state["scenes"][0]["names"]["en"] == "VM scene"
        (destination / (name + ".json")).write_text(json.dumps(value) + "\n")


def require_vm():
    marker = Path("/etc/ops890/vm-only")
    assert sys.platform == "linux" and marker.is_file()
    assert marker.read_text() == "OPS-890 disposable VM\n" and os.geteuid() == 0


def write_private(path, data, owner=None):
    path.write_bytes(data)
    path.chmod(0o600)
    if owner is not None:
        os.chown(path, owner.st_uid, owner.st_gid)


def seed(version):
    state = Path("/var/lib/private/farbspiel")
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    state.chmod(0o700)
    raw = Path("/etc/ops890/fixtures", version + ".json").read_bytes()
    write_private(state / "settings.json", raw, state.stat())
    write_private(Path("/var/lib/ops890", "original-" + version + ".json"), raw)


def provision():
    Path("/var/lib/ops890").mkdir(mode=0o700)
    Path("/run/agenix").mkdir(mode=0o700)
    Path("/run/credstore").mkdir(mode=0o700)
    write_private(Path("/run/agenix/hsb1-mqtt-client-env"),
                  b"MQTT_HOST=127.0.0.1\nMQTT_USER=synthetic\nMQTT_PASS=synthetic-unpaired\n")
    # Broker authority is synthetic too. Deliberately refuse authentication:
    # the real pendant's successful SUBACK would otherwise mark it paired.
    # Deliberately non-authorizing: whitespace makes the real HA token reader
    # return needs-secret before any transport call. Custody still uses the real
    # named LoadCredential lookup and real unprivileged preStart staging.
    token = Path("/run/agenix/hsb1-lightycon-ha-token")
    write_private(token, b"synthetic unavailable authority\n")
    Path("/run/credstore/hsb1-lightycon-ha-token").symlink_to(token)
    Path("/var/lib/ops890/endpoint-connections").touch(mode=0o600)
    seed("v1")


def guard_endpoints():
    # Tripwires, never devices. Record just a port if any adapter tries I/O.
    with selectors.DefaultSelector() as selector:
        for port in (80, 4343, 8123):
            listener = socket.socket()
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", port))
            listener.listen()
            selector.register(listener, selectors.EVENT_READ, port)
        Path("/run/ops890-endpoint-guard-ready").touch()
        while True:
            for key, _ in selector.select():
                connection, _ = key.fileobj.accept()
                connection.close()
                with Path("/var/lib/ops890/endpoint-connections").open("a") as output:
                    output.write(str(key.data) + "\n")


def check_custody(in_service_mount=False):
    pid = subprocess.check_output(
        ["systemctl", "show", "farbspiel.service", "-p", "MainPID", "--value"], text=True,
    ).strip()
    if not in_service_mount:
        # StateDirectory may use an idmapped mount. Inspect the same ownership
        # view as the real service, rather than assuming host-side UID mapping.
        subprocess.run(["nsenter", "--target", pid, "--mount", sys.executable,
                        __file__, "custody-in-service-mount"], check=True)
        return
    uid = Path("/proc", pid).stat().st_uid
    assert uid != 0, "DynamicUser must be unprivileged"
    for name in ("mqtt", "ha-authority", "runtime.json"):
        info = Path("/run/farbspiel-v3", name).lstat()
        assert stat.S_ISREG(info.st_mode) and info.st_uid == uid
        assert stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
    for directory in (Path("/run/farbspiel-v3"),
                      Path("/var/lib/private/farbspiel/v3/pendant-recovery")):
        info = directory.lstat()
        assert stat.S_ISDIR(info.st_mode) and info.st_uid == uid
        assert stat.S_IMODE(info.st_mode) == 0o700
    recovery = Path("/var/lib/private/farbspiel/v3/pendant-recovery/recovery.json")
    info = recovery.lstat()
    assert stat.S_ISREG(info.st_mode) and info.st_uid == uid
    assert stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
    assert recovery.read_bytes() == b"{}"
    assert Path("/var/lib/farbspiel").is_symlink(), "real DynamicUser state alias required"
    assert Path("/var/lib/farbspiel").resolve() == Path("/var/lib/private/farbspiel")
    print("value-free credential and recovery custody: OK")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("expected one OPS-890 fixture action; no path arguments")
    action = sys.argv[1]
    if action == "make-fixtures":
        make_fixtures()
    else:
        require_vm()
        if action == "provision":
            provision()
        elif action == "guard-endpoints":
            guard_endpoints()
        elif action == "seed-v2":
            # Only the disposable test's own state is moved; retain all bytes.
            Path("/var/lib/private/farbspiel/v3").rename("/var/lib/ops890/v1-v3")
            seed("v2")
        elif action == "custody":
            check_custody()
        elif action == "custody-in-service-mount":
            check_custody(in_service_mount=True)
        else:
            raise SystemExit("unknown OPS-890 fixture action")
