# Infrastructure Reference

Central reference for all hosts, relationships, and configuration patterns.

---

## 🏗️ Configuration Architecture

Most hosts in this repo follow a layered configuration pattern:

1.  **Hokage (Base)**: Core system management (users, SSH, base packages, security).
2.  **Uzumaki (Personalization)**: User-specific tooling (fish, zellij, themes) and role-based defaults (server/desktop).
3.  **Host Specifics**: `configuration.nix` in the host directory for IP addresses, ZFS pools, and specific services.

### 📦 Docker Orchestration vs. NixOS

While some services are managed directly by NixOS (e.g., `openssh`, `zfs`), others run in **Docker Compose**.

**Why Docker?**

- Legacy compatibility (Node-RED flows, Mosquitto data).
- Portability between VPS providers (Netcup, Hetzner).
- Separation of concerns.

**How it's Managed**

- Compose files are stored in `hosts/<hostname>/scripts/docker-compose.yml`.
- **CRITICAL**: Do NOT manually edit files on the server.
- **Workflow**:
  1. Edit the compose file locally.
  2. Commit and push to GitHub.
  3. `git pull` on the host.
  4. `docker compose up -d`.

### 🔐 Secret Management (Agenix)

Secrets are never stored in plain text.

1.  **Agenix (Tier 1)**: Encrypted `.age` files in the private repo `markus-barta/nixcfg-secrets` (flake input `nixcfg-secrets`, OPS-846).
2.  **Decryption**: Handled by NixOS during activation.
3.  **Runtime**: Secrets appear in `/run/agenix/`.
4.  **Docker Integration**: Compose files reference `/run/agenix/<secret>` for environment variables and password files.

---

## 🚦 Traefik Architecture

Traefik acts as the global reverse proxy and edge router.

### 🔧 Components

- **NixOS Role**: Handles the `traefik` binary (if not using container) and firewall (80, 443, 8883).
- **Docker Role**: Traefik usually runs as a container to auto-discover other services via the **Docker Socket Proxy**.

### ⚙️ Configuration Patterns

1.  **Static Config** (`static.yml`): Entrypoints, providers (Docker, File), and certificate resolvers (ACME/Cloudflare).
2.  **Dynamic Config** (`dynamic.yml`): Middlewares (e.g., `cloudflarewarp`, `authelia`) and non-Docker services.
3.  **Certificates**: Managed via ACME with DNS-01 challenge (Cloudflare token).

### 🚨 Migration Note (csb0)

On `csb0`, Traefik config was historically managed via local files (`~/docker/traefik/`) not in git. These are being transitioned to Nix-managed paths or committed to the repository to prevent "directory mount" errors in Docker Compose.

---

## 🖥️ Host Inventory

### NixOS Servers

| Host     | Role                                 | IP            | SSH Command                    | Criticality |
| -------- | ------------------------------------ | ------------- | ------------------------------ | ----------- |
| **hsb0** | DNS/DHCP (OpenClaw retired, OPS-860) | 192.168.1.99  | `ssh mba@hsb0.lan`             | 🔴 HIGH     |
| **hsb1** | Home Automation                      | 192.168.1.101 | `ssh mba@hsb1.lan`             | 🟡 MEDIUM   |
| **hsb3** | Spare Pi 3B (ex-raspi02)             | 192.168.1.97  | `ssh mba@hsb3` / `100.64.0.5`  | 🟢 LOW      |
| **hsb8** | Parents' Server (offsite)            | 192.168.1.100 | `ssh mba@hsb8.lan`             | 🟡 MEDIUM   |
| **hsb9** | Parents-in-law Server (offsite)      | 192.168.1.200 | `ssh mba@hsb9.lan`             | 🟡 MEDIUM   |
| **csb0** | Cloud Smart Home                     | 89.58.63.96   | `ssh mba@cs0.barta.cm -p 2222` | 🔴 HIGH     |
| **csb1** | Cloud Apps (Docmost/Paperless/PPM)   | 152.53.64.166 | `ssh mba@cs1.barta.cm -p 2222` | 🟡 MEDIUM   |

### NixOS Desktops

_None._ gpc0 (the only NixOS desktop) was retired 2026-07 → **stm2607**, a SteamOS gaming appliance managed under **OPS/Pharos** — no longer a nixcfg NixOS host (see OPS-17).

### Additive `markus` SSH Routes

Existing bare aliases and documented recovery commands remain `mba` during the
additive phase. Use explicit `markus` aliases when testing or using the new
login:

- LAN-style hosts: `<host>-markus`, `<host>-markus-lan`, `<host>-markus-ip`,
  and `<host>-markus-ts` for `hsb0`, `hsb1`, `hsb3`, `hsb8`, and `hsb9`.
- Cloud hosts: `csb0-markus`, `csb0-markus-ip`, `csb0-markus-ts`,
  `csb1-markus`, `csb1-markus-ip`, and `csb1-markus-ts` on port 2222.

### macOS Machines (home-manager only)

| Host     | Role                     | User | Git Default |
| -------- | ------------------------ | ---- | ----------- |
| **mbp0** | Private MacBook (M5 Max) | mba  | Personal    |

---

## 🔗 SSH Host Nicknames

Shorter aliases for commonly accessed hosts:

| Nickname | Full Hostname | Purpose          | LAN address               |
| -------- | ------------- | ---------------- | ------------------------- |
| `hsb0`   | hsb0          | Home DNS/DHCP    | `hsb0.lan`                |
| `hsb1`   | hsb1          | Home Automation  | `hsb1.lan`                |
| `hsb3`   | hsb3          | Spare Pi 3B      | `hsb3.lan` / `100.64.0.5` |
| `csb0`   | csb0          | Cloud Smart Home | `cs0.barta.cm`            |

### SSH Connection Examples

> 🔴 **MagicDNS is permanently OFF** — `*.ts.barta.cm` does **not** resolve and never
> will (it broke agent sessions). Reach tailnet hosts by **IP**, read live from
> `tailscale status`. Never hardcode a tailnet IP — they are not guaranteed stable.

```bash
# On the LAN
ssh mba@hsb1.lan

# From anywhere, over the tailnet — look the IP up first
tailscale status                # macOS: /Applications/Tailscale.app/Contents/MacOS/Tailscale status
ssh mba@100.64.0.7              # example only — use the IP that `tailscale status` prints
ssh -p 2222 mba@<csb0-or-csb1-ip>   # cloud servers keep :2222 on the tailnet too
```

### How LAN→Tailscale Fallback Works

1. **At home/office:** Connects via LAN (fast, direct)
2. **Remote/coffee shop:** Auto-fallbacks to Tailscale after 2s
3. **Zellij integration:** All aliases include `zellij attach` for session persistence

**🌐 Pro tip:** Away from the LAN, go over the tailnet **by IP** (`tailscale status` →
copy the address). `*.ts.barta.cm` names are dead — see the MagicDNS note above.

**Note:** SSH config is declaratively managed in `modules/shared/ssh-fleet.nix`.

---

## 📊 Relationships & Dependencies

```text
                    ┌─────────┐
                    │  hsb0   │ DNS/DHCP for all home hosts
                    │ (DNS)   │
                    └────┬────┘
                         │
        ┌────────────────┼────────────────┐
        ▼                ▼                ▼
   ┌─────────┐      ┌─────────┐      ┌─────────┐
   │  hsb1   │      │ stm2607 │      │  hsb8   │
   │ (Auto)  │      │ (Steam) │      │(Parents)│
   └─────────┘      └─────────┘      └─────────┘


   ┌─────────┐           ┌─────────┐
   │  csb0   │           │  csb1   │
   │ (Smart) │           │ (Apps)  │
   └─────────┘           └─────────┘
```

### Key Relationships

| Dependency                 | Impact if Down                              |
| -------------------------- | ------------------------------------------- |
| hsb0 → all home hosts      | DNS resolution fails, DHCP renewals fail    |
| hsb0 NCPS → all home hosts | Slower rebuilds (WAN speed), no LAN caching |

---

## 🔗 Headscale VPN (Mesh Network - Access from ANYWHERE)

Self-hosted Tailscale control server on csb0. Provides mesh VPN across all hosts - **reachable from anywhere with internet**.

- **Control server**: `https://hs.barta.cm` (csb0, Docker)
- **MagicDNS**: 🔴 **permanently disabled** — it broke agent sessions. `*.ts.barta.cm`
  does not resolve. Address tailnet hosts by **IP**, read live from `tailscale status`.
- **IP range**: `100.64.0.0/10`
- **Server docs**: See `hosts/csb0/docs/RUNBOOK.md` → Headscale section

### Why Use Tailscale?

| From Location  | LAN (.lan)       | Internet (barta.cm) | Tailscale (by IP) |
| -------------- | ---------------- | ------------------- | ----------------- |
| 🏠 Home        | ✅ Works         | ✅ Works            | ✅ Works          |
| 🏢 Office      | ❌ Not reachable | ✅ Works            | ✅ Works          |
| ☕ Coffee shop | ❌ Not reachable | ❌ Not reachable    | ✅ Works          |
| 📱 Mobile      | ❌ Not reachable | ❌ Not reachable    | ✅ Works          |

**Always use Tailscale when LAN doesn't work** — by IP, never by `*.ts.barta.cm`.

### Connected Nodes

🔴 **No static node list here — it goes stale and there is no MagicDNS name to fall
back on.** Query the live sources instead:

```bash
tailscale status   # macOS: /Applications/Tailscale.app/Contents/MacOS/Tailscale status
```

`tailscale status` prints each node's tailnet IP and flags dead ones as
`offline, last seen …`. **Pharos** (<https://pharos.barta.cm>) is the canonical
fleet inventory. Note that gpc0 was retired → `stm2607` (OPS-17).

<!-- miniserver-bp moved out of this repo on 2026-05-02 (INSPR-24) -->

### Adding a New Node

**1. Generate a pre-auth key on csb0:**

```bash
# Long-lived reusable key (stored in 1Password!)
ssh mba@cs0.barta.cm -p 2222 \
  "docker exec headscale headscale preauthkeys create --user <username> --reusable --expiration 87600h"
```

> The user is baked into the key at creation time. No `--user` needed on the client.

**2. Connect the device:**

```bash
# macOS (use the .app CLI, NOT brew's tailscale)
/Applications/Tailscale.app/Contents/MacOS/Tailscale up --login-server https://hs.barta.cm --authkey <KEY>

# NixOS (requires services.tailscale.enable = true; deployed first)
sudo tailscale up --login-server https://hs.barta.cm --authkey <KEY>
```

**3. Verify:**

```bash
# On the new node
tailscale status

# On csb0 (list all nodes)
ssh mba@cs0.barta.cm -p 2222 "docker exec headscale headscale nodes list"
```

---

## 🛠️ Build & Deployment

### Build Platforms

**NixOS configurations can only be built on NixOS hosts.**

| Host             | Can Build NixOS?                                     | Speed                   | Recommended For                            |
| ---------------- | ---------------------------------------------------- | ----------------------- | ------------------------------------------ |
| **hsb1**         | ✅ Yes                                               | 🐢 Medium (4 threads)   | **Default builder** / remote deploys / CI  |
| **hsb0**         | ✅ Yes                                               | 🐢 Slow (4 threads)     | Emergency only                             |
| **mbp2607/mbp0** | ⚠️ Only via nix `linux-builder` (not wired — OPS-26) | —                       | home-manager native; NixOS needs a builder |
| **stm2607**      | ⚠️ SteamOS — needs persistent Nix (OPS-25/26)        | (fast x86_64 if set up) | opportunistic fast builder (future)        |
| ~~gpc0~~         | 🗑️ Retired 2026-07 → stm2607                         | —                       | —                                          |

> **No dedicated fast builder right now** (gpc0 retired 2026-07). Default: build on **hsb1** or on the **target host via ssh**. A fast replacement (mbp2607 `linux-builder` / stm2607) is tracked in **OPS-26**.

### Quick Commands

```bash
# Build on hsb1 (default NixOS builder; gpc0 retired — fast builder TBD, OPS-26)
ssh mba@hsb1.lan "cd ~/Code/nixcfg && sudo nixos-rebuild test --flake .#<target>"

# Remote deploy from any machine
nixos-rebuild switch --flake .#<host> --target-host <host> --use-remote-sudo
```

---

## ☁️ Cloud VPS (Netcup)

### VPS Details

| Item           | csb0           | csb1             |
| -------------- | -------------- | ---------------- |
| **IP**         | 89.58.63.96/22 | 152.53.64.166/24 |
| **Gateway**    | 89.58.60.1     | 152.53.64.1      |
| **SSH Port**   | 2222           | 2222             |
| **VNC Access** | Netcup SCP     | Netcup SCP       |
| **Customer #** | 1Password      | 1Password        |

⚠️ **csb0 subnet is /22** (not /24) — gateway is at .60.1, not .63.1

### VNC Recovery

German keyboard layout issues in Netcup VNC:

- ❌ Hyphen `-` doesn't work
- ❌ Backslash `\`, colon `:`, pipe `|` don't work
- ✅ Letters, numbers, `/`, `.`, `$`, `()`, `=`, `_` work

---

## 📡 Fleet Management

**NixFleet** has been decommissioned (DSC26-53). Its successor **FleetCom** (DSC26-52) is in development.

NixFleet previously provided centralized monitoring and push-button deployment via an agent-based pull model. All agents have been disabled across hosts. The NixFleet codebase remains at `~/Code/nixfleet` for reference.

### Pharos Host Settings

Host display preferences live in the versioned
`modules/pharos-host-preferences.json` registry: a six-digit accent color,
`server` or `workstation`, three boolean alert preferences, and two optional
numeric overrides. Change it by hand in a pull request; T08 refuses a registry
the beacons would reject. Pharos 2 cannot change settings, so the Pharos 1
settings workflow is gone (OPS-523). A change reaches a host with its next
switch.

### Pharos Release Coordination

A new Pharos release needs no change here and no switch (OPS-1184):
`nix shell nixpkgs#cosign -c scripts/pharos-put.sh vVERSION` checks the signature
of the release and runs `container-version put` on csb1 and then on every other
host with a reporter. It stops at the first host that does not take it and says
whether the version before runs there again (code 3), nothing changed (2) or
somebody must look (anything else, also a lost connection). The hosts before it
keep the new version; started again, the script passes over those where
it runs well.
`sudo container-version list` on a host shows what runs,
`sudo container-version back pharosd` (elsewhere `pharos-beacon`) goes back.

The images in the compose specs are only the base for a host without a record.
`pharos-release-rollout.yml` moves them, started by hand. `pharos-release.json` records the stable channel, explicit version
scheme, monotonic release sequence, source commit, immutable image digest, and
the v0.2.0 legacy-to-calendar anchor. The workflow accepts the legacy release
only at that recorded anchor. Calendar releases require a signed
`release-set.json` plus its `release-set.sigstore.json` Sigstore bundle, a real
UTC `YYMMDDhhmmss.0.0` coordinate, and a strictly increasing sequence; missing,
ambiguous, or malformed metadata fails closed. New releases declare
`inspr-calver-3` (INSPR-CalVer3). Records of earlier schemes stay readable as
history, but a release that declares one after CalVer3 is refused (NIX-587).
The signed set also binds the Cargo projection, source-lock digest, version and
source-tag OCI references, OCI index, linux/amd64 image, SPDX artifact, cosign
signature manifest, provenance/SBOM manifests and layers, and the exact v0.2.0
rollback identity. Supply-chain-only fields are validated but are not
copied into the smaller fleet-state manifest. The rollback identity is retained
verbatim across calendar upgrades. It never infers the scheme from punctuation
or uses a generic version sort.

The workflow corroborates the release-set source with its annotated tag,
resolves the public image to the exact declared digest, verifies the GitHub
OIDC cosign signature, and proposes that release for the active personal fleet.
Normal discovery is forward-only. Returning to v0.2.0 requires both the
attended rollback control and the exact `v0.2.0` request; Pharos then uses only
the signed anchor retained in fleet state and re-verifies the original
annotated tag and image signature. It never fabricates or downloads a legacy
release-set asset.
It never deploys, restarts a host, merges its own proposal, or coordinates a
retired external host. Runtime rollout remains an attended operation after the
declared state is reviewed.
Each release uses a stable version-named branch and deterministic candidate
commit metadata. A rerun discovers the exact open proposal heads before
making new candidates, revalidates their identities, allowed-path diffs,
immutable references, and full compatibility gates, and then reuses them even
if `main` has advanced independently. It never force-moves an open proposal;
an incoherent or out-of-scope proposal pair fails closed.
The one-time migration to stable branches must be attended: legacy
`automation/pharos-release-<version>-<run_id>` proposals are never reusable.
Merge the newest valid proposal when it also carries required in-scope
migration changes, close older superseded proposals, and preserve their
historical branches. Leaving a legacy proposal open makes selection fail closed
instead of silently adopting a branch with the old identity.

Reused candidates execute gates from the historical proposal tree. A gate
introduced only on a later `main` revision is unavailable there; if the current
workflow asks that tree to run a newly named script, validation fails closed
until an attended review updates or replaces the proposal.

### Pharos Nix Deployment Evidence

Every clean NixOS server evaluation embeds a value-free
`inspr.pharos.nix-deployment-evidence.v1` document at
`/etc/pharos-deployment/evidence.json`. It records the exact nixcfg revision,
the evaluated `flake.lock` SHA-256, and the primary nixpkgs revision, timestamp,
and declared channel. The dedicated directory belongs to the active generation,
so both a switch and a rollback move the evidence atomically with the system.

The six Pharos beacons mount the evidence file read-only (so Docker resolves the
NixOS `/etc` symlink on the host) and compare it with the
credential-free public nixcfg `main` branch and declared nixpkgs channel. The
legacy `/nixcfg` mount stays read-only and is context only: a checkout lock is
accepted only when its digest matches the active-generation evidence. A dirty or
revisionless NixOS evaluation fails closed rather than producing evidence that
could make mutable checkout state look current.

---

## 🏠 Smart Home Naming Convention

Room codes, device types, and MQTT topic templates for all smart home devices.

### Room Codes

| Code | Room (EN)   | Room (DE)    |
| ---- | ----------- | ------------ |
| `bz` | bathroom    | Badezimmer   |
| `dt` | rooftop     | Dachterrasse |
| `ez` | diningroom  | Esszimmer    |
| `gb` | guestbath   | Gäste-Bad    |
| `gw` | guesttoilet | Gäste-WC     |
| `gz` | guestroom   | Gäste-Zimmer |
| `ke` | basement    | Keller       |
| `ki` | kidsroom    | Kinderzimmer |
| `ku` | kitchen     | Küche        |
| `sh` | hallway     | Stiegenhaus  |
| `sz` | bedroom     | Schlafzimmer |
| `te` | terrace     | Terrasse     |
| `tg` | parking     | Tiefgarage   |
| `vk` | backkitchen | Vorküche     |
| `vr` | foyer       | Vorraum      |
| `wc` | toilet      | WC           |
| `wz` | livingroom  | Wohnzimmer   |

### Special / Object Codes

| Code    | EN        | DE          |
| ------- | --------- | ----------- |
| `o-boi` | boiler    | Boiler      |
| `o-kus` | fridge    | Kühlschrank |
| `o-sra` | closet    | Schrank     |
| `smah`  | smarthome | Smarthome   |

### Device Type Codes

| Code       | HomeKit Type | Description          |
| ---------- | ------------ | -------------------- |
| `light`    | light        | Light                |
| `window`   | window       | Window               |
| `door`     | door         | Door                 |
| `blind`    | blind        | Blind                |
| `lock`     | lock         | Lock                 |
| `temp`     | sensor       | Temperature          |
| `humidity` | sensor       | Humidity             |
| `pressure` | sensor       | Pressure             |
| `contact`  | sensor       | Contact              |
| `motion`   | sensor       | Movement             |
| `camera`   | camera       | Camera               |
| `speaker`  | speaker      | Speaker              |
| `water`    | switch       | Water                |
| `tv`       | switch       | TV                   |
| `heating`  | heating      | Heating              |
| `co2`      | sensor       | Air Quality CO2      |
| `tvoc`     | sensor       | Air Quality TVOC     |
| `smoke`    | sensor       | Smoke Detector       |
| `alarm`    | alarm        | Security Alarm       |
| `fan`      | fan          | Fan                  |
| `switch`   | switch       | Switch               |
| `plug`     | plug         | Plug                 |
| `special`  | switch       | Generic Smart Device |

### MQTT Topic Templates

```
home/_room/_type/_entity          ← room-scoped devices
home/_room/door/_targetroom-d     ← door to another room
jhw2211/_category/_entity         ← home-wide / infra-level topics
```

**Examples:**

```
home/smarthome/switch/syncbox-sync
home/bz/light/d13
home/boiler/temp
home/vr/door/sh-d
home/wz/door/te-d
home/wz/button/pixoo01
home/ki/contact/w06
jhw2211/sensor/weatherStationAddon/vr/setTime
jhw2211/health/boiler
jhw2211/health/heat-chain
```

> `jhw2211` = home identity prefix (address/apartment code). Use for home-wide concerns not tied to a single room.
>
> Source of truth: Google Sheets: https://docs.google.com/spreadsheets/d/189WtwTyrDPWnu6OvpM3_8O-jQG9mq9Qt7ycR5p9zOK4/edit?gid=292639110#gid=292639110

---

## 🚨 Migration Notes (2026-01-10)

Modernized patterns for `csb0` transition:

- **Secrets**: Replaced local `.env` files with Agenix `/run/agenix/` secrets.
- **Data**: Moved bind mounts to persistent ZFS volumes at `/var/lib/docker/volumes/`.
- **Infrastructure**: Documented source configs for Traefik and Mosquitto from the legacy environment.
