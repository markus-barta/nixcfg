# hsb1 - Home Automation Server

## Purpose

Home automation hub running Node-RED, Zigbee2MQTT, MQTT broker, and related services.

## Quick Reference

| Item                               | Value                                                    |
| ---------------------------------- | -------------------------------------------------------- |
| **Hostname**                       | `hsb1`                                                   |
| **Model**                          | Mac mini 2014 (Late 2014)                                |
| **CPU**                            | Intel Core i7-4578U @ 3.00GHz (2C/4T)                    |
| **RAM**                            | 16 GB (15 GiB usable)                                    |
| **Storage**                        | 512 GB Apple SSD (465.9 GB usable)                       |
| **Filesystem**                     | ZFS (zroot pool, 12% used)                               |
| **Static IP**                      | `192.168.1.101/24`                                       |
| **Gateway**                        | `192.168.1.1` (TP-Link Omada)                            |
| **DNS**                            | `192.168.1.99` (hsb0) + `1.1.1.1` (fallback)             |
| **Web Interface - Node-RED**       | [http://192.168.1.101:1880](http://192.168.1.101:1880)   |
| **Web Interface - Zigbee2MQTT**    | [http://192.168.1.101:8888](http://192.168.1.101:8888)   |
| **Web Interface - Apprise**        | [http://192.168.1.101:8001](http://192.168.1.101:8001)   |
| **SSH Access**                     | `ssh mba@192.168.1.101` or `ssh mba@hsb1.lan`            |
| **Network Interface**              | `enp3s0f0`                                               |
| **ZFS Host ID**                    | `dabfdb01`                                               |
| **User**                           | `mba` (Markus Barta)                                     |
| **Role**                           | `server-home` (via `serverMba.enable`)                   |
| **Exposure**                       | LAN-only (192.168.1.0/24)                                |
| **Web Interface - Home Assistant** | [http://192.168.1.101:8123](http://192.168.1.101:8123)   |
| **Web Interface - Scrypted**       | [http://192.168.1.101:10443](http://192.168.1.101:10443) |
| **Aqara nightlight UI**            | [http://192.168.1.101:8765](http://192.168.1.101:8765)   |
| **Farbspiel UI**                   | [hausnetz, Control](http://hausnetz.lan/#/control)       |
| **Farbspiel API**                  | `192.168.1.101:8766`, API only since contract v3         |

## Features

| ID  | Technical               | User-Friendly                                 | Test |
| --- | ----------------------- | --------------------------------------------- | ---- |
| F00 | NixOS Base System       | Stable system foundation with generation mgmt | T00  |
| F01 | Node-RED                | Home automation flows and logic               | T04  |
| F02 | Zigbee2MQTT             | Zigbee device management                      | T04  |
| F03 | MQTT Broker (Mosquitto) | Message broker for IoT devices                | T04  |
| F04 | Home Assistant          | Main home automation hub                      | T04  |
| F05 | Scrypted                | Camera/NVR/HomeKit bridge                     | T04  |
| F06 | VLC Kiosk Mode          | Camera viewing on connected display           | T118 |
| F07 | APC UPS Monitoring      | UPS status via MQTT                           | T118 |
| F08 | ZFS Storage             | Reliable storage with compression & snapshots | -    |
| F09 | Aqara nightlight        | Local gateway light and quiet built-in sounds | T117 |
| F10 | Farbspiel               | Dining-room colour play with manual override  | T134 |

The native `aqara-nightlight.service` (OPS-496) also listens on loopback and
`100.64.0.7:8765` for tailnet clients. Hub labels **KI-18FB** (`plug`,
`192.168.1.106`, Kinderzimmer), **WZ-594F** (`round`, `192.168.1.108`, Wohnzimmer) and
**KG-5632** (`kg`, `192.168.1.107`, KG = Kinderzimmer Groß) map to stable API
handles. Per-hub brightness limits are **WZ/round 50%** and
**KI/plug and KG/kg 100%**. Every light command, including presets, signal tests, desk colour cycles and animation
steps, clamps to that hub's maximum. Light-setting replies expose effective
`bri` and `capped`; settings replies expose the per-hub `max_bri` map. The page's
brightness and rule sliders use those limits. The self-contained responsive page
has Kind/Erwachsen and Hell/Dunkel looks; Kind and KI-18FB are the first-visit defaults. Hub choice,
mode and theme are remembered on the device. Phone tabs are remembered per hub;
the fixed status/tab bar leaves scrolling to bottom sheets. Desktop keeps columns.
The Signal lamp preview has a device-local pause and starts paused under reduced motion.
The `nacht` place defaults to **5C0701 at 44%** for all three hubs. Erwachsen can
save, rename, reset and manage up to six fixed-ID places per hub; `/presets`
returns ordered arrays, and `/apply?hub&preset=<id>` applies any saved place.
Old single-Nachtlicht files migrate atomically and preserve their saved values.
KI-18FB and KG-5632 default to Nachtlicht use; WZ-594F defaults to Desk-Signal use.
Existing two-hub v3.3 settings and preset arrays get KG defaults in memory;
reads do not write. The first explicit write to each file persists KG while retaining
the existing hub entries. Background writes consume sound generations without
persisting a missing KG entry. KG has no desks, keys or automatic sound by default; no
automations are added. Back up `settings.json` and `presets.json` before activation
for rollback to a two-hub build (see the runbook).
Without the separately owned poller feed, Desk-Signal shows **Unbekannt** at
5%, never Aus. Per-hub use, signal rules and automatic audio persist server-side.
Vienna quiet hours are 20:00–07:30; automatic sound starts off.
Existing acting endpoints accept **GET or POST** with exactly one `X-Nightlight: 1`;
GET-with-header remains deprecated HA compatibility. Loopback HA `/apply` needs
no Origin or extra CSRF token; unknown/unsaved presets never call a hub. All
Host/Origin/fetch guards, OPTIONS denial and the script-hash CSP remain in place.
Tap controls lock immediately; drags coalesce at most once per second and skip
an unchanged value on release. Off-state brightness and colour edits recover
the hub's last acknowledged nonblack colour, falling back to its `nacht` colour.
`/get` keeps raw readback and exposes this recovery colour as `last_rgb`. Every
slider uses an 80 px row, 20 px track and 40 px thumb. Manual tones cap at **40%**
and support an optional 200–3000 ms stop timer; automatic audio caps at 15%.
StateDirectory contains the reserved-ID counter, named presets, settings and
atomic per-hub `last-color-<hub>.json` recovery records.
v3.3 supports zero or more desks: each supplies its colour; shared urgency rules
set brightness/mode/Takt. Only desks at the highest urgency participate in
multiple-colour cycling. Validated old matrices migrate atomically once, retaining
the full matrix as history. Desk key POSTs require the adult-view assertion and
the existing network guards. Keys are write-only, in a 0700 `desk-keys/` directory
with 0600 files, excluded from off-host restic. **Key tests and saves currently
refuse:** OPS-502 must supply a reviewed counts-only capability verifier. Neither
a successful connection nor a client scope assertion substitutes for that proof.
Until its poller exists, desk rows show **keine Daten** and the lamp remains
Unbekannt. See the runbook for input, restore and revocation contracts.
Preserve all state on restart and prepare a reviewed schema/ID rollback before
release; never restore an older counter. No deployment is part of this change.
Because hsb1's firewall is disabled, the service uses explicit address binds,
systemd IP filters and an HTTP peer allowlist. See [Smart Home](docs/SMARTHOME.md#aqara-nightlight-ops-496)
and the [runbook](docs/RUNBOOK.md#aqara-nightlight-ops-496) for API and activation checks.

---

## Configuration Management

### Deploying Changes

```bash
# On hsb1
cd ~/Code/nixcfg
git pull
just switch
```

### Useful Justfile Commands

```bash
# Switch configuration
just switch

# Update flake inputs and rebuild
just upgrade

# Clean up old generations
just cleanup

# View all available commands
just --list
```

**Documentation:**

- [Repository README](../../docs/README.md) - Complete NixOS configuration guide and justfile commands
- [Runbook](../../docs/RUNBOOK-hsb1.md) - Operational procedures

---

## Network Configuration

### DNS Resolution

- **Primary DNS**: hsb0 (192.168.1.99) running AdGuard Home
- **Fallback DNS**: Cloudflare (1.1.1.1)
- **Managed by**: NetworkManager (NixOS configured nameservers)
- **Docker containers**: Inherit DNS from host `/etc/resolv.conf`

### Static Hosts

Custom DNS entries for devices without proper DHCP hostnames:

- `192.168.1.32` - kr-sonnen-batteriespeicher (solar battery)
- `192.168.1.102` - vr-opus-gateway (voice assistant)
- `192.168.1.159` - wz-pixoo-64-00 (display)
- `192.168.1.189` - wz-pixoo-64-01 (display)

### Firewall

**Status**: Disabled (HomeKit compatibility issues)

If re-enabled, open ports: 80, 443, 1880, 1883, 5223, 5353, 9000, 51827, 554

Note: fail2ban also disabled. This is acceptable for LAN-only server.

---

## Hardware Specifications

### System Details

- **Model**: Mac mini Late 2014 (Intel-based)
- **CPU**: Intel Core i7-4578U @ 3.00GHz
  - 2 cores, 4 threads (2 threads per core)
  - Haswell architecture (4th generation)
  - **Higher performance** than hsb0/hsb8 (i7 vs i5)
- **RAM**: 16 GB DDR3 (15 GiB usable)
  - **Double the RAM** of hsb0/hsb8
- **Storage**: Apple SSD SM0512G
  - **Type**: SSD (Solid State Drive)
  - **Capacity**: 512 GB (465.9 GB usable)
  - **Interface**: PCIe (faster than SATA)
  - **Status**: Non-rotating (ROTA=0), confirmed SSD
  - **Largest capacity** of all three servers
- **Network**: Gigabit Ethernet (enp3s0f0)
- **Bluetooth**: Enabled
- **USB**: FLIRC IR-USB receiver, APC UPS connected

### Software

- **OS**: NixOS 25.11 (Xantusia)
- **Kernel**: Linux 6.17.8
- **Architecture**: x86_64 GNU/Linux
- **ZFS Host ID**: `dabfdb01`
- **Uptime**: Long-running (home automation requires stability)

### Disk Layout

```text
NAME     SIZE   TYPE  MOUNTPOINT        ROTA  MODEL
sda      465.9G disk                    0     APPLE SSD SM0512G
├─sda1   1M     part  (BIOS boot)       0
├─sda2   500M   part  /boot             0
└─sda3   465.4G part  (ZFS zroot)       0
zram0    7.8G   disk  [SWAP]            0
```

### ZFS Configuration

```text
Pool: zroot
Size: 464 GB total
Allocated: 59.9 GB (12% used)
Free: 404 GB available
State: ONLINE (healthy)
Health: No known data errors
Disk: wwn-0x5002538900000000-part3 (465.4 GB)
Fragmentation: 55% (higher due to active use)
Dedup: 1.00x (disabled)
Compression: Enabled (lz4)

Filesystems:
- zroot/root  → /      (system root)
- zroot/nix   → /nix   (Nix store)
- zroot/home  → /home  (user data)
```

### Media and Archive Storage

The `media/archive` dataset at `/srv/archive` holds private and work backups.
It is deliberately outside `/srv/media`, which Plex mounts at `/media:ro`, so
Plex never sees these backups. Samba exposes it as `[archive]` for `markus`,
with the same writable `mba:users` ownership, masks and Finder refusal rules as
the `[media]` share.

Like the other `media/*` datasets, it is created imperatively, outside disko:

```bash
sudo zfs create -o mountpoint=/srv/archive media/archive
sudo chown mba:users /srv/archive
sudo chmod 0775 /srv/archive
```

### Performance Comparison

| Feature         | hsb1                    | hsb0                   | hsb8                   |
| --------------- | ----------------------- | ---------------------- | ---------------------- |
| **CPU**         | i7-4578U @ 3.00GHz      | i5-2415M @ 2.30GHz     | i5-2415M @ 2.30GHz     |
| **Generation**  | 4th gen (Haswell)       | 2nd gen (Sandy Bridge) | 2nd gen (Sandy Bridge) |
| **RAM**         | 16 GB (2x others)       | 8 GB                   | 8 GB                   |
| **Storage**     | 512 GB Apple SSD (PCIe) | 250 GB Samsung (SATA)  | 120 GB Kingston (SATA) |
| **Performance** | Best                    | Good                   | Good                   |

**hsb1 is the most powerful server** in the home infrastructure, making it ideal for home automation, Docker containers, and demanding services.

---

## Docker Services

Services use host or bridge networking as declared in `docker/compose-spec.nix`:

| Service                 | Purpose                                                | Ports      |
| ----------------------- | ------------------------------------------------------ | ---------- |
| **apprise**             | Notifications                                          | 8001       |
| **fritz-tripwire**      | Fritz!Box anomaly witness                              | 9000       |
| **funkeykid**           | Educational keyboard service                           | 8081       |
| **homeassistant**       | Main automation hub                                    | 8123       |
| **hsb1-home**           | HostDash static dashboard                              | 80         |
| **matter-server**       | Matter protocol                                        | 5580       |
| **mosquitto**           | MQTT broker                                            | 1883, 9001 |
| **nodered**             | Home automation flows                                  | 1880       |
| **opus-stream-to-mqtt** | OPUS gateway to MQTT bridge                            | -          |
| **opusweb**             | OPUS web application                                   | 3102       |
| **pharos-beacon**       | Fleet observation reporter                             | -          |
| **pixdcon2-edge**       | Pixdcon 2 display control                              | 8080       |
| **plex**                | Media server                                           | 32400      |
| **restic-cron-hetzner** | Backups to Hetzner                                     | -          |
| **scrypted**            | Camera/NVR/HomeKit bridge                              | 10443      |
| **smtp**                | Mail relay                                             | 25         |
| **turbogmailify**       | Residue mail bridge: Hover INBOX → Gmail API (OPS-196) | -          |
| **zigbee2mqtt**         | Zigbee bridge                                          | 8888       |

PIXD-117 retires v1 completely. v2 keeps the existing `http://192.168.1.101:8080/`
bookmark. `~/docker/mounts/pixdcon/` keeps the folders v2 mounts; the unmounted v1
leftovers are archived (OPS-830); see the
[retirement and rollback procedure](docs/RUNBOOK.md#pixdcon2-edge-pixd-117) before switching.

## Native Services

- **APC UPS Monitoring**: USB-connected UPS with MQTT status publishing (every 1 min)
- **VLC Kiosk Mode**: Auto-login `kiosk` user for camera viewing (fullscreen)
- **MQTT Volume Control**: Controls VLC volume via MQTT topic `home/hsb1/kiosk-vlc-volume`
- **VLC Control Security (OPS-558)**: Telnet binds to `127.0.0.1:4212` with a fresh runtime password on each kiosk launch. MQTT clients use private options files; passwords stay out of argv. See the [cut-over checks](./docs/RUNBOOK.md#kiosk-babycam-control-cut-over-ops-558).
- **ZFS**: Auto-scrubbing enabled
- **FLIRC IR-USB**: Remote control support
- **Bluetooth**: Enabled
- **Child Keyboard Fun**: ACME BK03 Bluetooth keyboard for interactive sound playback (see below)

### Child's Bluetooth Keyboard Fun System

Interactive system that plays sounds when keys are pressed on the ACME BK03 Bluetooth keyboard.

**Hardware**: ACME BK03 (MAC: `20:73:00:04:21:4F`) at `/dev/input/event0`

**Setup**:

1. Create sound directory:

   ```bash
   mkdir -p ~/funkeykid-sounds
   # Add .wav files to this directory
   ```

2. Create configuration file:

   ```bash
   sudo cp /home/mba/Code/nixcfg/examples/funkeykid.env /etc/funkeykid.env
   sudo nano /etc/funkeykid.env
   ```

3. Enable the service in `configuration.nix`:

   ```nix
   services.funkeykid.enable = true;
   ```

4. Rebuild and test:
   ```bash
   just switch
   sudo systemctl status funkeykid
   ```

**Configuration**: Edit `/etc/funkeykid.env` to map specific keys to specific sounds.

**Pairing**: See [Runbook - Bluetooth Devices](./docs/RUNBOOK.md#bluetooth-devices) for BK03 pairing instructions.

## Relationship with hsb0

hsb1 depends on hsb0 for:

- **DNS Resolution**: All DNS queries → AdGuard Home (192.168.1.99)
- **DHCP**: Static lease assigned by hsb0
- **Ad-blocking**: Network-wide filtering via AdGuard Home

If hsb0 is down:

- DNS falls back to Cloudflare (1.1.1.1)
- Static IP remains functional
- Ad-blocking unavailable

---

## Useful Commands

```bash
# Check DNS resolution
dig @192.168.1.99 google.com
cat /etc/resolv.conf

# Docker containers
docker ps
docker logs -f nodered

# Service status
systemctl status apcupsd
journalctl -u mqtt-volume-control -f

# ZFS
zpool status

# Network
nmcli connection show enp3s0f0
ip addr show enp3s0f0
```

## Related Documentation

- [hsb0 README](../hsb0/README.md) - DNS/DHCP server
- [Repository README](../../docs/README.md) - NixOS configuration guide
- [Runbook](../../docs/RUNBOOK-hsb1.md) - Operational procedures
