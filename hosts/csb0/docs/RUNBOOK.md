# Runbook: csb0 (Smart Home Hub)

> OPS-846: the agenix files and their rules (`secrets.nix`, `secrets-pq.nix`) live in the private repo `markus-barta/nixcfg-secrets`, at its root. Run `agenix` commands from that checkout (`just edit-secret NAME.age` does), commit and push there, then `just secrets-pin` in nixcfg.

**Host**: csb0 (cs0.barta.cm / 89.58.63.96)  
**Role**: Smart Home Hub & IoT Automation Platform  
**Criticality**: HIGH - Smart home  
**Provider**: Netcup VPS (New Server 2026-01-10)

---

## Hybrid age identity (OPS-841 / OPS-898)

Activation creates this host's ML-KEM-768 + X25519 identity at
`/etc/age/pq-identity.txt` (root:root, 0400), public recipient at
`/etc/age/pq-recipient.txt` (0444), and validated agenix copy at
`/run/age-pq/identity.txt`. Future hybrid files also name csb1's recipient for
recovery. No secret uses this identity yet; keep its private file on this host.

## Quick Connect

```bash
# Via alias
qc0

# Direct SSH
ssh mba@cs0.barta.cm -p 2222

# With IP
ssh mba@89.58.63.96 -p 2222
```

---

## Quick Reference Card

```
╔════════════════════════════════════════════════════════════╗
║ 🌀 csb0 - Smart Home Hub Emergency Reference               ║
╠════════════════════════════════════════════════════════════╣
║ SSH:       ssh mba@cs0.barta.cm -p 2222                    ║
║ IP:        89.58.63.96                                     ║
║ Netcup:    Customer # in 1Password (2FA)                   ║
║ VNC:       servercontrolpanel.de/SCP                       ║
╠════════════════════════════════════════════════════════════╣
║ 🌐 SERVICES                                                ║
║ • Node-RED:    https://home.barta.cm                       ║
║ • Bitwarden:   https://bitwarden.barta.cm (TEST ONLY)      ║
║ • Headscale:   https://hs.barta.cm (VPN control)           ║
║ • MQTT:        mosquitto.barta.cm:8883 (TLS)               ║
║ • Telegram:    t.me/csb0bot                                ║
╠════════════════════════════════════════════════════════════╣
║ ⚠️ CRITICAL SERVICES                                       ║
║ • Node-RED → Garage door control for family/neighbors!     ║
║ • Telegram bot → Smart home notifications & control        ║
╠════════════════════════════════════════════════════════════╣
║ 🚨 IF DOWN                                                 ║
║ 1. SSH check: ssh mba@cs0.barta.cm -p 2222                 ║
║ 2. VNC console via Netcup SCP (if SSH fails)               ║
║ 3. Restore from backup (< 2h)                              ║
╚════════════════════════════════════════════════════════════╝
```

---

## Health Checks

### Quick Status

```bash
# One-liner: container count, disk usage, load
ssh mba@cs0.barta.cm -p 2222 "docker ps | wc -l && df -h / | tail -1 && uptime"
# Expected: 10 containers, <20% disk, load <1.0

# Check container health
ssh mba@cs0.barta.cm -p 2222 "docker ps --filter 'status=exited'"
# Should be empty (all running)

# Check services responding
curl -I https://home.barta.cm  # Node-RED (expect 200)
curl -I https://bitwarden.barta.cm  # Bitwarden (expect 200)
```

---

## INSPR push relay (OPS-528)

The independent `paimos-push-relay` Compose project is reconciled by
`compose-paimos-push-relay.service`, using
`/etc/compose/paimos-push-relay/docker-compose.json`. It joins the external
`relay-ingress` network owned by project `csb0`; its stable state volume is
`paimos-push-relay-data`. Image/key changes restart only this unit. Traefik's file
routes stay installed during relay stop/remove/recreate, including before key
provisioning. No public `/healthz` route exists.

The unit, Compose file and agenix declaration exist only after
`nixcfg-secrets/csb0-push-relay-apns-key.age` is sealed for `markus ++ csb0`.
`hosts/csb0/push-relay.nix` must also contain verified ten-character uppercase
alphanumeric `apnsKeyId` and `appAttestAppIdPrefix`; empty values fail the NixOS
assertion when the ciphertext exists. The key is materialized as UID/GID 65532,
mode 0400, and mounted read-only. Private GHCR pull access requires the token
declaration from PR #1245; a NixOS assertion blocks deployment without it. Docker
login is per unit, never daemon-wide: the relay logs in as `markus-barta` using
`/run/agenix/csb1-inspr-site-ghcr-pull` and its own `DOCKER_CONFIG` at
`/run/compose-paimos-push-relay-docker-auth` (0700, umask 077). It removes
`config.json` after a successful start; systemd removes the runtime directory
when the unit stops. Verify private pulls in the reviewed switch window.

The key was sealed on 2026-11-10. The sealing procedure uses `age -R` with the
recipient list from an existing exact `markus ++ csb0` entry, such as
`csb0-recovery-password.age` in `secrets.nix`:

```bash
# From the nixcfg-secrets checkout root (OPS-846); relay_plaintext names the
# securely staged APNs key. Then commit + push there and `just secrets-pin` in nixcfg.
recipients="$(mktemp)"
nix eval --impure --json --expr '(import ./secrets.nix)."csb0-recovery-password.age".publicKeys' |
  jq -r '.[]' > "$recipients"
age -R "$recipients" -o csb0-push-relay-apns-key.age "$relay_plaintext"
```

On csb0, prove host-key decryption without displaying plaintext; return only
the SHA-256 and compare it with the securely recorded original:

```bash
set -o pipefail
# from a nixcfg-secrets checkout on csb0 (read-only clone over the host's deploy key)
sudo age --decrypt -i /etc/ssh/ssh_host_ed25519_key csb0-push-relay-apns-key.age | sha256sum
```

After successful proof, dispose of the plaintext on the sealing machine:

```bash
p="$(realpath "$relay_plaintext")"
trash "$p"; trash-rm "$p"
trash-list | grep -F -- "$p"
```

The verification command must print nothing. Never stage the plaintext in a
synced or backed-up folder. Then stage the ciphertext for review.
The 2026-11-10 procedure included that proof and plaintext disposal. Keep the
conditional rule in `secrets.nix`:
`agenix -e` cannot create this initially absent conditional entry, and a global
rekey must not create a placeholder that enables the relay.

Tmpfiles pre-creates `hosts/csb0/docker/traefik/acme-http.json` on csb0 as a
root-owned regular file, mode 0600, before Compose (without truncating existing
state); the path is gitignored. Verify it is a file before the first route switch.
`public-http` uses HTTP-01 on `web` and this separate writable state file;
preserve existing ACME state.
Before any switch that installs these routes, require
`dig +short push.inspr.at` to return `89.58.63.96`, confirm the record is
DNS-only (grey cloud), and require no AAAA record unless csb0 serves IPv6.
INSPR-589 owns the record. HTTP-01 starts as soon as the routes load, so unmet
DNS preconditions can consume the certificate validation budget. Verify the
live Traefik version supports per-router observability controls. Forwarded
headers stay untrusted.

First installation requires a JOED/coordinator-controlled window. The reviewed
switch starts the relay before its state is initialized: the container fails
closed and Docker restart-loops until `-init-state` has run. Stop reconciliation
and its project containers, initialize the intended empty volume exactly once,
clear any systemd start-limit failure, then start:

```bash
sudo systemctl stop compose-paimos-push-relay
sudo docker compose -p paimos-push-relay -f /etc/compose/paimos-push-relay/docker-compose.json run --rm --no-deps relay -init-state
sudo systemctl reset-failed compose-paimos-push-relay
sudo systemctl start compose-paimos-push-relay
```

Never put initialization in the daemon command or rerun it to work around
missing/wrong state. After fixing a failed pull or other unit failure, also run
`sudo systemctl reset-failed compose-paimos-push-relay` before restarting.
Real-device App Attest/ownership evidence, the app/switch kit, a backup/restore
drill and live-host acceptance remain go-live gates.

On csb0, `sudo systemctl status compose-paimos-push-relay` checks reconciliation.
Use `sudo docker network inspect relay-ingress --format '{{range .Containers}}{{println .Name .IPv4Address}}{{end}}'`
to find `paimos-push-relay-relay-1`, then query its private bridge address with
`curl --fail --silent --show-error http://<relay-bridge-ip>:8080/healthz` (drop the
CIDR suffix). Expect HTTP 200 and inspect disk readiness, registration/proof
counts, and `apns_auth_status`/`apns_auth_reason` privately. APNs 403 can coexist
with HTTP 200; health does not contact Apple.

Outside acceptance: `curl --silent --show-error --output /dev/null --write-out '%{http_code}\n' --request POST --data '' https://push.inspr.at/p/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA`.
This is an unknown, 43-character capability: expect **410** when ready,
**502/503** while stopped/removed/unready, **never 404**. Verify continuously
through relay stop/remove/recreate/start and a Traefik recreate. While the
outside check runs continuously, on csb0 run
`sudo flock -w 570 /run/lock/compose-csb0.lock docker compose -p csb0 -f /etc/compose/csb0/docker-compose.yml --project-directory /home/mba/Code/nixcfg/hosts/csb0/docker up -d --no-deps --force-recreate traefik`.
Traefik startup may expose an approximately two-second 404 window while its
providers load; acceptance still requires no 404 on `/p/`. Record any 404 and
hold go-live for coordinator review. Keep the existing `compose-csb0`
`postRecreate` sequence. Keep access logging, tracing, request capture and debug
logging off. Do not test public `/healthz` as readiness.

Rollback: stop `compose-paimos-push-relay`, select the previous reviewed digest
in `hosts/csb0/docker/push-relay-compose.nix`, and use the normal reviewed switch
flow. The unit's stop action removes only its project containers; it preserves
the external network, named volume and Traefik routes. For a schema rollback,
retain the stopped current volume and restore a compatible offline backup into
a new volume; run `/relay -reset-restored-state` against the restored data before
serving traffic (old bindings must return 410). Never use `down -v`, reinitialize
a populated volume, or replay restored bindings. Exercise backup/restore and
record retained image/volume identities in the switch kit before go-live.

---

## Common Tasks

### Update & Switch Configuration

```bash
# Local
just build-host csb0
git push

# Remote
ssh mba@cs0.barta.cm -p 2222
cd ~/Code/nixcfg
git pull
just switch
```

### Docker Management

```bash
cd ~/Code/nixcfg/hosts/csb0/docker
docker-upf  # Custom fish abbreviation for force-recreate
```

---

## 🏗️ Uzumaki & Hokage Pattern

`csb0` is an **External Hokage Consumer**. It consumes the base server configuration from the global `hokage` module but applies local customizations via the `uzumaki` namespace.

- **Status**: Enabled (`uzumaki.enable = true`)
- **Role**: `server`
- **Indicator**: The `nixbit` command should be available and working.

---

## Docker Services

### Configuration & Data Paths

| Component        | Path                                                 |
| :--------------- | :--------------------------------------------------- |
| **Compose File** | `~/Code/nixcfg/hosts/csb0/docker/docker-compose.yml` |
| **Config (Git)** | `~/Code/nixcfg/hosts/csb0/docker/`                   |
| **Data (ZFS)**   | `/var/lib/csb0-docker/`                              |
| **Secrets**      | `/run/agenix/`                                       |

### All Containers

| Container                  | Purpose                          | Data Path (ZFS)                    |
| -------------------------- | -------------------------------- | ---------------------------------- |
| csb0-mosquitto-1           | MQTT broker (CRITICAL)           | `/var/lib/csb0-docker/mosquitto`   |
| csb0-nodered-1             | Smart home automation (CRITICAL) | `/var/lib/csb0-docker/nodered`     |
| csb0-traefik-1             | Reverse proxy                    | `/var/lib/csb0-docker/traefik`     |
| csb0-hostdash-1            | HostDash service dashboard       | `/etc/hostdash/csb0`               |
| csb0-uptime-kuma-1         | Monitoring                       | `/var/lib/csb0-docker/uptime-kuma` |
| headscale                  | VPN control server (Tailscale)   | Docker volume `headscale-data`     |
| csb0-restic-cron-hetzner-1 | Backup manager                   | -                                  |

### Backup & Restore Logic

1. **Cold Backups**: Stop containers before backup to ensure DB consistency.
2. **Path Mapping**: Restic `/backup/home/mba/docker/` maps to `/var/lib/csb0-docker/`.
3. **Secrets**: Managed via `agenix` Tier 1. Decrypted to `/run/agenix/`.

### Quick Commands

```bash
# View all containers
docker ps -a

# Restart a container
docker-upf  # (Force all) OR
docker restart <container-name>

# View logs
docker logs csb0-nodered-1 --tail 50
docker logs csb0-mosquitto-1 --tail 50
```

---

## Troubleshooting

### Decision Tree

```
Service Not Responding?
├─ Can SSH?
│  ├─ YES: Docker/service issue
│  │  ├─ docker ps → container running?
│  │  │  ├─ YES: Check logs: docker logs <container>
│  │  │  └─ NO: Start it: `sudo systemctl start compose-csb0` (OPS-116 — never raw `compose up`)
│  │  └─ Docker down? systemctl status docker
│  └─ NO: Server/network issue
│     ├─ Can ping 89.58.63.96?
│     │  ├─ YES: SSH service down → Use VNC console
│     │  └─ NO: Server down → Check Netcup panel
│     └─ Last resort: VNC console (Netcup SCP)
```

### Common Issues & Quick Fixes

```
Node-RED down → docker restart csb0-nodered-1
MQTT down → docker restart csb0-mosquitto-1 (⚠️ affects csb1!)
Headscale down → docker restart headscale (VPN clients reconnect automatically)
Backup failed → docker logs csb0-restic-cron-hetzner-1
Telegram bot → Re-register webhook (see SECRETS.md for token)
High load → Check docker stats (find heavy container)
SSL Error 526 (Cloudflare) → CF API token expired; rotate via csb1 RUNBOOK procedure
```

---

## 🚨 Disaster Recovery: ZFS Boot Loop (hostid mismatch)

If the server fails to boot with `cannot import 'zroot': pool was previously in use from another system`, follow these steps exactly:

### 1. Preparation

1. Download the ISO from this URL: https://nixos.org/download/ (eg. https://channels.nixos.org/nixos-25.11/latest-nixos-minimal-x86_64-linux.iso)
1. **Netcup SCP** -> **Media** -> **DVD Drive**.
1. **Upload custom ISO** (downloaded in step 1)
1. **Attach** the ISO and **Boot from DVD**.
1. **Start** the server.

### 2. The Fix (NixOS Shell)

Once the NixOS live environment boots to a prompt:

```bash
sudo -i
partprobe             # Ensure disks are scanned
zpool import -f zroot # Force import to reset the hostid lock
zpool export zroot    # Cleanly export to stamp it as safe
poweroff              # Shut down to safely detach DVD
```

### 3. Cleanup

1.  Wait for the server to reach "Offline" status in Netcup SCP.
2.  **Detach the DVD** or set **Boot Mode** back to **Hard Disk**.
3.  **Start** the server.

---

## Emergency Recovery

### Emergency login `sos` (OPS-1090)

User `sos` gets in with a password and becomes root with `sudo`. It needs no SSH key, no fish, no Home
Manager and no `/home`. Enabled with the csb0 rollout step (OPS-1090).
The password is in 1Password, item **`sos csb0`**, and on this host only. SSH accepts it from the
tailnet, never from the internet.

No such item, or `sos` refused: `mba` with its old password, 1Password **`csb0 - system login`**, by SSH from the same networks and on the console.

**Getting in, in this order**

1. Key login as usual: `ssh -p 2222 mba@89.58.63.96`.
2. Password login, then `sudo -s` (not `sudo -i`, root's login shell is fish):

   ```bash
   ssh -p 2222 -o PreferredAuthentications=password sos@100.64.0.8
   ```

   No Tailscale on your device, but a key: add `-J mba@152.53.64.166:2222`. The password stays on your device.

3. Netcup console. `scripts/netcup-console.mjs` in the private `ops` repo types for you, also for an
   agent on its own; `--help` there is the full procedure. Server id `825535`. By hand:
   <https://www.servercontrolpanel.de/> → server → Screen, type `sos`, then the password. Never use the
   page's paste button, it drops characters. Then `sudo sh`.
4. `sos` refused: the same with `mba` and its old password (1Password `csb0 - system login`), by SSH (step 2) or here.
5. No `login:` prompt, both refused or `sudo` broken: reset in the panel and choose an older
   generation in the boot menu (5 seconds). Generations from before `sos` know only `mba`, and they accept
   its password from the whole internet. Go back to a current one soon.
6. Does not boot, or the older generation refuses too: NixOS ISO as virtual DVD
   (§ Disaster Recovery above), or `init=/bin/sh` below.

**Upkeep**

| What                        | How                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Test now                    | `sudo systemctl start emergency-login-test` (no output means it works; reasons: `journalctl -u emergency-login-test`)                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| Scheduled test              | every day 09:00, `emergency-login-daily`. csb0 sends a Telegram message if a run failed or is missing, from the day the login is on there as well, as the last host. Until then read it once a day: `nc 100.64.0.8 9108`, the first number is the last success (`date -d @NUMBER`)                                                                                                                                                                                                                                                                                        |
| Save the copy in 1Password  | `scripts/emergency-login-1password.sh csb0` in the private `ops` repo. The host counts as done only after it printed `identical`                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| New password                | `sudo emergency-login new-password`, then save the copy again. Also after a clean reinstall                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| Console test, every quarter | `scripts/netcup-console.mjs`, see its `--help`. It uses the account `sostest` with a throwaway password; `sos` is not touched                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| A console test was cut off  | nothing to do: `sostest` is locked after 20 minutes or a reboot. At once: `sudo emergency-login drill-end`                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| Alerts about all six hosts  | come from `ops-alerts` here and start with the switch that turns the login on here, the last one of the rollout. Until then somebody reads the stamps of the finished hosts once a day: `nc ADDRESS 9108` (last scheduled test, last console test, last confirmed copy; 0 = never). On its first day csb0 reports itself until its first 09:00 test. At 11:00 after the first 09:00 (the same day, if the switch was before 09:00) check that this test passed (`nc 100.64.0.8 9108`) and the message was cleared: while it is open, a missed first run would stay silent |
| Test of the alert           | only after hsb1's first scheduled success and a quiet poll. On hsb1 note the time of `/var/lib/emergency-login/last-ok`, set it back by two days with `sudo touch -d`, wait for the message (two polls), set the noted time again, wait for "cleared"                                                                                                                                                                                                                                                                                                                     |
| Rollback                    | an older generation removes `sos`; the next switch brings it back with the same password                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |

Read `/var/emergency-login` only through these commands; never print it.

### Network Configuration

| Setting   | Value                                  |
| --------- | -------------------------------------- |
| Static IP | `89.58.63.96/22`                       |
| Gateway   | `89.58.60.1`                           |
| DNS       | `46.38.225.230`, `46.38.252.230`       |
| MAC       | see `ip link` on the host              |
| Interface | `ens3` (NixOS) / `eth0` (Ubuntu/Kexec) |

⚠️ **CRITICAL**: The interface is named `eth0` during the initial Ubuntu install and `nixos-anywhere` kexec phase, but renames to `ens3` once NixOS is fully booted. Both are listed in `networking.networkmanager.unmanaged` to prevent lockout.

### 🚨 Historical Incident: 2026-01-16 Old Server Decommissioned

**Event:** The old `csb0` server (`85.235.65.226`) was successfully decommissioned on Friday, 2026-01-16, following the migration to the new hardware (`89.58.63.96`).
**Action:** All DNS records and services have been transitioned. Documentation has been updated to reflect the new IP.

### 🚨 Historical Incident: 2026-01-10 Migration Lockout Prevention

**Symptom:** Potential lockout due to interface name mismatch (`eth0` vs `ens3`).
**Root Cause:** Ubuntu Minimal uses legacy naming; NixOS uses predictable naming.
**Fix:** Explicitly configure `ens3` but unmanage both names in NetworkManager. Verify `hostId` from `/etc/machine-id`.

### 🚨 Historical Incident: 2025-12-06 Network Lockout

**Symptom:** Server became unreachable immediately after `nixos-rebuild switch`.
**Root Cause:** The configuration assumed a `/24` subnet and a gateway at `.65.1` (based on `csb1` patterns). However, `csb0` is on a `/22` network where the gateway is at the start of the range: `85.235.64.1`.
**VNC Recovery Note:** The Netcup VNC console has severe keyboard mapping issues. Colons `:`, hyphens `-`, and pipes `|` often cannot be typed.
**Fix:** Always verify gateway via DHCP (`journalctl` or `ip route`) before applying static IP config.

### VNC Console Recovery (Netcup)

⚠️ **Netcup VNC has German keyboard layout issues!** (With `scripts/netcup-console.mjs` in `ops` all
characters work, because it sends physical keys.)

**Keys that WORK:**

- Letters (a-z, A-Z), Numbers (0-9)
- Forward slash `/`, Period `.`, Spaces
- Dollar `$`, Parentheses `()`, Equals `=`, Underscore `_`
- Arrow keys, Tab completion (in bash, NOT busybox)

**Keys that DO NOT WORK:**

- Hyphen `-` (critical for commands!)
- Backslash `\`, Colon `:`, Pipe `|`

**If login prompt works** → § Emergency login `sos` above

**If login broken** → Use `init=/bin/sh` recovery:

1. Reboot via Netcup panel
2. At GRUB, press `e` to edit boot entry
3. Add `init=/bin/sh` to end of linux line
4. Press Ctrl+X to boot
5. In minimal shell (`sh-5.3#`), find tools with glob:

```bash
# Find password tool
echo /nix/store/*shadow*/bin/passwd
# Example: /nix/store/117zjnjzaw0n22z0xinp17qpbdv3wsra-shadow-4.18.0/bin/passwd

# Set password (use Tab completion after partial path)
/nix/store/117z[Tab]/bin/passwd mba

# Find network tools
echo /nix/store/*iproute*/bin/ip

# Configure network (adjust path with Tab)
/nix/store/m1b[Tab]/bin/ip addr add 89.58.63.96/22 dev ens3
/nix/store/m1b[Tab]/bin/ip link set ens3 up
/nix/store/m1b[Tab]/bin/ip route add default via 89.58.60.1

# Continue normal boot
exec /nix/var/nix/profiles/system/init
```

**Note:** Busybox ash shell is worse than bash (no arrow-up, no Tab). If you accidentally enter it, type `exit` to return to bash.

### Netcup API Emergency Restart

```bash
# Get token and restart (see SECRETS.md for refresh token location)
TOKEN=$(curl -s 'https://servercontrolpanel.de/realms/scp/protocol/openid-connect/token' \
  -d 'client_id=scp' -d "refresh_token=$(cat ~/Code/nixcfg/hosts/csb0/secrets/netcup-api-refresh-token.txt)" \
  -d 'grant_type=refresh_token' | jq -r '.access_token') && \
  curl -X POST "https://servercontrolpanel.de/scp-core/api/v1/servers/825535/reset" \
  -H "Authorization: Bearer $TOKEN"
```

---

## Backup System

### Own repository

- csb0 has its own Storage Box account, SSH key, password and repository (OPS-1100).
- csb0 cleans up and checks only its own repository.
- Older snapshots: PPM runbook `host-csb0` (project OPS).

### Schedule

| Task    | Time                   | Container                  |
| ------- | ---------------------- | -------------------------- |
| Backup  | 01:30 AM daily         | csb0-restic-cron-hetzner-1 |
| Cleanup | 03:15 AM daily         | csb0-restic-cron-hetzner-1 |
| Check   | 05:30 AM monthly (1st) | csb0-restic-cron-hetzner-1 |

### Updating Restic files

Schedule every csb0 switch that changes the Compose spec, including a Restic
script change, outside active Restic jobs and outside the JoeDesk quiet windows (see the OPS runbook for csb0 in PPM).

**Every service routed through Traefik on csb0 drops for a few seconds
while Traefik is recreated.** Traefik publishes ports 80, 443 and 8883.
This affects the JoeDesk board, push relay, HostDash, MQTT on 8883 and all
other routes.

After pulling or reverting a change to `run_backup.sh`, `run_check.sh`,
`run_cleanup.sh`, `start_cron.sh` or `ssh_known_hosts`, run `just switch`.
A pull alone can leave the old inode mounted.
The changed `ops.restic-binds-sha256` label makes Compose recreate
`restic-cron-hetzner`. Changes to `supervisor_restic.ini` still require an
image rebuild and container recreation.

The whole rendered Compose file triggers a restart of `compose-csb0.service`
even when only the Restic label changes. After a successful `up -d --remove-orphans`,
the unit runs `up -d --force-recreate --no-deps` for every `postRecreate`
entry in order, first `hostdash-auth`, then `hostdash`, then `traefik`.
It does this even when those three service definitions are unchanged.

### What Gets Backed Up

```
✅ /var/lib/docker/volumes - Docker volumes
✅ /var/lib/joe-board - JoeDesk store (OPS-529)
✅ /var/lib/csb0-docker - Cold pre-upgrade tarballs, status files
✅ /home - Home directories
✅ /root - Root user data
✅ /etc - System configuration
❌ Exclusions: */cache/*, *.log*, /var/lib/joe-board/*.next
```

### Check Backup Status

The backup script writes Restic's `error:` and `warning:` lines to container
stdout on exit 3 and `Fatal:` and `error:` lines on other failures. Email
and Pharos show summaries only.

```bash
# View logs
docker logs csb0-restic-cron-hetzner-1 | tail -50

# List snapshots (see SECRETS.md for repository details)
docker exec csb0-restic-cron-hetzner-1 restic snapshots
```

---

## Service Dependencies

```
IoT Devices → MQTT (csb0) → hsb1 Node-RED consumers (influx path retired 2026-06-12, NIX-193)
            ↓
     Node-RED (csb0) → Telegram Bot → Users
            ↓
    Smart Home Controls
```

---

## Telegram Bot Architecture

### Bots Overview

| Bot              | Username              | Purpose                                     | Token Location                      |
| ---------------- | --------------------- | ------------------------------------------- | ----------------------------------- |
| **Building Bot** | `@janischhofweg22bot` | Smart home control (garage, doors, cameras) | `JHW22_BOT_TOKEN` in `telegram.env` |
| **CSB0 Bot**     | `@csb0bot`            | Legacy/test bot (NOT actively used)         | `CSB0_BOT_TOKEN` in `telegram.env`  |

### Active Bot: @janischhofweg22bot

This is the **production bot** used by building residents for:

- `/zufahrt` - Open driveway gate
- `/smartlock` - Control door lock
- `/keller` - Access cellar
- `/kamera` - View camera feeds
- `/pp20ein`, `/pp20aus` - Parking space controls

**User permissions** are defined in Node-RED flows (`flows.json` → `userConfig` object) by Telegram user ID.

### Cross-Server Communication

Both `csb0` and `hsb1` use the SAME `@janischhofweg22bot` token:

- **CSB0**: Handles interactive commands (via Node-RED Telegram nodes).
- **HSB1**: Sends notifications via Apprise (one-way).

---

## Headscale (VPN Control Server)

Self-hosted Tailscale control server. Manages mesh VPN for all infrastructure hosts.

- **URL**: <https://hs.barta.cm>
- **Container**: `headscale`
- **Config**: `~/Code/nixcfg/hosts/csb0/docker/headscale/config/config.yaml`
- **Data**: Docker volume `headscale-data` (SQLite DB + private keys)
- **DNS**: `hs.barta.cm` must be **DNS-only** in Cloudflare (NOT proxied - breaks WebSocket POSTs)
- **DERP map** (OPS-180/182): headscale ≤0.26 replaced the map with an _empty_ one when the 3-hourly `derp.urls` refresh failed (2026-08-21 netcup outage → fleet-wide "no relay"; symptom: `sudo tailscale debug derp-map` → `{"Regions": {}}`, health "could not connect to relay server"; quick fix `docker restart headscale`). Since 0.27 a failed refresh keeps the previous map, so the temporary `derp.paths` snapshot is gone — do not re-add one on ≥0.27 (paths overwrite the live map there; T43 guards it).

### Common Commands

```bash
# List users
docker exec headscale headscale users list

# List connected nodes
docker exec headscale headscale nodes list

# Create new user
docker exec headscale headscale users create <username>

# Generate pre-auth key (reusable, 24h expiry)
docker exec headscale headscale preauthkeys create --user <username> --reusable --expiration 24h

# Generate long-lived pre-auth key (store in 1Password!)
docker exec headscale headscale preauthkeys create --user <username> --reusable --expiration 87600h

# List existing pre-auth keys
docker exec headscale headscale preauthkeys list --user <username>

# Check config validity
docker exec headscale headscale configtest

# View logs
docker logs headscale --tail 50
```

### Upgrades (staged, OPS-182 / OPS-183)

One minor per reviewed stage at its latest patch (0.25.1 → 0.26.1 → 0.27.1 → 0.28.0 → 0.29.3 → 0.29.8 (OPS-859));
the image tag is pinned in `docker/compose-spec.nix` (in the closure → `just switch` recreates
the container). The SQLite volume migrates forward only — never run an older image against a
migrated database; roll back by restoring the pre-stage backup together with the old tag.

```bash
# 1. inventory (record in the stage ticket)
docker exec headscale headscale version; docker exec headscale headscale users list
docker exec headscale headscale nodes list; docker exec headscale headscale routes list
# 2. cold backup of the data volume (stops the control plane; the data plane keeps running)
docker stop headscale
sudo mkdir -p /var/lib/csb0-docker/headscale-backups   # inside the nightly restic path
sudo tar -C /var/lib/docker/volumes/csb0_headscale-data/_data -czf \
  /var/lib/csb0-docker/headscale-backups/headscale-data-pre-<tag>-$(date +%Y%m%dT%H%M%S).tgz .
# 3. merge the pin PR, then on csb0:
cd ~/Code/nixcfg && git pull && just switch        # recreates headscale with the new image
docker logs headscale --tail 60                    # migration lines, 'listening and serving'
docker exec headscale headscale nodes list         # all nodes still there
# 4. from another node: sudo tailscale debug derp-map | jq '.Regions|length'  (28) and health clean
# rollback: docker stop headscale; restore the tgz into the volume; re-pin the old tag; switch
```

### ACL policy (OPS-266)

Stage 2 is active in the repository config: `policy.path: "/etc/headscale/policy-stage2.hujson"`. Stage 1 (`policy.hujson`) remains untouched on the same `./headscale/config:/etc/headscale` mount for rollback; it is one accept rule, `* -> *:*`. On headscale 0.29 `*` is the tailnet ranges only (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`). OPS verified Headscale 0.29.3 and an empty `headscale nodes list-routes` on csb0 on 2026-10-06: no advertised or approved routes on any node. The NixOS hosts' `useRoutingFeatures = "client"` setting alone does not establish fleet-wide absence of routes. Recheck live routes before applying either stage; with an empty route list, stage 1 preserves node-to-node allow-all reach.

The config directory is a bind mount of the git checkout. A pull updates the files on disk. Headscale reads `policy.path` at process start; SIGHUP reloads only the file at that same path. Switching the path requires `docker restart headscale`. `just switch` does not recreate the container for config-only changes when the compose spec is unchanged. Make path changes in the repository through the reviewed change flow, then pull on csb0; preserve `policy.hujson` as the stage-1 rollback file.

OPS-412 (Markus, Decision Desk 3ec4b0b3, 2026-10-21, outcome "always"): the external dedicated CI host joins as `agm2-ci` with `tag:agm-ci` (tagOwner `markus@`). Only the two builder Macs (`builder-mbp2606` 100.64.0.13, `builder-mbp2607` 100.64.0.14) may open tcp **2222** on it. The markus@/gerhard@ rule lists its destinations explicitly (`markus@:*`, `gerhard@:*`, `amy@:*`, `tag:paper-desk:*`), which equals today's node-to-node reach and excludes `tag:agm-ci`; a new user or tag must be added there by review. `tag:agm-ci` has no source rule, and peer maps follow the ACL, so no other node sees it. Registration is interactive: the node prints a registration key, which OPS registers on csb0 (`headscale auth register --user markus --auth-id <id>`); no pre-auth key leaves this host. Re-check the builder aliases after a builder re-registers (sequential allocator). **Rollback order (the CI node first):** any older policy (the pre-OPS-412 stage 2 with `markus@/gerhard@ → *:*`, or the stage-1 allow-all) would open the CI node more widely and let it initiate. So first have its owner stop the CI instance, then `docker exec headscale headscale nodes delete -i <id>` and confirm `nodes list` no longer shows `agm2-ci` / `tag:agm-ci`. Only then revert the OPS-412 PR, pull and SIGHUP, or switch to stage 1.

Amy-box joins with a pre-auth key tagged `tag:paper-desk`, owned by `amy@` in `tagOwners`. A tagged node uses the tag identity rather than `amy@`; stage 2 therefore permits both identities only to tcp `paper-desk:8470` (`100.64.0.6`). Check user-owned and tagged nodes separately.

```bash
# Stage 2 — active repository path; apply the reviewed change after stage 1 verification.
# Recheck live routes before pulling the config change:
docker exec headscale headscale nodes list-routes
# Must stay empty. If any route is advertised or approved, STOP activation:
# add its explicit route CIDR(s) to the markus@/gerhard@ destination rule
# through review before stage 2. Exit-node reach needs autogroup:internet:*.
# The reviewed repository config selects:
#   path: "/etc/headscale/policy-stage2.hujson"
# Never overwrite policy.hujson; retain it for rollback.
cd ~/Code/nixcfg && git pull
docker exec headscale headscale configtest
docker exec headscale headscale policy check --file /etc/headscale/policy-stage2.hujson
docker exec headscale headscale policy check --file /etc/headscale/policy.hujson
docker restart headscale
# A path change needs this restart; SIGHUP and config-only just switch are insufficient.
docker exec headscale headscale nodes list
# markus@ and gerhard@ reach markus@:* gerhard@:* amy@:* tag:paper-desk:* (explicit, OPS-412);
# routes need explicit CIDRs.
# amy@ AND tag:paper-desk reach only tcp 100.64.0.6:8470 and :8471 (executor, mailbox).
# Check both: not :4002, not ssh, not any other host.
# tag:agm-ci (OPS-412): only builder-mbp2606/7 open tcp 2222 on it; any other port or source fails;
# it initiates nothing and no other node lists it as a peer.
# return traffic is stateful; hsb0 needs no rule towards amy

# Rollback — restore policy.path in the repository, review, then pull:
#   path: "/etc/headscale/policy.hujson"
# Stage 1's allow-all contents are preserved; do not overwrite either policy file.
cd ~/Code/nixcfg && git pull
docker exec headscale headscale configtest
docker exec headscale headscale policy check --file /etc/headscale/policy.hujson
docker restart headscale
```

### Connect a New Device

> **Note:** The `--authkey` does NOT need a `--user` flag on the client side.
> The user is baked into the pre-auth key at creation time (`--user <username>`).
> Any device registering with that key automatically belongs to that user.

```bash
# macOS (use the .app CLI, NOT brew's tailscale)
/Applications/Tailscale.app/Contents/MacOS/Tailscale up --login-server https://hs.barta.cm --authkey <KEY>

# NixOS (requires services.tailscale.enable = true in configuration.nix)
sudo tailscale up --login-server https://hs.barta.cm --authkey <KEY>

# Linux (generic)
tailscale up --login-server https://hs.barta.cm --authkey <KEY>
```

**Prerequisites per platform:**

- **macOS**: Tailscale.app installed and running
- **NixOS**: Add `services.tailscale.enable = true;` to host config, deploy first

### Troubleshooting

```
Headscale unhealthy → docker logs headscale (check for DB or config errors)
TLS cert missing → Check Cloudflare DNS is DNS-only (gray cloud); restart Traefik
Nodes can't connect → Verify hs.barta.cm resolves to 89.58.63.96 (not Cloudflare IP)
After restart → Nodes reconnect automatically (no action needed)
```

---

## Maintenance

### Clean Up Disk Space

```bash
ssh mba@cs0.barta.cm -p 2222 "docker system prune -f"
```

### View Logs

```bash
# Current boot
ssh mba@cs0.barta.cm -p 2222 "journalctl -b -e"

# Follow logs
ssh mba@cs0.barta.cm -p 2222 "journalctl -f"
```

---

## Web Interfaces

| Service   | URL                                      |
| --------- | ---------------------------------------- |
| Node-RED  | <https://home.barta.cm>                  |
| Bitwarden | <https://bitwarden.barta.cm> (TEST ONLY) |
| Headscale | <https://hs.barta.cm>                    |
| MQTT      | mosquitto.barta.cm:8883 (TLS)            |

---

## Related Documentation

- [csb0 README](../README.md) - Full server documentation
- [SECRETS.md](../../docs/SECRETS.md) - All credentials (gitignored)
- [csb1 Runbook](../../csb1/docs/RUNBOOK.md) - Monitoring server

## HostDash SSO (OPS-366)

Restrict SSO to the operator domain: `hostdash-auth` uses
`--email-domain=barta.com` for HostDash and the JoeDesk board UI. In oauth2-proxy
v7.15.3 this matches the email claim's exact domain (case-insensitive). The OIDC
default rejects `email_verified=false`; an absent claim is accepted. Keep
`--insecure-oidc-allow-unverified-email` absent.

A second identity needs an agenix-managed `--authenticated-emails-file`; creating
that new secret requires the operator's explicit go. The file supplements the
domain allowlist. Never put personal addresses in this public repository.
The durable fix is a Zitadel project role check in inspr-services; OPS proposes
that change through an INSPR ticket in the owning project.

Offline gate: `python3 tests/T104-oauth2-proxy-email-domain.py`. After the switch,
OPS runs `python3 tests/T104-oauth2-proxy-email-domain.py --live`: anonymous GETs
to cs0 `/`, cs0 `/joe/`, and cs1 `/` must return 302 to the HTTPS IdP at
`auth.inspr.at`, or 401/403. Output is status codes only, in that order; `000`
means no response and fails the gate. Redirects are not followed.

Rollback: revert the OPS-366 change and switch on the affected host. This restores
the previous SSO policy; OPS owns execution and live verification.

## Joe household board (v2)

- URL: https://cs0.barta.cm/joe/ (oauth2-proxy)
- Inbox: POST https://cs0.barta.cm/joe/inbox (Bearer; agenix `joe-board-push-token`)
- Service: `joe-board`, version by `container-version` (see below); data `/var/lib/joe-board`
- Backup: nightly restic (OPS-529), so up to 24 h of history can be lost. `data-state.json`, `results-state.json` and `feed-rejections.json` come back from hsb0's next push; history, account closes and fleet config do not rebuild.
- Restore: to a new directory with the board stopped, then `prepare-data backup --offline RESTORED NEW v2` and `verify --offline NEW`, with the same or a newer board image.
- Security: `hosts/csb0/docker/joe-board/SECURITY.md`
- Producer: hsb0 `joe-board-pusher` every 30s (paper 4002 only)

### A new version without a switch (OPS-1184)

From release 97 on, JoeDesk's CI publishes each release as an image (public, as the repository is) and writes the whole
line for csb0 into the summary of its `publish` job. Which version runs is not a matter of this configuration any more:

```bash
ssh -p 2222 mba@cs0.barta.cm sudo container-version put joe-board VERSION@sha256:DIGEST # about half a minute
ssh -p 2222 mba@cs0.barta.cm sudo container-version back joe-board                      # the version before; --with-data also takes its data
ssh -p 2222 mba@cs0.barta.cm sudo container-version list
```

The command loads the image first, stops the board, copies `/var/lib/joe-board`, starts the new one and asks
`/joe/healthz`: it has to name the version of its image and a snapshot from hsb0 that came in since it was started.
Otherwise version and data from before come back by themselves. Exit code 0: it runs, 2: nothing changed, 3: the version
from before runs again, 4: somebody must look. It refuses between 15:05 and 15:50 and between 21:50 and 22:20. `back`
leads to the version before, the base included, and again to the one before that as long as it is kept (`list` shows
them); before the first `put` there is none. With
`--with-data` the history and account closes since then go back as well: only when the data itself is the trouble.

- The record is `/var/lib/container-versions/csb0.json`; nobody edits it by hand. `container-versions-check.timer`
  compares it with what runs every 15 minutes.
- A switch of csb0 that changes the board (the first one with this section, or a changed frame) has none of that: outside
  the trading hours, with a copy of `/var/lib/joe-board` and a look at `/joe/healthz` afterwards.
- The image in `joedesk-release.json` is the base and only counts until the first `put` on a host. The set, the `joedesk`
  flake input and T100 move only when the contracts for hsb0's helpers change, or once in a while to keep the base young.
  Whoever moves the base compares the version and revision labels of the image with the set, because the checks can't reach
  the registry, and brings the same release to csb0 with `put`: a switch does not change the version of a host with a record.
- csb0 no longer builds the board. What a release changes stands in JoeDesk's own repository, not here; the list below
  ends with release 97.
- The way back to release 96 is generation 240 of csb0. Its image was built there and is in no registry, so it only works
  as long as that image is still on the host.
- Never start a generation of csb0 from 190 to 234: the board images they name were removed on 2026-12-31 (OPS-1184) and
  are in no registry. The board is part of the stack `csb0` there and may not be pulled, so the start of the whole stack
  fails. Still complete are 235 to 240 (releases 91 to 96, images `csb0-joe-board:source-…`: keep them) and 241 onwards.

### OPS-354 routing gates (preparation only)

Keep the OPS-354 PR **DRAFT and unmerged until Markus's cut-over go**: merging lets a later csb0 switch apply items 1 and 5.

Run `python3 tests/T76-joe-slash-routing.py` before review. On the approved
v2 source after the switch, run
`python3 tests/T76-joe-slash-routing.py --live --joedesk-source SOURCE`.
This delegates the canonical version, health allowlist, feed freshness and
anonymous/spoof matrix to JoeDesk's own smoke and additionally checks HEAD.
A health redirect is `auth_required`; db621bf's missing `/joe/healthz` cannot
pass. Near-health paths, UI/assets and six reads require unstamped SSO denials.
With an active v1 set, `python3 tests/T76-joe-slash-routing.py --live` instead
checks anonymous and spoofed `/joe/`, data/history and CSS reads behind SSO;
it requires neither a v2 checkout nor v2 public health. The active release set
also determines the full-mode image and pull policy (`never` for previous).

Item 1 deletes aliasing headers at `web-secure` before routing and strips user,
email, preferred username and groups identity headers before forwardAuth.
Static, live and workstation tests include underscore, dot and mixed aliases.
The pinned v2 server reads only the literal lowercased `x-auth-request-user`;
Node does not turn punctuation aliases into that key. oauth2-proxy v7.15.3
loads identity from its session; its header stripper also normalizes underscores
when removing managed headers, rather than using them as authentication.
See the [pinned header middleware](https://github.com/oauth2-proxy/oauth2-proxy/blob/v7.15.3/pkg/middleware/headers.go)
and [session loading](https://github.com/oauth2-proxy/oauth2-proxy/blob/v7.15.3/oauthproxy.go).
Traefik's [`aliasHeadersStrategy: delete`](https://doc.traefik.io/traefik/migrate/v3/#v3712)
requires v3.7.12 or newer; v3.6.20's underscore-only predecessor does not cover
dots. csb0 declares the floating `traefik` image, so its running version/support
is **unverified by this no-SSH preparation**. OPS must record the exact deployed
version and verify option support before switching; this ticket changes no pin.

Post-deploy item 6 requires a separate signed-in paper-only Fleet Config edit:
send synthetic `X-Auth-Request-User` and `X-Forwarded-User` through the trusted
public proxy using a private authenticated cookie jar. Check privately that
the new audit entry's actor equals the authenticated SSO identity, differs
from the synthetic identity, and has the expected successful revision/key.
Restore the original setting through the same Diff/Confirm/Propagate flow,
then verify its attributed audit entry too. Never print cookies, actor values,
config bodies or real data in evidence. Keep `authResponseHeaders` enabled;
this check complements the anonymous spoof matrix and remains an OPS gate.
Include `X_Auth_Request_User`, `X.Auth.Request.User`, `X-Forwarded_User` and
the preferred-username/groups/email variants in that signed-in request too.

T76 v2 live mode requires a clean Git source checkout at the exact active
flake.lock revision before it invokes that source's smoke. An immutable
source archive can run upstream smoke directly; use an exact Git checkout
for T76's additional source-identity gate.
CI wires T100, T101 and T102 beside T76. T101/T102 attempt immutable archives
through the same Nix GitHub fetch transport as full T76. If the private source
cannot be fetched, CI emits an explicit warning and source-dependent skips;
the remaining T101 guards still run. A skip is never producer/host-gate evidence.

### Linux evaluation evidence for the release-set-only item

On an authorized Linux evaluator with locked inputs already available, use
`nix eval --offline --no-update-lock-file --raw .#nixosConfigurations.csb0.config.system.build.toplevel.drvPath`
before and after applying only item 2, keeping item 1's routing identical on
both sides. Compare hsb0 in the same way. Keep the same Git HEAD/source-info
metadata for both evaluations (apply item 2 uncommitted to that baseline), so
a configurationRevision change from different commits does not confound the
comparison. Include the new JSON with `git add -N` for Git-backed flake
evaluation. This is an evaluation comparison, with no build or switch.
T100 compares the csb0 static spec against 68ae6846, and hsb0 against main
1034a7c5 (#1063): image, full Compose spec, executor service, units, firewall, users
and real source derivation paths. It evaluates Linux packages in a disposable
local store without building. The whole-host toplevel derivation comparison
above remains a separate OPS gate; T100 does not claim it passed.

### OPS-354 cutover order and stopped-writer swap

The OPS-354 activation (with the OPS-408 r17 producer flip) sets `active = v2`;
it merges only as the cut-over's merge_sha under the hsb0/csb0 freeze and is not
itself permission to switch. The v1 board was db621bf (legacy `calendar`,
26.09.21.12.00, sequence 23, no matching tag). The
active v2 source is main 2ef6dbb8a293832cd13cef370fc7de16bc1fe5d0
(JoeDesk release-coordinate PR #591, published by its merge to main, release 97, the first one that comes as an image from the registry); supersedes
6de15a0 / 261229204934.0.0 / sequence 96, live 2026-12-29 23:25 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #578, published by its merge to main, release 96 / continuous merge, with stricter checks on stored Account, History and Results data and consistent History health checks),
5d82f7b / 261229100556.0.0 / sequence 95, live 2026-12-29 12:51 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #558, release 95 / continuous merge, with faster Vienna day keys, a clock check for indexed History and Account start updates across windows),
11c973d / 261229022543.0.0 / sequence 94, live 2026-12-29 06:30 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #545, release 94 / continuous merge, with faster History, clearer Account charts, incomplete Results warnings and updated contract validation at revision 12),
1d64507 / 261228085508.0.0 / sequence 93, live 2026-12-28 12:13 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #508, release 93 / continuous merge: Clarify Desk fees and position details on phones and desktop (r136-a) (#447). Results: clarify phone totals after fees and tighten report captions (r136-b) (#446). Clarify Settings and System copy and keep the Events heading stable (r136-c) (#445). Clarify History and Account charts and keep comparisons steady (r136-d) (#448). Center kept holdings and improve Desk phone summaries (r137-a) (#452). Clarify read-only Settings and System copy on phones (r137-c) (#450). Even out History Money spacing and clarify Account notes (r137-d) (#451). Compact Desk positions and improve phone wrapping (r138-a) (#456). Results: fit long tickers and amounts, simplify notes on phones and desktop (r138-b) (#455). Clarify AI capacity and fix Settings spacing and System path wrapping (r138-c) (#454). Harden CDP refresh promises and speed up screenshots (r139-c) (#458). Speed up P3 board visits and harden browser cleanup (r139-a) (#459). Speed up signed-out DOM checks and harden shard cancellation (r139-b) (#460). Batch P4 Results browser reads and clean up fallback scripts (r140-a) (#463). Browse older Desk changes on the paper dashboard (r140-c) (#461). Reuse stable paper Desk position rows on refresh (r140-b) (#462). Restore plain Node Board Settings tests and catch loader drift in package CI (r141-b) (#465). Speed up live DOM queries in the Node signed-out preview matrix (r141-a) (#466). Speed up shared Chrome screen audits in P3, P4 and P5 (r142-a) (#471). Reject missing or duplicate P5 groups and incomplete Settings sweeps (r142-b) (#470). Give the paper Results calendar one Tab stop and arrow navigation (r141-c) (#467). Filter long System change logs by send outcome (r142-d) (#468). Show Vienna years in multi-year Account chart readings (r142-c) (#469). Explain why each paper Curve value is estimated (r143-c) (#473). Catch missed Board privacy and read-only checks in P3 (r143-b) (#475). Reduce attribute work in signed-out Chrome captures (r143-a) (#476). Reject incomplete, misassigned and unexpected P6 browser evidence (r144-b) (#477). Keep open paper dashboard explanations visible on resize (r144-c) (#478). Overlap strict Chrome worker setup and diagnose CDP timeouts (r144-a) (#480). Check each Results budget click against its render reason (r145-b) (#481). Reuse civil date ordinals in the independent Results reference (r145-a) (#483). Keep grouped closes inside the Results summary chart (r145-c) (#482). Catch invalid P3 Board worker durations and setup fallbacks (r146-b) (#487). Reuse exact wall-clock conversions in paper Desk rendering (r146-a) (#485). Show the Vienna data date and distinguish the repeated hour on sign-out (r146-c) (#486). Reject empty and double-counted browser groups in P3–P5 (r147-b) (#489). Show both ages when Board numbers stop changing (r147-c) (#490). Speed up seeded Results layout comparisons (r147-a) (#491). Require a busy final host sample for Board and Results CI exceptions (r148-b) (#493). Keep paper Appearance aligned with the current tab’s theme (r148-c) (#494). Speed up Open matrix fixture setup and exact HTML lookups (r148-a) (#496). Keep invalid probe clocks from scaling Board and Results CI limits (r149-b) (#497). Speed up shared Results calendar date reads (r149-a) (#499). Explain why paper Results uses different trade counts (r149-c) (#498). Reject incomplete P3 Board long-task evidence (r150-b) (#501). Speed up the Today matrix without skipping renders (r150-a) (#502). Catch invisible tooltips and headings in P3 keyboard help (r151-b) (#504).; contracts unchanged from release 92),
c624253 / 261226111241.0.0 / sequence 92, live 2026-12-28 09:00 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #444, release 92 / continuous merge: Desk tab: less small print and clearer Today card (Tick F2/F5 follow-ups) (r104-a) (#340). Charts: one short interaction hint instead of gesture small print (Tick F2) (r104-c) (#341). Results tab: less small print, no duplicated hero figure (Tick F2 + #232 L1) (r104-b) (#342). Clarify Settings and System status rows and Events filters (r135-d) (#442).; contracts unchanged from release 91),
7150d26 / 261225091454.0.0 / sequence 91, live 2026-12-25 12:25 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #441, release 91 / continuous merge: Speed up board fixtures and UI checks and harden browser cleanup and offline writes (#437). Speed up History and Header-Nav CI checks and harden browser cleanup (#438). Speed up signed-out CI and cancel sibling shards on invalid reports (#439).; contracts unchanged from release 90),
f902f2f / 261225074838.0.0 / sequence 90, live 2026-12-25 10:14 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #440, release 90 / continuous merge: Speed up P3, P5 and Results browser checks and harden failure cleanup (#434). Speed up Desk sessions and Settings tests and harden browser cleanup (#435). Speed up Results and Desk tests and harden browser cleanup (#436).; contracts unchanged from release 89),
d8affb7 / 261225052729.0.0 / sequence 89, live 2026-12-25 07:33 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #433, release 89 / continuous merge: Speed up browser budget attribution and harden CI probe and quiet-host checks (#425). Speed up Results and static CI tests and harden offline input handling (#426). Speed up P4 and P6 browser checks and harden signed-out runners (#427). Harden release evidence and browser checks, speed up verification tests (#424). Speed up release and workflow checks and harden CI evidence handling (#431). Speed up account and History tests and harden browser cleanup (r132-b) (#432).; contracts unchanged from release 88),
36a7e87 / 261225011941.0.0 / sequence 88, live 2026-12-25 05:24 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #430, release 88 / continuous merge: Batch History and Phase B browser checks and harden Desk audits (#396). Speed up History and Settings suites and harden fleet and position checks (#400). Fix P3’s one-second fixture flake and batch Desk browser checks (#401). Speed up P5, History and Settings browser checks and harden teardown (#402). Recover collected CDP promises and harden browser CI (#403). Speed up board and account tests and harden UI and feed edge cases (#404). Speed up server contract and Open result tests and fix stale fixture sockets (#405). Speed up account history tests and harden retention, continuity and endpoint contracts (#406). Speed up board settings and feed tests and harden position claims and v1 validation (#407). Speed up history backfill and static checks and harden offline inputs (#410). Speed up browser budget tests and harden probe validation and quiet waits (#409). Speed up account and signed-out tests and cover retention and layout boundaries (#411). Speed up signed-out CI tests and harden browser sharding, scans and cleanup (#408). Speed up CI fixtures and harden release, preview and browser lock checks (#412). Speed up JoeDesk model and history tests and harden boundary cases (#414). Speed up Desk feed tests and harden board sweep, P6, and browser cleanup (#415). Speed up History and Settings browser checks and harden preview capture (#416). Speed up Results tests and harden fixture and gate validation (#417). Speed up P3/P5 browser fixtures and harden navigation, viewport checks, and cleanup (#413). Harden server history recovery and cut contract test runtime (#419). Harden board settings, fleet validation and gateway health while speeding up CI tests (#418). Speed up browser runner checks and harden CDP, worker reports and cleanup (#422). Speed up Desk and account tests and harden browser checks (r129-b) (#423). Harden JoeDesk contract validation and client feed recovery (#420). Fix shared tooltip teardown in CI and speed up feed and navigation checks (#428). Speed up board sweeps and harden browser preview capture (#429).; contracts unchanged from release 87),
f96378b / 261224111726.0.0 / sequence 87, live 2026-12-24 22:32 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #399, release 87 / continuous merge: Protect retained history, harden offline writes and batch static checks (#390). Reduce browser CI round trips and harden CDP sessions and worker reports (#391). Overlap long UI and history checks and harden test teardown (#392). Speed up release-set verification and harden smoke checks, browser locks and board sweeps (#393). Speed up Settings, P6, header navigation and term-focus browser checks (r121-a) (#395).; contracts unchanged from release 86),
9310fa6 / 261224070413.0.0 / sequence 86, live 2026-12-24 10:29 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #389, release 86 / continuous merge: Speed up P3/P5 browser checks and harden board cleanup (#387). Speed up JoeDesk browser checks and harden reloads, fixtures and focus assertions (#388).; contracts unchanged from release 85),
f1c868e / 261224002700.0.0 / sequence 85, live 2026-12-24 04:24 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #386, release 85 / continuous merge: Batch Chrome screen audits and harden browser CI helpers (#381). Speed up verification and smoke checks, stop cancelled browser lock waiters (#382). Speed up Results, History and P6 CI and tighten browser gate validation (#383). Speed up preview file checks and harden offline adoption and migration (#385).; contracts unchanged from release 84),
baf669f / 261223205457.0.0 / sequence 84, live 2026-12-24 00:30 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #384, release 84 / continuous merge: Harden client routing, theme persistence, CalVer display, and sign-out handling (#364). Trim redundant frame waits in P4 and interactive browser checks (#367). Harden dashboard workers and keep gaps accurate across long histories (#365). Speed up P3 layout checks and stabilize browser orchestration (#370). Harden long-history recording, recovery and server read consistency (#371). Stabilize Board History timings and speed up P5 and P6 browser checks (#372). Trim redundant browser waits and navigations in Results, Settings and Desk (#376). Speed up Board fixtures, Phase B browser checks and PNG capture (#379). Speed up signed-out browser reloads, P3 navigation and preview CI (#378). Harden Desk and chart rendering for sparse histories and fast filter changes (#369). Preserve retained History through backup and harden release and Results tools (#368). Harden Results for long histories and Settings for concurrent saves (#373). Retain decision history and harden client navigation and fleet writes (#374). Harden fleet audits, atomic storage and replayable history backfills (#375). Harden offline data preparation and speed up release-set verification (#377).; contracts unchanged from release 83),
d5a9af7 / 261223102446.0.0 / sequence 83, live 2026-12-23 21:21 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #366, release 83 / continuous merge: Events: filter the decision timeline by desk and kind and count matching moments (#350). Speed up signed-out browser snapshots and recovery checks (#351). Stabilize history controls across state polls and delayed renders (#349). Preserve outage edges and desk provenance across history compaction (#352). Summarize pending settings changes and pinpoint validation errors (#353). Speed up browser width sweeps and rebalance P3 pull request workers (#354). Harden Account and History analytics across sparse and long windows (#355). Speed up the P5 Settings width sweep by overlapping resize frames and pointer checks (#357). Preserve backfill gap evidence and harden history storage and diagnostics (#356). Overlap CI preview negatives with the full browser captures (#359). Harden fleet normalization, audit diagnostics and board settings validation (#358). Harden Results, performance and formatting for long, sparse histories (#360). Protect account history during recovery and harden server request handling (#362). Speed up P6 phone checks and Results zone subsets (#363). Harden client polling, worker recovery and sparse board state (#361).; contracts unchanged from release 82),
7cdc1d7 / 261222092530.0.0 / sequence 82, live 2026-12-23 10:32 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #348, release 82 / continuous merge: CI speed: faster ci.yml (r105-a) (#346). Decision timeline in events view (r105-c) (#347).; contracts unchanged from release 81),
fbcb306 / 261221211913.0.0 / sequence 81, live 2026-12-22 10:25 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #345, release 81 / continuous merge: Fix r78 review findings: USD average size, Results coverage window, and History streak (#343).; contracts unchanged from release 80),
a72f2d5 / 261221022505.0.0 / sequence 80, live 2026-12-21 08:20 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #339, release 80 / continuous merge: Results: best and worst trade (r101-a) (#336). Desk: open positions count per desk (r101-b) (#337). Fix JOED-173 fix3 snapshot timeout under release local checks (r103-a) (#338).; contracts unchanged from release 79),
bf8da12 / 261220144810.0.0 / sequence 79, live 2026-12-20 17:03 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #335, release 79 / continuous merge: Desk: per-desk time since last trade (r99-a) (#333). Account: max drawdown over selected range (r99-b) (#334).; contracts unchanged from release 78),
cd4013f / 261220084908.0.0 / sequence 78, live 2026-12-20 10:49 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #332, release 78 / continuous merge: Speed up board fixtures and Account hero browser checks (r91-b) (#316). Speed up the P5 gate browser checks by 24% locally (r92-b) (#317). Speed up phase-b browser checks by reusing settled Desk views (r92-a) (#318). r94-b · Speed up P3 Desk browser sessions (#322). Show average up and down days in the visible Account window (#312). Show open paper positions ahead, behind and average size by desk (r91-a) (#315). Show average win, average loss and current streak in Results (r93-a) (#319). r93-b · Show up and down days and the current streak in History (#320). r95-a · Speed up P3 header navigation browser checks (#324). r95-b: Speed up Board and Results browser budget checks (#326). r96-a: Speed up Chrome startup, CDP commands and page setup (#327). r96-b: Speed up browser contract smoke and Results gate orchestration (#328). r97-b · Speed up P5 Settings browser checks (#329). r97-a · Speed up P6 viewport and signed-out browser checks (#330). CI: run release-set and docker on hosted Ubuntu (agm2 runner starvation) (#331). Settings: show closed paper trade coverage (r94-a) (#321).; contracts unchanged from release 77),
70492ab / 261219152704.0.0 / sequence 77, live 2026-12-19 20:14 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #323, release 77 / continuous merge: Speed up P3 History and Desk browser checks (#305). Speed up static board UI checks by removing redundant scans and copies (#308). r90-b · Speed up P4 Results browser checks (#313). Results: show closed paper trades by desk in Trade profile (r88-a) (#307). History: show the best and worst days without reporting gaps (r89-a) (#310). r89-b — Show paper history coverage in Settings (#311).; contracts unchanged from release 76),
36b33b1 / 261219092917.0.0 / sequence 76, live 2026-12-19 13:45 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #309, release 76 / continuous merge: Speed up P6 browser checks and preserve all 18 screenshots (r82-a) (#295). r80-a: Reduce repeated work in the signed-out browser gate (#296). r83-a: Speed up synthetic preview capture in CI (#299). Rank desks by euro change in the visible History window (r81-b) (#292). r83-b · Summarize feed and broker readiness in Settings (#293). Results: show Long vs Short in Trade profile (r84-a) (#297). r87-a · Speed up the P5 Settings browser gate (#304). r86 · Retain paper history without age pruning, isolate desk faults and import historical observations (#303). Account · Show distance from the visible window high (r85-a) (#300). Desk: Show the largest symbol’s share and oldest open position (r84-b) (#301).; contracts unchanged from release 75),
6cab988 / 261219032050.0.0 / sequence 75, live 2026-12-19 09:35 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #298, release 75 / integration #294: r78-a · Speed up the P4 Results browser gate (#285). r79-b: Speed up the package CI test suites (#286). Speed up P3 browser checks by balancing groups and reusing sweep settings (#287). Results: show top winning and losing symbols (r80-b) (#288). Show Long, Short and net exposure in Desk open positions (r81-a) (#290). r82-b · Show up days and the current streak in the Account window (#291).; contracts unchanged from release 74),
6612282 / 261218211634.0.0 / sequence 74, live 2026-12-19 01:25 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #289, release 74 / integration #283: Cut CI preview time by 39.5% locally with parallel proxy and actor captures (#275). Run signed-in P6 desktop and phone checks in parallel on 4+ CPUs (#276). r78-b · Speed up the P5 Settings browser gate (#284). Show best and worst days in the visible Account window (#277). History: summarize daily moves in the visible window (#278). Results: summarize active trading days in Trade profile (r76-b) (#279). r77-b · Show paper desk check-ins and runtime status in Settings (#280). Desk: Show unrealized P&L movers for open paper positions (#281).; contracts unchanged from release 73),
27ed695 / 261218154345.0.0 / sequence 73, live 2026-12-18 19:27 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #282, release 73 / integration #274: Cut signed-out PR browser time by 16.5% with a third browser slot (#273). Show maximum drawdown and recovery for the visible History window (#265). Show a Trade profile for the selected Results period and desks (#268). Show open paper exposure and concentration in Desk positions (#270). Show feed and broker freshness in Settings (#271).; contracts unchanged from release 72),
5100bbf / 261218113405.0.0 / sequence 72, live 2026-12-18 15:10 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #272, release 72 / continuous merge: Stabilize the History pinch check and speed up functional PNG captures (#266). Show highs, lows and the biggest drop in the visible Account window (#269).; contracts unchanged from release 71),
7f8cdf1 / 261218074104.0.0 / sequence 71, live 2026-12-18 10:34 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #267, release 71 / continuous merge: Speed up browser CI with parallel signed-out widths under one lock (#262). Show gross, fees and net by symbol in paper Results (#264).; contracts unchanged from release 70),
d9ec3f7 / 261218031828.0.0 / sequence 70, live 2026-12-18 06:54 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #263, release 70 / continuous merge: Compare today’s closed paper trades with the week on each desk (#261).; contracts unchanged from release 69),
6f65926 / 261217222823.0.0 / sequence 69, live 2026-12-18 02:30 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #260, release 69 / continuous merge: Show elapsed time and gaps in Desk sparklines (#259).; contracts unchanged from release 68),
33f9cb2 / 261217172825.0.0 / sequence 68, live 2026-12-17 23:26 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #258, release 68 / continuous merge: Show what happened and what to check next on each paper desk (#257).; contracts unchanged from release 67),
1550507 / 261217135658.0.0 / sequence 67, live 2026-12-17 17:37 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #256, release 67 / continuous merge: Show each desk’s latest paper trades and after-fee outcomes (#254).; contracts unchanged from release 66),
b1841d3 / 261217102040.0.0 / sequence 66, live 2026-12-17 13:44 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #255, release 66 / continuous merge: Explain incomplete desk totals and surface rollback and Account History failures (#251). Speed up browser CI with CPU-limited parallel groups and exact DOM reuse (#253). Speed up package tests, OCI builds and release-set verification (#252).; contracts unchanged from release 65),
3cb755c / 261217032824.0.0 / sequence 65, live 2026-12-17 06:33 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #250, release 65 / continuous merge: Withhold incomplete desk totals and correct feed ages and Account History headers (#249).; contracts unchanged from release 64),
3d5448c / 261216172247.0.0 / sequence 64, live 2026-12-16 20:26 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #248, release 64 / continuous merge: r64: UX polish (Tick r63 L1 + remaining P-items) (#247).; contracts unchanged from release 63),
5b0f5ca / 261216102805.0.0 / sequence 63, live 2026-12-16 14:23 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #246, release 63 / integration #245: JoeDesk UX r63-a: Results absorbs History (Curve), Desk · Results nav (#242). JoeDesk UX r63-b: Desk home order and scope lines (#244).; contracts unchanged from release 62),
c1656e3 / 261216032215.0.0 / sequence 62, live 2026-12-16 07:21 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #243, release 62 / integration #241: JoeDesk UX r62-b: Results: Trades tile instead of repeated Result (#238). JoeDesk UX r62-a: Desk polish: info popover, tap targets, empty space (#239). JoeDesk UX r62-c: Settings: section list follows scroll (#240).; contracts unchanged from release 61),
1a03bd4 / 261215163345.0.0 / sequence 61, live 2026-12-15 19:15 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #237, release 61 / integration #236: JoeDesk UX a: header freshness pill and Desk caveats (#234). JoeDesk UX b: Settings and System split (#233). JoeDesk UX c: Results tiles and phone collapsed cards (#232). JoeDesk UX d: phone first screen: Today and desks first (#231).; contracts unchanged from release 60),
e1d909f / 261215112047.0.0 / sequence 60, live 2026-12-15 15:52 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #235, release 60 / integration #230: Keep Results feed health intact on exact retries after Vienna midnight (#221). CI: shard browser tests and skip them for server-only changes (#224). CI: revert browser sharding, keep server-only skip (#225). Results: end the Day chart at the finished day’s exact close (#222). Settings: keep keyboard focus visible in long change reviews (#223). Account: keep the range change and chart on the headline snapshot (#226). Keep History tooltips and crosshairs inside the visible window (#227). Desk and Settings: stop showing board receipt ages as broker checks (#228). Withhold account balances observed after snapshot generation (#229).; contracts unchanged from release 59),
c239d26 / 261214071025.0.0 / sequence 59, live 2026-12-15 09:59 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #220, release 59 / integration #219: Settings section links and Desk's "set in Settings" link move keyboard focus to the destination heading, so the next Tab continues in that section (#216); the shared `readBody` request reader answers 413 as soon as a declared Content-Length is over the limit, so Inbox, board-settings and Fleet propagate writes do not wait for the rest of the upload while chunked writes remain bounded as bytes arrive (#217); History dates snapped observed values at their observation instant so the tooltip timestamp, crosshair and values agree, while all-estimated gaps keep their interpolated pointer time (#218); contracts unchanged from release 58),
269c18f / 261213220421.0.0 / sequence 58, live 2026-12-14 03:21 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #215, release 58 / integration #214: Account and History label repeated Vienna fallback-hour timestamps with CEST or CET across tooltips, axes, accessibility, comparisons and event text, while fallback-day axis labels stay clear (#211); Fleet audit rejects an invalid complete stored action log before serving or bounded-ring truncation so propagation cannot silently erase its evidence (#212); Settings says whether the current draft is saved in this browser and asks before a reload, close or navigation loses changes that are neither saved nor sent (#213); contracts unchanged from release 57),
f3e13b4 / 261213152118.0.0 / sequence 57, live 2026-12-13 18:45 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #210, release 57 / integration #209: Settings keeps a fleet-settings draft when a newer version is saved, names that version, marks same-setting conflicts and requires review again; saved release-56 drafts are migrated when possible or retained with an explanation (#206); Results labels repeated Vienna fallback-hour times with CEST or CET so the two real instants stay distinct while ordinary compact times stay unchanged (#207); Fleet Config keeps an already-committed normalized config available and enforced while a stranded audit write remains pending for retry and can later finalize (#208); contracts unchanged from release 56),
fe130b4 / 261213080134.0.0 / sequence 56, live 2026-12-13 11:28 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #205, release 56 / integration #204: Account tooltips treat an instant strictly after the last observation inside a visible trailing no-data interval as unrecorded while the exact last endpoint remains readable (#201); Fleet Config reports a valid unrejected static revision as `current` with its real age rather than `fresh` (#202); Settings change logs and send messages use the setting names shown on the page (#203); the published contract set changes to revision 12 because Fleet Config healthz adds `current`, and external smoke checks must accept it),
673f122 / 261212190328.0.0 / sequence 55, live 2026-12-13 04:44 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #200, release 55 / integration #199: refused fleet-setting reasons remain at their fields and in the edit bar until fixed (#196, JOED-208); Account tooltips treat an instant strictly inside a visible history gap as unrecorded while exact edges remain readable (#197); Results keeps the executor's own daily close for every finished day and uses the board's last exact observation only where none was supplied (#198), correcting release 54's incomplete #192 note; contracts unchanged from release 54),
3d28755 / 261212040337.0.0 / sequence 54, live 2026-12-12 07:32 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #195, release 54 / integration #193 with follow-up #194: Settings About keeps the six newest releases visible and puts older release history in a collapsible disclosure (#190); Today percentage derives its starting baseline only when the cells share a contract-valid receipt instant (#191); an exact per-desk close ledger filled null or omitted producer closes and also replaced supplied producer closes that differed from the board's last exact observation, without carrying money across an unobserved Vienna date (#192); closed older-release rows leave layout and manual refresh waits for its pending render (#194); contracts unchanged from release 53),
eaabf7e5 / 261211103635.0.0 / sequence 53, live 2026-12-11T14:51:22Z with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #189, release 53 / integration #188: the real board Settings modules run under plain Node in the test suite, test-only with board behavior unchanged (#185); a History row whose only number is Open result starts its bookkeeping basis, so Results cuts at the actual boundary (#186); malformed UTF-8 bytes on the data and Results inboxes are durably rejected as `400 contract_invalid` without replacing the exact last-good snapshots (#187, #184); contracts unchanged from release 52),
eaa00905 / 261210192410.0.0 / sequence 52, live 2026-12-11T00:23:43Z with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #183, release 52 / integration #182: phone position rows give the right-hand Open result figure a visible label and one complete accessible name (#179, JOED-207); validated Settings account starts preserve every safely representable cent in the Since start comparison and basis (#180); aborted authenticated inbox uploads leave last-good feed health and rejection storage unchanged, while complete invalid payloads remain durable rejections (#181); contracts unchanged from release 51),
bbcc4c01 / 261209215452.0.0 / sequence 51, live 2026-12-10T03:31:58Z with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #178, release 51 / integration #177: signed-out section labels take their own line without displacing grid cells; Positions and Kept holdings separate shared panel/price health from each row's Today's-result precision and keep healthy closed phone summaries quiet; History > Desk changes omits valuation-status sentences and renders v2 issue codes in board wording; short holdings show the magnitude once without a duplicate minus; the account base-currency chip keeps its word spacing (#174, JOED-206); contracts unchanged from release 50),
31a75e1e / 261209142652.0.0 / sequence 50, live 2026-12-09 19:22 Europe/Vienna with `/joe/healthz` verified and no adoption record (JoeDesk release-coordinate PR #176, release 50 / integration #175: the phone Market title keeps its state on its own line (#171, JOED-205); Results reject duplicate daily summaries under the unique-day rule (#172); an unreadable inbox token secret fails closed (#173); the published contract set changed from release 49),
8e38f632 / 261209003050.0.0 / sequence 49, adoption record missing (JoeDesk release-coordinate PR #169, published by its merge to main, release 49 (no release ticket recorded): History rejects a persisted envelope when its generatedAt and receivedAt receipt clocks disagree; exact account values beyond signed 64-bit are preserved; on tablet and phone, a position update from another day names that day in the holding line (JOED-204); contracts unchanged from release 48),
1097160c / 261208140953.0.0 / sequence 48, adoption record missing (JoeDesk release-coordinate PR #164, published by its merge to main, JOED-203 release 48: JOED-201 makes the Positions Updated column name its day when the update is not from today; JOED-202 hardens the Fleet audit-key uniqueness invariant; contracts unchanged from release 47),
dad48e07 / 261119221928.0.0 / sequence 47, adoption record missing (JoeDesk publication PR #161, release PR #160, JOED-199 release 47: changes only a CI check, board behaviour and contracts unchanged from release 46; JOED-197 timing breach after an unsatisfied quiet wait is inconclusive),
6d5d2570 / 261111154448.0.0 / sequence 46, live 2026-11-12T10:28:41Z (JoeDesk publication PR #158, release PR #157, JOED-193 release 46: changes only CI checks, board behaviour and contracts unchanged from release 45; JOED-190 sharded signed-out matrix, JOED-191, JOED-192 push Results plan + nightly full Results),
6ba8051a / 261109023132.0.0 / sequence 45, live 2026-11-09T08:53:35Z (JoeDesk publication PR #152, release PR #151, JOED-189 release 45: changes only CI checks, board behaviour and contracts unchanged from release 44; JOED-187 CI timing guards scale with the calibrated probe slowdown),
fa97f884 / 261104111323.0.0 / sequence 44, live 2026-11-08T11:31:16Z (JoeDesk publication PR #150, release PR #149, JOED-183 release 44: changes the board only, contracts unchanged from release 43; JOED-185 honest account chart; Signal Tuesday edition 3 CI work, JOED-178–182, 184, 186, 188),
36fecfeb / 261101023838.0.0 / sequence 43, live 2026-11-01T11:14:45Z (JoeDesk publication PR #144, release PR #143, JOED-177 release 43: changes the board only, contracts revision 11 accepted beside revision 10, pusher unchanged; JOED-173 honest signed-out board, frozen and never readable as live; JOED-175 sign-in check across a restored tab; JOED-149 desk DAY fx proof accepted, not yet emitted),
a76621e4 / 261031052151.0.0 / sequence 42, published, never live: its only switch (2026-10-31T16:55Z) rolled back on feeds_not_ready (JoeDesk publication PR #142, release PR #141, JOED-174 release 42),
daa49125 / 261030154842.0.0 / sequence 41, live 2026-10-31T05:04:23Z (JoeDesk publication PR #140, release PR #139, JOED-172 release 41: JOED-170 faster Results switching, legacy-identical),
2ad81321 / 261030085000.0.0 / sequence 40, live 2026-10-30T11:34:29Z (JoeDesk publication PR #138, release PR #137, JOED-171 release 40: release-39 follow-ups JOED-158, JOED-168 and JOED-169),
95aa9342 / 261029192345.0.0 / sequence 39, live 2026-10-30T08:44:03Z (JoeDesk publication PR #136 (first publication #133), release PRs #132 and #134, JOED-159 release 39: board only, contracts unchanged from release 37; the JOED-144 board redesign (whole-account chart, History minimap and natural zoom, session-dated Desk, Results redesign, honest reasons and a quieter board, account start in Settings, backups covering the new stores) with sweeps 2 and 3 from the never-deployed release 38 (JOED-129–134, JOED-140–142)),
9ec65b46 / 261029075623.0.0 / sequence 38, published, never deployed,
aedc6664 / 261028202622.0.0 / sequence 37, live 2026-10-29T07:51:18Z,
b1863082 / 261028081016.0.0 / sequence 36, live 2026-10-28T20:23:05Z,
2d36c7b4 / 261027124551.0.0 / sequence 35, live 2026-10-27T20:18:18Z,
a3a3683d / 261026232616.0.0 / sequence 34, live 2026-10-27 03:30Z,
e96ff9a5 / 261026070713.0.0 / sequence 33, live 2026-10-26 20:06Z,
8be38581 / 261025221940.0.0 / sequence 32, live 2026-10-26,
20c37cdd / 261025144826.0.0 / sequence 31, live 2026-10-25 21:22Z,
d4eb6627 / sequence 30, cdf843a5 / sequence 29, a60f4c56 / sequence 28,
040d6756 / sequence 27, 6eacd6c7 / sequence 26 and d36b5295 / sequence 25), tree be3d335d955ed7e426da7d77a930946b9881253c,
`inspr-calver-3` / 261230084158.0.0 / sequence 97. Version, sequence, source tree, closure and contract/image digests come from the main-CI release-set artifact.
JoeDesk main CI run `52720952027` attempt 1 passed package, browser and Docker validation and produced identical builds.
`release-set.json` SHA256 is
`f025d6ee6fb24c0c7d381609b8a2b2e7ade38234d24694101186c369ed9f3c62`.
Its source closure SHA256 is `a01ee0089af6ef411db250ced538bcf2baf521fd2f0572103c1325594cd10fc8`.
Image `ghcr.io/markus-barta/joedesk:261230084158.0.0`
has digest `sha256:e69361e2b8e20f842efc6a7c808961c2ceaa09d2db69d059df27e905c3ed03b4`; its labels name the same version and commit.
To roll back the board to release 96, activate generation 240 of csb0: its image
`csb0-joe-board:source-6de15a0fbf8d62e3f9c05f06afa87400844e2192` (digest
`sha256:3bfffbba168f53cc80856783ed5c824724169bf8106d13ca910875189005cf10`) was built on the host and is in no registry.

The published release-97 contracts manifest revision 12 has set SHA256
`abcfb3ede5712751d18d38b22a26805e05b6eef1d2e6e7f50f643bd792f4f84f`.
Published `release/contracts.json` SHA256 is
`2d1285a27a74db80df8d843aec98209a6376dd2ea0b742800ad95e073e14c973`.
Both published hashes match releases 95 and 96. All 17 files in `contracts/` and
the published `release/contracts.json` are byte-identical across these
releases, including the seven schemas and all three participant requirements.

Release 95 changed both published hashes at revision 12.
JoeDesk #547 speeds up Vienna day calculations in the Results contract.
With #548, the History panel withholds an indexed series when its newest
point is more than five seconds ahead of receipt. Only the set digest and
the three participant digest references change in the manifest. All seven
JSON schemas and the compatibility IDs are unchanged from release 94.

The published release-94 contracts manifest revision 12 has set SHA256
`a8494f472a503634eaf58478d3679f62363c34ba18cba3e8c44a286f326981a1`.
Published `release/contracts.json` SHA256 is
`ac418e0e819d94f993c292ab298b0f6e6f213220e30ba28966643ca42684f08e`.
Release 94 changes both published hashes without changing the manifest revision
or payload schemas. JoeDesk #542 caches parsed schema references. In #543 the
Board reader applies the same five-second clock tolerance as ingress and retains
the last good data on rejection. Releases 56 through 93 published set SHA256
`67b6585397ef10022e86ba333d7665a56e344d5d9bc421443e8eff7b94bf4aa8` and
`release/contracts.json` SHA256 `d3a25118a4f483531a12afcdc8d9b23b3e5a92f2513ad40b6c2c7f7f9341320f`.
Release 56 changed from release 55's revision-11 set `43bb2a6290c57382ad7c73f45325e2e85b87474da0258947e01b8ca227b32f2f` and `release/contracts.json` SHA256 `d2b4976c11696d71c1248addab7200ae0d1b1bedfe4b4478314e3b7914cc5212`.

The deployed `sets.v2.contracts` declaration stays at release 49's revision 11.
Its contract set SHA256 is `c266b39e33e6e15be491263b0ca3575598dd264da3e1a9f6d5a147fc9f1bd49b`
and its canonical declaration SHA256 is `654bda444458362836f659ab73380af409beaa226b07eb317a44f0e0beff6930`.
Both hashes are unchanged from releases 93 to 96. T100 checks the exact published
file and allows only the digest, revision and participant status differences
between the published and deployed declarations. The producer pins and the
shared r24 pusher/executor image stay fixed.

The board accepts revision-11, revision-10 and revision-9 payloads. JOED-149
prepared the hsb0 pusher/executor image `household-v2-switch-set-r21-202611031258`
from nixcfg `729ddf040951a5a0f4ee3acada8613d62255227e`, with the complete vendored
revision-11 set `c266b39e33e6e15be491263b0ca3575598dd264da3e1a9f6d5a147fc9f1bd49b`
and revision 11 configured for pusher and stager. OPS-557/OPS-567 selected
`household-v2-switch-set-r22-202611102200` from nixcfg
`0faf0a8d5f276ef15e1487bc01766f79df9a6ffd` (same vendored set and revision);
OPS-556 selected `household-v2-switch-set-r23-202611131200` from nixcfg
`5b754845115206c7d8469b1629eb644874f32185`, pusher tree
`fc9f97db3b022df988bbd473481404611b1df111`; its rollback was r22
(`sha256:8a768c6551ddc4500c7885bad1a6b71d8375a70b6014383408b9306bf02829b0`).
OPS-556 / JOED-196 now select `household-v2-switch-set-r24-202611172230` from nixcfg
`141676c543ce1f3c0e5fb3f0d24117432fa7c1c4`, pusher tree
`ff8daede6c668cf60783b0ceea7a9eb77fc0edc4`, executor tree
`01683d51760c31ed8c2b23668a38649210a3c5ba`; r23 is the shared-image rollback
(`household-v2-switch-set-r23-202611131200`).
The reviewed first-day pin is fixed at `2026-11-18` (#1251).
No board field or input changes. Revision 10 is an explicit
rollback setting; revision 9 remains the fallback. Image build, host activation
and live producer sign-off remain separate gates. This pusher-family pin change
preserves every board entry, the joedesk flake input and csb0 Compose declaration.
csb0 reads only the active selector and selected board revision/image from this
file; the pusher/executor fields are hsb0 consumers. A new nixcfg merge still
changes csb0's toplevel metadata through `system.configurationRevision` and
Pharos deployment evidence, so Compose equality is not full derivation equality.
Reuse JOED-26's approved adoption scope; live adoption still requires the OPS
gates below. Upstream `release.json` still describes the source as a candidate;
the exact main commit and hashes identify the selected source, with OPS still
owning review and activation.
JOED-20 producer/executor activation and evidence remain separately owned.

The `current` set keeps the v1 board db621bf; its pusher/executor records
match main 1034a7c511ad869056300eafb0ff1ebafcffe0d6 (#1063, including #1061/#1062) and image
`hsb0-joe-board-pusher:household-v2-switch-set-r16d-202610201800`. Main's staging,
local-mailbox wiring and source closure are retained. `previous` preserves
the older flat-net downstream pins; it is historical rollback metadata.

As in r6 (commit 1279da937f98e166207a734c2b2b3294259858db) and r7c
(commit 7314751188628197fef587e402dafc3815eeb5f5), compute each `source_tree`
from the exact main commit with `git rev-parse REV:SOURCE_PATH`, using the
recorded `source_path`. At 1034a7c5 this yields pusher tree
`4258cfee86aac796c226f93d23b4f38289cbcc6a` and executor tree
`d77428b41e00faa71d6cb52f0ace23ba487a4b9d`. These are Git tree IDs from
main, including its literal executor image; T100 separately proves the
release-set indirection evaluates identically. The retained r16d rollback image
is `hsb0-joe-board-pusher:household-v2-switch-set-r16-202610201700`.

R7e local preparation passed T100 with `--prove-current` and the exact d36b5295
source, including full hsb0 main equality and explicit r16 images; T101 passed
29/29 and T93 passed 851/851. The pusher suite passed 548/550 with two explicit
Linux-only skips (real flock and memory-cgroup/OOM isolation); its Python reader
suite passed 14/14. Image import closure and the actual r16-to-r15 rollback
fixture passed. The pusher Nix fixture now preserves the sibling csb0 release
JSON required by the host's release-set indirection. T102, T76 labels-only,
executor evaluation, the Bash 5 guard and the exact-source rehearsal dry-run
passed. T76's full offline flake check could not access the Nix daemon from
the macOS sandbox; it is not passed. The rehearsal used a temporary lab root
and recorded a non-Docker plan; Linux ownership, Docker/image smokes, whole-host
evaluation, live checks, review and cutover remain OPS gates. No push, SSH,
build or deployment was performed.

R7f local preparation merged exact main 1034a7c5 (#1063) while retaining
`joeSet` indirection and main's literal r16d stage image. The r6/r7c tree-pin
method above records the exact main trees, with no change to the active board,
`previous`, or the inactive v2 candidate. The existing JOED-26 adoption scope
and its pending live gates remain in force; this preparation does not migrate
the deployed board or reserve a new version.

T100 passed fully with `--prove-current` and exact d36b5295 source, including
hsb0 main equality and explicit r16d tags. T101 passed 29/29; T93 passed 851/851.
The pusher suite passed 560/562 with the same two Linux-only skips (real flock
and memory-cgroup/OOM isolation); its Python reader suite passed 14/14. Image
import closure, actual r16d-to-r16 retained-pair rollback, and the r16-to-r15
move-aside fixture passed. T102, T76 labels-only, executor evaluation, Bash 5
suite-runnability checks (101 entries), and the exact-source rehearsal dry-run
passed. Nix's disposable store needs a canonical temporary path on macOS;
the storage tests passed with the normal per-user temporary directory and its
matching group ownership. Full T76 remains unpassed: the macOS sandbox denies
the Nix daemon socket. Docker/image smokes, Linux ownership, whole-host
comparison, live checks and cutover remain separate OPS gates. Product review
remains pending: the read-only Claude attempt was unauthenticated and the Grok
fallback could not create its session under the sandbox. Paimos model routing
also could not resolve its API host. No product merge approval, push, SSH,
build or deployment is claimed.

Compared with dafe7909, revision 9 adds optional paper-account cash with a
per-field unavailability reason, per-field position reasons (including an
unmapped desk), and stricter unavailable-value semantics. The read model adds
a `paperCash` cell and accepts the older revision-7 state shape without losing
sequence or last-good values. Contract schema IDs stay v2. Dockerfile,
`server.mjs` routes/identity/health, `scripts/smoke-release.mjs`,
`scripts/prepare-data.mjs` and `release/data-migration.mjs` are byte-identical;
the existing fixture, backup/migrate/verify/restore and swap commands remain
applicable. Re-extracted identity function bytes and the db621bf host gate are
unchanged. Main's Phase A producer contracts are not revision-9 sign-off;
JOED-20 must still supply compatible downstream pins and real evidence.

1. On a workstation, run
   `just rehearse-joedesk SOURCE --dry-run`, then
   `just rehearse-joedesk SOURCE` using the exact published checkout with the
   legacy Git object available. The second command builds db621bf and a60f4c56
   images, stages JoeDesk's own v2 fixture, uses the same swap script as
   production, runs upstream forward smoke through `traefik:v3` and stub
   forwardAuth, checks signed-in spoof replacement/restoration, then restores
   v1 and tests the exact old image, private probes and authenticated reads.
   Only the lab host matcher, entrypoint/TLS and provider/endpoint references
   adapt to loopback; path/method rules, priorities and middleware order come
   from evaluated labels. The fixture server uses its original fixed receipt
   clock, explicitly a lab behavior. It is never freshness evidence for live
   data. Fleet names csb*, hsb*, agm\* and remote Docker contexts are refused.
   The engine name from `docker info` must also be outside those fleet prefixes.
   The default private lab parent is `~/.cache/joedesk-rehearsal/`, inside
   Colima's HOME mount; `--lab-root PATH` must be that parent or a directory
   beneath it, the system temporary directory (`os.tmpdir()`), or `/tmp`
   (`/private/tmp` on macOS), including their descendants. Paths are resolved
   before any source work or lab writes; other parents fail with
   `lab_root_outside_allowed_parents`. Before using
   any lab data, a disposable container must read its marker or the rehearsal
   fails with `lab_root_not_visible_to_docker`. The edge publishes loopback on
   bridge, then joins the internal-only board/auth network; JSON config is
   mounted as `/dynamic.yml`. Docker failures report only subcommand/exit code.
   Store data, backups and all staged/retained/restored swap siblings use one
   per-run `ops354-<uuid>-data` Docker named volume. Helpers mount it at `/lab`;
   both board versions mount it at `/var/lib`, preserving `/var/lib/joe-board`.
   A helper seeds read-only host fixtures into the volume. Every data read,
   backup, verify, swap and strict 1000:1000 / 0700/0600 ownership check runs
   inside containers, where Linux chown works even with a macOS Docker host.
   Host binds carry read-only inputs only. The guarded volume is removed in
   `finally`, even on failure; only source inputs/images remain on the host.
   The dry-run prints this volume command plan and runs T101's real offline
   tests; Docker ownership and smokes remain pending. Stdout is value-free.
   No real token, data, broker or cloud host is used.
2. Record successful rehearsal, Linux before/after drvPath equality for the
   release-set-only refactor, independent review, Amy's approved staged
   producer snapshot and executor reconciliation, and Tick/owner UI decisions.
   In one reviewed cutover commit, update flake URL/lock and the complete
   selected release set together; retain the exact v1 board/pusher images,
   executor runtime/source and NixOS generations on both hosts. Record image
   IDs as well as tags. Keep GC roots for the prior generations and the v2
   source containing `scripts/prepare-data.mjs`; that CLI is not copied into
   the application image. Do not GC or prune these rollback artifacts.
3. Freeze Fleet Config edits and stop **all** board writers, hsb0 pusher and
   stager, including other producer jobs. The executor keeps running: its own
   `/var/lib/paper-desk-executor` is rw, pusher state is ro; it is not a board writer. Pause both hosts' compose update
   timers/services and reconcile units; verify no relevant writer container
   runs. Use each host's existing rendered Compose file only for `stop` and
   status checks. Leave the paper Gateway untouched. On csb0, stop `joe-board`
   with `sudo docker compose -p csb0 -f /etc/compose/csb0/docker-compose.yml stop joe-board`.
   On hsb0, use project `docker`, file `/etc/compose/hsb0/docker-compose.yml`,
   project directory `hosts/hsb0/docker`, and stop `joe-board-pusher joe-household-v2-stage`.
   Pause `compose-csb0-update.timer`, `compose-csb0-update.service`,
   `compose-csb0.service` and the corresponding `compose-hsb0*` units first.
4. With retained immutable v2 SOURCE and Node 22+, create a **new private**
   backup using
   `node SOURCE/scripts/prepare-data.mjs backup --offline /var/lib/joe-board NEW_BACKUP v1`,
   then `node SOURCE/scripts/prepare-data.mjs verify --offline NEW_BACKUP`.
   Record the manifest SHA256, exact old image IDs and retained generations in
   a private record; never commit that record.
   Stage a **new sibling** directory using
   `node SOURCE/scripts/prepare-data.mjs migrate-v2 --offline NEW_BACKUP /var/lib/joe-board.staged-v2 APPROVED_INGRESS_SNAPSHOT ACTUAL_UTC_RECEIPT`.
   The approved snapshot has no receivedAt; the receipt is its actual staging
   arrival in millisecond UTC form, not cutover time. The next producer seq
   must be higher, with non-regressing generation/evidence times. Old staging
   needs a new accepted observation before a fresh-feed smoke can pass.
5. Run the shared forward swap on csb0 only:
   `sudo node scripts/joedesk-data-swap.mjs forward --source SOURCE --staged /var/lib/joe-board.staged-v2 --gid 1000 --writers-stopped`.
   It verifies staged v2 through JoeDesk's backup/verify implementation, checks
   same-filesystem siblings, rejects links, uses no-follow descriptors to chown the staged directory and
   every file to 1000:1000, sets 0700/0600, and renames the current directory
   to a unique retained sibling before moving the stage to `/var/lib/joe-board`.
   It refuses overwrite and restores the retained directory if the second
   rename fails. A private retained-sibling receipt records recovery paths.
   Keep the writers stopped on any failure; inspect the receipt and retained
   siblings privately. The normal compose lock protects just this swap, then
   releases before the switch. Never wrap `just switch` in that lock.
   The lock is acquired internally; no operator `--lock-held` bypass exists.
   Any existing board container must be exited, including paused/restarting
   containers in the refusal check; absent containers are also safe to swap.
6. Through the normal reviewed fast-forward Git path and `just switch`, select
   the approved release on csb0 and the matching hsb0 pins, then start the
   approved producer/executor. No compose override, --override-input or hot
   patch. The activation script's `chown -R 1000:1000 /var/lib/joe-board` acts
   only on the directory currently at the fixed path and preserves modes; it
   does not prepare a staged sibling or replace the swap's required chown.
   The same chown is required when no NixOS activation occurs. Retained sibling
   directories and backup bytes remain available. Resume timers only after
   compatible pins and normal reconciliation are verified on both hosts.
7. Require a fresh accepted producer observation, then run the exact source's
   `node SOURCE/scripts/smoke-release.mjs https://cs0.barta.cm/joe/ inspr-calver-3 CANONICAL_VERSION`
   and `python3 tests/T76-joe-slash-routing.py --live --joedesk-source SOURCE`.
   Both must pass; a 302 means auth_required, a 404 is failure. Keep the exact
   source/version, image IDs and value-free evidence together privately. The
   canonical smoke must report all six reads, UI/assets and spoof probes as
   sso-rejected, exact-path health, expected schema/version and fresh feeds.
   Results may remain explicitly not wired; Amy still owns results sign-off.
   Complete the signed-in actor replacement/restoration check above and
   Tick/owner signed-in UI verification before claiming the cutover complete.

Version 2 has its own way back per release; there is no way back to version 1 (OPS-410, OPS-411).

### Production host gate (README item 4)

`just test-joedesk SOURCE` includes T102, which runs the actual legacy P1
function and replacement P3 host module from the release-set Git pins. The
canonical production `cs0.barta.cm` must pass; foreign host/suffix lookalikes
must fail, and both app entrypoints must call that gate. No application
source is copied into nixcfg and no allowlist is guessed from the hostname.
This client privacy stub does not replace SSO or private-port enforcement.
README item 4 adds no route exemption beyond the existing token inbox and
item 1's exact GET/HEAD health.

### Separate Results ingress (OPS-354 item 5) — live since 2026-10-21

OPS-354 item 5 deliberately exceeds README P6b item 4. It went live with the OPS-354
cut-over on 2026-10-21 (a token-less POST answers 401) and is the JOED-39 Results producer's
target. The live board a60f4c56 (sequence 28; like 040d6756, 6eacd6c7 and d36b5295 before it)
includes JOED-27's merged ingress implementation (b323c0a).
The proposed exact **POST** `/joe/inbox/results` router uses identity stripping and
app-level Bearer checking, without SSO. It does not use PathPrefix. T76 tests
the exact route, priority and strip-only chain, while `/joe/inbox/results/`
and `/joe/inbox/resultsx` still require SSO, including anonymous/spoofed live
GET/HEAD/POST probes. GET/HEAD and every other non-POST method on the exact
path also require SSO. Source publication does not establish producer/results
sign-off, OPS rehearsal or permission to activate this infrastructure proposal.
