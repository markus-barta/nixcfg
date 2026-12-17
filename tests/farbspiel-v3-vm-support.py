"""OPS-890 synthetic fixtures and value-free checks, never a fleet utility."""

import copy
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import selectors
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.request


# Public, disposable authority shared by the real credential parser and broker.
# Shell-compatible exports also match the v2 consumer; no real secret is read.
MQTT_CREDENTIALS = (b"export MQTT_HOST='127.0.0.1'\n"
                    b"export MQTT_USER='synthetic'\n"
                    b"export MQTT_PASS='synthetic'\n")
ONE_SHOT_RUNTIME_ROOTS = (
    Path("/run/farbspiel-ha-route-check"),
    Path("/run/farbspiel-orientation-check"),
    Path("/run/farbspiel-hue-readout"),
    Path("/run/farbspiel-hue-stream-check"),
    Path("/run/farbspiel-panel-readout"),
)


def make_fixtures():
    """Use only the production pin's public example and its real v2 reader."""
    # The Nix builder supplies these fixed workspace entries. No CLI value is
    # used as a path or import root (CodeQL py/path-injection).
    source = Path("lightycon-source").resolve(strict=True)
    destination = Path("fixtures")
    sys.path[:0] = [str(source), str(Path("lightycon-source/tests").resolve(strict=True))]
    from service import farbspiel, library
    from fakes.hue_bridge_fake import HueBridgeFake
    import paho.mqtt

    destination.mkdir()
    assert farbspiel.credentials(MQTT_CREDENTIALS.decode()) == (
        "127.0.0.1", "synthetic", "synthetic"), "synthetic MQTT credential parse failed"
    (destination / "mqtt-credentials").write_bytes(MQTT_CREDENTIALS)
    (destination / "mqtt-password").write_text("synthetic\n")
    # This builder runs the module's own pythonEnv, which the service must match.
    (destination / "python-env.json").write_text(json.dumps({
        "paho_version": paho.mqtt.__version__,
    }) + "\n")
    # Build with the full pinned test source. Guest helpers use the production
    # package, which deliberately excludes the fake's memory adapter dependency.
    (destination / "hue-stream-candidate.json").write_text(json.dumps({
        "bindings": [asdict(HueBridgeFake().binding)],
    }) + "\n")
    rows = json.loads((source / "docs/v3-runtime.example.json").read_text())["lights"]
    devices = {
        "pendant": {"ieee": {"ensis-up": "0x00124b0000000001",
                             "ensis-down": "0x00124b0000000002"}},
        # Build-time proof only; inert_adapters removes the Hue endpoint/options.
        "wz-hue-area": {"mac": "00:17:88:00:00:01",
                        "direct_endpoint": {"address": "127.0.0.1", "port": 443}},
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
    bound_devices = copy.deepcopy(devices)
    bound_devices["wz-hue-area"]["binding"] = asdict(HueBridgeFake().binding)
    (destination / "hue-bound").mkdir()
    (destination / "hue-bound/lightycon-v3-devices.json").write_text(json.dumps(bound_devices))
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


def require_vm(*, service_user=False):
    marker = Path("/etc/ops890/vm-only")
    assert sys.platform == "linux" and marker.is_file()
    assert marker.read_text() == "OPS-890 disposable VM\n"
    assert (os.geteuid() != 0) if service_user else (os.geteuid() == 0)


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
                  Path("/etc/ops890/fixtures/mqtt-credentials").read_bytes())
    # Deliberately non-authorizing: whitespace makes the real HA token reader
    # return needs-secret before any transport call. Custody still uses the real
    # named LoadCredential lookup and real unprivileged preStart staging.
    token = Path("/run/agenix/hsb1-lightycon-ha-token")
    write_private(token, b"synthetic unavailable authority\n")
    Path("/run/credstore/hsb1-lightycon-ha-token").symlink_to(token)
    set_sky(False)
    Path("/var/lib/ops890/endpoint-connections").touch(mode=0o600)
    seed("v1")


def set_sky(present):
    """Only synthetic VM authority; preserve retired fixture bytes and aliases."""
    token = Path("/run/agenix/hsb1-lightycon-lametric-sky-key")
    alias = Path("/run/credstore/hsb1-lightycon-lametric-sky-key")
    if present:
        assert not token.exists() and not alias.is_symlink() and not alias.exists()
        write_private(token, b"synthetic-vm-only-sky-key\n")
        token.chmod(0o400)
        alias.symlink_to(token)
    else:
        # Only the preceding case's own files can be moved, never fleet state.
        # /run is tmpfs in the VM: retain evidence there, on the same filesystem.
        if alias.is_symlink():
            assert alias.resolve(strict=True) == token
            retired = Path("/run/ops890-retired-sky-credstore")
            assert not retired.exists() and not retired.is_symlink()
            alias.rename(retired)
        if token.exists():
            retired = Path("/run/ops890-retired-sky-agenix")
            assert not retired.exists() and not retired.is_symlink()
            token.rename(retired)
        assert not alias.exists() and not alias.is_symlink() and not token.exists()
    Path("/var/lib/ops890/sky-state").write_text("present" if present else "absent")


def guard_endpoints():
    # Tripwires, never devices. Record just a port if any adapter tries I/O.
    with selectors.DefaultSelector() as selector:
        # The HA fake takes over only after all original inert-adapter checks.
        ports = (80, 443, 4343) if Path("/run/ops971-oneshot-phase").exists() else (80, 443, 4343, 8123)
        for port in ports:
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


def inert_adapters():
    # Run only as the real unit's unprivileged preStart, after production has
    # staged runtime.json and credentials. Change no bindings or authority.
    path = Path("/run/farbspiel-v3/runtime.json")
    info = path.lstat()
    assert stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
    assert stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
    config = json.loads(path.read_text())
    hue_bound = Path("/run/ops1007-hue-bound-phase").exists()
    if hue_bound:
        # Full configs must differ only by the optional private binding.
        bound = json.loads(Path("/etc/ops890/hue-bound-config.json").read_text())
        binding = bound["lights"][1]["options"].pop("binding")
        assert bound == config
    assert len(config["lights"]) == 5
    assert sum(light["id"] == "pendant" for light in config["lights"]) == 1
    for light in config["lights"]:
        if light["id"] != "pendant":
            light["listed_only"] = True
        if light["id"] == "wz-hue-area":
            if hue_bound:
                light["listed_only"] = False
                continue
            # Empty, unpaired synthetic controller custody lets the declared
            # readout reach its specific not-paired refusal. Create it as the
            # producer UID, before any stop/start; never repair it in a one-shot.
            sys.path.insert(0, Path("/etc/ops890/producer").read_text().strip())
            from service import v3_runtime as v3
            controllers = Path("/var/lib/private/farbspiel/v3/controllers")
            controllers.mkdir(mode=0o700, exist_ok=True)
            owner = v3._controller_owner("hue", v3.Endpoint(**light["endpoint"]))
            (controllers / owner).mkdir(mode=0o700, exist_ok=True)
            light.pop("endpoint")
            light.pop("options")
    path.write_text(json.dumps(config))
    if hue_bound:
        seal_hue_binding(config, binding)


def prepare_hue_bound():
    """Only the final disposable VM phase enables the real bound Hue row."""
    Path("/run/ops1007-hue-bound-phase").touch(mode=0o600)


def seal_hue_binding(config, binding):
    """Pin-written bridge-only custody followed by the generated bound config."""
    sys.path.insert(0, Path("/etc/ops890/producer").read_text().strip())
    from service import farbspiel, v3_runtime as v3
    state = Path("/var/lib/private/farbspiel/v3")
    light = state / "lights/wz-hue-area"
    # Earlier VM phases owned an inert row. Retain that disposable evidence.
    if light.exists():
        archive = state / "ops1007-prior-inert-hue"
        assert not archive.exists() and not archive.is_symlink()
        light.rename(archive)
    loaded = v3.load_config({v3.SWITCH: "1", v3.CONFIG: "/run/farbspiel-v3/runtime.json",
                             v3.STATE: str(state)})
    runtime = v3.Runtime(loaded, producer=farbspiel)
    try:
        assert type(runtime.registry.get("wz-hue-area").adapter).__name__ == "HueBridgeOnlyAdapter"
    finally:
        runtime.close()
    stored = (light / "binding.json").read_bytes()
    assert json.loads(stored) == dict(version=2,
        binding=v3.revision(v3.AdapterFactory(runtime)._binding(loaded.lights[1])), journals=[], legacy=None)
    write_private(state / "ops1007-bridge-only-binding.json", stored)
    config["lights"][1]["options"]["binding"] = binding
    Path("/run/farbspiel-v3/runtime.json").write_text(json.dumps(config))
    bound = v3.load_config({v3.SWITCH: "1", v3.CONFIG: "/run/farbspiel-v3/runtime.json",
                           v3.STATE: str(state)})
    expected = dict(version=2,
        binding=v3.revision(v3.AdapterFactory(runtime)._binding(bound.lights[1])), journals=[], legacy=None)
    write_private(state / "ops1007-expected-bound.json", (json.dumps(expected) + "\n").encode())


def check_hue_bound():
    """Value-free startup proof using the real generated config and pin."""
    state = Path("/var/lib/private/farbspiel/v3")
    raw = json.loads(Path("/run/farbspiel-v3/runtime.json").read_text())
    hue = raw["lights"][1]
    assert hue["listed_only"] is False and "binding" in hue["options"]
    stored = json.loads((state / "lights/wz-hue-area/binding.json").read_text())
    previous = json.loads((state / "ops1007-bridge-only-binding.json").read_text())
    expected = json.loads((state / "ops1007-expected-bound.json").read_text())
    assert stored["binding"] != previous["binding"]
    # Runtime initialized this file, so an exact bound fingerprint proves the
    # first-binding migration rather than a mere HTTP listener coming up.
    assert stored == expected
    print("value-free Hue first-binding fingerprint matches generated bound row: OK")


def prepare_oneshots():
    """Transition only the disposable fixture, after the original v3 checks."""
    write_private(Path("/run/agenix/hsb1-lightycon-ha-token"), b"synthetic-vm-only-ha-token\n")
    Path("/run/ops971-oneshot-phase").touch(mode=0o600)


def hue_stream_identify():
    """Root stages a synthetic candidate; only systemd may re-own it."""
    runtime = Path("/run/farbspiel-hue-stream-check")
    assert not runtime.exists() and not runtime.is_symlink()
    runtime.mkdir(mode=0o700)
    candidates = runtime / "candidates"
    candidates.mkdir(mode=0o700)
    candidate = candidates / "input.json"
    write_private(candidate, Path("/etc/ops890/fixtures/hue-stream-candidate.json").read_bytes())
    assert runtime.stat().st_uid == candidates.stat().st_uid == candidate.stat().st_uid == 0
    dropins = Path("/run/systemd/system/farbspiel-hue-stream-check.service.d")
    dropins.mkdir(mode=0o755, exist_ok=True)
    assert not list(dropins.iterdir()), "unexpected VM drop-in"
    write_private(dropins / "ops1001-vm.conf", (
        "[Service]\nEnvironment=FARBSPIEL_HUE_STREAM_PHASE=identify\n"
        "Environment=FARBSPIEL_HUE_STREAM_CANDIDATE=/run/farbspiel-hue-stream-check/candidates/input.json\n"
        "Environment=FARBSPIEL_HUE_STREAM_SECONDS=1\n").encode())


def hue_stream_cleanup():
    """Retain only this test's override as evidence, never remove foreign files."""
    dropin = Path("/run/systemd/system/farbspiel-hue-stream-check.service.d/ops1001-vm.conf")
    if dropin.exists():
        retired = Path("/run/ops1001-retired-dropins")
        retired.mkdir(mode=0o700, exist_ok=True)
        destination = retired / str(len(list(retired.iterdir())))
        assert not destination.exists() and not destination.is_symlink()
        dropin.rename(destination)


def hue_stream_candidate_probe(runtime, after):
    """Observe root-to-DynamicUser custody and the wrapper's separate copy."""
    directory = runtime / "candidates"
    candidate = directory / "input.json"
    for path, mode in ((directory, 0o700), (candidate, 0o600)):
        info = path.lstat()
        assert info.st_uid == os.geteuid() != 0 and stat.S_IMODE(info.st_mode) == mode
        assert not path.is_symlink() and path.resolve(strict=True) == path
    info = candidate.lstat()
    assert stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if after:
        staged = runtime / "candidate.json"
        info = staged.lstat()
        assert stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        assert info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o600
        assert info.st_ino != candidate.stat().st_ino and staged.read_bytes() == candidate.read_bytes()
    print("OPS1001-CANDIDATE " + json.dumps(dict(
        phase="after" if after else "before", owned_by_dynamic_uid=True,
        directory_mode="0700", file_mode="0600", links=1, staged_copy=after)), flush=True)


def synthetic_ha():
    """Pinned upstream fake core over real loopback HTTP; persist every call."""
    assert Path("/run/ops971-oneshot-phase").is_file()
    sys.path[:0] = [Path("/etc/ops890/producer").read_text().strip(),
                    "/etc/ops890/lightycon-source/tests"]
    from fakes.ha_fake import FakeHA
    from service.ha_route_check import control

    core = FakeHA(("light.synthetic_canvas",))
    baseline = {entity: control(raw) for entity, raw in core._states.items()}
    requests = []
    lock = threading.Lock()

    def evidence():
        data = dict(baseline=baseline,
                    current={entity: control(raw) for entity, raw in core._states.items()},
                    calls=[asdict(call) for call in core.calls], requests=requests,
                    violations=core.violations)
        pending = Path("/var/lib/ops890/ha-evidence.pending")
        pending.write_text(json.dumps(data) + "\n")
        pending.replace("/var/lib/ops890/ha-evidence.json")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def respond(self, method):
            with lock:
                # This literal is disposable VM authority, never a host secret.
                if self.headers.get("Authorization") != "Bearer synthetic-vm-only-ha-token":
                    core.violations += 1
                    status, value = 401, None
                else:
                    size = int(self.headers.get("Content-Length", "0"))
                    assert 0 <= size <= 131072
                    body = json.loads(self.rfile.read(size)) if size else None
                    requests.append(dict(method=method, path=self.path, body=body,
                                         monotonic=time.monotonic()))
                    reply = core.http(method, self.path, body, 3)
                    status, value = reply.status, reply.value
                evidence()
            raw = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw)
            self.close_connection = True

        def do_GET(self):
            self.respond("GET")

        def do_POST(self):
            self.respond("POST")

    with ThreadingHTTPServer(("127.0.0.1", 8123), Handler) as server:
        evidence()
        Path("/run/ops971-ha-ready").touch(mode=0o600)
        server.serve_forever()


def custody_diagnostics(phase):
    """Metadata only, in either the guest root view or the real unit sandbox."""
    paths = [Path("/run/farbspiel-v3"), *ONE_SHOT_RUNTIME_ROOTS, Path("/var/lib/farbspiel"),
             Path("/var/lib/private/farbspiel"), Path("/var/lib/private/farbspiel/v3")]
    state = paths[-1]
    paths += [state / "runtime.lock", state / "pendant-recovery", state / "hue-recovery"]
    for directory in (Path("/run/farbspiel-v3"), *ONE_SHOT_RUNTIME_ROOTS,
                      state / "pendant-recovery", state / "hue-recovery"):
        try:
            paths.extend(sorted(directory.iterdir()))
        except OSError as error:
            print("OPS971-DIAG " + json.dumps(dict(phase=phase, path=str(directory),
                                                   listing_errno=error.errno)), flush=True)
    metadata = []
    for path in dict.fromkeys(paths):
        row = dict(path=str(path))
        try:
            info = path.lstat()
            row.update(uid=info.st_uid, gid=info.st_gid, mode=oct(stat.S_IMODE(info.st_mode)),
                       type=stat.S_IFMT(info.st_mode), links=info.st_nlink)
        except OSError as error:
            row["errno"] = error.errno
        metadata.append(row)
    print("OPS971-DIAG " + json.dumps(dict(phase=phase, uid=os.getuid(), gid=os.getgid(),
                                           paths=metadata)), flush=True)
    subprocess.run(["id"], check=True)


def oneshot_diagnostics(after=False):
    """ExecStartPre/ExecStopPost: no credential reads, no ownership repair."""
    custody_diagnostics("after" if after else "before")
    # Select a fixed declared path; environment data never constructs a path.
    runtime = next((path for path in ONE_SHOT_RUNTIME_ROOTS
                    if str(path) == os.environ["RUNTIME_DIRECTORY"]), None)
    assert runtime is not None, "unexpected one-shot runtime directory"
    info = runtime.lstat()
    assert stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() != 0
    assert stat.S_IMODE(info.st_mode) == 0o700 and runtime.resolve(strict=True) == runtime
    producer_runtime = Path("/run/farbspiel-v3")
    print("OPS971-RUNTIME " + json.dumps(dict(
        phase="after" if after else "before", real_directory=True,
        mode="0700", owned_by_dynamic_uid=True,
        producer_runtime_present=producer_runtime.exists() or producer_runtime.is_symlink())), flush=True)
    stream_check = runtime.name == "farbspiel-hue-stream-check"
    if stream_check and os.environ.get("FARBSPIEL_HUE_STREAM_PHASE") == "identify":
        hue_stream_candidate_probe(runtime, after)
    if not after:
        return
    sys.path.insert(0, Path("/etc/ops890/producer").read_text().strip())
    from service import v3_runtime as v3
    source = dict(os.environ)
    # Never construct a filesystem path from environment data (CodeQL). The
    # declared StateDirectory has exactly this alias, with this canonical root.
    state = Path("/var/lib/private/farbspiel/v3")
    assert os.environ["STATE_DIRECTORY"] == "/var/lib/farbspiel"
    assert Path("/var/lib/farbspiel").resolve(strict=True) == state.parent
    # Match the real script's CLI overrides exactly. load_config itself is
    # read-only; ExecStopPost retains the managed directories and unit sandbox.
    source.update({v3.SWITCH: "1", v3.CONFIG: os.environ["OPS971_CONFIG_FILE"],
                   v3.STATE: str(state)})
    result = dict(service_result=os.environ.get("SERVICE_RESULT"),
                  exit_code=os.environ.get("EXIT_CODE"), exit_status=os.environ.get("EXIT_STATUS"))
    if stream_check and "FARBSPIEL_HUE_STREAM_PHASE" not in os.environ:
        assert not (runtime / "hue-stream-check.json").exists()
        assert not (runtime / "candidate.json").exists()
        result["configuration"] = "not-staged"
        print("OPS971-CONFIG " + json.dumps(result), flush=True)
        return
    try:
        v3.load_config(source)
        result["configuration"] = "validated"
        # Inspect the actual staged file, before systemd removes it. Only fixed
        # route labels and a fixture-equality boolean leave the unit sandbox.
        config_file = runtime / {
            "farbspiel-ha-route-check": "ha-route-check.json",
            "farbspiel-orientation-check": "nanoleaf-orientation-check.json",
            "farbspiel-hue-readout": "hue-readout.json",
            "farbspiel-hue-stream-check": "hue-stream-check.json",
            "farbspiel-panel-readout": "nanoleaf-panel-readout.json",
        }[runtime.name]
        assert str(config_file) == source[v3.CONFIG]
        result["canvas"] = canvas_configuration_probe(json.loads(config_file.read_text()), runtime)
    except v3.ConfigurationError as error:
        result.update(configuration="refused", stage=error.stage, light=error.light,
                      field=error.field, check=error.check)
    print("OPS971-CONFIG " + json.dumps(result), flush=True)


def canvas_configuration_probe(config, runtime):
    """Value-free evidence for this VM's synthetic retained HA binding."""
    canvas, = (row for row in config["lights"] if row["id"] == "wz-canvas")
    routes = canvas["routes"]
    ha = [route for route in routes if route["route"] == "ha"]
    return dict(route=canvas["route"], routes=[route["route"] for route in routes],
                ha_entry_intact=ha == [dict(
                    route="ha", endpoint=dict(address="127.0.0.1", port=8123, tls=False),
                    credential_file=str(runtime / "ha-authority"),
                    ha=dict(entities=["light.synthetic_canvas"], reviewed=True,
                            profile="nanoleaf", user="lightycon"))])


def producer_runtime_snapshot():
    """Value-free metadata/listing; never open a producer credential or config."""
    runtime = Path("/run/farbspiel-v3")
    try:
        info = runtime.lstat()
    except FileNotFoundError:
        print(json.dumps(dict(present=False)))
        return

    def metadata(info):
        return dict(inode=info.st_ino, device=info.st_dev, mode=info.st_mode,
                    uid=info.st_uid, gid=info.st_gid, links=info.st_nlink,
                    size=info.st_size, mtime_ns=info.st_mtime_ns, ctime_ns=info.st_ctime_ns)

    # If a regression creates a symlink, lstat still records it without hiding
    # the difference. Listing names and custody cannot disclose file contents.
    print(json.dumps(dict(present=True, metadata=metadata(info),
                          listing={entry.name: metadata(entry.lstat())
                                   for entry in sorted(runtime.iterdir())})))


def check_idle_recovery(raw):
    value = json.loads(raw)
    if value == {}:
        return  # The commissioning file before the first successful tick.
    assert isinstance(value, dict), "invalid pendant recovery journal"
    binding = value.pop("binding", None)
    # A connected pendant's real tick persists its idle journal. Preserve the
    # no-command assertion instead of requiring the initial bytes forever.
    assert isinstance(binding, str) and binding and value == dict(
        version=1, ordinal=0, epoch=0, pending={}, quarantined=False, k=0,
        last_suspicion=None, clearance=[], incidents=[], no_profile_hold=None,
    ), "pendant recovery contains commands or quarantine"


def check_custody(in_service_mount=False):
    sky_present = Path("/var/lib/ops890/sky-state").read_text() == "present"
    pid = subprocess.check_output(
        ["systemctl", "show", "farbspiel.service", "-p", "MainPID", "--value"], text=True,
    ).strip()
    if not in_service_mount:
        token = Path("/run/agenix/hsb1-lightycon-lametric-sky-key")
        alias = Path("/run/credstore/hsb1-lightycon-lametric-sky-key")
        if sky_present:
            assert alias.is_symlink() and alias.resolve(strict=True) == token
            info = token.lstat()
            assert stat.S_ISREG(info.st_mode) and info.st_uid == 0
            assert stat.S_IMODE(info.st_mode) == 0o400 and info.st_nlink == 1
        else:
            assert not token.exists() and not alias.exists() and not alias.is_symlink()
        # StateDirectory may use an idmapped mount. Inspect the same ownership
        # view as the real service, rather than assuming host-side UID mapping.
        subprocess.run(["nsenter", "--target", pid, "--mount", sys.executable,
                        __file__, "custody-in-service-mount"], check=True)
        return
    uid = Path("/proc", pid).stat().st_uid
    assert uid != 0, "DynamicUser must be unprivileged"
    sky = Path("/run/farbspiel-v3/sky-key")
    assert sky.exists() == sky_present and not sky.is_symlink()
    for name in ("mqtt", "ha-authority", "runtime.json") + (("sky-key",) if sky_present else ()):
        info = Path("/run/farbspiel-v3", name).lstat()
        assert stat.S_ISREG(info.st_mode) and info.st_uid == uid
        assert stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
    for directory in (Path("/run/farbspiel-v3"),
                      Path("/var/lib/private/farbspiel/v3/pendant-recovery"),
                      Path("/var/lib/private/farbspiel/v3/hue-recovery")):
        info = directory.lstat()
        assert stat.S_ISDIR(info.st_mode) and info.st_uid == uid
        assert stat.S_IMODE(info.st_mode) == 0o700
    recovery = Path("/var/lib/private/farbspiel/v3/pendant-recovery/recovery.json")
    info = recovery.lstat()
    assert stat.S_ISREG(info.st_mode) and info.st_uid == uid
    assert stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
    check_idle_recovery(recovery.read_bytes())
    runtime_config = json.loads(Path("/run/farbspiel-v3/runtime.json").read_text())
    hue = next(row for row in runtime_config["lights"] if row["id"] == "wz-hue-area")
    assert hue["listed_only"] is True and not {"endpoint", "options", "credential_file"}.intersection(hue)
    assert Path("/var/lib/farbspiel").is_symlink(), "real DynamicUser state alias required"
    assert Path("/var/lib/farbspiel").resolve() == Path("/var/lib/private/farbspiel")
    print("value-free credential and recovery custody: OK")


def unit_properties():
    output = subprocess.check_output([
        "systemctl", "show", "farbspiel.service",
        "-p", "MainPID", "-p", "InvocationID", "-p", "NRestarts",
        "-p", "ExecMainStartTimestampMonotonic",
    ], text=True)
    return dict(line.split("=", 1) for line in output.splitlines())


def check_python_env():
    properties = unit_properties()
    expected = Path("/etc/ops890/python-executable").read_text().strip()
    command = Path("/proc", properties["MainPID"], "cmdline").read_bytes().split(b"\0")
    executable = os.fsdecode(command[0])
    # Nix's withPackages wrapper preserves/resolves argv[0]. Do not execute
    # /proc/PID/exe: that bypasses the package environment and loses Paho.
    assert Path(executable).resolve() == Path(expected).resolve(), "service interpreter differs from module pythonEnv"
    actual = subprocess.check_output([
        executable, "-c", "import paho.mqtt; print(paho.mqtt.__version__)",
    ], text=True).strip()
    module = json.loads(Path("/etc/ops890/fixtures/python-env.json").read_text())["paho_version"]
    assert actual == module, "service Paho version differs from module pythonEnv"
    print("value-free Paho provenance: service=" + actual + "; module=" + module)


def check_broker_auth():
    """Real CONNACK refusals; these probes never authenticate successfully."""
    def field(value):
        return len(value).to_bytes(2, "big") + value

    for authenticate in (False, True):
        flags = 0xc2 if authenticate else 0x02
        payload = field(b"ops958-auth-refusal")
        if authenticate:
            payload += field(b"synthetic") + field(b"deliberately-wrong")
        body = b"\x00\x04MQTT\x04" + bytes([flags]) + b"\x00\x1e" + payload
        assert len(body) < 128
        with socket.create_connection(("127.0.0.1", 1883), timeout=2) as connection:
            connection.sendall(b"\x10" + bytes([len(body)]) + body)
            reply = b""
            while len(reply) < 4:
                chunk = connection.recv(4 - len(reply))
                assert chunk, "broker closed without an authentication CONNACK"
                reply += chunk
        assert reply[:3] == b"\x20\x02\x00" and reply[3] in (4, 5), "broker admitted anonymous or invalid authority"
    print("value-free broker authentication refusals: OK")


def journal_rows(*selection):
    output = subprocess.check_output([
        "journalctl", "--no-pager", "-b", "-o", "json", *selection,
    ], text=True)
    return [json.loads(line) for line in output.splitlines() if line]


def status_shape(status, pendant):
    """OPS-1069: fixed, allowlisted labels for the fields the verdict reads.

    Never raises and never copies a raw value into the log: anything outside
    the allowlist becomes "absent" or "other". Diagnostics cannot change the
    verdict, which is computed separately from the raw status."""
    def label(value, allowed):
        # Same == semantics as the verdict (3.0 == 3 labels as 3); the label is
        # always the allowlist constant, never the observed value itself.
        if value is None:
            return "absent"
        try:
            for item in allowed:
                if value == item:
                    return item
        except Exception:
            pass
        return "other"

    def truth(container, key):
        # Same truthiness as the verdict's bare `pendant["paired"]`.
        if not isinstance(container, dict) or key not in container:
            return "absent"
        try:
            return "truthy" if container[key] else "falsy"
        except Exception:
            return "other"
    try:
        playback = pendant.get("playback") if isinstance(pendant, dict) else None
        connection = pendant.get("connection") if isinstance(pendant, dict) else None
        return dict(
            # Container presence, so a missing playback object is distinct
            # from a missing playback.mqtt field.
            playback=("absent" if not isinstance(pendant, dict) or "playback" not in pendant
                      else "object" if isinstance(playback, dict) else "other"),
            contract=label(status.get("contract_version") if isinstance(status, dict) else None, (3,)),
            mqtt=label(status.get("mqtt") if isinstance(status, dict) else None, ("connected", "disconnected")),
            playback_mqtt=label(playback.get("mqtt") if isinstance(playback, dict) else None,
                                ("connected", "disconnected")),
            # lightycon connection_truth vocabulary (service/adapters/base.py).
            state=label(pendant.get("state") if isinstance(pendant, dict) else None,
                        ("ready", "offline", "syncing", "unpaired", "needs-secret", "unsupported",
                         "listed-only")),
            blocked=label(connection.get("blocked") if isinstance(connection, dict) else None,
                          ("device-unreachable", "sync-unknown", "ambiguous-command", "syncing",
                           "not-paired", "needs-secret", "unsupported", "ha-unbound", "listed-only")),
            paired=truth(pendant, "paired"),
            mode=label(pendant.get("mode") if isinstance(pendant, dict) else None,
                       ("direct", "home-assistant")),
        )
    except Exception:
        return dict(shape="unreadable")


def mqtt_stayed_connected(samples, renewals, sign_ins):
    """OPS-1069: ready once, then ready until the end, bar one known flicker.

    samples: (microseconds, ready, flicker) in order; renewals: microseconds
    of each SUBSCRIBE in the broker log, on the same clock; sign_ins: how often
    the service signed in at the broker in the window. A flicker is one sample
    that differs from ready only by state=offline, blocked=device-unreachable.
    At most one is accepted, only between two ready samples, within 1 s of a
    renewal and with a single sign-in. Limit: a real outage that only one
    sample sees (always shorter than two sample gaps, about 1 s), with MQTT
    still connected, right at a renewal, passes too.
    """
    first = next((i for i, sample in enumerate(samples) if sample[1]), None)
    if first is None or not samples[-1][1]:
        return False
    lost = [i for i in range(first, len(samples)) if not samples[i][1]]
    if not lost:
        return True
    at, _, flicker = samples[lost[0]]
    return (len(lost) == 1 and flicker and sign_ins == 1
            and any(abs(at - renewal) <= 1_000_000 for renewal in renewals))


def observe_mqtt():
    """Observe the real service for 60 guest seconds after its process starts."""
    properties = unit_properties()
    started_us = int(properties["ExecMainStartTimestampMonotonic"])
    assert started_us > 0 and properties["InvocationID"], "missing service invocation clock"
    deadline = started_us / 1_000_000 + 60
    assert time.monotonic() < deadline, "MQTT guard began after the 60 s startup window"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    connected = False
    observed = False
    samples = []  # (microseconds since the unit start, ready, flicker)
    devices_match = False
    # OPS-1069: value-free diagnostics only. Record each change of the fields
    # the verdict reads (status words and booleans, no topics or credentials),
    # with its offset from the unit start, so a failure names the field that
    # was missing or dropped. The verdict never reads this trace.
    transitions = []
    last_shape = None

    def emit_trace():
        # Exits that skip the JSON result put the bounded, value-free trace on
        # stderr (the VM console log) first. Never raises; asserts stay as is.
        try:
            print("OPS1069-MQTT-TRACE " + json.dumps(transitions), file=sys.stderr)
        except Exception:
            pass
    # Requests sent in-window count even if their response arrives after the
    # deadline. A fixed timeout avoids false failures from a shrinking budget.
    # Require the final sample AND no sampled loss after the first connection,
    # except the one flicker mqtt_stayed_connected() describes.
    while (sent := time.monotonic()) < deadline:
        stage, shape, flicker = "http", None, False
        try:
            with opener.open("http://127.0.0.1:8766/api/status", timeout=2) as response:
                if response.status != 200:
                    raise ValueError("MQTT status HTTP response was not 200")
                stage = "read"
                body = response.read(1_048_577)
                stage = "json"
                status = json.loads(body)
            stage = "lights"
            candidates = (light for light in status["lights"] if light["id"] == "pendant")
            stage = "pendant"
            pendant = next(candidates)
            stage = "devices"
            devices_match = pendant["devices"] == [
                {"ieee": "0x00124b0000000001"}, {"ieee": "0x00124b0000000002"}]
            if not devices_match:
                if len(transitions) < 240:
                    transitions.append(dict(t=round(sent - started_us / 1_000_000, 1), devices="mismatch"))
                emit_trace()
            assert devices_match, "pendant IEEE devices mismatch"
            observed = True
            stage = "fields"
            shape = status_shape(status, pendant)
            # Everything a ready sample needs except the state itself.
            linked = bool(status["contract_version"] == 3
                          and status["mqtt"] == "connected"
                          and pendant["playback"]["mqtt"] == "connected"
                          and pendant["paired"] and pendant["mode"] == "direct")
            connected = linked and pendant["state"] == "ready"
            connection = pendant.get("connection")
            flicker = (linked and pendant["paired"] is True
                       and pendant["state"] == "offline" and isinstance(connection, dict)
                       and connection.get("blocked") == "device-unreachable")
        except (OSError, ValueError, TypeError, KeyError, StopIteration) as error:
            connected = False
            # Keep the field labels when a verdict field raised, plus the
            # exception class and stage, so a missing key never looks like a value.
            shape = dict(shape or {}, error=type(error).__name__, stage=stage)
        if shape != last_shape and len(transitions) < 240:
            transitions.append(dict(t=round(sent - started_us / 1_000_000, 1), **shape))
            last_shape = shape
        samples.append((round(sent * 1_000_000) - started_us, connected, flicker))
        time.sleep(max(0, min(sent + .5, deadline) - time.monotonic()))

    def in_window(row):
        return started_us <= int(row["__MONOTONIC_TIMESTAMP"]) <= started_us + 60_000_000

    def text(row):
        # journalctl gives a byte list, or null, for a message it cannot show as text.
        message = row.get("MESSAGE")
        if isinstance(message, list):
            return bytes(message).decode("utf-8", "replace")
        return message if isinstance(message, str) else ""

    # Each seed gets its own invocation and monotonic broker-log interval. Old
    # authenticated clients (or a previous seed) cannot satisfy this assertion.
    broker = journal_rows("-u", "mosquitto.service")
    sign_ins = sum(bool(in_window(row) and re.search(
        r"New client connected from 127\.0\.0\.1:\d+ as \S+ .*u'synthetic'\)",
        text(row))) for row in broker)
    # Same zero point as the samples: guest monotonic time minus the unit start.
    renewals = [int(row["__MONOTONIC_TIMESTAMP"]) - started_us for row in broker
                if in_window(row) and re.search(r"\bReceived SUBSCRIBE from \S+", text(row))]
    first_ready = next((i for i, sample in enumerate(samples) if sample[1]), len(samples))
    ever_connected = first_ready < len(samples)
    stayed = mqtt_stayed_connected(samples, renewals, sign_ins)
    service = journal_rows("_SYSTEMD_INVOCATION_ID=" + properties["InvocationID"])
    messages = [text(row).lower() for row in service if in_window(row)]
    after = unit_properties()
    # Fixed scheduler codes carry no light ID at this pin. Reject every refusal,
    # a stronger check that includes the pendant without guessing attribution.
    if not devices_match:
        emit_trace()
    assert devices_match, "pendant IEEE devices mismatch"
    print(json.dumps(dict(
        status_observed=observed, api_connected=bool(connected),
        pendant_devices="match" if devices_match else "mismatch",
        disconnected_after_connect=ever_connected and not stayed,
        # Visible on purpose, so that the frequency of the flicker stays known.
        accepted_flicker=next((round(at / 1_000_000, 2) for at, ready, _ in samples[first_ready:]
                               if not ready), None) if stayed else None,
        broker_authenticated=sign_ins > 0,
        scheduler_refused=any("v3-scheduler-refused" in message for message in messages),
        startup_failed=any("startup failed" in message for message in messages),
        transitions=transitions,
        same_invocation=after["InvocationID"] == properties["InvocationID"],
        no_restarts=after["NRestarts"] == "0",
    )))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("expected one OPS-890 fixture action; no path arguments")
    action = sys.argv[1]
    if action == "make-fixtures":
        make_fixtures()
    elif action == "inert-adapters":
        require_vm(service_user=True)
        inert_adapters()
    elif action in ("oneshot-before", "oneshot-after", "producer-identity"):
        require_vm(service_user=True)
        if action == "producer-identity":
            custody_diagnostics("producer")
        else:
            oneshot_diagnostics(after=action == "oneshot-after")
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
        elif action in ("sky-present", "sky-absent"):
            set_sky(action == "sky-present")
        elif action == "custody":
            check_custody()
        elif action == "custody-in-service-mount":
            check_custody(in_service_mount=True)
        elif action == "python-env":
            check_python_env()
        elif action == "broker-auth":
            check_broker_auth()
        elif action == "observe-mqtt":
            observe_mqtt()
        elif action == "prepare-oneshots":
            prepare_oneshots()
        elif action == "hue-stream-identify":
            hue_stream_identify()
        elif action == "hue-stream-cleanup":
            hue_stream_cleanup()
        elif action == "prepare-hue-bound":
            prepare_hue_bound()
        elif action == "check-hue-bound":
            check_hue_bound()
        elif action == "synthetic-ha":
            synthetic_ha()
        elif action == "oneshot-root-diagnostics":
            custody_diagnostics("guest-root")
        elif action == "producer-runtime-snapshot":
            producer_runtime_snapshot()
        else:
            raise SystemExit("unknown OPS-890 fixture action")
