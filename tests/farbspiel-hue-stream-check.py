"""OPS-1001: declared one-shot wrapper and pinned CLI, temporary files only.

No bridge, credential import, runtime start, DNS, socket or OpenSSL session.
T134 runs wrapper refusals without a source; CI also supplies the pinned source
and the production generator's synthetic, per-unit configuration.
"""

from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import asdict
import fcntl
import io
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import stat
import subprocess
import sys
import tempfile
import textwrap
from unittest.mock import patch


PREFIX = "FARBSPIEL_HUE_STREAM_"
REPO = Path(__file__).resolve().parents[1]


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
    info = path.lstat()
    return info.st_ino, info.st_uid, info.st_mode, info.st_nlink, path.read_bytes()


def script():
    module = (REPO / "hosts/hsb1/farbspiel.nix").read_text()
    unit = re.search(r"^  systemd.services.farbspiel-hue-stream-check = \{(.*?)^  \};", module, re.M | re.S)
    return textwrap.dedent(re.search(r"^    script = ''(.*?)^    '';", unit[1], re.M | re.S)[1])


def tool(source, argv):
    root = Path.cwd()
    runtime = root / "run/farbspiel-hue-stream-check"
    state = root / "var/lib/private/farbspiel/v3"
    assert argv[:6] == ["--config", str(runtime / "hue-stream-check.json"), "--light", "wz-hue-area",
                        "--state-directory", str(state)]
    (root / "argv.json").write_text(json.dumps(argv))
    sys.path[:0] = [str(source), str(source / "tests")]
    from service import hue_stream_check as check, v3_runtime as v3

    loaded = v3.load_config({v3.SWITCH: "1", v3.CONFIG: argv[1], v3.STATE: str(state)})
    assert len(loaded.lights) == 5
    original = check.execute

    def offline(args, **kwargs):
        return original(args, environ={}, transport_factory=transport, library_loader=library)

    output = io.StringIO()
    with patch.object(check, "execute", side_effect=offline), \
         patch.object(v3.Runtime, "start", side_effect=AssertionError("runtime forbidden")), \
         patch("socket.socket", side_effect=AssertionError("network forbidden")), \
         patch("socket.create_connection", side_effect=AssertionError("network forbidden")), \
         patch("socket.getaddrinfo", side_effect=AssertionError("DNS forbidden")), \
         patch.object(sys, "argv", [str(source / "scripts/hue-stream-commissioning-check.py"), *argv]), \
         redirect_stdout(output):
        try:
            runpy.run_path(str(source / "scripts/hue-stream-commissioning-check.py"), run_name="__main__")
        except SystemExit as result:
            code = result.code
        else:
            raise AssertionError("CLI must exit")
    text = output.getvalue()
    assert len(text.splitlines()) == 1
    result = json.loads(text)
    assert set(result) == {"light", "steps", "timings", "evidence", "verdict"}
    assert result["verdict"] == "refused" and code == 2
    assert result["steps"][0]["step"] == "configuration" and result["steps"][0]["outcome"] == "validated"
    for private in (str(root), "candidate.json", "controllers/", "192.0.2."):
        assert private not in text, "private fixture data escaped"
    print(text, end="")
    return code


def transport(*args, **kwargs):
    raise AssertionError("transport forbidden before pairing")


def library(*args, **kwargs):
    raise AssertionError("OpenSSL forbidden before pairing")


def verify(source=None, generated=None):
    real = source is not None
    if real:
        sys.path[:0] = [str(source), str(source / "tests")]
        from fakes.hue_bridge_fake import HueBridgeFake
        from service import v3_runtime as v3
        binding = asdict(HueBridgeFake().binding)
    invalid = {
        "missing-phase": {}, "empty-phase": {"PHASE": ""}, "all": {"PHASE": "all"},
        "invalid-phase": {"PHASE": "private-value\nsecret-path"},
        "no-confirmation": {"PHASE": "foreign-active"},
        "bad-confirmation": {"PHASE": "foreign-active", "SYNC_ON": "true"},
        "zero-confirmation": {"PHASE": "foreign-active", "SYNC_ON": "0"},
        "empty-confirmation": {"PHASE": "foreign-active", "SYNC_ON": ""},
        "stale-confirmation": {"PHASE": "own-release", "SYNC_ON": "1"},
        "empty-stale-confirmation": {"PHASE": "own-release", "SYNC_ON": ""},
        "stale-candidate": {"PHASE": "own-release", "CANDIDATE": "private-path"},
        "stale-seconds": {"PHASE": "own-release", "SECONDS": "4"},
        "foreign-candidate": {"PHASE": "foreign-active", "SYNC_ON": "1", "CANDIDATE": "private-path"},
        "missing-candidate": {"PHASE": "identify", "SECONDS": "4"},
        "missing-seconds": {"PHASE": "identify", "CANDIDATE": "private-path"},
    }
    for value in ("", "0", "11", "-1", "1.5", "nan", "inf", "01", " 4", "4\n"):
        invalid["seconds-" + repr(value)] = {"PHASE": "identify", "CANDIDATE": "private-path", "SECONDS": value}
    custody = ("empty", "relative", "outside", "traversal", "normalized", "missing", "symlink",
               "directory", "fifo", "mode", "unreadable", "hardlink", "root-mode", "root-symlink")
    cases = [(name, fields, True) for name, fields in invalid.items()]
    cases += [("custody-" + name, {"PHASE": "identify", "SECONDS": "4"}, True) for name in custody]
    cases += [("own-release", {"PHASE": "own-release"}, False),
              ("foreign-active", {"PHASE": "foreign-active", "SYNC_ON": "1"}, False)]
    cases += [("identify-" + seconds, {"PHASE": "identify", "SECONDS": seconds}, False)
              for seconds in ("1", "4", "10")]
    if real:
        cases += [("locked", {"PHASE": "own-release"}, False),
                  ("identify-locked", {"PHASE": "identify", "SECONDS": "1"}, False),
                  ("bridge-only", {"PHASE": "own-release"}, False)]

    for name, fields, refused in cases:
        with tempfile.TemporaryDirectory(prefix="ops1001-hue-stream-") as temporary:
            root = Path(temporary).resolve()
            state = root / "var/lib/private/farbspiel"
            runtime = root / "run/farbspiel-hue-stream-check"
            candidates = runtime / "candidates"
            for path in (state / "v3/pendant-recovery", state / "v3/hue-recovery", candidates):
                path.mkdir(mode=0o700, parents=True)
            (state / "v3").chmod(0o700)
            runtime.chmod(0o700)
            alias = root / "var/lib/farbspiel"
            alias.symlink_to(state, target_is_directory=True)

            def paths(value):
                if isinstance(value, dict):
                    return {key: paths(item) for key, item in value.items()}
                if isinstance(value, list):
                    return [paths(item) for item in value]
                return str(root) + value if isinstance(value, str) and value.startswith("/") else value

            config = paths(json.loads(generated.read_text())) if real else {"synthetic": "config"}
            if real:
                hue, = (row for row in config["lights"] if row["id"] == "wz-hue-area")
                assert hue["route"] == "direct" and "binding" not in hue["options"]
                if name != "bridge-only" and not fields.get("PHASE") == "identify":
                    hue["options"]["binding"] = deepcopy(binding)
                # The stopped Runtime has initialized controller directories,
                # but no button pairing has created authority in this fixture.
                controllers = state / "v3/controllers"
                controllers.mkdir(mode=0o700)
                owner = v3._controller_owner("hue", v3.Endpoint.parse(hue["endpoint"]))
                (controllers / owner).mkdir(mode=0o700)
            immutable = root / "immutable.json"
            immutable.write_text(json.dumps(config))
            immutable.chmod(0o444)
            original_config = metadata(immutable)
            preserved = state / "v3/settings.json"
            preserved.write_text('{"synthetic":"preserved"}')
            preserved.chmod(0o600)
            original_state = metadata(preserved)
            recovery = state / "v3/pendant-recovery/recovery.json"
            recovery.write_bytes(b"{}")
            recovery.chmod(0o600)
            original_recovery = metadata(recovery)
            producer_runtime = root / "run/farbspiel-v3"
            producer_runtime.mkdir(mode=0o700)
            sentinel = producer_runtime / "sentinel"
            sentinel.write_bytes(b"producer runtime unchanged")
            sentinel.chmod(0o600)
            original_sentinel = metadata(sentinel)
            candidate = candidates / "input.json"
            candidate.write_text(json.dumps({"bindings": [binding]}) if real else '{"synthetic":"candidate"}')
            candidate.chmod(0o600)
            original_candidate = metadata(candidate)
            fields = dict(fields)
            if fields.get("PHASE") == "identify" and "CANDIDATE" not in fields and name != "missing-candidate":
                fields["CANDIDATE"] = str(candidate)
            if name.startswith("custody-"):
                kind = name.removeprefix("custody-")
                bad = candidates / "bad"
                if kind in ("empty", "relative", "outside", "traversal", "normalized", "missing"):
                    fields["CANDIDATE"] = {"empty": "", "relative": "candidates/input.json", "outside": str(immutable),
                        "traversal": str(candidates) + "/../candidate.json", "normalized": str(candidates) + "/./input.json",
                        "missing": str(bad)}[kind]
                elif kind == "symlink":
                    bad.symlink_to(candidate)
                    fields["CANDIDATE"] = str(bad)
                elif kind == "directory":
                    bad.mkdir(mode=0o600)
                    fields["CANDIDATE"] = str(bad)
                elif kind == "fifo":
                    os.mkfifo(bad, 0o600)
                    fields["CANDIDATE"] = str(bad)
                elif kind in ("mode", "unreadable"):
                    candidate.chmod(0o644 if kind == "mode" else 0)
                elif kind == "hardlink":
                    os.link(candidate, bad)
                elif kind == "root-mode":
                    candidates.chmod(0o755)
                elif kind == "root-symlink":
                    candidates.rename(runtime / "moved")
                    candidates.symlink_to(runtime / "moved", target_is_directory=True)
            staged_config = runtime / "hue-stream-check.json"
            staged_candidate = runtime / "candidate.json"
            if refused:
                staged_config.write_bytes(b"stale config must not be used")
                staged_candidate.write_bytes(b"stale candidate must not be used")
            probe = root / "probe"
            probe.write_text('#!' + sys.executable + '\nimport json,sys\nfrom pathlib import Path\n'
                             'Path("argv.json").write_text(json.dumps(sys.argv[1:]))\n')
            probe.chmod(0o700)
            command = script().replace("${pythonEnv}/bin/python3", shlex.quote(sys.executable))
            command = command.replace("/run/farbspiel-hue-stream-check/candidates", str(candidates))
            command = command.replace("${v3OneShotConfigs.farbspiel-hue-stream-check}", str(immutable))
            if real:
                # execv needs one executable path; a tiny launcher preserves argv.
                probe.write_text('#!' + sys.executable + '\nimport os,sys\nos.execv(' + repr(sys.executable)
                                 + ', [' + repr(sys.executable) + ', ' + repr(str(Path(__file__).resolve()))
                                 + ', "--tool", ' + repr(str(source)) + ', *sys.argv[1:]])\n')
            command = command.replace("${producer}/bin/lightycon-hue-stream-check", str(probe))
            environment = {key: value for key, value in os.environ.items() if not key.startswith(PREFIX)}
            environment.update(STATE_DIRECTORY=str(alias), RUNTIME_DIRECTORY=str(runtime), PYTHONDONTWRITEBYTECODE="1")
            environment.pop("CREDENTIALS_DIRECTORY", None)
            environment.update({PREFIX + key: value for key, value in fields.items()})
            lock = None
            try:
                if name in ("locked", "identify-locked"):
                    lock = os.open(state / "v3/runtime.lock", os.O_CREAT | os.O_RDWR, 0o600)
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = subprocess.run(["bash", "-eu", "-c", command], cwd=root, env=environment,
                                        capture_output=True, text=True, timeout=15)
            finally:
                if lock is not None:
                    os.close(lock)
            assert metadata(immutable) == original_config and metadata(preserved) == original_state
            assert metadata(recovery) == original_recovery
            assert metadata(sentinel) == original_sentinel
            assert not list((state / "v3").rglob("authority")), "checker must never pair or import authority"
            if refused:
                assert result.returncode == 1 and not result.stdout, name
                assert result.stderr == "hue-stream-check-refused\n", (name, result.stderr)
                assert not (root / "argv.json").exists(), "invalid input invoked tool"
                assert staged_config.read_bytes() == b"stale config must not be used"
                assert staged_candidate.read_bytes() == b"stale candidate must not be used"
                continue
            assert not result.stderr, (name, result.stderr)
            expected = ["--config", str(staged_config), "--light", "wz-hue-area",
                        "--state-directory", str(state / "v3"), "--phase", fields["PHASE"]]
            if name == "foreign-active":
                expected += ["--operator-confirmed-sync-on"]
            if fields["PHASE"] == "identify":
                expected += ["--candidate", str(staged_candidate), "--seconds", fields["SECONDS"]]
                assert staged_candidate.read_bytes() == candidate.read_bytes()
                assert metadata(candidate) == original_candidate
                assert staged_candidate.stat().st_ino != candidate.stat().st_ino
                info = staged_candidate.lstat()
                assert stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
                assert info.st_nlink == 1 and info.st_uid == os.getuid()
            assert json.loads((root / "argv.json").read_text()) == expected
            assert staged_config.read_bytes() == immutable.read_bytes()
            info = staged_config.lstat()
            assert stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
            assert info.st_uid == os.getuid() and info.st_nlink == 1 and info.st_ino != immutable.stat().st_ino
            if real:
                assert result.returncode == 2 and len(result.stdout.splitlines()) == 1
                output = json.loads(result.stdout)
                message = "v3-runtime-must-be-off" if name in ("locked", "identify-locked") else "not-bound" if name == "bridge-only" else "not-paired"
                assert output["steps"][-1]["message"] == message, (name, output)
                if message == "not-paired":
                    assert any(step["step"] == "runtime-lock" and step["outcome"] == "held" for step in output["steps"])
            else:
                assert result.returncode == 0 and not result.stdout
    print("T134: Hue stream wrapper: no default phase, closed phase/confirmation/seconds allowlists, 14 candidate custody refusals, exact argv, fresh private copies and unchanged state/producer runtime")
    if real:
        print("T134: pinned Hue stream CLI validates staged config; lock, bridge-only and unpaired refusals are value-free, with no network, codec, pairing or runtime start")


if __name__ == "__main__":
    if sys.argv[1:] == ["--wrapper"]:
        verify()
    elif len(sys.argv) > 2 and sys.argv[1] == "--tool":
        sys.exit(tool(fixture_path(sys.argv[2]), sys.argv[3:]))
    elif len(sys.argv) == 3:
        verify(*(fixture_path(value) for value in sys.argv[1:]))
    else:
        raise SystemExit("usage: farbspiel-hue-stream-check.py --wrapper | SOURCE GENERATED_CONFIG")
