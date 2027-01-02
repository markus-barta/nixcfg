# Runbook: hsb1 (Home Automation Server)

> OPS-846: the agenix files and their rules (`secrets.nix`, `secrets-pq.nix`) live in the private repo `markus-barta/nixcfg-secrets`, at its root. Run `agenix` commands from that checkout (`just edit-secret NAME.age` does), commit and push there, then `just secrets-pin` in nixcfg.

**Host**: hsb1 (192.168.1.101)  
**Role**: Home automation hub running Node-RED, Zigbee2MQTT, MQTT broker  
**Criticality**: MEDIUM - Home automation services

---

## Quick Connect

```bash
ssh mba@192.168.1.101
# or
ssh mba@hsb1.lan
```

---

## Farbspiel (OPS-805)

OPS-890 packages producer, page, scene source and bundle checker from the public
lightycon pin in `hosts/hsb1/farbspiel.nix`. The producer keeps `library.py`
beside its entry point. OPS-958 enables contract v3 with the single
`v3Enabled = true;` binding, which sets `FARBSPIEL_V3_ENABLED=1` when activated.
Preparing the configuration does not activate it on hsb1.
The unit preserves its hardening, LAN/tailnet request boundary, two MQTT topics
and credential path. The unit sets no explicit broker host: the producer uses
the credential file's loopback host on port 1883. V2 refuses the host's LAN
address that v1.1 also accepted; Docker DNATs it to a bridge destination blocked
by the unit's egress allow-list. Credentials are never read during packaging
or evaluation.

### V3 enabled in configuration (OPS-890 / OPS-958)

On 2026-12-06 at 21:52, hsb1 generation 480 crash-looped with
`startup failed; check service configuration` after enabling v3 and was rolled
back. The journal path used `/var/lib/farbspiel`, which DynamicUser makes a
symlink to `/var/lib/private/farbspiel`; the pinned parser requires canonical
paths. The earlier construction proof replaced that layout with plain temporary
directories and missed the failure. The corrected config uses the private
canonical prefix, asserts the unit's directory settings, and proves both
successful construction and refusal of the old spelling with a symlinked state
fixture. OPS-958 sets `v3Enabled = true;` in the configuration; host
activation still requires the existing rollout gates and an operator switch.

The v3 Python modules and HA recovery-profile data are packaged at the same pin.
`FARBSPIEL_V3_CONFIG_FILE` names `/run/farbspiel-v3/runtime.json`; its immutable
store source is generated at build time from the house rows and non-secret
`lightycon-v3-devices.json` in the private `nixcfg-secrets` input. MAC references
are mandatory even for listed-only rows in the pinned parser; no MAC, bridge
ID or serial is authored here. The private file also supplies the Canvas HA
entity list and Canvas/Sky direct endpoints. OPS-969 additionally requires Hue's
`direct_endpoint` with an IPv4 `address` and integer `port:443`, with no other
endpoint keys. Missing bindings refuse the build;
the coordinator must provision and pin that file before Linux CI or activation.
No example device or documentation endpoint is substituted for an unknown.
OPS-965 also requires the pendant entry to contain only `ieee`, with exactly the topic leaf keys
`ensis-up` and `ensis-down`. Both values must be distinct lowercase canonical
IEEE addresses (`0x` plus 16 hex digits). The generated pendant DeviceRefs follow
`pendant_topics` order, upper then lower; they replace the former topic-derived
Z2M refs. Physical outputs, topics and credential paths stay the same.

The five rows are `ensis-pendant`, `wz-hue-area`, `wz-canvas`, `vr-sky` and
`ez-wz-wled-column`; children's devices are omitted. The pinned registry reserves
runtime ID `pendant`, so `ensis-pendant` is its display name. It uses today's two
unit MQTT topics, direct, listed-only false, house-enabled true. WLED remains
listed-only and house-disabled, with no options or authority paths. OPS-969
makes Hue direct, listed-only false and house-disabled, with no credential file
or binding. Its options contain only `bridge_mac`, `bridge_id` and
`recovery_directory`. The generator requires a lowercase colon-separated MAC
from the private file and derives the 16 lowercase hex bridge ID by inserting
`fffe` after the first six MAC hex digits. It keeps the bridge MAC as the sole
DeviceRef and preserves physical output `wz-hue-area`. The endpoint omits `tls`.
OPS-968 prepares Canvas direct for pairing day, retaining routes `[direct, ha]`,
dedicated HA user `lightycon`, profile `nanoleaf` and reviewed only when the
pinned profile is reviewed. HA uses
`http://127.0.0.1:8123`, TLS false; it runs with host networking, so this loopback
endpoint does not traverse Docker DNAT. Canvas remains house-disabled pending
physical commissioning; direct panel geometry and pairing remain uncommissioned.
Direct has no `credential_file`: the service owns its token at
`v3/lights/wz-canvas/credentials/authority` under the canonical state directory.
While direct, HA is no live fallback. A stored `mode=home-assistant` overrides
the new default and projects `ha-unbound` until the explicit connection write
in commissioning step 1. HA and Apple Home through HA retain their own authority;
verify HA availability after pairing as required in step 2. HA/Apple Home writes
during lightycon playback still count as foreign writes.
Pendant has no endpoint override: the adapter uses loopback MQTT on port 1883.
Its `credential_file` is `/run/farbspiel-v3/mqtt`; its private persistent journal
is `/var/lib/private/farbspiel/v3/pendant-recovery/recovery.json`. No recovery profile is
declared.
Sky has only a direct route and remains house-disabled, with absolute
`credential_file` `/run/farbspiel-v3/sky-key`; its non-loopback endpoint requires
port 4343. OPS-967 prepares optional credential wiring; the agenix declaration
and Sky LoadCredential appear only when the pinned private input contains
`hsb1-lightycon-lametric-sky-key.age`. Until then the unit and its behavior stay
unchanged; pairing-day sealing remains separate work.
The bridge-only row is pairable without enrolling outputs. The config derivation loads
the generated inventory and constructs/closes the real pinned Runtime with
synthetic MQTT/recovery files and no Canvas/Sky authority. Canvas constructs a
`NanoleafAdapter` and projects `mode=direct`, `state=unpaired`,
`connection.blocked=not-paired`, `capabilities.pairing=power-button`; Sky remains
direct with `needs-secret`. The proof rewrites only
the root prefix of every absolute config path into a temporary host layout:
`var/lib/farbspiel` is a symlink to `var/lib/private/farbspiel` (`0700`), while
`run/farbspiel-v3` is a real directory (`0700`). The old journal spelling must
fail even though it reaches the same valid file. The proof forbids Runtime.start,
DNS and network connections, and fails the build if construction fails. Hue must
report `state:unpaired`, `paired:false`, `connection.blocked:not-paired` and
`capabilities.pairing:link-button`, with output capabilities false; WLED remains
listed-only. It does
not certify pairing or physical device behavior.

### Canvas HA fallback quiet slot (OPS-971)

After the reviewed configuration is activated, use only the declared manual
`farbspiel-ha-route-check.service`; it has no boot target, timer, restart policy
or `Conflicts=`. Do not use the upstream README's transient-unit examples on
hsb1. Announce a quiet slot: stopping Farbspiel pauses **all** light control,
including the pendant. Canvas and every other light must be idle. Exclude
concurrent operator/service starts until the checker exits; `After=` orders
jobs but does not stop or interlock the producer. The shared runtime lock
refuses a running producer. Keep this procedure's stop-first order; staging now
uses the one-shot's own directory and never touches the producer's runtime files.

The unit mirrors the Hue readout's `DynamicUser=yes`, `User=farbspiel`, managed
state directory, sandbox and network restrictions. Its own real 0700 runtime
directory is `/run/farbspiel-ha-route-check`, with preservation off and removal on
stop/refusal. It never creates, alters or removes `/run/farbspiel-v3`.
It independently stages the immutable one-shot config as `ha-route-check.json` (0600)
and the identifier-only `LoadCredential=hsb1-lightycon-ha-token` as
`/run/farbspiel-ha-route-check/ha-authority` (0600). Missing authority fails staging even if
an older copy exists. It stages no MQTT/Sky authority and never relies on the
stopped producer's runtime files. It resolves `$STATE_DIRECTORY` to the canonical
private state path and runs exactly `--light wz-canvas --hold 3` with that
config and v3 state. It does not initialize or replace recovery journals.
The immutable variant derives from the producer's exact rows: every string
starting with `/run/farbspiel-v3/` uses `/run/farbspiel-ha-route-check/` instead. A
build-time structural check proves that no other value or structure changes
and rejects any remaining `/run/farbspiel-v3` reference;
private rows are generated at build time without IFD. Canonical persistent state
paths remain under `/var/lib/private/farbspiel/v3`. The same Nix function
generates a separate immutable variant for each check: HA uses
`/run/farbspiel-ha-route-check`, orientation uses `/run/farbspiel-orientation-check`,
and Hue uses `/run/farbspiel-hue-readout`. Each unit removes only its own staging
tree on stop, including when another check holds the shared runtime lock.
The start and stop timeouts are each 480 seconds: HA's bounded reads/retries and
restoration can exceed the readout's 30-second start budget.

At the pinned lightycon, the checker uses only the reviewed Canvas HA
binding. The immutable variant keeps Canvas's direct default: the checker
selects the retained `ha` route and projects a `home-assistant` row internally,
without changing the producer config or its saved selection. Direct selection
alone does not refuse the check. Baseline and recovery compare Canvas's
state, mode, pairing and connection truth in whichever mode it already uses;
only the connection's observation timestamp (`checked_at`) is excluded.
It still refuses a running producer; a busy,
unreadable or incompatible direct recovery ledger also refuses before HA I/O
(`verdict:refused`, exit 2, fixed `operation-failed` result for a binding mismatch).
An idle/absent direct ledger permits the normal HA snapshot/look/restore check;
this is an intentional HA write during the announced quiet slot, not live
fallback. Retain the same stop-first order and review/restoration gates.
It reads the token once, performs HA health/service discovery
(`GET /api/`, `/api/services`), reads only the bound entities
(`GET /api/states/<bound-entity>`), and sends explicit entity-list light
`turn_on`/`turn_off` calls for the temporary look and eligible restoration.
The adapter may also use its authenticated HA websocket for fenced recovery
observations; it never sends broad light/area targets or runs a scene/script.
It takes the shared runtime lock, snapshots the lamp in memory, confirms the
temporary power/brightness change, holds for three seconds, compares fresh
controls, restores eligible unchanged entities and confirms the result. Three
seconds is the hold, not the total visible interval. A lamp initially off is
turned off again; hidden off-state settings cannot be compared. HA readback
does not prove physical visibility: observe the Canvas during the quiet slot.

1. Run this from the workstation. It saves a private 0600 baseline under `/run`,
   compares the pendant's status refs with the deployed private config **in
   process**, verifies the ready pendant and idle lights, records Canvas's current
   state/mode/connection/paired row, stops Farbspiel, starts the check once,
   and reads only this unit's value-free journal. It deliberately leaves the
   producer stopped for result review. Retain the printed baseline path for
   the next step; no private config, token, entities or device refs are printed.

```bash
ssh mba@hsb1.lan 'sudo bash -s' <<'EOF2'
set -euo pipefail
umask 077
systemctl is-active --quiet farbspiel.service
baseline=$(mktemp /run/farbspiel-ha-baseline.XXXXXX)
python3 - "$baseline" <<'PY'
import datetime
import json
from pathlib import Path
import re
import sys
import urllib.request

try:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open("http://127.0.0.1:8766/api/status", timeout=2) as response:
        assert response.status == 200
        status = json.loads(response.read(1_048_577))
    rows = {row["id"]: row for row in status["lights"]}
    config = json.loads(Path("/run/farbspiel-v3/runtime.json").read_text())
    pendant, = (row for row in config["lights"] if row["id"] == "pendant")
    refs = pendant["devices"]
    assert len(refs) == 2 and len({ref["ieee"] for ref in refs}) == 2
    assert all(set(ref) == {"ieee"} and re.fullmatch(r"0x[0-9a-f]{16}", ref["ieee"]) for ref in refs)
    assert status["contract_version"] == 3 and status["mqtt"] == "connected"
    assert rows["pendant"]["state"] == "ready" and rows["pendant"]["devices"] == refs
    canvas = {key: rows["wz-canvas"][key] for key in ("state", "mode", "paired")}
    canvas["connection"] = {key: value for key, value in rows["wz-canvas"]["connection"].items()
                            if key != "checked_at"}
    hue = {key: rows["wz-hue-area"][key] for key in ("state", "paired")}
    assert all(row["playback"]["running"] is False for row in rows.values())
    favourites = {lid: row["playback"]["favourites"] for lid, row in rows.items()}
    assert all(isinstance(value, list) for value in favourites.values())
    Path(sys.argv[1]).write_text(json.dumps(dict(
        since=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        refs=refs, favourites=favourites, hue=hue, canvas=canvas)))
except Exception:
    raise SystemExit("Baseline refused; leave Farbspiel running") from None
print("baseline-ready-idle-ieee-match")
PY
printf 'baseline=%s\n' "$baseline"
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
systemctl stop farbspiel.service
case "$(systemctl is-active farbspiel.service)" in
  inactive|failed) ;;
  *) printf 'Producer still active; do not start the check\n' >&2; exit 1 ;;
esac
check_status=0
systemctl start farbspiel-ha-route-check.service || check_status=$?
journalctl --no-pager -b -u farbspiel-ha-route-check.service --since "$since" -o cat
printf 'check-start-status=%s; review restore evidence before restarting Farbspiel\n' "$check_status"
EOF2
```

2. Record the single JSON result's verdict, `restore`/`restore-readback` outcomes
   and timings privately. Stdout has only the public light ID, kind, route,
   fixed diagnostic words and timing/step data. There is no separate report or
   binding-candidate file. Binding/recovery records remain private under
   `/var/lib/private/farbspiel/v3/lights/wz-canvas/`; never dump or reset them.
   Exit codes are `0` passed/restored, `1` failed, `2` refused, `3` another actor's
   change, and `129`/`130`/`143` a handled signal with restoration. Systemctl's
   start status is not the tool's exit code; the journal verdict is decisive.
   A pre-write signal is refused (`2`). `failed-restored` still exits `1`.
3. If refused before a write, Canvas was not changed by this check. If
   `changed-by-someone-else`, it preserves that actor's change rather than
   forcing the snapshot. If restoration is unconfirmed, Canvas **may still
   show the look**: inspect it and the value-free result before restarting.
   Preserve recovery/quarantine evidence; do not rerun the probe, retry writes,
   delete/reset journals or force a restore over someone else's change.
   `failed-restored`/`interrupted-restored` confirms restoration but is not a
   passing fallback test. Resolve the cause through the owning ticket.
   The check's own stop/refusal removes `/run/farbspiel-ha-route-check`,
   including its staged config and HA token copy.
4. After reviewing the result (including failures), restore the originally
   running producer with the next block. Substitute the retained baseline path
   **on hsb1**. The guard polls for up to 60 seconds and prints booleans only:
   contract 3, MQTT connected, pendant ready with matching IEEE refs, Canvas's
   state/mode/connection/paired truth unchanged from baseline (any active route,
   excluding only `connection.checked_at`),
   Hue's state and paired flag unchanged, every favourites list
   exactly unchanged, and no `v3-scheduler-error` since the baseline. A failed guard is not a
   successful recovery; preserve evidence and escalate through the owning
   ticket. Retain the private baseline until review; `/run` is lost on reboot.

```bash
ssh mba@hsb1.lan 'sudo bash -s -- /run/farbspiel-ha-baseline.REPLACE' <<'EOF2'
set -euo pipefail
systemctl start farbspiel.service
systemctl is-active --quiet farbspiel.service
python3 - "$1" <<'PY'
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

try:
    baseline = json.loads(Path(sys.argv[1]).read_text())
except Exception:
    raise SystemExit("Private baseline unavailable; recovery is unverified") from None
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
deadline = time.monotonic() + 60
while time.monotonic() < deadline:
    checks = {name: False for name in (
        "contract3", "mqtt", "pendant_ready_ieee_match", "canvas_unchanged",
        "hue_unchanged", "favourites_unchanged", "journal_clean")}
    try:
        with opener.open("http://127.0.0.1:8766/api/status", timeout=2) as response:
            assert response.status == 200
            status = json.loads(response.read(1_048_577))
        rows = {row["id"]: row for row in status["lights"]}
        canvas = {key: rows["wz-canvas"][key] for key in ("state", "mode", "paired")}
        canvas["connection"] = {key: value for key, value in rows["wz-canvas"]["connection"].items()
                                if key != "checked_at"}
        checks.update(
            contract3=status["contract_version"] == 3,
            mqtt=status["mqtt"] == "connected",
            pendant_ready_ieee_match=rows["pendant"]["state"] == "ready"
            and rows["pendant"]["devices"] == baseline["refs"],
            canvas_unchanged=canvas == baseline["canvas"],
            hue_unchanged={key: rows["wz-hue-area"][key] for key in ("state", "paired")}
            == baseline["hue"],
            favourites_unchanged={lid: row["playback"]["favourites"] for lid, row in rows.items()}
            == baseline["favourites"])
        logs = subprocess.run(["journalctl", "--no-pager", "-b", "-u", "farbspiel.service",
                               "--since", baseline["since"], "-o", "cat"],
                              capture_output=True, text=True, timeout=2)
        checks["journal_clean"] = logs.returncode == 0 and "v3-scheduler-error" not in logs.stdout
    except Exception:
        pass
    if all(checks.values()):
        print(json.dumps(checks, sort_keys=True))
        break
    time.sleep(2)
else:
    print(json.dumps(checks, sort_keys=True))
    raise SystemExit(1)
PY
EOF2
```

<a id="canvas-pairing-step-4b-direct-orientation-check-ops-979"></a>

### Canvas commissioning: direct route, pairing, panels and orientation (OPS-968/OPS-979)

Use this six-step sequence in an announced quiet slot. It ran on 2026-12-07 at
pin `cfa75cb` (OPS-968, steps 1-6 complete); the current pin `b710587` keeps
OPS-980 first-panels acceptance and the packaged panel-readout one-shot below.
The generator selects direct, retains the complete HA route and forwards the
private panel list plus the public `verified_canvas` constant. Preparing this sequence does not authorize
activation, pairing or the private workflow. Markus's physical actions are the
power button in step 2 and the single wall-direction answer in step 5; agents
handle checks and reviewed PRs.

Activation restarts `farbspiel.service`: the added operator files and wrapper
change the producer store path used by `ExecStart`. Expect a brief pause in
light control, including the pendant. Retain the producer-pin review, backup
and rollback gates, including
[rollback across OPS-981](#rollback-across-ops-981-lightycon-cfa75cb).
The cutover guard below requires the other four rows to stay unchanged: start
from a reviewed main generation already using `cfa75cb` and its Hue direct
configuration. Combining those older main changes with this cutover would
violate that baseline and is not covered by this procedure.

Before **each stop**, require every `lights[].playback.running` to be exactly
false, save a private baseline, stop `farbspiel.service`, and verify it is
inactive. Exclude concurrent operator, timer and socket starts throughout the
one-shot. `After=` orders units, and the v3 runtime lock refuses concurrent
control; neither prevents a later producer start. After reviewing the result
and restoration, restart Farbspiel and check the baseline before continuing.
No uncertain write may be retried or quarantine cleared to rerun a check.

1. **Deploy the direct route (#1527 / OPS-968).** After the normal Linux
   build/review gates, use the guarded cutover below. Preserve house/routing
   selection; leave spatial playback and both commissioning flags off. Both
   direct tools refuse `not-direct` on HA before device I/O.

   Require the reviewed merge generation and a known-good HA rollback generation
   using the **same `cfa75cb` producer pin** and other-row configuration, the
   existing Linux build/review gates and the private inventory path **on hsb1**.
   Record both immutable generation paths
   before starting. No local NixOS evaluation/build or workstation credential read
   is part of this procedure. Run the entire block from workstation **bash/zsh**;
   hsb1's fish login shell only invokes `sudo bash -s`.

   At `cfa75cb`, `AdapterFactory._binding` fingerprints kind, typed device refs,
   sorted physical outputs, the **ordered** routes (route, endpoint, entities,
   profile, user), applicable segments/panels/topics and specified recovery/bridge
   options. Selected default mode and credential paths are excluded. Keeping
   `[direct, ha]` and every route binding unchanged preserves the version-2 binding
   fingerprint. The offline proof compares the real function's fingerprints for
   the former HA selection and new direct selection. Do not remove, reorder or
   reset binding files, recovery ledgers, settings or credentials for this switch.

   This proof compares HA and direct selection at the same pin; it does not
   prove compatibility across OPS-981. Never use the reverse block alone to
   roll back across that boundary; the separate binding-backup procedure applies.

   The block refuses unless every light is idle, contract 3/MQTT and pendant
   readiness match the private inventory, and preserves hashes of every row's
   devices/favourites plus the other rows' mode/state/house selection. Canvas's
   preflight mode/state/blocked reason is reported as booleans. It stops Farbspiel
   and restarts unchanged on failure before any generation switch is attempted.
   With the service stopped, it runs LIGHTY's value-free HA-ledger check and
   enforces its verdict. Missing ledger means IDLE; malformed/unreadable content
   fails closed. On NOT-IDLE, restart unchanged and wait 10 minutes or stop;
   never reset the ledger.

   Only on IDLE does it set the system profile to the recorded reviewed generation
   and run `switch-to-configuration switch`. Once that is attempted, failures
   require explicit recovery using the recorded paths; the trap cannot choose a
   generation. It then sends exactly one connection POST, without retries:
   `{"contract_version":3,"light":"wz-canvas","mode":"direct","fallback":false}`
   to `/api/lights/connection`, with `Content-Type: application/json`,
   `X-Farbspiel: 1` and a fresh `X-Farbspiel-Op: <random16lowerhex>.1`. This durably
   replaces a saved HA selection that would otherwise leave Nanoleaf `ha-unbound`.
   Inspect an uncertain POST using GET status; never blindly repeat a write.

   The 60-second guard requires Canvas direct/unpaired/not-paired/power-button,
   fallback false, all baseline hashes unchanged, contract 3, connected MQTT and
   ready pendant with unchanged IEEE refs. Journal diagnostics fail except the
   known `v3-scheduler-refused light=vr-sky surface=<surface> error=needs-secret`.
   At `cfa75cb`, Nanoleaf consumes unpaired refresh results without returning them
   from `tick()`, so neither Canvas nor pendant may log scheduler refusals. Other
   Sky errors, malformed refusal lines and any `v3-scheduler-error` fail too.
   Failure stops before physical pairing.

   Substitute the two paths at the top. Forward uses `target_mode=direct`; the
   restricted reverse direction is described after step 6.

   ```bash
   ssh mba@hsb1.lan 'sudo bash -s' <<'EOF2'
   {
     set -euo pipefail
     target_mode=direct
     target_generation=/nix/store/REPLACE-reviewed-merge-generation
     inventory=/path/to/private/lightycon-v3-devices.json
     case "$target_mode" in direct | home-assistant) ;; *) exit 1 ;; esac
     test -x "$target_generation/bin/switch-to-configuration"
     test -r "$inventory"
     previous_generation=$(readlink -f /nix/var/nix/profiles/system)
     test -x "$previous_generation/bin/switch-to-configuration"
     printf 'Previous system-profile generation for rollback: %s\n' "$previous_generation"
     baseline=$(python3 -B - "$inventory" <<'PY'
   import hashlib
   import json
   from pathlib import Path
   import re
   import sys
   import urllib.request

   try:
       opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
       with opener.open("http://127.0.0.1:8766/api/status", timeout=2) as response:
           assert response.status == 200
           status = json.loads(response.read(1_048_577))
       assert status["contract_version"] == 3 and status["mqtt"] == "connected"
       rows = {row["id"]: row for row in status["lights"]}
       assert set(rows) == {"pendant", "wz-canvas", "wz-hue-area", "vr-sky", "ez-wz-wled-column"}
       canvas = rows["wz-canvas"]
       observed = {}
       for field, value, words in (
               ("mode", canvas["mode"], ("home-assistant", "direct")),
               ("state", canvas["state"], ("ready", "unpaired", "unsupported")),
               ("blocked", canvas["connection"]["blocked"], (None, "not-paired", "ha-unbound"))):
           observed[field] = {"none" if word is None else word: value == word for word in words}
           observed[field]["other"] = value not in words
       print(json.dumps({"canvas_preflight": observed}, sort_keys=True), file=sys.stderr)
       assert all(row["playback"]["running"] is False for row in rows.values())
       entry = json.loads(Path(sys.argv[1]).read_text())["pendant"]
       assert set(entry) == {"ieee"} and set(entry["ieee"]) == {"ensis-up", "ensis-down"}
       expected = [{"ieee": entry["ieee"][leaf]} for leaf in ("ensis-up", "ensis-down")]
       assert all(re.fullmatch(r"0x[0-9a-f]{16}", ref["ieee"]) for ref in expected)
       assert expected[0] != expected[1]
       assert rows["pendant"]["devices"] == expected and rows["pendant"]["state"] == "ready"
       def digest(value):
           return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
       result = {}
       for lid, row in rows.items():
           assert isinstance(row["playback"]["favourites"], list)
           result[lid] = dict(devices=digest(row["devices"]), favourites=digest(row["playback"]["favourites"]))
           if lid != "wz-canvas":
               result[lid]["selection"] = digest([row["mode"], row["state"], row["house_enabled"]])
   except Exception:
       raise SystemExit("Canvas preflight refused; service unchanged") from None
   print(json.dumps(result, sort_keys=True))
   PY
     )
     switched=0
     restart_unswitched() {
       result=$?
       trap - EXIT
       if [ "$switched" -eq 0 ]; then
         if ! systemctl start farbspiel.service </dev/null; then
           printf 'Unchanged Farbspiel restart failed; operator recovery required.\n' >&2
           result=1
         fi
       else
         printf 'Switch attempted; inspect generation/status and use recorded recovery path.\n' >&2
       fi
       exit "$result"
     }
     trap restart_unswitched EXIT
     systemctl stop farbspiel.service </dev/null
     case "$(systemctl is-active farbspiel.service)" in
       inactive|failed) ;;
       *) printf 'Producer still active; do not switch\n' >&2; exit 1 ;;
     esac
     if [ "$target_mode" = direct ]; then
       idle=$(python3 -B - 2>/dev/null <<'PY'
   import json, time
   p="/var/lib/private/farbspiel/v3/lights/wz-canvas/routes/ha/recovery.json"
   try: d=json.load(open(p))
   except FileNotFoundError: print("verdict IDLE (no ledger)"); raise SystemExit
   c=d.get("cleared"); b=d.get("backoff") or {}
   ok={"dict":isinstance(d,dict),"no_pending":d.get("pending")=={},"not_quarantined":d.get("quarantined") is False,
       "backoff_inactive":b.get("active") is False,
       "diagnostic_over": c is None or (isinstance(c,dict) and c.get("diagnostic_until_wall",1e18) <= time.time())}
   print(ok); print("verdict", "IDLE" if all(ok.values()) else "NOT-IDLE: wait 10 min or stop; do not switch")
   PY
       ) || { printf 'HA ledger check failed; do not switch.\n' >&2; exit 1; }
     else
       idle=$(python3 -B - 2>/dev/null <<'PY'
   import json
   p="/var/lib/private/farbspiel/v3/lights/wz-canvas/routes/direct/recovery.json"
   try: d=json.load(open(p))
   except FileNotFoundError: print("verdict IDLE (no ledger)"); raise SystemExit
   if d is None: print("verdict IDLE (null record)"); raise SystemExit
   keys={"version", "binding", "ordinal", "epoch_number", "process", "closed_through",
         "suspicions", "last_suspicion", "events", "clearance", "epoch", "work", "monitor"}
   ok={"dict":isinstance(d,dict), "version2":d.get("version")==2, "keys":set(d)==keys,
       "no_epoch":d.get("epoch") is None, "no_work":d.get("work")==[], "no_monitor":d.get("monitor") is None}
   print(ok); print("verdict", "IDLE" if all(ok.values()) else "NOT-IDLE: stop; do not switch")
   PY
       ) || { printf 'Direct ledger check failed; do not switch.\n' >&2; exit 1; }
     fi
     printf '%s\n' "$idle"
     if ! grep -Fxq -e 'verdict IDLE' -e 'verdict IDLE (no ledger)' -e 'verdict IDLE (null record)' <<<"$idle"; then
       exit 1
     fi
     since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
     printf 'Guard start UTC: %s\n' "$since"
     switched=1
     nix-env --profile /nix/var/nix/profiles/system --set "$target_generation" </dev/null
     "$target_generation/bin/switch-to-configuration" switch </dev/null
     systemctl start farbspiel.service </dev/null
     python3 -B - "$baseline" "$inventory" "$since" "$target_mode" <<'PY'
   import hashlib
   import json
   from pathlib import Path
   import re
   import secrets
   import subprocess
   import sys
   import time
   import urllib.request

   def digest(value):
       return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

   try:
       baseline, mode = json.loads(sys.argv[1]), sys.argv[4]
       entry = json.loads(Path(sys.argv[2]).read_text())["pendant"]["ieee"]
       expected = [{"ieee": entry[leaf]} for leaf in ("ensis-up", "ensis-down")]
       opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
       url = "http://127.0.0.1:8766"
       # Read-only startup polling; the connection POST below is never retried.
       deadline = time.monotonic() + 60
       while True:
           try:
               with opener.open(url + "/api/status", timeout=max(.001, min(2, deadline - time.monotonic()))) as response:
                   assert response.status == 200 and json.loads(response.read(1_048_577))["contract_version"] == 3
               break
           except Exception:
               if time.monotonic() >= deadline:
                   raise
               time.sleep(.5)
       body = json.dumps(dict(contract_version=3, light="wz-canvas", mode=mode, fallback=False)).encode()
       request = urllib.request.Request(url + "/api/lights/connection", data=body, method="POST",
           headers={"Content-Type": "application/json", "X-Farbspiel": "1", "X-Farbspiel-Op": secrets.token_hex(8) + ".1"})
       with opener.open(request, timeout=3) as response:
           assert response.status == 200
       print("Canvas connection write: accepted")
       deadline = time.monotonic() + 60
       checks = {}
       while time.monotonic() < deadline:
           checks = {name: False for name in ("contract3", "mqtt", "pendant_ready", "pendant_devices",
               "devices_unchanged", "favourites_unchanged", "others_unchanged", "canvas_mode", "canvas_truth", "journal_clean")}
           try:
               with opener.open(url + "/api/status", timeout=max(.001, min(2, deadline - time.monotonic()))) as response:
                   assert response.status == 200
                   status = json.loads(response.read(1_048_577))
               rows = {row["id"]: row for row in status["lights"]}
               assert rows.keys() == baseline.keys()
               canvas, pendant = rows["wz-canvas"], rows["pendant"]
               checks.update(contract3=status["contract_version"] == 3, mqtt=status["mqtt"] == "connected",
                   pendant_ready=pendant["state"] == "ready", pendant_devices=pendant["devices"] == expected,
                   devices_unchanged=all(digest(row["devices"]) == baseline[lid]["devices"] for lid, row in rows.items()),
                   favourites_unchanged=all(isinstance(row["playback"]["favourites"], list)
                       and digest(row["playback"]["favourites"]) == baseline[lid]["favourites"] for lid, row in rows.items()),
                   others_unchanged=all(digest([row["mode"], row["state"], row["house_enabled"]]) == baseline[lid]["selection"]
                       for lid, row in rows.items() if lid != "wz-canvas"),
                   canvas_mode=canvas["mode"] == mode and canvas["connection"]["fallback"] is False
                       and canvas["playback"]["running"] is False)
               checks["canvas_truth"] = (canvas["state"] == "unpaired" and not canvas["paired"]
                   and canvas["connection"]["blocked"] == "not-paired"
                   and canvas["capabilities"]["pairing"] == "power-button") if mode == "direct" else (
                       canvas["state"] == "ready" and canvas["connection"]["active"] == "home-assistant"
                       and canvas["connection"]["blocked"] is None)
               logs = subprocess.run(["journalctl", "--no-pager", "-b", "-u", "farbspiel.service",
                   "--since", sys.argv[3], "-o", "cat"], capture_output=True, text=True,
                   timeout=max(.001, min(2, deadline - time.monotonic())))
               checks["journal_clean"] = logs.returncode == 0 and not any(word in logs.stdout.lower()
                   for word in ("saved state invalid", "pendant.not-paired", "startup failed", "v3-scheduler-error")) and all(
                       re.fullmatch(r"v3-scheduler-refused light=vr-sky surface=[a-z][a-z-]* error=needs-secret", line.strip())
                       for line in logs.stdout.splitlines() if "v3-scheduler-refused" in line.lower())
               if all(checks.values()):
                   break
           except Exception:
               checks["journal_clean"] = False
           time.sleep(max(0, min(.5, deadline - time.monotonic())))
       matched = bool(checks) and all(checks.values())
   except Exception:
       checks, matched = {"connection_write_or_guard": False}, False
   print(json.dumps(checks, sort_keys=True))
   print("Canvas cutover: " + ("match" if matched else "mismatch; stop and inspect before recovery"))
   raise SystemExit(0 if matched else 1)
   PY
     trap - EXIT
   }
   EOF2
   ```

2. **Pair, with Markus pressing the power button.** The agent uses Pair and
   coordinates that physical action. Require `paired:true` and the active
   direct connection before continuing. Pairing is separate from panel readout
   and neither action confirms spatial orientation.
   Only after the step 1 guard passes, perform the physical **power-button hold** and
   start pairing through the normal v3 UI according to lightycon's pinned
   [contract v3 §8 pairing procedure](https://github.com/markus-barta/lightycon/blob/b7105871327b39a6a489e91a19b59dfb33b720e5/docs/contract-v3.md#8-pairing-credential-custody-and-closed-ha-calls).
   That source specifies a Nanoleaf power-button-window job, two-second polling
   and a 30-second deadline from the first 202; it does not specify a physical
   button-hold duration. Do not invent one. Pending retries do not extend the
   window. The service validates and durably stores the token itself; no token is
   entered, displayed, copied or uploaded. Pairing does not start playback or
   commission geometry, orientation, temporary-display behavior or house output.

   A few minutes after pairing, make this read-only HA Canvas state check on hsb1:
   HA marks an entity unavailable only after its next failed poll. It uses the
   existing host-local HA token at the credstore path described below and selects
   only Canvas's `ha_entities` from the private inventory. It makes GET requests
   only and reports a boolean, never the token, entity IDs or state values.
   Require all selected entities to remain available (`on` or `off`); a failure
   stops commissioning for investigation and does not trigger a device write.

   ```bash
   ssh mba@hsb1.lan 'sudo python3 -B - /path/to/private/lightycon-v3-devices.json' <<'PY'
   import json
   from pathlib import Path
   import re
   import sys
   import urllib.request

   class NoRedirect(urllib.request.HTTPRedirectHandler):
       def redirect_request(self, *args, **kwargs):
           return None

   try:
       entities = json.loads(Path(sys.argv[1]).read_text())["wz-canvas"]["ha_entities"]
       assert isinstance(entities, list) and entities
       assert all(isinstance(entity, str) and re.fullmatch(r"light\.[a-z0-9_]+", entity) for entity in entities)
       token = Path("/run/credstore/hsb1-lightycon-ha-token").read_text().strip()
       assert token
       opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
       for entity in entities:
           request = urllib.request.Request("http://127.0.0.1:8123/api/states/" + entity,
               method="GET", headers={"Authorization": "Bearer " + token})
           with opener.open(request, timeout=3) as response:
               assert response.status == 200
               state = json.loads(response.read(1_048_577))
           assert state["entity_id"] == entity and state["state"] in ("on", "off")
       matched = True
   except Exception:
       matched = False
   print(json.dumps({"ha_canvas_entities_available": matched}))
   raise SystemExit(0 if matched else 1)
   PY
   ```

3. **Panel readout with Farbspiel stopped.** Save a private baseline and require
   every light idle immediately before stopping `farbspiel.service`; verify
   it is inactive, then manually start
   `farbspiel-nanoleaf-panel-readout.service`. After it finishes, including a
   refusal, start Farbspiel and verify the baseline before continuing. The unit
   never stops or starts the producer itself. It mirrors the orientation unit's
   `DynamicUser=yes`, `User=farbspiel`, inherited sandbox/network/state, 480-second
   start/stop timeouts and its own real `RuntimeDirectory=farbspiel-panel-readout`
   (0700, default preservation off), with no boot target,
   timer, restart policy, credential delivery or `Conflicts=`.

   It stages its immutable deployed config variant as a fresh service-owned 0600
   `/run/farbspiel-panel-readout/nanoleaf-panel-readout.json`. The variant is
   generated by the same function as the other one-shots: only `/run/farbspiel-v3/`
   prefixes become `/run/farbspiel-panel-readout/`, with a build-time structural
   equivalence check and rejection of any remaining producer-runtime reference.
   It then runs exactly:

   ```text
   <farbspielProducer>/bin/lightycon-nanoleaf-panel-readout \
     --config /run/farbspiel-panel-readout/nanoleaf-panel-readout.json --light wz-canvas \
     --state-directory /var/lib/private/farbspiel/v3 \
     --output /var/lib/private/farbspiel/v3/canvas-review/wz-canvas-panels.json
   ```

   The unit creates `v3/canvas-review` once as the service user with
   `mkdir -m 0700`; it preserves an existing directory and the tool validates
   its custody. The tool uses the stored direct authority, takes the producer's
   stopped-runtime lock, and sends only health/layout GETs (`/state` and
   `/panelLayout`). It never pairs, displays a pattern or changes verification.
   The new 0600 output has exactly `{panels, rotation}`: emitting panel IDs
   (including the emitting Canvas control square, excluding accessories) and
   rotation class `0/90/180/270/other`. Stdout is one JSON line containing only
   `emitting`, `accessory`, `unknown` counts, `rotation`, `shapes_supported`, or a
   fixed `error` word. Exit `0` means readout completed; `2` means refused/failed,
   including `v3-runtime-must-be-off`, `output-exists`, `not-direct` or
   `not-paired`. Inspect the journal's tool result; systemctl's start status is
   not the tool exit code. Unsupported shapes require private review.

   Output publication is exclusive and never replaces an existing file or
   symlink. Before a repeat, the operator must privately archive/move the prior
   `wz-canvas-panels.json` to a new, nonexisting evidence path under a protected
   root-owned 0700 archive outside the service state, retaining mode 0600 and
   recording the move. Never delete or overwrite prior evidence; inspect an
   unexpected entry before any move. The service leaves the review directory
   intact on completion/refusal. Systemd removes only the one-shot's
   `/run/farbspiel-panel-readout` tree; `/run/farbspiel-v3` is never created,
   altered or removed by the readout. Preserve binding, recovery and authority custody.

   Run these blocks **as root in Bash on hsb1**, only during the separately
   authorized commissioning slot after steps 1 and 2. First save a private
   baseline while the producer still runs; a failed guard leaves it running.
   Never `cat`, `jq` or `less` the readout output; count-only checks run in process.

   ```bash
   set -euo pipefail
   systemctl is-active --quiet farbspiel.service
   work=$(mktemp -d /run/farbspiel-panel-baseline.XXXXXX)
   chmod 0700 "$work"
   python3 -B - "$work" <<'PY'
   import json
   import os
   from pathlib import Path
   import sys
   import urllib.request
   try:
       work = Path(sys.argv[1])
       opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
       with opener.open("http://127.0.0.1:8766/api/status", timeout=3) as response:
           status = json.load(response)
       rows = {row["id"]: row for row in status["lights"]}
       assert len(status["lights"]) == len(rows) == 5
       assert status["contract_version"] == 3 and status["mqtt"] == "connected"
       assert all(row["playback"]["running"] is False for row in rows.values())
       assert rows["pendant"]["state"] == "ready"
       canvas = rows["wz-canvas"]
       assert canvas["paired"] is True and canvas["connection"]["active"] == "direct"
       deployed = json.loads(Path("/run/farbspiel-v3/runtime.json").read_text())
       row, = (row for row in deployed["lights"] if row["id"] == "wz-canvas")
       assert row["route"] == "direct" and row.get("listed_only", False) is False
       assert not row.get("options", {}).get("panels")
       assert row.get("options", {}).get("verified_canvas", False) is False
       assert row.get("options", {}).get("orientation_confirmed", False) is False
       descriptor = os.open(work / "baseline.json", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
       with os.fdopen(descriptor, "w") as target:
           json.dump(status, target)
   except Exception:
       raise SystemExit("Panel baseline refused; leave Farbspiel running") from None
   print("panel-baseline-ready-every-light-idle")
   PY
   ```

   Continue only after exit zero, in the same shell with `work` retained.
   The exit trap restores the producer if a later command fails after stopping it.
   Review the single counts/error JSON line; a refusal still requires restart
   and baseline verification. A nonzero start status is evidence, never permission
   to retry the readout or overwrite its output.

   ```bash
   since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
   trap 'systemctl start farbspiel.service' EXIT
   systemctl stop farbspiel.service
   case "$(systemctl is-active farbspiel.service)" in
     inactive|failed) ;;
     *) printf 'Producer still active; do not start readout\n' >&2; exit 1 ;;
   esac
   readout_status=0
   systemctl start farbspiel-nanoleaf-panel-readout.service || readout_status=$?
   journalctl --no-pager -b -u farbspiel-nanoleaf-panel-readout.service --since "$since" -o cat
   printf 'readout-start-status=%s; no automatic retry\n' "$readout_status"
   systemctl start farbspiel.service
   systemctl is-active --quiet farbspiel.service
   trap - EXIT
   python3 -B - "$work/baseline.json" "$since" <<'PY'
   import json
   from pathlib import Path
   import subprocess
   import sys
   import time
   import urllib.request
   try:
       baseline = json.loads(Path(sys.argv[1]).read_text())
       def stable(status):
           return {row["id"]: dict(devices=row["devices"], paired=row["paired"],
                   house_enabled=row["house_enabled"], connection=row["connection"]["active"],
                   favourites=row["playback"]["favourites"]) for row in status["lights"]}
       expected = stable(baseline)
       opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
       deadline = time.monotonic() + 60
       while time.monotonic() < deadline:
           try:
               with opener.open("http://127.0.0.1:8766/api/status", timeout=2) as response:
                   status = json.load(response)
               rows = {row["id"]: row for row in status["lights"]}
               assert len(status["lights"]) == len(rows) == 5
               assert status["contract_version"] == 3 and status["mqtt"] == "connected"
               assert all(row["playback"]["running"] is False for row in rows.values())
               assert rows["pendant"]["state"] == "ready"
               assert rows["wz-canvas"]["state"] == "ready"
               assert stable(status) == expected
               deployed = json.loads(Path("/run/farbspiel-v3/runtime.json").read_text())
               row, = (row for row in deployed["lights"] if row["id"] == "wz-canvas")
               assert row.get("options", {}).get("verified_canvas", False) is False
               assert row.get("options", {}).get("orientation_confirmed", False) is False
               logs = subprocess.run(["journalctl", "--no-pager", "-b", "-u", "farbspiel.service",
                                      "--since", sys.argv[2], "-o", "cat"],
                                     capture_output=True, text=True, timeout=2)
               assert logs.returncode == 0 and "v3-scheduler-error" not in logs.stdout
               break
           except Exception:
               time.sleep(2)
       else:
           raise ValueError("baseline mismatch")
   except Exception:
       raise SystemExit("Panel baseline mismatch; commissioning incomplete, preserve evidence") from None
   print("panel-baseline-MATCH-every-light-idle")
   PY
   ```

   Also confirm the physical baseline. Retain the private baseline for review;
   `/run` is lost on reboot. No failed guard completes commissioning.

   After restart/baseline verification, the agent reviews the result privately
   and records the emitting IDs in the owning private devices file through its
   separately authorized PR/encrypted-file workflow. Review is value-free in
   the transcript: counts only, never raw IDs, endpoints, authority or readout.
   After a successful readout and baseline match, this read-only in-process
   check validates the protected result and prints its count and rotation:

   ```bash
   python3 -B - <<'PY'
   import json
   import os
   from pathlib import Path
   import stat
   try:
       parent = Path("/var/lib/private/farbspiel/v3/canvas-review")
       assert parent.resolve(strict=True) == parent
       directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
       try:
           custody = os.fstat(directory)
           assert stat.S_IMODE(custody.st_mode) == 0o700
           descriptor = os.open("wz-canvas-panels.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                dir_fd=directory)
           with os.fdopen(descriptor, "r") as source:
               info = os.fstat(source.fileno())
               assert stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
               assert info.st_uid == custody.st_uid and info.st_nlink == 1
               result = json.load(source)
           assert set(result) == {"panels", "rotation"}
           panels = result["panels"]
           assert isinstance(panels, list) and panels
           assert all(type(panel) is int and 0 <= panel <= 65535 for panel in panels)
           assert len(panels) == len(set(panels))
           assert result["rotation"] in ("0", "90", "180", "270", "other")
       finally:
           os.close(directory)
   except Exception:
       raise SystemExit("readout-count-check-refused") from None
   print(json.dumps(dict(emitting=len(panels), rotation=result["rotation"])))
   PY
   ```

   The transfer is one in-process script in that owning workflow: load the
   protected readout and private devices JSON, assign only the reviewed
   top-level `wz-canvas.panels` field from `readout["panels"]`, validate the new
   private schema and compare every other field with the original, then write
   a new private candidate for its normal review/encryption path. Its only
   stdout is the panel count and `MATCH`; errors use fixed words without
   payloads or tracebacks. Do not pipe raw IDs through a terminal, shell
   variable or command argument. This is a specification for the separately
   authorized private workflow; it grants no cross-repository or encrypted-file
   write permission and cannot run until that workflow's schema is reviewed.

4. **Deploy `options.panels` only (OPS-968 / OPS-980).** The generator now forwards
   the optional top-level `wz-canvas.panels` from the private inventory into
   `wz-canvas.options.panels`, including all four derived one-shot configs.
   This PR validates 1–256 sorted, distinct integer IDs in 1–65535 and refuses
   any other generated Canvas option. Without panels, it still omits `options`.
   The offline Runtime proof checks that only the panels field changes the
   binding fingerprint, preserving identities, endpoints and `[direct, ha]`.
   Use the normal Linux checks, review and separately authorized deploy gates.
   The resulting deployed config must differ **only** by adding
   `wz-canvas.options.panels`; do not combine this deployment with routing,
   endpoint, identity, other options or commissioning-flag changes. Leave
   `verified_canvas` and `orientation_confirmed` false/omitted, with the paired
   direct connection and the same house/routing baseline. Before the switch,
   the Canvas direct journal must be **IDLE**, with no Canvas play since pairing;
   switch only with **every light idle**. OPS-980 accepts this
   first panel list once, only while the direct/HA recovery ledgers are idle;
   it preserves stored pairing authority. It is not a general rebind or
   permission to edit/remove existing ledgers. A busy ledger or later panel
   change refuses and needs the owning reviewed recovery/rebind procedure.
5. **Orientation check against a private candidate, with Farbspiel stopped.**
   The deployed config now has the exact panel list but deliberately remains
   unverified. The agent
   makes a candidate from the deployed `/run/farbspiel-v3/runtime.json`, applies
   the one-shot runtime-prefix rewrite, then changes **only** `wz-canvas.options.verified_canvas` to true. These commissioning
   flags are excluded from the upstream binding fingerprint; endpoints,
   identities, routes and panel IDs stay identical. The candidate is never the
   producer's config and the tool never confirms orientation.
   The wrapper compares the staged candidate structurally with the immutable
   deployed one-shot config and refuses before the tool runs unless this is the sole
   change; an unchanged candidate or an already-verified deployment also refuses.

   On hsb1, as root in Bash, the agent saves the following private baseline and
   candidate **while Farbspiel still runs**. Both files are regular 0600 under
   a new root-owned 0700 `/run` directory; only fixed, value-free success/error
   text is printed. The guard checks every light, contract 3, connected MQTT,
   paired direct Canvas, and the still-false deployed verification flag.
   Record the prior power/brightness/native effect privately too: the prior
   effect must be listed and brightness nonzero, even for an off light.
   Reserved `*Static*`, `*Solid*` or unlisted effects refuse before writing
   because they cannot be restored exactly. A failed guard leaves Farbspiel
   running and commissioning incomplete.

   ```bash
   work=$(mktemp -d /run/farbspiel-orientation.XXXXXX)
   chmod 0700 "$work"
   python3 -B - "$work" <<'PY'
   from copy import deepcopy
   import json
   import os
   from pathlib import Path
   import sys
   import urllib.request
   try:
       work = Path(sys.argv[1])
       opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
       with opener.open("http://127.0.0.1:8766/api/status", timeout=3) as response:
           status = json.load(response)
       rows = {row["id"]: row for row in status["lights"]}
       assert rows and len(rows) == len(status["lights"])
       assert status["contract_version"] == 3 and status["mqtt"] == "connected"
       assert all(row["playback"]["running"] is False for row in rows.values())
       canvas = rows["wz-canvas"]
       assert canvas["paired"] is True and canvas["connection"]["active"] == "direct"
       deployed = json.loads(Path("/run/farbspiel-v3/runtime.json").read_text())
       def oneshot_paths(value):
           if isinstance(value, dict):
               return {key: oneshot_paths(item) for key, item in value.items()}
           if isinstance(value, list):
               return [oneshot_paths(item) for item in value]
           prefix = "/run/farbspiel-v3/"
           if isinstance(value, str) and value.startswith(prefix):
               return "/run/farbspiel-orientation-check/" + value[len(prefix):]
           return value
       candidate = oneshot_paths(deepcopy(deployed))
       row, = (row for row in candidate["lights"] if row["id"] == "wz-canvas")
       assert row["route"] == "direct" and row.get("listed_only", False) is False
       options = row["options"]
       assert options["panels"] and options.get("verified_canvas", False) is False
       assert options.get("orientation_confirmed", False) is False
       options["verified_canvas"] = True
       for name, value in (("baseline.json", status), ("deployed.json", deployed),
                           ("candidate.json", candidate)):
           descriptor = os.open(work / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
           with os.fdopen(descriptor, "w") as target:
               json.dump(value, target)
   except Exception:
       raise SystemExit("Candidate/baseline refused; leave Farbspiel running") from None
   print("candidate-ready-every-light-idle")
   PY
   ```

   Continue only if the guard exits zero. Keep `work` in that shell. Stop
   Farbspiel, verify it stopped, then create the separate one-shot RuntimeDirectory
   as root and install the candidate beneath it. Leave `/run/farbspiel-v3` alone.
   On one-shot start, systemd
   assigns that runtime tree to the unit's `farbspiel` DynamicUser (recursively
   when its top-level owner changes), including the private candidate. This
   avoids depending on a UID saved before the producer stopped. Do not print
   the candidate or use the service's command-line arguments to select it.
   On first use, observe while the one-shot is running that systemd has re-owned
   the root-created candidate directory and file to its service user, retaining
   0700/0600 modes. The tree is removed when the check stops, so inspect it
   during the run. This systemd behavior is not proven offline. The wrapper
   checks that ownership and refuses with `orientation-candidate-refused` before
   invoking the tool if the re-owning did not occur.

   ```bash
   systemctl stop farbspiel.service
   case "$(systemctl is-active farbspiel.service)" in
     inactive|failed) ;;
     *) printf 'Producer still active; do not start the check\n' >&2; exit 1 ;;
   esac
   if [ -e /run/farbspiel-orientation-check ] || [ -L /run/farbspiel-orientation-check ]; then
     printf 'Existing one-shot directory; preserve and inspect before continuing\n' >&2
     exit 1
   fi
   install -d -m 0700 -o root -g root /run/farbspiel-orientation-check
   install -d -m 0700 -o root -g root /run/farbspiel-orientation-check/orientation-candidates
   install -m 0600 "$work/candidate.json" /run/farbspiel-orientation-check/orientation-candidates/candidate.json
   install -d -m 0755 /run/systemd/system/farbspiel-nanoleaf-orientation-check.service.d
   ```

   The agent installs this **runtime-only, root-controlled** drop-in as
   `/run/systemd/system/farbspiel-nanoleaf-orientation-check.service.d/ops979-candidate.conf`
   (root-owned 0600). If that filename already exists, preserve and inspect it
   before proceeding; never overwrite another operator's override.

   ```ini
   [Service]
   Environment=FARBSPIEL_NANOLEAF_ORIENTATION_CONFIG=/run/farbspiel-orientation-check/orientation-candidates/candidate.json
   ```

   Run `systemctl daemon-reload`, then start only the declared check. Markus
   watches during its 20-second hold and answers the one question:
   **"As you face the wall, are the red panels along the top and the green
   panels along the left?"** Record his yes/no; `passed` proves the
   display/restore sequence, not the physical direction.

   ```bash
   since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
   check_status=0
   systemctl start farbspiel-nanoleaf-orientation-check.service || check_status=$?
   journalctl --no-pager -b -u farbspiel-nanoleaf-orientation-check.service --since "$since" -o cat
   printf 'check-start-status=%s; inspect restoration before resuming\n' "$check_status"
   ```

   Review the single JSON line: public light ID, rotation class
   `0/90/180/270/other`, red/green/white counts, fixed step outcomes/timings,
   verdict and `restored`. It exposes no panel IDs, addresses, authority,
   effect names or snapshots. Exit codes follow the HA check: `0` passed,
   `1` failed, `2` refused, `3` changed-by-someone-else, or `129`/`130`/`143`
   interrupted-restored. Systemctl's start status is not the tool exit code.
   Inspect `restored` and the actual prior power/brightness/effect. A foreign
   change is preserved. Unconfirmed restoration may leave the pattern visible;
   preserve recovery/quarantine evidence and resolve the result before resuming.
   Never retry uncertain writes or clear quarantine to rerun this test.
   The one-shot's stop/refusal removes `/run/farbspiel-orientation-check`, including the
   candidate and any interrupted staging copy; preserve the root-only `work`
   baseline/candidate for review. The producer's directory is never touched.
   Before resuming, remove **only this session's** runtime drop-in using the
   approved trash/cleanup path and run `systemctl daemon-reload`; do not use
   `systemctl revert` (it could remove unrelated overrides). After result
   review, including failures, start `farbspiel.service` and require
   `systemctl is-active farbspiel.service` to report active. Poll status for up
   to 60 seconds: require contract 3, MQTT connected, pendant ready with the
   baseline DeviceRefs, the same five IDs, each row's prior routing, pairing,
   house enablement and favourites, and every playback still false. Canvas
   verification must remain false until step 6. Compare privately with
   `"$work/baseline.json"`; never dump that status or baseline into logs.
   Confirm the physical baseline and no new scheduler errors. A failed baseline
   guard leaves commissioning incomplete; retain the private baseline and
   evidence for review. The check's own stop has removed its staged candidate;
   retain/move only this session's separate private `/run` work files through
   the approved evidence/cleanup path.

6. **Follow-up constants PR and deployment.** Only after a passed/restored
   check, baseline verification and Markus's **yes**, propose the public
   generator-row constant changes in `hosts/hsb1/farbspiel.nix`:

   ```diff
   - "verified_canvas": False,
   + "verified_canvas": True,
   ```

   When the tool reports rotation **other than `0`**, also set
   `"orientation_confirmed": True` in that same public `options` mapping (add it
   if previously implicit). With rotation `0`, leave orientation confirmation
   false/omitted. Preserve the private panel list and all routing/identity
   fields. Both `verified_canvas` and `orientation_confirmed` are public module
   constants flipped only through reviewed PRs, never private-devices flags or
   operator runtime edits. Follow the normal Linux checks, review and deploy
   gates. On **no**, or any failed/uncertain restoration or baseline, leave
   verification false and track the physical discrepancy before enablement.

   **Status (2026-12-07, OPS-968):** step 5 passed and restored at 23:22
   (rotation `0`, red 6 / green 5 / white 15) and Markus answered **yes**. The
   generator now sets the public constant `"verified_canvas": True` next to the
   private panel list; `orientation_confirmed` stays omitted because rotation
   was `0`. With the deployment verified, the orientation one-shot refuses by
   design ("already-verified deployment"); a re-check needs a reviewed revert first.

The orientation service mirrors the HA check's `DynamicUser=yes`,
`User=farbspiel`, sandbox, network limits, canonical state and 480-second
start/stop timeouts. It has no boot target, timer, restart policy or `Conflicts=`.
Its staging defaults to the immutable one-shot config when the override is
**absent**. An override must name an absolute direct child of the fixed
`/run/farbspiel-orientation-check/orientation-candidates` root. The root must be service-owned
0700 and resolve without symlinks; the file must be service-owned, readable,
regular, single-link 0600, opened without following symlinks. Empty, missing or
invalid overrides stop with the fixed `orientation-candidate-refused` message
**before tool invocation**, without falling back to an old/default config.
Candidate bytes are copied into a fresh regular 0600 file at
`/run/farbspiel-orientation-check/nanoleaf-orientation-check.json`; the source is unchanged
until systemd removes the entire one-shot runtime directory on stop.

The tool's arguments always select that staged config, `--light wz-canvas`,
`--state-directory /var/lib/private/farbspiel/v3` and `--hold 20`.
The real 0700 `RuntimeDirectory=farbspiel-orientation-check` uses default preservation off
and is removed on completion or refusal. `/run/farbspiel-v3` is never touched.
Direct authority remains under
`/var/lib/private/farbspiel/v3/lights/wz-canvas/credentials/authority`. There is
no LoadCredential or HA/MQTT/Sky staging for this tool. Do not copy, print or
replace stored authority, binding or recovery records.

#### Return Canvas to HA at the same producer pin

**Back to HA.** Stop Canvas playback before reversing. Use the same block with
`target_generation` set to the recorded known-good generation whose Canvas
default is `route="ha"`, whose producer is the same `cfa75cb` pin and whose
other rows match the baseline, and `target_mode=home-assistant`. If no such
reviewed generation was retained, stop and use coordinator-led recovery; do not
substitute an older producer pin. That direction checks
the **direct** ledger while stopped against `cfa75cb`'s version-2 Nanoleaf idle
shape (`epoch=None`, `work=[]`, `monitor=None`, exact keys). A missing ledger or
JSON `null` is also IDLE: `AdapterFactory._idle_recovery` returns true for
`None` before inspecting the route (`service/v3_runtime.py:1075-1076` at
`cfa75cb`: no command has ever been dispatched). A non-idle or
unclassified ledger blocks the switch; preserve it for LIGHTY, never reset it.
Switching/restarting first constructs `HomeAssistantAdapter`; a POST against
the still-direct Nanoleaf adapter would refuse HA as `ha-unbound`.
The block then sends exactly one reverse POST to the same endpoint with
`{"contract_version":3,"light":"wz-canvas","mode":"home-assistant","fallback":false}`
and the same header rules, replacing the stored direct mode. Its 60-second
guard requires HA ready/active as well as the unchanged pendant/other-row
checks. HA authority/binding must already be valid; a `needs-secret` or
`ha-unbound` result is a failed restoration, not success. Preserve the Canvas
token on disk at `v3/lights/wz-canvas/credentials/authority` in both directions.
If the service cannot answer preflight after a failed switch, leave the
service/state intact and use the recorded generation and coordinator recovery
path; do not bypass the idle checks or fabricate a new baseline.

### Rollback across OPS-981 (lightycon `cfa75cb`)

From lightycon `cfa75cb`, the recovery fingerprints in the light bindings omit
non-physical flags (`house_enabled`, `listed_only`, `fallback`, Hue element
names), so a later `house_enabled` flip no longer quarantines a light. Binding
files written under `cfa75cb` therefore differ from those an older pin wrote.
**Before** switching to this pin (or past it), back up every
`/var/lib/private/farbspiel/v3/lights/*/binding.json` and
`/var/lib/private/farbspiel/v3/lights/vr-sky/sky-binding.json` as root into a
`0700` directory outside the state tree, keeping modes and ownership. A plain
generation rollback to an older pin must then restore **only** those binding
files from that backup, never the recovery journals; expect a quarantine to
clear afterwards.

### Hue pairing day (OPS-969)

OPS-966 landed in lightycon `c5d5155`; `8fed699` added OPS-970 and OPS-972.
`525dba5` added the direct Canvas orientation check; `1da3d70` added OPS-975 (hue-wrap fix) and OPS-980 (first-panels acceptance); `cfa75cb` added OPS-981 (recovery fingerprints drop non-physical flags, see [rollback across OPS-981](#rollback-across-ops-981-lightycon-cfa75cb)); `679a6d8` added OPS-984/OPS-990 (value-free refusal labels in the operator tools), OPS-989 (an unreadable per-light file refuses only that light, journal `v3-private-state-refused`), OPS-993 (rollback-safe journals: unknown fields make a file read-only), OPS-995 (LaMetric Sky accepts the firmware `standby` idle status and its brightness range) and the OPS-994/OPS-997 Hue stream commissioning tool, packaged below as a manual one-shot (OPS-1001). Rolling back from `679a6d8` to `cfa75cb` is a plain generation rollback: persisted formats are compatible; behaviour regresses to `cfa75cb`. `26ff624` added OPS-1006 to the Hue stream commissioning tool only (bridge-realistic tolerances for identify, own-release and restore readbacks; new `identify-item`/`identify-strip` phases with `--hold`, not yet wired into the one-shot); the producer runtime is unchanged from `679a6d8`. `f42c452` added OPS-1011: after a restart, a Hue claim left ambiguous by an unrecognised entertainment Start reply is cleared by a read-only proof (area inactive or foreign-owned; GETs only) instead of keeping the row quarantined. `44bcbf0` added OPS-1010: the Hue stream commissioning tool records a value-free `evidence.start_reply` and distinguishes no-reply, invalid-reply and unclassified Start outcomes (read failures no longer report a false owner-not-preserved); the two quarantine-clearance log lines are raised to WARNING so they reach the journal. `b66198a` added OPS-1008 (contract v3 amendment A12): **Light on** returns at the saved brightness, brightness changes apply to a running scene on its next frame or to a supported native effect without restarting its timer, and `capabilities.brightness` tells readers where the active route supports a brightness control. `28a6a9a` added OPS-1021: the Hue guard re-reads once (bounded) on an event-stream epoch collision and ignores blank SSE frames, ending the recurring `wz-hue-area` sync-unknown every few minutes, and logs value-free `hue-guard-lapse reason=<word>` warnings, throttled to one per reason per minute; no wire or contract change. `dd52865` added OPS-1085 (contract v3 amendment A11): a pendant lamp's late OFF report, up to 2.7 s after another sender's OFF or TOGGLE, no longer ends a newer run; a new command still ends it at once; no wire change. `a2c01c8` added OPS-1028 (contract v3 amendment A13): a Start may carry `expect_playback` and is refused with 409 `stale` when the light no longer plays what the caller last saw; requests without the key are unchanged. Readers send the key only once this release AND its rollback predecessor accept it, so with `b710587` at the earliest; while they send it, do not roll back below `a2c01c8`. The current pin `b710587` adds OPS-1086 (a pendant Start is no longer refused with 503 `mqtt-disconnected` because a health renewal lands between the request and its check, except right after a Stop or look of our own, and switching off never is) and OPS-1023 (an idle Hue event stream that reconnects with nothing lost is information, which the service does not print, instead of a `hue-guard-lapse reason=events-idle` warning); no wire, configuration or stored-state change; the way back is `a2c01c8`, a plain generation rollback. Its real Runtime accepts the
bridge-only row; the offline proof requires Hue unpaired with no outputs and
quiet pairing-only scheduling. Merge this change together with the private Hue
endpoint change, after the private entry merges and the Linux config/package
gates pass. Follow the [pinned lightycon procedure](https://github.com/markus-barta/lightycon/blob/b7105871327b39a6a489e91a19b59dfb33b720e5/README.md#hue-bridge-only-pairing-and-binding-readout).
Retain the protected pre-switch backup and previous generation for rollback.

1. After those gates, perform the separately authorized host switch. Compare the
   five-row status with the saved baseline: Hue alone changes to unpaired,
   blocked `not-paired`, pairing `link-button`; pendant and the other rows keep
   their prior routing, refs and behavior. Stop if that guard fails. Hue's
   house enablement and streaming commissioning remain off.
2. Follow pinned contract v3 §8: POST `/api/pairing/start` for
   `{"contract_version":3,"light":"wz-hue-area"}` through the guarded same-origin
   API, including `X-Farbspiel:1`, JSON content type and a fresh valid
   `X-Farbspiel-Op` (`random16lowerhex.counter`). Then press the bridge link
   button. The first 202 starts one 30-second window; another pending request
   keeps that deadline. Poll status at most once every two seconds. Success is
   `paired:true` only after service-side validation and durable private key
   custody. No key is printed or copied. After pairing, an unbound area remains
   `state:unsupported`, blocked `unsupported`, with output capabilities false.
3. Stop `farbspiel.service`, then manually start
   `farbspiel-hue-binding-readout.service`. It has no boot target or timer. It
   uses `DynamicUser=yes`, `User=farbspiel`, the same managed state directory
   and inherited Farbspiel sandbox, plus its own real 0700
   `/run/farbspiel-hue-readout`. It stages the immutable one-shot config
   as a fresh 0600 copy in that directory; it loads only the stored
   Hue authority and takes the upstream runtime lock. If a producer already
   holds that lock, the readout refuses. Systemd can still accept a separate
   Farbspiel start request during the readout; keep Farbspiel stopped until it
   finishes. Default preservation off removes the readout's runtime directory
   on stop or refusal. It never creates, alters or removes the producer's
   `/run/farbspiel-v3`. Farbspiel keeps its normal cleanup on stop. The readout
   never automatically stops or starts it.
4. The readout creates
   `/var/lib/private/farbspiel/v3/hue-recovery/binding-candidates.json`, mode
   0600, in the existing service-owned 0700 directory. The tool writes and
   fsyncs a private temporary file, then atomically renames it without replacing
   any existing file or symlink, including one created during the read. Stdout
   contains only area/element/channel counts, skipped-area counts/reasons, or a
   fixed refusal word. Retain an earlier candidate privately before a separately
   approved repeat. Restart Farbspiel after the tool finishes, including after
   refusal, and check contract 3, MQTT connected and all rows against the baseline.
   Do not print, log, publish or commit candidates or authority to this public
   repository.
5. Review the candidate `bindings` privately: area membership, resolved light
   and device ownership, channel order and actual TV strip order. `Element N`,
   `kind:other` and `path_role:outer` are placeholders requiring physical review.
   Seal the selected first binding through the owning `nixcfg-secrets` PR path.
   The OPS-1007 generator forwards the private `binding` key to `options.binding`
   after validating it with the pinned HueBinding. Preserve endpoint, bridge
   identity, recovery directory, DeviceRefs, physical outputs and routes.
6. Deploy that separately reviewed first-binding change. OPS-966 permits the
   exact bridge-only fingerprint to gain its first binding once, provided there
   are no journals or legacy recovery; controller authority survives. Once a
   binding is sealed, never edit it in place. A later change is a rebind requiring
   its own reviewed commissioning action, stopped service and retained private
   binding/recovery/authority evidence. Streaming commissioning remains separate.

### Sealing the Hue entertainment binding (OPS-1007)

In the private `lightycon-v3-devices.json`, add `binding` to the
`wz-hue-area` entry through the owning `nixcfg-secrets` PR. Its keys are exactly
`area`, `elements`, `channels`, `strip_order`. The generator validates the pinned
`HueBinding`/`HueElement` contract and forwards the object unchanged as
`options.binding`; omitting the key preserves the bridge-only config bytes.
All other Hue fields and other rows stay identical. Never publish binding values.

Before that PR, perform the attended private checks on hsb1: compare the area,
service/light/device identities and channel mapping against the reviewed
candidate and physical identify result; construct the pinned `HueBinding` and
run `build_layout` (including its `tv_path` planner) with the live area's geometry
and resolved light/entertainment/device resources. Require a ready `tv-strip-v1`
layout with the reviewed strip order. Schema validation alone cannot prove live
geometry. Keep this evidence private. Switch only with every light idle, TV sync
off and the entertainment area inactive, following the normal reviewed switch
path. Acceptance requires layout ready with rule `tv-strip-v1`, unchanged other
rows, and no BindingMismatch, quarantine or `v3-private-state-refused` lines.
Sealing does not commission streaming.

Rollback removes the private key and switches to the reviewed bridge-only config.
At `679a6d8` through `b710587`, bound-to-bridge-only is **not** a reverse migration: the retained
`lights/wz-hue-area/binding.json` fails the fingerprint comparison, raises
`BindingMismatch`, and leaves that light blocked while preserving its evidence.
Use the [pinned genuine-rebind procedure](https://github.com/markus-barta/lightycon/blob/b7105871327b39a6a489e91a19b59dfb33b720e5/README.md#hue-bridge-only-pairing-and-binding-readout):
stop the service; privately back up binding, recovery and authority; establish
retirement of old work using drain/closure evidence and the reviewed recovery
window; reconcile old outputs and verify the replacement ownership/route binding.
Only then archive the entire old per-light directory outside `lights`, retaining
0700/0600 custody and a rollback path, and start with a fresh directory. Preserve
shared controller authority. Never overwrite `binding.json` or discard a pending
ledger to force acceptance.

### Attended Hue stream commissioning one-shot (OPS-1001)

Follow the [pinned attended procedure at b710587](https://github.com/markus-barta/lightycon/blob/b7105871327b39a6a489e91a19b59dfb33b720e5/README.md#attended-hue-stream-commissioning).
Announce a quiet slot, keep every playback idle, save the private status baseline,
and remain with the TV and lights throughout. Stop Farbspiel and keep it stopped
until the selected phase finishes. Pairing must already exist in its stored Hue
controller authority; this unit never pairs or imports credentials. Identify can
review the bridge-only row before sealing; the other phases need a separately
reviewed configured binding. Packaging this tool does not approve streaming.

`farbspiel-hue-stream-check.service` has no default phase, boot target, timer,
restart or automatic producer changes. It inherits the producer's DynamicUser,
`User=farbspiel`, canonical StateDirectory, sandbox and network limits, with
an 1800-second start budget (OPS-1005) and a 480-second stop budget. Its real 0700 runtime directory is removed on
stop/refusal. Its immutable config changes only `/run/farbspiel-v3/` prefixes to
`/run/farbspiel-hue-stream-check/`; it never touches the producer's runtime tree.

Deploying this change changes the producer store path: the switch restarts
`farbspiel.service` and ends any playback. Switch only with **every light idle**,
then run the post-switch `/api/status` check (contract 3, MQTT connected, all
playback false) and compare the five IDs, routing, pairing, house flags and
favourites with the private baseline.

Choose exactly one attended phase for each invocation:

| Phase            | Required environment lines                                                                                                                                      | TV/member precondition                                                                                       |
| ---------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| `foreign-active` | `FARBSPIEL_HUE_STREAM_PHASE=foreign-active`, `FARBSPIEL_HUE_STREAM_SYNC_ON=1`                                                                                   | Person turns TV sync **on** first; tool must observe the foreign owner.                                      |
| `own-release`    | `FARBSPIEL_HUE_STREAM_PHASE=own-release`                                                                                                                        | TV sync **off**, area inactive, members in a restorable static look.                                         |
| `identify`       | `FARBSPIEL_HUE_STREAM_PHASE=identify`, `FARBSPIEL_HUE_STREAM_CANDIDATE=/run/farbspiel-hue-stream-check/candidates/input.json`, `FARBSPIEL_HUE_STREAM_SECONDS=4` | TV sync **off**, area inactive, static look; privately reviewed candidate with exactly one intended binding. |

For identify, budget the area before starting. Let E be physical elements, C the
channels shown in pass B (the candidate's `strip_order`), and S the seconds per
item. Pass A sends about E² commands, each with fresh idle/health guards and
bounded three-second receipts, plus E×S holding time; pass B adds C×S, setup,
stream guards and readbacks. Release can wait 30 seconds; restoration uses
per-element guarded commands and two-second fades (two commands/fades for an
originally-off member). A conservative planning estimate is
`10×E² + (E+C)×S + 30 + 24×E + 30` seconds, including guard/read/setup margin;
it is an estimate, not a bridge-latency guarantee. The unit's start timeout is
**1800 seconds** (OPS-1005, raised from 480 s). hsb1's paired Hue area has
E=10 elements and C=16 channels; with S=5 the estimate is
`10×100 + 26×5 + 30 + 240 + 30 = 1430` seconds, which fits with margin.
For a larger area lower S within the wrapper's integer **1–10** range and
recalculate. If even S=1 does not fit with margin, do not start: arrange a
reviewed smaller-area session or a separate reviewed timeout change. A systemd timeout is an abort, never successful proof.

Use hsb1's installed **zellij** for a stable recovery session. Its login shell is
fish: run `sudo -i bash` first, then paste the following **whole block** in that
root bash shell. Fill in the phase and its separate sync confirmation and,
for identify, the reviewed source path and hold seconds first. Keep the candidate
source outside the disposable runtime tree; never print its contents or path in
reports. Leave settings for other phases empty; contradictory values are refused
before staging. The preflight checks the runtime tree and drop-in directory **before
mktemp and again before stopping the producer**. Unexpected state is preserved.
This is a child `bash -euo pipefail`, so its exits cannot close the interactive
root shell or lose the cleanup variables. Every normal completion, error or
INT/TERM/HUP/QUIT after the stop enters the same end-of-session/abort cleanup path.
Cleanup ignores further INT/TERM/HUP/QUIT while it joins the check and restarts the
producer; allow the stop budget to finish. Do not kill it with SIGKILL.

```bash
bash -euo pipefail <<'BASH'
# Explicit attended selection: foreign-active, own-release or identify.
phase=
sync_on=  # foreign-active only: set to 1 after manually turning TV sync on
seconds=  # identify only: integer 1-10, e.g. 4
candidate_source=  # identify only: reviewed private 0600 candidate outside /run tree
runtime=/run/farbspiel-hue-stream-check
dropin_root=/run/systemd/system/farbspiel-hue-stream-check.service.d
unit=farbspiel-hue-stream-check.service

phase_environment_clear() {
  # Inspect systemctl show -p Environment without printing any environment values.
  systemctl show -p Environment --value "$unit" | python3 -c '
import shlex, sys
if any(item.startswith("FARBSPIEL_HUE_STREAM_") for item in shlex.split(sys.stdin.read())):
    raise SystemExit(1)
' || {
    printf 'Phase environment not verified clear; preserve and inspect before restart\n' >&2 || true
    return 1
  }
  printf 'No FARBSPIEL_HUE_STREAM_* entries\n' || true
}
idle_status() {
  systemctl is-active --quiet farbspiel.service || return 1
  curl --fail --silent --show-error --max-time "${1:-5}" --noproxy '*' \
    http://127.0.0.1:8766/api/status | python3 -c '
import json, sys
s = json.load(sys.stdin)
assert s["contract_version"] == 3 and s["mqtt"] == "connected"
assert len(s["lights"]) == 5 and all(not row["playback"]["running"] for row in s["lights"])
' || return 1
  printf 'Contract 3; MQTT connected; every playback false\n' || true
}
preflight() {
  if [ -e "$runtime" ] || [ -L "$runtime" ]; then
    printf 'Existing runtime tree; preserve and inspect\n' >&2 || true; return 1
  fi
  case "$(systemctl is-active "$unit")" in
    inactive|failed) ;;
    *) printf 'Operator unit still active; stop here\n' >&2 || true; return 1 ;;
  esac
  if [ -e "$dropin_root" ] || [ -L "$dropin_root" ]; then
    [ -d "$dropin_root" ] && [ ! -L "$dropin_root" ] || return 1
    [ "$(stat -c '%u:%a' "$dropin_root")" = 0:755 ] || return 1
    [ -z "$(find "$dropin_root" -mindepth 1 -maxdepth 1 -print -quit)" ] || return 1
  fi
  phase_environment_clear
}
[ "$(id -u)" = 0 ]
case "$phase" in
  foreign-active) [ "$sync_on" = 1 ] && [ -z "$candidate_source" ] && [ -z "$seconds" ] ;;
  own-release) [ -z "$sync_on" ] && [ -z "$candidate_source" ] && [ -z "$seconds" ] ;;
  identify)
    [ -z "$sync_on" ] && [ -n "$candidate_source" ] &&
      [[ "$seconds" =~ ^([1-9]|10)$ ]]
    ;;
  *) false ;;
esac || {
  printf 'Settings do not match selected phase; stop before staging\n' >&2
  exit 1
}
idle_status
preflight
umask 077
work=$(mktemp -d /run/farbspiel-hue-session.XXXXXXXX)
dropin=
restart_needed=0
runtime_staged=0
# shellcheck disable=SC2329 # Invoked by the EXIT trap.
cleanup() {
  result=$?
  trap '' INT TERM HUP QUIT
  trap - EXIT
  set +e
  cleanup_ok=1
  check_stopped=0
  # Stop/join any interrupted check before resuming the producer.
  if [ "$restart_needed" = 1 ]; then
    if systemctl stop "$unit"; then
      # Keep diagnostics out of state capture even with a closed terminal.
      case "$(systemctl is-active "$unit")" in
        inactive|failed) check_stopped=1 ;;
        *) cleanup_ok=0 ;;
      esac 2>/dev/null || cleanup_ok=0
    else
      cleanup_ok=0
    fi
  fi
  # Trash only this session's known drop-in into its root-only work directory.
  if [ -n "$dropin" ] && { [ -e "$dropin" ] || [ -L "$dropin" ]; }; then
    mv -n -- "$dropin" "$work/" || cleanup_ok=0
    if [ -e "$dropin" ] || [ -L "$dropin" ]; then cleanup_ok=0; fi
  fi
  # Retain this session's staged tree after a verified stop, even if start failed.
  if [ "$runtime_staged" = 1 ] && [ "$check_stopped" = 1 ] && \
     { [ -e "$runtime" ] || [ -L "$runtime" ]; }; then
    mv -n -- "$runtime" "$work/" || cleanup_ok=0
    if [ -e "$runtime" ] || [ -L "$runtime" ]; then cleanup_ok=0; fi
  fi
  # A start attempt may fail before systemd takes custody. Never leave it silent.
  if [ "$runtime_staged" = 1 ] && { [ -e "$runtime" ] || [ -L "$runtime" ]; }; then
    printf 'Staged runtime tree remains; preserve and inspect before restart\n' \
      > "$work/runtime-retained"
    printf 'Staged runtime tree remains; preserve and inspect before restart\n' >&2 || true
  fi
  systemctl daemon-reload || cleanup_ok=0
  phase_environment_clear || cleanup_ok=0
  if [ "$restart_needed" = 1 ] && [ "$cleanup_ok" = 1 ]; then
    systemctl start farbspiel.service || cleanup_ok=0
    # Poll quietly for at most 60 seconds; HTTP/MQTT may lag service activation.
    verified=0
    restart_deadline=$((SECONDS + 60))
    while [ "$SECONDS" -lt "$restart_deadline" ]; do
      status_timeout=$((restart_deadline - SECONDS))
      if [ "$status_timeout" -le 0 ]; then break; fi
      if [ "$status_timeout" -gt 5 ]; then status_timeout=5; fi
      if idle_status "$status_timeout" >/dev/null 2>&1; then verified=1; break; fi
      retry_delay=$((restart_deadline - SECONDS))
      if [ "$retry_delay" -le 0 ]; then break; fi
      if [ "$retry_delay" -gt 2 ]; then retry_delay=2; fi
      sleep "$retry_delay"
    done
    if [ "$verified" = 1 ]; then
      printf 'Contract 3; MQTT connected; every playback false\n' || true
    else
      cleanup_ok=0
    fi
  fi
  if [ "$cleanup_ok" != 1 ]; then
    printf 'Cleanup/restart verification failed; use this recovery shell and retained work directory\n' \
      > "$work/cleanup-failure"
    printf 'Cleanup/restart verification failed; use this recovery shell and retained work directory\n' >&2 || true
    result=1
  fi
  exit "$result"
}
trap cleanup EXIT
# Ignore repeats before exiting: EXIT cleanup must never re-enter a signal handler.
trap 'trap "" INT TERM HUP QUIT; exit 130' INT
trap 'trap "" INT TERM HUP QUIT; exit 143' TERM HUP
trap 'trap "" INT TERM HUP QUIT; exit 131' QUIT
printf 'Session recovery directory: %s\n' "$work"
preflight
restart_needed=1
systemctl stop farbspiel.service
case "$(systemctl is-active farbspiel.service)" in
  inactive|failed) ;;
  *) printf 'Producer still active; abort into cleanup\n' >&2
     trap '' INT TERM HUP QUIT; exit 1 ;;
esac
install -d -m 0755 -o root -g root "$dropin_root"
dropin=$(mktemp "$dropin_root/ops1001-XXXXXXXX.conf")
chmod 0600 "$dropin"
printf '[Service]\nEnvironment=FARBSPIEL_HUE_STREAM_PHASE=%s\n' "$phase" > "$dropin"
case "$phase" in
  foreign-active)
    printf 'Environment=FARBSPIEL_HUE_STREAM_SYNC_ON=%s\n' "$sync_on" >> "$dropin"
    ;;
  identify)
    # Preflight confirmed absence; track even a partially failed installation.
    runtime_staged=1
    install -d -m 0700 -o root -g root "$runtime" "$runtime/candidates"
    install -m 0600 -o root -g root "$candidate_source" "$runtime/candidates/input.json"
    printf 'Environment=FARBSPIEL_HUE_STREAM_CANDIDATE=%s/candidates/input.json\n' "$runtime" >> "$dropin"
    printf 'Environment=FARBSPIEL_HUE_STREAM_SECONDS=%s\n' "$seconds" >> "$dropin"
    ;;
esac
systemctl daemon-reload
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
check_status=0
systemctl start "$unit" || check_status=$?
journalctl --no-pager -b -u "$unit" --since "$since" -o cat
printf 'check-start-status=%s; read the JSON verdict\n' "$check_status"
# EXIT always runs cleanup, including after the final phase and every refusal.
trap '' INT TERM HUP QUIT
exit "$check_status"
BASH
```

Systemd re-owns the runtime tree for the dynamic service user before execution,
as for orientation candidates. The wrapper requires a service-owned 0700
candidate directory, a direct absolute child, no symlinks, and a service-owned
0600 regular file with one link. It copies the candidate to its own fresh 0600
`candidate.json`; the source path never enters the tool argv. Missing/invalid
or contradictory settings produce only `hue-stream-check-refused`, with no tool
invocation or default/stale fallback.

Read the tool's single value-free JSON line: steps, timings, evidence and verdict.
Tool exit 0 means passed, 2 refused, 1 failed; systemctl's status is separate.
Record visible behavior privately, including any TV pause or changed owner.
Review restoration and retained recovery evidence; never delete pending work or
automatically retry. The cleanup block applies **after the final phase and on
abort**, not just between phases: it moves only this session's drop-in to the
root-only `$work`, reloads systemd, confirms the effective phase environment is
empty, then starts Farbspiel and verifies active/contract/MQTT/idle. After stopping
the checker and verifying it is inactive or failed, cleanup also moves any
remaining session-staged runtime/candidate tree into `$work`, including when a
start attempt never reached systemd. It confirms the tree is gone before
restarting Farbspiel, leaving the next preflight clear. A failed stop, unverified
checker state or failed move blocks restart. Any staged tree still present is
reported with a fixed warning in `$work/runtime-retained` and to the terminal
when available; that warning is a report of the failed cleanup. If cleanup
or the environment check fails, it records a fixed failure in `$work/cleanup-failure`
and reports it to the terminal when available. Resolve that failure in the
recovery shell before restarting. Retain the root-only work
directory for inspection. Never `systemctl revert` or remove another session's
override. An untrappable kill or host failure also requires this same manual
cleanup/reload/environment-clear/restart/verify sequence using the retained
session paths before another start.

For the next phase run the whole block again with its sync precondition and a
fresh drop-in/candidate. Compare the five IDs, prior routing, pairing, house
flags and favourites against the private baseline after restart. Observe the
physical restoration too: an idle API does not prove it. This procedure never
seals a binding or enables streaming in production.

The commissioning VM cases keep Hue listed-only without endpoint/options.
OPS-1007 adds a final startup case: the pin writes a bridge-only `binding.json`,
then the real producer starts with the generated synthetic bound config. It
requires the exact bound fingerprint, offline/sync-unknown status, an unavailable
not-paired layout and no binding/quarantine/private-state refusals. The fake is
used only while building fixtures; the guest imports the production package.
No real device is contacted.

<a id="ops-965-device-ref-switch"></a>

For the OPS-965 device-ref switch, the module change and the coordinator's
`nixcfg-secrets` pin bump (`flake.nix` and `flake.lock`) must land in the **same
PR**, after the private entry merges. This worker leaves both pins unchanged.
An old secrets pin still evaluates, but the production config build fails
closed. In `.github/workflows/check.yml`, Pharos shard 2/4 prefetches the private
input and runs T134, scene and producer/page checks; it does **not** build the
production `farbspiel-v3-config` with that input. The separate v3 VM job uses
synthetic bindings. No job in that workflow builds the config with the private
inventory. Before merge, on an authorized Linux builder with the locked private
input, require `nix build --no-link
.#nixosConfigurations.hsb1.config.system.build.farbspielV3Config` (or the hsb1
toplevel). A green eval or synthetic VM does not satisfy this gate.

At `eb767e7`, two independent fingerprints include the device refs:
`v3_runtime.AdapterFactory._binding` in `v3/lights/pendant/binding.json`, and
`PendantAdapter._journal` in `v3/pendant-recovery/recovery.json`. A binding
mismatch refuses Runtime construction and crash-loops; a nonempty journal with
different refs quarantines the pendant even when idle. LIGHTY chose the
idle-journal reset below, with no lightycon code change. Both directions must
handle **both** files before activation.

Before either direction, record the pendant favourites count with this
read-only preflight while the current service is running. It prints only a
non-negative integer, never favourite names. Keep the count with that direction's
guard start UTC and pass it to the guard below. A failed preflight aborts before
stopping the service. If a failed forward start cannot answer the API, use the
recorded pre-forward count for rollback instead.

```bash
ssh mba@hsb1.lan 'sudo bash -s' <<'EOF2'
{
  set -euo pipefail
  python3 -B - <<'PY'
import json
import urllib.request

try:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open("http://127.0.0.1:8766/api/status", timeout=2) as response:
        assert response.status == 200
        status = json.loads(response.read(1_048_577))
    assert status["contract_version"] == 3
    pendant, = [light for light in status["lights"] if light["id"] == "pendant"]
    favourites = pendant["playback"]["favourites"]
    assert isinstance(favourites, list)
    count = len(favourites)
except Exception:
    raise SystemExit("Favourites baseline unavailable; stop cutover") from None
print(count)
PY
}
EOF2
```

**Forward, Z2M refs to IEEE refs.** Record the known-good generation path and
confirm no light is running: every `lights[].playback.running` in `/api/status`
must be `false`. The top-level `running` field does not cover v3 lights such as
the Canvas, so it is not an idle check. Run the entire block from **workstation bash or
zsh**; hsb1's fish login shell does not parse these heredocs. It checks paths
before stopping Farbspiel, checks the stopped journal without printing contents,
and moves state only on `IDLE`. An EXIT trap restarts the unchanged service on
any failure before the first successful move. `{}` is already idle; otherwise
every listed boolean must be true. Missing, unreadable or malformed journals
fail closed. On `NOT-IDLE`, restart
the unchanged service, stop the cutover and report to LIGHTY; do not reset.

```bash
ssh mba@hsb1.lan 'sudo bash -s' <<'EOF2'
{
  set -euo pipefail
  umask 077
  state=/var/lib/private/farbspiel/v3
  journal="$state/pendant-recovery/recovery.json"
  binding="$state/lights/pendant"
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  saved_journal="$journal.pre-ieee-$stamp"
  saved_binding="$binding.pre-ieee-$stamp"
  test -f "$journal"
  test ! -L "$journal"
  test -d "$binding"
  test ! -L "$binding"
  for saved in "$saved_journal" "$saved_binding"; do
    test ! -e "$saved"
    test ! -L "$saved"
  done
  moved=0
  restart_unmoved() {
    result=$?
    trap - EXIT
    if [ "$moved" -eq 0 ]; then
      printf 'No state moved; restarting unchanged Farbspiel.\n' >&2
      if ! systemctl start farbspiel.service </dev/null; then
        printf 'Farbspiel restart failed; operator recovery required.\n' >&2
        result=1
      fi
    fi
    exit "$result"
  }
  trap restart_unmoved EXIT
  systemctl stop farbspiel.service </dev/null
  if ! python3 -B - "$journal" <<'PY'
import json
from pathlib import Path
import sys

try:
    d = json.loads(Path(sys.argv[1]).read_text())
    if d == {}:
        ok = {"already_empty": True}
    else:
        ok = {"dict": isinstance(d, dict)}
        if ok["dict"]:
            ok.update(version1=d.get("version") == 1,
                      no_pending=d.get("pending") == {},
                      not_quarantined=d.get("quarantined") is False,
                      no_hold=d.get("no_profile_hold") is None,
                      no_incidents=d.get("incidents") == [],
                      no_clearance=d.get("clearance") == [])
    idle = all(ok.values())
except Exception:
    ok, idle = {"readable_json": False}, False
print(json.dumps(ok, sort_keys=True))
print("IDLE" if idle else "NOT-IDLE: stop, do not reset")
raise SystemExit(0 if idle else 1)
PY
  then
    exit 1
  fi
  mv -T -- "$journal" "$saved_journal"
  moved=1
  mv -T -- "$binding" "$saved_binding"
  trap - EXIT
  printf 'Pre-IEEE journal: %s\nPre-IEEE binding: %s\n' "$saved_journal" "$saved_binding"
  date -u '+Guard start UTC: %Y-%m-%dT%H:%M:%SZ'
}
EOF2
```

Record both printed paths and the guard start UTC. The service stays stopped;
activate the reviewed generation through the normal authorized procedure, which
starts Farbspiel. Do **not** hand-write `{}`. The unchanged unprivileged
`preStart` in `hosts/hsb1/farbspiel.nix:654-655` creates `recovery.json` only when
missing, with `umask 077` and create-only redirection: `{}`, mode `0600`, owned by
the service user. It never replaces an existing journal. The runtime creates a
fresh pendant binding. Other light bindings and settings stay untouched.

After the switch, run this guard from the workstation, substituting the private
inventory path **on hsb1**, the recorded guard start UTC and the recorded
favourites count. Keep the `ieee` mode for the forward check. It polls for up to
60 seconds, tolerating startup connection delays. The private pair and status
are compared in-process; output contains only match/mismatch and booleans. It
requires pendant readiness, top-level MQTT connected, contract 3, the recorded
pendant favourites count and no `saved state invalid` or `pendant.not-paired`
since cutover.
Coordinator evidence (OPS-965 R2-LOW-3): hsb1's systemd 262 accepts ISO UTC `--since` (`YYYY-MM-DDTHH:MM:SSZ`).
Failure means use the rollback procedure below.

```bash
ssh mba@hsb1.lan 'sudo bash -s' <<'EOF2'
{
  set -euo pipefail
  python3 -B - /path/to/private/lightycon-v3-devices.json '<recorded-cutover-UTC>' ieee '<recorded-favourites-count>' <<'PY'
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.request

try:
    assert re.fullmatch(r"0|[1-9][0-9]*", sys.argv[4])
    favourites_before = int(sys.argv[4])
    leaves = ("ensis-up", "ensis-down")
    if sys.argv[3] == "ieee":
        entry = json.loads(Path(sys.argv[1]).read_text())["pendant"]
        assert set(entry) == {"ieee"}
        ieee = entry["ieee"]
        assert isinstance(ieee, dict) and set(ieee) == set(leaves)
        assert all(isinstance(value, str) and re.fullmatch(r"0x[0-9a-f]{16}", value)
                   for value in ieee.values())
        assert len(set(ieee.values())) == 2
        expected = [{"ieee": ieee[leaf]} for leaf in leaves]
    else:
        assert sys.argv[3] == "z2m"
        expected = [{"z2m": "ez/light/" + leaf} for leaf in leaves]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + 60
    checks = {}
    while time.monotonic() < deadline:
        checks = {name: False for name in (
            "devices", "ready", "mqtt", "contract3", "favourites_unchanged", "journal_clean")}
        try:
            with opener.open("http://127.0.0.1:8766/api/status",
                             timeout=min(2, deadline - time.monotonic())) as response:
                assert response.status == 200
                status = json.loads(response.read(1_048_577))
            pendant, = [light for light in status["lights"] if light["id"] == "pendant"]
            checks.update(devices=pendant["devices"] == expected,
                          ready=pendant["state"] == "ready",
                          mqtt=status["mqtt"] == "connected",
                          contract3=status["contract_version"] == 3,
                          favourites_unchanged=isinstance(pendant["playback"]["favourites"], list)
                          and len(pendant["playback"]["favourites"]) == favourites_before)
            logs = subprocess.run([
                "journalctl", "--no-pager", "-b", "-u", "farbspiel.service",
                "--since", sys.argv[2], "-o", "cat"], capture_output=True, text=True,
                timeout=max(.001, min(2, deadline - time.monotonic())))
            checks["journal_clean"] = logs.returncode == 0 and not any(
                word in logs.stdout.lower() for word in ("saved state invalid", "pendant.not-paired"))
            if all(checks.values()):
                break
        except Exception:
            checks["journal_clean"] = False
        time.sleep(max(0, min(.5, deadline - time.monotonic())))
    matched = bool(checks) and all(checks.values())
except Exception:
    checks, matched = {"valid_private_inventory": False}, False
print(json.dumps(checks, sort_keys=True))
print("Farbspiel pendant device check: " + ("match" if matched else "mismatch"))
raise SystemExit(0 if matched else 1)
PY
}
EOF2
```

**Rollback, IEEE refs to the previous Z2M generation.** Confirm no light is
running (every `lights[].playback.running` false, as above) and record the favourites count with the preflight above (or retain the
pre-forward count if the failed service cannot answer), then run this mirror
image from workstation bash/zsh. Substitute the
two recorded pre-IEEE paths. Check the then-current IEEE-bound journal while
stopped. On `NOT-IDLE`, restart the current service, stop and report to LIGHTY;
do not reset or activate the old generation. On `IDLE`, preserve the IEEE
journal and binding as `post-ieee-<date>` siblings, then move both pre-IEEE
copies back before activating the recorded previous generation. Never overwrite
a destination or delete evidence.

```bash
ssh mba@hsb1.lan 'sudo bash -s' <<'EOF2'
{
  set -euo pipefail
  umask 077
  state=/var/lib/private/farbspiel/v3
  journal="$state/pendant-recovery/recovery.json"
  binding="$state/lights/pendant"
  pre_journal="$journal.pre-ieee-<recorded-date>"
  pre_binding="$binding.pre-ieee-<recorded-date>"
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  saved_journal="$journal.post-ieee-$stamp"
  saved_binding="$binding.post-ieee-$stamp"
  test -f "$pre_journal"
  test ! -L "$pre_journal"
  test -d "$pre_binding"
  test ! -L "$pre_binding"
  test -f "$journal"
  test ! -L "$journal"
  for saved in "$saved_journal" "$saved_binding"; do
    test ! -e "$saved"
    test ! -L "$saved"
  done
  # A failed forward start may not have created a new binding directory.
  test ! -L "$binding"
  binding_present=0
  if [ -e "$binding" ]; then
    test -d "$binding"
    binding_present=1
  fi
  moved=0
  restart_unmoved() {
    result=$?
    trap - EXIT
    if [ "$moved" -eq 0 ]; then
      printf 'No state moved; restarting unchanged Farbspiel.\n' >&2
      if ! systemctl start farbspiel.service </dev/null; then
        printf 'Farbspiel restart failed; operator recovery required.\n' >&2
        result=1
      fi
    fi
    exit "$result"
  }
  trap restart_unmoved EXIT
  systemctl stop farbspiel.service </dev/null
  if ! python3 -B - "$journal" <<'PY'
import json
from pathlib import Path
import sys

try:
    d = json.loads(Path(sys.argv[1]).read_text())
    if d == {}:
        ok = {"already_empty": True}
    else:
        ok = {"dict": isinstance(d, dict)}
        if ok["dict"]:
            ok.update(version1=d.get("version") == 1,
                      no_pending=d.get("pending") == {},
                      not_quarantined=d.get("quarantined") is False,
                      no_hold=d.get("no_profile_hold") is None,
                      no_incidents=d.get("incidents") == [],
                      no_clearance=d.get("clearance") == [])
    idle = all(ok.values())
except Exception:
    ok, idle = {"readable_json": False}, False
print(json.dumps(ok, sort_keys=True))
print("IDLE" if idle else "NOT-IDLE: stop, do not reset")
raise SystemExit(0 if idle else 1)
PY
  then
    exit 1
  fi
  if [ "$binding_present" -eq 1 ]; then
    mv -T -- "$binding" "$saved_binding"
    moved=1
  fi
  mv -T -- "$journal" "$saved_journal"
  moved=1
  mv -T -- "$pre_journal" "$journal"
  mv -T -- "$pre_binding" "$binding"
  trap - EXIT
  printf 'Post-IEEE journal: %s\nPost-IEEE binding (if created): %s\n' "$saved_journal" "$saved_binding"
  date -u '+Guard start UTC: %Y-%m-%dT%H:%M:%SZ'
}
EOF2
```

Only after that block succeeds, activate the recorded previous generation; its
service starts with the restored Z2M journal and binding. If the pre-IEEE journal
is not to be reused, leave its backup in place instead of the `mv` restoring it;
the old generation's unchanged `preStart` recommissions `{}` while the binding
directory is still restored. If the forward switch never started and neither
new file exists, restore both pre-IEEE copies directly while stopped, after
checking both destinations are absent. Require contract 3, the recorded pendant
favourites count, pendant ready and top-level MQTT connected: rerun the guard
block above with its mode changed from `ieee` to `z2m`, the **rollback** guard
start UTC and the count recorded before rollback (or the retained pre-forward
count). This skips the private file read, polls for up to 60 seconds,
compares devices to the previous generation's two Z2M topic refs in-process
(match/mismatch only), and rejects the same two journal diagnostics.
Without this state restoration, plain generation rollback crash-loops on the
IEEE binding or quarantines on the IEEE journal. Retain all moved evidence.

Only when the Nix binding `v3Enabled` is true, systemd loads the existing HA token
by identifier: `LoadCredential=hsb1-lightycon-ha-token`, with no absolute path.
The agenix declaration stays unconditional for deployment and the OPS-897 PQC
path. Its new on-host path is `/run/credstore/hsb1-lightycon-ha-token`, an agenix
generation symlink whose target is root-owned `0400`. Named-file credential
lookup follows this symlink; a missing identifier is non-fatal on hsb1's systemd
262 ([credential semantics](https://www.freedesktop.org/software/systemd/man/262/systemd.exec.html#LoadCredential=)).
Only absence is optional; malformed/unreadable files or activation failures
still need operator recovery.

OPS-967 uses `LoadCredential=sky-key:hsb1-lightycon-lametric-sky-key` for Sky.
The source is a relative credential name, so it searches the manager's
credentials and credstore directories and tolerates absence. Systemd 262
documents this for both the bare identifier and relative-name forms. Its
[`load_credential()` implementation](https://github.com/systemd/systemd/blob/v262/src/core/exec-credential.c#L663-L733)
sets `missing_ok` for credential names at lines 663–672 and skips `ENOENT` at
lines 719–733.
`ImportCredential=` also searches credentials/credstores, skips unmatched names,
and supports renaming; the explicit LoadCredential mapping keeps the same
mechanism as HA. The agenix Sky path is
`/run/credstore/hsb1-lightycon-lametric-sky-key`, with the same root-owned `0400`
generation target and symlink handling as HA.

The Sky declaration exists only if `builtins.pathExists` finds its `.age` file
in `secretsDir`, the locked private input's store root. The absent branch never
calls `secretPath` for Sky; it cannot try copying a missing ciphertext. The unit
adds its mapping only when v3 is enabled and that declaration exists. The input
is already fetched and hash-verified by CI's `nixcfg-secrets-input` action; this
check adds no host filesystem lookup, network fetch, impure fallback or IFD.
Missing private-input access still fails CI under its existing policy.

Pairing-day activation is an operator procedure in the owning private repo:

1. Keep the paired device key in 1Password. Seal it on hsb1 with the PQ-capable
   `age` tooling (`age -R`, the file-to-file primitive used by
   `ops/scripts/pq-rewrap.sh`), using the public hybrid recipients for hsb1 and
   csb1. Any pairing input stays in root-only volatile storage on the host;
   transfer only ciphertext. In `nixcfg-secrets`, declare exactly
   `"hsb1-lightycon-lametric-sky-key.age".publicKeys = [ pq.hsb1 pq.csb1 ];`
   in `secrets-pq.nix`, with no classic `secrets.nix` rule. Have the authorized
   private-repo worker add the new ciphertext and prove consumer/recovery
   decryption on hsb1 and csb1, comparing in-process and reporting only
   MATCH/MISMATCH. Keep all values and hashes out of logs. New-file sealing
   needs the PQ provisioning workflow; `pq-rewrap.sh` itself migrates existing
   tracked classic files. Do not use global rekey or `agenix -e` for this file.
2. After private review and publication, bump the `nixcfg-secrets` pin and lock
   together in a reviewed nixcfg change (`just secrets-pin`), and pass Linux
   T134, the production config build and the VM gate. Until this pin changes,
   the newly sealed file has no effect on nixcfg.
3. Perform the authorized hsb1 switch and confirm Farbspiel has restarted;
   systemd takes credential copies at service start. Check metadata only:
   the credstore alias follows agenix's root-owned `0400` generation target,
   and `/run/farbspiel-v3/sky-key` is a regular service-owned `0600` file with
   one link. Confirm the unit stays active and `/api/status` shows `vr-sky`
   leaving `needs-secret` once its paired key is accepted. Sky remains
   house-disabled; credential availability does not authorize house playback.

Until sealing, pinning and switching, the absent-secret configuration preserves
the existing unit and `needs-secret` behavior. The build-time offline proof
always omits Sky authority, even after provisioning; it constructs and closes
the runtime without starting adapters or connecting to any device.

Systemd's root-owned credential ACLs do not meet upstream custody checks. With
v3 enabled, `ExecStartPre` runs as the service user (no `+` prefix), copies MQTT
with `install -m 0600` to `$RUNTIME_DIRECTORY/mqtt`, and copies the HA token to
`$RUNTIME_DIRECTORY/ha-authority` only if supplied in `$CREDENTIALS_DIRECTORY`.
The same optional staging handles the `sky-key` credential. A missing HA
token or Sky key leaves that route at `needs-secret`; MQTT remains mandatory.
Config is staged as `runtime.json` in the same service-owned `0700`
RuntimeDirectory, `/run/farbspiel-v3`; systemd removes these files at stop.
With the unit's default `RuntimeDirectoryPreserve=no`, RuntimeDirectory stays
under `/run` without a private-directory alias, so the config's MQTT, HA and Sky
paths under it are canonical. DynamicUser with
`StateDirectory=farbspiel` makes `/var/lib/private/farbspiel` the canonical state
root; the config derivation asserts those settings and
`RuntimeDirectory=farbspiel-v3` with preservation off before generating paths
([systemd 262 directory semantics](https://www.freedesktop.org/software/systemd/man/262/systemd.exec.html)).
With v3 off, staging is skipped and only MQTT is loaded. V3 persistent state
uses the canonical `v3` subdirectory of the existing StateDirectory. After
creating that directory, the same unprivileged hook creates its own service-owned
`0700` directory, `v3/pendant-recovery`, only if absent. Inside it, the hook creates
`recovery.json` once with exactly `{}` (two bytes), mode `0600`, using noclobber
creation. The full journal path is
`/var/lib/private/farbspiel/v3/pendant-recovery/recovery.json`; never provision it under
`v3/lights/pendant`, which the runtime owns with its binding metadata.
Existing journals, including uncertain commands, are never overwritten on
restart. OPS-969 creates `v3/hue-recovery` the same way, as the service user with
mode `0700` only when absent, preserving its directory and any readout candidate
across restarts. The hook also seeds `v3/settings.json` from
`/var/lib/farbspiel/settings.json` with mode
`0600`, only if the destination does not exist and the v2 source is a regular
file. The pinned `library_v3` imports v1/v2 snapshots from `settings.json` in its
own directory. Later starts never overwrite the v3 snapshot; v2's file stays
untouched for rollback. With v3 off, no v3 directory or snapshot is created.

Before a flip, with the service stopped for a consistent comparison, verify any
existing v3 seed matches the current v2 snapshot using the read-only command
`sudo cmp -s /var/lib/private/farbspiel/settings.json /var/lib/private/farbspiel/v3/settings.json`.
Exit 0 confirms equal bytes; exit 1 means they differ; other exits require
investigating the comparison error. If the seed is stale, or an earlier failed
v3 run left state to discard from the next attempt, move the **whole**
`/var/lib/private/farbspiel/v3/` directory aside to a fresh sibling such as
`v3.failed-<date>` while the service is stopped. Preserve it for recovery. This
also moves aside the earlier bindings and route recovery journals; moving only
`settings.json` would leave that state active. On the next v3 start, preStart
re-creates the directory and re-seeds from current v2 settings only because the
v3 snapshot is now missing. A missing seed with no earlier v3 state is seeded
normally; an existing seed is never refreshed automatically.

Before the v3 switch, after the PQC token deployment, run this value-free check
from workstation bash/zsh against agenix's stable generation view. It must
succeed and report `root 400 1` for the dereferenced file. This path exists before
the credstore alias is deployed and remains valid afterward. The check reads no
credential contents. Keep the rollout held if it fails:

```bash
ssh mba@hsb1.lan 'sudo test -s /run/agenix/hsb1-lightycon-ha-token && sudo stat -Lc "%U %a %h" /run/agenix/hsb1-lightycon-ha-token'
```

After the authorized v3 switch with existing v2 settings, run this metadata
check from workstation bash/zsh. MQTT, recovery and settings must exist; HA/Sky
are checked if present. Each file must belong to the service, have mode `0600`
and one link; recovery must be non-empty. Its own directory must be service-owned
`0700`. The check uses stat metadata only, never file contents:

```bash
ssh mba@hsb1.lan 'sudo python3 -' <<'PY'
from pathlib import Path
import pwd
import stat
try:
    service_uid = pwd.getpwnam("farbspiel").pw_uid
    runtime_path = Path("/run/farbspiel-v3")
    assert runtime_path.resolve() == runtime_path
    runtime = runtime_path.lstat()
    assert stat.S_ISDIR(runtime.st_mode)
    assert runtime.st_uid == service_uid and stat.S_IMODE(runtime.st_mode) == 0o700
    recovery_path = Path("/var/lib/private/farbspiel/v3/pendant-recovery")
    assert recovery_path.resolve() == recovery_path
    recovery_directory = recovery_path.lstat()
    assert stat.S_ISDIR(recovery_directory.st_mode)
    assert recovery_directory.st_uid == service_uid
    assert stat.S_IMODE(recovery_directory.st_mode) == 0o700
    files = (
        ("/run/farbspiel-v3/mqtt", True),
        ("/var/lib/private/farbspiel/v3/pendant-recovery/recovery.json", True),
        ("/var/lib/private/farbspiel/v3/settings.json", True),
        ("/run/farbspiel-v3/ha-authority", False),
        ("/run/farbspiel-v3/sky-key", False),
    )
    for path, required in files:
        assert Path(path).resolve() == Path(path)
        try:
            metadata = Path(path).lstat()
        except FileNotFoundError:
            assert not required
            continue
        assert stat.S_ISREG(metadata.st_mode)
        assert metadata.st_uid == service_uid
        assert stat.S_IMODE(metadata.st_mode) == 0o600 and metadata.st_nlink == 1
        if path == "/var/lib/private/farbspiel/v3/pendant-recovery/recovery.json":
            assert metadata.st_size > 0
except Exception:
    raise SystemExit("Farbspiel v3 custody check: refused") from None
print("Farbspiel v3 custody check: confirmed")
PY
```

`LIGHTYCON_LIBSSL` and `LIGHTYCON_LIBCRYPTO` point to `libssl.so.3` and
`libcrypto.so.3` from the same Nix OpenSSL library output.

The configured `v3Enabled = true;` in `hosts/hsb1/farbspiel.nix` changes the unit
and restarts Farbspiel into v3 when the operator activates it. It adds both
`FARBSPIEL_V3_ENABLED=1` and the HA identifier `LoadCredential`, stages MQTT and
any supplied HA/Sky authority, and commissions recovery/seeds v3 settings once
as described above. The agenix
activation updates the HA credential symlink path. Require **HNET-PLAN's signal**, inventory review and the existing
rollout/commissioning gates before the operator switches. No host activation is
performed by preparing this change. `LIGHTYCON_HUE_STREAM_COMMISSIONED` remains
unset; Hue streaming is not commissioned.

At lightycon `b710587`, the built-in page at `:8766/` still controls contract 2.
If `/api/status` reports contract 3, it replaces its controls with a German
notice directing the reader to the house dashboard, cancels polling and painting,
and sends no further requests. Use hausnetz as the v3 UI after an authorized flip.
With v3 off, the existing v2 controls and contract remain unchanged.

For the operator's HA-route check of the living-room Canvas via HA, use
the declared unit and [quiet-slot procedure](#canvas-ha-fallback-quiet-slot-ops-971)
above. It selects only `wz-canvas` explicitly; preparing the unit performs no
device check.

For fast rollback, first identify the previous known-good system generation.
If the rollback changes pendant device refs, follow the
[OPS-965 forward/rollback procedure](#ops-965-device-ref-switch) **before**
activation: stop, check idle, preserve the current journal and binding, then
restore the prior copies (or let `preStart` recommission the absent journal).
Plain `--rollback` across a ref change is unsafe; both fingerprints must match.
If it enables v3 on an older lightycon pin (including `2b9c6c0`), stop Farbspiel
and apply the recovery-journal reset below **before activating that generation**.
Then switch back with `sudo nixos-rebuild switch --rollback`, or activate the
recorded prior generation. Make the configuration rollback durable by setting
`v3Enabled = false;` and switching through the normal reviewed operator
procedure. Farbspiel restarts on v2 with only the MQTT credential and
no v3 staging. The original v2 `settings.json` stays untouched. Library edits
made under v3 do not flow back to v2 and are unavailable after rollback unless
exported (gate LOW L-a). Preserve v3 state for recovery. If v3 later goes back
to an OLDER lightycon pin after it has run, reset the pendant recovery journal
`/var/lib/private/farbspiel/v3/pendant-recovery/recovery.json` to exactly `{}` once
before starting it (lightycon docs/library-integration.md). The earlier v2 rollout
and rollback blocks below remain applicable to their original migration.

Before a rollout, require two consecutive dual-version reader releases and a
protected pre-rollout state backup (contract v2 §§7,9). No deployment is implied
by this pin. The unchanged `StateDirectory=farbspiel` keeps
`/var/lib/farbspiel/settings.json`: valid v1.1 settings import in place without
playback or a startup rewrite. Before the first format-changing save, the
producer preserves the original bytes as create-only `settings-v1.json`.
The migration backup does not replace the protected pre-rollout backup.

Run these blocks from **bash or zsh on the operator's workstation**; SSH runs
the entire fail-fast body under root's bash on hsb1. On the host itself, start
`bash` first (the login shell is fish). Each body is grouped in `{ ... }` so
bash parses it fully before any command runs; commands that might read stdin
use `</dev/null` to protect the script input.

Before the separately authorized rollout switch, stop the service for a
consistent copy. DynamicUser's real state directory is
`/var/lib/private/farbspiel`; keep the protected
`settings-pre-v2-<UTC>-<random>.json` backup outside it, in
`/root/farbspiel-backups` (root:root 0700), with owner root:root and mode 0600.
systemd re-chowns a DynamicUser StateDirectory, and the service can unlink
files there; an in-directory copy is not protected.
Record the printed backup path and pre-rollout system path in the switch record.
The backup block leaves the service stopped until the switch; if the rollout
is abandoned, start it with `sudo systemctl start farbspiel.service </dev/null`.

```bash
ssh mba@hsb1.lan 'sudo bash -euo pipefail -s' <<'SH'
{
  umask 077
  state=/var/lib/private/farbspiel
  test -s "$state/settings.json"
  install -d -m 0700 -o root -g root /root/farbspiel-backups
  systemctl stop farbspiel.service </dev/null
  backup=$(mktemp "/root/farbspiel-backups/settings-pre-v2-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX.json")
  install -m 0600 -o root -g root -- "$state/settings.json" "$backup"
  stat -c '%a %U:%G %n' "$backup"
  readlink -f /run/current-system
}
SH
```

After the authorized forward switch, explicitly start and check the service,
then record the new system path. The retried HTTP check allows startup time.

```bash
ssh mba@hsb1.lan 'sudo bash -euo pipefail -s' <<'SH'
{
  systemctl start farbspiel.service </dev/null
  systemctl is-active --quiet farbspiel.service </dev/null
  curl --fail --silent --show-error --max-time 10 --retry 10 --retry-connrefused --retry-delay 1 http://127.0.0.1:8766/api/status </dev/null
  readlink -f /run/current-system
}
SH
```

Rollback requires both the recorded pre-rollout system and compatible v1.1 state.
After any v2 save, v1.1 rejects the v2 settings and falls back to defaults;
its next save overwrites the v2 file, losing the library and favourites.
If no v2 save has happened yet, `settings.json` is still v1.1: no restore is
needed. The rollback block decides from the presence of `settings-v1.json`.

Set `pre=RECORDED_SYSTEM_PATH` to the exact pre-rollout path recorded above.
If `settings-v1.json` is missing or unusable, set `restore_override=""` to the
protected backup path; otherwise leave the override empty. The block validates
the executable system path and any selected restore file before stopping the
service. It preserves current state as a separate root:root 0600 copy in
`/root/farbspiel-backups`, restores v1.1 state with the current settings file's
numeric owner/group and mode 0600, then explicitly sets the system profile and
activates that recorded system. Retain both backups and the preserved v2 copy.
Missing/empty `settings.json` refuses before stopping or switching, even with
`restore_override` set. Stop here for operator-led recovery; do not bypass it.

```bash
ssh mba@hsb1.lan 'sudo bash -euo pipefail -s' <<'SH'
{
  pre=RECORDED_SYSTEM_PATH
  restore_override=""
  test -x "$pre/bin/switch-to-configuration"
  umask 077
  state=/var/lib/private/farbspiel
  test -s "$state/settings.json"
  owner=$(stat -c %u "$state/settings.json")
  group=$(stat -c %g "$state/settings.json")
  restore=""
  if test -n "$restore_override"; then
    test -s "$restore_override"
    restore=$restore_override
  elif test -e "$state/settings-v1.json"; then
    restore="$state/settings-v1.json"
    test -s "$restore"
  else
    printf 'No v2 save happened; settings.json is still v1.1; no restore needed.\n'
  fi
  install -d -m 0700 -o root -g root /root/farbspiel-backups
  systemctl stop farbspiel.service </dev/null
  saved=$(mktemp "/root/farbspiel-backups/settings-v2-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX.json")
  install -m 0600 -o root -g root -- "$state/settings.json" "$saved"
  printf 'Preserved current state: %s\n' "$saved"
  if test -n "$restore"; then
    install -m 0600 -o "$owner" -g "$group" -- "$restore" "$state/settings.json"
  fi
  nix-env --profile /nix/var/nix/profiles/system --set "$pre" </dev/null
  "$pre/bin/switch-to-configuration" switch </dev/null
  systemctl start farbspiel.service </dev/null
  systemctl is-active --quiet farbspiel.service </dev/null
  curl --fail --silent --show-error --max-time 10 --retry 10 --retry-connrefused --retry-delay 1 http://127.0.0.1:8766/api/status </dev/null
}
SH
```

`sudo` covers the entire fail-fast shell; a failed copy or restore stops before
the generation switch. The explicit `start` also covers a unit that stayed stopped
during activation. Check the status response as well as the unit's active state.
**Do not re-run the rollback block after it succeeded.** If SSH drops during the
switch, reconnect and start and check the service by hand using the post-switch
block above. If the final check fails, inspect on hsb1 with
`sudo systemctl status farbspiel.service --no-pager </dev/null`
and `sudo journalctl -u farbspiel.service --no-pager </dev/null` before taking further action.

`farbspiel.service` serves the dining-room pendant colour controller on
<http://192.168.1.101:8766/> (also loopback and `100.64.0.7`). It never starts
play on boot, MQTT reconnect or a bridge state update. Settings and `last_end`
persist atomically by the worker after MQTT handoffs in
`/var/lib/farbspiel/settings.json`; damaged state uses defaults and logs a fixed
message. Settings/play acknowledgments remain asynchronous; library, favourite
and chosen-slot writes acknowledge only after durable persistence and discard
their transaction on failure. The default end look uses the chosen favourite
(initially 370 mired); foreign bare-ON correction retains 427 mired.

`FARBSPIEL_SCENE_FILE` points to the immutable Nix-built three.js module, served
at `/scene.js` with a SHA-256 ETag, same-origin resource policy and
`default-src 'none'` CSP (OPS-814). Scene writes share a 30-second deadline;
disconnected or slower clients close quietly and can use the SVG fallback.
Missing, unreadable, empty or oversized assets log
`farbspiel: scene unavailable; /scene.js returns 404` once at startup and leave
the SVG fallback and lamp controls available; a malformed store path fails closed.
The first build fetches the hash-pinned three.js archive from npm. A bundle
checker failure blocks the hsb1 build; CI builds the production scene separately
with `nix-build tests/farbspiel-eval.nix --arg sceneOnly true --no-out-link`.
CI fetches the archive after its cache snapshot on every full-suite run, so an
npm outage beyond fetch retries blocks required shard 2.

Inspect with `systemctl status farbspiel.service`, `journalctl -u farbspiel.service`
and `curl --fail http://127.0.0.1:8766/api/status`. Never print the credentials:
systemd loads the existing agenix MQTT env file as credential `mqtt` at the
fixed path `/run/credentials/farbspiel.service/mqtt`, parsed without executing
it. The unit leaves `FARBSPIEL_MQTT_HOST` unset, so the producer uses the
credential file's `MQTT_HOST` (default `127.0.0.1`), accepted only if it is a
loopback address or `localhost`. V2 refuses the host LAN address that v1.1
also accepted. A bad credential configuration logs a fixed message without
values. Before deployment, run this root check from workstation bash/zsh; SSH
executes Python directly on hsb1. It parses only the host field without executing
the credential file, prints no values and exits nonzero
on refusal. This conservative check also refuses inline comments on the host
field. An absent host field uses the same loopback default as the producer.

```bash
ssh mba@hsb1.lan 'sudo python3 -' <<'PY'
import ipaddress
from pathlib import Path
import shlex
try:
    host = "127.0.0.1"
    for line in Path("/run/agenix/hsb1-mqtt-client-env").read_text().splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, sep, value = line.partition("=")
        if sep and key.strip() == "MQTT_HOST":
            parts = shlex.split(value, comments=False, posix=True)
            if len(parts) != 1:
                raise ValueError()
            host = parts[0]
    if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
        raise ValueError()
except Exception:
    raise SystemExit("Farbspiel MQTT host check: refused") from None
print("Farbspiel MQTT host check: loopback confirmed")
PY
```

After credential rotation, restart `farbspiel.service` during the approved host
activation: `LoadCredential` takes its copy only when the service starts.

Only accepted MQTT v5 `noLocal` subscriptions permit Start/Stop. A broker
outage preserves phase and timer; a timer that expires offline applies its end
look once on reconnect within ten minutes. Outages cancel user looks, repeats
and foreign follow-ups; only an unsent timer look survives. Reconnect retries
use a 1–2 second backoff. Non-retained wall-switch commands sent while this
client is disconnected can still be missed, and play resumes on reconnect.
Manual lamp commands stop play immediately; the 0.7-second warm settle touches
only commanded lamps without colour or an effective OFF state. Brightness zero
counts as OFF; positive brightness without a state counts as ON. TOGGLE inverts
the stored state (the first toggle after play or a warm look means OFF).
If a step or warm look was handed to MQTT less than one second before the
foreign command arrived, or after it arrived, the settle repeats OFF once for
each commanded lamp still effectively OFF; a later ON or positive brightness
suppresses that correction. After an idle warm look, this follow-up sends only
OFF, never warm. Opaque/malformed
commands receive no warm follow-up.
User/timer end looks repeat after one second unless a new start or foreign
command intervenes. Looks are at least one second apart; the latest request
wins. A look may follow a colour step immediately. SIGTERM during play persists
`shutdown` and publishes the selected end look once. While idle it
preserves `last_end`, drops foreign follow-ups and repeats, and may finish an
already requested, unsent user/timer look once. Send completion has a shared
two-second deadline. The worker sleeps until an event or its next deadline,
polling every 50 ms only while MQTT receipts remain in flight.
The shutdown floor wait catches tick failures and still saves state and drains
receipts within the shared deadline.
The host firewall remains disabled; concrete
listeners, systemd IP filters, and HTTP peer/Host/Origin checks provide the boundary.

Offline gate: `bash tests/T134-farbspiel.sh --local-only` under Bash 5. Its local
producer/page tests and `tests/fakes/hsb1_lights.py` retain v1.1 fixtures; they
do not certify upstream v2 behaviour. Scoped/full evaluation checks the actual
pin, environment, state directory and explicit v2/v3 variants, independently of
the enabled production switch. The disabled variant requires only MQTT and no
v3 flag; the enabled variant adds the flag and HA credential. CI also builds the
checked production scene, producer and page, and checks the packaged sibling
import, complete v3 import closure and real pinned Runtime construction/close for
the five-row config without HA/Sky credentials, with the DynamicUser state
symlink and a real RuntimeDirectory. Both build and local proofs cover LAN,
loopback and a distinct tailnet client with the configured listener's Host;
accept browser-shaped same-origin GET/POST headers, then pass both requests through
`v3_runtime.handle_http` to a mocked dispatch exactly once with the expected
method/path and body. Header names retain browser casing; only the POST reads a
stubbed `{}` body, and dispatch performs no state or device work. The proofs reject
cross-site headers, foreign Hosts/peers and foreign POST Origins. They reject POSTs missing
`X-Farbspiel: 1` at both `v3_runtime.handle_http` and `api_v3._handle`, without
a body read or dispatch. A valid header set with a JSON array reaches the real
`parse_body` once and is refused before operation counters, locks, library,
adapters or state writes. T134 pins the production boundary hook's false literal
and guard polarity even without an old source.
Both proofs reject the old noncanonical journal path. Set
`FARBSPIEL_TEST_LIGHTYCON_OLD_SOURCE` alongside the pinned source to run two
old-source controls: LAN boundary refusal, then v1.1 seed-import refusal with
boundary assertions bypassed only in a test script copy. Those old-source copies
also project Hue back to its legacy listed-only row so these controls reach the
original boundaries independently of bridge-only support. The production
derivation always runs the boundary assertions. Scoped CI generates synthetic
private bindings from the pinned example (Sky port corrected to 4343), plus two
synthetic pendant IEEE refs. The proof checks their exact topic order in the
constructed Runtime's registry and status without starting it. T134 rejects
swapped generated refs, uppercase hex, duplicates, missing/extra topic leaf keys
and a missing pendant entry; reordering JSON map keys preserves topic order.
Hue guards additionally reject uppercase MAC, missing endpoint, malformed IPv4,
IPv6, wrong/boolean port, extra TLS, wrong bridge-ID derivation, extra option,
supplied binding and credential file. T134 constructs the real Runtime with
the new row at the pinned source and drives its real scheduler for 60 mock seconds:
only 31 pairing polls, no Hue scheduler-refused/error diagnostic and no bridge
requests. Set `FARBSPIEL_TEST_LIGHTYCON_HUE_NEGATIVE_SOURCE` to an extracted
`eb767e7` source to prove its independent rejection of missing `options.binding`.
Linux must still build the production config and package at the final pin.
No real device identifiers enter this repository. For the offline Runtime proof,
set `FARBSPIEL_TEST_LIGHTYCON_SOURCE` to an extraction of that exact pin under
`/tmp`, Python's temporary directory or `/nix/store` (after resolving symlinks)
when running T134; other locations are refused. The local VM fixture-builder
proof skips with a reason if the source or Paho MQTT is missing from that Python
environment. CI sets `FARBSPIEL_REQUIRE_VM_FIXTURE=1` so either omission fails.
Without a source, local-only skips the pinned-source proofs.
Never run these NixOS evaluations/builds on macOS; use CI. Real loopback
smoke is explicitly skipped where the sandbox denies bind. Normal reviewed
host activation remains a separate operator action. The v2 page retains the
**lightycon** title and updated German playback labels (OPS-931);
the producer, library, scene and disabled-v3 service settings retain v2 behaviour.

OPS-958 strengthens the Linux/KVM test `bash tests/farbspiel-v3-vm.sh`: for
each v1/v2 seed it explicitly starts the real unit and polls for 60 seconds
from the guest's systemd process-start clock. `/api/status` must report top-level
`mqtt=connected`, pendant `playback.mqtt=connected`, `state=ready`, paired and
direct on the final sample, with no sampled disconnection or request/parse failure
after first connection. Polls start at 0.5-second intervals when requests finish
within that interval; each uses a fixed two-second timeout, and a request sent
before the deadline counts even when its response arrives after it.
Pendant is selected by ID; its devices must equal the two synthetic IEEE refs
in upper/lower order, compared in-process with only match/mismatch reported.
Mosquitto must log an authenticated loopback client for the synthetic
user during that same invocation's window; an earlier seed cannot satisfy it.
Anonymous and wrong-password CONNECT probes must receive authentication refusals.
Synthetic shell-format credentials pass the pinned v2/v3 `credentials()` reader
and follow the real LoadCredential and unprivileged 0600 preStart copy. Existing
ownership, link-count, recovery and endpoint tripwire checks remain in force.
OPS-967 runs each seed with synthetic Sky authority absent and present, including
removal between the v1 and v2 runs. The future credential declaration is modeled
in all four cases, so the absent cases exercise systemd's missing-tolerant named
lookup. Custody checks require no staged Sky file when absent, and a regular,
service-owned `0600`, single-link file when present. Each case must keep the
unit active without restart or startup failure. Sky stays listed-only in all
cases; the existing endpoint tripwires must record no adapter connections.
Recovery may be the initial empty object or the real tick's idle journal, with
no commands, quarantine or recovery history.
After the real preStart stages credentials and config, a VM-only preStart
extension marks the four other rows listed-only without changing their bindings
or credentials. This keeps only the pendant schedulable, so an inactive HA
adapter with absent authority cannot emit a refusal into the guard window; the
build-time proof still constructs all five adapters.
Other adapters remain inert, playback stays stopped and no Z2M responder runs.
Any `v3-scheduler-refused` or `startup failed` in the guard journal fails the test.
Since lightycon `eb767e7` the line reads
`v3-scheduler-refused light=<id> surface=<surface> error=<word>`. On hsb1,
`light=vr-sky … error=needs-secret` about once a minute is expected until the
Sky key is paired; production guards must not treat that line as a failure.

The public-only launcher selects root `flake.lock` input `nixpkgs`, also used by
hsb1's `nixpkgs.lib.nixosSystem`; its local overlays do not replace Python/Paho.
The VM imports the production module's exposed `farbspielProducer.pythonEnv`,
records its imported Paho version at fixture build time, then verifies the live
service interpreter and imported version match. This catches dependency drift
without changing the production dependency set. Lightycon `b710587` admits exactly
Paho 2.1.0 and 2.2.0 with the reviewed proxy-free profile. Other versions or an
active SOCKS integration produce the fixed value-free warning
`pendant.unsupported-mqtt-library version-class=other|reviewed`; credential
refusals report `pendant.not-paired check=missing|custody|parse` once per failure
episode. The VM's `v1/mqtt-connected`, `v2/mqtt-connected`, broker-evidence and
scheduler-journal checks must still pass with the same production Paho in Linux
CI; offline version admission and synthetic credential parsing do not prove a
live broker connection. V3 is enabled in this configuration.

The v3 package includes Hue's lazy `hue_stream.py` and `hue_dtls.py` imports,
using the existing absolute OpenSSL 3 library paths. Production v3 is configured on;
`LIGHTYCON_HUE_STREAM_COMMISSIONED` stays absent with either value of the v3
switch. Packaging the transport does not commission Hue streaming.

The producer also ships `service/ha_route_check.py` and its upstream
`scripts/ha-route-check.py` entry point, separate from the service's imports.
Its store executable is `<farbspielProducer>/bin/lightycon-ha-route-check`;
the wrapper selects the packaged Python and OpenSSL libraries from any working
directory. `--help` performs no check or device I/O. To run a real check, follow
the pinned producer's
[operations instructions](https://github.com/markus-barta/lightycon/blob/b7105871327b39a6a489e91a19b59dfb33b720e5/README.md#one-shot-ha-route-check):
use the declared `farbspiel-ha-route-check.service` and the OPS-971 quiet-slot
procedure above: stop v3 first, then let the unit stage its immutable one-shot
config and HA authority as the service UID in `/run/farbspiel-ha-route-check`, mode
0600 (directory 0700), with canonical v3 state. Its `LoadCredential` and runtime
copies disappear on stop; the producer's runtime directory is never touched.
Config remains private, service-owned 0600, and state remains service-owned 0700.
The wrapper supplies neither credentials nor config/state paths and starts no
unit. The check takes the runtime lock and changes one explicitly selected light;
it must finish with restoration inspected before restarting v3. Keep the
upstream transient unit's eight-minute stop timeout for guarded cleanup. This
change performs no live check; the operator runs it separately against the
living-room Canvas via HA.
The operator closure also contains `service/nanoleaf_orientation_check.py` and
`scripts/nanoleaf-orientation-check.py`, wrapped as
`<farbspielProducer>/bin/lightycon-nanoleaf-orientation-check`. Its imports reuse
the shipped HA-check helpers, v3 factory and Nanoleaf adapter. The panel-readout
closure adds `service/nanoleaf_panel_readout.py` and
`scripts/nanoleaf-panel-readout.py`, wrapped as
`<farbspielProducer>/bin/lightycon-nanoleaf-panel-readout`; its transitive imports
reuse the existing runtime, HA-check, Hue-readout and orientation modules. The
running service imports none of these standalone tools. The factory arguments
are optional: production still uses `SocketHTTPTransport(address, port)` and
`time.sleep`.
T134 runs the actual pinned CLI through the declared staging/argv with the
in-process Nanoleaf fake: on/off restoration after 20 mock seconds, runtime-lock,
HA-route, listed-only and unpaired refusals, preservation of a foreign change,
and failed restore readback. The panel CLI proof covers exact staging/argv,
GET-only health/layout, emitting/accessory counts and private output, rotations
0/90/other, runtime-lock/existing-output/HA/listed/unpaired/unsafe-directory
refusals, and preserved shared runtime, settings, binding and stored authority.
It verifies private custody and safe JSON while refusing all device sockets.
The shard 2/4 pinned `sourceOnly` extraction feeds these proofs and the HA proof.
None of these offline cases certifies installed firmware or physical panel orientation;
use step 5 of the [Canvas commissioning sequence](#canvas-commissioning-direct-route-pairing-panels-and-orientation-ops-968ops-979)
only after its direct-commissioning prerequisites.
See [Smart Home](SMARTHOME.md#farbspiel-ops-805) for the API.

## Aqara Nightlight (OPS-496)

Native `aqara-nightlight.service`; UI/API on port **8765** at
<http://192.168.1.101:8765/>, <http://100.64.0.7:8765/> and loopback on hsb1.
The [Smart Home entry](SMARTHOME.md#aqara-nightlight-ops-496) documents the API
and hub labels **KI-18FB** = `plug` (`192.168.1.106`, Kinderzimmer),
**WZ-594F** = `round` (`192.168.1.108`, Wohnzimmer) and **KG-5632** = `kg` (`192.168.1.107`,
KG = Kinderzimmer Groß). The packaged responsive page uses the
same-origin guarded API. The `nacht` place defaults to **5C0701 at 44%** on all three hubs.
KI-18FB and KG-5632 default to Nachtlicht use; WZ-594F defaults to Desk-Signal use.
Without a fresh local feed the Desk hub shows **Unbekannt**, never Aus.
Hub choice, Kind/Erwachsen and Hell/Dunkel persist per device; presets persist on
the server. On first load no light is marked as commanded: brightness starts
from approximate readback and “Zuletzt: noch kein Befehl” remains until a light
command succeeds.

```bash
systemctl status aqara-nightlight.service --no-pager
journalctl -u aqara-nightlight.service --since '1 hour ago' --no-pager
sudo systemctl restart aqara-nightlight.service
curl --fail --max-time 30 'http://127.0.0.1:8765/get?hub=plug' | jq -e .ok
curl --fail --max-time 30 -H 'X-Nightlight: 1' -X POST 'http://127.0.0.1:8765/set?hub=plug&rgb=5C0701&bri=44' | jq -e .ok
curl --fail --max-time 30 -H 'X-Nightlight: 1' -X POST 'http://127.0.0.1:8765/stop?hub=plug' | jq -e .ok
curl --fail --max-time 30 'http://127.0.0.1:8765/presets' | jq -e .ok
# Save/reset only changes the named hub's preset; these calls do not touch the lamp.
curl --fail --max-time 30 -H 'X-Nightlight: 1' -X POST 'http://127.0.0.1:8765/preset?hub=plug&id=nacht&rgb=5C0701&bri=44' | jq -e .ok
curl --fail --max-time 30 -H 'X-Nightlight: 1' -X POST 'http://127.0.0.1:8765/preset?hub=plug&id=nacht&reset=1' | jq -e .ok
# Shared preset path for the page and LOCAL-OPS's HA automations:
curl --fail --max-time 30 -H 'X-Nightlight: 1' -X POST 'http://127.0.0.1:8765/apply?hub=plug&preset=nacht' | jq -e .ok
sudo cat /var/lib/aqara-nightlight/msgid  # message counter only, never a token
```

StateDirectory `/var/lib/aqara-nightlight` has mode 0700; systemd gives the
dynamic service user write access even with `ProtectSystem=strict`. The
`msgid` file records the durable reservation high-water mark. A separate stable
`msgid.lock` serializes processes. Reserve 256 IDs with a private atomic replacement,
file fsync and directory fsync before issuing any of them; subsequent commands
use memory. A restart discards unused reservations, so gaps are expected and a
crash never reuses an issued ID. IDs are monotonic up to 2147483000; exhaustion or
corruption fails closed. Counter I/O/format failure returns `msgid_state`, logs
`aqara-nightlight: message id state failed` and makes no hub call; it is never
reported as a hub timeout. No rolling/random reset remains. python-miio's own
9999 wrap is bypassed on the wire using `extra_parameters={"id": reserved_id}`.
Never delete/reset these files or restore an older counter after commands have
been issued. The handshake token stays only in memory; logs contain fixed error
categories, never library exception bodies.

`last-color-plug.json`, `last-color-round.json` and `last-color-kg.json` each store a nonblack RRGGBB
JSON string. Every acknowledged nonblack `/set` or `/apply` persists it with
0600 permissions, atomic replace and file/directory fsync; a stable per-hub
`.json.lock` serializes CLI and HTTP writes. Black commands and failed hub
calls preserve it. With `rgb=000000&bri>0`, `/set` uses this saved colour, or that
hub's `nacht` colour when no record exists. A missing/black `nacht` falls back
to the built-in nonblack nightlight colour. `/get` preserves raw `rgb` and
brightness and adds `last_rgb` for page brightness and Eigene Farbe controls.
Corrupt recovery state fails closed; preserve these records across restarts.
The `/apply` response shape remains unchanged for HA.

`presets.json` contains ordered arrays per hub: `[{id,name,rgb,bri}, ...]`.
There are at most six fixed slots: `nacht`, `p2`–`p6`. Defaults also include Warm
FF8C28/40, Hell FFF4E0/80 and Rot leise FF2A00/5. The old
`{hub:{nacht:{rgb,bri}}}` shape is accepted and migrated on first access, retaining
its exact Nachtlicht colour/brightness and adding the other three defaults.
Missing old `nacht` entries remain unsaved. Migration validates every hub before
writing, is atomic and idempotent, and shares `presets.json.lock` with saves.
Saves use 0600 temporary files, fsync, replace and directory fsync. A missing file
supplies defaults; unknown/unsaved `/apply` returns `ok:false` without a hub call.
Reset keeps the slot's ID and name; deleting a slot never renumbers other slots.
`nacht` cannot be deleted. The page's Erwachsen-only “Speichern als …” sheet
provides previews, inline rename, delete confirmation, reset and save-only Undo.

Before activating the three-hub build, stop the service and back up both
`settings.json` and `presets.json` privately, preserving ownership and permissions;
record the prior NixOS generation. Existing two-hub v3.3 settings and preset
arrays load without migration or writes. Missing `kg` defaults exist only in
memory until the first explicit write to the corresponding file. Background
sound-generation writes never persist a missing KG entry. Plug/round entries
are retained. KG starts as Nachtlicht with no desks/keys, empty
thresholds and generation maps, and automatic sound disabled; the v3.3 schema
requires its neutral signal-rule fields but creates no automation.
Once KG is written, rollback to a two-hub build requires restoring these backed-up
settings and presets while the service is stopped; the older build rejects `kg`.
Preserve the current shared `msgid` and `msgid.lock` throughout rollback. All
three hubs use that counter; never create a `msgid-kg` file or reset at 9999.

`settings.json`, serialized by `settings.json.lock` and written atomically, stores
per-hub use, v3.3 desks and five shared signal rules, optional overrides,
thresholds, automatic audio settings, Gesehen
and consumed sound-generation high-water marks. Preserve all state files across
restarts. Corrupt settings fail closed with `settings_corrupt` and the fixed
journal line `aqara-nightlight: settings state corrupt`.

Corrupt JSON/schema returns `code: presets_corrupt` with
“Gespeicherte Nachtlicht-Vorgaben beschädigt; Server prüfen” and logs the fixed
line `aqara-nightlight: preset state corrupt; stop service and move presets.json aside before restart`.
Reset also fails closed. For operator recovery, stop the service, move only
`presets.json` aside to a fresh backup name, then start it again:

```bash
sudo systemctl stop aqara-nightlight.service
sudo mv -n /var/lib/aqara-nightlight/presets.json /var/lib/aqara-nightlight/presets.json.corrupt-$(date -u +%Y%m%dT%H%M%SZ)
sudo systemctl start aqara-nightlight.service
```

Confirm the move succeeded before starting; preserve the backup, `msgid` and
`presets.json.lock`. With no presets file, all three hubs use 5C0701 at 44%; recovery
does not call `/apply`. A Desk hub resumes its configured signal on service start.
Re-save any desired custom presets afterward.
Do not edit state while the service is running. `AQARA_PAGE_FILE` points at
the Nix-packaged HTML, loaded once at startup; a separately approved release
and service restart are needed to change the live page.

The host firewall is **disabled** for HomeKit. Port 8765 in `allowedTCPPorts`
does not provide protection. The service binds exactly loopback, hsb1's LAN
address and its tailnet address; systemd IP rules allow loopback,
`192.168.1.0/24`, `100.64.0.0/10` and all three hub IPs, denying other addresses.
The HTTP handler independently rejects peers outside these networks. It
accepts only Host names `127.0.0.1`, `localhost`, `192.168.1.101`, `hsb1`,
`hsb1.lan` and `100.64.0.7`, each with or without `:8765`. A present
`Sec-Fetch-Site` must be `same-origin` or `none`; a present `Origin` must
match the request's allowed HTTP Host. Invalid Host, Origin or fetch metadata
returns **403**, including an unlisted tunnel Host or port. These checks are
defence in depth: browsers can omit Origin and fetch metadata on plain HTTP.
Every acting endpoint (`/set`, `/tone`, `/stop`, `/preset`, `/apply`, `/settings`,
`/seen`, `/signal-test`, `/desk`, `/desk-test`) requires
exactly one
`X-Nightlight: 1` header, returning **403** if absent, duplicated or invalid.
With that header, existing endpoints accept **GET or POST**. Desk key routes
require POST, no query string, exactly one `X-Nightlight-Mode: erwachsen`,
and an `application/json` body of at most 8192 bytes. They reject duplicated
length/type headers and transfer encoding. The adult assertion is an interaction
lock, not user authentication; the LAN/tailnet/Host/Origin boundary still applies.
**GET-with-header is deprecated** compatibility for HA's existing
`rest_command`; new callers and the built-in UI use POST. `/`, `/get` and
`/presets`, `/config` and `/signal` remain plain GETs without the custom header (POST returns 405).
Loopback `/apply` requires the header but no Origin or extra CSRF token. Its
JSON includes `ok`, `rgb` (RRGGBB) and `brightness`, as `/set` does. Replies
also carry effective `bri` and `capped` (boolean). WZ (`round`) clamps all
light-setting paths to **50%**; KI (`plug`) retains **0–100%**. Above-cap
requests succeed with the clamped brightness. Presets and rules keep their
stored 0–100 values; the policy applies when sending, including manual/CLI
sets, preset application, signal tests, desk colour cycles, blink/alternate
frames and the final static frame when leaving Desk use. Engine animation
`applied` records also expose effective `bri`, `capped` and `rule_bri`.
HA callers should inspect `.ok`, since invalid/unknown preset requests return HTTP 200
with `ok:false`. LOCAL-OPS owns HA's button double-press and Gute-Nacht wiring.
Cross-origin
scripts need a CORS preflight to add this header; **OPTIONS returns 403**
without CORS permission headers. The HTML denies framing with CSP
`frame-ancestors 'none'` and `X-Frame-Options: DENY`; the script is authorized
by its packaged SHA-256 hash. A 403 in the page offers reload, never retry.
Tone volume defaults to 15% and is
clamped to 0–40% in the API and CLI; the UI also caps it at 40%.
No public reverse proxy is configured. IP rules also govern egress; all three hubs
(`192.168.1.106`, `.107`, `.108`) remain allowed for miio UDP 54321. Linux
`IP_FREEBIND` lets each listener bind before its address is assigned, so an
unavailable tailnet address does not prevent LAN/loopback access. Tailnet
access begins when its address is assigned. `AQARA_LISTEN_ADDRESSES` accepts
only explicit IPv4 addresses: empty, wildcard and unspecified entries fail
startup before any listener opens. Page-loading, listener validation and bind
failures log
the fixed line `aqara-nightlight: listener startup failed; check listen addresses and port`
and exit nonzero. `Restart=on-failure`, `RestartSec=5` and disabled start rate
limiting retry every five seconds, including invalid listener settings.
Check the journal, configured addresses/port and `tailscaled.service` when
diagnosing failures; raw exception details are never logged.

### Round 4 API and timing

`GET /presets` returns `{ok:true,presets:{plug:[{id,name,rgb,bri},...],round:[...]}}`.
`POST /preset?hub=...` supports `id&rgb&bri` (save), `id&name` (rename, 1–16
characters), `new=1` (optional colour/brightness/name; refused when full),
`id&delete=1` (except `nacht`), and `id&reset=1`. The old `name=nacht` save/reset
caller remains compatible; new clients use `id=nacht`.
`/apply?hub&preset=<id>` accepts every saved slot with the same HA
loopback/header/no-Origin contract. No HA configuration is changed here.

`GET /config` reads per-hub settings without any credential or key-file reference.
Settings responses (`/config`, `/settings`, successful `/desk` changes) include
`max_bri: {"round": 50, "plug": 100}`. A `/settings` response that finishes a
Desk animation also carries the effective `bri` and `capped` for that command.
The page uses these limits for both brightness sliders (WZ max 50, KI max 100)
and normalizes each track fill to its hub's maximum.
`POST /settings?hub&usage=nightlight|desk` changes use. Other updates are
`threshold_<desk-id>=1..48`, `auto_sound=0|1`, `sound_vol=0..15`, and
`sound_ms=200..3000` (empty means Ganz). A shared rule update uses
`rule=urgent|regular|open|idle|unknown`, `bri`, `mode=steady|blink|alternate`,
`rgb2`, `takt=2..5`, plus `rgb` for Ruhe/Unbekannt. For urgency the primary
colour comes from the configured desk; the old `rgb` field is retained as a
migration/reference value and is not the source of an active desk's colour.
`desk=<desk-id>` selects that desk's optional urgency override. The Dringend
editor contains each desk's threshold and the fixed one-hour approval-expiry
condition. `multiple_mode=cycle|own` and `multiple_rgb=RRGGBB` set the shared
colour policy. With one active desk its enabled override applies; multiple
desks use the shared urgency brightness/mode/Takt. Cycle mode sends one desk
colour each Takt, superseding blink/second-colour phases for that simultaneous
state. Own mode retains the urgency's blink/alternate behaviour. Only desks
at the highest urgency participate. Quiet hours suppress all cycling.
Unbekannt must remain lit and cannot blink. The editor warns when Ruhe looks
too similar. Black in either slot of a lit rule is refused, even if that slot
is currently inactive.

`GET /signal?hub` returns the resolved rule, current counts or null, participating
desk IDs/colours, last sent command with `confirmed`, and each desk's last sent
command separately. `POST /seen?hub` quiets a complete current generation until
a new held item arrives; missing/stale/incomplete data remains Unbekannt.
`POST /signal-test?hub&rule=<key>` tests a saved rule for ten seconds; the editor
can supply validated draft fields. It then returns to the live rule. Quiet hours
still apply. The page refreshes this local status every 30 seconds; this fetch
never contacts a Desk instance. The Signal preview is page-only. Pause is stored
per device, starts paused under reduced motion, and never sends a hub command.
Phone tabs do not scroll the page; “Mehr anzeigen” moves overflowing content to
a scrollable sheet. Desktop keeps columns. Alarm tones and Kind doorbells use
sheets; the one-second Kind hold stays required for loud tones.

### v3.3 migration and write-only Desk keys

All hubs in a legacy settings file must validate before a single atomic,
0600/fsynced replacement upgrades them to schema version 33. A later load does
not rewrite it. Desk colours come from old Regulär cells, shared urgency
brightness/mode/Takt from PPM; differing PMA behaviour becomes an enabled
per-desk override. The full validated matrix is retained in `legacy_rules`,
including old urgency-specific colours and Beide cells which do not map to the
new model. No values are discarded. Old off/black Regulär or Beide colours get
a visible nonblack fallback in the active model; their original values remain
in the archive. Corrupt/partial/new-invalid files fail closed without rewriting.
An absent settings file starts with zero desks; the lamp remains Unbekannt.
Old service revisions cannot read schema 33. A rollback needs an owner-reviewed
settings conversion/backup and must never restore a stale message counter.

`POST /desk` takes JSON string fields `hub`, optional `id`, `short` (2–4 uppercase
letters/digits), `name` (1–16 characters), `url` (HTTPS instance origin), `rgb`
(nonblack), optional `key`, and `override=0|1`. `POST /desk-test` takes the same
candidate and stores nothing. Existing keys are never sent to a changed instance
URL: a URL change requires a newly supplied key. Replace requires
`confirm=replace`; removal takes `id`, `action=remove`, `confirm=remove` and
requires no key. Replace/remove return `revoke:true`: the old key is deleted
locally but must also be revoked in the Desk. The page offers “Wie?” instructions.
The password field is never prefilled; test/save/cancel clears it. It does not
enter localStorage, retry/undo state, URLs, status, errors or history.

**Counts-only verification is currently unavailable.** The supplied design and
local upstream source do not provide a reviewed capability-introspection
contract. `check_desk_key` deliberately refuses tests and saves until OPS-502
implements that contract. A counts-shaped response, client-provided scope flag
or successful connection cannot prove that a key lacks wider access. No real
key was used or stored for this change. Offline tests inject an obvious fake
verifier/key at this boundary to prove the storage and HTTP paths. Removal of
an existing descriptor still works; it does not contact any instance.

On a verified future save, immutable random key generations are written under
`/var/lib/aqara-nightlight/desk-keys/`: directory 0700, files 0600, owned by the
service. The atomic settings pointer is the commit point; failure before its rename
keeps the previous key/settings and cleans this operation's new file. If a sync
fails after the pointer rename, the committed key is retained along with the old
one and the request returns a safe error; no referenced generation is deleted.
Uncertain replacement/removal writes retain the revocation reminder on the error
response too; inspect current metadata before repeating an action. Successful
replace/remove unlinks the previous local key. Crash residue is an unreferenced
private key file, never an active mixed-generation pointer. Symlinked directories,
symlinked/hard-linked files and wrong owner/modes are refused. Audit entries in
`history` contain only action, short name and timestamp (last 100 events); journal
lines contain only fixed action text. A restored descriptor whose file is absent
or has unsafe modes reports “Schlüssel fehlt · neu eintragen”.

Off-host backup exclusion is explicit in hsb1's evaluated restic Compose config:
`RESTIC_EXCLUDE_NIGHTLIGHT_KEYS="*/aqara-nightlight/desk-keys"`, consumed by the
managed backup script as `--exclude`, with the same safe default. It matches both
normal and DynamicUser `/var/lib/private` roots. The read-only `/var/lib` bind
now exposes the desk keys to the backup container alongside settings and metadata.
Only the Restic filter keeps the keys out of snapshots. Keep it in both Compose
and the script. Re-enter keys after restore. Do not copy keys to the Nix store,
repository, logs or backup archives.

`/tone` accepts optional `ms=200..3000` and schedules a single stop after the
play ACK plus that duration. A new tone or explicit Stopp cancels the old timer;
a failed scheduled stop logs `aqara-nightlight: timed sound stop failed`.
Manual volume still caps at 40%; automatic sound caps at 15% and starts disabled.
Automatic audio consumes each new held generation durably before play, at most
once per ten minutes per hub, never during 20:00–07:30 Europe/Vienna. Suppressed
generations do not replay later. `zoneinfo` uses bundled tzdata for DST.
During quiet hours, lit rules stay at 5% with no animation; Aus rules remain Aus.

Tap commands disable all controls immediately. At 250 ms a top-layer blur card
appears; its attempt count comes from NDJSON progress on the same request
(`Accept: application/x-ndjson`). No progress polling or automatic readback after
commands is needed. HA/default clients continue to receive plain JSON. Drags
have no overlay, send at most one command per second, wait for the previous
reply, coalesce values and send the final release value. A tap arriving during
a drag locks immediately and waits for that in-flight reply.

Upstream [python-miio transport](https://github.com/rytilahti/python-miio/blob/0.5.12/miio/miioprotocol.py)
uses a separate **5 s** default for discovery; the instance timeout does not
bound `send_handshake`. The service calls `discover(address, timeout=1.5)` once
and initializes the protocol handshake fields before sending. Each attempt is
bounded by 1.5 s discovery + 1.5 s response. Four attempts plus backoff cost at
most 12.9 s; the light echo adds 0.3 + 3 s = **16.2 s**. A page may wait up to
3.2 s for the hub lock; the **30 s** browser timeout covers the **19.4 s**
transport budget with headroom for local I/O. A busy hub returns a retryable
`hub_busy` response instead of queuing indefinitely. A cold engine tick can
take 3 s; missed ticks are skipped, so the configured 2 s minimum is a rate cap,
not a promise to achieve 2 s when reconnecting. Each blink tick sends exactly
one `set_rgb` attempt, without the manual-light echo or retries, and uses a
nonblocking hub lock. Page requests pause it through the HTTP reply. State
changes start on the new rule's defined first/static colour; leaving Desk use
finishes the old animation before another page command can start. Dedicated
per-hub daemon workers catch exceptions with the fixed line
`aqara-nightlight: signal engine tick failed`; they cannot crash the HTTP loop.

### Counts-only input contract for OPS-502

The input is `/var/lib/aqara-nightlight/desk-counts.json`. This revision makes no
outbound Desk/API calls. Each configured desk shows **keine Daten** without it;
the lamp is Unbekannt. OPS-502 owns fetching, capability verification,
restart/watchdog and cross-context approval. Credentials stay in the on-host
private directory described above. PPM first; PMA access still requires the
owner's explicit approval. This implementation grants no cross-context access.

Write UTF-8 JSON atomically beside the target, with a private mode and readable
by the service's DynamicUser. Arrange writer ownership declaratively; never
relax StateDirectory/key-directory permissions. Maximum input is 1 MiB. Exact
schema (timestamps are Unix UTC seconds; IDs below identify local desk
configuration, never decisions/items):

```json
{
  "version": 1,
  "updated_at": 1793271600,
  "desks": {
    "ppm": {
      "open": 3,
      "held": 2,
      "oldest_held_at": 1793260800,
      "oldest_expiry_at": null,
      "generation": 17
    }
  }
}
```

Desk IDs match the local configured descriptors: migrated `ppm`/`pma` or the
32-character lowercase hex IDs generated on add. They are stable and unrelated
to short names or instance URLs. A shared feed can contain desks used by either
hub. A hub requires **all of its configured desks** to be present and fresh;
omit failed/stale/unverified desks instead of publishing fake zeroes. An empty
configuration or missing configured desk resolves Unbekannt, never Ruhe. Extra
well-formed desk IDs are ignored by that hub. Every counts object must have
exactly the five fields above; no titles, content, personal identities,
credentials or item IDs. `0 <= held <= open`, both integers. When held is nonzero,
`oldest_held_at` must be nonnull and no later than now. `oldest_expiry_at` is the
earliest held approval expiry or null. `generation` is a durable monotonic
nonnegative integer, incremented only for a newly waiting held item, never
reset by polling/restart, and never incremented merely for ageing or readback.
It is an event watermark, not an item ID. Persist it in the poller; if the
provider cannot supply these semantics, leave automatic sound disabled until
its mapping has been reviewed. Counts/generations are at most 9007199254740991.

Poll each approved instance every 30–60 seconds. `updated_at` certifies all
included counts were fresh at publication; do not refresh this stamp while
reusing stale data. Missing, malformed, future-dated or older than 120 seconds
means Unbekannt. Publish explicit zero counts only after a successful verified
fetch. Unknown/unverified key state must never be presented as no open work.

Urgent means held expiry within one hour or oldest held age at/above that desk's
threshold (default four hours); otherwise held selects Regulär, open selects
Ohne Eile, neither selects Ruhe. The highest urgency wins, and only desks at
that urgency participate in cycling. Gesehen suppresses the current complete
generation map, never a missing/incomplete feed. Missing data also suppresses
automatic sound.

Before a future deployment, capture a private state backup and the prior NixOS
generation. Old service revisions cannot read the new preset arrays. Preserve
the complete new state when planning a schema rollback; the old rolling-ID
transport also needs an owner-reviewed compatibility plan. Restoring a stale
`msgid` is not a safe rollback. No production state migration, remote backup or deployment was performed
while preparing this change; migrations were exercised only on fake local state.

For each separately reviewed OPS release:

1. DEVOPS verified on **2026-10-29** that hsb1's live HA `config_entries`
   contain no `xiaomi_aqara` or `xiaomi_miio` entries. Retain that dated
   evidence and recheck live `configuration.yaml` and integration entries if
   ownership changes before activation. That bind-mounted configuration is
   outside the repo. Do not dump credentials or change HA. If any gateway
   has another miio controller, stop the cutover and report the message-ID
   collision risk to the host owner.
2. Stop the Mac prototype and its UI process; do not run its CLI concurrently.
   Keep it stopped after cutover. Verify port 8765 is free on hsb1 and that
   `100.64.0.7` is still hsb1's assigned tailnet address. Preserve the prior
   NixOS generation for rollback and retain the service's counter state.
3. After the separately reviewed OPS release, verify the unit is active and
   its three listeners match the configured addresses. Check the journal for
   cgroup/BPF IP-filter warnings and verify the rendered `IPAddressAllow` and
   `IPAddressDeny` settings. Test LAN and tailnet access from actual clients;
   test rejection from outside those ranges and confirm no public route.
4. Actual blink or sound tests require LOCAL-OPS's or Markus's explicit go and
   target WZ-594F only. Under a separately approved light check, visually check
   Nachtlicht `5C0701` at 44%, another color and off. Readback can lag; an ACK
   alone does not prove
   the lamp changed. Play one short tone at volume **10**, stop immediately
   with `/stop`, and confirm silence. Avoid unattended sound tests.
5. Record `msgid`, restart the unit, issue a request and confirm the counter
   advanced past the reserved high-water mark, rather than restarting or wrapping. Confirm all three gateways still respond after the restart. Save a custom
   Nachtlicht for one hub and check that `/presets` and `/apply` retain it
   across restart while the other hubs are unchanged; reset afterwards.
6. Tick's design approval remains required before merge: check the actual page
   on hsb1 in Kind/Erwachsen × Hell/Dunkel, at phone and laptop widths. Verify
   holds, fixed status/no layout jumps, the immediate tap lock and throttled drags, low-brightness
   color hint, approximate readback/lux, save confirmation/reset/Undo, and
   offline/retry/403 behavior. A blocked browser launch is not a QA pass.

Offline contract: `nix shell nixpkgs#bash -c bash tests/T117-aqara-nightlight.sh`.
It runs fake-hub/counter/preset and Node script tests, then evaluates the
scoped NixOS unit plus full
hsb1 unit/firewall without building. `--module-only` explicitly omits the full
flake check; a scoped pass alone is not release approval.
`--local-only` runs the fake-hub brightness-cap and UI slider tests plus Nix
parse checks, omitting both NixOS evaluations. It still requires Bash 5.
Deploying these brightness-policy and bundled-page changes is expected to
restart **`aqara-nightlight.service` only** on hsb1; no deployment is performed
by the offline implementation task.

## Tailnet Witness (tailnet-watch, OPS-185)

`tailnet-watch.timer` runs every ten minutes and reads **this host's** view of
the mesh: `tailscale status --json` (must parse, `BackendState` = `Running`,
every `.Health` entry is a problem) and `tailscale debug derp-map` (zero regions
= the 2026-08-21 empty-DERP-map outage). Second witness next to csb1's: hsb1 sits
at home on a different provider, so it can still page while netcup is dark.
Shared OPS-107 engine (two consecutive runs before paging, recovery clears);
Telegram target from agenix `hsb1-tailnet-watch-env` (`WATCHTOWER_NOTIFICATION_URL`,
same channel as csb1). Since OPS-845 the secret is hybrid-only (`secrets-pq.nix`: hsb1 + recovery host csb1); edit it on hsb1 by re-wrapping (`age -R`), not with `agenix -e`.

```bash
systemctl status tailnet-watch.timer --no-pager
sudo systemctl start tailnet-watch.service
journalctl -u tailnet-watch.service --since "1 hour ago" --no-pager
```

## Residue mail monitor (OPS-196)

`mailbridge-watch.timer` runs every five minutes. It refreshes Gmail access in
memory, checks the bridge container and recent import-error counts, and uses
IMAP STATUS for every configured source and Failed folder. It never fetches
message bodies or moves/deletes mail. Counts, fixed error categories and
timestamps are stored root-only in `/var/lib/mailbridge-watch/status.json`.
An absent/unreadable configured folder is unknown, not an empty queue.

The shared fleet-alerts engine confirms faults twice, retries failed delivery,
deduplicates alerts and reports recovery through the existing Telegram target.
A queue that has not observably decreased for two hours is actionable; this
allows for upstream's batch-end deletion. `tailnet-watch` independently checks
the snapshot age (15-minute limit), completeness and notification failures
under distinct incident keys, so an existing fault cannot mask a later outage.
Both witnesses still depend on this host and their existing alert channel;
a total host/channel outage needs the fleet's external monitoring.

`GRANT_ISSUED_AT` in `mailbridge-watch.nix` must be the actual issuance time of
the replacement grant after verified Google Production publication. Until
recorded, the monitor reports unverified publication. After eight days, a
healthy check with empty source/Failed queues records the first
`day8_verified_at`; later failures keep that evidence and clear `day8_check_ok`.
That proves continuing authorization and empty observed queues, not that a
particular message exists in Gmail; initial recovery requires live delivery
and backlog-drain evidence in OPS-196. No recurring Console check is needed.

For genuine provider revocation, the operator runs
`python3 scripts/mailbridge-consent.py /path/to/private/turbogmailify.toml`
with Python 3.11+ on their workstation. The existing config and its containing
directory must be owner-only. The helper prints a local URL to open in the
existing Helium window on the MacBook display; it does not launch a browser.
Choose the existing target Gmail account and complete the attended consent.
The loopback callback uses state and PKCE, requests only `gmail.insert`, and
saves the fresh offline grant atomically with a private rollback copy. It
prints only the issuance timestamp; never paste credentials or callback URLs
into an agent session. It refuses other Google projects or a changed config.

Encryption remains human-only: use the canonical OPS onboarding runbook's
agenix step, then review/merge the encrypted change and issuance timestamp.
Switch hsb1 before recreating the bridge so its file bind sees the new agenix
inode. Validate real Gmail delivery and the source/Failed counts before an
idle restart test. The helper itself neither encrypts nor deploys or moves mail.

```bash
systemctl status mailbridge-watch.timer --no-pager
journalctl -u mailbridge-watch.service --since '1 hour ago' --no-pager
sudo cat /var/lib/mailbridge-watch/status.json  # aggregate health only
```

The pinned bridge image's provenance points to upstream
`a34610a9e881c2b4388a04d8d987f6bc7fe330f8`. It queues successful UIDs only after
a Gmail import returns HTTP 200, then deletes at the end of the folder pass.
An interrupted pass can duplicate accepted mail; restart only when idle after
the queue drains. Its EXPUNGE is mailbox-wide for already-deleted messages:
concurrent clients marking mail deleted are outside a no-loss guarantee.
Import-attempt logs alone are not success evidence. Keep Hover forwarding.
Production removes Google's fixed Testing expiry, not revocation after account
security changes. Follow the canonical OPS onboarding runbook for attended
consent/encryption after a real revocation; do not schedule re-consent/restarts.

## Common Tasks

### Update & Switch Configuration

```bash
ssh mba@192.168.1.101
cd ~/Code/nixcfg
git pull
just switch
```

### Fix Git Issues & Update

If git has merge conflicts or local changes blocking pull:

```bash
ssh mba@192.168.1.101
cd ~/Code/nixcfg
git status                           # Check what's wrong
git checkout -- .                    # Discard all local changes
# OR for specific file:
git checkout -- path/to/file
git pull
just switch
```

**Lockfile conflicts** (`devenv.lock`, `flake.lock`): these auto-resolve via
the repo's merge driver — but only if `just setup-git-drivers` has been run
once on this clone. To verify:

```bash
git config --local --get merge.ours.driver   # expect: true
```

If empty, run `just setup-git-drivers`. See
[`docs/AGENT-WORKFLOW.md`](../../../docs/AGENT-WORKFLOW.md#lockfile-merge-conflicts)
for the full story.

### Rollback to Previous Generation

```bash
ssh mba@192.168.1.101
sudo nixos-rebuild switch --rollback
```

---

## 🏠 Home Assistant Basics

- **Host**: `hsb1.lan` (192.168.1.101)
- **Runtime**: Docker container (`homeassistant`)
- **Web UI**: [http://192.168.1.101:8123](http://192.168.1.101:8123)
- **Config Path**: `~/docker/mounts/homeassistant/`
- **Dashboard Config**: `.storage/lovelace.<dashboard_id>` (JSON format)
- **Core Config**: `configuration.yaml`, `automations.yaml`, `scripts.yaml`

### Quick Check

```bash
# View HA logs
ssh mba@hsb1.lan "docker logs -f homeassistant --tail 50"

# List dashboard configs
ssh mba@hsb1.lan "ls ~/docker/mounts/homeassistant/.storage/lovelace.*"
```

### Tesla Fleet / Model X integration (diagnostics)

- **Integration**: `tesla_fleet` (official Tesla Fleet API). Setup/migration playbook → **PPM NIX-206**.
- **Vehicles**: Tesla **Model X** + Model Y (one shared Fleet app on `ev.barta.cm`).
- **Private key**: `~/docker/mounts/homeassistant/tesla_fleet.key` (mode 600).

Fast "is it alive?" check — all read-only; never dump `core.config_entries` raw (it holds OAuth tokens):

```bash
# Integration present? (project domain/title only)
ssh mba@hsb1.lan 'docker exec homeassistant python3 -c "
import json;d=json.load(open(\"/config/.storage/core.config_entries\"))
[print(e[\"domain\"],\"|\",e.get(\"title\")) for e in d[\"data\"][\"entries\"] if e[\"domain\"]==\"tesla_fleet\"]"'

# Which vehicles are registered? (device registry — no secrets)
ssh mba@hsb1.lan 'docker exec homeassistant python3 -c "
import json;d=json.load(open(\"/config/.storage/core.device_registry\"))
[print(x.get(\"manufacturer\"),\"|\",x.get(\"model\")) for x in d[\"data\"][\"devices\"] if (x.get(\"manufacturer\") or \"\").lower()==\"tesla\"]"'

# Recent integration errors
ssh mba@hsb1.lan "docker logs homeassistant 2>&1 | grep -i tesla_fleet | tail -20"
```

**Benign noise:** intermittent `tesla_fleet … Cannot connect to host fleet-api.prd.eu.vn.cloud.tesla.com … [Timeout while contacting DNS servers]` = transient DNS/network blip on the EU vehicle-data endpoint. **NOT** an auth failure — no action unless continuous. Setup/auth failures look different: OAuth `400` / `invalid_grant` / `invalid_client` (see NIX-206).

---

## 📂 File Management

hsb1 is **declarative** — configuration is driven by `nixos-rebuild switch` from `~/Code/nixcfg` (this repo), not a "symlink everything to the repo" layer. The moving parts:

| What                   | How it's managed                                                                                                                                                     |
| ---------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Docker stack           | `hosts/hsb1/docker/compose-spec.nix` → `/etc/compose/hsb1/docker-compose.yml` (nix-store symlink), reconciled by `compose-hsb1.service`                              |
| Kiosk babycam launcher | Home Manager declares `hosts/hsb1/files/kiosk-autostart.sh`; `/home/kiosk/.config/openbox/autostart` is a live nix-store symlink used by `babycam-watchdog` recovery |
| Secrets                | agenix → `/run/agenix/hsb1-*` (no plaintext in the repository or home-directory configuration)                                                                       |
| System / services      | NixOS modules in `hosts/hsb1/` plus shared `modules/`                                                                                                                |

### Legacy home-directory decision (NIX-134)

The 2026-09-01 read-only audit found both `/home/mba/docker` and `/home/mba/scripts` as ordinary directories, not managed symlinks. They are retained; deleting either as part of a documentation correction would be unsafe.

- `/home/mba/docker` remains the runtime-data root. The declarative spec still bind-mounts data under `~/docker/mounts/`; selected relative build contexts resolve from `~/Code/nixcfg/hosts/hsb1/docker`. Its top level also retains a legacy `Makefile`, `restic-cron/`, and `smtp/`. The Makefile invokes Compose from the wrong directory even though `~/docker/docker-compose.yml` no longer exists: do not run it. NIX-407 owns the file-by-file inventory and recoverable quarantine/removal decision for both retained home trees; until then they stay in place.
- `/home/mba/scripts` is retained as unclassified legacy material. No current NixOS unit references that top-level directory; NIX-407 inventories it before anything is moved or deleted.
- The old `/home/kiosk/scripts` path is absent. The autostart path is present as a Home Manager nix-store symlink; the initial unprivileged probe reported it absent only because `/home/kiosk` is mode `0700`. Verify kiosk-owned paths with read-only `sudo` rather than treating `Permission denied` as absence.

**Golden rule:** author configuration in `~/Code/nixcfg`, merge it, update the checkout, and run the reviewed `just switch` path. Never hand-edit the rendered `/etc/compose` file or operate a compose stack from `~/docker`.

---

## Health Checks

### Quick Status

```bash
ssh mba@192.168.1.101 "docker ps && zpool status | head -10"
```

### NCPS Binary Cache (hsb0)

Verified that the local cache is being used:

```bash
nix build nixpkgs#cowsay --no-link -L
# Should show: copying path '...' from 'http://hsb0.lan:8501'
```

### Container Status

```bash
ssh mba@192.168.1.101 "docker ps --format 'table {{.Names}}\t{{.Status}}'"
```

### ZFS Pool Status

```bash
ssh mba@192.168.1.101 "zpool status"
```

---

## Docker Services

### pixdcon2-edge (PIXD-117)

`pixdcon2-edge` is the sole display controller, serving `http://hsb1.lan:8080/`
and the existing `http://192.168.1.101:8080/` bookmark. v1 is retired completely;
`removeOrphans = true` removes its stopped container at the switch. Keep
`scenes/` and `generated-scenes/` under `~/docker/mounts/pixdcon/`: v2 mounts them.
The unmounted v1 leftovers (`assets/`, `config.json` and its backup) were archived
on 2026-12-02 to `~/docker/mounts/pixdcon-v1-leftovers-20261202.tar.gz` and then
removed (OPS-830). To restore them, run on hsb1
`tar -xzf ~/docker/mounts/pixdcon-v1-leftovers-20261202.tar.gz -C ~/docker/mounts/pixdcon`.
The v2 container name stays
`pixdcon2-edge`; the HTTP probe key stays `pixdcon` on port 8080. The separate
HostDash card change (HOSTD-86) uses `httpKey: "pixdcon"` while watching
container `pixdcon2-edge`. The old
`docker/mounts/hsb1-home/index.html` is not served: nginx mounts the HostDash
package at `/etc/hostdash/hsb1/share/hostdash-hsb1`.

**A new version (OPS-1184)** needs no pull request and no switch. CI builds the
image, then:

```bash
ssh mba@hsb1.lan sudo container-version put pixdcon2-edge TAG@sha256:DIGEST # about half a minute
ssh mba@hsb1.lan sudo container-version back pixdcon2-edge                  # the version before; --with-data also takes its data
ssh mba@hsb1.lan sudo container-version list
```

The command takes only newer images of the same repository, copies the data, replaces
only this container and asks whether it is well. Otherwise the version and the data
from before come back by themselves. Exit code 0: it runs, 2: nothing changed, 3: the
version from before runs again, 4: somebody must look. Which version runs stands in
`/var/lib/container-versions/hsb1.json`, with a log beside it and the copies under
`data/`; all of it is in the backup, except the log. Nobody edits these files by hand.
`container-versions-check.timer` compares them with what runs every 15 minutes, and
repairs a change that a crash cut off. The image in `docker/compose-spec.nix` only
counts on a host without this record.

**OPS-782 — funkeykid scene, final split:** the dual-mount transition is over.
pixdcon2-edge mounts
`/home/mba/docker/mounts/funkeykid-scene` at `/data/scenes/funkeykid:ro` and
`/home/mba/docker/mounts/funkeykid/images` at `/data/scenes/funkeykid/images:ro`,
after the parent scenes bind. The nested mountpoints must already exist on the
host: `/home/mba/docker/mounts/pixdcon/scenes/funkeykid/` and
`/home/mba/docker/mounts/funkeykid-scene/images/`. The scene config path is
`/data/scenes/funkeykid/funkeykid.js`; only the new scene and images binds remain,
alongside the existing data, scenes, state and generated-scenes binds. The old
`/app/assets/pixoo/funkeykid` images bind is removed.
Rollback restores the previous system generation, or adds the old
`/home/mba/docker/mounts/funkeykid/images:/app/assets/pixoo/funkeykid:ro` bind back
before using the old scene config path and matching image.
The historical repo copy `docker/mounts/pixdcon/config.json` is removed; nothing
deployed it. Live v2 configuration remains in `~/docker/mounts/pixdcon2-edge/`.
The funkeykid container never mounts `funkeykid-scene`: its writable app data
must not let it place code that pixdcon2-edge executes.

**MAC-OPS retirement sequence (operator only):** first finish the code review
and normal release checks. No switch may precede successful retirement.
Do not save settings in the web UI during retirement. Cache sudo authorization
on hsb1 first; the tool uses `sudo -n` and never prompts.

1. On hsb1, record the exact previous system path with
   `readlink -f /run/current-system` in the deployment record. Retain it for rollback.
2. From the reviewed nixcfg checkout on a workstation, inspect status, then retire:

   ```bash
   ssh mba@hsb1.lan 'bash -s' -- status < hosts/hsb1/bin/pixdcon-handover.sh
   ssh mba@hsb1.lan 'bash -s' -- retire < hosts/hsb1/bin/pixdcon-handover.sh
   ```

   `retire` requires v1 running on :8080 with an empty effective `/api/config`
   device list and no render loops in `/api/status`, and v2 on :8082 driving
   every configured device. It refuses shadow output, offline/disabled devices,
   invalid config, pending namespace restart, missing or ambiguous API evidence.
   It backs up the complete v2 config to a unique UTC-timestamped
   `/home/mba/backups/pixdcon/pixd117-*/config.json` (root-owned, 0600, directory
   0700), with original uid/gid/mode and digest in protected metadata. Record
   the printed backup directory. It then stops v1 and runs
   `docker update --restart=no pixdcon` to prevent Docker's restart policy
   reviving it at reboot. It atomically sets
   `mqtt.statusBaseTopic = mqtt.baseTopic` in v2's config with the original
   owner/mode, and restarts v2. JSON is validated before replacement. It polls
   for up to 90 seconds (plus one bounded HTTP pass) for transition ended and
   all configured devices driving, in play mode with an active scene.
   A failure exits nonzero and prints recovery.

3. Only after `retired=yes transition=ended all_devices=driving`, perform the
   normal reviewed nixcfg update and `just switch` ON hsb1. This moves v2 to
   :8080 and removes v1. Switch straight after retirement: the old compose
   specification can still start or recreate v1 during a weekly compose run,
   despite its disabled Docker restart policy. Preserve the existing per-device
   output settings.
4. Re-run `status` through the reviewed tool. Require `v1_container=absent`,
   `v2_api_port=8080 transition=ended`, `retirement_verified=yes`, and each
   device's resolved output `drive`. Check the saved bookmark and HostDash
   HTTP result under key `pixdcon` for container `pixdcon2-edge`, then confirm
   the physical displays.

`status` makes no changes and prints only container state, MQTT status topic,
device count/names/output, and interlock/verification state. It discovers the
v2 API on :8082 or :8080 without reading secrets or container environments.
Unavailable API evidence prints `retirement_verified=no`; this is not a pass.
The historical script filename is retained; `handover <device>` and the old
per-device `rollback <device>` no longer exist.

**Rollback of retirement:** before the switch, run:

```bash
ssh mba@hsb1.lan 'bash -s' -- rollback < hosts/hsb1/bin/pixdcon-handover.sh
```

This restores the newest complete PIXD-117 backup atomically with its original
uid/gid/mode, then **restarts v2 first**
(`docker restart --time 10 pixdcon2-edge`), so it starts with the transition on.
It restores v1's restart policy (`docker update --restart=unless-stopped pixdcon`),
then restarts running v1 (`docker restart pixdcon`) or starts stopped v1
(`docker start pixdcon`). v1 must publish its empty retained device list last:
the previous v2 process flushes its own full list to the same retained topic
on shutdown. Starting v1 before restarting v2 can leave every display in shadow.

Rollback polls v2's API for up to 90 seconds (plus one bounded HTTP pass).
Success requires transition on, a known empty v1 device list received on the
current MQTT connection, and every configured device resolved to drive,
healthy and playing an active scene. Require
`rollback=verified transition=on v1_list=current_empty all_devices=driving playback=active`.
An unavailable API or failed proof exits nonzero with the exact workstation
retry command; recovery remains incomplete until the proof passes. An optional
backup directory after `rollback` selects the backup printed by a failed `retire`.
No v1 data is changed: its device list remains empty and displays stay assigned
to v2. This restores the transition/port arrangement, not per-device ownership to v1.

After the switch, restore v1's archived files first (OPS-830): the
pre-PIXD-117 generation bind-mounts `~/docker/mounts/pixdcon/config.json` as a
file, and a generation rollback cannot bring it back. On hsb1:

```bash
tar -xzf ~/docker/mounts/pixdcon-v1-leftovers-20261202.tar.gz -C ~/docker/mounts/pixdcon
```

Then **restore the recorded pre-PIXD-117 system generation**
on hsb1 (replace `<recorded-system-path>` with the saved closure):

```bash
sudo nix-env -p /nix/var/nix/profiles/system --set <recorded-system-path>
sudo <recorded-system-path>/bin/switch-to-configuration switch
```

Setting the system profile before activation makes the rollback survive reboot;
activation alone leaves the profile pointing at the retired generation. This
restores v1's service and moves v2 back to :8082. Then run the workstation
`rollback` command above and require its verified result; **then revert the PR
on main** before the next deploy, so `just switch` cannot re-apply retirement.
The tool refuses rollback while the rendered compose still assigns :8080 to
v2, or v1's container is absent, preventing a port collision. It can restore
and restart with an initially unavailable API, but must obtain API proof to
succeed. Re-running rollback is safe. Keep the reviewed workstation checkout
available while rolling the system generation back; stream its tool over SSH
as above because hsb1's old checkout may contain the per-device tool.

v2's `/home/mba/docker/mounts/pixdcon2-edge` directory is mounted at `/data` so
config saves can replace `config.json` atomically. v1's `scenes` and
`generated-scenes`, plus funkeykid images, remain read-only, except
`scenes/pixoo/.state` (read-write: home3's boiler history). The existing
`/run/agenix/hsb1-pixdcon-env` is retained; its revision label recreates v2
after secret rotation. No secret changes are part of retirement. The image
stays pinned by digest and updated through a PR.

The v1 shadow seed and its ordering dependency are removed. Re-seeding from
v1's now-empty config would produce no usable devices and re-enable the
transition. Recover a missing v2 config from its protected backup; when staying
on the retired generation, restore it atomically and set statusBaseTopic to
baseTopic before restarting v2. Do not start v1 while v2 owns :8080.

### View All Containers

```bash
ssh mba@192.168.1.101 "docker ps -a"
```

### Restart a Container

```bash
ssh mba@192.168.1.101 "docker restart nodered"
ssh mba@192.168.1.101 "docker restart mosquitto"
ssh mba@192.168.1.101 "docker restart zigbee2mqtt"
```

### View Container Logs

```bash
ssh mba@192.168.1.101 "docker logs -f nodered --tail 100"
ssh mba@192.168.1.101 "docker logs -f mosquitto --tail 100"
```

### Restart All Docker Services

This deliberately interrupts all 18 services. Use the closure-pinned compose file and the repository directory only to resolve retained relative paths; never run Compose from `~/docker`:

```bash
ssh mba@hsb1.lan \
  "sudo docker compose -p docker -f /etc/compose/hsb1/docker-compose.yml \
  --project-directory /home/mba/Code/nixcfg/hosts/hsb1/docker restart"
```

To converge the declarative specification without restarting healthy unchanged containers, use `sudo systemctl restart compose-hsb1.service`. That unit runs `up -d --remove-orphans` and force-recreates only `hsb1-home` after the main reconcile.

---

## Media & Time Machine Storage

Two external USB ZFS pools, both on hsb1, both imported best-effort at boot
(`boot.zfs.extraPools` in `media-pool.nix` — an absent/asleep drive never
blocks `nixos-rebuild switch`). Config lives in `hosts/hsb1/media-pool.nix`,
`tm-pool.nix`, `tm-samba.nix`.

### `media` pool (4TB drive) — Plex library

Pool root mounted `/srv/media`, with one dataset per library:
`Movies`, `Videos`, `Fotos`, `Audio`, `Games`, `E-Books`. Pool-wide:
`compression=lz4`, `recordsize=1M` (large sequential media files),
`atime=off`, `copies=1`.

`copies=1` is deliberate. ZFS checksums still **detect** bit-rot; the second
copy of the non-movie folders lives on the archived 2026-06 backup disk, and
Movies are re-rippable. `copies=2` would only guard against localised rot on
an otherwise-healthy disk — it is no defence against whole-disk failure, since
both copies sit on the same drive. Detection + an offline copy beats it.
This makes the monthly scrub load-bearing: it is what turns "ZFS has
checksums" into an actual guarantee.

Plex reads it read-only (`compose-spec.nix` plex service,
`/srv/media:/media:ro`) — this replaced the previous Fritz!Box CIFS source
(`/mnt/fritzbox-media`, still declared in `configuration.nix` but no longer
mounted into Plex; safe to re-add as a second library path later if wanted).

> ⚠️ Never repoint Plex at an **empty** `/srv/media`. It will scan, mark every
> item missing, and — with "empty trash after every scan" — purge the library,
> taking watch history, ratings and collections with it.

```bash
# Pool health
ssh mba@192.168.1.101 "zpool status media"
ssh mba@192.168.1.101 "zfs list media"

# Trigger a Plex library rescan after adding files
ssh mba@192.168.1.101 "docker exec plex curl -s 'http://localhost:32400/library/sections/all/refresh'"
```

### `tm` pool (6TB drive) — Time Machine target

Two datasets, `tm/markus` and `tm/mailina`, each with **two caps** (OPS-226,
after "Das Backup-Volume ist voll" on 2026-09-22):

| dataset      | refquota (above Samba `max size`, above the image) | quota (hard, incl. snapshots)                                                    |
| ------------ | -------------------------------------------------- | -------------------------------------------------------------------------------- |
| `tm/markus`  | 3640G (Samba `3600G`, image `3350G`)               | 3700G (live 4330G until two held snapshots are gone and less than 3300G is used) |
| `tm/mailina` | 1500G (Samba `1460G`, image `1200G`)               | 1600G                                                                            |

**Sizing rule (OPS-228): TM's cap ≥ 2× the Mac's data.** TM never deletes the
latest backup and now and then insists on a full re-copy (interrupted session,
periodic verification); a 1.6T Mac on a 2.2T cap then needs 1.6T free next to
a 1.5T latest backup → "Backup-Volume ist voll" (2026-09-22 15:42, after the
OPS-226 fix). mbp2607 ≈ 1.6T → 3350G image; mbp2606 up to 0.6T → 1200G image (OPS-1166, OPS-1181). If a Mac's
data grows past half its cap, resize (tm-caps.nix) or the message returns.

**The limit that counts is inside the image (OPS-1181, 2027-01-02).** Samba
counts band files, and a deleted backup hardly ever empties a whole band: the
reported room stays small and Time Machine deletes one backup after the other
(2026-12-29: all but the newest). So the APFS container inside each sparsebundle
ends at `imageG`, at least 250G below Samba's cap; Time Machine then goes by the
free room inside, which rises with each deleted backup. It is set once on the Mac
(command in `tm-caps.nix`). When a backup is started anew (a new sparsebundle),
it is missing and has to be set again. To look: `diskutil apfs list` on the Mac
while a backup runs, "Capacity Ceiling" of the container "Backups von …".

All numbers live in `hosts/hsb1/tm-caps.nix`; `tm-pool.nix` asserts at eval
time that the image ends ≥ 250G under Samba's cap and that cap sits ≥ 32G under
the refquota. So Time Machine thins its own old backups before Samba or ZFS can
refuse a write (it fills the image by design — `referenced` near `imageG` is
normal). What the quota has above the image is the budget for sanoid's daily snapshots (3 for
`tm/markus`, 7 for `tm/mailina`) of the churning sparsebundle — and because
TM deleting a backup does **not** free
blocks a snapshot still holds, `tm-watch` (every 10 min) prunes this dataset's
`autosnap_*` snapshots itself when the headroom under quota drops below 150G —
oldest first, the newest last and only if still needed, until 400G is free.
That is the layer that keeps "Backup-Volume ist voll" away; the caps alone
cannot, and it has limits (blocks a remaining snapshot still holds stay
allocated; a burst over 150G inside one 10-minute poll still hits ENOSPC).
Both ZFS caps are **imperative**, not disko-declared — changing
a number in `tm-caps.nix` requires the matching live command:

```bash
# a cap that is RAISED: before the switch; a cap that is LOWERED: after it (order below)
ssh mba@192.168.1.101 "sudo zfs set refquota=1500G quota=1600G tm/mailina"
ssh mba@192.168.1.101 "sudo zfs set refquota=3640G tm/markus"
# NOT YET (2027-01-02): first the two held snapshots must be gone AND `zfs list tm/markus` must show less than 3300G used
# ssh mba@192.168.1.101 "sudo zfs set quota=3700G tm/markus"
```

`tm-watch.timer` (10 min, Telegram, two-run confirmation) pages when the live
caps differ from `tm-caps.nix`, it had to prune on two consecutive runs, pruning
fails, headroom stays under 150G with nothing left to prune, the pool passes
85 %, smbd has no process, or a Mac's last **completed** backup
(from `com.apple.TimeMachine.SnapshotHistory.plist` inside its bundle) is older
than 5 days. Snapshot-held space over half the budget with less than 400G left
under quota is journal-only (`journalctl -u tm-watch`): normal bundle churn
needs no owner action (OPS-560, 2026-11-04). `pruned`/`prune`/`headroom` remain
the paging signals for real capacity trouble. On upgrade, tm-watch silently
retires old `snapshots` alert state, including queued transitions, so it sends
no recovery message for the retired signal.

**Changing caps / deploying a cap change** — order matters, or TM sees more
space than ZFS grants:

1. Record: `zfs get -p referenced,refquota,quota,usedbysnapshots tm/markus tm/mailina`.
2. Preconditions for LOWERING a cap: `referenced` must be at least 100G under
   the new refquota and `referenced + usedbysnapshots` at least 150G under the
   new quota (prune sanoid snapshots first if not: `zfs destroy tm/<user>@autosnap_<oldest>`);
   a cap you only raise needs no precondition.
3. Quiesce: no backup running on either Mac (`tmutil status` → `Running = 0`,
   or wait), so Samba's restart does not interrupt a write.
4. `zfs set …` for every cap that is raised, then switch hsb1 (Samba restarts
   with the new `max size`).
5. `zfs set …` for every cap that is lowered, after checking step 2 again.
6. Fresh witness run, not a stale one: `systemctl start tm-watch.service && journalctl -u tm-watch -n 5`
   → `tm-watch: 0 problem(s) after maintenance` and `ok — 0 active problem(s)`.
7. Verify what the Macs see, over a fresh SMB session: on a Mac
   `tmutil startbackup` and wait for it to complete (`tmutil status`; not
   `tmutil latestbackup`, see the hang below), then on hsb1 `sudo python3 -c 'import plistlib;print(plistlib.load(open("/srv/tm/markus/mbp2607.sparsebundle/com.apple.TimeMachine.SnapshotHistory.plist","rb"))["Snapshots"][-1])'`
   shows a completion date after the switch. Both Macs; for mbp2606 the file is
   `/srv/tm/mailina/mbp2606.sparsebundle/com.apple.TimeMachine.SnapshotHistory.plist`.
8. Measure one full backup of each Mac from its own log, without mounting the
   backup: `/usr/bin/log show --last 6h --info --predicate 'process == "backupd"' | grep 'Total Items in Backup'`.
   The value after `p:` (used on disk, in GB of 10^9 bytes) must stay under half the limit (mbp2607 1798, mbp2606 644: half the image); if not,
   raise that cap or exclude more. (2026-12-28: 1.03 TB and 381 GB.)

**Every backup of a Mac fails within a second, `BACKUP_FAILED_DISCONNECTED_NETWORK (26)`, "no volume mounted at this path"** — first rule out hsb1: the other Mac backs up, `systemctl is-active samba-smbd` says active, and the Mac reaches hsb1. Then the Mac's own `backupd` hangs on a mount that is gone (OPS-1166, 2026-12-28, mbp2606: no backup from 03:54 to 11:26). Suspected trigger: `tmutil listbackups` mounted the backup for browsing, and a minute later the running backup was stopped. `tmutil startbackup` did not help, and `backupd` stayed alive after a plain `killall`. With `Running = 0` in `tmutil status`: `sudo killall -9 backupd` on the Mac; macOS starts it again by itself. Then `tmutil startbackup`, check that `tmutil status` reaches `Copying`, and later that the backup finished. Scripts that stop backups must not call `tmutil listbackups` or `tmutil latestbackup`; the dates of the finished backups are also in the settings: `defaults read /Library/Preferences/com.apple.TimeMachine Destinations`, block `SnapshotDates`.

**Backup aborts mid-copy, TM prefs show `RESULT = 80` and a random path in `MessageParameters`** — errno 80 is EAUTH: backupd reconnected and macOS's NetAuthSysAgent did not recognise the server (non-interactive credential lookup fails for an "unknown" address). hsb1 runs without IPv6 privacy addresses for exactly this reason (2026-09-23); check `ip -6 addr show enp3s0f0` has no `temporary` entries and `dns-sd -G v4v6 hsb1.local.` on the Mac returns 192.168.1.101 plus the one stable EUI-64 address. Do **not** switch avahi to IPv4-only: Home Assistant's own mDNS stack makes avahi's IPv4 announcements unreliable and the Macs then cannot find `_adisk`/`_smb` at all (`RESULT = 18`, `FindingBackupVol` → idle, no SMB connection). Mac-side alternative: add the address/name to `/private/var/root/Library/Group Containers/group.com.apple.NetworkAuthorization.ServerMarkers/serverMarkers.plist` (root).

**"Backup-Volume ist voll" anyway?** `zfs get -p referenced,refquota,quota,usedbysnapshots tm/<user>` and `journalctl -u tm-watch -n 20` (it says what it pruned and why it could not). If `referenced + usedbysnapshots ≈ quota`, raise `quota` (`sudo zfs set quota=<bigger> tm/<user>`, pool free permitting, then tm-caps.nix). If `referenced ≈ refquota` and TM still complains, TM failed to thin (usually one backup left that is bigger than the cap) — raise refquota **and** `maxSizeG` in tm-caps.nix together, switch, `zfs set`.

Samba (`tm-samba.nix`) exposes each dataset as its own share
(`tm-markus`, `tm-mailina`) via `vfs_fruit`, discoverable natively in each
Mac's System Settings → Time Machine (Avahi mDNS, no manual `smb://` entry
needed). Credentials: `hsb1-tm-smb-env` (see Secrets Inventory below).

```bash
# Pool + cap health
ssh mba@192.168.1.101 "zpool status tm"
ssh mba@192.168.1.101 "zfs get -o name,property,value referenced,refquota,quota,usedbysnapshots,available tm/markus tm/mailina"
ssh mba@192.168.1.101 "systemctl list-timers tm-watch.timer; journalctl -u tm-watch -n 3"

# Snapshot retention (sanoid — daily, 7-day)
ssh mba@192.168.1.101 "systemctl status sanoid.timer"
ssh mba@192.168.1.101 "zfs list -t snapshot -r tm"

# Confirm shares are visible
ssh mba@192.168.1.101 "smbclient -L localhost -U markus"
```

**Setup was imperative, one-time, outside of disko** (both pools are
external/removable drives, not the boot disk) — see the header comments in
`media-pool.nix` / `tm-pool.nix` for the exact `zpool create` / `zfs create`
/ `zfs set quota` commands used, if the pool ever needs rebuilding.

---

## fritz-tripwire (Diagnostic Snapshot for Fritz Mesh)

Captures TR-064 state of all 5 Fritz devices when one fails. Triggered by webhook from the existing Uptime Kuma on hsb0. Built to catch the ~weekly Fritz repeater hang we can't otherwise reproduce.

### Architecture

- **Probe**: Uptime Kuma on `hsb0:3001` runs ICMP monitors against `192.168.1.5–9` every 60s.
- **Trigger**: On a `down` event (3 retries failed), Kuma POSTs a JSON webhook to `http://hsb1.lan:9000/hooks/fritz-down`.
- **Capture**: `fritz-tripwire` container (this host) runs `run.sh`, which writes a timestamped snapshot to `~/docker/mounts/fritz-tripwire/incidents/fritz-<ip>-<ts>/`.

### Snapshot contents

| File                        | Source                                                      |
| --------------------------- | ----------------------------------------------------------- |
| `meta.json`                 | trigger context (ip, monitor name, msg, timestamp)          |
| `tcp-<ip>.txt`              | TCP probe to ports 80, 443, 49000 for each of the 5 devices |
| `tr064-deviceinfo-<ip>.xml` | TR-064 `GetInfo` — uptime, fw version                       |
| `tr064-devicelog-<ip>.xml`  | TR-064 `GetDeviceLog` — device-side event buffer            |

### Kuma setup (one-time, on hsb0)

1. Open http://hsb0.lan:3001
2. Add 5 **Ping** monitors, interval 60s, retries 3:
   - `Fritz .5 (fb7530)` → 192.168.1.5
   - `Fritz .6 (wz-repeater)` → 192.168.1.6
   - `Fritz .7 (bz-repeater)` → 192.168.1.7
   - `Fritz .8 (dt-repeater)` → 192.168.1.8
   - `Fritz .9 (kr-repeater)` → 192.168.1.9
3. Add Notification: type **Webhook**, POST URL `http://hsb1.lan:9000/hooks/fritz-down`, Body Format **Custom**, body:
   ```json
   {
     "ip": "{{ monitor.hostname }}",
     "monitor": "{{ monitor.name }}",
     "msg": "{{ msg }}"
   }
   ```
   Apply on Down: ON · Apply on Up: OFF.
4. Attach the notification to all 5 monitors.

### Test the wiring

```bash
ssh mba@hsb1.lan "curl -sX POST -H 'Content-Type: application/json' \
  -d '{\"ip\":\"192.168.1.7\",\"monitor\":\"manual-test\",\"msg\":\"test\"}' \
  http://localhost:9000/hooks/fritz-down"
# then check the newest incident dir:
ssh mba@hsb1.lan "ls -t ~/docker/mounts/fritz-tripwire/incidents/ | head -1"
```

### Reading a snapshot

```bash
ssh mba@hsb1.lan "cd ~/docker/mounts/fritz-tripwire/incidents/<dir> && \
  cat meta.json && \
  for f in tcp-*.txt; do echo --- \$f; cat \$f; done && \
  for f in tr064-deviceinfo-*.xml; do echo --- \$f; \
    grep -oE '<New(UpTime|SoftwareVersion)>[^<]*</New[A-Za-z]+>' \$f; done"
```

`NewUpTime` on the victim device tells you whether it self-rebooted (low) or was wedged for a long time without rebooting (high).

### Credentials

TR-064 credentials materialize from agenix at `/run/agenix/hsb1-fritz-tripwire-env` (bind-mounted read-only).

---

## Troubleshooting

### Node-RED Not Accessible

```bash
ssh mba@192.168.1.101
docker ps | grep nodered
docker logs nodered --tail 50
docker restart nodered
```

### FLIRC / IR bridge (remote dead)

The FLIRC is back on hsb1 (since 2026-06-05); `ir-bridge.service` drives the Sony TV + HA (`hosts/hsb1/ir-bridge.nix`). `ir-bridge-watch.timer` (OPS-223) pages Telegram when the FLIRC node is missing, the unit is down, or the TV's Sony API answers 404/5xx.

1. **Bridge active but deaf** — `ls /dev/input/by-id/ | grep flirc` empty and the journal repeats `FLIRC … unavailable — retrying in 30s`: the stick failed USB enumeration (`journalctl -k | grep 'usb 1-2.1.4'` shows `error -62` / `-110`, OPS-222). Replug it; the bridge reopens it within 30 s, no restart needed.
2. **Keys logged but `IRCC … failed: HTTP 404`** — the TV's REST API is down while the TV is otherwise reachable (2026-09-21, ~69 days TV uptime). Restart the TV (hold power on the remote → Restart, or mains). Verify: `curl -s -H 'Content-Type: application/json' -d '{"method":"getPowerStatus","id":50,"params":[],"version":"1.0"}' http://192.168.1.137/sony/system` → `{"result":[{"status":"active"}],…}`; `{"error":[404,…]}` means still down.
3. **`IRCC <key> failed: HTTP 500`** — that key's code is wrong for this TV. Codes come from the TV's own `system.getRemoteControllerInfo` table (OPS-225); never from a generic list.

Full design + button map: PPM Knowledge `ir-sony-tv-bridge-hsb1` (NIX).

### Zigbee Devices Not Responding

1. Check Zigbee2MQTT: `docker logs zigbee2mqtt --tail 50`
2. Check USB device: `lsusb`
3. Restart container: `docker restart zigbee2mqtt`

### MQTT Connection Issues

```bash
ssh mba@192.168.1.101
docker logs mosquitto --tail 50
# Test MQTT locally (requires auth - see SECRETS.md for password)
docker exec mosquitto mosquitto_sub -h localhost -u smarthome -P '<password>' -t '#' -v -C 5
```

### Zigbee Devices Unresponsive in HA (but work in Z2M)

**Symptom:** Devices show "unresponsive" in Apple Home / HA, but work fine in Zigbee2MQTT UI. HA entities show "This entity is no longer being provided by the mqtt integration."

**Root Cause:** Home Assistant lost connection to MQTT broker.

**Diagnosis:**

```bash
# Check if HA can reach MQTT broker
docker exec homeassistant sh -c 'nc -zv localhost 1883'

# Check HA logs for MQTT errors
docker logs homeassistant 2>&1 | grep -iE 'mqtt.*not.*connected|broker'

# Verify Z2M is publishing discovery (should show config messages)
docker exec mosquitto mosquitto_sub -h localhost -u smarthome -P '<password>' \
  -t 'homeassistant/+/+/+/config' -v -C 3
```

**Common Causes:**

1. **Hostname change** — HA MQTT broker configured with old hostname (e.g., `miniserver24` → `hsb1`)
2. **Container restart** — MQTT client failed to reconnect

**Fix:**

1. Go to HA: Settings → Devices & Services → MQTT → Configure
2. Change broker to `localhost` (preferred) or `192.168.1.101`
3. Save — entities should recover automatically

**Prevention:** Always use `localhost` for MQTT broker in HA (not hostnames). Z2M already uses IP (`192.168.1.101`) which is correct.

### Awattar Price Chart Broken ("Strompreis Unknown" / chart stuck "Loading…")

**Symptom:** Dashboard "Awattar" tile (`sensor.current_power_price`) shows `Unknown`; the apexcharts price chart shows "Loading…".

**Root cause:** The `epex_spot` HACS integration (mampfes/ha_epex_spot) **v4** retired the `Price`/`Net Price` sensors. `sensor.epex_spot_data_price` (+ `_net_price`) now report `unavailable` and lose their `data` forecast attribute; the widgets still referenced that dead sensor. (First broke 2026-06-02; the integration itself is fine — `_market_price`/`_total_price` keep updating hourly.)

**Live price sensors (v4)** — both expose `attributes.data` = hourly array `[{start_time, end_time, price_per_kwh}]`:

- `sensor.epex_spot_data_market_price` — raw EPEX spot price
- `sensor.epex_spot_data_total_price` — all-in (spot + grid fees/taxes per config) ← **in use since 2026-06-06**

**Fix (pure repoint, no logic change):**

```bash
cd ~/docker/mounts/homeassistant
ts=$(date +%Y%m%d%H%M%S)
cp configuration.yaml configuration.yaml.bak.$ts
cp .storage/lovelace.dashboard_main .storage/lovelace.dashboard_main.bak.$ts
# 1) template sensor current_power_price
sed -i "s/'sensor\.epex_spot_data_price'/'sensor.epex_spot_data_total_price'/" configuration.yaml
# 2) apexcharts series entity (data_generator keys start_time/price_per_kwh unchanged)
sed -i 's/"sensor\.epex_spot_data_price"/"sensor.epex_spot_data_total_price"/' .storage/lovelace.dashboard_main
# 3) validate
python3 -m json.tool .storage/lovelace.dashboard_main >/dev/null && echo "dashboard JSON ok"
docker exec homeassistant python3 -m homeassistant --script check_config -c /config 2>&1 | grep -iE "error|invalid|fail" || echo "config ok"
# 4) restart (required — dashboard JSON loads only at startup; ~60s)
docker restart homeassistant
```

**Future-proofing:** HACS can update epex*spot, so a future major version may rename sensors again. If the chart breaks after an update, re-check which `sensor.epex_spot_data*`still carries`attributes.data` and repoint.

**Reading live HA state without an API token** (recorder DB, read-only):

```bash
docker exec -i homeassistant python3 - <<'PY'
import sqlite3
c=sqlite3.connect("file:/config/home-assistant_v2.db?mode=ro",uri=True)
for e in ("sensor.current_power_price","sensor.epex_spot_data_total_price"):
    r=c.execute("SELECT s.state FROM states s JOIN states_meta m ON s.metadata_id=m.metadata_id WHERE m.entity_id=? ORDER BY s.last_updated_ts DESC LIMIT 1",(e,)).fetchone()
    print(e, "=", r and r[0])
PY
```

> Large attributes (the `data` forecast array) are excluded from the recorder — use Developer Tools → States to inspect those. Full write-up: PPM NIX knowledge `hsb1-awattar-epex-spot-price`.

### UPS Monitoring

```bash
ssh mba@192.168.1.101 "apcaccess status"
```

---

## 🔴 Critical Known Issues (Gotchas)

### PAM/SSH Lockout (Restic Wrapper Bug)

**Symptom:** SSH access denied for all users, including with correct keys.
**Root Cause:** If `security.wrappers.restic.capabilities` is defined in multiple places (e.g., `common.nix` and `hokage`), the string can become duplicated (e.g., `cap_dac_read_search=+ep,cap_dac_read_search=+ep`).
**Impact:** `setcap` fails, `suid-sgid-wrappers.service` fails, `/run/wrappers/bin/unix_chkpwd` is NOT created. PAM fails to verify passwords/accounts.
**Fix:** Always use `lib.mkForce` for restic capabilities in `modules/common.nix`.
**Verification:** `ls -la /run/wrappers/bin/unix_chkpwd` must exist.

### Kiosk Autologin Failure

**Symptom:** OpenBox/LightDM login screen appears instead of VLC kiosk.
**Cause:** Display manager sometimes starts before user sessions are fully configured after a rebuild.
**Fix:** `sudo systemctl restart display-manager.service`.

### Kiosk Babycam Control Cut-over (OPS-558)

After the reviewed NixOS switch, re-run the Home Manager autostart in the kiosk
session, or let `babycam-watchdog` perform its usual heal. The launcher kills both
its marked VLC and a legacy kiosk VLC carrying the old password flag, then
creates a fresh random control password and generated `vlcrc` in
`/run/user/1001/kiosk-vlc/` (directory 0700, files 0600). Expect a brief playback
interruption. Until this restart, the old VLC still exposes its password and LAN
listener; switching the units alone does not complete the cut-over.

Avoid manually rerunning autostart during a watchdog heal: overlapping launches
can overwrite the shared runtime credentials and contend for port 4212.

The generated config preserves the nine former non-default VLC settings,
including the monitor's equalizer/compressor loudness. It binds telnet to
`127.0.0.1:4212` only. All control consumers read `telnet-password` afresh; they no
longer use the Tapo credential. Missing credentials cause volume commands to be
skipped after recording intent, and the watchdog treats missing telnet access as
unhealthy. Keep `/var/lib/babycam-watchdog/desired-volume` intact, especially an
intentional mute, and check actual volume/audio after the restart.

MQTT credentials are written with umask 077 to per-unit options files under
`/run/mqtt-volume-control/` and `/run/babycam-watchdog-mqtt/` (directories 0700).
The watchdog's options file exists only during its oneshot run. Never print
these files or either VLC runtime file, and never dump process argv. Use T07's
PID-only checks and inspect the listener without process details:

```bash
ss -H -ltn 'sport = :4212'
# Required: 127.0.0.1:4212 only; no 0.0.0.0, *, [::] or other address.
sudo bash ~/Code/nixcfg/hosts/hsb1/tests/T07-kiosk-services.sh
```

---

## Emergency Recovery

### Emergency login `sos` (OPS-1090)

User `sos` gets in with a password and becomes root with `sudo`. It needs no SSH key, no fish, no Home
Manager and no `/home`. Active once `nixcfg.emergencyLogin.enable = true` is switched on this host.
The password is in 1Password, item **`sos hsb1`**, and on this host only. SSH accepts it from the
tailnet and this house's LAN, never from the internet.

No such item, or `sos` refused: `mba` with its old password, 1Password **`hsb1`**, on the console only.

**Getting in, in this order**

1. Key login as usual: `ssh mba@100.64.0.7`.
2. Password login, then `sudo -s` (not `sudo -i`, root's login shell is fish):

   ```bash
   ssh -o PreferredAuthentications=password sos@100.64.0.7   # tailnet
   ssh -o PreferredAuthentications=password sos@192.168.1.101   # in the house
   ```

   No Tailscale on your device, but a key: add `-J mba@89.58.63.96:2222`. The password stays on your device.

3. Screen and keyboard on the machine: **Ctrl+Alt+F2** for a login prompt (the kiosk sits on the first screen, Ctrl+Alt+F1 goes back). Type `sos`, the password, then `sudo sh`.
4. `sos` refused: the same with `mba` and its old password (1Password `hsb1`), here on the console.
5. No prompt, both refused or `sudo` broken: restart and choose an older generation in the boot menu.
   Generations from before `sos` know only `mba`.
6. Does not boot: NixOS ISO on a USB stick.

**Upkeep**

| What                       | How                                                                                                                                                                                                                                                                                         |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Test now                   | `sudo systemctl start emergency-login-test` (no output means it works; reasons: `journalctl -u emergency-login-test`)                                                                                                                                                                       |
| Scheduled test             | every day 09:00, `emergency-login-daily`. csb0 sends a Telegram message if a run failed or is missing, but only from the day the login is on there as well, as the last host. Until then read it once a day: `nc 100.64.0.7 9108`, the first number is the last success (`date -d @NUMBER`) |
| Save the copy in 1Password | `scripts/emergency-login-1password.sh hsb1` in the private `ops` repo. The host counts as done only after it printed `identical`                                                                                                                                                            |
| New password               | `sudo emergency-login new-password`, then save the copy again. Also after a clean reinstall                                                                                                                                                                                                 |
| Rollback                   | an older generation removes `sos`; the next switch brings it back with the same password                                                                                                                                                                                                    |

Read `/var/emergency-login` only through these commands; never print it.

### Docker Compose Location

```bash
# Declarative source (edit here, through the normal PR path)
~/Code/nixcfg/hosts/hsb1/docker/compose-spec.nix

# Rendered runtime spec (read-only nix-store symlink; never hand-edit)
/etc/compose/hsb1/docker-compose.yml
```

### Restore from Generation

```bash
# List available generations
sudo nix-env --list-generations -p /nix/var/nix/profiles/system

# Switch to specific generation
sudo nix-env --switch-generation N -p /nix/var/nix/profiles/system
sudo /nix/var/nix/profiles/system/bin/switch-to-configuration switch
```

### Restore from Backup (Restic/Hetzner)

`restic-cron-hetzner` backs up four read-only roots daily at 01:30 to Hetzner
StorageBox. Snapshot paths are `/backup/etc`, `/backup/var/lib`, `/backup/home`
and `/backup/root`. Snapshots before OPS-1055 lack `/backup/var/lib`. The new
root includes `baustellenspiel`, `funkeykid-sounds`, `child-keyboard-sounds`,
DynamicUser state under `private/` and the nested `docker/volumes` dataset.
`/srv` remains outside this backup.

The original `/home`, `/root` and `/etc` roots retain their existing filters
for `*/cache/*`, `*.log*` and Aqara desk keys. The broad log pattern also
matches names such as `x.login.json`. Under `/var/lib`, `run_backup.sh` skips
Docker children other than `volumes`, containerd, ncps, ncps-db, systemd
coredumps, Plex Cache and Logs, lowercase cache contents, `*.log`,
`*.log.[0-9]*`, `*.log.gz` and Aqara desk keys.

Recover Home Assistant (including `.storage` and `secrets.yaml`), Zigbee2MQTT
(configuration and coordinator backup) and Node-RED (including `settings.js`,
`flows_cred.json` and `homekit-persist/`) from the encrypted Restic snapshot
under `/backup/home/mba/docker/mounts/`. Restore Node-RED settings and
credentials from the same snapshot so the decryption key matches.

**Host and Plex recovery (OPS-1055)**

Under `/backup/var/lib`, Restic excludes `nixcfg-secrets-access`, `tailscale`,
`systemd/credential.secret` and `samba/private`. Activation restores the
nixcfg-secrets deploy key and reseeds Samba from agenix. Let systemd regenerate
its credential key and reauthenticate Tailscale. Re-claim Plex after restore
because the excluded `Preferences.xml` contains `PlexOnlineToken`. Plex databases,
`Media/` and `Metadata/` remain in the snapshot.

Compose recreates the backup container at switch for the new mount.
Check the first snapshot for both `/backup/var/lib/private` and
`/backup/var/lib/docker/volumes`. Exit 3 means Restic saved a partial snapshot.
Pharos records a warning and advances the success time. A failed repository
check still takes precedence. Review affected paths privately in the container log.
The backup script writes Restic's `error:` and `warning:` lines to container
stdout on exit 3 and `Fatal:` and `error:` lines on other failures. Email
and Pharos show summaries only.

After pulling or reverting a change to `run_backup.sh`, `run_check.sh`,
`run_cleanup.sh`, `start_cron.sh` or `ssh_known_hosts`, run `just switch`
outside active Restic jobs. Git can replace a file while the container
still sees the old inode. The changed `ops.restic-binds-sha256` label
makes Compose recreate `restic-cron-hetzner` automatically. Supervisor
settings are baked into the image. For `supervisor_restic.ini` changes,
rebuild the image and recreate the container.

**1. List available snapshots:**

```bash
# On hsb1, enter the restic container
docker exec -it restic-cron-hetzner sh

# List snapshots (inside container)
restic snapshots
```

**2. Restore specific files/directories:**

```bash
# Inside the container, stage a selected directory away from live data.
restic restore SNAPSHOT_ID --target /tmp/restore --include /backup/var/lib/baustellenspiel
```

**3. Verify the staged data before recovery**

Inspect `/tmp/restore/backup/var/lib/baustellenspiel` inside the container.
Copy the verified files out before recreating the container. Stop the owning
service and preserve the current data before replacing files on the host.

**Backup repository location:**

- Hetzner StorageBox — SSH key + repo password now via agenix (`/run/agenix/hsb1-restic-ssh-key`, `/run/agenix/hsb1-restic-env`); also in 1Password
- Repository password: `RESTIC_PASSWORD` in `/run/agenix/hsb1-restic-env` (or 1Password)

---

## Local home configuration history (OPS-158)

The OPS-158 pause is **lifted in configuration** on 2026-11-29 after Markus's
decision: `historyPaused = false` restores automatic history triggers on the
next approved switch. The dead Node-RED node containing the literal credential
was deleted, and the narrow entity-id exception below handles the HA false
positive. After switching hsb1 through its normal approved workflow, start and
verify the first run:

```bash
sudo systemctl start hsb1-home-config.service
sudo journalctl -u hsb1-home-config.service -n 50 --no-pager
git -C /home/mba/home-config log -5 --oneline
```

Confirm the journal reports success and Git has the expected snapshot (or an
unchanged-content result). Configuration alone is not evidence of a live resume.
To pause again, set `historyPaused = true` in `hosts/hsb1/home-config.nix` and
switch through the normal approved workflow. This removes target activation of
the snapshot path/timer, GC timer and freshness-watch timer across switches and
boots. For already active triggers, the operator must also stop
`hsb1-home-config.path`, `hsb1-home-config.timer`, `hsb1-home-config-gc.timer`
and `home-config-watch.timer` with `sudo systemctl stop`; verify they are
inactive. All units remain defined; a paused run can still be started by hand
with `sudo systemctl start hsb1-home-config.service`, with the secret gate enforced.

`hsb1-home-config.service` snapshots approved Node-RED and Home Assistant
configuration into **`/home/mba/home-config`**, a local Git repository with no
remote. It only reads the live directories and never calls Docker or restarts
either service. This is a **history-only bare repository inside `.git/`**;
there are no checked-out snapshot files or shared Git index. Root owns the
repository; the `home-config` group lets `mba` read it. The top directory is
setgid mode **2750** and Git uses `core.sharedRepository=0640`: directories are
2750, metadata/refs 0640 and objects 0440. The group can read history but cannot
write any repository path, including `.git`. New files inherit the reader group,
including after GC; manual verification preserves permissions. Every service Git
directory inherits setgid from the 2750 parent: initialization requests only
0750, so `RestrictSUIDSGID=yes` never sees an explicit setgid mode argument.
Under umask 0027, Git's `0640` shared-directory adjustment finds mode 2750
already correct and skips chmod. Every service Git
command disables hooks and uses `core.fsync=loose-object,reference`, including
reference updates made by GC. Before Git reads local configuration, the service
requires `.git/config` to be a regular root-owned file with mode 0640.
The declarative system Git configuration trusts exactly this root-owned
path so normal history commands work for `mba`. Reconnect after deployment to
pick up the new group membership.

The repository, including `.git`, is inside the existing restic backup set:
`compose-spec.nix` binds `/home:/backup/home:ro`, and
`restic-cron/hetzner/run_backup.sh` backs up `/backup/home` daily at 01:30.
Its cache/log/nightlight-key exclusions do not match this repository. The
restic path is `/backup/home/mba/home-config`; no extra bind or container
recreation is needed for this feature.

The positive allowlist in `hosts/hsb1/home-config-snapshot.py` is:

- `nodered/flows.json`, `nodered/settings.js` (filtered), and optional
  `nodered/package.json`.
- `homeassistant/{configuration,automations,scripts,scenes,customize}.yaml`;
  YAML files under `themes/`, `blueprints/`, and `packages/`, when present.
  Nested directory names and filename stems use ASCII letters, digits, `_`
  and `-`; extensions are `.yaml` or `.yml`. Dotted backup names, hidden
  entries, `!archiv`, and other file types never match. ZIPs, LICENSE files and
  directory symlinks are skipped without opening their contents; only real,
  allowlisted directories are traversed.
- `.storage/core.{area,floor,device,entity,label}_registry`, `.storage/lovelace`,
  `.storage/lovelace_resources`, `.storage/lovelace_dashboards`, and
  `.storage/lovelace.<dashboard>` with the same ASCII dashboard stem rule;
  the reserved `bak` prefix (case-insensitive) is never a dashboard stem.
  Multi-dot names such as `lovelace.dashboard_main.bak.20260101` never match.

Other files are never read or copied: this includes `flows_cred.json`,
`.flows_cred*`, `.config.users.json`, context, `secrets.yaml`, auth/config-entry
storage, databases, logs, cloud/tts data, and backup files. Required inputs are
`flows.json`, `settings.js` and `configuration.yaml`; their absence aborts
without deleting history. Selected file symlinks, hardlinks, non-regular files,
oversized files and malformed JSON also fail closed.

`settings.js` is parsed as text, never executed. Exactly one literal
`credentialSecret` property is required. Its value is replaced in memory with
`"[REDACTED]"` before any snapshot file or Git blob is written. Literal `password`
and `pass` values inside `adminAuth`, `httpNodeAuth` and `httpStaticAuth` are
filtered in memory too. Every bcrypt-shaped string is redacted, including
commented template examples and escaped string literals. Auth objects/passwords
with unsupported expressions fail closed. A hard gate
checks the placeholder and compares SHA-256 fingerprints of the original
decoded value and original literal spelling against the filtered copy,
including decoded string literals. Unsupported expressions or another copy of
the credential refuse the snapshot. Gitleaks (default rules plus literal
credentials, bcrypt, URL user/password credentials, unquoted password-like YAML
values and query tokens) scans a private candidate directory before
Git receives its contents, then scans an export of the exact staged blobs
before each commit. Findings log **rule, relative filename and line only**;
scanner stdout/stderr and credential values never enter the journal. Inline
`gitleaks:allow` comments and source-side scanner configuration cannot bypass
the gate. The OPS-158 scanner exception applies only to `generic-api-key`, only
at the exact snapshot-relative path `homeassistant/.storage/core.entity_registry`,
and only when the extracted secret matches
`^meter_consumption_1_2_[a-z0-9_]{1,32}$`. These Sonnenbatterie `translation_key`
values identify meter entities; they are not credentials. Path and secret checks
are joined with AND. Other paths, other key patterns and all other rules remain
gated, including literal credentials or query tokens containing the same value.
The unquoted-YAML rule covers compound keys such as `wifi_password`,
`client_secret`, `api_password` and `access_token`, including inline mappings.
YAML `!secret`, `!env_var`, `!input` and `!include` are excluded from that rule. After the
scanner the service reads every YAML file with the parser that Home Assistant uses (OPS-679)
and refuses:

- a literal under a key that contains `password`, `passwd`, `passphrase`, `secret`, `token`,
  `api_key`, or `pass` as a word, also with a suffix (`password_hash`), quoted or dotted, and
  everything below such a key (`api_tokens: {kitchen: ...}`);
- a default in `!env_var NAME default`, under every key;
- a number of four or more digits under a password, `pin` or `code` key (the scanner refuses any
  number if the key ends in `password`), except `device_code`, `postal_code` and `zip_code`. Every other number, time or switch (`max_tokens: 300`,
  `password_required: true`) passes, also in quotes.

An object that only has such a name, for example the script `renew_token` or the blueprint input
`mqtt_password`, is judged by its `default`, `initial`, `value` and `state`; its texts and actions
are judged by their own keys. The lists are `OBJECT_KEYS` and `VALUE_KEYS` in
`home-config-snapshot.py`. The journal names `rule=home-config-yaml-key` with file and line,
or `rule=home-config-yaml-unreadable` for a file that the parser cannot read (line 0: not
text, or no line known). One such file stops every snapshot, like every finding: repair it,
or replace the literal by `!secret`. Scanner failure
aborts too. The unquoted-YAML rule only scans `.yaml`/`.yml` files, so JavaScript expressions
inside Node-RED function nodes are accepted; quoted literal credentials remain
covered by the other rules. A failed pre-scan leaves history unchanged and
creates no Git objects. File I/O failures identify a validated path and errno;
each run logs only counts of ignored entries and skipped YAML files. A skipped
directory counts as one entry; its unvisited descendants are not inventoried.

The path unit watches source files and their parent directories to catch
atomic replacements. Each run waits for **20 seconds of quiet** in the
allowlisted file metadata; ongoing edits defer the snapshot for at most two
minutes, then fail for a later retry. A timer runs two minutes after boot and
15 minutes after the previous run finishes. It also catches nested YAML and
dashboard edits that directory watches miss; the noisy `.storage` parent is
left to this timer while named selected files remain watched. systemd and a shared lock
serialize snapshots, maintenance and manual verification. An unchanged-content
hash check skips both scanner passes and object writes. Changed runs reuse
unchanged blobs and build a private index under `/run/hsb1-home-config`.
Only the fully scanned commit is published by atomically replacing the complete
`main` ref under that exclusive lock. No worktree/index promotion or blocking
Git ref lock is left by interruption. Reserved stale runtime directories and
temporary refs are cleared at the next full run; unknown operator files, shared
indexes and conventional ref locks are preserved and cause refusal.
An unborn HEAD is accepted only while there is no `snapshot-success` marker and
the Git object store contains no files, apart from `info/packs`, which `git gc` also writes for
an empty store. Until the first successful snapshot the weekly GC does nothing and
reports `maintenance skipped` (OPS-679). A missing `main` after history exists
refuses snapshots and GC without refreshing the success marker; the existing
freshness witness then pages. Preserve the object store and backups for an
explicit operator recovery rather than starting a new root history. An
interrupted first snapshot that already wrote objects also requires review:
see "Empty history" below.
Commit messages list
the source (`nodered`/`homeassistant`) and changed paths; the author is
`hsb1-home-config <root@hsb1>`. The sandbox makes sources read-only, denies
network access and runs with idle I/O scheduling and Nice 19. The production
command has fixed source, destination and tool paths. A full snapshot or `--gc`
requires its matching systemd unit cgroup (`hsb1-home-config.service` or
`hsb1-home-config-gc.service`); an inherited `INVOCATION_ID` is insufficient.
Use `--verify-only` manually. Verification reads
HEAD without modifying repository metadata, permissions or an index. Existing
non-bare pilot repositories are preserved and refused; the coordinator must
review/migrate one explicitly rather than deleting its worktree.

The snapshot unit starts after `systemd-tmpfiles-setup.service`, with
`restartIfChanged=false`, an eight-minute worker budget
and a ten-minute systemd timeout. Automatic Git GC/maintenance is disabled in
snapshot commands. `hsb1-home-config-gc.timer` performs weekly GC in a separate
network-denied sandbox with a thirty-minute timeout, using the same lock.
`home-config-watch.timer` uses hsb1's existing OPS-107 alert target every ten
minutes. A missing success marker, a non-regular marker or one older than
45 minutes is a problem; two consecutive observations page, and recovery clears
the alert. Successful changed **and unchanged** snapshots refresh this
metadata-only witness; manual verification and GC do not. Successful GC alone
refreshes `.git/gc-success`. The same witness pages if GC has not succeeded for
15 days; until the first GC, the initial Git config timestamp provides a
15-day grace period. A snapshot never refreshes that timestamp. Known GC locks
(`packed-refs.lock`, `gc.pid`, `gc.pid.lock`, `gc.log.lock` and commit-graph locks)
older than one hour, with future timestamps, or with invalid types also page
through the same confirmation/recovery flow. Locks are preserved for operator
inspection rather than removed automatically. Inspect GC status and journal,
confirm that no GC is active, then follow an explicitly approved recovery.
Existing pilot histories with group-write permissions are refused; review and
correct their ownership, directory/file modes and `core.sharedRepository`
explicitly before enabling this revision.

```bash
git -C /home/mba/home-config log --oneline
git -C /home/mba/home-config diff HEAD~1 HEAD -- homeassistant/automations.yaml
systemctl status hsb1-home-config.path hsb1-home-config.timer --no-pager
systemctl status hsb1-home-config-gc.timer home-config-watch.timer --no-pager
journalctl -u hsb1-home-config.service --since today --no-pager
sudo systemctl start hsb1-home-config.service
# Value-free HEAD verification: allowlist, scanner, live credential hash gate, no remote.
sudo hsb1-home-config --verify-only
# This must print nothing. The service refuses every run if any remote exists.
git -C /home/mba/home-config remote
```

If the gate finds a secret, preserve the failed status and fix/rotate the
credential through the normal authorized live-config workflow. Never add a
scanner exception merely to get a snapshot. If the repository has untracked,
modified or staged operator work, the service preserves it and stops; inspect
it privately before retrying. Do not commit directly in this repository:
`mba` has read access, and the snapshot service owns the commit gate.

**Empty history.** If the journal says `snapshot HEAD missing from existing history` and no
snapshot has ever succeeded, the history holds at most leftovers of a failed first run. Check
that first: the marker must be reported as `No such file or directory`, and the list may name
`blob` and `tree`, but no `commit`:

```bash
sudo ls /home/mba/home-config/.git/snapshot-success
sudo git -C /home/mba/home-config cat-file --batch-all-objects --batch-check='%(objecttype)' | sort | uniq -c
```

Only then move the repository aside (never delete it) and start the service, which creates a new one:

```bash
sudo mv /home/mba/home-config/.git "/home/mba/home-config-empty-$(date +%F)"
sudo systemctl start hsb1-home-config.service
```

If the marker or a commit exists, history was lost: change nothing and recover `main` from the
objects or the restic backup.

To restore a file **by hand**, first export it to a private review directory:

```bash
install -d -m 0700 /home/mba/home-config-restore
git -C /home/mba/home-config show COMMIT:homeassistant/automations.yaml \
  > /home/mba/home-config-restore/automations.yaml
```

Review the diff against the live file privately, take a backup, validate the
configuration and use the host's normal approved HA reload or Node-RED deploy
procedure. This snapshot service never applies a restore. **Do not overwrite
live `settings.js` with the filtered copy**: retain/recover the real
`credentialSecret` separately or encrypted Node-RED credentials become
unreadable. Live secrets and full disaster recovery remain in the encrypted
restic backup, not this filtered history.

To add an input, change the positive rules in `home-config-snapshot.py`, add a
source watch in `home-config.nix` when appropriate, and extend the fixtures and
eval assertions. Validate with `nix-shell -p bash 'python3.withPackages (ps: [ ps.pyyaml ])' git
gitleaks --run "bash tests/T121-home-config.sh"` (evaluation only, no NixOS build). Apply via
the normal reviewed nixcfg deployment. Never broaden this into copying an
entire source directory.

## Maintenance

### Clean Up Disk Space

```bash
ssh mba@192.168.1.101 "cd ~/Code/nixcfg && just cleanup"
```

### Docker Cleanup

```bash
ssh mba@192.168.1.101 "docker system prune -f"
```

### ZFS Scrub (Manual)

```bash
ssh mba@192.168.1.101 "sudo zpool scrub zroot"
```

### View Logs

```bash
# Current boot
ssh mba@192.168.1.101 "journalctl -b -e"

# Follow logs
ssh mba@192.168.1.101 "journalctl -f"
```

---

## Web Interfaces

| Service        | URL                          |
| -------------- | ---------------------------- |
| Home Assistant | <http://192.168.1.101:8123>  |
| Node-RED       | <http://192.168.1.101:1880>  |
| Zigbee2MQTT    | <http://192.168.1.101:8888>  |
| Scrypted       | <http://192.168.1.101:10443> |
| Apprise        | <http://192.168.1.101:8001>  |

---

## Smarthome Stack

### Container Overview

| Service             | Purpose                                                |
| ------------------- | ------------------------------------------------------ |
| apprise             | Notification service                                   |
| fritz-tripwire      | Fritz!Box anomaly witness                              |
| funkeykid           | Educational keyboard service                           |
| homeassistant       | Main automation hub                                    |
| hsb1-home           | HostDash static dashboard                              |
| matter-server       | Matter protocol                                        |
| mosquitto           | MQTT broker                                            |
| nodered             | Automation flows and FLIRC IR                          |
| opus-stream-to-mqtt | OPUS/EnOcean to MQTT bridge                            |
| opusweb             | OPUS web application                                   |
| pharos-beacon       | Fleet observation reporter                             |
| pixdcon2-edge       | Pixdcon 2 display control on port 8080                 |
| plex                | Media server                                           |
| restic-cron-hetzner | Daily backups to Hetzner                               |
| scrypted            | Camera/NVR/HomeKit bridge                              |
| smtp                | Mail relay                                             |
| turbogmailify       | Residue mail bridge: Hover INBOX → Gmail API (OPS-196) |
| zigbee2mqtt         | Zigbee device bridge                                   |

### Key Paths

```bash
# Declarative compose source and rendered runtime spec
~/Code/nixcfg/hosts/hsb1/docker/compose-spec.nix
/etc/compose/hsb1/docker-compose.yml

# Container data mounts
~/docker/mounts/homeassistant/     # HA config
~/docker/mounts/nodered/data/      # Node-RED flows
~/docker/mounts/zigbee2mqtt/       # Z2M config + database
~/docker/mounts/mosquitto/         # MQTT config + data
~/docker/mounts/scrypted/volume/   # Camera configs
~/docker/mounts/pixdcon/           # scenes and generated-scenes, mounted by v2 (v1 leftovers: OPS-830 archive)
~/docker/mounts/pixdcon2-edge/     # Live v2 config and runtime data
~/docker/mounts/matter-server/     # Matter credentials

# Secrets — all materialize from agenix at /run/agenix/hsb1-* on boot.
# ~/secrets and /etc/secrets are EMPTY (all plaintext shredded, NIX-158).
/run/agenix/hsb1-smarthome-env      # Shared HA/NR secrets
/run/agenix/hsb1-zigbee2mqtt-env    # Z2M network key
/run/agenix/hsb1-mqtt-client-env    # MQTT broker/client credentials
/run/agenix/hsb1-tapo-c210-env      # Camera credentials
/run/agenix/hsb1-fritz-tripwire-env # Fritz!Box TR-064 credentials
/run/agenix/hsb1-funkeykid-api-env  # funkeykid API
/run/agenix/hsb1-opusweb-env        # opusweb
```

### Quick Debug Commands

```bash
# All container status
docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'

# Follow specific container logs
docker logs -f homeassistant --tail 100
docker logs -f nodered --tail 100
docker logs -f zigbee2mqtt --tail 100

# Check Zigbee coordinator
docker exec zigbee2mqtt cat /app/data/configuration.yaml | grep -A5 serial

# MQTT test (subscribe to all topics)
docker exec mosquitto mosquitto_sub -h localhost -t '#' -v

# Reconcile the declarative stack; unchanged containers stay running
sudo systemctl restart compose-hsb1.service

# Deliberately restart all 17 services from the closure-pinned specification
sudo docker compose -p docker -f /etc/compose/hsb1/docker-compose.yml \
  --project-directory /home/mba/Code/nixcfg/hosts/hsb1/docker restart

# Restart single container
docker restart homeassistant
docker restart nodered
docker restart zigbee2mqtt

# Check the declarative weekly updater
systemctl status compose-hsb1-update.service
journalctl -u compose-hsb1-update.service --since today
```

### Update Schedule

- **compose-hsb1-update.timer**: Saturdays at 05:00 with up to 15 minutes of jitter; pulls eligible images and reconciles the same declarative spec
- **restic-cron-hetzner**: Daily 1:30am — backup to Hetzner StorageBox

### Network Modes

| Mode       | Containers                                                                                                          |
| ---------- | ------------------------------------------------------------------------------------------------------------------- |
| **host**   | funkeykid, homeassistant, matter-server, nodered, opus-stream-to-mqtt, pharos-beacon, pixdcon2-edge, plex, scrypted |
| **bridge** | apprise, fritz-tripwire, hsb1-home, mosquitto, opusweb, restic-cron-hetzner, smtp, zigbee2mqtt                      |

### MQTT Broker Configuration

| Service            | Broker Setting  | Notes                                         |
| ------------------ | --------------- | --------------------------------------------- |
| **Home Assistant** | `localhost`     | ⚠️ Never use hostname — use `localhost` or IP |
| **Zigbee2MQTT**    | `192.168.1.101` | Uses IP (correct)                             |
| **Node-RED**       | `localhost`     | Via MQTT nodes                                |

If hostname changes, HA MQTT will break. Always use `localhost`.

> ¹ **Note**: The Node-RED Docker image is still named `node-red-miniserver24` (legacy name). This is the actual image name on GHCR and works correctly.

---

## 🔐 Secrets Inventory

All secrets now materialize from agenix at `/run/agenix/hsb1-*` on boot. `/etc/secrets` and `/home/mba/secrets` are EMPTY — all plaintext was shredded (NIX-158).

| agenix path (`/run/agenix/…`) | Purpose                                                     | Service                        |
| ----------------------------- | ----------------------------------------------------------- | ------------------------------ |
| `hsb1-smarthome-env`          | Main smart home credentials                                 | HA, Node-RED, funkeykid        |
| `hsb1-zigbee2mqtt-env`        | Z2M MQTT credentials                                        | zigbee2mqtt                    |
| `hsb1-mqtt-client-env`        | MQTT broker/client credentials                              | mosquitto                      |
| `hsb1-fritz-tripwire-env`     | Fritz!Box credentials                                       | fritz-tripwire                 |
| `hsb1-tapo-c210-env`          | Camera credentials and stream host (not VLC control)        | scrypted, kiosk babycam        |
| `hsb1-funkeykid-api-env`      | funkeykid API                                               | funkeykid                      |
| `hsb1-opusweb-env`            | opusweb                                                     | opusweb                        |
| `hsb1-pixdcon-env`            | Pixoo display control                                       | pixdcon2-edge                  |
| `hsb1-tm-smb-env`             | TM Samba passwords (2 lines: `markus <pw>`, `mailina <pw>`) | tm-samba.nix activation script |

---

## Bluetooth Devices

### ACME BK03 Keyboard (Child's Keyboard Fun System)

**Device Details:**

- **Name**: ACME BK03
- **MAC Address**: `<KEYBOARD_MAC>`
- **Type**: Human Interface Device (HID) - Keyboard
- **Class**: 0x00002540 (keyboard)
- **Modalias**: usb:v04E8p7021d0001

**Pairing Instructions:**

1. **Put keyboard in pairing mode:**
   - Turn on the keyboard (slide power switch to ON)
   - Press and hold **ESC + K** for 3 seconds
   - Red LED indicator will start blinking (pairing mode active for ~60 seconds)

2. **Pair with hsb1:**

```bash
ssh mba@hsb1.lan

# Start scanning (look for "ACME BK03" or MAC <KEYBOARD_MAC>)
bluetoothctl scan on

# In another terminal or after seeing the device:
bluetoothctl pair <KEYBOARD_MAC>
bluetoothctl trust <KEYBOARD_MAC>
bluetoothctl connect <KEYBOARD_MAC>
```

3. **Verify connection:**

```bash
# Check Bluetooth status
bluetoothctl info <KEYBOARD_MAC>

# Find input device path
cat /proc/bus/input/devices | grep -A 10 'ACME'
# Look for: H: Handlers=... eventXX

# The device will appear as /dev/input/eventXX (e.g., event17)
```

4. **Unpair/Remove:**

```bash
bluetoothctl remove <KEYBOARD_MAC>
```

**Notes:**

- Pairing mode times out after ~60 seconds - be quick!
- Device will appear as `/dev/input/eventXX` when connected
- Used for the funkeykid system (see P8000 task)
- Bluetooth keyboards don't appear in `/dev/input/by-id/` - use `/proc/bus/input/devices` to identify

---

## OpenClaw AI Assistant (Merlin) — retired

Retired 2026-12-05 (OPS-860; operator: "retired and safe to archive and delete"). The
container, its config, the `oc-*` recipes, the port 18789 opening, 18 secrets and hsb1's `merlin`
user were removed; the data under `/var/lib/openclaw-*` is archived and deleted on hsb0 (see OPS-860).
`hsb0-openclaw-hass-token` stays: agents use it in place on hsb0 for Home Assistant (decision A,
2026-11-28; PPM runbooks host-hsb0 and host-hsb1).

The `merlin` user (SSH from the gateway, wheel + docker) no longer exists on this host.

## Leased round call overlay (OPS-858)

Normal RGB writers stay synchronous. While a call lease is active, round
`/set`, `/apply`, Desk ticks, previews and mode finishes record the latest base
without a device send. Successful deferred actions still return HTTP 200
`ok:true`, with `accepted:true,confirmed:false,deferred:true`, a reason
(`overlay` or `restore_spacing`), base generation and compact base/overlay
status. Ordinary replies retain their existing fields. The page labels these
as saved; an ACK and approximate `/get` readback cannot establish arrival.
The standalone `set round` CLI now forwards to loopback POST `/set` with a
20-second timeout and no UDP fallback. Other CLI operations remain direct.

The call client obtains `/overlay?hub=round`, then POSTs a query-only lease
using that `boot_id` and `if_revision`. The normal call appearance is
`B00000`, requested brightness 25, period 1000 ms, 50% duty, TTL 15 seconds,
renewed every five seconds by the separately managed bridge. Each ON clamps
to the hub limit and 25 by day or 5 during the existing Vienna 20:00–07:30
quiet hours, including DST. Monotonic time controls the lease; equality is
expired. Identical renewals do not restart the phase. Frames use an absolute
half-period grid from lease start (500 ms for the 1000 ms call pattern);
ON/OFF follows the grid index. The loop waits until the next due instant,
checking at most every 100 ms. A late frame goes out at the later of its
slot start and 500 ms after the preceding RGB dispatch, while that instant
still fits inside its slot. Only fully missed slots are skipped; phase always
follows the current grid index, with no compressed catch-up frames.
Each overlay frame is one attempt, with no echo; failures retry
after 1/2/4/5 seconds from completion. Reply loss, checksum faults and
exhausted recoverable hub errors wrapped in python-miio DeviceException
follow this transport backoff, including during startup cleanup. The next
frame is always reselected; transport failures never kill the loop.

On clear/expiry the service restores the latest base, including OFF, without
waiting for a Desk tick or an external client. Restoration starts no earlier
than 500 ms after the last overlay packet. Its primary ACK is followed by a
cancellable echo at least 300 ms after completion. A changed base starts a
fresh pair; a new lease cancels cleanup. Pending becomes false only after
both ACKs for the same current base, colour-cache maintenance and checkpoint
completion. Ordinary primary/echo pairs do not complete this bookkeeping;
a duplicate cleanup pair is intentional. The base retains its own brightness,
without the overlay cap. Desk steady refreshes at 0/30/60 seconds continue.
Neither ACK proves physical illumination; commissioning must observe the lamp.
If the pair succeeds but its checkpoint still cannot be marked inert, cleanup
keeps pending and waits 60 seconds before another pair. This backoff applies
only after both ACKs and successful colour-cache maintenance. If the cache
write fails first (for example, when the disk is full), cleanup keeps pending
and retries with the 1/2/4/5-second transport backoff, repainting the same base
every five seconds while the fault persists.

The loop retries a busy hub after at most 100 ms and uses a nonblocking
colour-file flock. Normal reads/sounds keep their 3.2-second page-lock wait
and normal retry budget. There is no FIFO priority. Contention may delay
blinking/cleanup by the normal operation budget (up to 19.4 seconds plus local
I/O/scheduling). Healthy idle-hub 1 Hz is a commissioning target. Reads,
sounds and other hubs retain their existing behavior and do not clear a lease.

`base-round.json` is a private 0600 recovery checkpoint in the existing
0700 state root. Its exact version-1 fields are `version`, `written_at` (UTC
Unix seconds), `recovery_pending`, `base` and `fallback`. Base contains
generation, uppercase RGB, effective brightness 0–50, nonblack resume RGB
and a neutral producer source; fallback omits generation and never contains a
preview. Before red is admitted the checkpoint becomes pending. Changed bases
are checkpointed throughout the call and pending recovery, including ordinary
writes already sent after the spacing floor. Identical intents and ordinary
animation outside recovery do not cause checkpoint fsyncs. Deferred intents,
physical reads and overlay frames never update `last-color-round.json`.

A clean/missing/inert checkpoint seeds RAM with one bounded read and sends
nothing. A pending checkpoint older than two hours, or dated in the future,
is inert too. Call-red readback is treated as unknown `8FA3B0/5`, with a
validated nonblack resume colour. A recent pending checkpoint restores after
at least 500 ms of startup, with no old lease. Current pure Desk resolution
may supply a fresher base; resolution failure uses the validated stored base
immediately. A preview is never recovered after restart; its non-test fallback
becomes a new generation. During normal cleanup, an expired preview likewise
uses that fallback even with a stalled producer or corrupt settings.

Corrupt checkpoint evidence is preserved, grants are refused and no
checkpoint-driven paint is guessed. Storage failures fence the lease, return
fixed `base_state`, and keep validated RAM cleanup available. An uncertain
atomic rename/fsync is re-read: an exact committed candidate is retained but
reported `ok:false,accepted:true`; an unchanged old record retains the old
base and reports `accepted:false`. A deferred action error remains HTTP 200;
a grant fault is 503. Repair/archive damaged evidence under the authorized
operator procedure. A successful checkpoint write restores storage readiness;
cleanup retries the inert write even while storage is faulted. After the
fault fences the lease, ordinary writers continue using validated RAM and
can reach the hub after the unchanged spacing floor, even if checkpoint
storage is still unavailable. Grants remain refused until storage recovers.
Inside the restore spacing floor, a deferred write still requires its exact
checkpoint: failure returns `ok:false,code:"base_state"` and reports
`accepted:false` unless a validating reread confirms that candidate on disk.
Never alter the
shared message-ID high-water file as part of overlay recovery.

`/overlay` exposes boot/revision, active lease, base, last attempted output
and ACK identity, cleanup/fallback flags, fixed last error and loop heartbeat.
An independent supervisor checks every 100 ms without hub/state locks. A dead
loop or heartbeat older than **10 seconds** exits nonzero; the threshold allows
a bounded 3-second discovery/send plus message-ID reservation/fsync overhead.
Heartbeat updates bracket loop work and pre-send admission. Normal busy
handlers do not own that heartbeat. Shutdown disarms and joins the supervisor
before joining the loop; it sends no shutdown colour. Pending startup recovery
covers process termination. The supervisor rechecks stopping after liveness
evaluation so an orderly loop exit cannot trigger failure. Exit action and
clocks are injectable in tests.

Fail-fast restarts affect the whole service, including plug and kg. A
repeatable programming error can restart all three hubs every five seconds
with the existing `Restart=on-failure`, `RestartSec=5`, disabled start limit.
Inspect the fixed error and repair the service; do not mask failures by
starting a second loop. An unavailable host, supervisor, storage or hub cannot
guarantee physical restoration. Offline tests do not commission 2 writes/s.

Before later enablement, inventory and disable/reconfigure every competing
direct round writer in its owning context, including miio scripts and HA or
HomeKit controls. Record immutable previous/new service artifacts, bridge flow
revision/manifest and a validated `/overlay` base snapshot. Deploy service
first and verify ordinary compatibility/recovery, then the bridge under
separate authorization. Commission actual cadence/night cap, base changes,
clear/timeout, bridge stopped across TTL, external clients asleep and service
restart during red. Observe the lamp; do not infer success from ACKs alone.

Normal rollback first latches the bridge disabled across redeploy and fences
its continuations. With the new service still running, CAS DELETE using a
fresh GET on conflict. Require inactive status, both cleanup ACKs for the
current base, no storage/loop error, `restore_pending:false`, stable observations
at least 500 ms apart and observed lamp restoration. Keep the arbiter installed
if any check fails. Only then remove the exact bridge manifest entries with
revision/FROM checks. If reverting the service too, stop it and archive its
known checkpoint before selecting the recorded old artifact; preserve msgid.

If the new HTTP/loop is unusable, disable the bridge and stop the failing unit
through the authorized operator path, preserve/archive checkpoint and msgid,
start the recorded legacy artifact, then issue one explicit header-protected
POST `/set` using the saved validated base (non-test fallback if needed).
That legacy call includes its echo. Observe restoration and retry on reported
failure. Without a validated snapshot or available hub recovery is unverified;
never invent an OFF/default. Keep bridge removal gated on verified recovery.
This package neither modifies nor deploys the separate bridge.

---

## Related Documentation

- [SMARTHOME.md](./SMARTHOME.md#🏆-naming--ux-best-practices) - UX and Naming Best Practices (HomeKit/Z2M)
- [hsb1 README](../README.md) - Full server documentation
- [hsb0 Runbook](../../hsb0/docs/RUNBOOK.md) - DNS/DHCP server (dependency)
- [SECRETS.md](../secrets/SECRETS.md) - All service credentials (gitignored)
