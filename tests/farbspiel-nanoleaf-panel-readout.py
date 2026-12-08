"""OPS-979: declared staging/argv and pinned GET-only panel CLI, offline.

Every identity, address and authority below is synthetic. Only temporary state
is writable; the pinned source supplies its transport injection seam and fake.
"""

from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import io
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
from types import SimpleNamespace
from unittest.mock import patch


def fixture_path(value):
    """Keep caller-selected fixtures inside temporary storage or the Nix store."""
    if not value:
        raise AssertionError("empty fixture path")
    candidate = os.path.realpath(value)
    for directory in ("/tmp", tempfile.gettempdir(), "/nix/store"):
        if candidate.startswith(os.path.realpath(directory) + os.sep):
            return Path(candidate)
    raise AssertionError("fixture resolves outside temporary storage or the Nix store")


def metadata(path):
    info = path.stat()
    return tuple(getattr(info, name) for name in (
        "st_dev", "st_ino", "st_mode", "st_uid", "st_gid", "st_size",
        "st_nlink", "st_mtime_ns", "st_ctime_ns"))


def tool(source, argv):
    root = Path.cwd()
    config_path = root / "run/farbspiel-panel-readout/nanoleaf-panel-readout.json"
    state = root / "var/lib/private/farbspiel/v3"
    output_path = state / "canvas-review/wz-canvas-panels.json"
    assert argv == ["--config", str(config_path), "--light", "wz-canvas",
                    "--state-directory", str(state), "--output", str(output_path)]
    (root / "argv.json").write_text(json.dumps(argv))
    sys.path[:0] = [str(source), str(source / "tests")]
    from service import nanoleaf_panel_readout as readout
    from service import v3_runtime as v3
    from service.adapters import nanoleaf as nl
    from fakes.nanoleaf_fake import NanoleafFake
    from test_v3_runtime import Clock

    config = json.loads(config_path.read_text())
    canvas, = (row for row in config["lights"] if row["id"] == "wz-canvas")
    direct, = (row for row in canvas["routes"] if row["route"] == "direct")
    assert "options" not in canvas, "readout precedes panel options and verification"
    clock = Clock()
    fake = NanoleafFake(clock, zero=False)
    # Synthetic emitting control square, ordinary squares, and an accessory.
    fake.layout["layout"].update(numPanels=4, positionData=[
        dict(panelId=101, x=0, y=0, o=0, shapeType=3),
        dict(panelId=102, x=100, y=0, o=0, shapeType=2),
        dict(panelId=103, x=0, y=-100, o=0, shapeType=2),
        dict(panelId=199, x=200, y=0, o=0, shapeType=12)])
    scenario = os.environ["PANEL_READOUT_SCENARIO"]
    angle = {"zero": 0, "other": 45}.get(scenario, 90)
    rotation = str(angle) if angle != 45 else "other"
    fake.layout["globalOrientation"]["value"] = angle
    before = deepcopy(fake.state), fake.current, deepcopy(fake.layout)
    factories, opened = [], []

    def transport(address, port):
        assert (address, port) == (direct["endpoint"]["address"], direct["endpoint"]["port"])
        factories.append(True)
        return fake

    real_open = os.open

    def counted(path, *args, **kwargs):
        name = os.fspath(path)
        if name == str(state / "lights/wz-canvas/credentials/authority"):
            opened.append(True)
        assert "ha-authority" not in name, "stored direct authority only"
        return real_open(path, *args, **kwargs)

    execute = readout.execute

    def offline(args, **kwargs):
        return execute(args, clock=clock, wait=clock.advance, environ={},
                       transport_factory=transport, **kwargs)

    output = io.StringIO()
    with patch.object(readout, "execute", side_effect=offline), \
         patch.object(nl, "SocketHTTPTransport", side_effect=AssertionError("fake only")), \
         patch.object(v3.Runtime, "start", side_effect=AssertionError("runtime must stay stopped")), \
         patch("socket.socket", side_effect=AssertionError("network forbidden")), \
         patch("socket.create_connection", side_effect=AssertionError("network forbidden")), \
         patch.object(os, "open", side_effect=counted), \
         patch.object(sys, "argv", [str(source / "scripts/nanoleaf-panel-readout.py"), *argv]), \
         redirect_stdout(output):
        try:
            runpy.run_path(str(source / "scripts/nanoleaf-panel-readout.py"), run_name="__main__")
        except SystemExit as result:
            code = result.code
        else:
            raise AssertionError("pinned CLI did not exit")
    text = output.getvalue()
    assert len(text.splitlines()) == 1
    result = json.loads(text)
    for private in ("synthetic-fixture-only", direct["endpoint"]["address"],
                    "101", "102", "103", "199", str(root), "credentials/authority"):
        assert private not in text, "private fixture data escaped"
    assert fake.auth_requests == 0 and not fake.commands
    assert (fake.state, fake.current, fake.layout) == before
    assert json.loads(config_path.read_text()) == config
    refusals = dict(locked="v3-runtime-must-be-off", existing="output-exists",
                    ha="not-direct", listed="listed-only", unpaired="not-paired",
                    unsafe="operation-failed stage=output light=- field=output check=mode")
    if scenario in refusals:
        assert code == 2 and result == {"error": refusals[scenario]}, result
        assert not factories and not fake.requests and not opened
        assert output_path.exists() == (scenario == "existing")
    else:
        assert code == 0 and result == dict(emitting=3, accessory=1, unknown=0,
                                           rotation=rotation, shapes_supported=True), result
        assert factories == [True] and opened
        assert [request[:2] for request in fake.requests] == [("GET", "/state"), ("GET", "/panelLayout")]
        assert json.loads(output_path.read_text()) == dict(panels=[101, 102, 103], rotation=rotation)
        info = output_path.lstat()
        assert stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
        assert info.st_uid == os.getuid() and info.st_nlink == 1
        assert stat.S_IMODE(output_path.parent.stat().st_mode) == 0o700
        assert list(output_path.parent.iterdir()) == [output_path], "no pending output remains"
    print(text, end="")
    return code


def verify(source, generated):
    repo = Path(__file__).resolve().parents[1]
    assert "/run/farbspiel-v3" not in generated.read_text()
    assert "/run/farbspiel-panel-readout/" in generated.read_text()
    sys.path.insert(0, str(source))
    from service import v3_runtime as v3
    module = (repo / "hosts/hsb1/farbspiel.nix").read_text()
    unit = re.search(r"^  systemd.services.farbspiel-nanoleaf-panel-readout = \{(.*?)^  \};", module, re.M | re.S)
    script = re.search(r"^    script = ''(.*?)^    '';", unit[1], re.M | re.S)[1]
    scenarios = ("passed", "zero", "other", "locked", "existing", "ha", "listed", "unpaired", "unsafe")
    for scenario in scenarios:
        with tempfile.TemporaryDirectory(prefix="ops979-panel-") as temporary:
            root = Path(temporary).resolve()
            root.chmod(0o700)
            state = root / "var/lib/private/farbspiel"
            runtime = root / "run/farbspiel-panel-readout"
            producer_runtime = root / "run/farbspiel-v3"
            for directory in (state, runtime, producer_runtime, state / "v3", state / "v3/pendant-recovery",
                              state / "v3/hue-recovery"):
                directory.mkdir(mode=0o700, parents=True)
            alias = root / "var/lib/farbspiel"
            alias.symlink_to(state, target_is_directory=True)

            def paths(value):
                if isinstance(value, dict):
                    return {key: paths(item) for key, item in value.items()}
                if isinstance(value, list):
                    return [paths(item) for item in value]
                return str(root) + value if isinstance(value, str) and value.startswith("/") else value

            config = paths(json.loads(generated.read_text()))
            canvas, = (row for row in config["lights"] if row["id"] == "wz-canvas")
            assert canvas["route"] == "direct" and "options" not in canvas
            if scenario == "ha":
                canvas["route"] = "ha"
            canvas["listed_only"] = scenario == "listed"
            immutable = root / "immutable-config.json"
            immutable.write_text(json.dumps(config))
            immutable.chmod(0o600)
            preserved = []
            for target, content in ((state / "v3/settings.json", b'{"synthetic":"favourites"}'),
                                    (state / "v3/pendant-recovery/recovery.json", b"{}"),
                                    (producer_runtime / "mqtt", b"synthetic-shared-runtime")):
                target.write_bytes(content)
                target.chmod(0o600)
                preserved.append((target, content, metadata(target)))
            producer_runtime_metadata = metadata(producer_runtime)
            binding_before = None
            if scenario != "unpaired":
                loaded = v3.load_config({v3.SWITCH: "1", v3.CONFIG: str(immutable),
                                         v3.STATE: str(state / "v3")})
                selected, = (row for row in loaded.lights if row.public.adapter.light == "wz-canvas")
                v3.AdapterFactory(SimpleNamespace(config=loaded)).directory(selected)
                binding_before = json.loads((state / "v3/lights/wz-canvas/binding.json").read_text())["binding"]
                parent = state / "v3/lights/wz-canvas/credentials"
                parent.mkdir(mode=0o700)
                authority = parent / "authority"
                authority.write_bytes(b"synthetic-fixture-only")
                authority.chmod(0o600)
                preserved.append((authority, authority.read_bytes(), metadata(authority)))
            immutable.chmod(0o444)
            preserved.append((immutable, immutable.read_bytes(), metadata(immutable)))
            review = state / "v3/canvas-review"
            directory_before = None
            if scenario in ("existing", "unsafe", "zero"):
                review.mkdir(mode=0o755 if scenario == "unsafe" else 0o700)
                if scenario == "unsafe":
                    review.chmod(0o755)  # Do not let the caller's umask repair this negative fixture.
                info = review.stat()
                directory_before = info.st_ino, info.st_uid, info.st_mode
                if scenario == "existing":
                    old = review / "wz-canvas-panels.json"
                    old.write_bytes(b"synthetic-prior-evidence")
                    old.chmod(0o600)
                    preserved.append((old, old.read_bytes(), metadata(old)))
            staged = runtime / "nanoleaf-panel-readout.json"
            staged.write_bytes(b"stale-config-must-be-replaced")
            environment = dict(os.environ, STATE_DIRECTORY=str(alias), RUNTIME_DIRECTORY=str(runtime),
                               PANEL_READOUT_SCENARIO=scenario,
                               FARBSPIEL_NANOLEAF_ORIENTATION_CONFIG="ignored-by-panel-readout")
            environment.pop("CREDENTIALS_DIRECTORY", None)
            rendered = textwrap.dedent(script).replace("''${", "${")
            rendered = re.sub(r"\$\{pkgs.coreutils\}/bin/(install|mkdir|readlink)",
                              lambda match: shlex.quote(shutil.which(match[1])), rendered)
            rendered = rendered.replace("${v3OneShotConfigs.farbspiel-nanoleaf-panel-readout}",
                                        shlex.quote(str(immutable)))
            rendered = rendered.replace("${producer}/bin/lightycon-nanoleaf-panel-readout",
                shlex.join([sys.executable, str(Path(__file__).resolve()), "--tool", str(source)]))
            lock = None
            try:
                if scenario == "locked":
                    lock = os.open(state / "v3/runtime.lock", os.O_CREAT | os.O_RDWR, 0o600)
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = subprocess.run(["bash", "-eu", "-c", rendered], cwd=root,
                                        env=environment, capture_output=True, text=True, timeout=30)
            finally:
                if lock is not None:
                    os.close(lock)
            expected_code = 0 if scenario in ("passed", "zero", "other") else 2
            assert result.returncode == expected_code and not result.stderr, (scenario, result)
            assert len(result.stdout.splitlines()) == 1
            assert staged.read_bytes() == immutable.read_bytes()
            info = staged.lstat()
            assert stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
            assert info.st_uid == os.getuid() and info.st_ino != immutable.stat().st_ino
            assert list(runtime.iterdir()) == [staged]
            assert list(producer_runtime.iterdir()) == [producer_runtime / "mqtt"]
            assert metadata(producer_runtime) == producer_runtime_metadata
            if directory_before is not None:
                info = review.stat()
                assert (info.st_ino, info.st_uid, info.st_mode) == directory_before
            else:
                assert stat.S_IMODE(review.stat().st_mode) == 0o700
            for target, content, original_metadata in preserved:
                assert target.read_bytes() == content and metadata(target) == original_metadata
            if binding_before is not None:
                assert json.loads((state / "v3/lights/wz-canvas/binding.json").read_text())["binding"] == binding_before
    print("T134: pinned panel CLI through declared staging/argv: GET-only health/layout, emitting control square included, accessory excluded, rotations 0/90/other, counts-only stdout, private 0600 output in service-owned 0700 review directory")
    print("T134: runtime-lock/existing-output/HA/listed/unpaired/unsafe-directory refusals; fresh per-unit config variant, no candidate override or authority staging, producer runtime/settings/binding/authority and prior output preserved")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--tool":
        sys.exit(tool(fixture_path(sys.argv[2]), sys.argv[3:]))
    if len(sys.argv) != 3:
        raise SystemExit("usage: farbspiel-nanoleaf-panel-readout.py SOURCE GENERATED_CONFIG")
    verify(*(fixture_path(value) for value in sys.argv[1:]))
