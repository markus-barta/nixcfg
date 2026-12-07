"""OPS-979: declared staging/argv and pinned orientation CLI, entirely offline.

Only temporary synthetic config/state are opened. The real adapter's factory
receives the upstream in-process fake; production transports/sockets must fail.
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
    config_path = root / "run/farbspiel-orientation-check/nanoleaf-orientation-check.json"
    state = root / "var/lib/private/farbspiel/v3"
    assert argv == ["--config", str(config_path), "--light", "wz-canvas",
                    "--state-directory", str(state), "--hold", "20"]
    (root / "argv.json").write_text(json.dumps(argv))
    sys.path[:0] = [str(source), str(source / "tests")]
    from service import nanoleaf_orientation_check as check
    from service import v3_runtime as v3
    from service.adapters import nanoleaf as nl
    from fakes.nanoleaf_fake import NanoleafFake
    from test_v3_runtime import Clock

    config = json.loads(config_path.read_text())
    canvas, = (row for row in config["lights"] if row["id"] == "wz-canvas")
    direct, = (row for row in canvas["routes"] if row["route"] == "direct")
    clock = Clock()
    fake = NanoleafFake(clock, zero=False)
    fake.layout["layout"].update(numPanels=9, positionData=[
        dict(panelId=11 + y * 3 + x, x=x * 100, y=-y * 100, o=0,
             shapeType=3 if x == y == 0 else 2)
        for y in range(3) for x in range(3)])
    fake.layout["globalOrientation"]["value"] = 90
    fake.current = "Reference"
    fake.state["colorMode"] = "effect"
    fake.state["brightness"]["value"] = 37
    scenario = os.environ["ORIENTATION_CHECK_SCENARIO"]
    if scenario == "off":
        fake.state["on"]["value"] = False
    before = deepcopy(fake.state), fake.current
    factories, opened, held = [], [], []

    def transport(address, port):
        assert (address, port) == (direct["endpoint"]["address"], direct["endpoint"]["port"])
        factories.append(True)
        return fake

    def wait(seconds):
        if seconds <= .1 and fake.current in ("*Static*", "*Dynamic*"):
            held.append(seconds)
            if scenario == "foreign":
                fake.state["brightness"]["value"] = 51
        clock.advance(seconds)

    request = fake.request

    def fail_restore(method, resource, **kwargs):
        reply = request(method, resource, **kwargs)
        if method == "PUT" and resource == "/effects" and kwargs["body"].get("select") == "Reference":
            fake.current = "Second"
        return reply

    if scenario == "restore-failed":
        fake.request = fail_restore
    real_open = os.open

    def counted(path, *args, **kwargs):
        name = os.fspath(path)
        if name == str(state / "lights/wz-canvas/credentials/authority"):
            opened.append(True)
        assert "ha-authority" not in name, "direct check must not open HA authority"
        return real_open(path, *args, **kwargs)

    execute = check.execute

    def offline(args, **kwargs):
        return execute(args, clock=clock, wait=wait, environ={}, transport_factory=transport, **kwargs)

    output = io.StringIO()
    with patch.object(check, "execute", side_effect=offline), \
         patch.object(nl, "SocketHTTPTransport", side_effect=AssertionError("fake only")), \
         patch.object(v3.Runtime, "start", side_effect=AssertionError("runtime must stay stopped")), \
         patch("socket.socket", side_effect=AssertionError("network forbidden")), \
         patch("socket.create_connection", side_effect=AssertionError("network forbidden")), \
         patch.object(os, "open", side_effect=counted), \
         patch.object(sys, "argv", [str(source / "scripts/nanoleaf-orientation-check.py"), *argv]), \
         redirect_stdout(output):
        try:
            runpy.run_path(str(source / "scripts/nanoleaf-orientation-check.py"), run_name="__main__")
        except SystemExit as result:
            code = result.code
        else:
            raise AssertionError("pinned CLI did not exit")
    text = output.getvalue()
    assert len(text.splitlines()) == 1
    result = json.loads(text)
    assert set(result) == {"light", "rotation", "panels", "steps", "verdict", "restored"}
    assert result["light"] == "wz-canvas"
    for private in ("synthetic-fixture-only", direct["endpoint"]["address"],
                    "Reference", "Second", "panel:", str(root), "credentials/authority"):
        assert private not in text, "private fixture data escaped"
    assert fake.auth_requests == 0, "orientation check never pairs"
    assert canvas.get("options", {}).get("orientation_confirmed", False) is False
    if scenario.startswith("candidate"):
        assert canvas["options"]["verified_canvas"] is True
    assert json.loads(config_path.read_text()) == config, "check never confirms orientation"
    if scenario in ("locked", "ha", "listed"):
        message = {"locked": "v3-runtime-must-be-off", "ha": "not-direct", "listed": "listed-only"}[scenario]
        assert code == 2 and result["verdict"] == "refused", result
        assert result["steps"][-1]["message"] == message, result
        assert not factories and not fake.requests and not fake.commands and not opened
    elif scenario == "unpaired":
        assert code == 2 and result["verdict"] == "refused", result
        assert result["steps"][-1]["message"] == "adapter-refused", result
        assert any(step.get("step") == "health" and step.get("outcome") == "not-sent"
                   and step.get("error") == "not-paired" for step in result["steps"]), result
        assert not fake.requests and not fake.commands and not held
    elif scenario == "default-unverified":
        assert canvas["options"]["verified_canvas"] is False
        assert code == 2 and result["verdict"] == "refused", result
        assert factories == [True] and opened and not fake.commands and not held
    else:
        assert factories == [True] and opened, "read paired authority from private state"
        assert result["rotation"] == "90" and result["panels"] == dict(red=3, green=2, white=4)
        display, = (command for command in fake.commands if command.points)
        pixels = {pid: (r, g, b) for pid, r, g, b in display.fields}
        # Hand-computed 90-degree grid bands, including the emitting control square.
        assert {pid for pid, rgb in pixels.items() if rgb == (255, 0, 0)} == {11, 14, 17}
        assert {pid for pid, rgb in pixels.items() if rgb == (0, 255, 0)} == {18, 19}
        assert {pid for pid, rgb in pixels.items() if rgb == (24, 24, 24)} == {12, 13, 15, 16}
        assert abs(sum(held) - 20) < .001, "hold uses the declared 20 seconds"
        if scenario in ("passed", "off", "candidate", "candidate-absent"):
            assert code == 0 and result["verdict"] == "passed" and result["restored"], result
            assert (fake.state, fake.current) == before
            restore, = (command for command in fake.commands if command.operation == "effect")
            assert restore.at - display.at >= 20
            saved = json.loads((state / "lights/wz-canvas/routes/direct/recovery.json").read_text())
            assert saved["work"] == [] and saved["epoch"] is None
        elif scenario == "foreign":
            assert code == 3 and result["verdict"] == "changed-by-someone-else" and not result["restored"], result
            assert fake.state["brightness"]["value"] == 51
            assert not any(command.operation == "effect" for command in fake.commands)
        else:
            assert scenario == "restore-failed" and code == 1 and result["verdict"] == "failed", result
            assert result["steps"][-1]["message"] == "restore-not-confirmed" and not result["restored"]
    print(text, end="")
    return code


def verify(source, generated):
    repo = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(source))
    from service import v3_runtime as v3
    module = (repo / "hosts/hsb1/farbspiel.nix").read_text()
    unit = re.search(r"^  systemd.services.farbspiel-nanoleaf-orientation-check = \{(.*?)^  \};", module, re.M | re.S)
    script = re.search(r"^    script = ''(.*?)^    '';", unit[1], re.M | re.S)[1]
    cases = (("passed", 0, "passed"), ("off", 0, "passed"), ("locked", 2, "refused"),
             ("ha", 2, "refused"), ("listed", 2, "refused"), ("unpaired", 2, "refused"),
             ("foreign", 3, "changed-by-someone-else"), ("restore-failed", 1, "failed"),
             ("default-unverified", 2, "refused"), ("candidate", 0, "passed"),
             ("candidate-absent", 0, "passed"))
    invalid = ("empty", "relative", "outside", "traversal", "missing", "symlink",
               "directory", "fifo", "mode", "unreadable", "hardlink", "root-mode", "root-symlink",
               "other-light", "light-order", "light-set", "canvas-field", "canvas-option",
               "bool-type", "unchanged-false", "unchanged-absent", "already-verified",
               "invalid-json", "duplicate-field", "deep-nesting")
    cases += tuple(("invalid-" + name, 1, None) for name in invalid)
    for scenario, code, verdict in cases:
        with tempfile.TemporaryDirectory(prefix="ops979-orientation-") as temporary:
            root = Path(temporary).resolve()
            root.chmod(0o700)
            state = root / "var/lib/private/farbspiel"
            runtime = root / "run/farbspiel-orientation-check"
            for directory in (state, runtime, state / "v3/pendant-recovery", state / "v3/hue-recovery"):
                directory.mkdir(mode=0o700, parents=True)
            # mkdir(parents=True) uses the process umask for intermediate paths.
            (state / "v3").chmod(0o700)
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
            # Future commissioning exists only in this temporary synthetic copy.
            if scenario == "ha":
                canvas["route"] = "ha"
            else:
                canvas["options"] = dict(verified_canvas=not (scenario.startswith(("candidate", "invalid-"))
                                                            or scenario == "default-unverified"),
                                         panels=list(range(11, 20)), orientation_confirmed=False)
                if scenario in ("candidate-absent", "invalid-unchanged-absent"):
                    canvas["options"].pop("verified_canvas")
                elif scenario == "invalid-already-verified":
                    canvas["options"]["verified_canvas"] = True
            canvas["listed_only"] = scenario == "listed"
            immutable = root / "immutable-config.json"
            immutable.write_text(json.dumps(config))
            immutable.chmod(0o600)
            preserved = []
            binding_before = None
            for name, content in (("pendant-recovery/recovery.json", b"{}"),
                                  ("settings.json", b'{"synthetic":"preserve favourites"}')):
                target = state / "v3" / name
                target.write_bytes(content)
                target.chmod(0o600)
                preserved.append((target, content, metadata(target)))
            if scenario != "unpaired":
                # Commissioned custody includes the runtime's real binding
                # ledger before a paired authority can exist underneath it.
                loaded = v3.load_config({v3.SWITCH: "1", v3.CONFIG: str(immutable),
                                         v3.STATE: str(state / "v3")})
                selected, = (row for row in loaded.lights if row.public.adapter.light == "wz-canvas")
                v3.AdapterFactory(SimpleNamespace(config=loaded)).directory(selected)
                binding_before = json.loads((state / "v3/lights/wz-canvas/binding.json").read_text())["binding"]
                parent = state / "v3/lights/wz-canvas/credentials"
                parent.mkdir(mode=0o700, parents=True)
                for directory in (parent.parent, parent.parent.parent):
                    directory.chmod(0o700)
                authority = parent / "authority"
                authority.write_bytes(b"synthetic-fixture-only")
                authority.chmod(0o600)
                preserved.append((authority, authority.read_bytes(), metadata(authority)))
            immutable.chmod(0o444)
            environment = dict(os.environ, STATE_DIRECTORY=str(alias), RUNTIME_DIRECTORY=str(runtime),
                               ORIENTATION_CHECK_SCENARIO=scenario)
            environment.pop("CREDENTIALS_DIRECTORY", None)
            environment.pop("FARBSPIEL_NANOLEAF_ORIENTATION_CONFIG", None)
            selected_config = immutable
            candidate_metadata = None
            candidate_root = runtime / "orientation-candidates"
            if scenario.startswith(("candidate", "invalid-")):
                candidate_root.mkdir(mode=0o700)
                selected_config = candidate_root / "candidate.json"
                proposed = deepcopy(config)
                proposed_canvas, = (row for row in proposed["lights"] if row["id"] == "wz-canvas")
                proposed_canvas["options"]["verified_canvas"] = True
                kind = scenario.removeprefix("invalid-")
                if kind == "other-light":
                    other = next(row for row in proposed["lights"] if row["id"] != "wz-canvas")
                    other["listed_only"] = not other.get("listed_only", False)
                elif kind == "light-order":
                    proposed["lights"].reverse()
                elif kind == "light-set":
                    proposed["lights"] = [proposed_canvas]
                elif kind == "canvas-field":
                    proposed_canvas["listed_only"] = True
                elif kind == "canvas-option":
                    proposed_canvas["options"]["panels"].reverse()
                elif kind == "bool-type":
                    proposed_canvas["options"]["orientation_confirmed"] = 0
                elif kind in ("unchanged-false", "unchanged-absent"):
                    proposed = deepcopy(config)
                # Different whitespace/object-key order must not affect acceptance.
                payload = json.dumps(proposed, sort_keys=True, indent=2)
                if kind == "invalid-json":
                    payload = "not JSON"
                elif kind == "duplicate-field":
                    payload = payload[:-1] + ', "lights": ' + json.dumps(proposed["lights"]) + "}"
                elif kind == "deep-nesting":
                    # Recursion depth must end in the fixed refusal, never a traceback.
                    payload = "[" * 1000000 + "]" * 1000000
                selected_config.write_text(payload)
                selected_config.chmod(0o600)
                candidate_metadata = metadata(selected_config)
                environment["FARBSPIEL_NANOLEAF_ORIENTATION_CONFIG"] = str(selected_config)
                if scenario.startswith("invalid-"):
                    # Preserve a stale output: invalid input must never fall back
                    # to it or invoke even the offline tool wrapper.
                    (runtime / "nanoleaf-orientation-check.json").write_bytes(b"stale-config")
                    bad = candidate_root / "bad"
                    value = str(selected_config)
                    if kind == "empty":
                        value = ""
                    elif kind == "relative":
                        value = "run/farbspiel-orientation-check/orientation-candidates/candidate.json"
                    elif kind == "outside":
                        value = str(immutable)
                    elif kind == "traversal":
                        value = str(candidate_root) + "/../candidate.json"
                    elif kind == "missing":
                        value = str(bad)
                    elif kind == "symlink":
                        bad.symlink_to(selected_config)
                        value = str(bad)
                    elif kind == "directory":
                        bad.mkdir(mode=0o600)
                        value = str(bad)
                    elif kind == "fifo":
                        os.mkfifo(bad, 0o600)
                        value = str(bad)
                    elif kind in ("mode", "unreadable"):
                        selected_config.chmod(0o644 if kind == "mode" else 0)
                        value = str(selected_config)
                    elif kind == "hardlink":
                        os.link(selected_config, bad)
                        value = str(bad)
                    elif kind == "root-mode":
                        candidate_root.chmod(0o755)
                        value = str(selected_config)
                    elif kind == "root-symlink":
                        moved = runtime / "moved-candidates"
                        candidate_root.rename(moved)
                        candidate_root.symlink_to(moved, target_is_directory=True)
                        value = str(selected_config)
                    environment["FARBSPIEL_NANOLEAF_ORIENTATION_CONFIG"] = value
            rendered = textwrap.dedent(script).replace("''${", "${")
            rendered = rendered.replace("/run/farbspiel-orientation-check/orientation-candidates", str(candidate_root))
            rendered = rendered.replace("${v3OneShotConfigs.farbspiel-nanoleaf-orientation-check}", shlex.quote(str(immutable)))
            rendered = rendered.replace("${pythonEnv}/bin/python3", shlex.quote(sys.executable))
            rendered = re.sub(r"\$\{pkgs.coreutils\}/bin/(install|readlink)",
                              lambda match: shlex.quote(shutil.which(match[1])), rendered)
            rendered = rendered.replace("${producer}/bin/lightycon-nanoleaf-orientation-check", shlex.join(
                [sys.executable, str(Path(__file__).resolve()), "--tool", str(source)]))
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
            if scenario.startswith("invalid-"):
                assert result.returncode == code and not result.stdout, (scenario, result)
                assert result.stderr == "orientation-candidate-refused\n", (scenario, result.stderr)
                assert not (root / "argv.json").exists(), "invalid candidate invoked tool"
                assert (runtime / "nanoleaf-orientation-check.json").read_bytes() == b"stale-config"
                for target, content, original_metadata in preserved:
                    assert target.read_bytes() == content and metadata(target) == original_metadata
                continue
            assert result.returncode == code and not result.stderr, (scenario, result.returncode, result.stdout, result.stderr)
            assert len(result.stdout.splitlines()) == 1 and json.loads(result.stdout)["verdict"] == verdict
            assert json.loads((root / "argv.json").read_text()) == [
                "--config", str(runtime / "nanoleaf-orientation-check.json"), "--light", "wz-canvas",
                "--state-directory", str(state / "v3"), "--hold", "20"]
            staged = runtime / "nanoleaf-orientation-check.json"
            assert {path.name for path in runtime.iterdir()} == ({staged.name, candidate_root.name}
                                                               if scenario.startswith("candidate") else {staged.name})
            assert staged.read_bytes() == selected_config.read_bytes()
            if scenario.startswith("candidate"):
                assert metadata(selected_config) == candidate_metadata
                assert json.loads(immutable.read_text()) == config and canvas["options"].get("verified_canvas", False) is False
            info = staged.lstat()
            assert stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
            assert info.st_uid == os.getuid() and info.st_nlink == 1 and info.st_ino != selected_config.stat().st_ino
            for target, content, original_metadata in preserved:
                assert target.read_bytes() == content and metadata(target) == original_metadata
            if binding_before is not None:
                assert json.loads((state / "v3/lights/wz-canvas/binding.json").read_text())["binding"] == binding_before
    print("T134: pinned orientation CLI through declared staging/argv: 20-second pattern/restoration (on/off), runtime-lock/HA/listed/unpaired refusals, foreign-change preservation and unconfirmed restore; fake-only Nanoleaf, no HA authority, safe JSON, state custody preserved")
    print("T134: default deployed config unchanged; exact verified_canvas-only candidates pass from false/absent using existing paired binding despite JSON formatting/key order; 24 invalid custody/content/no-op candidates refuse before tool invocation, without stale/default fallback or path disclosure")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--tool":
        sys.exit(tool(fixture_path(sys.argv[2]), sys.argv[3:]))
    if len(sys.argv) != 3:
        raise SystemExit("usage: farbspiel-nanoleaf-orientation-check.py SOURCE GENERATED_CONFIG")
    verify(*(fixture_path(value) for value in sys.argv[1:]))
