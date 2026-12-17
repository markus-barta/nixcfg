"""NixOS test-driver script: accumulate regressions so both defects are visible."""

import json
import shlex
import tempfile


results = {}
oneshot_results = {}


def copy_json_to_machine(data, destination):
    # Transfer evidence as a file: journal messages can exceed MAX_ARG_STRLEN.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".json") as source:
        json.dump(data, source, indent=2)
        source.flush()
        hsb1like.copy_from_host(source.name, destination)


def journal_message(row):
    message = row.get("MESSAGE")
    if isinstance(message, list):
        return bytes(message).decode("utf-8", errors="replace")
    return "" if message is None else str(message)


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


def check_idle():
    require(all(not light["playback"]["running"] for light in local_status()["lights"]),
            "one-shot quiet-slot precondition: a light is running")


def oneshot_diagnostics(unit):
    print(hsb1like.succeed(
        "systemctl show farbspiel.service " + shlex.quote(unit)
        + " -p User -p Group -p DynamicUser -p MainPID -p RuntimeDirectory"
        + " -p RuntimeDirectoryPreserve -p StateDirectory"
    ))
    print(hsb1like.succeed("python3 /etc/ops890/support.py oneshot-root-diagnostics"))
    print(hsb1like.succeed(
        "journalctl -b --no-pager -o cat -u farbspiel.service"
        " --grep='OPS971-DIAG|uid=' --lines=2"
    ))


def producer_runtime_snapshot():
    return json.loads(hsb1like.succeed("python3 /etc/ops890/support.py producer-runtime-snapshot"))


def device_io_snapshot():
    evidence = json.loads(hsb1like.succeed("cat /var/lib/ops890/ha-evidence.json"))
    return dict(ha_calls=len(evidence["calls"]), ha_requests=len(evidence["requests"]),
                ha_violations=evidence["violations"],
                endpoint_connections=hsb1like.succeed(
                    "cat /var/lib/ops890/endpoint-connections").splitlines())


def check_oneshot(name, producer_running=False, stream_phase=None):
    unit = name + ".service"
    runtime = shlex.quote("/run/" + declared[name]["runtimeDirectory"])
    runtime_absent = "test ! -e " + runtime + " && test ! -L " + runtime
    record_name = name + ("/producer-running" if producer_running else "")
    stream_check = name == "farbspiel-hue-stream-check"
    missing_phase = stream_check and stream_phase is None
    if stream_check:
        record_name += "/missing-phase" if missing_phase else "/identify"
    record = oneshot_results.setdefault(record_name, {})
    check_idle()
    if not producer_running:
        hsb1like.succeed("systemctl stop farbspiel.service")
    before = producer_runtime_snapshot()
    record["producer_runtime_before"] = before
    record["device_io_before"] = device_io_snapshot()
    restarts = hsb1like.succeed("systemctl show farbspiel.service -p NRestarts --value").strip()
    try:
        if producer_running:
            hsb1like.succeed("systemctl is-active --quiet farbspiel.service")
            require(before["present"], "running producer has no runtime directory")
        else:
            hsb1like.fail("systemctl is-active --quiet farbspiel.service")
        if stream_check:
            hsb1like.succeed(runtime_absent)
            if not missing_phase:
                require(stream_phase == "identify", "unexpected VM stream phase")
                hsb1like.succeed("python3 /etc/ops890/support.py hue-stream-identify")
                hsb1like.succeed("systemctl daemon-reload")
        oneshot_diagnostics(unit)
        cursor_output = hsb1like.succeed("journalctl -q -b -n 0 --show-cursor")
        cursors = [line.removeprefix("-- cursor: ") for line in cursor_output.splitlines()
                   if line.startswith("-- cursor: ")]
        require(len(cursors) == 1 and cursors[0], "missing one-shot journal cursor")
        cursor = cursors[0]
        code, output = hsb1like.execute("systemctl start " + shlex.quote(unit))
        record.update(systemctl_exit=code, systemctl_output=output)
        # ExecStopPost still observes the managed directory; test cleanup only
        # after systemd has completed that hook, including failed starts.
        hsb1like.wait_until_succeeds(runtime_absent, timeout=30)
        hsb1like.succeed("journalctl --sync")
        properties_code, properties = hsb1like.execute(
            "systemctl show " + shlex.quote(unit) + " -p Result -p ExecMainCode -p ExecMainStatus"
        )
        record["properties_exit"] = properties_code
        record["properties"] = dict(line.split("=", 1) for line in properties.splitlines() if "=" in line)
        raw = hsb1like.succeed("journalctl -b --no-pager --all -o json --after-cursor="
                               + shlex.quote(cursor) + " -u " + shlex.quote(unit))
        rows = [json.loads(line) for line in raw.splitlines() if line]
        process_messages = [journal_message(row) for row in rows if row.get("_TRANSPORT") == "stdout"]
        # Assertions and diagnostics use messages only, never journal metadata.
        record["journal"] = [dict(MESSAGE=journal_message(row)) for row in rows]
        messages = [row.get("MESSAGE", "") for row in record["journal"]]
        # Diagnostic lines carry a prefix: the actual CLI must still emit its
        # single JSON line. Do not hide a second CLI result or parse systemd text.
        cli_lines = [line for line in messages if line.startswith("{")]
        record["cli_lines"] = cli_lines
        print("OPS971-ONESHOT " + json.dumps(record))
        if code != 0:
            oneshot_diagnostics(unit)
        probes = [json.loads(line.removeprefix("OPS971-CONFIG ")) for line in messages
                  if line.startswith("OPS971-CONFIG ")]
        require(len(probes) == 1, unit + " missing exact-sandbox load_config diagnostic")
        record["configuration_probe"] = probes[0]
        custody = [json.loads(line.removeprefix("OPS971-RUNTIME ")) for line in messages
                   if line.startswith("OPS971-RUNTIME ")]
        require(len(custody) == 2 and {row["phase"] for row in custody} == {"before", "after"}
                and all(row["real_directory"] and row["mode"] == "0700"
                        and row["owned_by_dynamic_uid"] for row in custody),
                unit + " missing real, private DynamicUser runtime custody")
        record["runtime_custody"] = custody
        # ExecStopPost runs after the actual script and before systemd removes
        # its staging tree: observe the producer path during this invocation.
        require(all(row["producer_runtime_present"] == producer_running for row in custody),
                unit + " changed producer runtime presence during the one-shot")
        record["device_io_after"] = device_io_snapshot()
        # A successful inactive oneshot may already be garbage-collected when
        # systemctl show runs. ExecStopPost recorded this invocation's exit
        # before collection; the later properties are diagnostics only.
        status = record["configuration_probe"]
        require(status.get("exit_code") == "exited", unit + " did not exit normally")
        if missing_phase:
            require(code != 0 and status.get("exit_status") == "1"
                    and status.get("service_result") == "exit-code", "missing phase must refuse")
            require(not cli_lines and messages.count("hue-stream-check-refused") == 1,
                    "missing phase must emit only its fixed refusal, never a tool result")
            require([line for line in process_messages if not line.startswith(("OPS971-", "uid="))]
                    == ["hue-stream-check-refused"], "missing phase emitted unexpected process output")
            require(probes[0]["configuration"] == "not-staged", "missing phase staged a config")
            require(record["device_io_after"] == record["device_io_before"], "missing phase performed I/O")
            return
        require(len(cli_lines) == 1, unit + " did not emit exactly one JSON line")
        result = json.loads(cli_lines[0])
        record["result"] = result
        require(probes[0]["configuration"] == "validated",
                unit + " configuration refused: " + json.dumps(probes[0]))
        require(probes[0].get("canvas") == dict(
            route="direct", routes=["direct", "ha"], ha_entry_intact=True),
            unit + " staged Canvas must select direct and retain the complete ordered HA fallback")
        if stream_check:
            candidates = [json.loads(line.removeprefix("OPS1001-CANDIDATE ")) for line in messages
                          if line.startswith("OPS1001-CANDIDATE ")]
            require(candidates == [dict(phase=phase, owned_by_dynamic_uid=True,
                                       directory_mode="0700", file_mode="0600", links=1, staged_copy=after)
                                   for phase, after in (("before", False), ("after", True))],
                    "systemd must re-own the root-staged candidate before wrapper custody checks")
            record["candidate_custody"] = candidates
            expected = "v3-runtime-must-be-off" if producer_running else "not-paired"
            require(result.get("verdict") == "refused"
                    and result["steps"][-1].get("message") == expected,
                    "Hue stream must reach " + expected + " after candidate custody/config validation")
            require(any(step["step"] == "configuration" and step["outcome"] == "validated"
                        for step in result["steps"]), "Hue stream did not load staged config")
            if not producer_running:
                require(any(step["step"] == "runtime-lock" and step["outcome"] == "held"
                            for step in result["steps"]), "unpaired Hue stream did not hold runtime lock")
            require(set(result) == {"light", "steps", "timings", "evidence", "verdict"}
                    and result["light"] is None, "identify output shape changed")
            require(not any(value in cli_lines[0] for value in (
                "/run/", "/var/lib/", "127.0.0.1", "input.json", "00000000-")),
                    "Hue stream refusal leaked private fixture values")
        if producer_running:
            require(code != 0 and status.get("exit_status") == "2"
                    and status.get("service_result") == "exit-code",
                    unit + " must refuse the running producer with exit status 2")
            if name == "farbspiel-hue-binding-readout":
                require(result == {"error": "v3-runtime-must-be-off"},
                        "Hue must refuse the live producer lock: " + cli_lines[0])
            elif name == "farbspiel-nanoleaf-panel-readout":
                # Direct selection reaches the runtime lock before pairing.
                require(result == {"error": "v3-runtime-must-be-off"},
                        "panel readout must refuse the live producer lock: " + cli_lines[0])
            else:
                require(result.get("verdict") == "refused",
                        unit + " did not refuse the running producer: " + cli_lines[0])
            require(record["device_io_after"] == record["device_io_before"],
                    unit + " performed device I/O while the producer was running")
            return
        if name == "farbspiel-ha-route-check":
            require(code == 0 and status.get("exit_status") == "0"
                    and status.get("service_result") == "success",
                    unit + " failed: " + cli_lines[0])
            require(result["verdict"] == "passed", "HA check did not pass")
            steps = {step["step"]: step for step in result["steps"]}
            for step, outcome in (("configuration", "validated"), ("snapshot", "recorded"),
                                  ("apply", "accepted"), ("hold", "completed"),
                                  ("restore", "accepted"), ("restore-readback", "confirmed")):
                require(steps.get(step, {}).get("outcome") == outcome,
                        "HA check missing " + step + ": " + cli_lines[0])
            require(steps["hold"]["seconds"] >= 3, "HA hold was shortened")
            evidence = json.loads(hsb1like.succeed("cat /var/lib/ops890/ha-evidence.json"))
            record["ha_evidence"] = evidence
            require(evidence["violations"] == 0, "HA fake rejected an unexpected request")
            require(len(evidence["calls"]) == 2, "HA apply/restore calls missing or repeated")
            require(evidence["calls"][0] != evidence["calls"][1], "HA look did not change controls")
            require(evidence["current"] == evidence["baseline"], "HA baseline was not restored")
            requests = evidence["requests"]
            writes = [i for i, request in enumerate(requests) if request["method"] == "POST"]
            require(len(writes) == 2 and writes[0] > 0 and writes[1] > writes[0] + 1
                    and writes[1] < len(requests) - 1, "missing independent HA readbacks")
            require(requests[writes[1]]["monotonic"] - requests[writes[0]]["monotonic"] >= 3,
                    "fake observed no three-second hold")
        else:
            require(record["device_io_after"] == record["device_io_before"],
                    unit + " performed device I/O before its expected refusal")
            require(code != 0 and status.get("exit_status") == "2"
                    and status.get("service_result") == "exit-code",
                    unit + " must return its expected refusal")
            if name == "farbspiel-nanoleaf-orientation-check":
                # cfa75cb's Check.step records the adapter's not-paired error
                # at health, then raises its fixed adapter-refused result.
                require(result["verdict"] == "refused"
                        and result["steps"][-1].get("message") == "adapter-refused"
                        and any(step.get("step") == "health" and step.get("outcome") == "not-sent"
                                and step.get("error") == "not-paired" for step in result["steps"]),
                        "orientation must refuse missing pairing after config loading: " + cli_lines[0])
            elif name == "farbspiel-hue-binding-readout":
                require(result == {"error": "not-paired"}, "Hue must refuse missing pairing: " + cli_lines[0])
            elif name == "farbspiel-nanoleaf-panel-readout":
                require(result == {"error": "not-paired"},
                        "panel readout must refuse missing pairing: " + cli_lines[0])
            elif stream_check:
                pass  # Exact value-free not-paired evidence and custody checked above.
            else:
                raise AssertionError("unexpected one-shot: " + name)
    except Exception:
        oneshot_diagnostics(unit)
        raise
    finally:
        if stream_check:
            hsb1like.succeed("python3 /etc/ops890/support.py hue-stream-cleanup")
            hsb1like.succeed("systemctl daemon-reload")

        def untouched():
            after = producer_runtime_snapshot()
            record["producer_runtime_after"] = after
            require(after == before, unit + " changed the producer runtime directory")
            hsb1like.succeed(runtime_absent)
            if producer_running:
                hsb1like.succeed("systemctl is-active --quiet farbspiel.service")
                require(hsb1like.succeed("systemctl show farbspiel.service -p NRestarts --value").strip()
                        == restarts, unit + " restarted the producer")
            else:
                hsb1like.fail("systemctl is-active --quiet farbspiel.service")

        check(record_name + "/runtime-isolation", untouched)
        if not producer_running:
            # A red reproduction must still exercise the documented recovery.
            check(name + "/restart-baseline", restart_baseline)


def restart_baseline():
    hsb1like.succeed("systemctl start farbspiel.service")
    hsb1like.wait_for_open_port(8766, addr="127.0.0.1", timeout=60)
    check_unit()
    check_seed("v2")
    check_idle()
    check_unpaired()
    evidence = json.loads(hsb1like.succeed("cat /var/lib/ops890/ha-evidence.json"))
    require(evidence["current"] == evidence["baseline"], "HA baseline changed after producer restart")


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
        # OPS-1069: value-free status transitions for diagnosis, and the one accepted flicker.
        try:
            print("OPS1069-MQTT " + case + " " + json.dumps(mqtt.get("transitions")))
            if mqtt.get("accepted_flicker") is not None:
                print("OPS1069-FLICKER-ACCEPTED " + case + " " + json.dumps(mqtt["accepted_flicker"]))
        except Exception:
            pass  # diagnostics must never fail the observation
        require(mqtt.get("status_observed") is True,
                "MQTT guard received no valid pendant status observation")

    check(case + "/mqtt-guard-observation", observe_mqtt)
    check(case + "/mqtt-connected", lambda: require(
        mqtt.get("api_connected") is True and mqtt.get("disconnected_after_connect") is False,
        "pendant MQTT did not become ready/connected within 60 s of unit start "
        "and stay connected after first connection (one known flicker allowed, OPS-1069) "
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

# OPS-971: use systemctl and the real declared scripts only after every original
# v3 case. No replacement checker, alternate UID or relaxed sandbox can pass it.
hsb1like.succeed("systemctl stop farbspiel.service")
hsb1like.succeed("python3 /etc/ops890/support.py prepare-oneshots")
hsb1like.succeed("systemctl restart ops890-endpoint-guard.service")
hsb1like.succeed("systemctl start ops971-ha.service")
hsb1like.wait_for_file("/run/ops971-ha-ready")
check("oneshots/initial-baseline", restart_baseline)
declared = json.loads(hsb1like.succeed("cat /etc/ops890/oneshots.json"))
require({"farbspiel-ha-route-check", "farbspiel-nanoleaf-orientation-check",
         "farbspiel-nanoleaf-panel-readout", "farbspiel-hue-stream-check"} <= declared.keys(),
        "required production one-shot declaration missing")
for name in ("farbspiel-ha-route-check", "farbspiel-nanoleaf-orientation-check",
             "farbspiel-hue-binding-readout", "farbspiel-nanoleaf-panel-readout"):
    if name not in declared:
        print("OPS971: unit absent on this base: " + name)
        continue
    check("oneshots/" + name, lambda name=name: check_oneshot(name))
    check("oneshots/" + name + "/producer-running",
          lambda name=name: check_oneshot(name, producer_running=True))

# OPS-1001: unchanged production wrapper under real systemd, with root-staged
# candidates and only the unpaired synthetic bridge fixture. No offline-proof import.
for running, phase in ((False, None), (True, "identify"), (False, "identify")):
    check("oneshots/farbspiel-hue-stream-check/" + ("missing-phase" if phase is None else
          "live-lock" if running else "candidate-custody-unpaired"),
          lambda running=running, phase=phase: check_oneshot(
              "farbspiel-hue-stream-check", producer_running=running, stream_phase=phase))

# OPS-1007: stop the disposable producer, then let its actual preStart write an
# unbound fingerprint with the pin before staging the generated bound config.
# No pairing, fake imports in the guest, endpoint I/O or light commands.
def check_first_hue_binding():
    hsb1like.succeed("systemctl stop farbspiel.service")
    hsb1like.succeed("python3 /etc/ops890/support.py prepare-hue-bound")
    hsb1like.succeed("systemctl start farbspiel.service")
    hsb1like.wait_for_open_port(8766, addr="127.0.0.1", timeout=60)
    check_unit()
    hsb1like.succeed("python3 /etc/ops890/support.py check-hue-bound")
    hue = next(row for row in local_status()["lights"] if row["id"] == "wz-hue-area")
    require(hue["state"] == "offline" and hue["paired"] is False
            and hue["connection"]["blocked"] == "sync-unknown", "bound offline Hue status")
    require(hue["layout"]["status"] == "unavailable" and hue["layout"]["reason"] == "not-paired",
            "bound Hue adapter must expose an unavailable layout, not bridge-only unsupported")
    require(not hue["playback"]["running"], "bound Hue started playback")
    messages = journal().lower()
    require(not any(word in messages for word in ("bindingmismatch", "quarantin", "v3-private-state-refused")),
            "first Hue binding refused retained bridge-only state")
    hsb1like.succeed("systemctl stop farbspiel.service")


check("hue/first-binding-from-pin-bridge-only", check_first_hue_binding)

copy_json_to_machine(oneshot_results, "/var/lib/ops890/oneshots.json")
hsb1like.copy_from_machine("/var/lib/ops890/oneshots.json")
hsb1like.copy_from_machine("/var/lib/ops890/ha-evidence.json")
copy_json_to_machine(results, "/var/lib/ops890/results.json")
hsb1like.copy_from_machine("/var/lib/ops890/results.json")
failed = [name for name, result in results.items() if result != "PASS"]
assert not failed, "OPS-890/OPS-958/OPS-971 VM regressions: " + ", ".join(failed)
