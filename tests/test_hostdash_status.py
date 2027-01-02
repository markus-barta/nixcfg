"""Runs the generated status script (modules/hostdash-status.nix) with stubs for host commands."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
LAB_VALUE = 'lab p@ss "q" $x #1'  # synthetic, stands in for MQTT_PASS
STUBS = {
    "docker": "",
    # `timeout 5 command`, as a process of its own whose arguments anybody can read.
    "timeout": 'printf "%s\\n" "$@" >>"$LAB/argv"; shift; exec "$@"',
    # Reads its options the way mosquitto does: letter, one space, the rest of the line.
    "mosquitto_sub": """printf "%s\\n" "$@" >>"$LAB/argv"
        printf "%s\\n" "${MQTT_PASS-}" >>"$LAB/argv"
        while [ $# -gt 0 ]; do case "$1" in -o) options=$(cat "$2") ;; esac; shift; done
        [ "$options" = "$(cat "$LAB/expected")" ] && echo '{"health":"OK"}'""",
    # Properties as systemctl 262 prints them, in its own order. starting.service and stopping.service
    # are past a good ExecStart, but ExecStartPost or ExecStopPost still runs.
    "systemctl": """unit=${@: -1}
        case $unit in
        daemon.service) state=active type=notify exit= ;;
        watch.timer) state=active ;;
        finished.service) state=inactive ;;
        failed.service) state=failed result=exit-code ;;
        never.service) state=inactive exit= ;;
        starting.service) state=activating ;;
        stopping.service) state=deactivating ;;
        esac
        case "$*" in
        "is-active $unit") echo "$state"; [ "$state" = active ] || exit 3 ;;
        "is-enabled $unit") echo enabled ;;
        "show --timestamp=unix -p ActiveState,ExecMainExitTimestamp,Result,Type $unit")
            printf "%s\\n" "Type=${type-oneshot}" "Result=${result-success}" \
                "ExecMainExitTimestamp=${exit-@1786200000}" "ActiveState=$state" ;;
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
        (self.lab / "env").write_text(f"MQTT_HOST=127.0.0.1\nMQTT_USER=lab\nMQTT_PASS='{LAB_VALUE}'\n")
        (self.lab / "expected").write_text(f"-h 127.0.0.1\n-u lab\n-P {LAB_VALUE}\n")
        (self.lab / "argv").touch()

    def generate(self):
        script = json.loads(subprocess.check_output(
            ["nix-instantiate", "--eval", "--strict", "--json", "--argstr", "envFile", str(self.lab / "env"), "--argstr", "lab", str(self.lab),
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
        self.assertNotIn(LAB_VALUE, arguments)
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
            "starting.service": {**unit("activating", type="oneshot"), "running": True},
            "stopping.service": unit("deactivating", type="oneshot"),
            "watch.timer": unit("active"),
        })
        self.assertEqual(status["jobs"], {  # none while a unit starts or stops
            "finished.service": {"ok": True, "last": 1786200000},
            "failed.service": {"ok": False, "last": 1786200000},
        })

    def test_only_a_planned_pause_without_incident_is_passed_on(self):
        word = {"state": "planned_off", "incident": None,
                "next_opening": "2027-01-04T08:00:00+01:00", "updated_at": "2027-01-02T14:15:00+00:00"}
        for name, more in {
            "off": {},
            "ready": {"state": "api_ready"},
            "incident": {"incident": "stop"},
            "halted": {"next_opening": None},
            "words": {"next_opening": "tomorrow", "updated_at": "now"},
        }.items():
            (self.lab / f"{name}.json").write_text(json.dumps({**word, **more}))
        (self.lab / "silent.json").write_text(json.dumps({k: v for k, v in word.items() if k != "incident"}))
        (self.lab / "broken.json").write_text("{")
        status = self.generate()
        self.assertEqual(status["planned"], {"off": {"until": 1799046000, "seen": 1798899300}})

    def test_without_word_of_a_pause_the_section_is_absent(self):
        self.assertNotIn("planned", self.generate())


if __name__ == "__main__":
    unittest.main()
