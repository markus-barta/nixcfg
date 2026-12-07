"""OPS-971: execute declared staging/argv with the pinned CLI and offline HA.

T134 supplies only its generated synthetic inventory. No network destination is
opened: the real HTTP transport talks to the pinned fake through socketpairs.
"""

from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import io
import json
import os
from pathlib import Path
import re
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
    """Accept fixtures only inside temporary storage or the immutable Nix store."""
    if not value:
        raise AssertionError("empty fixture path")
    candidate = os.path.realpath(value)
    for directory in ("/tmp", tempfile.gettempdir(), "/nix/store"):
        root = os.path.realpath(directory)
        if candidate.startswith(root + os.sep):
            return Path(candidate)
    raise AssertionError("fixture resolves outside temporary storage or the Nix store")


def tool(source, argv):
    # The parent owns this working directory. Arguments may only confirm its
    # fixed paths; neither argv nor environment selects a file to open.
    root = Path.cwd()
    config_path = root / "run/farbspiel-ha-route-check/ha-route-check.json"
    assert argv == ["--config", str(config_path), "--light", "wz-canvas",
                    "--state-directory", str(root / "var/lib/private/farbspiel/v3"), "--hold", "3"]
    sys.path[:0] = [str(source), str(source / "tests")]
    from service import ha_route_check as check
    from service.adapters import home_assistant as ha
    from fakes.ha_fake import FakeHA, FakeHAServer
    from test_v3_runtime import Clock

    (root / "argv.json").write_text(json.dumps(argv))
    config = json.loads(config_path.read_text())
    canvas, = (row for row in config["lights"] if row["id"] == "wz-canvas")
    assert canvas["route"] == "direct", "HA checker must project the retained HA route from the direct default"
    assert [route["route"] for route in canvas["routes"]] == ["direct", "ha"]
    route, = (route for route in canvas["routes"] if route["route"] == "ha")
    core = FakeHA(tuple(route["ha"]["entities"]))
    clock = Clock()
    core.clock = clock
    original = deepcopy(core._states)
    scenario = os.environ["HA_CHECK_SCENARIO"]
    changed = False

    def wait(seconds):
        nonlocal changed
        if scenario == "foreign" and not changed:
            core.state(0, brightness=123)
            changed = True
        clock.advance(seconds)

    def failed_restore(method, path, body):
        if method == "POST" and len(core.calls) == 2:
            core.state(0, brightness=123)

    if scenario == "restore-failed":
        core.after = failed_restore
    opened = []
    real_open = os.open

    def counted(path, *args, **kwargs):
        if os.fspath(path) == route["credential_file"]:
            opened.append(True)
        return real_open(path, *args, **kwargs)

    with FakeHAServer(core, socketpairs=True) as server:
        # Deliberately synthetic; matches the fixture credential staged by the unit.
        server._authority = "synthetic-ha-route-authority"
        execute = check.execute

        def offline(args, **kwargs):
            return execute(args, clock=clock, wait=wait, environ={},
                           transport_factory=lambda **kw: check.OnceTransport(
                               **kw, socket_factory=server.connect))

        output = io.StringIO()
        with patch.object(check, "execute", side_effect=offline), \
             patch.object(ha, "HABudget", return_value=ha.HABudget(clock=clock, wait=clock.advance)), \
             patch("socket.create_connection", side_effect=AssertionError("network forbidden")), \
             patch.object(os, "open", side_effect=counted), redirect_stdout(output):
            code = check.main(argv)
    text = output.getvalue()
    assert len(text.splitlines()) == 1
    result = json.loads(text)
    assert result["light"] == "wz-canvas" and result["route"] == "ha", result
    assert not any(value in text for value in (
        "synthetic-ha-route-authority", route["endpoint"]["address"],
        route["ha"]["user"], route["credential_file"], *route["ha"]["entities"]))
    assert core.violations == 0
    if scenario in ("locked", "direct-busy"):
        assert code == 2 and result["verdict"] == "refused"
        assert result["steps"][-1]["message"] == (
            "v3-runtime-must-be-off" if scenario == "locked" else "operation-failed")
        assert not core.calls and not core.reads and not opened
    else:
        assert opened == [True], "read the freshly staged authority exactly once"
        assert any(row[0] == "health" for row in core.reads)
        assert any(row[0] == "services" for row in core.reads)
        if scenario in ("passed", "direct-idle"):
            assert code == 0 and result["verdict"] == "passed"
            assert len(core.calls) == 2
            assert all(check.control(core._states[e]) == check.control(s) for e, s in original.items())
            assert result["steps"][-1]["step"] == "restore-readback"
        elif scenario == "foreign":
            assert code == 3 and result["verdict"] == "changed-by-someone-else"
            assert len(core.calls) == 1 and core._states[core._entities[0]]["attributes"]["brightness"] == 123
        else:
            assert scenario == "restore-failed" and code == 1 and result["verdict"] == "failed"
            assert result["steps"][-1]["message"] == "restore-not-confirmed"
            assert "restoration was not confirmed" in result["message"]
    print(text, end="")
    return code


def verify(source, generated):
    repo = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(source))
    from service import v3_runtime as v3

    def unchanged_metadata(path):
        info = path.stat()
        # Reading private state may update atime; content and custody stay fixed.
        return tuple(getattr(info, name) for name in (
            "st_dev", "st_ino", "st_mode", "st_uid", "st_gid", "st_size",
            "st_nlink", "st_mtime_ns", "st_ctime_ns"))

    module = (repo / "hosts/hsb1/farbspiel.nix").read_text()
    unit = re.search(r"^  systemd.services.farbspiel-ha-route-check = \{(.*?)^  \};", module, re.M | re.S)
    script = re.search(r"^    script = ''(.*?)^    '';", unit[1], re.M | re.S)[1]
    for scenario, code, verdict in (("passed", 0, "passed"), ("locked", 2, "refused"),
                                    ("direct-idle", 0, "passed"), ("direct-busy", 2, "refused"),
                                    ("foreign", 3, "changed-by-someone-else"), ("restore-failed", 1, "failed")):
        with tempfile.TemporaryDirectory(prefix="ops971-ha-") as temporary:
            root = Path(temporary).resolve()
            root.chmod(0o700)
            state = root / "var/lib/private/farbspiel"
            runtime = root / "run/farbspiel-ha-route-check"
            credentials = root / "run/credentials/farbspiel-ha-route-check.service"
            for directory in (state, runtime, credentials):
                directory.mkdir(mode=0o700, parents=True)
            (state / "v3").mkdir(mode=0o700)
            # Existing commissioned state survives the producer stop. The unit
            # stages runtime files only; it must not repair or seed this state.
            for name in ("pendant-recovery", "hue-recovery"):
                (state / "v3" / name).mkdir(mode=0o700)
            journal = state / "v3/pendant-recovery/recovery.json"
            journal.write_bytes(b"{}")
            journal.chmod(0o600)
            journal_metadata = unchanged_metadata(journal)
            settings = state / "v3/settings.json"
            settings.write_bytes(b'{"synthetic": "preserve favourites"}')
            settings.chmod(0o600)
            settings_metadata = unchanged_metadata(settings)
            alias = root / "var/lib/farbspiel"
            alias.symlink_to(state, target_is_directory=True)

            def paths(value):
                if isinstance(value, dict):
                    return {key: paths(item) for key, item in value.items()}
                if isinstance(value, list):
                    return [paths(item) for item in value]
                return str(root) + value if isinstance(value, str) and value.startswith("/") else value

            config = root / "immutable-config.json"
            config.write_text(json.dumps(paths(json.loads(generated.read_text()))))
            config.chmod(0o444)
            direct = None
            if scenario.startswith("direct-"):
                # Seed the commissioned ledger from a private runtime copy,
                # just as the unit stages its immutable config with install.
                # Keep the checker's runtime empty until its own script runs.
                setup_runtime = root / "setup-runtime"
                setup_runtime.mkdir(mode=0o700)
                setup_config = setup_runtime / "runtime.json"
                subprocess.run(["install", "-m", "0600", str(config), str(setup_config)], check=True)
                loaded = v3.load_config({v3.SWITCH: "1", v3.CONFIG: str(setup_config), v3.STATE: str(state / "v3")})
                selected, = (row for row in loaded.lights if row.public.adapter.light == "wz-canvas")
                resources = []
                factory = v3.AdapterFactory(SimpleNamespace(config=loaded, clock=v3.clock,
                    resources=resources, journal_context=None, foreign=lambda *a, **k: None))
                with patch("socket.create_connection", side_effect=AssertionError("network forbidden")):
                    adapter = factory.nanoleaf(selected)
                    try:
                        adapter._persist()
                    finally:
                        adapter.close()
                        for close in reversed(resources):
                            close()
                direct = state / "v3/lights/wz-canvas/routes/direct/recovery.json"
                value = json.loads(direct.read_text())
                assert factory._idle_recovery(selected, "direct", value)
                if scenario == "direct-busy":
                    # Preserve a non-idle quarantine record; do not clear it to
                    # make the HA check run. No direct adapter is dispatched.
                    value.update(ordinal=1, epoch_number=1,
                                 epoch=dict(number=1, through=1, kinds=["power"]))
                    direct.write_text(json.dumps(value))
                    assert not factory._idle_recovery(selected, "direct", value)
                direct_before = direct.read_bytes(), unchanged_metadata(direct)
            authority = credentials / "hsb1-lightycon-ha-token"
            authority.write_text("synthetic-ha-route-authority")
            authority.chmod(0o400)
            arguments = root / "argv.json"
            environment = dict(os.environ, STATE_DIRECTORY=str(alias), RUNTIME_DIRECTORY=str(runtime),
                               CREDENTIALS_DIRECTORY=str(credentials), HA_CHECK_SCENARIO=scenario)
            rendered = textwrap.dedent(script).replace("${v3OneShotConfigs.farbspiel-ha-route-check}", shlex.quote(str(config)))
            rendered = re.sub(r"\$\{pkgs.coreutils\}/bin/(install|readlink)",
                              lambda match: shlex.quote(shutil.which(match[1])), rendered)
            rendered = rendered.replace("${producer}/bin/lightycon-ha-route-check", shlex.join(
                [sys.executable, str(Path(__file__).resolve()), "--tool", str(source)]))
            lock = None
            try:
                if scenario == "locked":
                    lock = os.open(state / "v3/runtime.lock", os.O_CREAT | os.O_RDWR, 0o600)
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                # The runtime starts empty: no stale producer config or authority.
                assert not list(runtime.iterdir())
                result = subprocess.run(["bash", "-eu", "-c", rendered], env=environment,
                                        cwd=root, capture_output=True, text=True, timeout=30)
            finally:
                if lock is not None:
                    os.close(lock)
            assert result.returncode == code and not result.stderr, result.stderr
            assert len(result.stdout.splitlines()) == 1
            assert json.loads(result.stdout)["verdict"] == verdict
            assert json.loads(arguments.read_text()) == ["--config", str(runtime / "ha-route-check.json"),
                "--light", "wz-canvas", "--state-directory", str(state / "v3"), "--hold", "3"]
            assert {p.name for p in runtime.iterdir()} == {"ha-route-check.json", "ha-authority"}
            for target in runtime.iterdir():
                metadata = target.lstat()
                assert stat.S_ISREG(metadata.st_mode) and stat.S_IMODE(metadata.st_mode) == 0o600
                assert metadata.st_uid == os.getuid() and metadata.st_nlink == 1
            assert (runtime / "ha-authority").stat().st_ino != authority.stat().st_ino
            assert journal.read_bytes() == b"{}" and unchanged_metadata(journal) == journal_metadata
            assert settings.read_bytes() == b'{"synthetic": "preserve favourites"}'
            assert unchanged_metadata(settings) == settings_metadata
            if direct is not None:
                assert (direct.read_bytes(), unchanged_metadata(direct)) == direct_before
            if scenario not in ("locked", "direct-busy"):
                assert (state / "v3/lights/wz-canvas/routes/ha/recovery.json").is_file()
    print("T134: pinned Canvas CLI projects retained HA from direct default: passed/restored with absent/idle direct ledger, busy direct ledger and live lock refuse before HA I/O; direct ledger preserved; foreign-change preservation and unconfirmed restore; socketpair-only HA, one credential read, safe JSON")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--tool":
        sys.exit(tool(fixture_path(sys.argv[2]), sys.argv[3:]))
    if len(sys.argv) != 3:
        raise SystemExit("usage: farbspiel-ha-route-check.py SOURCE GENERATED_CONFIG")
    verify(*(fixture_path(value) for value in sys.argv[1:]))
