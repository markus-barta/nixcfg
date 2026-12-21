"""Runs the generated status script (modules/hostdash-status.nix) with stubs for host commands."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = 'lab p@ss "q" $x #1'
STUBS = {
    "docker": "",
    # `timeout 5 command`, as a process of its own whose arguments anybody can read.
    "timeout": 'printf "%s\\n" "$@" >>"$LAB/argv"; shift; exec "$@"',
    # Reads its options the way mosquitto does: letter, one space, the rest of the line.
    "mosquitto_sub": """printf "%s\\n" "$@" >>"$LAB/argv"
        printf "%s\\n" "${MQTT_PASS-}" >>"$LAB/argv"
        while [ $# -gt 0 ]; do case "$1" in -o) options=$(cat "$2") ;; esac; shift; done
        [ "$options" = "$(cat "$LAB/expected")" ] && echo '{"health":"OK"}'""",
    # Property values as systemctl 262 prints them.
    "systemctl": """unit=${@: -1}; property=$1
        [ "$1" != show ] || { shift; while [ "$1" != -P ]; do style=$1; shift; done; property=$2; }
        case $property,$unit in
        is-active,daemon.service | is-active,watch.timer) echo active ;;
        is-active,failed.service) echo failed; exit 3 ;;
        is-active,*) echo inactive; exit 3 ;;
        is-enabled,*) echo enabled ;;
        Type,daemon.service) echo notify ;;
        Type,*.service) echo oneshot ;;
        Result,failed.service) echo exit-code ;;
        Result,*) echo success ;;
        ExecMainExitTimestamp,finished.service | ExecMainExitTimestamp,failed.service)
            [ "$style" = --timestamp=unix ] && echo @1786200000 || echo "Sat 2026-08-08 16:00:00 CEST" ;;
        ExecMainExitTimestamp,*) echo ;;
        *) echo "unexpected systemctl $*" >&2; exit 1 ;;
        esac""",
}


class StatusTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lab = Path(directory.name)
        (self.lab / "bin").mkdir()
        for name, body in STUBS.items():
            stub = self.lab / "bin" / name
            stub.write_text("#!/usr/bin/env bash\n" + body + "\n")
            stub.chmod(0o755)
        (self.lab / "env").write_text(f"MQTT_HOST=127.0.0.1\nMQTT_USER=lab\nMQTT_PASS='{PASSWORD}'\n")
        (self.lab / "expected").write_text(f"-h 127.0.0.1\n-u lab\n-P {PASSWORD}\n")
        (self.lab / "argv").touch()

    def generate(self):
        script = json.loads(subprocess.check_output(
            ["nix-instantiate", "--eval", "--strict", "--json", "--argstr", "envFile", str(self.lab / "env"),
             str(ROOT / "tests/hostdash-status-eval.nix")], text=True))
        script = script.replace("/var/lib/hostdash-status", str(self.lab / "out"))
        (self.lab / "out").mkdir()
        result = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", script], text=True, capture_output=True,
            env={**os.environ, "LAB": str(self.lab), "PATH": f"{self.lab}/bin:{os.environ['PATH']}"})
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertEqual([path.name for path in (self.lab / "out").iterdir()], ["status.json"])
        return json.loads((self.lab / "out/status.json").read_text())

    def test_mqtt_password_reaches_the_client_and_nothing_else(self):
        status = self.generate()
        arguments = (self.lab / "argv").read_text()
        self.assertIn("home/lab/babycam/health", arguments)
        self.assertNotIn(PASSWORD, arguments)
        self.assertEqual(status["extras"], {"babycam": {"health": "OK"}})

    def test_services_carry_their_type_and_oneshots_their_last_result(self):
        status = self.generate()

        def unit(active, **more):
            return {"running": active == "active", "active": active, "enabled": "enabled", **more}

        self.assertEqual(status["units"], {
            "daemon.service": unit("active", type="notify"),
            "finished.service": unit("inactive", type="oneshot"),
            "failed.service": unit("failed", type="oneshot"),
            "never.service": unit("inactive", type="oneshot"),
            "watch.timer": unit("active"),
        })
        self.assertEqual(status["jobs"], {
            "finished.service": {"ok": True, "last": 1786200000},
            "failed.service": {"ok": False, "last": 1786200000},
        })


if __name__ == "__main__":
    unittest.main()
