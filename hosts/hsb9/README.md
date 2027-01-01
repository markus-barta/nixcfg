# hsb9 - Parents-in-law Home Automation Server

**Mac mini "Late 2009"** (Macmini3,1, Intel Core 2 Duo P7550) running NixOS for light home automation at parents-in-law.

---

## Quick Reference

| Item                 | Value                                                                                                                      |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| **Hostname**         | `hsb9`                                                                                                                     |
| **Model**            | Mac mini "Late 2009" (Macmini3,1)                                                                                          |
| **CPU**              | Intel Core 2 Duo P7550 @ 2.26 GHz (2 cores)                                                                                |
| **RAM**              | 4 GB DDR3                                                                                                                  |
| **Storage**          | Crucial CT250MX200SSD1 — 250 GB SATA SSD (ext4)                                                                            |
| **Static IP**        | `192.168.1.200` (live at parents-in-law since 2026-05-31)                                                                  |
| **Prior IP (jhw22)** | `192.168.1.203` (Markus' home migration-prep — retired)                                                                    |
| **MAC**              | _(not committed — `ip link show enp0s10` on host)_                                                                         |
| **NIC**              | NVIDIA MCP79 onboard (`enp0s10`, `forcedeth` driver)                                                                       |
| **SSH**              | `ssh mba@192.168.1.200` on-site, or by tailnet IP (`tailscale status`) — MagicDNS is off, `*.ts.barta.cm` does not resolve |
| **HostDash**         | `http://hsb9.lan/` or `http://192.168.1.200/`                                                                              |
| **Location**         | parents-in-law (live since 2026-05-31; was jhw22 migration-prep)                                                           |
| **PPM**              | NIX-138                                                                                                                    |

---

## Scope

Lighter than hsb8, with no DNS/DHCP for the host network:

- MQTT broker (mosquitto)
- Zigbee2MQTT (SONOFF Zigbee 3.0 USB dongle migrated from existing Pi 3 setup)
- Home Assistant (Docker)
- HostDash (`hsb9-home` nginx container on port 80)
- Fernsehaufnahmen (`hsb9-media`, reached through the same nginx)
- HomeKit bridge
- A handful of light automations

## hausnetz

HNET-842. `hausnetz.service` keeps this site's network map and energy data in
`/var/lib/private/hausnetz`, with mDNS and SSDP on `enp0s10`. Drop invoices on the
energy page. Open `http://hsb9.lan:8378/` or `http://192.168.1.200:8378/` on LAN,
and `http://100.64.0.12:8378/` on the tailnet. nginx proxies to port 8377.

**Update by command.** In the workstation checkout with current `main` and tags, set
`commit` to the reviewed tag's commit and `nixpkgs` to nixcfg's pinned Nixpkgs store path.
Run `nix build --print-out-paths --no-write-lock-file --override-input nixpkgs "path:$nixpkgs"`
with `"git+file://$PWD?ref=refs/tags/vVERSION&rev=$commit#packages.x86_64-linux.default"` on a Linux builder.

1. Copy the resulting store path with `nix copy --no-check-sigs --to ssh-ng://mba@100.64.0.12 "$program"`.
2. Make `git bundle create hausnetz.bundle refs/heads/main --tags` and copy it to
   `/home/mba/hausnetz-version/hausnetz.bundle` on hsb9. Create the directory first.
3. On hsb9, run `sudo hausnetz-version put vVERSION`, then `sudo hausnetz-version check`.

**Update through the pin.** Follow the [hsb8 pin procedure](../hsb8/docs/RUNBOOK.md#hausnetz-ops-506)
for the shared `hausnetz-hsb8` input. Seed the source with `nix copy --no-check-sigs`
to `ssh-ng://mba@100.64.0.12` before switching hsb9. The pin covers both hosts.

**Way back.** After a command update, run `sudo hausnetz-version back`. It uses
the current data and keeps the pre-update copy under `/var/lib/hausnetz-version/data/`.
For a pin update, switch back to the previous NixOS generation.

---

## NIX-138 — Install-day notes

- Kernel pinned to **6.18** (matches msbp's stable Mac mini 2009 config).
  Default 6.12.63 had a forcedeth regression on this hardware.
- **DHCP is OFF, static IP is required**: `dhcpcd`'s broadcast-before-link-up
  wedges forcedeth's TX queue on this NIC. Static configuration sidesteps
  it. See NIX-138 comment thread for root cause.
- `b43` (WiFi) blacklisted — no firmware, we're wired-only.
- `forcedeth debug_tx_timeout=1` enabled for future diagnostic insurance.

---

## Location switch

Edit `configuration.nix`:

```nix
location = "parents-in-law"; # was "jhw22"
```

Then deploy. Gateway at parents-in-law is confirmed `192.168.1.1` (Fritz!Box);
DNS via Cloudflare (`1.1.1.1` / `1.0.0.1`). Live at `192.168.1.200` since
2026-05-31 (NIX-138).

## Emergency login `sos` (OPS-1090)

User `sos` gets in with a password and becomes root with `sudo`. It needs no SSH key, no fish, no Home
Manager and no `/home`. Enabled with the hsb9 rollout step (OPS-1090).
The password is in 1Password, item **`sos hsb9`**, and on this host only. SSH accepts it from the
tailnet and this house's LAN, never from the internet.

No such item, or `sos` refused: `mba` with its old password, 1Password **`hsb9 - system login`**, on the console only.

**Getting in, in this order**

1. Key login as usual: `ssh mba@100.64.0.12`.
2. Password login, then `sudo -s` (not `sudo -i`, root's login shell is fish):

   ```bash
   ssh -o PreferredAuthentications=password sos@100.64.0.12   # tailnet
   ssh -o PreferredAuthentications=password sos@192.168.1.200   # in the house
   ```

   No Tailscale on your device, but a key: add `-J mba@89.58.63.96:2222`. The password stays on your device.

3. Screen and keyboard on the machine. Type `sos`, the password, then `sudo sh`.
4. `sos` refused: the same with `mba` and its old password (1Password `hsb9 - system login`), here on the console.
5. No prompt, both refused or `sudo` broken: restart and choose an older generation in the boot menu.
   Generations from before `sos` know only `mba`.
6. Does not boot: NixOS ISO on a USB stick.

**Upkeep**

| What                       | How                                                                                                                                                                                                                                                                                          |
| -------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Test now                   | `sudo systemctl start emergency-login-test` (no output means it works; reasons: `journalctl -u emergency-login-test`)                                                                                                                                                                        |
| Scheduled test             | every day 09:00, `emergency-login-daily`. csb0 sends a Telegram message if a run failed or is missing, but only from the day the login is on there as well, as the last host. Until then read it once a day: `nc 100.64.0.12 9108`, the first number is the last success (`date -d @NUMBER`) |
| Save the copy in 1Password | `scripts/emergency-login-1password.sh hsb9=mba@100.64.0.12` in the private `ops` repo. The host counts as done only after it printed `identical`                                                                                                                                             |
| New password               | `sudo emergency-login new-password`, then save the copy again. Also after a clean reinstall                                                                                                                                                                                                  |
| Rollback                   | an older generation removes `sos`; the next switch brings it back with the same password                                                                                                                                                                                                     |

Read `/var/emergency-login` only through these commands; never print it.

## HostDash status and caching (OPS-746)

`hostdash-status.service` atomically writes `/var/lib/hostdash-status/status.json`
every minute for host `hsb9`. It enumerates containers, reports
`compose-hsb9-update.timer`, Docker and SSH, and probes Home Assistant and the
media app over loopback. No MQTT extras are configured. `hsb9-home` mounts the
status directory read-only outside its immutable app root and serves it at
`/status/status.json` with `Cache-Control: no-store`.

HostDash files, including `config.js`, also use `no-store`, with ETag and
If-Modified-Since validation disabled: Nix store mtimes can be 1970 and
equal-sized changed files can otherwise receive a stale 304. These rules stay
inside `location /`; the sibling video and thumbnail locations keep their
existing private cache and `nosniff` headers. Only `hsb9-home` is force-recreated
after reconciliation; media app changes instead update a compose content-hash
label. Introducing that label also recreates media once on the first reconcile.

## Nightly Restic backup (OPS-1057)

At 03:00, `restic-cron-hetzner` reads `/etc`, `/var/lib`, `/home` and `/root`
through read-only mounts under `/backup`. Restore Home Assistant and Mosquitto
from `/backup/mounts`. The wrapper skips duplicate directories under
`/backup/home` when they resolve to the same device and inode. DynamicUser
state lives under `/backup/var/lib/private`. Docker volumes are included.
`docker/restic-cron/hetzner/run_backup.sh` filters other Docker storage,
containerd, core dumps, caches, logs and Hausnetz login files.

Stop Home Assistant before restoring `/backup/mounts/homeassistant`
to `./mounts/homeassistant`. Restore the whole directory, including
`secrets.yaml`, `.storage` (auth, integration entries, application credentials
and HomeKit state), `tesla_fleet.key` and `backups/`. Restore any corresponding
state under `/backup/var/lib` from the same snapshot. Protect the restored
files as credentials.

Restore `/backup/mounts/mosquitto/config/mosquitto_passwd`
with the live Mosquitto configuration to preserve client passwords. The
backup excludes old copies under home directories and `/root`.

Reprovision the excluded deploy key, systemd credential secret and Samba
private directory. Tailscale state is also excluded, so reauthenticate
Tailscale. Restore AdGuard’s `data/leases.json` and regenerate
`AdGuardHome.yaml`. Reclaim Plex if used. Home directories (including
`/home/gb` and `/root`) retain user data and public SSH files. Restore private
SSH keys and CLI credentials separately.

Pharos is the only reporting channel. Exit 3 advances the snapshot timestamp
with a warning. A failed repository check takes priority. The backup script
writes Restic's `error:` and `warning:` lines to container stdout on exit 3
and `Fatal:` and `error:` lines on other failures. Check the container log
for skipped files before restoring. Cleanup and check failures wait for
their next scheduled run.

After pulling or reverting a change to `run_backup.sh`, `run_check.sh`,
`run_cleanup.sh`, `start_cron.sh` or `ssh_known_hosts`, run `just switch`
outside active Restic jobs. Git can replace a file while the container
still sees the old inode. The changed `ops.restic-binds-sha256` label
makes Compose recreate `restic-cron-hetzner` automatically. Supervisor
settings are baked into the image. For `supervisor_restic.ini` changes,
rebuild the image and recreate the container.

## Fernsehaufnahmen (OPS-729, OPS-739)

Open `http://hsb9.lan/fernsehen/` on the home network (or use the host's
tailnet address with the same path). The interface is a calm media library in
the HostDash look: poster cards with thumbnails, search, sorting, a
“Weiterschauen” row, a cinematic player that resumes where playback stopped,
title/description editing, uploads with progress, and a recoverable
Papierkorb with “Rückgängig”. It uses no external assets, fonts or services;
icons are inline SVG. Compatible browser playback requires a suitable codec,
normally H.264 video and AAC audio; renaming a file does not convert it.
The HostDash tile is managed in its own repository.

**Language.** German and English share one dictionary in `app.js`. The
default is the first entry of the browser's language list whose primary
subtag is `de` or `en` (otherwise English). The DE | EN switch stores the
choice in `localStorage` under `hostdash.lang` — the same origin-wide key
HostDash uses (HOSTD-80), so a choice made on either page applies to both,
including open tabs via the `storage` event. API errors carry a stable
snake_case `code` next to the German `error` message; the UI shows its own
text for known codes and falls back to the server message.

**Resume.** Playback progress stays in the browser only, in `localStorage`
under `hsb9-media.progress` as `{ "<filename>": { "t": seconds, "d":
duration, "at": epoch-ms } }`. It is saved about every 5 seconds and on
pause/end. From 95 % (or at the end) an entry is marked `"watched": true` and
loses `t`. Until a recording's metadata has loaded and the resume seek is
applied, closing the player keeps the saved position (a slow or failed load
never resets it); only an explicit “Von vorne” does. Corrupt or foreign data
reads as empty. Nothing is sent to hsb9.

The Python app has no published port. `hsb9-home` retains port 80 and the
complete HostDash document root, including `/config.js`, `/manifest.json` and
`/status/status.json`. nginx proxies `/fernsehen/` and directly serves only
flat `.mp4`, `.m4v` and `.mov` files under `/fernsehen/video/`, including HTTP
Range requests for seeking, and flat `.jpg` thumbnails under
`/fernsehen/thumb/` (GET/HEAD only, no symlinks, `nosniff`, a one-day private
cache; the app appends `?v=<mtime>` so a replaced thumbnail is fetched again).
Metadata, hidden files, trash and symlinks are not served. Uploads stream to disk with request buffering disabled; neither Python
nor nginx buffers a whole recording. The app accepts raw PUT bodies with
Content-Length, as sent by the browser, rather than chunked transfer encoding.
The browser checks space before sending and shows space available for uploads
as “Noch frei”. During uploads it requests a screen wake lock where supported;
leave the page open and the device awake if the browser cannot grant it.
If the app is offline, nginx serves a small German retry page itself.

Uploads leave a reserve of `max(20 GiB, 10% of the data filesystem's total
capacity)`. The app checks unprivileged free space before creating a temporary
file and before each 1 MiB chunk; insufficient space or ENOSPC returns HTTP 507
and removes the temporary file. Each refusal logs one line without a filename.
Thumbnail writes honour the same reserve: a PUT needs room for the whole JPEG
(a replacement briefly holds a temporary copy next to the old one) and is
otherwise refused with 507 before any file is created.
`GET /fernsehen/api/videos` returns `videos`, `free_bytes` (filesystem free
space) and `reserve_bytes`; the UI displays their non-negative difference.
An administrator can override the reserve with the app environment variable
`MEDIA_RESERVE_BYTES`, a non-negative integer byte count. Compose uses the
default. Invalid overrides refuse startup. Check actual free space before
deployment; trash remains on the same filesystem and does not free space.

**Access boundary:** this deliberately has no login. The existing compose
binding is `80:80` on all host interfaces, and the existing NixOS firewall
allows TCP 80 without an interface restriction. This change adds no port or
firewall rule. LAN/tailnet-only reachability therefore depends on the upstream
router and tailnet policy; the host firewall itself does not enforce it.
No router forwarding or live firewall state was checked as part of this build.

### Files and metadata

Data lives at `/srv/media/fernsehaufnahmen`, with `.trash` and `.thumbs`
beneath it. The app always uses the container mount `/data` as its data root.
tmpfiles creates all three directories as `0750`, UID `10429`, GID `101`; the
app refuses to start if any of them is a symlink and creates a missing
`.thumbs` itself. The app runs as
`10429:101`; GID 101 also lets nginx's worker read recordings through its
read-only data mount. Uploaded videos and metadata are `0640`. No setuid or
setgid bits are used. Code and nginx configuration come from read-only `/etc`
mounts, with generation changes forcing container recreation at switch.
The recordings are **not** a restic source; originals remain elsewhere.

`metadata.json` is one UTF-8 JSON object keyed by the exact video filename,
including its extension. Example with neutral data:

```json
{
  "Beispielaufnahme 1.mp4": {
    "title": "Beispielaufnahme 1",
    "description": "Eine kurze Beispielbeschreibung.",
    "channel": "Beispielsender",
    "recorded": "2026-01-02",
    "duration_min": 45,
    "added": "2026-01-03T12:00:00Z"
  }
}
```

Each entry may omit fields: title defaults to the filename stem with underscores
replaced by spaces, description/channel/recorded to empty strings,
duration_min to null, and added to the file's modification time in UTC.
`title` is text up to 200 characters, `description` up to 4000, and `channel`
up to 120. `recorded` is `YYYY-MM-DD` or `""`; `duration_min` is null or a
finite number from 0 to 100000. `added`, when supplied, is an ISO timestamp
with a timezone, preferably UTC as above. Unknown fields and invalid metadata
are rejected without replacing the existing file.

The single app process locks complete read/modify/write operations and writes
metadata using a same-directory temporary file, file fsync, atomic rename and
directory fsync. Stop `hsb9-media` before administratively seeding or replacing
metadata, then start it again; an external editor does not share its lock.
Metadata entries survive trashing, restoration and administrative file purges.
Do not add private recording information to this public repository.

### Thumbnails

Each recording may have a sidecar JPEG at `.thumbs/<video filename>.jpg`, for
example `.thumbs/Beispielaufnahme 1.mp4.jpg` (the full video name plus
`.jpg`). The listing adds `thumb_url` only when that path is a regular file;
symlinks and directories are ignored. Without one, the UI draws a designed
fallback poster (a warm gradient chosen from the title, a TV glyph and the
title). Trashing and restoring keep the thumbnail.

After a browser upload the page reads the chosen **local** file through a
`blob:` URL (the CSP allows `blob:` for media only), seeks to
`min(10 % of the duration, 120 s)`, draws a 960×540 centre crop and sends it
as JPEG (quality 0.82) with `PUT /fernsehen/api/videos/<name>/thumb` and the
usual same-origin headers. The server accepts it only for an active (not
trashed) recording, at most 1 MiB, starting with `FF D8 FF` and ending with
`FF D9`; it writes a `.thumb-*` temporary in `.thumbs`, fsyncs, renames it into
place as `0640` and fsyncs the directory. Stale `.thumb-*` regular files are
removed at startup. If capture fails (unsupported codec, very large file), the
fallback poster stays; nothing else is affected. An upload whose final name
still has a leftover thumbnail removes that thumbnail first.

To seed thumbnails for existing recordings over SSH, prepare 960×540 JPEGs on
the operator machine (for example with
`ffmpeg -ss 120 -i in.mp4 -frames:v 1 -vf "scale=960:540:force_original_aspect_ratio=increase,crop=960:540" -q:v 4 out.jpg`),
then install each one under its exact name (commands run on the host):

```sh
sudo install -o 10429 -g 101 -m 0640 -T -- /tmp/Beispielaufnahme-1.jpg \
  /srv/media/fernsehaufnahmen/.thumbs/.staging-admin-1.jpg
sudo mv -f -T -- /srv/media/fernsehaufnahmen/.thumbs/.staging-admin-1.jpg \
  "/srv/media/fernsehaufnahmen/.thumbs/Beispielaufnahme-1.mp4.jpg"
```

The app need not be stopped: thumbnails are not part of `metadata.json`, and
`mv` replaces the file atomically. Hidden `.staging-*` names are never served.

### Add, restore and purge over SSH

Browser uploads accept `.mp4`, `.m4v` and `.mov`. Storage names are normalised
to Unicode NFC, repeated dots collapse, leading dots and surrounding spaces
are stripped, and stems are cut to fit 180 UTF-8 bytes. An empty stem becomes
a UUID. Slashes, backslashes and control characters are still rejected. The
original stem becomes the initial title (up to 200 characters). Other API
paths keep strict filename validation. Duplicate names, including NFC/NFD
equivalents, receive a unique filename and never replace an active or trashed
recording or a retained metadata name.
Interrupted transfers remove their own temporary file. On startup the app
removes stale regular `.upload-*` and `.metadata-*` files in the data root,
without following symlinks. These prefixes belong exclusively to the app;
administrative staging must use `.staging-*`. Compose uses an init process
for shutdown and child reaping. Only one app process may write this directory.

To add a prepared video over SSH, first upload it to the operator's staging
directory, then install it into the library (commands run on the host):

```sh
sudo install -o 10429 -g 101 -m 0640 -T -- /tmp/Beispielaufnahme-1.mp4 \
  /srv/media/fernsehaufnahmen/.staging-admin-1
sudo mv -n -- /srv/media/fernsehaufnahmen/.staging-admin-1 \
  /srv/media/fernsehaufnahmen/Beispielaufnahme-1.mp4
```

Choose a new destination name and check that it is absent from both the active
directory, `.trash` and metadata before installing. Choose a fresh hidden
staging name too: `install` can overwrite that staging destination. `mv -n`
publishes only the completed copy and refuses to overwrite an existing video.
A file without metadata appears immediately with its default title.
Seed optional channel/date/duration metadata while the app is stopped.

“Löschen” moves a recording to `.trash/<filename>`, retaining its metadata.
In Papierkorb, “Wiederherstellen” moves it back; a name conflict refuses the
operation. An administrator can also restore using `sudo mv -n --` from
`.trash/<filename>` to the active directory after checking the destination.
The UI has no permanent delete. Permanent purging is an explicit administrator
task over SSH: stop the app, inspect the selected trash file, then use the
operator's approved trash tool on that exact path **and** on its thumbnail
`.thumbs/<filename>.jpg`, if present. Removing its metadata entry is optional
and must preserve the rest of `metadata.json`; restart afterwards. (A thumbnail
left behind is harmless: a later upload with the same final name removes it.)

### Local validation and container smoke test

Use Python 3.13 or newer and Node.js for the app/UI tests. T127 uses a local
nginx binary or obtains it with `nix-shell -p nginx`, then runs a real
`nginx -t` against `docker/home.conf` with an isolated temporary wrapper.

```sh
(cd hosts/hsb9/docker/media && python3 -B -m unittest -v)
./tests/T127-hsb9-media.sh
nix shell nixpkgs#yq-go -c ./tests/compose_stack_gate.py hsb9
```

For a local Colima/Docker smoke test, run from the repository root. The data
volume is disposable synthetic test data; the production directory is not used.
The runtime below uses the same UID/GID, immutable root, dropped capabilities,
no-new-privileges, tmpfs and resource limits as compose:

```sh
docker volume create ops729-media-smoke
docker run --rm -v ops729-media-smoke:/data python:3.13-alpine3.23 \
  sh -c 'mkdir -p /data/.trash /data/.thumbs && chown 10429:101 /data /data/.trash /data/.thumbs && chmod 0750 /data /data/.trash /data/.thumbs'
docker run -d --init --name ops729-media-smoke --restart unless-stopped \
  --user 10429:101 --read-only --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777 \
  --pids-limit 64 --memory 256m --cpus 1.0 \
  --label com.centurylinklabs.watchtower.enable=true \
  --label com.centurylinklabs.watchtower.scope=weekly \
  -p 127.0.0.1:18080:8080 \
  -v "$PWD/hosts/hsb9/docker/media:/app:ro" \
  -v ops729-media-smoke:/data:rw \
  python:3.13-alpine3.23 python3 -B /app/app.py
curl -f http://127.0.0.1:18080/fernsehen/healthz
```

Use `http://127.0.0.1:18080/fernsehen/` to test upload, edit, trash and restore.
Direct app access cannot play videos or show thumbnails: both are
intentionally served by nginx. For the complete path, put an `nginx:alpine` container on the same test
network as the app, give the app the network alias `hsb9-media`, mount
`docker/home.conf` at `/etc/nginx/conf.d/default.conf:ro`, the same test volume
at `/data:ro`, and a HostDash output at `/usr/share/nginx/html:ro`. Publish only
that nginx on `127.0.0.1:18081:80`. Confirm the start page and its assets, upload
a neutral compatible video, play and seek in Safari/macOS and iPad, then test
edit → trash → restore. Check `curl -I -H 'Range: bytes=0-31'` against its video
URL returns 206 and Content-Range. Requests for `metadata.json`, `.trash/` and
non-video files under `/fernsehen/video/` must fail, as must `.thumbs/`,
hidden names and non-`.jpg` paths under `/fernsehen/thumb/`. The coordinator owns browser
QA, remote NixOS builds, review gates and the later `just switch` deployment.
