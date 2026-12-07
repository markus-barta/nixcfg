"""NixOS test-driver script: accumulate regressions so both defects are visible."""

import json
import shlex


results = {}


def check(name, operation):
    try:
        operation()
        results[name] = "PASS"
    except Exception as error:
        results[name] = "FAIL: " + str(error)
        print(name + ": " + results[name])


def require(condition, message):
    assert condition, message


def request(machine, host):
    output = machine.succeed(
        "curl --silent --show-error --max-time 5 --noproxy '*' "
        "-H " + shlex.quote("Host: " + host) + " -w '\\n%{http_code}' "
        "http://192.168.1.101:8766/api/status"
    )
    body, code = output.rsplit("\n", 1)
    return int(code), json.loads(body)


def local_status():
    # Keep migration checks independent of the current non-loopback 403 bug.
    output = hsb1like.succeed(
        "curl --fail --silent --show-error --max-time 5 --noproxy '*' "
        "http://127.0.0.1:8766/api/status"
    )
    return json.loads(output)


def check_unit():
    hsb1like.succeed("systemctl is-active --quiet farbspiel.service")
    require(hsb1like.succeed("systemctl show farbspiel.service -p NRestarts --value").strip() == "0",
            "automatic service restart")
    require("startup failed" not in journal().lower(), "startup failed in journal")


def journal():
    invocation = hsb1like.succeed(
        "systemctl show farbspiel.service -p InvocationID --value"
    ).strip()
    return hsb1like.succeed(
        "journalctl --no-pager -o cat _SYSTEMD_INVOCATION_ID=" + shlex.quote(invocation)
    )


def check_lan():
    code, body = request(client, "hsb1.lan:8766")
    require(code == 200, "allowed non-loopback client returned HTTP " + str(code))
    require(body["contract_version"] == 3, "wrong contract")


def check_host_refusal():
    code, _ = request(client, "disallowed.invalid:8766")
    require(code == 403, "disallowed Host returned HTTP " + str(code))


def check_seed(version):
    require("saved state invalid" not in journal().lower(), "seed rejected in journal")
    status = local_status()
    require(status["contract_version"] == 3, "wrong local contract")
    require(status["settings"]["brightness"] == 37, "seed replaced by defaults")
    require(len(status["favourites"]) == 6, "wrong favourite count")
    own = [entry for entry in status["programs"] if entry["group"] == "mine"]
    if version == "v1":
        require(len(own) == 0 and len(status["programs"]) == 31, "wrong v1 catalogue count")
        require(status["settings"]["round"] == 77, "v1 setting lost")
        require(status["settings"]["end"] == "default", "v1 warm end not canonicalized")
        require(status["last_end"]["look"] == "default", "v1 last_end not canonicalized")
    else:
        require(len(own) == 1 and len(status["programs"]) == 32, "wrong v2 scene count")
        require(own[0]["names"]["en"] == "VM scene", "synthetic scene lost")
        require(status["favourites"][0]["name"] == "VM amber", "synthetic favourite lost")
        require(status["library_revision"] == 7 and status["chosen"] == "6", "v2 library metadata lost")
        require(status["settings"]["program"] == own[0]["id"], "v2 selected scene lost")


def check_unpaired():
    status = local_status()
    require(len(status["lights"]) == 5, "wrong real adapter inventory")
    for light in status["lights"]:
        if light["id"] == "pendant":
            require(not light["playback"]["running"], "pendant playback running")
            continue  # Its real authenticated MQTT connection has its own guard.
        require(light["state"] == "listed-only",
                "adapter left its inert state: " + light["id"] + ": " + light["state"])
        require(not light["paired"] or light["state"] == "listed-only", "controllable adapter paired")
        require(not light["playback"]["running"], "adapter running")
    hsb1like.succeed("test ! -s /var/lib/ops890/endpoint-connections")


start_all()
client.wait_for_unit("multi-user.target")
client.wait_until_succeeds("ip -4 address show dev eth1 | grep -q 'inet 192.168.1.'")
hsb1like.wait_for_unit("mosquitto.service")
hsb1like.succeed("systemctl start ops890-endpoint-guard.service")
hsb1like.wait_for_file("/run/ops890-endpoint-guard-ready")
check("broker-rejects-anonymous-and-wrong-password", lambda: hsb1like.succeed(
    "python3 /etc/ops890/support.py broker-auth"
))

for version, sky_present in (("v1", False), ("v1", True), ("v2", False), ("v2", True)):
    case = version + ("/sky-present" if sky_present else "/sky-absent")
    hsb1like.succeed("systemctl stop farbspiel.service")
    if version == "v2" and not sky_present:
        hsb1like.succeed("python3 /etc/ops890/support.py seed-v2")
    hsb1like.succeed("python3 /etc/ops890/support.py " + ("sky-present" if sky_present else "sky-absent"))
    hsb1like.succeed("systemctl start farbspiel.service")
    mqtt = {}

    def observe_mqtt():
        mqtt.update(json.loads(hsb1like.succeed("python3 /etc/ops890/support.py observe-mqtt")))
        require(mqtt.get("status_observed") is True,
                "MQTT guard received no valid pendant status observation")

    check(case + "/mqtt-guard-observation", observe_mqtt)
    check(case + "/mqtt-connected", lambda: require(
        mqtt.get("api_connected") is True and mqtt.get("disconnected_after_connect") is False,
        "pendant MQTT did not become ready/connected within 60 s of unit start "
        "and stay connected after first connection "
        "(expected mqtt=connected, lights[pendant].playback.mqtt=connected, state=ready)"
    ))
    check(case + "/mqtt-broker-authenticated", lambda: require(
        mqtt.get("broker_authenticated") is True,
        "mosquitto logged no authenticated synthetic client in this invocation's 60 s window"
    ))
    check(case + "/mqtt-journal", lambda: require(
        mqtt.get("scheduler_refused") is False and mqtt.get("startup_failed") is False
        and mqtt.get("same_invocation") is True and mqtt.get("no_restarts") is True,
        "MQTT guard journal contains v3-scheduler-refused/startup failed, or the unit restarted"
    ))
    check(case + "/python-env", lambda: hsb1like.succeed("python3 /etc/ops890/support.py python-env"))
    # Port readiness does not mistake the expected 403 for a startup failure.
    check(case + "/1-startup", lambda: hsb1like.wait_for_open_port(8766, addr="127.0.0.1", timeout=60))
    check(case + "/1-unit", check_unit)
    check(case + "/2-lan-status", check_lan)
    check(case + "/3-disallowed-host", check_host_refusal)
    check(case + "/4-seed-import", lambda: check_seed(version))
    check(case + "/4-original-unchanged", lambda: hsb1like.succeed(
        "cmp /var/lib/private/farbspiel/settings.json /var/lib/ops890/original-" + version + ".json"
    ))
    check(case + "/5-custody", lambda: hsb1like.succeed("python3 /etc/ops890/support.py custody"))
    check(case + "/other-adapters-inert", check_unpaired)
    check(case + "/1-unit-after-checks", check_unit)

hsb1like.succeed("printf '%s\\n' " + shlex.quote(json.dumps(results, indent=2))
                + " > /var/lib/ops890/results.json")
hsb1like.copy_from_machine("/var/lib/ops890/results.json")
failed = [name for name, result in results.items() if result != "PASS"]
assert not failed, "OPS-890/OPS-958 VM regressions: " + ", ".join(failed)
