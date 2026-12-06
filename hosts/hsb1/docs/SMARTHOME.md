# Smart Home Architecture & Best Practices

**Server**: hsb1 (Home Server Barta 1)  
**Location**: jhw22 (Home)  
**Last Updated**: November 28, 2025  
**Migration**: Completed 2025-11-28 (was miniserver24)

---

## Farbspiel (OPS-805)

OPS-890 switches the packaged service and page to lightycon's pinned contract
v2 producer, with v3 unset. The authoritative API is the pinned
[contract v2](https://github.com/markus-barta/lightycon/blob/2b9c6c003042396a25aab2fbd2beb8984f2bd978/docs/contract-v2.md).
Status carries `contract_version:2`, per-light state and the pendant aliases,
moving/still scenes, the shared scene library and six favourites. V2 writes
send `contract_version:2`, including Stop with `look:"default"`; the chosen
favourite supplies the default look. New library routes use a 4096-byte limit,
a separate operation lane and durable acknowledgments. Legacy settings/play
inputs remain accepted; status has no v1 projection. The rollout needs two
consecutive reader releases supporting both contracts. See the runbook for
state migration, protected backup and rollback requirements.

### Retained v1.1 fixture contract

The description below records the old producer/page retained for the v1.1
regression suite and offline hsb1 fake. After reviewed activation, the module
uses the v2 contract above; these fixtures are not a v2 integration fake.

The optional 3D pendant preview loads the locally bundled three.js 0.180.0
module from guarded `GET /scene.js`; it needs no CDN or external assets (OPS-814).
If the module or WebGL is unavailable, the page keeps its SVG preview and the
lamp controls continue to work.

The native `farbspiel.service` provides the explicitly started colour loop for
`z2m/ez/light/ensis-up` and `z2m/ez/light/ensis-down`. Page and status are
`GET /` and `GET /api/status` on port 8766. `POST /api/settings` accepts a
validated subset of `program`, `round`, `brightness`, `offset`, `duration`,
`end`; `POST /api/start` accepts an empty body or `{}` and resets the timer
while preserving phase; `POST /api/stop` accepts `{"look":"warm"}` or
`{"look":"off"}`. Every POST requires exactly one `X-Farbspiel: 1`,
`Content-Type: application/json`, a body of at most 1024 bytes, and no query.
Requests use the same local peer, Host, matching Origin and fetch-site boundary
as Nachtlicht. Errors contain fixed codes; disconnected Start/Stop return 503.
An optional, single `X-Farbspiel-Op: <16 lowercase hex>.<n>` orders operations
per page client, with `n` from 1 to 999999999 and no leading zero. Settings and
Start/Stop keep independent counters. A counter no greater than the last one
returns 409 `{"error":"stale"}` without an effect. Check, record and effect
share the controller lock; validation or disconnected errors reached there
also consume the counter. The service keeps 32 clients in least-recently-used
order; absent headers preserve the unordered API, and malformed or duplicate
headers return 400.
Contract v1.1 exposes `status.programs`, a catalogue of 31 scenes ordered by
group: `season` (13), `mood` (9), `nature` (6), `colour` (3). Each entry has
exactly `id`, `names`, `group`, `kind`, `colours`, `tempo`, `bri`, `season`.
`id` is a unique 1–24-character lowercase ASCII letter/digit/hyphen identifier.
`names` has exactly `en` and `de`, each a 1–32-character string without control
characters; it replaces the old `name`. The German page uses `names.de`.
Colours have exactly `{"hue": degrees, "sat": percent}` (hue 0–720, sat 0–100)
or `{"ct": mired}` (integer 153–500). `tempo` is an integer 8–300 seconds for
moving scenes, null for still scenes; `bri` is an integer 5–100 percent.
`season` is null or `{"from":"YYYY-MM-DD","to":"YYYY-MM-DD"}` with inclusive
Europe/Vienna dates at most 92 days apart: the occurrence containing today,
otherwise the next one, including spans across New Year. Easter covers Good
Friday through Easter Monday; Carnival covers the seven days before Ash
Wednesday. Birthday has no season. The page groups scenes and puts those
currently in season first within their group.

Selecting a scene sends one settings request containing its `program` id,
`brightness = bri`, and `round = tempo` when tempo is non-null. With null
tempo, round stays unchanged. Offset, duration and end stay as they are; the
user can adjust settings afterwards. Still scenes visibly disable the tempo
slider and offset choices using native disabled controls and explanatory text.
The service settings API remains unchanged and accepts round and offset for
still scenes, where they are ignored.

Status `now` has `phase`, `interval` (positive seconds, null for still) and
`sent`. `now.sent` is null until the first completed step after Start and while
idle; otherwise it contains `{"up": colour, "down": colour, "program": p,
"round": s, "brightness": percent, "offset": degrees}`. Each lamp's colour is
the object actually sent: `{"hue": degrees, "sat": percent}` with hue normalized
to 0 ≤ hue < 360 and rounded to one decimal (including 0.0 at the wrap), or
`{"ct": mired}` with integer ct. The four settings are captured with the
payloads, preserving integer round, brightness and offset. Moving snapshots
require both MQTT handoffs in the same generation; still snapshots require
both publish receipts to confirm. These QoS 0 receipts confirm publishing,
not physical lamp readback. Settings changes do not rewrite an older snapshot;
failed or superseded steps do not replace it. Responses return copies. Stop,
foreign commands, timer expiry and shutdown clear it; Start clears it until
its first completed step.

Playback is driven by each scene's kind and colour stops. `ring` has two hue
stops and circles the hue range; `swing` ping-pongs through 2–8 stops, all hue
or all ct; `steps` walks 2–8 stops, allowing mixed forms; `still` sends exactly
two fixed colours, upper then lower. Rainbow remains a ring, sunset and sea
remain swings, and party remains six steps. Phase uses monotonic time and
keeps its position when round duration changes. Ring and swing apply a lower
lamp phase offset of offset/360 and target the end of the fade, with interval
round/24 clamped to 1–4 seconds. Steps shift the lower lamp by
floor(offset/360 × stop count), so party offsets 0/90/180 still shift 0/1/3
slots; their interval is max(1, round/stop count), with a 0.3-second transition
and boundary snapping. Settings request a step subject to the one-second
floor; an extra steps-kind send must leave a full second before the next slot.
Still scenes send once per lamp, then remain quiet until settings change,
reconnect or the end. Failed or unconfirmed still sends retry only the missing
lamps after 2, 5, 10, then every 30 seconds while running and connected; late
receipts cancel unnecessary retries. Stop, foreign commands, timer expiry and
shutdown cancel those retries. Sends use QoS 0 without retain. Looks may follow
a step immediately; successive looks remain at least one second apart, with
the latest request winning.
MQTT v5 `noLocal` prevents self-triggered stops; retained set
messages are ignored, and retained availability updates only the status lamps.
Foreign commands end play and preserve their colour/OFF intent. Settings and
the last end reason survive restarts; play never resumes automatically.
See the [runbook](RUNBOOK.md#farbspiel-ops-805) for outage, end-look and credential behavior.

## Offline light service fakes (OPS-815)

Run `python3 -B tests/fakes/hsb1_lights.py` from a test checkout. Keep stdin open;
its first stdout line is `{"farbspiel": <port>, "nachtlicht": <port>, "control": <port>}`.
Ports default to free ports; `--farbspiel-port`, `--nachtlicht-port` and
`--control-port` select fixed ones. `--bind` accepts IPv4 loopback literals only.
Connect to loopback, including when sending `Host: 192.168.1.101`.
Each real handler keeps its production Host allowlist and additionally accepts
those same hostnames with its selected fake port, including
`192.168.1.101:<fake-port>`. A present Origin must match that exact Host,
including the port. Peer, fetch-site, duplicate-header, method and action-header
checks remain the real ones (`X-Farbspiel: 1` plus JSON for Farbspiel POSTs;
`X-Nightlight: 1` for Nachtlicht actions).

The separate control port accepts `GET /state`, `GET /calls` and JSON
`POST /control`, with its loopback Host and no Origin. Example control bodies:

```json
{"service":"farbspiel","state":{"mqtt":"connected","running":true,"settings":{"brightness":37}},"clear_calls":true}
{"service":"farbspiel","clear_queue":true,"queue":["stale","internal_error",{"outcome":"slow_reply","seconds":0.5}]}
{"service":"nachtlicht","state":{"lights":{"plug":{"rgb":"123456","bri":23,"illumination":7}},"presets":{"plug":[{"id":"nacht","name":"Test","rgb":"123456","bri":17}]}}}
{"service":"nachtlicht","queue":["hub_busy","device_error","timeout",{"outcome":"slow_ndjson","seconds":0.1},"stream_cut"]}
{"service":"nachtlicht","clear_queue":true,"queue":[{"outcome":"stream_cut","after_progress":2,"seconds":0.1}]}
{"service":"farbspiel","queue":[{"outcome":"connection_refused","seconds":0.5}]}
```

Queues append; `clear_queue: true` clears that service's pending outcomes before
appending replacements. Guard refusals leave queues untouched. A Farbspiel
outcome normally activates at the next controller call (including status).
`stale` waits for a POST with a valid `X-Farbspiel-Op`, e.g.
`0123456789abcdef.1`; status and headerless actions leave it queued. It raises
the stored counter for that client and operation kind, and the real controller
then rejects the operation. Farbspiel also supports `mqtt_disconnected`,
`foreign_end` and `timer_end`. Disconnect persists until control reconnects it
or an end outcome reconnects MQTT. End outcomes use the real controller; a
zero-duration timer becomes 15 minutes and the clock advances past it.

The real Farbspiel worker runs against the real clock (with that offset for
`timer_end`). Control starts, one-second restart floors, end looks and delayed
foreign corrections progress without another POST. Poll status for `now.sent`
after starting; the immediate start response can still contain null. Setting
`running: false` uses the real stop with the configured end look. A control
start/stop while effectively disconnected returns 400 before applying settings
or changing queues. Idle page/status reads alone produce no device commands;
while running, worker commands can appear independently of HTTP requests.

Nachtlicht `hub_busy` activates for any valid hub's real page-command scope,
including `/preset`, `/settings`, `/signal` and `/seen`, before dispatch validates
the value. Unknown hubs leave it queued. Other device outcomes activate only
when dispatch reaches a device call; invalid values may therefore leave them
queued. `timeout` delays each attempt; `slow_ndjson` delays between real
progress lines. `/set` readback makes at most one additional delayed attempt.
`stream_cut` waits for NDJSON and defaults to an incomplete final JSON line;
`after_progress: N` instead cuts immediately after N complete progress lines
and an incomplete next line (N = 1–4). Request NDJSON with
`Accept: application/x-ndjson` on a real streaming endpoint such as `/get`.
`connection_refused` must be the sole queued entry: it immediately closes that
service's listener before control acknowledges, then reopens the same port.
The control listener stays available. A failed same-port rebind stops the
process with a diagnostic and exit code 2. `slow_reply`, `connection_refused`,
`hub_busy`, `timeout`, `slow_ndjson` and `stream_cut` accept `seconds`, default
0.1, maximum 30; `timeout` and streaming delays apply per device attempt,
`hub_busy` waits once. Other outcomes reject `seconds`.

`/calls` returns `calls` (service, method, path, safe header pairs, consumed body)
and `device_calls`. Logs retain the latest 1000 entries each; pending queues
are capped at 100. Authorization/cookies, unknown query values and unrecognized
bodies are omitted or redacted. Clear logs while idle to assert that page/status
reads send no commands. Both real pages are served;
the optional built scene is absent, so real `/scene.js` returns 404.
No device library is needed or contacted, all mutable files live in a temporary
directory, and the Nachtlicht signal engine stays stopped. A process-wide audit
hook refuses non-loopback connections, datagrams, binds and name lookups;
listeners skip reverse DNS, service launchers/MQTT constructors are blocked,
and hub addresses are loopback placeholders. Constructing a fake installs the
audit hook for the process's lifetime; use a dedicated test process.
`/desk` and `/desk-test` retain
the real adult-header/JSON checks and credential refusal. Do not supply real
credentials: inherited `MQTT_*`, `MIIO_*`, `AQARA_*`, `FARBSPIEL_*`,
`NIGHTLIGHT_*`, `LISTEN_*`, `STATE_DIRECTORY` or systemd credential-directory
variables cause startup refusal, even when empty. SIGTERM, SIGINT and stdin EOF
stop the process, close outstanding connections and clean its temporary state.

## Aqara Nightlight (OPS-496)

`aqara-nightlight.service` is a native Python service for light and the 25
built-in sounds on three LAN gateways. It uses nixpkgs `python-miio`, not HA or
Zigbee2MQTT. The page labels **KI-18FB** (`plug`, `192.168.1.106`,
Kinderzimmer nightlight), **WZ-594F** (`round`, `192.168.1.108`, Wohnzimmer) and **KG-5632**
(`kg`, `192.168.1.107`, KG = Kinderzimmer Groß) map to stable API handles.
On first visit the responsive page starts in Kind with KI-18FB
selected; hub choice, Kind/Erwachsen and Hell/Dunkel are device preferences.
Switching out of Kind or opening its loud tones requires a one-second hold.
Brightness and colour drags coalesce at one command per second and send the final release value; readback is marked ≈ because hardware values can lag. The default
Nachtlicht is **5C0701 at 44%** for all three hubs; tone volume starts at 15%.
The HTML is a separate self-contained file packaged by Nix and read once at
service startup (`AQARA_PAGE_FILE`); it uses system fonts and inline SVG with
no external assets.

Same-origin localStorage keys `nightlight-hub`, `nightlight-mode`,
`nightlight-theme`, `nightlight-tab-plug`, `nightlight-tab-round` and
`nightlight-preview-paused` hold only requested interface choices. The page reads them on
load and writes them when the user changes a choice; they remain until site data
is cleared. Storage failures retain the first-visit defaults. Requests go only
to this service's same-origin API; saved Nachtlicht presets remain on the server.

UI: <http://192.168.1.101:8765/> (LAN), <http://100.64.0.7:8765/> (tailnet),
and <http://127.0.0.1:8765/> on hsb1. Port 8765 has no other checked-in hsb1
listener. There is no public proxy, DNS route or login. The host firewall is
disabled for HomeKit: its `allowedTCPPorts` entry is documentation only.
Explicit loopback/LAN/tailnet binds, systemd `IPAddressDeny=any` with
loopback/LAN/tailnet and all three hub addresses allowed, and an HTTP peer
allowlist enforce the service boundary. IP rules apply in both directions;
the gateways remain reachable on UDP 54321. The host declares no outbound
port restriction; systemd's address rules do not restrict destination ports.
The HTTP Host allowlist accepts `127.0.0.1`, `localhost`, `192.168.1.101`,
`hsb1`, `hsb1.lan` and `100.64.0.7`, each with or without `:8765`. A present
`Sec-Fetch-Site` must be `same-origin` or `none`; a present `Origin` must
match the request's allowed HTTP Host. Invalid Host, Origin or fetch metadata
returns **403**. These checks are defence in depth because browsers can omit
Origin and fetch metadata on plain HTTP. Every acting endpoint (`/set`,
`/tone`, `/stop`, `/preset`, `/apply`, `/settings`, `/seen`, `/signal-test`, `/desk`, `/desk-test`) requires exactly one
`X-Nightlight: 1` header; absent, duplicated or invalid headers return **403**.
Existing actions accept **GET or POST**. `/desk` and `/desk-test` require POST
with exactly one `X-Nightlight-Mode: erwachsen` and a JSON body; query strings
are refused. **GET-with-header is deprecated**
compatibility for Home Assistant's existing `rest_command`; new callers and
the UI use POST. The custom header is the CSRF protection. `/`, `/get` and
`/presets`, `/config` and `/signal` remain read-only GETs without it. POST to these read-only paths returns 405. Cross-origin scripts need a preflight to send the custom header; **OPTIONS
returns 403** without CORS permission headers. CSP `frame-ancestors 'none'`
and `X-Frame-Options: DENY` prevent framing of the HTML UI. Unlisted tunnel
Hosts or ports are rejected too. Linux `IP_FREEBIND` keeps LAN/loopback
available while the tailnet address is absent. Empty or wildcard bind
addresses fail startup before any listener opens.

| Method      | Path           | Parameters                                            | Behavior                                           |
| ----------- | -------------- | ----------------------------------------------------- | -------------------------------------------------- |
| GET         | `/`            | —                                                     | Responsive Nachtlicht/Desk UI                      |
| GET or POST | `/set`         | `hub`, `rgb`, `bri`                                   | Manual light; one 300 ms echo                      |
| GET         | `/get`         | `hub`                                                 | Approximate RGB/illumination readback              |
| GET or POST | `/tone`        | `hub`, `id`, optional `vol`, `ms=200..3000`           | Play; optional timed stop                          |
| GET or POST | `/stop`        | `hub`                                                 | Stop; cancel timed stop                            |
| GET         | `/presets`     | —                                                     | Ordered `[{id,name,rgb,bri}]` per hub              |
| GET or POST | `/preset`      | `hub`, `id` plus colour/name/reset/delete, or `new=1` | Save/manage up to six places; no light command     |
| GET or POST | `/apply`       | `hub`, `preset=<id>`                                  | Apply any saved place; HA-compatible JSON          |
| GET         | `/config`      | —                                                     | Per-hub Verwendung, rules, thresholds and sound    |
| GET or POST | `/settings`    | `hub`, setting fields                                 | Persist use, rules or sound                        |
| GET         | `/signal`      | `hub`                                                 | Resolved signal, counts and last hub ACK           |
| GET or POST | `/seen`        | `hub`                                                 | Quiet until a new held generation                  |
| GET or POST | `/signal-test` | `hub`, `rule`, optional rule fields                   | Ten-second preview, then live signal               |
| POST        | `/desk`        | JSON desk metadata, optional write-only `key`         | Add/save/replace/remove, capability check required |
| POST        | `/desk-test`   | JSON desk metadata, optional write-only `key`         | Counts-only capability check, no persistence       |

All acting calls need `X-Nightlight: 1`; existing action parameters remain in the
query string for both methods. Desk credentials travel only in the JSON body.
Prefer `-H 'X-Nightlight: 1' -X POST` with curl. `/apply`
works from `127.0.0.1` with the header and no Origin or extra CSRF token,
including HA's legacy GET caller. An unknown or missing saved preset returns
`ok:false` without sending anything to the hub.

`/var/lib/aqara-nightlight/presets.json` is the server's source of truth for
both the page and HA's Kinderzimmer double-press/Gute-Nacht actions. A missing
file supplies the defaults for all three hubs. Missing KG in an existing file
uses defaults in memory; an absent plug/round entry remains unsaved.
Saves use a separate stable `presets.json.lock` and an atomic,
private file replacement, with file/directory sync. Corrupt state fails closed
rather than silently applying defaults or overwriting it. The old single-Nachtlicht file migrates atomically and losslessly to named slots
`nacht`, `p2`–`p6`; IDs stay fixed and `nacht` cannot be deleted. The page offers
an Erwachsen-only “Speichern als …” sheet with rename, delete confirmation,
default reset and save-only Undo; HA configuration
remains LOCAL-OPS-owned. See the [runbook](RUNBOOK.md#aqara-nightlight-ops-496)
for complete examples.

The 25 tone IDs/names remain in the Python source and UI: 0–8 (Alarm),
10–15 (Türklingel), 20–29 (Wecker). Keep live tests at volume 10–15, short,
and always stop afterwards. Brightness clamps to 0–100. Tone volume defaults
to 15 and clamps to **0–40** in both the API and CLI; the UI also caps it at 40.
API responses preserve `ok`, `hub`, command-specific fields and `versuche`;
command failures return `ok: false` and a fixed `error` message with HTTP 200,
as in the prototype; HTTP security/method checks return 403/405 instead.
The page distinguishes a 403 as ‘Vom Server abgelehnt · Seite neu laden’ with
reload and no retry. Other command failures offer manual retry; late replies
do not replace a newer command's status. The CSP permits only the packaged
script's SHA-256 hash, inline styles and same-origin connections/SVG references.
No handshake token or raw library exception is logged.

KI-18FB and KG-5632 default to Nachtlicht use; WZ-594F defaults to Desk-Signal use. Version 33
settings store zero or more desks, three shared urgency rules, Ruhe/Unbekannt,
optional per-desk overrides, multiple-colour policy, four-hour urgency thresholds
and automatic audio. Desk colours come from the desk. The highest urgency wins;
multiple desks at that urgency cycle their colours at one colour per Takt or use
an explicit shared colour. Single-desk overrides set brightness/mode/Takt;
simultaneous desks use the shared urgency behaviour. Until OPS-502 supplies the
documented `desk-counts.json` input, the Desk hub stays **Unbekannt** at 5%, and
each desk row says **keine Daten**. A fresh installation starts with zero desks,
also Unbekannt. There is no poller or outbound Desk call in this revision.
Key tests/saves fail closed until a reviewed counts-only capability verifier
exists; connectivity alone cannot prove restricted scope. Runtime key storage
and request boundaries are covered with obvious fake credentials offline.
Automatic sound starts off, is capped at 15%, never repeats a consumed held
generation, and is limited to once per ten minutes. Vienna quiet hours
20:00–07:30 disable animation/audio and hold lit rules at 5%.

Existing two-hub v3.3 `settings.json` and preset arrays remain valid. A missing
`kg` gets defaults in memory; reads never write those files, and the first explicit
write to each file persists KG while retaining plug/round entries. Background
sound-generation writes never persist a missing KG entry. KG has the neutral v3.3
fields: no desks or keys, empty thresholds/generation maps and automatic sound off.
KG has no brightness cap (100%); WZ retains its 50% cap. No automations are added.
Back up settings and presets before activation for a two-hub rollback.

Each hub has a lock and a dedicated bounded signal worker. Blink/alternate ticks
send one attempt, skip busy hubs, and have a 2–5 s Takt. Manual commands pause the
engine through their reply and retain the existing four-attempt reliability
path. Explicit 1.5 s discovery and response timeouts bound transport at 19.4 s
including lock wait and echo; the page times out after 30 s. Tap controls lock
immediately; the overlay appears after 250 ms with actual streamed retry
progress. Drags wait for replies, coalesce and stay at one per second.

The shared counter reserves blocks of 256 monotonic wire IDs, with file and
directory sync per block; restart discards unused IDs. It bypasses python-miio's
internal 9999 wrap. All three hubs share `msgid`; there is no per-hub counter or
9999 ceiling (the limit remains 2147483000). Preserve `msgid`, `msgid.lock`, presets and settings; never
restore an older counter. Old code cannot read new preset arrays, so rollback
requires a reviewed compatibility plan. See the [runbook](RUNBOOK.md#round-4-api-and-timing)
for API details, retry budgets, the exact feed schema and poller ownership.

**Integration ownership:** DEVOPS verified on **2026-10-29** that hsb1's live
HA `config_entries` contain no `xiaomi_aqara` or `xiaomi_miio` entries. The
checked-in repo also has no configuration for these integrations. HA uses a live
bind mount at `/home/mba/docker/mounts/homeassistant`, including UI-managed
`.storage`, outside this checkout. Retain the dated verification and recheck
live configuration without dumping credentials if ownership changes before
activation. OPS must ensure no independent miio controller targets these
hubs and stop the Mac prototype before enabling this service.
Separate counters would collide. Leave HA configuration unchanged; an actual
conflict needs host-owner resolution. See the
[runbook](RUNBOOK.md#aqara-nightlight-ops-496) for the handoff checklist.

## 🏠 Home Assistant (HA) Deep Dive

### Runtime Context

HA runs as a privileged Docker container on `hsb1` using `network_mode: host` to ensure full mDNS/HomeKit discovery.

- **Image**: `ghcr.io/home-assistant/home-assistant:stable`
- **Data Root**: `/home/mba/docker/mounts/homeassistant/`

### Configuration Structure

- `configuration.yaml`: Main entry point. Includes other files and defines the `homekit` bridge.
- `automations.yaml` / `scripts.yaml`: Managed via UI but stored here.
- `.storage/`: **CRITICAL** - contains the internal registry and UI-managed dashboards.
  - `core.entity_registry`: Mapping of unique IDs to `entity_id`.
  - `lovelace.dashboard_main`: The JSON config for the "Main" dashboard.
  - `lovelace_dashboards`: Metadata about all custom dashboards.

### Dashboard Management (Lovelace)

While YAML mode is possible, we use the default **Storage Mode** for the Main dashboard.

- **Path**: `.storage/lovelace.dashboard_main`
- **Format**: JSON (not YAML!)
- **Key Entity**: `lock.nuki_vr` (configured as a `tile` card in the Main dashboard).

### MQTT Integration

HA connects to the `mosquitto` container on `localhost:1883`.

- ⚠️ **Gotcha**: If HA is moved or the hostname changes, ensure the MQTT integration is set to `localhost` or the fixed IP `192.168.1.101`.

---

## 📊 Architecture Overview

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                            SMART HOME STACK                                 │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│  ┌──────────────┐    ┌──────────────┐    ┌──────────────┐    ┌───────────┐  │
│  │   Zigbee     │───▶│  Zigbee2MQTT │───▶│   Mosquitto  │───▶│   Home    │  │
│  │   Devices    │    │   (Z2M)      │    │    (MQTT)    │    │ Assistant │  │
│  │   (133+)     │    │   :8888      │    │    :1883     │    │   :8123   │  │
│  └──────────────┘    └──────────────┘    └──────────────┘    └─────┬─────┘  │
│                                                                    │        │
│  ┌──────────────┐    ┌──────────────┐                         ┌────▼────┐   │
│  │   Node-RED   │◀──▶│   Mosquitto  │                         │ HomeKit │   │
│  │   :1880      │    │              │                         │ Bridge  │   │
│  └──────────────┘    └──────────────┘                         │ :51828  │   │
│                                                               └────┬────┘   │
│  ┌──────────────┐    ┌──────────────┐                              │        │
│  │   Scrypted   │───▶│   HomeKit    │◀─────────────────────────────┘        │
│  │   (Cameras)  │    │   (Apple)    │                                       │
│  └──────────────┘    └──────────────┘                                       │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## 🐳 Docker Services

| Service                 | Port       | Purpose                                                | Critical |
| ----------------------- | ---------- | ------------------------------------------------------ | -------- |
| **apprise**             | 8001       | Notifications                                          | 🟡 Med   |
| **fritz-tripwire**      | 9000       | Fritz!Box anomaly witness                              | 🟡 Med   |
| **funkeykid**           | 8081       | Educational keyboard service                           | 🟡 Med   |
| **homeassistant**       | 8123       | Smart home platform                                    | 🔴 Yes   |
| **hsb1-home**           | 80         | HostDash static dashboard                              | 🟢 Low   |
| **matter-server**       | varies     | Matter protocol                                        | 🟡 Med   |
| **mosquitto**           | 1883, 9001 | MQTT broker                                            | 🔴 Yes   |
| **nodered**             | 1880       | Automation flows                                       | 🟠 High  |
| **opus-stream-to-mqtt** | N/A        | OPUS/EnOcean to MQTT bridge                            | 🟢 Low   |
| **opusweb**             | 3102       | OPUS web application                                   | 🟡 Med   |
| **pharos-beacon**       | N/A        | Fleet observation reporter                             | 🟡 Med   |
| **pixdcon2-edge**       | 8080       | Pixdcon 2 display control                              | 🟡 Med   |
| **plex**                | 32400      | Media server                                           | 🟡 Med   |
| **restic-cron-hetzner** | N/A        | Backups                                                | 🟠 High  |
| **scrypted**            | 10443      | Camera/HomeKit bridge                                  | 🔴 Yes   |
| **smtp**                | 25         | Mail relay                                             | 🟢 Low   |
| **turbogmailify**       | N/A        | Residue mail bridge: Hover INBOX → Gmail API (OPS-196) | 🟢 Low   |
| **zigbee2mqtt**         | 8888       | Zigbee device management                               | 🔴 Yes   |

---

## 📁 File Locations

### Docker Configuration

```
~/docker/
├── Makefile                    # Legacy: DO NOT RUN (no compose file here)
├── mounts/                     # Runtime data (not a compose source)
│   ├── homeassistant/
│   │   ├── configuration.yaml  # ← Main HA config
│   │   ├── automations.yaml
│   │   └── .storage/           # Entity registry, etc.
│   ├── zigbee2mqtt/
│   │   ├── configuration.yaml  # ← Device friendly names
│   │   ├── database.db         # Device database
│   │   └── state.json          # Current device states
│   ├── nodered/
│   │   └── data/flows.json     # Node-RED automations
│   └── mosquitto/
│       └── config/mosquitto.conf
├── restic-cron/                # Legacy retained pending NIX-407 inventory
└── smtp/                        # Legacy retained pending NIX-407 inventory
```

The declarative source is `hosts/hsb1/docker/compose-spec.nix`; Nix renders it
to `/etc/compose/hsb1/docker-compose.yml`, and `compose-hsb1.service`
reconciles it. Do not recreate `~/docker/docker-compose.yml` or run the legacy
Makefile; NIX-407 owns the file-by-file inventory and recoverable cleanup
decision for both retained home trees.

### Secrets

```
/run/agenix/  (decrypted at boot by agenix; no plaintext on disk)
├── hsb1-smarthome-env    # MQTT + service API credentials; no HA access token (verified 2026-08-12)
├── hsb1-zigbee2mqtt-env  # Z2M MQTT credentials
├── hsb1-mqtt-client-env  # MQTT broker credentials
└── hsb1-tapo-c210-env    # Camera passwords
```

---

## 🔧 Adding a New Zigbee Device

### Step 1: Pair the Device

```bash
# Enable pairing mode (via Z2M web UI or MQTT)
docker exec mosquitto mosquitto_pub -t "zigbee2mqtt/bridge/request/permit_join" -m '{"value": true}'

# Watch for new devices
docker logs -f zigbee2mqtt | grep -i "interview"
```

### Step 2: Rename in Zigbee2MQTT

Edit `~/docker/mounts/zigbee2mqtt/configuration.yaml`:

```yaml
devices:
  "0x54ef4410014966cf": # IEEE address from logs
    friendly_name: gz/presence/fp300 # Use room/type/model format
    description: |
      🔷 Aqara FP300 Multi-Presence Sensor
      🏠 Gästezimmer • Anwesenheit
```

**Naming Convention**: See [Naming & UX Best Practices](#🏆-naming--ux-best-practices) for details.

### Step 3: Verify in Home Assistant

```bash
# Check entity registry
cat ~/docker/mounts/homeassistant/.storage/core.entity_registry | \
  jq '.data.entities[] | select(.unique_id | contains("ADDRESS"))'

# Or use the HA API
curl -s http://localhost:8123/api/states | jq '.[].entity_id' | grep -i "device"
```

### Step 4: Add to HomeKit (if needed)

Edit `~/docker/mounts/homeassistant/configuration.yaml`:

1. **Add to `include_entities`** (whitelist):

```yaml
homekit:
  - name: "HASS Bridge YAML"
    port: 51828
    filter:
      include_entities:
        # ... existing entries ...
        - binary_sensor.0x54ef4410014966cf_presence # gz/presence/fp300
        - sensor.0x54ef4410014966cf_temperature
        - sensor.0x54ef4410014966cf_humidity
```

2. **Add to `entity_config`** (friendly names):

```yaml
entity_config:
  # ... existing entries ...

  binary_sensor.0x54ef4410014966cf_presence:
    name: "Gästezimmer Anwesenheit"
    # gz/presence/fp300 - Aqara FP300 Multi-Presence

  sensor.0x54ef4410014966cf_temperature:
    name: "Gästezimmer Temperatur"
```

3. **Restart Home Assistant**:

```bash
docker restart homeassistant
# Wait ~30s, check logs for errors
docker logs homeassistant --tail 50 2>&1 | grep -i homekit
```

---

## 🔥 Heating — tado (LOCAL via HomeKit, no cloud)

**Since 2026-08-02 (OPS-131)** the tado system is fully local. The cloud
integration was removed (device-code re-auth PITA + 100 req/day rate limit since
2026-01); the IB01 bridge is HomeKit-paired **directly to HA**
(`homekit_controller`), and the thermostats are re-exposed to Apple Home through
the HASS Bridge (`homekit:` block in `configuration.yaml`).

```
RU02 thermostats ──(868 MHz)── IB01 bridge ──(HomeKit/IP, local)── HA
                                                                    │
                                              Apple Home ──(HASS Bridge)──┘
```

- **Entities**: `climate.wohnzimmer`, `climate.schlafzimmer`, `climate.badezimmer`,
  `climate.kinderzimmer`, `climate.gastezimmer`, `climate.gastebad`,
  `climate.vorkuche`, `climate.wc` — same IDs as the old cloud entities, so
  dashboards + statestream topics (`homeassistant/climate/<room>/…`) are unchanged.
- **Devices** named `<Room> Tado` (room repeated on purpose — survives Apple
  room-loss). Bridge = `Vorraum Tado Bridge` (`IB3250129664`).
- Room ↔ Heizkreis ↔ RU02-serial mapping: Markus's heating spreadsheet
  (Heizkreis-Doku); wiring side is Pro4PM-Heizkreise (see OPS-31).
- 🔴 **HomeKit setup code**: sticker on the IB01 side, saved in 1Password.
  tado cannot regenerate it — losing it means a new bridge.
- 🔴 The bridge pairs to exactly **ONE** controller. It is paired to **HA** —
  never pair it to Apple Home directly again; Apple gets the thermostats via the
  HASS Bridge.
- The tado app/cloud is unused and unauthenticated. The cloud integration's
  rediscovery card in HA is set to "Ignore".
- Migration backup: `/home/mba/ha-config-backup-20260802-ops131.tgz`
  (pre-rename `.storage` + `configuration.yaml`; delete after the 30-day soak).

---

## 🏠 Room Abbreviations

| Code | German       | English            |
| ---- | ------------ | ------------------ |
| `bz` | Badezimmer   | Bathroom           |
| `ki` | Kinderzimmer | Children's room    |
| `vr` | Vorraum      | Hallway            |
| `sz` | Schlafzimmer | Bedroom            |
| `ez` | Esszimmer    | Dining room        |
| `ku` | Küche        | Kitchen            |
| `vk` | Vorküche     | Pre-kitchen        |
| `te` | Terrasse     | Terrace            |
| `dt` | Dachterrasse | Roof terrace       |
| `tg` | Tiefgarage   | Underground garage |
| `wc` | WC           | Toilet             |
| `gz` | Gästezimmer  | Guest room         |
| `gw` | Gäste WC     | Guest toilet       |

---

## 🔍 Debugging Commands

### Check Device State (MQTT)

```bash
# Get current state of a device
docker exec mosquitto mosquitto_sub -t "zigbee2mqtt/DEVICE_NAME" -C 1 -W 5

# Subscribe to all messages from a device
docker exec mosquitto mosquitto_sub -v -t "zigbee2mqtt/DEVICE_NAME/#"
```

### Check Device in Z2M Database

```bash
# Find device by address
cat ~/docker/mounts/zigbee2mqtt/database.db | tr "}" "\n" | grep "ADDRESS"

# Check state.json for current values
cat ~/docker/mounts/zigbee2mqtt/state.json | jq '."0xADDRESS"'
```

### Check Home Assistant Entities

```bash
# Find entities for a device
cat ~/docker/mounts/homeassistant/.storage/core.entity_registry | \
  jq '.data.entities[] | select(.unique_id | contains("ADDRESS")) | {entity_id, original_name}'
```

### View Logs

```bash
docker logs zigbee2mqtt --tail 50 | grep -i "ADDRESS"
docker logs homeassistant --tail 100 2>&1 | grep -i "homekit\|error"
docker logs nodered --tail 50
```

---

## 📋 HomeKit Bridge Configuration

**Location**: `~/docker/mounts/homeassistant/configuration.yaml`

### Structure

```yaml
homekit:
  - name: "HASS Bridge YAML"
    port: 51828 # Custom port (default is 51827)
    filter:
      include_entities:
        # Contact Sensors
        - binary_sensor.XXX_contact

        # Motion & Presence
        - binary_sensor.XXX_presence
        - binary_sensor.XXX_occupancy

        # Environmental
        - sensor.XXX_temperature
        - sensor.XXX_humidity

        # Climate
        - climate.XXX

        # Lights
        - light.XXX

        # Switches (can be configured as valves)
        - switch.XXX

        # Locks
        - lock.XXX

    entity_config:
      switch.XXX:
        name: "Friendly Name"
        type: valve # Configure switch as HomeKit valve
```

### Special Entity Types

- **Valves**: Use `type: valve` for irrigation switches
- **Locks**: Get a warning recommending accessory mode (can ignore)
- **Sensors**: Automatically detected based on device class

---

## 🏆 Naming & UX Best Practices

### HomeKit Naming

When exposing entities to HomeKit via Home Assistant, always **prefix the literal room name** to the entity name in `entity_config`.

- ✅ **DO**: `Terrasse D28`, `Esszimmer Ensis Oben`
- ❌ **DON'T**: `D28`, `Ensis Oben`

**Benefits:**

1. **Searchability**: Easier to identify devices in global search or lists.
2. **Error Detection**: If a device is moved to the wrong room in HomeKit, the prefix makes the mismatch immediately obvious.
3. **Smart Display**: HomeKit automatically trims the room name from the UI if it matches the room the device is assigned to (e.g., "Terrasse D28" in the "Terrasse" room displays simply as "D28").

### Zigbee2MQTT Naming

Use the convention: `room/type/device_name` (e.g., `bz/light/mirror`, `ku/plug/coffee`).
See [Room Abbreviations](#🏠-room-abbreviations) for codes.

---

## 🤖 AI Agent Best Practices

### Before Making Changes

1. **Always backup first**:

   ```bash
   cp ~/docker/mounts/homeassistant/configuration.yaml \
      ~/docker/mounts/homeassistant/configuration.yaml.bak
   ```

2. **Check current state**:

   ```bash
   grep -n "PATTERN" ~/docker/mounts/homeassistant/configuration.yaml
   ```

3. **Validate YAML after changes**:
   ```bash
   python3 -c "import yaml; yaml.safe_load(open('FILE'))"
   ```

### Making Edits

1. **Use Python for complex edits** (fish shell doesn't support heredocs):

   ```bash
   ssh server 'bash -c "python3 << EOF
   # Python script here
   EOF"'
   ```

2. **Use sed for simple line additions** (be careful with escaping):

   ```bash
   sed -i '/PATTERN/a NEW_LINE' file
   ```

3. **Always verify changes before restarting**:
   ```bash
   grep -A5 "PATTERN" configuration.yaml
   ```

### After Changes

1. **Restart the affected service**:

   ```bash
   docker restart homeassistant  # or zigbee2mqtt, nodered, etc.
   ```

2. **Check logs for errors**:

   ```bash
   docker logs SERVICE --tail 50 2>&1 | grep -i "error\|warning"
   ```

3. **Verify functionality**:
   ```bash
   # Check if HomeKit bridge loaded
   docker logs homeassistant 2>&1 | grep -i "homekit" | tail -5
   ```

---

## 🔐 Security Notes

- **MQTT credentials**: Stored in `/run/agenix/hsb1-mqtt-client-env` (agenix managed)
- **hsb1 service environment**: A value-free key-name inventory on 2026-08-12 confirmed that `hsb1-smarthome-env` holds MQTT and service API credentials, not a Home Assistant access token.
- **Agents' Home Assistant token**: agenix `hsb0-openclaw-hass-token` on **hsb0** (`/run/agenix/hsb0-openclaw-hass-token`), used in place by a node script on hsb0; the OpenClaw gateway that introduced it is retired (OPS-860). See PPM runbooks host-hsb0 and host-hsb1. The independent csb0 fleet-alert poller uses `HA_TOKEN_HSB1` from agenix `csb0-ops-alerts-env`.
- **Camera passwords**: Stored in `/run/agenix/hsb1-tapo-c210-env` (agenix managed)
- **Never commit secrets to git**

---

## 📱 Device Types & Entities

### Presence/Motion Sensors (Aqara)

| Model     | Entities Created                                                                       |
| --------- | -------------------------------------------------------------------------------------- |
| **FP1**   | `_presence`, `_device_temperature`                                                     |
| **FP1E**  | `_presence`, `_motion`, `_device_temperature`                                          |
| **FP300** | `_presence`, `_pir_detection`, `_temperature`, `_humidity`, `_illuminance`, `_battery` |
| **P1**    | `_occupancy`, `_illuminance`, `_device_temperature`                                    |

### Contact Sensors

| Model                 | Entities               |
| --------------------- | ---------------------- |
| **Aqara Door/Window** | `_contact`, `_battery` |

### Climate

| Type                   | Entities                                   |
| ---------------------- | ------------------------------------------ |
| **Generic Thermostat** | `climate.NAME` (uses switch + temp sensor) |

### Irrigation

| Type                | Entities                                   |
| ------------------- | ------------------------------------------ |
| **Gardeneer Valve** | `switch.ADDRESS`, `sensor.ADDRESS_battery` |

---

## 🎛️ Syncbox & IR Remote Control (Wohnzimmer)

### Architecture

```
physical IR remote --IR--> FLIRC USB on hsb1 --evdev--> ir-bridge.py (native systemd)
  │  TV keys   → Sony IRCC over HTTP → Bravia 192.168.1.137 (fast path, HA-independent)
  │  EVERY key → MQTT home/hsb1/ir-bridge/action + HA MQTT-Discovery device `flirc_hsb1`
  ▼
Home Assistant — device triggers (domain mqtt, type button_short_press, subtype <key>)
  ├── 🟦 blue   → automation "FLIRC - Blau - PS5 Sync" → Hue Sync Box PS5 input + sync
  ├── 🟨 yellow → automation "FLIRC - Gelb - PC Sync"  → Hue Sync Box PC input + sync
  └── tv_radio  → pixoo-189 scene toggle (see AUTOMATIONS.md)

Node-RED Tab "🎛️ Syncbox [wz]"  (independent path, also active)
  ├── Polls Syncbox every 5s  GET https://192.168.1.111/api/v1/execution/
  ├── Bearer token: env var SYNCBOX_BEARER_TOKEN (Node-RED env)
  ├── HomeKit bridge: n2h2n syncBox sync (on/off toggle)
  ├── HomeKit bridge: n2h2n syncBox Input1-4 (per-input switches)
  │     Input1 = frei (low bw)  Input2 = PC (high bw)
  │     Input3 = switch (low bw) Input4 = PS5 (high bw)
  └── "from ir remote - syncbox sync" link in
        → switch on hdmiSource → input2 (PC) / input4 (PS5)
        → bravia-ircc WakeUp → delay → Hdmi2  (Sony TV via Node-RED bravia node)
```

### Key Details

| What                  | Value                                                                          |
| --------------------- | ------------------------------------------------------------------------------ |
| Syncbox IP            | `192.168.1.111`                                                                |
| Syncbox API           | `https://192.168.1.111/api/v1/execution/` (self-signed TLS)                    |
| Auth                  | Bearer token in Node-RED env `SYNCBOX_BEARER_TOKEN`                            |
| FLIRC bridge          | hsb1 native systemd `ir-bridge` (`hosts/hsb1/ir-bridge.nix`)                   |
| IR bridge witness     | `ir-bridge-watch.timer` → Telegram (`hosts/hsb1/ir-bridge-watch.nix`, OPS-223) |
| HA MQTT device        | `flirc_hsb1` · action topic `home/hsb1/ir-bridge/action`                       |
| HA automations        | `automation.flirc_ps5_sync`, `automation.flirc_pc_sync`                        |
| Node-RED tab          | `🎛️ Syncbox [wz]`                                                              |
| Sony TV Node-RED node | `bravia-tv` → `wz-sony-tv`                                                     |

### FLIRC bridge (NIX-194)

The FLIRC is on **hsb1** via the native `ir-bridge` systemd service — IR → {Sony IRCC, MQTT}. Smart keys reach HA as **MQTT-Discovery device triggers** (device `flirc_hsb1`), not the old `sensor.flirc_bridge_last_key`. Full design + button map: PPM Knowledge `ir-sony-tv-bridge-hsb1`. (History: the FLIRC ran on a Pi-Zero "hsb2" Jan–Jun 2026; the old Node-RED `GLOBAL_FLIRC_RECEIVER` direct-USB path is obsolete.)

### Custom HA Component

`custom_components/huesyncbox` — provides the Syncbox integration (select entities for input, sync mode, entertainment area, intensity, LED indicator).

---

## 🔊 VLC Kiosk Audio Control (Babycam)

### Architecture (slightly insane but works™)

```
┌─────────────────┐     ┌──────────────┐     ┌─────────────────────────┐
│  Aqara Button   │────▶│   Node-RED   │────▶│   MQTT Topic            │
│  (double-press) │     │   (flow)     │     │   home/hsb1/kiosk-vlc-  │
└─────────────────┘     └──────────────┘     │   volume                │
                                             └───────────┬─────────────┘
                                                         │
                        ┌────────────────────────────────▼─────────────────┐
                        │  mqtt-volume-control.service (systemd)           │
                        │  - Subscribes to MQTT topic                      │
                        │  - Validates volume (0-512)                      │
                        │  - Sends telnet command to VLC                   │
                        └────────────────────────────────┬─────────────────┘
                                                         │
                        ┌────────────────────────────────▼─────────────────┐
                        │  VLC (kiosk user, fullscreen)                    │
                        │  - Telnet interface on 127.0.0.1:4212 only        │
                        │  - Fresh private runtime password each launch    │
                        │  - Shows RTSP camera stream                      │
                        └──────────────────────────────────────────────────┘
```

### Components

| Component           | Location                                  | Purpose                                |
| ------------------- | ----------------------------------------- | -------------------------------------- |
| **Aqara Button**    | Physical device                           | Triggers volume toggle on double-press |
| **Node-RED Flow**   | `~/docker/mounts/nodered/data/flows.json` | Listens for button, publishes MQTT     |
| **MQTT Topic**      | `home/hsb1/kiosk-vlc-volume`              | Message bus for volume commands        |
| **systemd service** | `mqtt-volume-control.service`             | Bridge between MQTT and VLC telnet     |
| **VLC Telnet**      | `127.0.0.1:4212`                          | Local-only `volume N` commands         |
| **VLC Display**     | X11 kiosk session                         | Shows camera on attached monitor       |

### MQTT Message Format

```bash
# On hsb1 while mqtt-volume-control is running; credentials stay in its
# kiosk-owned options file (0600 inside a 0700 runtime directory).
# Mute (volume 0)
sudo -u kiosk mosquitto_pub -o /run/mqtt-volume-control/mosquitto.options -t "home/hsb1/kiosk-vlc-volume" -m "0"

# Full volume (512)
sudo -u kiosk mosquitto_pub -o /run/mqtt-volume-control/mosquitto.options -t "home/hsb1/kiosk-vlc-volume" -m "512"

# 50% volume (256)
sudo -u kiosk mosquitto_pub -o /run/mqtt-volume-control/mosquitto.options -t "home/hsb1/kiosk-vlc-volume" -m "256"
```

### Files Involved

| File                                           | Purpose                                                                        |
| ---------------------------------------------- | ------------------------------------------------------------------------------ |
| `/run/agenix/hsb1-mqtt-client-env`             | MQTT credentials (MQTT_HOST, MQTT_USER, MQTT_PASS)                             |
| `/run/mqtt-volume-control/mosquitto.options`   | Private MQTT options for the volume listener                                   |
| `/run/babycam-watchdog-mqtt/mosquitto.options` | Private MQTT options recreated on each watchdog run                            |
| `/run/user/1001/kiosk-vlc/telnet-password`     | Random VLC control password, rotated on each autostart                         |
| `/run/user/1001/kiosk-vlc/vlcrc`               | Generated VLC settings, including loopback bind and preserved audio processing |
| `configuration.nix`                            | systemd service definition                                                     |
| `flows.json`                                   | Node-RED automation                                                            |

The two MQTT units have separate systemd runtime directories (0700), and unset
`MQTT_PASS` after writing their options files with umask 077. VLC's runtime
directory is also 0700; its password and config are 0600. Never print these files
or inspect process command lines. The launcher marks its VLC with the harmless
window-title argument `--video-title=hsb1-kiosk-babycam`; liveness checks use that
marker. VLC control no longer uses the Tapo camera credential. The generated
config preserves all nine former host-only settings, including equalizer and
compressor values; edit their source in `files/kiosk-autostart.sh`.

### Troubleshooting

```bash
# Check service status
systemctl status mqtt-volume-control

# View service logs
journalctl -t mqtt-volume-control -f

# Test MQTT manually
sudo -u kiosk mosquitto_pub -o /run/mqtt-volume-control/mosquitto.options -t "home/hsb1/kiosk-vlc-volume" -m "256"

# Test VLC telnet status without exposing the password in argv or logs.
# No trailing quit: VLC can close before flushing its response.
sudo -u kiosk bash -c '
  IFS= read -r vlc_password </run/user/1001/kiosk-vlc/telnet-password || exit 1
  printf "%s\nstatus\n" "$vlc_password" | timeout 10 nc -q 2 127.0.0.1 4212
'

# Must show 127.0.0.1:4212 only (no wildcard or IPv6 listener).
ss -H -ltn 'sport = :4212'
```

### ✅ Migration Complete (2025-11-28)

Hostname changed `miniserver24` → `hsb1`:

- **systemd service**: Listens on `home/hsb1/kiosk-vlc-volume` ✅
- **Node-RED flows**: Updated to `home/hsb1/kiosk-vlc-volume` ✅
- **DNS alias**: `miniserver24` still resolves (legacy, remove after 2025-12-28)

---

## 🔄 System Updates & Restarts

### After NixOS Rebuild

The kiosk display (babycam) may go blank after `nixos-rebuild switch`:

```bash
# Restart display manager to restore kiosk
sudo systemctl restart display-manager.service

# Verify VLC is running
pgrep -u kiosk -f -- '--video-title=hsb1-kiosk-babycam( |$)'
```

### Known Non-Critical Warnings

These warnings appear after rebuild but are harmless:

| Warning                            | Cause                     | Impact                    |
| ---------------------------------- | ------------------------- | ------------------------- |
| `suid-sgid-wrappers.service`       | Restic capability setting | None (restic still works) |
| `systemd-zram-setup@zram0.service` | ZRAM swap restart         | None (16GB RAM is plenty) |

### Shell Differences (fish vs bash)

The default shell is **fish**. When sourcing `.env` files:

```bash
# ❌ Won't work in fish
source /run/agenix/hsb1-mqtt-client-env

# ✅ Use bash instead
bash -c 'source /run/agenix/hsb1-mqtt-client-env && echo $MQTT_HOST'
```

---

## 🔄 Common Workflows

### Add Presence Sensor to HomeKit

1. Pair device → Z2M assigns address
2. Rename in Z2M config (room/presence/model)
3. Find HA entities: `binary_sensor.ADDRESS_presence`
4. Add to HomeKit `include_entities`
5. Add to HomeKit `entity_config` with German name
6. Restart HA, verify in logs

### Troubleshoot Missing Device

1. Check Z2M logs: `docker logs zigbee2mqtt | grep ADDRESS`
2. Check database: `grep ADDRESS ~/docker/mounts/zigbee2mqtt/database.db`
3. Check state: `cat state.json | jq '."0xADDRESS"'`
4. Check MQTT: `mosquitto_sub -t "zigbee2mqtt/DEVICE/#"`

### Update Device Configuration

1. Edit Z2M `configuration.yaml` for device settings
2. Edit HA `configuration.yaml` for HomeKit exposure
3. Restart appropriate container
4. Verify in logs

---

## Round overlay API and offline fake (OPS-858)

`GET /overlay?hub=round` returns JSON priority/base/output/loop status without
device I/O. POST and DELETE are query-only, with exactly one
`X-Nightlight: 1`, empty body, no Transfer-Encoding and either absent
Content-Length or one literal `0`. Existing peer/Host/Origin/fetch-site guards
apply. Only this route supports GET/POST/DELETE; HEAD/PUT/PATCH return 405
with `Allow: GET, POST, DELETE` (HEAD has no body). `HEAD /` stays 501 and
OPTIONS stays 403. NDJSON Accept never changes the overlay JSON response.

POST requires exactly `hub=round`, `boot_id` (32 lowercase hex),
`if_revision` (canonical uint53 decimal), `lease_id` (1–64 letters, digits,
`.`/`_`/`:`/`-`), `pattern=blink`, nonblack six-hex `rgb`, integer `bri=1..100`,
`period_ms=1000..5000` in 100 ms increments and `ttl_s=5..60`. DELETE requires
only hub/boot/revision. Duplicate, unknown, blank, malformed or noncanonical
parameters and target length over 2048 are refused with 400 `invalid_overlay`.
Both mutations increment revision, even a clear when already inactive.
Expiry increments it once; restart changes boot. Old CAS values return 409
`overlay_conflict` plus current full status; clients GET/reconcile after
ambiguous delivery rather than blindly retrying. No request replay cache exists.

Successful status always includes `ok,hub,boot_id,revision,overlay,base,output,
restore_pending,restore_fallback,loop,last_error`. Inactive overlay is exactly
`{active:false}`. Active status adds owner `call`, lease ID, blink pattern,
RGB, requested/effective brightness, period, remaining milliseconds and phase.
Output identifies the last actual base/visual generation, RGB, brightness and
ACK confirmation, which never transfers to a newer base. Unavailable controller,
startup cleanup or dead loop refuses grants with 503 `overlay_unhealthy`;
invalid/checkpoint storage uses 503 `base_state`. Logical CAS clear remains
available during faults. No reply claims physical arrival.

During priority, ordinary set/apply returns HTTP 200 `ok:true` plus
`accepted:true,confirmed:false,deferred:true,defer_reason,base_generation,base,
overlay`; held-back primary has `reply:null,versuche:0`. If a real primary ACK
preceded a held-back echo, its reply/attempt count is preserved. Streamed
acceptance announces each attempt before discovery and ends with one final
frame; an immediately held attempt emits no progress. A grant arriving during
discovery can follow an announced attempt but still yield `versuche:0`, since
that counter includes only actual sends. Offline hubs retain all four progress
frames. A progress callback error aborts the request without a device retry.
The page displays
base controls, saved priority/restoration messages and a basis preview for
suppressed Desk frames. Once the polled overlay becomes inactive, a stale
suppressed frame reads “Basisvorschau · nicht bestätigt” until the engine
updates it; the priority label does not linger. Raw readback remains
approximate. See the
[recovery and rollback runbook](RUNBOOK.md#leased-round-call-overlay-ops-858).

The CI `LightsFake` uses `_raw_transport` below the real `call` guard
for round RGB. A thin call wrapper retains the baseline logical-call fake
for all other hub/command paths, including their one-record semantics and
simulated delays without production retry sleeps. The guarded round adapter
invokes the same before-dispatch admission callback as production immediately
before simulated send. The harness explicitly starts and
closes/joins `start_overlay(bootstrap=...)` while `serve()` stays blocked and
its Desk engine stays stopped. Its declared initial round light seeds RAM via
an internal Python argument; this injection has no HTTP/environment switch.
Startup and idle `/overlay` reads produce no fake device-call records.
Later control `state.lights.round` updates also update the base used for
restoration; they send no RGB command themselves. Existing scenario queues, progress/errors, request/device records, credential-environment
refusal and datagram/non-loopback/DNS audit guards remain active. Lease/CAS
query values are recorded only for the nightlight `/overlay` route. They remain redacted on Farbspiel and other routes; JSON-body
redaction retains its existing field set.
An NDJSON `stream_cut` with `after_progress` cuts before any fake device record
or light mutation, including on guarded round RGB.

Run T117 `--local-only` with Bash 5 for Python guard/lease/fencing/recovery and
threaded smoke tests, CJS UI tests and Nix parse checks, with no NixOS build.
The separate `test_hsb1_lights_fake.py` gate remains required, including its
`HSB1_LIGHTS_REQUIRE_LOOPBACK=1` authorized CI run. Full scoped/flake evaluation,
concrete cross-family review, the independently owned bridge tests and physical
commissioning remain later gates; no deployment follows from offline success.

---

## 📚 Related Documentation

- [Zigbee2MQTT Docs](https://www.zigbee2mqtt.io/)
- [Home Assistant HomeKit](https://www.home-assistant.io/integrations/homekit/)
- [Node-RED Docs](https://nodered.org/docs/)

---

**Maintainer**: Markus Barta  
**Server**: hsb1 (192.168.1.101)  
**133+ Zigbee Devices** | **11 Docker Containers** | **HomeKit Bridge** | **Babycam Kiosk**
