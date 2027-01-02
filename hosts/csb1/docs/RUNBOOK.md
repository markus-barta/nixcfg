# Runbook: csb1 (Monitoring & Documentation Server)

> OPS-846: the agenix files and their rules (`secrets.nix`, `secrets-pq.nix`) live in the private repo `markus-barta/nixcfg-secrets`, at its root. Run `agenix` commands from that checkout (`just edit-secret NAME.age` does), commit and push there, then `just secrets-pin` in nixcfg.

**Host**: csb1 (cs1.barta.cm / 152.53.64.166)  
**Role**: Monitoring, Metrics & Documentation Platform  
**Criticality**: MEDIUM - Monitoring dashboards, document management  
**Provider**: Netcup VPS 1000 G11 (Vienna)

---

## Quick Connect

```bash
# Via alias
qc1

# Direct SSH
ssh mba@cs1.barta.cm -p 2222

# With IP
ssh mba@152.53.64.166 -p 2222
```

---

## Quick Reference Card

```
╔════════════════════════════════════════════════════════════╗
║ 🌀 csb1 - Monitoring & Docs Emergency Reference            ║
╠════════════════════════════════════════════════════════════╣
║ SSH:       ssh mba@cs1.barta.cm -p 2222                    ║
║ IP:        152.53.64.166                                   ║
║ Netcup:    Customer # in 1Password (2FA)                   ║
║ VNC:       servercontrolpanel.de/SCP                       ║
╠════════════════════════════════════════════════════════════╣
║ 🌐 SERVICES                                                ║
║ • PAIMOS Aeon: https://aeon.barta.cm                       ║
║ • Paperless:   https://paperless.barta.cm                  ║
║ • Docmost:     https://docmost.barta.cm                    ║
║ • Excalidraw:  https://draw.barta.cm                       ║
╠════════════════════════════════════════════════════════════╣
║ 🚨 IF DOWN                                                 ║
║ 1. SSH check: ssh mba@cs1.barta.cm -p 2222                 ║
║ 2. VNC console via Netcup SCP (if SSH fails)               ║
║ 3. Restore from backup (< 2h)                              ║
╚════════════════════════════════════════════════════════════╝
```

---

## Health Checks

### Quick Status

```bash
# One-liner: container count, disk usage, load
ssh mba@cs1.barta.cm -p 2222 "docker ps | wc -l && df -h / | tail -1 && uptime"
# Expected: 16 containers, <50% disk, load <1.0

# Check container health
ssh mba@cs1.barta.cm -p 2222 "docker ps --filter 'status=exited'"
# Should be empty (all running)

# Check services responding
curl -I https://paperless.barta.cm  # Paperless (expect 200)
curl -I https://docmost.barta.cm  # Docmost (expect 200)
curl -I https://draw.barta.cm  # Excalidraw (expect 200)
```

---

## HostDash SSO (OPS-366)

Restrict SSO to the operator domain: `hostdash-auth` uses
`--email-domain=barta.com` for HostDash. In oauth2-proxy v7.15.3 this matches the
email claim's exact domain (case-insensitive). The OIDC default rejects
`email_verified=false`; an absent claim is accepted. Keep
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

## Common Tasks

### Update & Switch Configuration

```bash
ssh mba@cs1.barta.cm -p 2222
cd ~/nixcfg  # or ~/Code/nixcfg
git pull
just switch
```

### Rollback to Previous Generation

```bash
ssh mba@cs1.barta.cm -p 2222
sudo nixos-rebuild switch --rollback
```

---

## 🏗️ Uzumaki & Hokage Pattern

`csb1` is an **External Hokage Consumer**. It consumes the base server configuration from the global `hokage` module but applies local customizations via the `uzumaki` namespace.

- **Status**: Enabled (`uzumaki.enable = true`)
- **Role**: `server`
- **Indicator**: The `nixbit` command should be available and working.

---

## NixFleet Dashboard (DECOMMISSIONED)

NixFleet has been decommissioned (DSC26-53). Successor: **FleetCom** (DSC26-52).

The container is stopped and absent from the running stack (verified 2026-08-02).
Final teardown (residual files, `~/secrets/nixfleet.env` was removed with
NIX-118) is tracked in **OPS-61** — the compose spec
(`hosts/csb1/docker/compose-spec.nix`) is the sole source of truth; there is no
`~/docker/docker-compose.yml` anymore (OPS-127).

---

## Docker Services

### Public OAuth pages (NIX-422 / OPS-196)

`barta-public` serves `https://barta.cm/` and `/privacy/`, with `www.barta.cm`
as an alias. Source: `hosts/csb1/web/barta-public/`; the compose bind is an
immutable Nix store directory, so a content change changes the rendered spec
and recreates the service. Nginx is digest-pinned and read-only; Traefik owns
HTTPS. No account, analytics, mail access or application credentials exist in
this container. DNS is an additive personal-zone operation; preserve all mail
records and never change the separate `barta.com` forwarding setup.

Validate both public URLs before saving Google OAuth branding or publishing.
For rollback, select the previous NixOS generation and reconcile only the
`barta-public` service; never stop the entire compose stack. Production OAuth
state and consent evidence live in OPS-196 and its onboarding runbook.

### bytepoets.com memorial (OPS-337)

`bytepoets-memorial` serves `https://bytepoets.com/` (`www` is an alias): the
BYTEPOETS logo with "2011–2026" below it. Every path serves the page, so old deep links
land on it. Source: `hosts/csb1/web/bytepoets/` plus `hosts/csb1/web/bytepoets-nginx.conf`.
It uses the same digest-pinned, read-only nginx as `barta-public`, and Traefik owns HTTPS
(`default` resolver, Cloudflare DNS-01). OpenTofu manages DNS in the private repo
`markus-barta/barta-iac` (`cloudflare/<zone>/`).
The pre-change zone backup and restore steps are in OPS runbook
`domain-bytepoets-com`. Rollback: earlier generations do not know this service and
csb1 keeps orphan containers, so first stop and remove it explicitly
(`docker stop csb1-bytepoets-memorial-1 && docker rm csb1-bytepoets-memorial-1`), then
switch to the previous generation. Never stop the whole compose stack. DNS is
restored separately from the runbook backup.

### Stichfest (STICH-2)

`https://stichfest.barta.cm`: the app `stichfest` (code in the private repository markus-barta/stichfest) behind
its own oauth2-proxy `stichfest-auth`. The app has no Traefik route; from outside only that proxy reaches it.
Open without sign-in: `GET /health` and `GET /d/<at least 22 characters>/...` (links for the embroidery shop).

- **New version:** a push to `main` there builds the image with the tag `live`; `stichfest-update.timer` looks every
  two minutes and recreates only this container. At once: `sudo systemctl start stichfest-update`.
  The build first starts the image read-only and without root, and sets `live` only when `/health` answers.
- **Go back:** revert the commit in the app's repository; the next image follows the same way.
- **Another person:** a grant with the role `stichfest:user` in the Zitadel project Stichfest, and the address as one
  more line in `/var/lib/csb1-docker/stichfest-auth/emails` (root:65532 0640, edited in place). No restart, no switch.
  Never write an address into this public repository.
- **Take access away:** remove the line; the proxy checks it on every request. Then remove the grant.
- **Test past the sign-in:** `ssh -L 8786:127.0.0.1:8786` to csb1, then `http://127.0.0.1:8786` with the header
  `X-Forwarded-Email: test@stichfest.invalid`. That entry listens on csb1's loopback only.
- **Test the drawing step with the server's key:** `stichfest-probe NAME --upload < picture` runs only
  `python -m app.probe /data/probe/NAME` in the container. It never shows the key.
- **Data:** `/var/lib/csb1-docker/stichfest` (uid 10060), in the nightly restic backup.
- **Recovery:** the address list `stichfest-auth/emails` must exist before the proxy starts; after creating it again, run
  `sudo systemd-tmpfiles --create --prefix=/var/lib/csb1-docker/stichfest-auth` (sets root:65532 0640, as does every boot).
- **Secrets:** `csb1-stichfest-env` (OPENROUTER_API_KEY, the same key as funkeykid on hsb1: rotate both together) and
  `csb1-stichfest-auth-env` (client id, client secret, cookie secret).
- **DNS** is not behind the Cloudflare proxy: an answer may take five minutes, Cloudflare ends one after about 100 s.

Rollback to a generation without Stichfest: earlier generations do not know the two containers and csb1 keeps orphan
containers, so the app and its public route would stay up. Stop both timers, let a running update end, remove exactly
these two containers, then switch. Never stop the whole compose stack. Keep the data directories `/var/lib/csb1-docker/stichfest` and
`/var/lib/csb1-docker/stichfest-auth`.

```bash
grep -c stichfest /nix/var/nix/profiles/system-<N>-link/etc/compose/csb1/docker-compose.yml   # must print 0, else <N> has it too
sudo systemctl stop stichfest-update.timer compose-csb1-update.timer
systemctl list-units --all 'compose-csb1*.service' stichfest-update.service   # wait until none is "activating" (a start or a retry)
sudo flock -w 300 /run/lock/compose-csb1.lock docker rm -f csb1-stichfest-auth-1 stichfest
# now switch to <N>; then:
docker ps -a --filter name=stichfest                 # empty
sudo systemctl start compose-csb1-update.timer
```

### Workshop (NIX-615)

`https://sd.barta.cm`: a small tool for one person, the container `workshop` behind its own oauth2-proxy `workshop-auth`.
Its database here is the original; there is no other copy than the backups.

Two ways in, and no published port:

- **The person:** Zitadel project Workshop with the role `workshop:user`, then the list of subject ids on the host, then the
  app's own list `SD_OWNERS`. All three hold the same one subject id, never an address. The proxy sets the headers
  `X-Workshop-Key` and `X-Workshop-User` and drops them from outside; without that key the app answers 401.
- **Two programs,** each with a bearer key of its own: `GET /api/game/set`, `GET /api/game/level`, `GET /api/game/bestiary`, `POST /api/game/nights` (at most 8 KiB),
  `POST /api/game/here` (at most 512 bytes; where the player is, once a second while the game runs, SPELD-758) and
  `GET /api/game/signs`, `GET /api/game/signs/missing`, `GET /api/game/sign/<id>.png` (also `.colour.png`), and
  `POST /api/helpers/status`, `POST /api/helpers/version`, `GET /api/helpers/asks`, `POST /api/helpers/asks/<id>`,
  `GET /api/helpers/wishes` and `GET /api/helpers/here` (each at most 16 KiB), and
  `GET` and `POST /api/helpers/surprises/<level>` (at most 64 KiB, because a helper always sends the whole sheet; SPELD-830), and
  for the release page `POST /api/helpers/release`, `POST /api/helpers/live`, `GET /api/helpers/answers`, `POST /api/helpers/answers/<id>` and
  `GET /api/helpers/answers/picture/<id>` (at most 64 KiB; SPELD-845), and for the level editor `GET` and `POST` on `/api/helpers/pictures`
  and `/api/helpers/show`, up to three parts deep (at most 4 MiB; SPELD-857).
  With asks and wishes (SPELD-629) a helper on the workstation fetches a question for ideas and brings the answer. For each caller, requests a minute on average (burst): the game 120 (60), `/api/game/here` 120 (30) and the signs 240 (60) apart from it, the helpers 60 (30), the release page and the pictures 120 (60) together; and at most 8 in flight. Traefik also drops the two headers there. Like
  every service behind Traefik, the app can be reached from the other containers of that network; the same keys apply.

- **New version:** only this container changes, no switch. The spec names the local image `workshop:live`, and the command
  `workshop-version` is the only thing that moves this name. Build the image elsewhere for linux/amd64 with
  `--label org.opencontainers.image.version=<number>` and `--label org.opencontainers.image.revision=<commit>`, save it with
  `docker save … | gzip`, copy the archive to csb1, then:

  ```bash
  sudo workshop-version put workshop-<number>.tar.gz <sha256>    # a few seconds of pause
  sudo workshop-version back                                     # the version before; the data stays as it is
  sudo workshop-version back --with-data                         # the version before and the data from right before the change
  sudo workshop-version list
  ```

  `put` refuses another checksum, a number that isn't newer, an image with other settings (user, command, environment, port,
  labels), and the time of the nightly jobs. It stops the program, copies the data to `before-version-<time>/`, starts the new
  version, and waits a minute at most. If it isn't healthy, a table has fewer rows than before, or the tables themselves are
  different, the version from before comes back by itself with that copy; what the new one did to the data stays in
  `failed-version-<time>/` (or `damaged-version-<time>/`, which `workshop-restore` won't take). It counts rows, it doesn't read
  drawings: a version that spoils a drawing without losing a row goes online, and the copy from before is the way back.
  Exit code 0: it runs. 2: nothing changed. 3: the version from before runs again. 4 or any other: look now.
  A version that changes the tables on purpose: add `--new-tables`, by hand only. If the version before can't read the new
  tables, go back with `sudo workshop-version back --with-data`: program and data from right before that version; what was drawn
  since then is set aside in `before-version-<time>/`.
  Everything is written to `/var/lib/csb1-docker/workshop-versions/log`; the running version and the two before it stay there,
  and in restic.
  Without an image `workshop:live`, `docker compose up` fails for the whole stack. On a new host, before the switch:
  `docker load -i workshop-versions/<number>.tar && docker tag workshop:new workshop:live`.

- **Data:** a state is always a whole folder: `workshop.sqlite`, `drafts.sqlite` once there are drafts, and `drafts.sqlite.from` if a starting place was chosen (uid 10061).
  Under `/var/lib/csb1-docker/workshop/`, `data/` is the live one. `workshop-backup.timer` writes a complete, checked copy to
  `backup/workshop-<time>/` at 01:05 (up to three more tries, normally done long before restic), restic takes everything at
  01:30; the copies stay about 14 days. By hand: `sudo systemctl start workshop-backup`.
  `pictures/` (in the container `/pictures`) holds pictures that come in through the pages, one file each (SPELD-861). Restic
  takes the folder along; the copies above, a new version, a way back and a restore leave it alone.
- **Restore:** `sudo workshop-restore /var/lib/csb1-docker/workshop/backup/workshop-<time>`, one of the folders
  `before-restore-<time>`, `before-version-<time>` or `failed-version-<time>`, or such a folder out of restic under the same name. It never takes the live folder: its last changes can be in the `-wal` files. The command checks a copy
  of the given folder, stops the app, puts the live folder aside as `before-restore-<time>/` and makes the checked copy the live
  one; the given folder stays as it is. Until it stops the app, a failure leaves the live data untouched. If a later step fails
  before the copy is in place, the state from before goes back, and the command says whether the app is healthy. If the app
  doesn't get healthy with the copy, go back with `sudo workshop-restore /var/lib/csb1-docker/workshop/before-restore-<time>`. If
  the state from before was damaged, the command says so and keeps it as `damaged-<time>/`, which it never takes back; take an
  older copy out of `backup/` instead.
  If the host goes down in the middle of a restore, the app can start empty and say "Not filled yet."; the state from before is
  then the newest `before-restore-<time>/`, take that back.
- **First data, or data from another machine:** a pair written there with `node server.mjs export-online`. Put it into a folder
  named `workshop-<time>` as `workshop.sqlite` and, if there is one, `drafts.sqlite` (other files are refused), then
  `workshop-restore` it. Afterwards `docker exec workshop node server.mjs check-data /data/workshop.sqlite` must print the same
  line as on the other machine. Until the first populated state is restored, the app only says "Not filled yet." and answers
  the two programs with 503.
- **The diary (SPELD-583):** `https://sd.barta.cm/diary/`, finished pages for the same one person (`SD_DIARY_OWNER` in the
  secret; for everybody else the address doesn't exist). The files are in `/var/lib/workshop-diary/live` (root:10061, read-only
  in the container). They come from the workstation, which keeps every state of them, so they are in no backup. Its program
  `diary-put.sh FOLDER` copies a state to `next`, compares it with its own list `files.json`, and then `next` and `live` trade
  places in one step, without a switch or a restart. Afterwards `next` holds the state before, so a page that must be gone from
  the server for good needs the same command twice. It can be repeated at any time; the way back is the same command with an
  older folder.
  `live` must be a plain folder. If it is missing, `sudo systemctl restart workshop-folders` makes
  an empty one; if something else has that name, move it aside first: the
  service fails and doesn't touch it, but Docker may start the program all the same, with whatever lies there. The app is healthy
  with an empty one too, and every page of the diary is then a 404: put the diary there again (on a new host as well). After a
  repair look at `systemctl status workshop-folders`, `docker ps --filter name=workshop`, and at `/diary/` signed in.
- **Take access away at once:** empty `/var/lib/csb1-docker/workshop-auth/subjects`; the proxy checks it on every request.
- **Recovery:** that list must exist before the proxy starts (root:65532 0640, one subject id per line); after creating it
  again, run `sudo systemctl restart workshop-folders`. Load the image first, see above.
  `workshop-restore` needs the container: on a new host switch first, let it start empty, then restore.
- **Secrets:** `csb1-workshop-env` (the three keys, the subject id, `SD_PROJECT_URL`) and `csb1-workshop-auth-env`. Both hold the same pages
  key: rotate them together. Each program keeps its key in a file on its own machine.
  `csb1-workshop-vault-key` (32 random bytes as Base64, made on csb1) encrypts the OpenRouter key that is put in through the page
  Settings; the program reads it from `/run/secrets/workshop-vault-key`. With a new vault key the switch makes the container anew
  (label `ops.workshop-vault-key-sha256`), and the stored key can't be read any more: put it in again on the page.

Rollback to a generation without the workshop: as for Stichfest above, csb1 keeps orphan containers.

```bash
grep -c 'image.*workshop:' /nix/var/nix/profiles/system-<N>-link/etc/compose/csb1/docker-compose.yml   # must print 0
sudo systemctl stop workshop-backup.timer compose-csb1-update.timer
systemctl list-units --all 'compose-csb1*.service'        # wait until none is "activating"
# one line: without a fresh copy nothing is removed
sudo systemctl start workshop-backup && sudo flock -w 300 /run/lock/compose-csb1.lock docker rm -f csb1-workshop-auth-1 workshop
# only if that worked:
# now switch to <N>, keep /var/lib/csb1-docker/workshop and workshop-auth; then:
docker ps -a --filter name=workshop                       # empty
sudo systemctl start compose-csb1-update.timer
```

### Private pages under barta.cm (OPS-1152)

`barta-pages` serves single private pages as `https://barta.cm/<word>-<name>`. The files live only on the
host, in `/var/lib/csb1-docker/barta-pages` (owned by mba). Never write a page's name into a repo or log:

```text
<word>-<name>.html             # the page, served without .html
<word>-<name>/<file>           # its other files (js, css, images, fonts, bin); link them with the full path
<word>-<name>/f/<random>.bin   # large files; browsers keep them for a week, so new content needs a new name
<word>-<name>/k/<32 hex>.bin   # key file, its name is derived from the page's PIN
.staging/                      # uploads; names that start with a dot are never served
```

The content must be encrypted in the files; every file can be downloaded by anyone who has its address.
Search engines are kept out (`X-Robots-Tag`), there is no directory listing, and `Cache-Control: no-cache`
shows a new version at once. Every other path on `barta.cm` still goes to `barta-public`.

**PIN guessing** is limited under `k/`: 10 tries at once and then 1 per minute for each visitor (IPv6 per
/64), and 30 at once and then 30 per minute over all visitors; more gets a 429. Key files are never cached
and never logged. The counters live in memory: `docker restart csb1-barta-pages-1` clears them. Someone who
keeps guessing from several addresses can use up the limit for all visitors; that locks people out for a
while but reveals nothing.

Deploy or replace: copy to `.staging/`, check the sha256 on the host, `chmod 644`, then `mv -T` to the
final name, the page itself last. Remove: move the files to the trash. Neither needs a restart or a switch.
Rollback of the service: stop and remove `csb1-barta-pages-1` explicitly, then switch to the previous
generation.

### jhw22-wp.hausv.org WEG heat-pump page (OPS-340)

`jhw22-wp` serves `https://jhw22-wp.hausv.org/`: one static page (index.html plus local illustrations in `img/`) about a heat-pump plan
for Markus's WEG. It is public by decision (Markus, 2026-10-15): the in-page PIN only
keeps casual visitors out (it compares a SHA-256 hash in the browser), so the page must
never contain data that can be traced to a person, unit or address. Search engines are kept
out (`noindex` meta, `X-Robots-Tag` header, `robots.txt` Disallow). Same pinned read-only nginx
as `bytepoets-memorial`; its config is `hosts/csb1/web/jhw22-wp-nginx.conf`.

**Content lives on the host, not in this repo (OPS-343, 2026-10-16).** Markus iterates fast on the
page, so a new version is a copy, not a PR or switch. Layout, owned by mba:

```text
/var/lib/csb1-docker/jhw22-wp/
  releases/<id>/index.html, img/   # one directory per version
  current -> releases/<id>         # relative symlink; nginx root is /srv/jhw22-wp/current
```

Deploy: copy the new version to `releases/<id>.partial`, check its sha256 on the host, rename it
to `releases/<id>`, then swap the link atomically
(`ln -sfn releases/<id> current.new && mv -T current.new current`). nginx follows the link per
request, so no restart is needed. Rollback is the same swap back to an older release.
Before every copy deploy OPS runs an automated privacy diff against the live page (new names,
emails, phones, addresses, coordinates, external loads); a hit stops the deploy.
`hosts/csb1/web/jhw22-wp/` in this repo is a frozen copy of v2.6.3 (the seed for the
content directory) and is no longer served.
OpenTofu manages DNS in the private repo `markus-barta/barta-iac` (`cloudflare/<zone>/`).
Rollback works as for the memorial: stop and remove `csb1-jhw22-wp-1` explicitly, then
switch to the previous generation; remove the record with OpenTofu.

### Legacy HAUSV pause page (HAUSV-918 / OPS-675)

`csb1-hausv-pause-1` serves `hausv-legacy.barta.cm` and `jhw22.hausv.org`.
Its approved page is `hosts/csb1/docker/hausv-pause/index.html`: 1312 bytes,
SHA-256 `93c666253bcbc2cf74c04551317054e1928b24e65191b250d7bc9e75331fa184`.
Both that file and `nginx.conf` are read-only mounts from the Nix closure;
there is no mutable content directory or copy deployment. nginx uses uid/gid
101, no capabilities, read-only rootfs, bounded tmpfs, one worker and 32 MiB RAM.

Every GET path (including old deep links and asset URLs) returns the approved
HTML with status **200**, `Content-Type: text/html; charset=utf-8`,
`X-Robots-Tag: noindex` and `Cache-Control: no-store, no-transform`.
nginx hides its version (`server_tokens off`); POSTs to retired forms or API
paths also return the same page with status 200 (`error_page 405 =200 /index.html`).
The 200 is deliberate:
visitors receive the pause notice at their existing URL. Exact `/healthz`
instead returns `hausv-pause ok\n` as plain text with status 200. Docker checks
that marker internally; `hausv-alerts --placeholder` checks both public hosts
after the old container stops.

Both TLS and HTTP routers have explicit priority **1**. Traefik's default is
the rule length (29 for the legacy host, 23 for the tenant host), so the old
application wins while running. Stopping only `hausv-org` in private project
`hausv-jhw22` activates the fallback. The existing file-provider HTTP redirect
also has priority 1 and matches both hosts; either fallback HTTP router upgrades
to HTTPS. The TLS router retains `hausv-hsts@file`. No route for the new
Hausvogt at `hausv.org`, its database, or `hausv-next` changes.

Operator order (not an authorization to deploy):

1. Merge the reviewed PR and record the prior checkout revision, system path
   and active container IDs/images. Evaluate/build remotely, review the closure
   and Compose dry run, then switch csb1 **outside the 01:30 backup run**.
   The `ops.restic-binds-sha256` label covers `run_backup.sh` and the other
   file binds. A changed hash recreates `restic-cron-hetzner` at switch.
   A checkout fast-forward alone leaves the running container on its old inode.
   Confirm the dry run predicts that recreation and the running container ID
   changes at switch; do not interrupt an active backup. Complete the app stop
   and final checkpoint before the next 01:30 run now including its directory.
2. Verify the healthy placeholder while `hausv-org` still serves both legacy
   hosts. Before stopping it, use the container-loopback Traefik API below;
   review the filtered router names/rules against the private project's router
   label names, including aliases. Require **no hausv-org router for `hausv.org`
   or `www.hausv.org`** and default effective priority (rule length) for every
   legacy app router. An unmapped router or failed check blocks the stop.
   The new Hausvogt must retain independent routers. Do not dump labels, raw API
   responses, environment variables, or use `docker inspect`.
3. Require `/var/lib/hausv-alerts/rollback-allowed` absent. Take and validate a
   PostgreSQL dump plus app-data safety snapshot, then stop only `hausv-org`
   with `-t 30` under `/run/lock/compose-hausv.lock`. Repeat the dump and data
   snapshot while stopped for an exact final recovery point. Keep all volumes
   and `/var/lib/csb1-docker/hausv-org-backup-snapshot`. Check both HTTPS hosts,
   deep links, POSTs, headers, page hash and health markers. Verify the next
   successful Restic snapshot contains both directories and the checkpoint.

Run on csb1 before the stop; only selected router names/rules are emitted.
Default priorities and forbidden new-host matches are checked in memory.

```bash
python3 - <<'PY'
import json, re, subprocess

result = subprocess.run([
    "docker", "exec", "csb1-traefik-1", "busybox", "wget", "-q", "-O", "-",
    "http://127.0.0.1:8099/api/http/routers",
], capture_output=True, text=True)
if result.returncode:
    raise SystemExit("Traefik router query failed; output suppressed")
routers = [r for r in json.loads(result.stdout) if r.get("provider") == "docker"]
related = [r for r in routers if re.search(
    r"hausv|jhw22", r.get("name", "") + " " + r.get("service", "") + " " + r.get("rule", "")
)]
print(json.dumps([{k: r[k] for k in ("name", "rule")} for r in related], indent=2))
legacy = [r for r in related if not r["name"].startswith("hausv-pause") and (
    "hausv-org" in r["name"] + " " + r.get("service", "")
    or any(h in r["rule"] for h in ("hausv-legacy.barta.cm", "jhw22.hausv.org"))
)]
if not legacy:
    raise SystemExit("Legacy app routers could not be identified: stop")
for router in legacy:
    rule = router["rule"]
    if re.search(r'[`"](?:www\.)?hausv\.org[`"]', rule):
        raise SystemExit("Legacy app routes a new Hausvogt host: stop")
    if router.get("priority") != len(rule.encode("utf-8")):
        raise SystemExit("Legacy app router does not use default effective priority: stop")
PY
```

For live acceptance, fetch without following HTTPS redirects and require normal
TLS verification. For each host, test GET `/`, `/login`, `/old/deep/link`,
`/assets/retired.js?check=1`, `/robots.txt` and `/healthz/`, plus POST `/login`
and `/api/retired` with a harmless body. Every body must be 1312 bytes with the
approved SHA-256 above and status 200; check these headers on every response:

```bash
tr -d '\r' <"$hausv_qa_dir/headers" | grep -Eiq '^Content-Type: text/html; charset=utf-8$'
tr -d '\r' <"$hausv_qa_dir/headers" | grep -Eiq '^X-Robots-Tag: noindex$'
tr -d '\r' <"$hausv_qa_dir/headers" | grep -Eiq '^Cache-Control: no-store, no-transform$'
if tr -d '\r' <"$hausv_qa_dir/headers" | grep -Eiq '^Server:.*nginx/[0-9]'; then exit 1; fi
```

Exact GET `/healthz` still requires 200 and `hausv-pause ok\n`; HTTP deep links
must upgrade to the same HTTPS host/path. If a proxy transforms the page despite
`no-transform`, resolve that through its owner and repeat the byte check.

`hausv-backup-snapshot.service` and its 01:20 timer are retired. The PostgreSQL
dump timer remains. For an intentional routing rollback, **before** starting
only `hausv-org` under its private-project lock, create the explicit marker:

```bash
sudo install -m 0600 /dev/null /var/lib/hausv-alerts/rollback-allowed
sudo flock -w 300 /run/lock/compose-hausv.lock \
  docker compose --project-directory /home/mba/Code/hausv-jhw22 \
    -p hausv-jhw22 -f /home/mba/Code/hausv-jhw22/compose.yml start hausv-org
```

Its higher-priority routers regain both legacy hosts; verify their old health
contract. The marker authorizes monitor standby only; it does not reset the
persisted handoff flag or repair backup coverage. Before another backup while
the app writes, make a reviewed **source revert** restoring the Restic exclusion
and required snapshot workflow, refresh the checkout and **switch** outside an
active backup. The changed bind hash recreates Restic again to bind the reverted
bytes. A Nix-generation rollback alone leaves the relative checkout mount
unchanged, and a source revert without switch leaves the running bind unchanged.
Do not restore/delete data or broadly rewind unrelated releases for routing
rollback. To resume retirement, stop the app again, validate the frozen checkpoint
and archive the marker so return detection is armed again:

```bash
sudo mv /var/lib/hausv-alerts/rollback-allowed \
  "/var/lib/hausv-alerts/rollback-allowed.cleared-$(date -u +%Y%m%dT%H%M%SZ)"
```

Pharos 2's nixcfg file `docker/pharos/host-probes.json` contains only host
TCP/ICMP reachability; there is no csb1 legacy-app probe or manifest left to
retarget. Stale dashboard cards belong to the pinned HostDash source, tracked
with a proposed diff in **HOSTD-78**.

### GitHub Actions Runner

`csb1-hausv` retired from configuration **2026-11-25 (OPS-678)**; it served the
archived `inspr-at/hausv-org` repository. After the approved csb1 switch, confirm
`github-runner-csb1-hausv.service` has `LoadState=not-found` and
`ActiveState=inactive` before trashing `/var/lib/github-runner/csb1-hausv`.
The retained GitHub runner registration will show offline after the switch.
Keep the shared operator account, sudo access, Compose lock and scheduled
backups. The separate HAUSV pull credential was revoked (OPS-911).

**Rollback:** revert the runner retirement PR and apply an approved csb1
switch. The restored module uses `replace = true` and re-registers with the
same name. Preserve the GitHub registration.

### All Containers (15 running)

| Container                   | Purpose                                                       |
| --------------------------- | ------------------------------------------------------------- |
| csb1-barta-public-1         | Public mailbridge homepage and privacy                        |
| csb1-bytepoets-memorial-1   | bytepoets.com memorial page (OPS-337)                         |
| csb1-jhw22-wp-1             | jhw22-wp.hausv.org WEG heat-pump page (OPS-340)               |
| csb1-hausv-pause-1          | Legacy HAUSV retirement page, priority-1 fallback (HAUSV-918) |
| csb1-docmost-1              | Documentation wiki                                            |
| csb1-docmost-db-1           | PostgreSQL for Docmost                                        |
| csb1-docmost-redis-1        | Redis cache                                                   |
| csb1-paperless-1            | Document management                                           |
| csb1-paperless-db-1         | PostgreSQL for Paperless                                      |
| csb1-paperless-redis-1      | Redis                                                         |
| csb1-paperless-tika-1       | Document parsing                                              |
| csb1-paperless-gotenberg-1  | PDF conversion                                                |
| csb1-traefik-1              | Reverse proxy                                                 |
| csb1-hostdash-1             | HostDash service dashboard                                    |
| csb1-docker-proxy-traefik-1 | Traefik proxy                                                 |
| csb1-restic-cron-hetzner-1  | Backup                                                        |
| csb1-smtp-1                 | Mail relay                                                    |
| csb1-excalidraw-1           | Whiteboard (draw.barta.cm)                                    |
| aeon                        | PAIMOS Aeon (aeon.barta.cm; pm.barta.cm redirects here)       |
| aeon-db                     | PostgreSQL 18 with pgvector for Aeon                          |
| minio                       | S3, attachments of the retired ppm                            |
| paimos-www                  | Idle caddy; Traefik off, pending separate retirement          |
| inspr-www                   | inspr.at family edge + paimos.com (caddy)                     |
| inspr-auth                  | OIDC session backend (inspr.at/{enter,login,welcome,logout})  |
| zitadel                     | 🔴 Identity provider (auth.inspr.at)                          |
| zitadel-postgres            | 🔴 IdP database (volume inspr-at_zitadel_postgres_data)       |

`inspr-www` also serves `paimos.com` and `www.paimos.com` (Cloudflare-proxied). The `paimos` TLS router retains `cloudflarewarp@file` and `paimos-www-redirect@docker` for the permanent www-to-apex redirect, and uses the shared `inspr-sites` service. Both hosts join `inspr-sites-http` for permanent HTTP-to-HTTPS upgrades. `paimos-www` remains idle with `traefik.enable=false` and no HTTP router, middleware, or service labels, pending retirement in a separate ticket (INSPR-572).

`inspr-www` mounts `/home/mba/docker/inspr-at/media:/srv/media:ro`; tmpfiles creates the host directory as `0755 mba:users`. The inspr-site-owned Caddyfile serves `media.inspr.at` from `/srv/media` once inspr-site's INSPR-572 release deploys; until then Caddy answers 404. This hostname is DNS-only; its Traefik router omits `cloudflarewarp` and limits in-flight requests to 16 per source IP using an explicit `ipStrategy` with depth 0: the connection address, which Docker port forwarding preserves. Viewers behind a shared NAT/CGNAT share one bucket (about 8 concurrent viewers). Excess requests receive an immediate 429, with no `Retry-After` and no queueing.

`auth.inspr.at` (zitadel) is DNS-only as well, so its router omits `cloudflarewarp` (OPS-395). The plugin takes the client address from `CF-Connecting-IP` when the connection comes from Cloudflare or from `172.16.0.0/12`, that is from any container here. Traefik itself drops `X-Forwarded-*` sent by clients and sets the connection address, the only one ZITADEL reads. After a change to this router: `curl -fsS -D - https://auth.inspr.at/.well-known/openid-configuration` must show `strict-transport-security` and the issuer `https://auth.inspr.at`, `python3 tests/T104-oauth2-proxy-email-domain.py --live` must pass, and one real sign-in must work.

OPS is the writer: the operator uses rsync as `mba`; film files are write-once per version (`films/<ep>/v<n>/...`). Only `films/manifest.json` is replaced in place; rsync's temp file plus rename inside `media/` is fine. `deploy.sh` never touches `media/`. Write inside `media/` and never replace or rename the directory itself, because the bind mount keeps the old inode.

Media is deliberately included in the nightly restic backup: the immutable files are deduplicated. There is no media exclude (INSPR-572).

INSPR-576: tmpfiles creates `/home/mba/docker/inspr-at/admin` as `0755 mba:users`; `inspr-www` mounts it read-only at `/srv/admin`. VID's `vid-admin-upload` SSH key runs only nixpkgs `rrsync -no-del` within that directory: no deletion, shell, PTY, forwarding or user rc (`restrict`). Upload inside `admin/` without replacing or renaming the directory, so the bind mount keeps the same inode. Serving `paimos.com/admin` is gated on inspr-site #82's Caddyfile deployment and must remain behind the `inspr-auth` sign-in; this host change only prepares the write path and mount.

INSPR-576 phase 2: inspr-site #82 adds the separate `paimos.com/admin` sign-in scope, using ZITADEL client `paimos-admin` managed in inspr-services `services/zitadel/paimos-admin.tf`. `inspr-auth` loads its five `ADMIN_*` settings from a second root-only env file, `/run/agenix/csb1-inspr-auth-admin-env`; partial settings prevent startup and an empty subject allowlist denies everyone. Ciphertext changes trigger Compose reconciliation on switch, while the Traefik edge renderer continues to read only `/run/agenix/csb1-inspr-auth-env`. Rollback: restore the previous `0.3.0` image and exact digest recorded in `compose-spec.nix`, and remove the second `env_file` entry.

### Quick Commands

```bash
# View all containers
docker ps -a

# Restart a container
docker restart csb1-paperless-1

# View logs
docker logs --tail 100 <container>
```

🔴 There is NO `~/docker/docker-compose.yml` anymore (OPS-127) and there is
never a reason to `down` the whole csb1 project — that would stop every
service including Traefik and the IdP. Reconcile a single service:

```bash
sudo /nix/store/f5qch8f2b3hch9ar5nvvadxxgnssxz6c-docker-compose-5.3.1/bin/docker-compose \
  -p csb1 -f /etc/compose/csb1/docker-compose.yml \
  --project-directory /home/mba/Code/nixcfg/hosts/csb1/docker \
  up -d --no-deps <service>
```

(While OPS-136 staging has `reconcile = false`, this scoped command is also
the ONLY sanctioned substitute for the absent reconcile unit — restart
policies survive crashes, but a REMOVED container is not recreated until
PR-2 restores reconciliation.)

**OPS-338:** During compose reconciliation, Traefik is recreated when its
`static.yml` or checkout `dynamic.yml` hash changes, or when either renderer's
input hash changes: the inspr-auth ciphertext and edge renderer script; the
generated routing fragment's store path, legacy routing fragment's store path,
and shared-flow renderer script. Dynamic files are **not hot-reloaded** by this
layout: git and the renderers replace single files with new inodes, and the bind
mounts keep the old files until recreation. Labels come from the evaluated
source, while relative mounts read the host checkout, so the checkout must be
at the switched revision. Unrelated service changes no longer force Traefik's
recreation; image and service definition changes follow normal Compose
reconciliation. Rotating `traefik-variables` reruns reconciliation on the same
switch via its ciphertext restart trigger; Compose hashes the resolved env_file
contents and recreates Traefik with the new credentials. Credentials are not
included in these labels. Both ACME files remain writable and unhashed. This
rollout adds labels and therefore recreates Traefik once.

To force a manual recreate, serialize with the reconcile and updater:

```bash
sudo flock -w 300 /run/lock/compose-csb1.lock \
  /nix/store/f5qch8f2b3hch9ar5nvvadxxgnssxz6c-docker-compose-5.3.1/bin/docker-compose \
  -p csb1 -f /etc/compose/csb1/docker-compose.yml \
  --project-directory /home/mba/Code/nixcfg/hosts/csb1/docker \
  up -d --no-deps --force-recreate traefik
```

### OPS-136 — who owns the 5 (zitadel, zitadel-postgres, inspr-auth, inspr-www, paimos-www)

Identify the current phase by the compose project label:

```bash
for c in zitadel zitadel-postgres inspr-auth inspr-www paimos-www; do
  printf '%s\t%s\n' "$c" "$(docker inspect "$c" --format '{{index .Config.Labels "com.docker.compose.project"}}' 2>/dev/null || echo ABSENT)"
done
```

| Observed state (per service) | Meaning                      | Recovery command                                                                                                      |
| ---------------------------- | ---------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| `inspr-at` / `paimos`        | legacy phase (pre-cutover)   | `ops136/rollback.sh` semantics: legacy compose files + pinned overrides                                               |
| `csb1`                       | adopted phase (post-cutover) | scoped `up -d --no-deps <svc>` against the rendered file (above)                                                      |
| `ABSENT`                     | removed, not recreated       | start under the CURRENT owner phase only — never both                                                                 |
| mixed across the 5           | interrupted transition       | 🔴 postgres first; run `ops136/rollback.sh` OR finish the cutover — never leave two postgres candidates able to start |

🔴 Invariant: at most ONE container may ever reference volume
`inspr-at_zitadel_postgres_data` (`docker ps -a --filter volume=inspr-at_zitadel_postgres_data`).

### NIX-384 — private GHCR images (inspr-auth)

`inspr-auth` is pinned from the **private** package
`ghcr.io/inspr-at/inspr-site/inspr-auth` (INSPR-253). The root-run
`compose-csb1` and `compose-csb1-update` units log in to ghcr.io in their
`ExecStartPre` with `composeStack.registryLogins` (token: agenix
`csb1-inspr-site-ghcr-pull`, classic PAT `read:packages`, 1Password
`ghcr.pull.inspr-at/inspr-site`). The login lives in
`/run/compose-csb1[-update]-docker-auth` (tmpfs, 0700) and is removed after
the unit's work; `/root/.docker` stays untouched. `mba`'s own docker login is
irrelevant to the units. Diagnose a pull denial with
`journalctl -u compose-csb1 | grep -iE 'login|denied|unauthorized'`; a revoked
or expired token shows up as the reconcile failing, never as a silent skip.
All OPS-136 commands run as root under the campaign flock
(`/run/lock/compose-csb1.lock`); the scripts in
`hosts/csb1/docker/ops136/` take it themselves. Campaign evidence + journal:
`/root/ops136-backups/`. Disaster recovery from image archives:
`ops136/dr-image-id.override.yml` (read its STEP 0 first).

### New Pharos version (OPS-1184)

`scripts/pharos-put.sh` brings a signed release to all hosts, without a switch
(`docs/INFRASTRUCTURE.md`, Pharos Release Coordination). On csb1 the dashboard and
its reporter change together, and `pharos_data` is copied before. If the new
version is not healthy or no report arrives, version and data from before come
back by themselves (code 3); with code 4 somebody must look. `sudo container-version back pharosd` goes back later and keeps
the data; with `--with-data` the copy from before comes back too. The record is
`/var/lib/container-versions/csb1.json`; if `container-versions-check` fails, look
there and into `csb1.log` beside it.

### New PAIMOS version (OPS-1184)

DEVOPS brings a release live with the release's own script, without a switch of
csb1. Between its second dump and its checks the script runs `sudo container-version
set aeon TAG@sha256:DIGEST --lock-held`: that writes the version down and starts this
one container. `put` and `back` refuse for `aeon`; the way back is the script of the
release. `sudo container-version list` shows what counts. From the first `set` on
the image line in `hosts/csb1/docker/compose-spec.nix` is only the base for a host
without a record, and a switch changes nothing about the
version that runs, in either direction. A release with new
settings, or a new `aeon-db` image, still needs a switch before.

### Pharos 2 cutover (PHAROS-345)

Pharos 2 is read-only: CVEs, updates and reachability. It sends no alerts and
offers no host actions, so `pharosd` no longer gets the watchtower webhook, the
manifests or the access policy. The GitHub dispatch credential was revoked
(OPS-911). A rollback cannot restore workflow dispatch.
`PHAROS_ALLOWED_OPERATORS` is the only way into the page.

The read-only `pharos` CLI uses one operator token. csb1 holds only its SHA-256,
`nixcfg-secrets/csb1-pharos-operator-token-hash.age`, read once at start. The token is
`nixcfg-secrets/agents/host/mbp2607/PHAROS_OPERATOR.age`, which Home Manager places at
`~/.inspr/secrets/agents/PHAROS_OPERATOR.env`. Like every agent secret it is one
`PHAROS_OPERATOR_TOKEN=<token>` line (OPS-612), so sourcing it is safe. Use it as
`$PHAROS_OPERATOR_TOKEN` after `( set -a; source …; set +a; … )`, or point
`PHAROS_OPERATOR_TOKEN_FILE` at it with a CLI that has PHAROS-353 (older CLIs need a raw
token file). To rotate:
`scripts/pharos-operator-token-rotate.sh` in the ops repo makes both `.age` files together
(`generate --apply`, `verify`). Commit both, pin, switch csb1, then recreate `pharosd` with
the first command from `compose-csb1-start` plus `--force-recreate --no-deps pharosd`,
because compose sees no change. Run `prove` (the new token is accepted, the old one and a
wrong one get 401), activate Home Manager on mbp2607, then run `prove` again.

`fleet-drift` pages a silent host and `fleet-backup-watch` a failed or stale backup,
which Pharos 1 used to do. Both timers were off from csb1's switch on 2026-11-01
until the hosts had passed their checks. If they are ever off again, before turning
them on check `sudo jq .pending /var/lib/fleet-drift/state.json` and the same in
`/var/lib/fleet-backup-watch/`: a saved page is sent first, before any check, so if
it isn't `null`, set only that field to `null`.

- **Fleet data:** `/var/lib/pharos-fleet/fleet.json`, owned by `mba`, mode 0644,
  schema 3, source in private ops. Copy it next to the target, then `mv` it over,
  and Pharos reloads it without a restart. A bad file keeps the last good copy on
  the page with the problem shown; with no good copy it reads "Can't check: no
  data file".
- **Beacon token rotation (PHAROS-358, OPS-921):** `/var/lib/pharos-beacon-rotation/`,
  root 0755, mounted read-only into pharosd. Use ops `scripts/pharos-beacon-token-rotate.sh`
  (stage writes `pending.json` with token hashes only; finish empties it). Between
  rotations the file is absent or has an empty `pending` map.
- **Reachability:** `hosts/csb1/docker/pharos/host-probes.json`, read once at
  start, so a change needs a `pharosd` restart. One ICMP check, then a bare TCP
  connect with no auth attempt: an auth attempt from csb1 could get it banned by
  fail2ban on the target.
- **Order:** csb0's beacon first, then csb1, then the other beacons. New beacons
  report to Pharos 1 without trouble. Keep `PHAROS_DEPLOYED_ARTIFACT_*` unset on
  every beacon until csb1 has moved, or Pharos 1 refuses the report with 422 and
  the host goes silent.
- **Right before csb1's switch:** `sudo systemctl stop fleet-drift.timer
fleet-drift.service fleet-backup-watch.timer fleet-backup-watch.service`. The
  change masks the timers, but a poller running at that moment would be restarted
  and could page.
- **Before csb1 moves:** every host in the store needs a hash, or it gets 401
  until rotated (value-free, prints true or false per host):
  `sudo cat /var/lib/docker/volumes/csb1_pharos_data/_data/pharos.json | jq -r '.[] | "\(.hostname // .name // .id)\t\(((.token_hash // "") | length) > 0)"'`
  Then copy `pharos.json` to `/root/pharos-backups/`. Pharos writes it atomically,
  so a plain copy is consistent.
- **Rollback, no longer usable as written (checked 2026-12-22, OPS-523):**
  reverting the cutover commit conflicts in 14 files, beacons with the HostDash
  feed send host-report v8, which Pharos 1 does not know, and Janus and the
  manifest copy it used are gone. Use an earlier Pharos 2 release or a fix. The
  original steps: once a beacon has measured a CalVer3 container, Pharos 1 refuses
  to start on that store, and a Pharos 2 restart on a restored store spoils it
  again. Nothing else may touch the stack until the switch, so tell other sessions
  first:
  1. Revert the cutover commit on main and build csb1 without switching.
  2. `sudo systemctl stop compose-csb1-update.timer compose-csb1-update.service`,
     so the weekly updater can't start the new image.
  3. `docker stop pharosd`, then a plain `sudo cp` of the backup onto the existing
     `pharos.json`. It is 0600 owned by uid 10001; `mv` or `cp -p` would leave a
     file `pharosd` can't read.
  4. Switch csb1, which starts the old image on the restored store.
  5. `sudo systemctl start compose-csb1-update.timer`.

  Unset `PHAROS_DEPLOYED_ARTIFACT_*` on any beacon that has it by then, or Pharos 1
  refuses its reports. Beacons need not move back. Reports since the backup are
  lost until each beacon's next report.

### Optional HostDash service snapshots (NIX-612)

The default `selected ? [ ]` in `lib/hostdash-pharos.nix` keeps all six
hosts off. Missing exporter packages also leave the local feed and Compose
unchanged. Stage only with reviewed, pinned HostDash and compatible Pharos
server and beacon releases. Record the last good system generations, image
digests and fleet store backup before switching. Verify the upgraded server
accepts legacy reports before enabling any sender.

For the canary, change the default in a reviewed PR to `selected ? [ "csb1" ]`.
Run the normal checks, including `tests/T20-pharos-beacon-healthcheck.sh`,
and coordinate the approved csb1 switch. After the next two heartbeats check
`systemctl status hostdash-export.service`, the beacon heartbeat and Fleet.
The file `/var/lib/hostdash-pharos/services.json` must have mode 0644, the
local board's host and source timestamp, and the same grouped service states
as its host reports. Browser-only reachability stays local. Check that the
direct link opens the board and that stale observations become unknown using
a fixture off the production host.

After the canary passes, set `selected ? [ "csb1" "csb0" "hsb0" "hsb1" "hsb8" "hsb9" ]`
in a follow-up PR. Switch the other hosts one at a time through the normal
coordinated process, repeating the canary checks. The home links require
the corresponding LAN. A personal beacon must never be enabled elsewhere.

For rollback, remove affected names from `selected` (or restore `[ ]`) and
activate the reviewed rollback generation. This detaches the read-only mount
and stops new exports without stopping local status generation. Verify legacy
heartbeats and unknown or absent service observations. Roll back sending
beacons before downgrading the receiver. Restore the recorded server image
and compatible store backup if a server rollback is necessary.

### Local Pharos beacon auth; Janus removed (OPS-514, OPS-907)

Pharos uses `PHAROS_BEACON_TOKEN_MODE=local`, requires a bearer token and keeps
local registration off, because registration can overwrite an existing hash. It
checks each beacon against the host's hash in `pharos_data`. Losing that store,
or restoring one with old hashes, breaks beacon authentication. Tokens rotate
through `/var/lib/pharos-beacon-rotation` (PHAROS-358).

OPS-514 stopped Janus on 2026-10-31. OPS-907 removed its declarations from csb1:
Compose services and volumes, units, users, secrets, directory rules and
application routes, plus the Pharos provisioning and retirement executors and the host
removal workflow, which only worked through Janus.

- `vault.barta.cm` has no HTTPS router. Port 80 still redirects it to HTTPS
  through the generic `*.barta.cm` rule, and Traefik then answers 404.
  `flow.inspr.at/janus` is denied at the edge. `janus.inspr.at` is the product site in `inspr-www` and stays.
- Pharos `/internal/*` has no approved caller and is denied for everyone.
- A switch deletes no data. The three stopped `janus-*` containers, the Janus
  volumes and the directories stay until the separate archive and removal steps
  on OPS-907 have run. That ticket records whether they have, and the archive's
  path and checksum. Do not prune them by hand.

The Janus procedures are in git history before the OPS-907 merge (for example at
`cf0e462d3`). Janus itself lives in `inspr-at/janus` and is the reference for the planned rewrite.

### AEON review GitHub App secrets (OPS-269)

The App key and webhook secret are encrypted in `nixcfg-secrets/csb1-aeon-review-app-key.age`
and `nixcfg-secrets/csb1-aeon-review-webhook-secret.age` for Markus and csb1. Agenix decrypts
root-only copies; on every start, `aeon-secrets.service` atomically reinstalls them
as physical files `/var/lib/aeon-secrets/review-app-key.pem` and
`/var/lib/aeon-secrets/review-webhook-secret`, owned by `65532:65532` with mode `0400`,
inside its root-owned `0700` directory. AEON mounts these read-only at
`/run/secrets/aeon-review-app-key.pem` and `/run/secrets/aeon-review-webhook-secret`.
Rotate by re-encrypting the affected `.age` file through the reviewed Git flow and
switching NixOS: ciphertext changes restart the installer and change AEON's
`ops269.review-credentials` label, so Compose recreates AEON after installation
to remount the new files. Unrelated reconciles retain the container. The installer
rejects webhook secrets with fewer than 32 non-whitespace bytes and preserves the
previous credential files. Activate this wiring together with the separately
reviewed release-126 image pin.

### Upgrade PAIMOS (pm.barta.cm) — retired

**NIX-584 / AEON-261:** classic Paimos is no longer in the csb1 compose spec.
`pm.barta.cm` and `flow.inspr.at/paimos` redirect to Aeon `/from-classic`
(browser 302, API 410). Do not recreate the `ppm` container. The named volume
`csb1_ppm_data` stays declared so compose does not delete it. Historical pin /
rollback steps: `docs/PPM-RUNBOOK.md`.

---

## Aeon (aeon.barta.cm): deploy, go back, restore (NIX-595)

State 2026-12-22, release 166. This section must stand alone: the detailed procedures are Paimos Knowledge (project OPS: `aeon-release-run-by-ops`, `aeon-csb1-manual-rollback`), and Paimos is what is down when you need them.

| What             | Where                                                                                                                  |
| ---------------- | ---------------------------------------------------------------------------------------------------------------------- |
| App              | container `aeon`; from release 175 on `sudo container-version list` says which; before, the image line                 |
| Database         | container `aeon-db` (Postgres 18, pgvector), volume `csb1_aeon_db_data`, 9.8 GB, database and role `aeon`              |
| Uploaded files   | `/var/lib/csb1-docker/aeon-files`; not in any database dump                                                            |
| Release dumps    | `/home/mba/aeon-pre-<version>-<time>.dump`, written by the release's script before each new version (0.95 GB)          |
| Nightly dump     | `/var/lib/csb1-docker/aeon-postgres-backup-snapshot/aeon.dump` (root), 00:50, then in the 01:30 Restic backup          |
| Releases on file | `/var/lib/docker-image-gc/keep.d/aeon-live.refs` and `aeon-previous.refs` (see the release baseline under Maintenance) |

There is no `aeon-rollout` unit and no automatic lane. Both were planned (NIX-592, NIX-596) and not built; the release kit below does the work.

### Deploy a release

From release 175 on the way without a switch counts: "New PAIMOS version (OPS-1184)"
above. Once `sudo container-version list` names a version for `aeon`, a new image line
and a switch (steps 2 and 3 here) no longer change what runs. The steps below describe
the kits up to release 174.

1. **Rehearse the migrations** on a lab machine with a fresh dump of this database (see "Restore drill" below).
2. **Pin PR:** change only the `aeon` image line to `ghcr.io/inspr-at/aeon:<version>-cli@sha256:<digest>`. The check `aeon-pin-gate` must say `verified` and name this digest. ⚠️ `not_applicable` means it compared nothing, as it did for every `-cli` tag from release 155 until NIX-614: then compare the digest with the published release by hand.

   **Two package names (AEON-2640):** the image moves from the public `ghcr.io/inspr-at/aeon` to the private `ghcr.io/inspr-at/aeon-server`; a pin and a role file may name either, and the image clean-up knows both. The check cannot read the private package: for a pin to it `aeon-pin-gate` checks only the release tag, says `digest_not_checked` and stays green, so compare the digest with the published release by hand. Every pin change from or to the private name runs the full suite.

3. **Release kit:** `csb1-switch-<seq>.sh` from the OPS tooling (`ops-qa/csb1/`), copied from the previous release's kit. Only labels, run-file names and the two expectations change: `EXPECT_MAX` (newest migration) and `EXPECT_NEW` (exactly the new ones). Another model family reviews it. Start it detached, so a dropped connection cannot interrupt the switch:

   ```bash
   scp -P 2222 csb1-switch-<seq>.sh mba@cs1.barta.cm:/tmp/
   ssh -p 2222 mba@cs1.barta.cm "setsid nohup bash /tmp/csb1-switch-<seq>.sh <pin merge sha> <version> > /tmp/rel<seq>-run.log 2>&1 < /dev/null &"
   ssh -p 2222 mba@cs1.barta.cm "tail -5 /tmp/rel<seq>-run.log; cat /tmp/rel<seq>-run.rc"   # empty .rc: still running
   ```

The kit pulls the checkout and refuses unless it is exactly the pin merge. It dumps the database and reads the dump back in full, builds and pulls, stops the app, checks database memory and open transactions, switches, then checks version, health, migrations and indexes. It writes the role files last.

- **It refuses to start** 00:30-01:30 (backup) and 04:20-05:00 (image clean-up), within 3 h before `compose-csb1-update` (Saturday 05:00), and with less free space than the database plus 5 GiB.
- **Exit codes:** `0` live and checked · `1` stopped before the switch, the old release runs again · `2` switch or start failed · `3` out of memory or monitoring gap, app stopped · `4` live, but a check failed or the role files are incomplete · `5` succeeded, status not written.
- **Release 166 took** 3:50 min for the dump and 54 s without the app.

### Go back

Three rules. No command here deletes a database or a dump. Facts come from the kit's log, from the generation that ran before the switch and from the database, never from the role files: the kit writes those last. One person, one shell: log in, `zellij`, then `bash` (the login shell is fish); after a dropped connection `zellij attach`. Nobody else deploys to csb1 meanwhile.

**Stop if**

- the new release runs and is not really bad: look at `/api/ready`, `/api/version` and the app in a browser. A kit can report `2` over a healthy release when an unrelated unit failed. If `/api/version` names the **old** release, never stop for this reason: a way back was started and is not finished. Go on with step 1;
- `/tmp/rel<seq>-run.rc` is empty (the kit still runs) or says `1` (the old release already runs again: only revert the pin, step 7);
- a line prints `STOP` or an error, or something else than its comment says;
- the shell from step 2 is gone, and the lock with it: start again at step 1.

**1. Facts** (changes nothing)

```bash
S=166                                            # number of the bad release
L=/tmp/rel$S-run.log; C=/etc/compose/csb1/docker-compose.yml; K=/var/lib/docker-image-gc/keep.d
from_log() { sed -n "s/.*$1.*/${2:-\\1}/p" $L | tail -1; }
aeon() { jq -r .services.aeon.image "$1$C"; }
images() { jq -r '.services|to_entries[]|"\(.key) \(.value.image // "built here")"' "$1$C" | sort; }
Q() { docker exec aeon-db psql -X -U postgres -v ON_ERROR_STOP=1 -d "$@"; }
oid() { Q postgres -Atc "select oid from pg_database where datname='$1'"; }
move() { # oid, name, new name: renames only the database that has this oid
  [ -n "$1" ] && [ "$(oid "$2")" = "$1" ] && [ -z "$(oid "$3")" ] || { echo "STOP: $2 is not $1, or $3 exists"; return 1; }
  Q postgres -c "ALTER DATABASE $2 RENAME TO $3" && echo "$1 is now $3" | tee -a /var/tmp/aeon-back.txt; }
fresh() { Q postgres -c 'CREATE DATABASE aeon OWNER aeon' && X=$(oid aeon) && echo "new: $X"; }
restore() { # only into the database that fresh() made; ANALYZE is not optional, a dump has no statistics
  [ -n "$X" ] && [ "$X" != "$O" ] && [ "$(oid aeon)" = "$X" ] || { echo "STOP: aeon is not the new database"; return 1; }
  docker exec -i -e PGOPTIONS='-c max_parallel_maintenance_workers=0' aeon-db \
    pg_restore -U postgres -d aeon --exit-on-error "$@" <"$f" && Q aeon -c ANALYZE &&
    echo "restored: $X" | tee -a /var/tmp/aeon-back.txt || echo "STOP: the restore failed"; }
schema() { local s; s=$(Q aeon -Atc "select count(*)||' '||max(version) from schema_migrations")
  [ -n "$s" ] && [ -n "$BASE" ] || { echo "STOP: no schema version"; return 2; }
  [ "$s" = "$BASE" ] || { echo "DIFFERENT: $s, before the switch $BASE"; return 1; }; echo "same as before the switch: $s"; }
start() { sudo docker compose -p csb1 -f "$1$C" --project-directory /home/mba/Code/nixcfg/hosts/csb1/docker \
  up -d --no-deps --no-build --pull never --timeout 60 aeon; }

cat /tmp/rel$S-run.rc; grep -E 'guards ok|dump ok|migration baseline|CRITICAL|WARN|EXIT' $L
G=$(readlink -f /nix/var/nix/profiles/system-*-link | sort -u | grep -F "/$(from_log 'rollback gen \([^ ]*\)')")
N=$(readlink -f /nix/var/nix/profiles/system)    # G: ran before the switch, N: now
OLD=$(aeon "$G"); NEW=$(aeon "$N"); V=$(from_log 'image \([0-9.]*\); db')
RUN=$(aeon /run/current-system); ETC=$(aeon "")  # what is active now: the system and /etc
f=$(from_log 'dump ok: \([^ ]*\)'); BASE=$(from_log 'migration baseline.* max \([^,]*\), \([0-9]*\) applied' '\2 \1')
printf '%s\n' "$G" "$OLD" "$N" "$NEW" "$RUN" "$ETC" "$f" "$BASE"
if ! { [ -d "$G" ] && [ -n "$OLD" ] && [ -n "$V" ] && [ -s "$f" ] && [ -n "$BASE" ]; }; then echo STOP
elif [[ $NEW == *":$V"* && $OLD != "$NEW" ]]; then echo "facts ok"
elif [ "$NEW $RUN $ETC" = "$OLD $OLD $OLD" ]; then echo "OLD IS ACTIVE"
elif [ "$NEW" = "$OLD" ]; then echo "HALF BACK"; else echo STOP; fi
docker images -a --digests --format '{{.Digest}}' | grep "${OLD##*@}"                    # one line: the old image is here
sudo head -1 $K/aeon-previous.refs $K/aeon-live.refs                                     # OLD, NEW
tail -1 /var/tmp/aeon-back.txt                                                           # no such file, or: restored
```

- **The last line says `is now r<seq>_aeon` or `is now failed_…`:** the shell got lost in step 4. Do step 2 and the `docker stop` of step 3, so that nothing starts the bad release or dumps half a database. Then stop here and ask; the facts to collect are at the end of step 4.
- **Role files:** after exit `2`, `3` or `4` they are one release behind, `aeon-live.refs` still names OLD. The log wins. Stop only if OLD is in neither file.
- **`facts ok`:** go on with step 2, also when the old release runs again already (the shell got lost after step 5): until the switch in step 6 a reboot starts the bad release.
- **`OLD IS ACTIVE` or `HALF BACK`:** the bad release never got its generation, or a part of the way back is done. Look how far the app is (changes nothing):

  ```bash
  docker ps --no-trunc --filter name=^aeon$ --format '{{.Image}}'; echo "$OLD"           # equal
  schema                                                                                 # same
  systemctl show compose-csb1 compose-csb1-update -p ExecCondition | grep -c "${OLD##*@}"  # 2: the hold is there
  ```

  If one of the three is different, do steps 2, 3 and 5 now, and 4 if step 3 says so. After that:
  - `OLD IS ACTIVE`: the system profile, the running system and `/etc` all name the old image. Only step 7 is left, not 6.
  - `HALF BACK`: only the system profile names it; the shell got lost in step 6 before the switch was through. Keep the hold, and do not reboot: until the switch the server still boots the bad release. When `systemctl is-active aeon-back` says `inactive`, set `T=$N` and go on in step 6 at "Then switch".

**2. Hold and lock**

```bash
for u in compose-csb1 compose-csb1-update; do sudo mkdir -p /run/systemd/system/$u.service.d
  printf '[Service]\nExecCondition=/run/current-system/sw/bin/grep -qF %s %s\n' "${OLD##*@}" $C |
    sudo tee /run/systemd/system/$u.service.d/aeon-hold.conf; done; sudo systemctl daemon-reload
systemctl show compose-csb1 compose-csb1-update -p ExecCondition | grep -c "${OLD##*@}"  # 2
sudo systemctl stop compose-csb1-update.timer aeon-watch.timer aeon-postgres-backup-snapshot.timer
exec 9</run/lock/compose-csb1.lock; flock -w 600 9 && echo locked
systemctl is-active compose-csb1 compose-csb1-update aeon-postgres-backup-snapshot       # active or failed, inactive, inactive
```

- With the hold, a reconcile that starts now skips itself until the active compose file names the old image.
- First or second line `activating`: that one was already waiting for the lock and does not know the hold. After you it would start the bad release, so end it: `sudo systemctl stop compose-csb1 compose-csb1-update`.
- Third line `activating`: the nightly dump is running. Wait until it is `inactive`.
- ⚠️ The hold lives in `/run`. **A reboot before the switch in step 6 removes it and starts the bad release, which would migrate restored data again.**

**3. Stop the app, ask the database**

```bash
docker stop -t 60 aeon; docker ps -q --filter name=^aeon$                                # only the name: stopped
schema                                                                                   # same: step 5. DIFFERENT: step 4
```

**4. Only if DIFFERENT: restore the dump**

Everything written since the dump is lost, also the last minutes before the switch. **Only the owner decides this.** Never start the old image on the newer schema: in the lab it looked healthy and wrote with old code into the new schema.

```bash
Q postgres -Atc "select pid,usename,application_name from pg_stat_activity where datname='aeon'"   # empty
df -h /var/lib/docker | tail -1                                                          # 20 GB free or more
BAD=r${S}_aeon; O=$(oid aeon); X=
move "$O" aeon "$BAD" && fresh && restore --single-transaction                           # restored
Q aeon -Atc 'select count(*) from pg_index where not indisvalid'                         # 0
schema                                                                                   # same
```

- **`r166_aeon` already exists:** an earlier try. Leave it, set `BAD=r166b_aeon` and repeat the `move` line.
- **The restore failed:** `move "$X" aeon failed_$(date +%H%M%S) && fresh && restore --single-transaction`, then the last two lines.
- **`out of shared memory`:** the restore needs about 8,800 locks, this server holds about 9,400. Do the same without `--single-transaction` (not measured).
- **Forward again instead:** only in the shell that ran this step, and only if step 1 said `facts ok` (otherwise `$N` is already the old release). In every other case stop here and ask. Without a restore only `start "$N"`; after one `move "$X" aeon failed_$(date +%H%M%S) && move "$O" "$BAD" aeon && start "$N"`. Then `exec 9<&-` and only the last block of step 7.
- **The shell got lost in this step: stop here and ask.** The new shell does not know which database is whole. Rename, restore and start nothing, do not reboot. Collect the output of step 1 and this (changes nothing):

  ```bash
  cat /var/tmp/aeon-back.txt; ls -l "$f"; schema
  Q postgres -c 'select oid,datname,pg_size_pretty(pg_database_size(oid)) from pg_database order by 2'
  Q postgres -c 'select datname,usename,application_name,state from pg_stat_activity where datname is not null'
  docker ps -a --no-trunc --filter name=^aeon$ --format '{{.Image}} {{.Status}}'
  systemctl show compose-csb1 compose-csb1-update -p ExecCondition
  ```

**5. Start the old image**, the lock still held

```bash
schema && start "$G"
docker ps --no-trunc --filter name=^aeon$ --format '{{.Image}}'; echo "$OLD"             # equal
curl -sS -m 5 -o /dev/null -w '%{http_code}\n' https://aeon.barta.cm/api/ready           # 200
curl -sS -m 5 https://aeon.barta.cm/api/version | head -c 60; echo                       # the old version
exec 9<&-                                                                                # only now: release the lock
```

Sign in, open the project list, write one item.

**6. Switch the system**

```bash
diff <(images "$G") <(images "$N"); nix store diff-closures "$G" "$N"
```

- **The first list shows only `aeon` and the second nothing you want to keep:** `T=$G`.
- **Anything else:** do not switch to `$G`, it takes the whole host back. One day after release 166 it would have removed the emergency login; from 166 back to 162 it starts Zitadel 4.20 on a database that 4.22 has upgraded. Revert only the pin in nixcfg by PR (as in step 7) and build that:

  ```bash
  cd ~/Code/nixcfg && git pull --ff-only --no-recurse-submodules && sudo nixos-rebuild build --flake .#csb1
  T=$(readlink -f result); diff <(images "$T") <(images "$N"); aeon "$T"; echo "$OLD"    # only aeon; the last two equal
  ```

Then switch:

```bash
sudo nix-env --profile /nix/var/nix/profiles/system --set "$T"
sudo systemd-run --unit=aeon-back --collect "$T/bin/switch-to-configuration" switch
sudo journalctl -fu aeon-back                                                            # Ctrl-C does not stop it
readlink -f /run/current-system; echo "$T"                                               # equal
sudo systemctl start compose-csb1; systemctl is-active compose-csb1                      # active: the reconcile ran, not only the switch
docker ps --no-trunc --filter name=^aeon$ --format '{{.Image}}'; echo "$OLD"             # equal
```

**7. Finish**, on every way back

Role files: live becomes the old release, previous the one before it. The block may run twice, and it also repairs a kit that stopped between the two files. If `aeon-previous.pre-$V` does not exist, the kit had not touched them: skip it.

```bash
sudo flock -w 300 /run/lock/compose-csb1.lock bash -ec "
  test -s $K/aeon-previous.pre-$V
  if grep -qF ':$V' $K/aeon-live.refs && ! grep -qF '$OLD' $K/aeon-live.refs; then
    grep -qF '$OLD' $K/aeon-previous.refs
    cp $K/aeon-previous.refs $K/.aeon-live.tmp; mv $K/.aeon-live.tmp $K/aeon-live.refs
  fi
  grep -qF '$OLD' $K/aeon-live.refs
  cp $K/aeon-previous.pre-$V $K/.aeon-previous.tmp; mv $K/.aeon-previous.tmp $K/aeon-previous.refs"
sudo head -1 $K/aeon-live.refs $K/aeon-previous.refs
```

The pin: revert it in nixcfg by PR, only the `aeon` line, also when the first switch failed early. The kit had already pulled the bad pin into the checkout, so the next deploy by anybody would bring the bad release back; until the merge the hold guards against that, and there is no nightly dump and no `aeon-watch`. After the merge:

```bash
cd ~/Code/nixcfg && git pull --ff-only --no-recurse-submodules
grep -cF "$OLD" hosts/csb1/docker/compose-spec.nix                                       # 1. With 0 the PR is not in: keep the hold, wait
```

Last, end the hold and start the timers. A run that was missed starts at once, the nightly dump too.

```bash
sudo rm /run/systemd/system/compose-csb1{,-update}.service.d/aeon-hold.conf; sudo systemctl daemon-reload
sudo systemctl start compose-csb1-update.timer aeon-watch.timer aeon-postgres-backup-snapshot.timer
```

`r<seq>_aeon` and `failed_*` stay until the owner says otherwise.

### Restore drill

| Date       | What                                                                                                      | Result                                                                                                                                                                                          |
| ---------- | --------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 2026-12-20 | Real dump of this database (`pg_dump -Fc`, 857 MB) into a lab Postgres 18.6 with pgvector                 | Exit code 0, no error line, 500 migrations, then release 166 migrated it in 10 s. Restore 969 s with four parallel jobs. The eight drills before it (releases 159-165, December) took 130-377 s |
| 2026-12-22 | The whole way back with a restore, release 166 to 162, made-up databases of 370 MB and 1.6 GB (AEON-2903) | Same migrations, row counts in all 480 tables, owners, policies and indexes. Restore 25-34 s and 101-375 s, ANALYZE 3 s and 6-11 s, old release ready after 1-4 s. A second upgrade worked      |

Repeat the first drill before every release with migrations, on a lab machine, never on a fleet host. The migrations must run as in production: as `aeon`, which is no superuser and owns the tables. So keep the owners from the dump; with `--no-owner` everything belongs to the superuser and the migration proves nothing. `B` is the directory of the Postgres 18 programs with pgvector. The server has no password, so it opens no port, only a socket in a directory that nobody else can enter:

```bash
umask 077; s=$(mktemp -d); p=(-h "$s" -U postgres)                                      # s: mode 700
ssh -p 2222 mba@cs1.barta.cm 'docker exec --user postgres aeon-db pg_dump -U postgres -d aeon -Fc' >aeon.dump
"$B/initdb" -D lab -U postgres -A trust -E UTF8 >/dev/null
"$B/pg_ctl" -D lab -l lab.log -w -o "-c listen_addresses= -c unix_socket_directories=$s -c max_locks_per_transaction=128" start
"$B/psql" "${p[@]}" -c 'CREATE ROLE aeon LOGIN' -c 'CREATE ROLE cc_maintenance' -c 'CREATE DATABASE aeon OWNER aeon'
"$B/pg_restore" "${p[@]}" -d aeon --exit-on-error -j 4 aeon.dump; echo "rc=$?"          # 0
"$B/psql" "${p[@]}" -d aeon -Atc "select tableowner,count(*) from pg_tables where schemaname='public' group by 1"   # only aeon
```

Then run the migrations of the release with the database address `postgres://aeon@/aeon?host=<s>`. The dump is real data: afterwards stop the server, then delete `aeon.dump`, `lab` and `lab.log`:

```bash
"$B/pg_ctl" -D lab -w -m fast stop                                                        # server stopped
```

The drill does not prove the single transaction of step 4 nor the limits of the csb1 container (64 MB shared memory, number of locks).

The rehearsals so far (`ops-qa/rehearsal/r<seq>-migrate.sh`) used `--no-owner` and then handed everything to a role without superuser rights. That is valid too, only longer.

### Not proven

- Nothing in "Go back" that changes something has run on csb1. Checked there on 2026-12-22, read only: step 1 with the log of release 166 (before `RUN`, `ETC`, the two results about them and the last line were added), the comparison in step 6, the unit names, the owners and roles in the database.
- All of it ran in this order on a small made-up Postgres 18 database with stand-ins for Docker, systemd and Nix, also with a failed restore, a name already taken, and a shell lost before the switch in step 6. Of the rule for a shell lost after step 5 only the database part ran. The hold itself (a drop-in under `/run` for a unit in `/etc`) follows the systemd manual; step 2 shows whether systemd read it.
- Step 4 with this database's real size. Expect clearly more than 10 minutes without the app: the drills above used four parallel jobs, which `--single-transaction` does not allow.
- The restore in the drill with the owners kept: tried on the small database, not yet on a real dump.

---

## Paimos external-stage activation (NIX-381 / PAI-810) — retired

**NIX-584:** this classic Paimos v1 adapter was never activated (`active = false`)
and is unwired. The host switch file was removed. Do not recreate it. The
procedure below is historical.

The Pharos owner adapter (PHAROS-206) and the Janus dependency reporter
(JANUS-441) were wired declaratively and landed **inert**. OPS-907 removed the
Janus reporter module, so every Janus step below is history.

### Why this is not just a rebuild

`pharosd` **panics at startup** when `PHAROS_PAIMOS_DELIVERY_CONFIG_FILE` is set
but the config, the API key or any 32-byte handoff secret is missing, malformed,
or not owned by uid 10001 with mode `0400`. Activating before the credentials
exist does not degrade the dashboard — it crash-loops it. That is why one
boolean `active` (removed with `hosts/csb1/paimos-delivery-stage.nix` in NIX-584)
gated both the compose environment and the module wiring, and why `tests/T48`
now fails the build if that wiring returns.

### Prerequisites, in order

1. **Mint in Paimos** (not on this host): the owner API key, the Janus machine
   API key, one deployment handoff, one verification handoff, one Janus
   dependency handoff. Each handoff mint returns its 32 raw bytes **once**. A
   lost response requires a rotation, not a retry.

2. **Enrol five agenix secrets.** In the private nixcfg-secrets checkout, add to
   `secrets.nix` (recipients `markus ++ csb1`), then `agenix -e <name>.age` for each
   (commit + push there, then `just secrets-pin` in nixcfg):

   | Secret                                               | Content                          | Owner / mode     |
   | ---------------------------------------------------- | -------------------------------- | ---------------- |
   | `csb1-paimos-pharos-owner-api-key.age`               | API key, **no trailing newline** | `10001` / `0400` |
   | `csb1-paimos-pharos-deployment-handoff-secret.age`   | exactly 32 raw bytes             | `10001` / `0400` |
   | `csb1-paimos-pharos-verification-handoff-secret.age` | exactly 32 raw bytes             | `10001` / `0400` |
   | `csb1-paimos-janus-dependency-api-key.age`           | API key, **no trailing newline** | `root` / `0400`  |
   | `csb1-paimos-janus-dependency-handoff-secret.age`    | exactly 32 raw bytes             | `root` / `0400`  |

   🔴 The trailing-newline rule is not cosmetic: pharosd requires every API-key
   byte in `0x21..0x7e`, and `0x0a` is not. A handoff secret file whose size is
   not exactly 32 is refused outright.

   Then add the five `age.secrets.<name>` blocks to
   `hosts/csb1/configuration.nix` with the owner and mode from the table.
   `tests/T47` requires the ciphertext to exist before the declaration, so the
   `.age` files and their declarations land in the same change.

3. **Fill in the intents.** In `hosts/csb1/configuration.nix`, set
   `inspr.pharosPaimosDelivery.intents` (one `deployment`, one `verification`)
   and the `inspr.janusPaimosDependencyReporter` `handoffId` / `expected` /
   `evidence` from exactly what Paimos returned. The modules reject any other
   shape at eval time — handoff ids must be Paimos-minted 26-character Crockford
   base32, digests must be `sha256:` plus 64 lowercase hex, and a verification
   intent must pair with a distinct deployment intent for the same host,
   environment and artifact. Every owner intent artifact must set an explicit
   `versionScheme` of `"legacy"` or `"inspr-calendar-v1"` plus the full
   eight-field evidence tuple (`version`, `releaseChannel`, `releaseSequence`,
   `digest`, `commitDigest`, `releaseManifestCoordinate`,
   `releaseManifestDigest`). The scheme is never inferred from version
   punctuation. Calendar coordinates must be real proleptic-Gregorian dates
   (`26.02.29` and `26.02.30` fail). Channel, sequence and manifest identity
   are required evidence and must not be invented or defaulted. This is the
   local `inspr.pharos.paimos-delivery-adapter.v2` document; the external owner
   wire v2 stays frozen and is not repinned here. A deployment intent may omit
   `updateRestartJobId` so accepted pharosd can propose a deterministic
   operator-confirmed guarded job; a supplied valid job id remains compatible.
   Verification still requires the deployment predecessor. Nothing in this
   repository confirms or starts that job.

4. **Preflight on the host, before flipping the switch.** Sizes and modes only —
   never print a value:

   ```bash
   # Present, correct owner, mode 0400, exactly one link, and the right size.
   # %u is the numeric uid pharosd actually compares against its own euid; %U
   # is only its name, and a missing user would silently print a bare number.
   stat -c '%n %u %U %a %h %s' /run/agenix/csb1-paimos-*
   ```

   Expect uid `10001` (`pharos-container`) on the three pharos files, `0`
   (`root`) on the two janus files, `0400` and link count `1` everywhere, and
   size `32` on every `*-handoff-secret`.

5. **Do not activate.** NIX-584 removed the host switch file. Classic Paimos is
   retired; do not reintroduce the adapter.

### After activation

```bash
# Adapter came up (the log line is value-free: release, commit, schema, digest).
docker logs pharosd --tail 50 | grep -i 'paimos reporter-only'
# The reporter is a one-shot; before activation it is SKIPPED, not failed.
systemctl status janus-paimos-dependency-reporter.service
systemctl list-timers janus-paimos-dependency-reporter.timer
```

Journals: pharosd derives its exact-replay journal beside `PHAROS_DB` as
`/data/pharos.json.paimos-delivery-journal.json` inside the `csb1_pharos_data`
volume; the reporter writes to `/var/lib/janus-paimos-dependency-reporter/journal`
(root, exactly `0700`). PAI-810 acceptance criterion 7 retains both until the
evidence is accepted — revoke the handoffs, registrations and dedicated API keys
first, delete journals only afterwards.

### What activation deliberately does not grant

The deployment intent may name an **existing** Pharos `UpdateRestart` job, or
omit the id so accepted pharosd proposes a deterministic guarded job. The
adapter only observes that job. It refuses to report success unless the job
already carries an operator confirmation, so the consequential restart stays an
attended decision in the Pharos UI. Nothing here confirms, claims or starts the
job. Deployment alone reaches `deployed_unverified`; `verified` needs a
separate, later, fresh beacon for the exact artifact.

### Contract pin — no foreign-repo change needed

Pharos v0.1.83 and Janus v0.1.33 record Paimos `v5.11.0` / `e5f4c86…` as
provenance, while production runs `v5.12.0` / `ee669d0`. This is **not** drift.
Both adapters compare only `contract_major` and `fixture_digest` taken from the
wire, and v5.12.0 still serves the same digest,
`sha256:0318f4025902c9d5dd790384950cc9daebb16e02e79a4a90ce7dddc673e68bed`.
Paimos states the reason in `backend/contracts/external_stage.go`: _"The manifest
is deliberately excluded so release-pin metadata can change without changing the
adapter contract."_ The release strings are logged, never compared. If a future
Paimos release does change the fixture bytes, both adapters fail closed
(`contract_refused` / a `paimos_reporter_*` reason code) rather than misreport.

---

## Pharos Flow host (NIX-442 / PHAROS-257)

The Pharos Flow host is wired declaratively and lands **inert**. `active = false`
in `hosts/csb1/pharos-flow-host.nix` and `bindings = [ ]` in
`hosts/csb1/configuration.nix`. Source/module completion is not proof of an
authenticated four-app stream. Live configuration is a separate operator step with
real project/host/operator facts and a dedicated least-privilege API key.

### Why this is not just a rebuild

`pharosd` **panics at startup** when `PHAROS_FLOW_CONFIG_FILE` is set but the
config or the referenced API key is missing, malformed, not owned by uid
`10001` with mode `0400`, or sitting under a parent that is not uid `10001`
mode `0700`. Activating before the credential exists crash-loops the fleet
dashboard. One boolean, `active` in `hosts/csb1/pharos-flow-host.nix`, gates
both the compose environment and the module wiring. `tests/T71` fails the
build if the two ever disagree.

Flow navigation and projection grant **no** delivery, provider or other
authority. Classic Paimos delivery was removed in NIX-584; do not rewire it.
Do not reuse a PHAROS-206 delivery API key. Do not set
`PHAROS_FLOW_ALLOW_LOOPBACK_ORIGIN` on this host.

### Enable (operator step, not this change)

1. **Mint a dedicated Flow API key in Paimos.** Do not copy the PHAROS-206
   owner key. The file must be 32–512 printable ASCII bytes (`0x21..0x7e`),
   **no trailing newline**.

2. **Enrol one agenix secret** `csb1-pharos-flow-api-key.age` (recipients
   `markus ++ csb1`), owner uid `10001`, mode `0400`. Ciphertext and the
   `age.secrets` declaration land together (`tests/T47`). Do not create, read
   or print the value from this repository.

3. **Fill one reviewed binding** in `inspr.pharosFlowHost.bindings`:
   `projectId`, optional exact `projectRef` (`paimos:proj-…` only), `label`,
   explicit `hosts`, and `operatorRefs` matching verified human Pharos
   sessions. No emails, wildcards, invented organisation or mock identity.

4. **Preflight on csb1, before flipping the switch.** Sizes and modes only —
   never print a value:

   ```bash
   stat -c '%n %u %U %a %h %s' /run/agenix/csb1-pharos-flow-api-key
   ```

   Expect uid `10001`, mode `0400`, link count `1`.

5. **Flip one boolean.** Set `active = true;` in
   `hosts/csb1/pharos-flow-host.nix`, open a PR, let protected CI run, merge,
   then `just switch` on csb1 followed by the compose reconcile.

### Disable / rollback

Set `active = false;` in `hosts/csb1/pharos-flow-host.nix` (bindings may stay
for the next enable). PR, merge, `just switch` on csb1. Compose then omits
`PHAROS_FLOW_CONFIG_FILE` and both Flow mounts; pharosd returns to the
pre-NIX-442 no-op. To abandon a drafted binding without activating, leave
`active = false` and set `bindings = [ ]`.

---

## Troubleshooting

### Decision Tree

```
Service Not Responding?
├─ Can SSH?
│  ├─ YES: Docker/service issue
│  │  ├─ docker ps → container running?
│  │  │  ├─ YES: Check logs: docker logs <container>
│  │  │  └─ NO: Start it: cd ~/docker && docker-compose up -d
│  │  └─ Docker down? systemctl status docker
│  └─ NO: Server/network issue
│     ├─ Try password SSH from the tailnet only (see Emergency login `sos` below)
│     ├─ Can ping 152.53.64.166?
│     │  ├─ YES: SSH service down → Use VNC console
│     │  └─ NO: Server down → Check Netcup panel
│     └─ Last resort: VNC console (Netcup SCP)

```

### Common Issues & Quick Fixes

```
Paperless down → docker restart csb1-paperless-1
Backup failed → docker logs csb1-restic-cron-hetzner-1
High load → Check docker stats (find heavy container)
SSL Error 526 (Cloudflare) → CF API token expired; see below
```

**Aeon upstream connection reuse (OPS-308):** On 2026-10-11, Traefik kept reusing a poisoned keep-alive connection to Aeon, returning silent HTTP 500 responses for minutes. The Aeon service in `hosts/csb1/docker/compose-spec.nix` selects `aeon-noreuse@file`; the classic API file service in `hosts/csb1/ppm-aeon-redirect-routing.nix` selects `aeon-noreuse` within the same file provider. Both resolve to the transport defined in the existing mounted `hosts/csb1/docker/traefik/dynamic.yml` with only `maxIdleConnsPerHost: -1`; other transport settings retain their defaults. [Traefik v3.7.13 passes this value directly to Go's HTTP transport](https://github.com/traefik/traefik/blob/v3.7.13/pkg/server/service/transport.go), whose [negative-value check disables idle HTTP/1.1 connection reuse](https://go.dev/src/net/http/transport.go). Revert by removing the Aeon `serversTransport` label, the classic API file service's `serversTransport` setting and the `aeon-noreuse` definition, updating the OPS-308 regression test, and applying the normal reviewed, managed deployment path; never hand-edit the host.

### SSL / TLS Certificate Renewal (Cloudflare DNS-01)

Traefik uses `nixcfg-secrets/traefik-variables.age` (shared with csb0) for ACME DNS-01 via Cloudflare API.

**Symptom:** Cloudflare Error 526 on all `*.barta.cm` services; Traefik logs show:
`status code 403 — 9109: Invalid access token`

**Token rotation (last done: 2026-03-06, stored in 1Password as "dns-token-2026-03-06"):**

1. Cloudflare Dashboard → Profile → API Tokens → Create Token
   - Permission: `Zone / DNS / Edit` scoped to `barta.cm` (no TTL, no IP filter)
2. Save new token to 1Password; name entry with date
3. Re-encrypt: `cd ~/Code/nixcfg-secrets && agenix -e traefik-variables.age`
4. Commit + push; deploy both csb0 and csb1
5. `docker restart csb1-traefik-1` to trigger immediate cert renewal
6. Verify: `docker logs csb1-traefik-1 --tail 50 2>&1 | grep -i acme`

### Traefik API containment and edge-token rotation (OPS-365)

Traefik API is not served on public entrypoints. Both Compose specs remove
all `traefik` router labels targeting `api@internal`. The HostDash HTTPS rule
also excludes `/api` and `/dashboard` prefixes so its catch-all does not send
these requests to SSO. HostDash authentication itself is tracked separately
in OPS-366; API containment does not depend on its authorization policy.

Operator access uses the file-provider `traefik-api-local` router on the
`traefik-api` entrypoint, bound to **127.0.0.1:8099 inside the container**.
There is no host port or Docker port publication for this listener. Both
static configurations retain `api.dashboard: false` and no `api.insecure`.
The official Alpine-based Traefik image supplies BusyBox wget; OPS confirms
its availability with `docker exec csb1-traefik-1 busybox wget --help` (discard
the help output). API access is through `docker exec` to this loopback listener,
with responses captured inside the verification process below. Do not print
raw API responses.

`static.yml` and `dynamic.yml` are single-file bind mounts from each host
checkout. Refresh the checkout to the switched revision before the managed
switch; git replacement requires container recreation to bind the new files.
On csb1, their hash labels trigger recreation during reconciliation (OPS-338);
csb0 still explicitly recreates Traefik through `postRecreate`.
OPS compares the NixOS drvPath/nix-diff A/B remotely: the evaluated Compose
changes are the API-label removal and HostDash path exclusions; the static
and dynamic YAML add only the loopback operator route. Run
`python3 tests/T103-traefik-api-auth.py --compare-ref 68ae6846` before handoff.
T103 requires Nix, Ruby/Psych, yq and the pinned public doctrine source.

**Order: containment first, live verification second, rotation third.** After
the reviewed containment change is merged and the managed switch is complete
on **both** hosts, run the status-only probe:

```bash
nix shell nixpkgs#python3 nixpkgs#age nixpkgs#ruby nixpkgs#yq-go -c \
  python3 tests/T103-traefik-api-auth.py --live
```

Anonymous and synthetic-cookie GET/HEAD requests to `/api/rawdata`,
`/api/version`, `/api/http/routers` and `/dashboard/` on cs0/cs1 must return
**404**, or 401/403. A 200, any 302 (including SSO), or a connection error fails.
The probe never reads bodies or response headers and never follows redirects.
Do not rotate until this passes for both hosts.

#### Rotate only ENTER_EDGE_TOKEN — separate, Markus-gated OPS operation

Contain the API first and verify T103 live before rotating the
attestation. This procedure is documentation, not authorization to rotate.
It leaves OIDC_CLIENT_ID, OIDC_CLIENT_SECRET, COOKIE_KEY, INSPR_AUTH_SA_PAT,
ZITADEL_API_PAT and every other byte outside the token unchanged. No global
rekey, editor, plaintext temporary file, shell tracing, environment dump, token
in argv, or raw API output. The value is never shown to anyone; never paste
values into Git or PPM.

The two active runtime consumers of `csb1-inspr-auth-env` are:

- The `inspr-auth` container, through its `env_file` in the Compose spec.
- `inspr-edge-config.service`, through systemd `EnvironmentFile`; it renders
  `/run/inspr-edge/dynamic.yml` for Traefik's file provider.

The agenix declaration and Compose/renderer restart triggers also reference
the file. `ops136/p1-prepare.sh` checks its existence/mode and archives it for
historical recovery; `ops136/cutover.sh` archives it too. The historical drill
and `env-equality.py` use the same Compose definition; they are not additional
production consumers. Do not run those drills on the fleet. T58 validates
the two-consumer wiring, T74 preserves the edge fragment, and T75 exercises
providers/plugin in isolation; none is another production token consumer.
Recheck the complete tracked source inventory without searching secret files:

```bash
git grep -n -E 'ENTER_EDGE_TOKEN|csb1-inspr-auth-env|inspr-edge-config|X-Inspr-Edge-Token' \
  -- '*.nix' '*.sh' '*.py' '*.json' '*.yml' '*.yaml'
```

The value sits in the hybrid-only file `csb1-inspr-auth-env.age` (nixcfg-secrets,
`secrets-pq.nix`; recipient csb1). The ops tool `scripts/app-cred-rotate.sh`
(app `edge-token`) generates it on csb1, replaces exactly that one value,
encrypts to the declared recipients and proves a real decrypt. It prints only
digests and fixed status words. Set `PQ_SSH_CSB1` as its header describes.

1. With Markus's rotation approval recorded on the ticket, create a clean
   nixcfg-secrets worktree at the revision nixcfg pins, then run:

   ```bash
   scripts/app-cred-rotate.sh --app edge-token preflight --secrets-repo <worktree>
   ```

   `preflight` only reports AEON, so continue only if it prints
   `aeon health: ok`:

   ```bash
   scripts/app-cred-rotate.sh --app edge-token prepare --secrets-repo <worktree>
   ```

   `prepare` changes nothing live. It records whole-file digests and the base
   revision in `/root/app-cred-rotate/` on csb1. `finish` removes that state, so
   record the base revision (`git rev-parse HEAD` of the worktree before
   `prepare`) on the ticket now: it is the rollback reference. `abandon`
   drops a prepared rotation, but only while the new ciphertext is unmerged
   (close its PR first). Once it is on nixcfg-secrets main, any later pin ships
   it: use the rollback procedure, which abandons last.

2. Commit only `csb1-inspr-auth-env.age`, open the nixcfg-secrets PR and merge
   it after review. Then pin that merge on a nixcfg PR branch.
   `just secrets-pin` pins the HEAD of the checkout named by `NIXCFG_SECRETS`
   (default: the sibling checkout, not the rotation worktree) and accepts any
   ancestor of `origin/main`, so select the merge commit explicitly:

   ```bash
   git -C <worktree> fetch origin
   git -C <worktree> switch --detach <merge-commit>
   NIXCFG_SECRETS=<worktree> just secrets-pin
   grep -o 'nixcfg-secrets?rev=[0-9a-f]*' flake.nix
   jq -r '.nodes."nixcfg-secrets".locked.rev' flake.lock
   ```

   Both files must name the merge commit. A pin ships everything in that
   revision, so check its diff against the previous pin. A pin that changes
   the contents of the input also changes its store path, which hsb1's Farbspiel units reference: the
   next hsb1 switch may restart them even if none of their files changed. Run T47 and T58
   (offline and `--online`, environment in `tests/README.md`) and dry-activate
   csb1 at the exact head. Merge requires CI and the adversarial approval gate.

3. After merge, use the managed csb1 refresh/switch procedure, outside the
   csb1 blackout windows (00:30-01:30 and 04:20-05:00). The ciphertext
   is a restart trigger for both `inspr-edge-config.service` and
   `compose-csb1.service`; their Requires/After ordering renders the private
   fragment before reconciliation. The renderer publishes with `mv -f`, and an
   existing single-file bind mount can retain the previous inode. The
   `ops.inspr-edge-inputs-sha256` label hashes that ciphertext and the renderer
   script, so Compose recreates Traefik when either changes (OPS-338): every
   csb1 site drops for a few seconds. Compose also recreates `inspr-auth`
   with the new env_file; a Docker restart alone retains its old environment.
   Do not dump unit environments or logs containing runtime configuration.

4. Right after the switch, prove the running generation:

   ```bash
   scripts/app-cred-rotate.sh --app edge-token apply --secrets-repo <worktree>
   ```

   For this app `apply` is verify-only. It compares, inside one root process on
   csb1, the live agenix value with the rendered fragment, the running
   `inspr-auth` process and the middleware Traefik has loaded (container-loopback
   API). It fails unless all three hold the new value and none holds the old one.

   **Old-token refusal means refusal of forwarded identity.** The pinned
   inspr-auth implementation (`signupClientIPWithResolver`, covered by
   `TestSignupClientIPTrustsOnlyResolvedTraefikPeer` in its owning repository)
   requires a constant-time token match. A mismatched old token falls back to
   the direct peer IP; it does not necessarily return HTTP 401/403. The
   generation check proves that the running app's comparison value differs
   from the old token and equals the newly loaded Traefik value. Record this
   with the pinned image and the owning test evidence; do not claim that a
   public `/enter` status proves old-token rejection. There is no value-free
   live endpoint exposing the derived signup IP. A stronger behavioral live
   negative probe requires a separately owned auth diagnostic; do not create
   signup attempts or lab containers on csb1 to manufacture that evidence.

5. Rerun `tests/T58-inspr-auth-edge.py --online` with its documented Python
   environment and the T103 live Nix-shell command above. T58 proves
   wiring, renderer fixtures and Cloudflare-pin freshness; it does not probe
   the running app's old-token behavior. Confirm normal SSO login/`/enter`
   behavior without publishing response bodies or credentials. Then run the tool's
   `finish`, which repeats the step 4 proof and removes the state. Record only
   revisions, image digest, recipient/generation verdicts and status codes.

**Rollback:** the previous token returns with it, so keep API containment active,
require Markus's decision and arrange a fresh rotation promptly.

1. nixcfg-secrets PR: restore only `csb1-inspr-auth-env.age` from the base
   revision recorded on the ticket. If the file changed again since this
   rotation, stop: the old ciphertext would also revert those values. Merge it
   after review.
2. nixcfg PR: pin that merge commit exactly as in rotation step 2, including the
   check of both files; restoring the ciphertext alone leaves csb1 on the
   rotated revision. Pass T47 + CI and the approval gate, then merge. Before
   switching, confirm that both files on main name the restored revision.
3. Perform the managed csb1 switch, outside the same blackout windows. The same restart triggers restore both
   consumer generations. A host generation rollback alone is only a stopgap:
   the next switch from main would bring the rotated value back.
4. Run the tool's `status`, with the worktree at the restored revision, and
   choose by the phase it prints. An `apply` that refused early can leave
   `prepared`.
   - `prepared`: `abandon`. It first proves that all three runtime places hold
     the live value, then removes the state.
   - `apply-started` or `applied`: `rollback` (verify-only), then `abandon`.
   - `rolled-back`: `abandon`. Retry it if an earlier attempt failed.
   - no state (`null`, after `finish`): `preflight`. It proves that the restored
     file is the live value and that all three runtime places hold it. It only
     reports AEON, so also require the line `aeon health: ok`.
5. Rerun T58 with `--online` and T103 with `--live` against the rollback
   generation; without these flags both run offline checks only.

### Shared Flow origin (NIX-501)

`hosts/csb1/shared-flow.nix` is the single active deployment selector for
`https://flow.inspr.at`. It serves Aithema at `/aithema`, Paimos at `/paimos`,
and Pharos at `/pharos`. `/janus` is a disabled app and denied (OPS-907).
`/` opens Aithema. Each running app verifies
its own Zitadel client/session; shared routing grants no execution authority.

Aithema uses the direct OpenRouter provider.

Speech settings are declared in `shared-flow.nix` and passed through the
module's public speech sidecar; provider credentials remain in the existing
protected registry. The pinned Aithema package must advertise speech-config
support (0.9.0). The configured OpenRouter transcription model is
`openai/whisper-large-v3`, with a 10-second recording limit and 512 KiB audio
limit. Recording/transcription remain explicit browser actions; a transcript
fills an editable draft and never sends itself. Package/configuration checks
do not replace the signed-in browser and microphone acceptance check.

The native workspace loads `/run/aithema-workspace-config.json` through a
systemd credential. Agenix recreates it from `csb1-aithema-workspace-config.age`
as a root:root regular file, mode `0400`, on every boot/switch. Its path is
outside the rotating `/run/agenix` directory; `symlink = false` keeps it
compatible with the protected-file preflight. Never print the file or copy
its identity/provider values into source. Ciphertext changes restart Aithema
so systemd refreshes the copied credential.

The Paimos conversation credential was retired (OPS-922). The activation
preflight requires zero `paimos-harness` providers in the runtime config.

Traefik is pinned at v3.7.20 (OPS-1077: CVE-2026-137478, CVE-2026-147639). The shared compiler uses `web-secure`,
`public-http` ACME (HTTP challenge on `web`, port 80), and the existing file
provider. The renderer combines the compiler output and legacy compatibility
routes in `/run/inspr-shared-flow/dynamic.yml`. Keep the separate existing
`inspr-edge` auth fragment and token untouched. Legacy browser navigation
moves to the shared origin; existing machine API origins retain prefix-aware
compatibility and their original TLS names. Internal paths are denied to every
caller.

Pharos must preserve root `/report`, `/agent/*`, health and readiness endpoints
when its browser runs at `/pharos`: existing tailnet clients bypass Traefik.
Before activation, require the corrected native-prefix release and confirm all
six host timestamps advance over successive report intervals. An HTTP 404 puts
a beacon into terminal quarantine; after restoring the receiver route, restart
only the affected existing beacon under its host's Compose lock and verify a new
successful report. A healthy receiver alone does not prove reporter recovery.
The exact `/pharos/` browser root redirects to `/pharos`, retaining the query;
callback paths must not be normalized by a broad trailing-slash rule.

Deploy through a reviewed nixcfg PR, then `git pull --ff-only origin main`,
`git submodule update --init doctrine`, and `just switch` on csb1. The managed
Compose reconciler owns `/run/lock/compose-csb1.lock`; do not hold that lock
around `just switch`, because its service takes the same lock. Before the
switch record the previous system generation/source and confirm the Aithema
and Pharos OIDC callbacks, tenant membership, DNS target, and protected config. No browser
or provider success may be inferred from source validation alone.

Verify `/aithema` and `/pharos` with their actual login/callback behavior, a
real Aithema provider response and the Pharos machine endpoints. `/paimos` and
`pm.barta.cm` must redirect browsers (302) to Aeon and answer API requests with
410; `/janus` must be denied. Check the Aithema/network/config services and
Pharos.
T74 checks the actual activated consumer and disabled-library behavior;
T48/T71 retain inactive shared-origin adapter fixtures; T80/T81 cover
routing and the Aithema runtime-config preflight.

Rollback is a reviewed `active = false` change with matching production-state
test expectations, followed by the same normal switch. It restores legacy
public paths and disables the native workspace while preserving app state
and immutable image pins. Keep the previous Nix generation until live proof;
never downgrade an application or restore its database merely to undo this
routing change. The same fragment carries the `/paimos` and `pm.barta.cm`
redirects to Aeon, so they stop too while the selector is off.

---

## Emergency Recovery

### Emergency login `sos` (OPS-1090)

User `sos` gets in with a password and becomes root with `sudo`. It needs no SSH key, no fish, no Home
Manager and no `/home`. Active once `nixcfg.emergencyLogin.enable = true` is switched on this host.
The password is in 1Password, item **`sos csb1`**, and on this host only. SSH accepts it from the
tailnet, never from the internet.

No such item, or `sos` refused: `mba` with its old password, 1Password **`csb1 - system login`**, by SSH from the same networks and on the console.

**Getting in, in this order**

1. Key login as usual: `ssh -p 2222 mba@152.53.64.166`.
2. Password login, then `sudo -s` (not `sudo -i`, root's login shell is fish):

   ```bash
   ssh -p 2222 -o PreferredAuthentications=password sos@100.64.0.4
   ```

   No Tailscale on your device, but a key: add `-J mba@89.58.63.96:2222`. The password stays on your device.

3. Netcup console. `scripts/netcup-console.mjs` in the private `ops` repo types for you, also for an
   agent on its own; `--help` there is the full procedure. Server id `646294`. By hand:
   <https://www.servercontrolpanel.de/> → server → Screen, type `sos`, then the password. Never use the
   page's paste button, it drops characters. Then `sudo sh`.
4. `sos` refused: the same with `mba` and its old password (1Password `csb1 - system login`), by SSH (step 2) or here.
5. No `login:` prompt, both refused or `sudo` broken: reset in the panel and choose an older
   generation in the boot menu (5 seconds). Generations from before `sos` know only `mba`, and they accept
   its password from the whole internet. Go back to a current one soon.
6. Does not boot, or the older generation refuses too: NixOS ISO as virtual DVD
   (hosts/csb0/docs/RUNBOOK.md § Disaster Recovery, with this server), or `init=/bin/sh` below.

**Upkeep**

| What                        | How                                                                                                                                                                                                                                                                                         |
| --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Test now                    | `sudo systemctl start emergency-login-test` (no output means it works; reasons: `journalctl -u emergency-login-test`)                                                                                                                                                                       |
| Scheduled test              | every day 09:00, `emergency-login-daily`. csb0 sends a Telegram message if a run failed or is missing, but only from the day the login is on there as well, as the last host. Until then read it once a day: `nc 100.64.0.4 9108`, the first number is the last success (`date -d @NUMBER`) |
| Save the copy in 1Password  | `scripts/emergency-login-1password.sh csb1` in the private `ops` repo. The host counts as done only after it printed `identical`                                                                                                                                                            |
| New password                | `sudo emergency-login new-password`, then save the copy again. Also after a clean reinstall                                                                                                                                                                                                 |
| Console test, every quarter | `scripts/netcup-console.mjs`, see its `--help`. It uses the account `sostest` with a throwaway password; `sos` is not touched                                                                                                                                                               |
| A console test was cut off  | nothing to do: `sostest` is locked after 20 minutes or a reboot. At once: `sudo emergency-login drill-end`                                                                                                                                                                                  |
| Rollback                    | an older generation removes `sos`; the next switch brings it back with the same password                                                                                                                                                                                                    |

Read `/var/emergency-login` only through these commands; never print it.

### Network Configuration

Static IP `152.53.64.166/24` is configured declaratively in NixOS.
Gateway: `152.53.64.1` | DNS: `8.8.8.8`, `8.8.4.4`

### 🚨 Historical Incident: 2025-12-05 Network Loss

**Symptom:** Server became unreachable immediately after `nixos-rebuild switch`.
**Root Cause:** The configuration used NetworkManager (`networking.networkmanager.enable = true`) but did not define a static IP declaratively. On a fresh generation switch, the imperative connection profile was lost, and NetworkManager didn't know how to bring up the interface.
**Recovery:** Had to boot with `init=/bin/sh`, manually bring up `ens3` with `ip addr add` and `ip link set`, and then start `sshd -o UsePAM=no` to regain access and fix the configuration.
**Fix:** Always define static networking declaratively for servers (`networking.interfaces.ens3...`) and set a `hashedPassword` for the `mba` user for VNC console recovery.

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
/nix/store/m1b[Tab]/bin/ip addr add 152.53.64.166/24 dev ens3
/nix/store/m1b[Tab]/bin/ip link set ens3 up
/nix/store/m1b[Tab]/bin/ip route add default via 152.53.64.1

# Continue normal boot
exec /nix/var/nix/profiles/system/init
```

**Note:** Busybox ash shell is worse than bash (no arrow-up, no Tab). If you accidentally enter it, type `exit` to return to bash.

### Netcup API Emergency Restart

```bash
# Get token and restart (see SECRETS.md for refresh token location)
TOKEN=$(curl -s 'https://servercontrolpanel.de/realms/scp/protocol/openid-connect/token' \
  -d 'client_id=scp' -d "refresh_token=$(cat ~/Code/nixcfg/hosts/csb1/secrets/netcup-api-refresh-token.txt)" \
  -d 'grant_type=refresh_token' | jq -r '.access_token') && \
curl -X POST "https://servercontrolpanel.de/scp-core/api/v1/servers/646294/reset" \
  -H "Authorization: Bearer $TOKEN"
```

### Single Service Restore (Example: Docmost)

```bash
docker-compose down docmost
docker exec csb1-restic-cron-hetzner-1 restic restore latest \
  --target /tmp/restore --path /backup/var/lib/docker/volumes/csb1_docmost_data
sudo cp -a /tmp/restore/backup/var/lib/docker/volumes/csb1_docmost_data/* \
  /var/lib/docker/volumes/csb1_docmost_data/
docker-compose up -d docmost
```

---

## Backup System

### Own repository

- Since OPS-1100 csb1 has its own SSH key and cleans up and checks its repository itself.
  Retention: newest 12, 7 daily, 5 weekly, 12 monthly, 3 yearly; `classic-final` is always kept.
- Older repositories and total loss of csb1: PPM runbook `host-csb1` (project OPS).

### Schedule

| Task                  | Time                   | Container                              |
| --------------------- | ---------------------- | -------------------------------------- |
| HAUSV PostgreSQL dump | 01:10 AM daily         | `hausv-postgres-backup-snapshot.timer` |
| Backup                | 01:30 AM daily         | csb1-restic-cron-hetzner-1             |
| Cleanup               | 03:15 AM daily         | csb1-restic-cron-hetzner-1             |
| Check                 | 05:30 AM monthly (1st) | csb1-restic-cron-hetzner-1             |

### Updating Restic files

`ops.restic-binds-sha256` replaces `ops.run-backup-sha256` (OPS-1064).
It covers `run_backup.sh`, `run_check.sh`, `run_cleanup.sh`, `start_cron.sh`
and `ssh_known_hosts`. After pulling or reverting a change, run `just switch`
outside active Restic jobs. Compose recreates `restic-cron-hetzner` to pick
up the new inodes. A generation rollback alone leaves the checkout unchanged.
Changes to `supervisor_restic.ini` still require an image rebuild and container
recreation.

### What Gets Backed Up

```
✅ /var/lib/docker/volumes - ALL Docker volumes
   └─ Docmost, Paperless data
✅ /home - All user home directories
✅ /root - Root user data
✅ /etc - System configuration
✅ /var/lib/csb1-docker/hausv-org-backup-snapshot
   └─ Quiesced SQLite + blob recovery point; use this for HAUSV restores
✅ /var/lib/csb1-docker/hausv-postgres-backup-snapshot
   └─ Atomic, validated logical dump of the unused Phase-0 PostgreSQL database
✅ /var/lib/csb1-docker/hausv-org frozen directory
   └─ HAUSV-918: included after retirement; retain the validated final recovery point
❌ Exclusions: */cache/*, *.log*
```

### Check Backup Status

```bash
# View logs
docker logs csb1-restic-cron-hetzner-1 | tail -50

# List snapshots
docker exec csb1-restic-cron-hetzner-1 restic snapshots
```

### HAUSV Tailnet Preview Slot

From a clean `hausv-org` worktree on an operator machine with repository access,
stream the selected tree to the isolated fixture-only preview slot:

```bash
git archive --format=tar <ref> | ssh csb1 sudo hausv-next deploy <ref>
```

The final argument is only the displayed release label; csb1 never fetches it.
The slot is tailnet-only at `http://100.64.0.4:8099` and has no production data,
volume, secret, network, or Traefik route. To discard its fixture data while
keeping the same archived release, run `ssh csb1 sudo hausv-next reset`.

### HAUSV Snapshot And Restore

HAUSV-918 retired the old host snapshot script, service and 01:20 timer.
The existing snapshot directory and its tmpfiles rule remain. Restic includes
both it and the frozen application directory **after the reviewed checkout is
activated by switch**. The bind hash label recreates the container to refresh
its file mounts. A fast-forward alone does not activate this inclusion.
The operator takes the
final PostgreSQL dump and data snapshot during retirement; there is no nightly
stop/start after that. The SQLite checks and restore drill below are retained
for historical snapshots, when `hausv.db` exists in that recovery point.

```bash
# Verify an existing historical SQLite recovery point; no retired unit is started.
sudo /run/current-system/sw/bin/python3 - \
  /var/lib/csb1-docker/hausv-org-backup-snapshot/hausv.db <<'PY'
import sqlite3
import sys

try:
    database = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    result = database.execute("PRAGMA integrity_check").fetchone()
except sqlite3.Error:
    print("integrity check failed", file=sys.stderr)
    raise SystemExit(1)
if result != ("ok",):
    print("integrity check failed", file=sys.stderr)
    raise SystemExit(1)
print("ok")
PY

# Restore drill into the restic container; never overwrite production directly.
docker exec csb1-restic-cron-hetzner-1 sh -c \
  'restic restore latest --target /tmp/hausv-restore-test \
   --include /backup/var/lib/csb1-docker/hausv-org-backup-snapshot'
docker cp \
  csb1-restic-cron-hetzner-1:/tmp/hausv-restore-test/backup/var/lib/csb1-docker/hausv-org-backup-snapshot/hausv.db \
  /tmp/hausv-restore-test.db
/run/current-system/sw/bin/python3 - /tmp/hausv-restore-test.db <<'PY'
import sqlite3
import sys

try:
    database = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    result = database.execute("PRAGMA integrity_check").fetchone()
except sqlite3.Error:
    print("integrity check failed", file=sys.stderr)
    raise SystemExit(1)
if result != ("ok",):
    print("integrity check failed", file=sys.stderr)
    raise SystemExit(1)
print("ok")
PY
```

Both integrity checks must print only `ok` and exit successfully. Any other
output or a non-zero exit stops the drill or restore; do not touch the live
data directory.

For a real restore, run the following stop and start commands from the private
instance checkout, preserve the current data directory, copy the _contents_ of
the restored `hausv-org-backup-snapshot` directory to
`/var/lib/csb1-docker/hausv-org`, restore ownership `65532:65532`, then require
a healthy `https://hausv.org/healthz` before removing the preserved directory.

```bash
cd ~/Code/hausv-jhw22
docker compose -p hausv-jhw22 -f compose.yml stop -t 30 hausv-org
# Restore the reviewed snapshot contents and ownership here.
docker compose -p hausv-jhw22 -f compose.yml start hausv-org
curl --fail --silent --show-error https://hausv.org/healthz
```

### HAUSV PostgreSQL Phase-0 Recovery Point

`hausv-postgres` is an unused Phase-0 service. It has its own
`hausv_postgres_data` volume, publishes no host port, and shares only the
existing `csb1_hausv-egress` network with the application. HAUSV has no
dependency, backend selector, DSN, password mount or other runtime reference to
it; SQLite remains the only source of truth.

The PostgreSQL bootstrap administrator and `hausv_app` passwords are separate
agenix files. The application role is created with `NOSUPERUSER NOBYPASSRLS`,
and the container health check fails unless both flags remain false. Never give
the application the bootstrap administrator credential: PostgreSQL superusers
silently bypass Row Level Security.

At 01:10 the host runs `pg_dump --format=custom` as `hausv_backup`
(`BYPASSRLS`, not superuser; HAUSV-559) against a transactionally
consistent PostgreSQL snapshot, validates the archive catalog with
`pg_restore --list`, and atomically publishes `hausv.dump` plus
`SNAPSHOT-CREATED-UTC`. Failure preserves the preceding recovery point. The
existing Restic job includes this directory through its existing
`/var/lib/csb1-docker` mount. HAUSV-918 removed the legacy live-directory
exclusion after retiring the application; the PostgreSQL dump job is unchanged.

Create and test a recovery point without exposing any credential:

```bash
sudo systemctl start hausv-postgres-backup-snapshot.service
systemctl status hausv-postgres-backup-snapshot.service --no-pager
sudo hosts/csb1/scripts/hausv-postgres-restore-drill.sh
```

The drill creates a uniquely named isolated database in the same container,
restores with `--exit-on-error --single-transaction --role=hausv_app`, verifies
that every restored application relation is owned by that non-superuser,
confirms it is not `BYPASSRLS`, connects as the role, and always drops the drill
database. It never replaces `hausv` and never touches SQLite or the blob tree.
Record the Restic snapshot ID and drill date in PPM Knowledge
`persistence-store-pattern`; do not put secret values or tenant data there.

#### Phase-2 migration gate — CLOSED

Historical gate retained for any future app reactivation. HAUSV-918 retires the
legacy application and preserves its data; it does not approve a migration or
reopen this gate. The old snapshot service below is no longer installed.

The Phase-0 logical dump is a database recovery proof, not yet a PostgreSQL +
blob recovery proof. Before PostgreSQL may become a production source of truth,
the established HAUSV snapshot service must be extended in one quiesced window:

1. Take the same compose lock used by deploys and stop only `hausv-org` with
   the reviewed 30-second budget.
2. Run a custom-format `pg_dump` and copy the complete blob/audit/parking tree
   into one staging directory while application writes are stopped.
3. Validate the dump catalog, restore it as `hausv_app` into an isolated
   database, run the application schema/RLS checks, and validate the copied
   files.
4. Atomically publish the combined directory, restart HAUSV, and require a
   healthy exact `/healthz` response. Any failure keeps the preceding recovery
   point and restarts the application.
5. Let the unchanged Restic job carry that combined recovery point off site,
   restore the exact new Restic snapshot into isolation, and repeat the
   database, RLS, file and application-health checks.

Migration remains forbidden until that combined off-site drill is recorded in
PPM Knowledge. Do not remove the SQLite quiesce path or its live-path exclusion
before the migrated service has passed the combined drill and its rollback
window has explicitly closed.

### HAUSV Snapshot, Health And Application Alerts

After HAUSV-918, `hausv-alerts.timer` selects `--placeholder` every five
minutes. Before the first observed stop, an exact-name `docker ps` check finding
`hausv-org` running waits quietly for handoff. The first observed stop persists
`pause_handoff_seen: true` in `/var/lib/hausv-alerts/state.json` (also preserved
through pending delivery and state reloads). A running `hausv-org` after that
alerts on the first observed cycle, unless the explicit root-owned regular file
`/var/lib/hausv-alerts/rollback-allowed` exists for intentional rollback. The flag
is never cleared by that marker; archive it after a renewed stop as above.
Once stopped, both
`https://hausv-legacy.barta.cm/healthz` and `https://jhw22.hausv.org/healthz`
must return status 200 and exactly `hausv-pause ok\n`; redirects fail. Two
consecutive failures alert; recovery clears the corresponding host signal.
An unreadable Docker state also needs two consecutive failures and holds existing
placeholder-health or returned-app alarms; one daemon restart stays quiet.
The first placeholder cycle drops retired snapshot/application keys quietly,
without declaring that those old signals recovered.
This mode never queries the retired timer, snapshot freshness, app logs,
database, or the new Hausvogt at `hausv.org`. Fleet backup freshness remains
owned by the separate `fleet-backup-watch` monitor. **New Hausvogt monitoring:
no replacement application-health monitor for `hausv.org` is configured in
nixcfg.** The old URL belongs only to the inactive historical evaluator. The
Pharos host probes and fleet backup/drift checks do not cover its application
health; the coordinator must identify or commission that separate coverage.

The monitor consumes existing signals only. It neither creates another backup
nor duplicates HAUSV retention. It reads only `WATCHTOWER_NOTIFICATION_URL`
from the existing `csb1-watchtower-env` agenix file and never writes raw logs,
URLs, recipient identifiers, object data, or secret values to its state,
journal, or alert. A transition is persisted before delivery; a failed
delivery is retried, and one recovery is sent when the signal becomes healthy.

```bash
# Timer and last monitor result.
systemctl status hausv-alerts.timer --no-pager
sudo systemctl start hausv-alerts.service
systemctl status hausv-alerts.service --no-pager
journalctl -u hausv-alerts.service --since "1 hour ago" --no-pager

# Manual end-to-end delivery proof. This sends one clearly labelled test alarm
# and one test recovery; it does not change production or monitor state.
sudo systemctl start hausv-alerts-delivery-probe.service
systemctl status hausv-alerts-delivery-probe.service --no-pager
```

Successful monitor output contains counters only. Diagnose a named category
with the relevant service/container journal; never print the notification env
file. Restore capability itself is already proven by the isolated
26 July 2026 drill of Restic snapshot `05bafbd5`, including SQLite
`PRAGMA integrity_check = ok`. The canonical evidence is PPM Knowledge
`persistence-store-pattern`; do not repeat that restore drill merely to accept
an alerting change.

### Hausvogt Public Health Watch (OPS-675)

| Unit                          | Target and healthy content                                                              | Interval                                                                  | Alerts and recovery                                                                                              |
| ----------------------------- | --------------------------------------------------------------------------------------- | ------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `hausvogt-health-watch.timer` | GET `https://hausv.org/healthz`, HTTP 200 and exactly the JSON object `{"status":"ok"}` | Every 5 minutes with up to 30 seconds jitter; starts 2 minutes after boot | Existing csb1 operator Telegram channel; two consecutive failures, one alarm, one recovery after a healthy check |

This independent watch covers the **new Hausvogt** and stays active when the
legacy `hausv-alerts` monitor is paused. The `hausvogt` container exposes no
host loopback port; HostDash's loopback probe checks HTTP status only, and
Pharos 2 sends no alerts. The shared fleet alert engine provides confirmation,
atomic state and durable notification retries. A failed delivery exits 2 and
fails the unit; clean checks exit 0 and observed health problems exit 1.

The request verifies TLS, rejects redirects, times out after 10 seconds and
reads at most 513 bytes (bodies over 512 bytes fail). HTTP errors, missing or
wrong markers, invalid JSON and connection/TLS failures use the same problem
key, so changing failure modes still counts as consecutive failures. A single
bad check followed by a healthy check sends neither alarm nor recovery.

The dynamic service user has no Docker access. Only monitor state is written,
in `/var/lib/hausvogt-health-watch/state.json` (directory 0700, file 0600).
Systemd credentials copy the existing `csb1-watchtower-env` target; the poller
selects only `WATCHTOWER_NOTIFICATION_URL` through a fixed credential path.
Response bodies and exception messages are never stored or sent. The watch
does not restart the app, change its image, or manage its Compose stack.

```bash
systemctl status hausvogt-health-watch.timer hausvogt-health-watch.service --no-pager
journalctl -u hausvogt-health-watch.service --since "1 hour ago" --no-pager
```

For planned maintenance, stop `hausvogt-health-watch.timer` and allow any
in-flight check to finish; start the timer to resume. Remove the
`./hausvogt-health-watch.nix` import to remove the watch declaratively.
Validation: `bash tests/T124-hausvogt-health-watch.sh` (fixtures, content-check
mutant, real fleet engine and csb1 evaluation only; no NixOS build).

### Tailnet Witness (tailnet-watch, OPS-181)

`tailnet-watch.timer` runs every ten minutes and reads **this host's** view of
the mesh: `tailscale status --json` (must parse, `BackendState` = `Running`,
every `.Health` entry is a problem of its own) and `tailscale debug derp-map`
(zero regions = the 2026-08-21 empty-DERP-map outage, which went unpaged for
~57 minutes). Same OPS-107 engine as peer-watch: a problem must be seen on two
consecutive runs before it pages, recovery announces a clear, and delivery
reuses `csb1-watchtower-env` — no new secret. Scope is csb1's view, not the
fleet; csb1 shares the netcup failure domain with headscale, so it catches the
post-outage poisoned map, not the site outage itself.

```bash
systemctl status tailnet-watch.timer --no-pager
sudo systemctl start tailnet-watch.service
journalctl -u tailnet-watch.service --since "1 hour ago" --no-pager
sudo cat /var/lib/tailnet-watch/state.json   # counters + pending only, never secrets
```

Intentional baseline advisories go into `SUPPRESSED_HEALTH` in the shared
`modules/shared/fleet-alerts/tailnet-watch-checks.py` (also used by hsb1,
OPS-185) with a comment and a pinned test; the baseline on 2026-08-21 was empty.

### Aeon API Watch (aeon-watch, OPS-307, OPS-316)

`aeon-watch.timer` checks every 30 seconds, starting 120 seconds after boot.
Each run captures its start time once, then reads
`docker logs --since <window_start ISO> --until <run_start ISO> aeon`, where
`window_start` is 30 seconds before `run_start`, using the same interval constant
as the timer. Probe duration cannot shift these windows and count one short burst
in two checks. It pages after two consecutive bad checks and clears after two clean
checks: at least 3 API 5xx in a 30-second window, at least 10 total API requests
and at least a 10% error rate. These thresholds apply to each window separately.
Exclude `POST /api/github/webhook` (checked separately, below), `GET /api/health` (all statuses), and
`GET /api/me` with status 401 from both counts so probes cannot supply the floor
or dilute the rate. **The public probes are the primary signal; the 5xx-rate
check arms only with real API traffic meeting the 10-request floor.** A stopped
container or unreadable logs also counts as a
problem, as does any of three public `/api/health` probes failing HTTP 200 with
`db = "ok"` or three `/api/me` probes failing the expected 401.

Every run checks logs and public probes, including immediately after a container
restart. The two-run confirmation absorbs a normal recreate; there is no
container-age grace. The timer retains its 120-second boot delay. Read only
`docker container inspect -f '{{.State.StartedAt}} {{.RestartCount}}' aeon`;
never inspect its environment. Persist the previous start timestamp, restart
count, observation timestamp and rolling start counts in
`/var/lib/aeon-watch/container.json`. At least three starts in ten minutes raises
`aeon restarting repeatedly (N starts in 10 min)`, with the same two-run
confirmation. Manual restarts and recreates also count; resetting Docker's
restart counter does not erase the window. A slow crash loop with fewer than
three starts in ten minutes does not page for repeated starts; stopped-container
and probe faults still use their own checks. Lifetime restarts observed at first
startup do not count as recent starts. Docker exposes only the latest start
timestamp: additional starts between observations within ten minutes expire
from the previous observation timestamp, conservatively excluding any that
could be older than the window. A stopped
container is a problem on that run. Longer maintenance requires stopping the timer.

**GitHub webhook deliveries (OPS-316)** have their own check, because GitHub does
not retry them by itself. It reads the same 30-second log windows, keeps only
counts for 60 minutes in `/var/lib/aeon-watch/webhook.json`, and pages with the
same two-run confirmation, naming the route, the failing steps and the release:

- **Failed answers:** at least 10 deliveries answered 5xx in 10 minutes, spread over
  at least three 30-second windows, and at least 25% of the 2xx and 5xx answers. 4xx answers do not count.
- **Exhausted retries:** at least 200 `GitHub webhook delivery gave up` lines in 60
  minutes. Smaller bursts happen without an outage (694 lines in the week to
  2026-12-22, at most 172 in one hour) and do not page. This also covers deliveries GitHub saw as accepted (release 130, as far
  as known). After an internal error the 12 attempts take about 6 hours, so this page
  comes late.

Why these numbers: release 131 failed about 600 deliveries per hour (100 per 10
minutes, about 90%) all night; that pages about 4 minutes after it starts. A
release restart takes about 21 seconds (release 132). That is 4 deliveries at the
same rate, below the 10. At the busiest rate measured (2,400 per hour, AEON-1781)
it is 14, but only 4% of the window. At a steady rate, all deliveries must fail for
2.5 minutes to page.
Not paged: a smaller share that keeps failing (AEON-1774: 13–15%), and a total failure below about 60 deliveries per hour.

The alert ends only after 10 minutes with successful and without failed deliveries
(exhausted retries: when none occurred for 60 minutes); a quiet night or unreadable
logs are not reported as recovery. GitHub keeps
deliveries for redelivery for about 3 days. For the failed steps:

```bash
ssh csb1 "docker logs --since 15m aeon 2>&1 | grep -E 'POST /api/github/webhook|delivery gave up' | grep -E '\"step\"'"
```

The watcher's requests guarantee regular request lines. If the container is
running and `/api/health` returns HTTP 200 with `db = "ok"`, but no request line
parses for 10 consecutive reachable minutes, report
`aeon-watch: no parsable request lines for 10 min (log format changed?)`, subject
to the same two-run confirmation. Persist the last-seen timestamp in
`/var/lib/aeon-watch/request-log.json`, separate from the engine's `state.json`.
Probe and webhook lines still count for parser liveness. A failed health-probe
window resets this observation period; probe outages are reported by the probe
check. At least one successful health probe is required to consider a window
reachable. A new container resets the observation period; stopped time and
unreadable-log windows do not count toward blindness. Corrupt or unreadable
request-log, container, webhook or alert state resets that file and logs one value-free
diagnostic; raw state and exception messages are never printed. Decode
Docker output as UTF-8 with replacement so isolated invalid bytes do not blind
the entire window.

Fake keys use the fixed, deliberately nonexistent tenant
`0000a0e7-0000-4000-8000-000000000307` (32 hex digits without dashes in the key),
plus fresh random prefix and secret suffixes. `aeonWatch.probeTenant` remains
overridable, but must identify an empty/nonexistent tenant, never the real
production tenant. The shape passes tenant-prefix parsing and enters the DB
authentication transaction. **Before deployment, OPS must verify the tenant is
absent and a live fake-key `/api/me` request returns 401; that live evidence is
not supplied by these local tests.** HTTP 200 instead reports
`fake key ACCEPTED — auth bypass?`.
The probes use fresh connections through Cloudflare and Traefik with
`User-Agent: aeon-watch/1 (OPS-307)`; health alone missed the poisoned
keep-alive/authentication outage. A 403 body containing `error code: 10`
reports `blocked by Cloudflare (403 10xx)` and remains a problem because the
probe cannot observe the API. Delivery reuses
`csb1-watchtower-env` via systemd credentials. The notification path is fixed at
build time to `/run/credentials/aeon-watch.service/notification-env`; the reader
rejects traversal, symlink redirection and nonregular files. Runtime environment
values cannot select another file. The dynamic user has the existing
Docker group access for `ps`, `logs`, and only `StartedAt`/`RestartCount`; this
grants daemon control, and the Traefik socket proxy has no host listener. OPS
should check the live log driver before deployment: with `journald`, consider a
follow-up using the narrower journal group; with `json-file`, verify rotation
and time the 30-second log read well under its 5-second timeout. Docker access
remains unchanged here. Alerts/state contain route patterns and counts, never
raw logs, response bodies or fake headers. Unexpected Python exceptions print
only their type and exit 2, failing the service visibly (`SuccessExitStatus`
accepts only 0/1). Alerts begin `🔴 aeon-watch (csb1):`, recovery messages begin
`🟢 aeon-watch (csb1) recovered:`. Announcements include the first action below;
recovery-only messages omit it:

```bash
ssh csb1 "docker logs --since 5m aeon 2>&1 | grep '\"status\":5'" # runbook OPS-307
```

To silence during
maintenance: `sudo systemctl stop aeon-watch.timer` (an in-flight check can finish);
resume with `sudo systemctl start aeon-watch.timer`. Declarative removal is via
the `./aeon-watch.nix` import in this host's configuration.

### Fleet Drift Watch (fleet-drift, OPS-187)

`fleet-drift.timer` runs hourly and reads pharosd's persisted store on this host
(`/var/lib/docker/volumes/csb1_pharos_data/_data/pharos.json`, root read-only —
`/hosts.json` needs an OIDC session even on localhost). It pages when a fleet
host's beacon says its deployed nixcfg is `behind` main and the deployed commit
is ≥ 7 days old (commit date from `~mba/Code/nixcfg`, best effort) or ≥ 25
commits behind; `diverged`/`ahead` page as their own problem. Since PHAROS-345,
hosts silent for more than 30 min page as `silent:<host>`: Pharos 2 sends no
alerts. Workstations and hosts with `suppress_down` are excluded from silence
alerts. Silent-host alerts repeat every 12 h while the problem persists
(OPS-54); drift alerts remain transition-only. Check the host, its network,
and its `pharos-beacon` container; services on that host may also be unreachable.
Same OPS-107 engine: two consecutive runs before paging, recovery clears,
`csb1-watchtower-env` target. Truthful only with OPS-186 in place (beacons must
see the current evidence).

```bash
systemctl status fleet-drift.timer --no-pager
sudo systemctl start fleet-drift.service
journalctl -u fleet-drift.service --since "1 day ago" --no-pager
```

### Fleet Backup Watch (fleet-backup-watch, OPS-485)

`fleet-backup-watch.timer` runs hourly and reads the same pharosd store. Every
host's restic job writes a status file its beacon reports as-is; pharosd pages
`failed`/`stale` itself, but nothing ages the file, so a job that stops running
would stay "healthy". This unit pages per backup observation when the last
success is older than its schedule's limit (daily 26 h, weekly 8 d), whatever
the state says, and when the state is `warning`/`missing`/`unknown` (pharosd
does not page those). No host list: every host that reports a backup is
watched. It is the alert route for hsb8/hsb9, whose failure mail cannot leave
the box. Same OPS-107 engine and `csb1-watchtower-env` target.

Recovery rule: an announced alert clears only when the run re-judged exactly
its evidence and found it clean. An unusable store, a malformed entry, or a
host that left Pharos keeps the alert open (no repeat message) next to an
"unwatched" problem. After retiring a host with an open backup alert, remove
its `backup:<host>:` keys from `/var/lib/fleet-backup-watch/state.json` (or the
whole file, which re-announces any live problem once).

```bash
systemctl status fleet-backup-watch.timer --no-pager
sudo systemctl start fleet-backup-watch.service
journalctl -u fleet-backup-watch.service --since "1 day ago" --no-pager
```

### Garage Telegram Bot Watch (garage-bot-watch, OPS-604)

`garage-bot-watch.timer` checks the garage Telegram bot (Node-RED on csb0)
every five minutes using Telegram's read-only `getWebhookInfo`. A positive
`pending_update_count` on two consecutive runs pages as `garage-bot:not-polling`:
the receiver can stop silently while sending still works (OPS-603). An open
polling alarm repeats every six hours. A zero count clears the queue observation,
but does not prove the bot recovered: Telegram retains updates for at most 24 h,
so queued messages can expire while Node-RED remains dead. With no incoming
messages, a dead poller also stays at zero and produces no signal. Confirm the
bot answers after a queue-empty recovery message. API/network failures page as `garage-bot:unreadable`
only after two runs and keep any announced polling alarm open until readable
evidence returns. The OPS-107 engine delivers each transition durably to the
same `csb1-watchtower-env` target as the other pollers; credentials stay in memory.

The watched token comes from `csb1-garage-bot-token` (one line, OPS-916) as soon as the
pinned nixcfg-secrets carries that file; until then it is read out of the alert target,
because both are the same bot. A missing or unusable file pages as
`garage-bot:unreadable`. `/etc/garage-bot-watch/token-file` names the file in use; it is
empty as long as the token comes from the alert target.

Make the file once, before csb1's alerts get their own bot, otherwise this watch follows
the alert bot (needs `--new-from-telegram` in the ops repository, ops #81):

```bash
# from a checkout of ops; same value as today, only ciphertext leaves csb1; refuses an existing file
scripts/pq-rotate.sh --host csb1 --secret csb1-garage-bot-token.age --new-from-telegram csb1-watchtower-env.age --apply
```

A new token for the gate bot later on is another task: it goes into this file and into
`nodered-env` (csb0) in the same pin. The command above is not for that.

```bash
systemctl status garage-bot-watch.timer --no-pager
sudo systemctl start garage-bot-watch.service
journalctl -u garage-bot-watch.service --since "1 hour ago" --no-pager
```

Age guard (OPS-603, OPS-1099): the Node-RED flow on csb0 (node `ops603-age-guard`)
drops every command that is older than 58 s by Telegram's date (60 s minus 2 s for
clock differences), has no valid date, is a duplicate, or was sent before the bot
last began to poll, plus 2 s (container start, deploy, bot restart, failed poll,
or a poll that hung for more than 15 s). A new bot's very first poll, which
normally lasts up to 10 s, does not count as a known start, so commands it brings
are refused as well. After a clock jump of more than 1 s on csb0, Telegram
commands are refused for 60 s (the web route `/open` is not); after one on hsb1,
everything from csb0 is refused for 60 s from the next command on, while buttons,
HomeKit and the local gateway go on. A Node-RED restart ends this refusal early.
csb0 answers the sender, in most cases with the request to send the command again.
A known duplicate gets no answer. The list of known commands (kept for 10 minutes)
survives a clean restart; after a crash its last 30 s can be missing. If Telegram
then delivers the same message again, it is still dropped, but with an answer; a
command somebody sends anew is a new message and may run again, after both checks,
even if the first one already ran. Node-RED on hsb1 checks the age again before
the gate, the door lock and the parking plug (node `ops1099-age-check`); it only
logs and sends no answer, so nothing may happen after "Befehl wird bearbeitet".
Both log `[age-guard] dropped …`; csb0 logs `[age-guard] polling works` after each
start.

Recovery by hand: the guard is the second line of defence, the empty queue stays
the first, because a rolled-back or edited flow can be without the guard. **Never
restart `csb0-nodered-1` by hand before the queue reads 0.** (The OPS-1099
installer may, it checks the guards itself.) The watcher only observes the queue;
it never consumes or drops updates.

On csb1, run this Python heredoc as root to discard the stale updates. It takes the
token from the place the watcher uses: the file that `/etc/garage-bot-watch/token-file`
names, or `WATCHTOWER_NOTIFICATION_URL` in `/run/agenix/csb1-watchtower-env` if it is
empty. It keeps the credential in memory, calls `deleteWebhook?drop_pending_updates=true`,
then verifies `getWebhookInfo` reports an integer `pending_update_count` of 0.
It prints only `ok` after both checks succeed, or `failure` with exit status 1;
it never prints the token, URL, response body or exception. Do not put the token
or notification URL in shell commands or logs.

```bash
sudo python3 - <<'PY'
import json
import re
import ssl
import sys
import urllib.parse
import urllib.request
from pathlib import Path

def alert_token():
    target = ""
    for raw in Path("/run/agenix/csb1-watchtower-env").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line.removeprefix("export ").lstrip()
        name, separator, value = line.partition("=")
        if separator and name.strip() == "WATCHTOWER_NOTIFICATION_URL":
            target = value.strip()
            if len(target) >= 2 and target[0] == target[-1] and target[0] in {"'", '"'}:
                target = target[1:-1]
            break
    parsed = urllib.parse.urlsplit(target.strip())
    token = urllib.parse.unquote(parsed.netloc.rsplit("@", 1)[0])
    if not (
        parsed.scheme == "telegram"
        and parsed.netloc.endswith("@telegram")
        and parsed.path in ("", "/")
        and not parsed.fragment
    ):
        raise ValueError
    return token


try:
    # A file that is named but unusable is a failure: the alert bot's queue is another one.
    own = Path("/etc/garage-bot-watch/token-file").read_text(encoding="utf-8").strip()
    # Encoding and lengths as in garage-bot-watch-checks.py: what the watcher refuses is refused here.
    text = Path(own).read_text(encoding="ascii") if own else alert_token()
    token = text.strip() if own else text  # only a file has a line end
    if len(text) > 130 or len(token) > 128 or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ValueError

    def call(method):
        request = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}")
        with urllib.request.urlopen(request, timeout=15, context=ssl.create_default_context()) as response:
            data = json.load(response)
        if not isinstance(data, dict) or data.get("ok") is not True:
            raise ValueError
        return data.get("result")

    if call("deleteWebhook?drop_pending_updates=true") is not True:
        raise ValueError
    info = call("getWebhookInfo")
    count = info.get("pending_update_count") if isinstance(info, dict) else None
    if type(count) is not int or count != 0:
        raise ValueError
except Exception:
    print("failure")
    sys.exit(1)
print("ok")
PY
```

Only after `ok` (the count was verified as 0), restart the container on csb0:

```bash
sudo docker restart csb0-nodered-1
```

If the heredoc prints `failure`, do not restart: resolve the failure and rerun
the drop-and-verify step until it prints `ok`. Minimize the gap before restarting;
if new commands may have arrived, repeat the drop-and-verify step first. Then
confirm that `/start` brings back the list of commands; if it is refused, send
it again after a minute. Also confirm that the watcher reports an empty queue.

### HAUSV Graceful Stop Budget

The private `hausv-jhw22` Compose service declares `stop_grace_period: 30s`.
This covers the
application's 15-second HTTP shutdown, the five-second login-mail queue drain,
one second for canceling an in-flight SMTP transport, and nine seconds of host
margin. The retirement operator's explicit
`docker compose -p hausv-jhw22 -f compose.yml stop -t 30 hausv-org` uses the same budget. Do
not reduce either boundary without first reducing and testing the application
limits.

For rollback, keep the explicit stop budget and check the container state:

```bash
docker ps --filter 'name=^/hausv-org$' --format '{{.Names}} {{.Status}}'
```

The expected stop timeout is `30`. A normal restart may log `shutting down`;
it must not log `magic link delivery shutdown deadline reached`, a forced
termination, or an unhealthy replacement.

---

## Service Dependencies

```
(influx/grafana retired 2026-06-12, NIX-193 — archive on hsb1)
```

---

## Maintenance

### Clean Up Disk Space

`docker-image-gc` (OPS-327, design r34) runs daily at 04:30 with up to 10 minutes of jitter. There is no Persistent catch-up after boot. It deletes an image only when every rule allows it:

- no container uses it, in any state;
- no compose spec names it: the Nix-declared spec, every numbered generation, current, booted, every `^[0-9a-z]{32}-nixos-system-[^/]+$` directory in the store (excluding `.drv`), and their specialisations recursively;
- no `/var/lib/docker-image-gc/keep.d/*.refs` file names it;
- it is outside the newest 3 of every repository it belongs to (tags and digest-only pulls), is at least 2 days old, has no `:rollback` tag, is not the newest `prev-*`, and belongs to no protected Janus repository.

References use Docker normalization and ID-prefix resolution. `keep.d` accepts one `name[:tag]@sha256:<64 hex>` per line, with blank lines and `#` comments. Malformed or unreadable input fails closed. Every file is opened nonblocking, checked as a regular file on its expected device, and read with caps; keep.d symlinks are refused. Directories are listed with `scandir`. Caps include 200 generations, 500 distinct systems, 1,000,000 store entries, 5,000 other directory entries, 64 specs' MiB in total, 16 specs per system, 100,000 references, and 64 keep files of 64 KiB each. Container/image listings are capped at 4/16 MiB, each spec at 1 MiB, and `/proc/locks` at 1 MiB. An incomplete store copy or a system collected during a decision can fail the run; the next day retries.

**Release baseline (keep.d contract v2, canonical on OPS-327).** The release kit owns live and previous identity. Under `compose-csb1.lock` it writes `aeon-staged-<R>.refs` before pulling; at go-live it saves previous as `aeon-previous.pre-<R>`, writes previous := old live, writes live := R (each tmp + rename), then removes the staged file. Rollback restores both role files. Nothing is deleted, including build cache, unless `aeon-live.refs` and `aeon-previous.refs` exist, parse, are nonempty and differ, and live names every running AEON container's image. Bootstrap or a missing role file logs `release baseline not met`; exit 0. A malformed file is exit 2.

Every DELETE and the single final build-cache prune have their own fresh snapshot and plan. The snapshot starts before the first Engine request and must be at most 2 seconds old at the call. Three slow snapshots end the batch. IDs are validated and URL-quoted; DELETE uses `noprune=1`, without force or untagging. A 409 keeps the image. After images, `POST /build/prune` uses `all=1` and `until=48h`. Volumes are never touched.

The GC never orders activations. It never takes the switch-to-configuration lock. Before each snapshot and after its plan it observes the switch lock's device/inode in `/proc/locks` (holders and waiters); the final check also compares current and booted with the snapshot. A running switch or retarget releases the compose locks and retries after the cooldown. This is best effort.

**Accepted race (Desk 1e2974cf).** A switch or publication after the checks, a system arriving during the snapshot, or a custom-named system missed by every source at its own read can lose an old image. If a container fails after a switch because its image is missing, run the compose reconcile again (or `docker compose pull` for that stack). It re-pulls by tag/digest; a Nix-built image is loaded again from the store by its unit. There is no activation barrier, process-chain guard or nixpkgs re-audit procedure. Guard 7 alone checks that each toplevel is named `nixos-system-*`; fix its name or extend the store scan in the same change. T115 compares computed names with actual `toplevel.name`.

The GC takes only `compose-csb1.lock`, `compose-hausv.lock` and `compose-hausv-next.lock`, nonblocking, releasing all on any busy or partial acquisition. A GC-only `/run/lock/docker-image-gc.lock` excludes concurrent runs. Every run waits 45 seconds before its first compose attempt, and every release starts another 45-second cooldown. Busy/active for 300 seconds from the first detection skips the day. A batch budget is 10 seconds plus one capped processing step and one destructive call, approximately 45 seconds per hold when local storage does not stall. Every destructive call has a 30-second absolute deadline covering connect, send, HTTP status/headers and the complete body. GETs also have a watchdog. At 50 minutes the run finishes the current batch, exits 0 and logs `run budget used; continuing tomorrow`. It checks immediately after release and before attempts, and never sleeps a cooldown past that budget. The unit has a 1-hour start timeout and 180-second stop timeout. SIGTERM only sets a flag; the call in flight finishes or reaches its deadline. Output is buffered until every compose fd has closed.

**An unanswered destructive call may still execute later.** Exit 2 with `DELETE <Id> not answered in 30 s` (or `prune ...`) means dockerd stalled or the prune was large. Check `journalctl -u docker` before the next run. The GC closes the connection, gives back all locks and sends nothing more; dockerd may still remove the image after a concurrent pull attached a tag to it. The same uncertainty follows a broken connection, crash or SIGKILL. Reconcile/pull again. If the compose unit has exhausted 3 starts in 300 seconds, recover with `systemctl reset-failed compose-<stack>; systemctl start compose-<stack>`.

A full Engine Unix socket accept queue makes Linux `connect` fail at once with `EAGAIN`, reported as `DELETE <Id>: BlockingIOError: [Errno 11] Resource temporarily unavailable` (or `prune: ...`). This also exits 2 and releases the locks; it does not wait for the 30-second deadline. Check dockerd's health and connection load before the next run.

**Other lock users can time out (residual d).** With no other holder, the GC delays an acquisition by up to approximately 45 seconds. With other holders, the GC's share is at most 45 seconds plus the rest of that wait: for wait W and GC-held time G, `G <= 45 + (W - G)`. Every acquisition, including stop commands and TERM/EXIT handlers, has that bound separately; each wait uses the user's own time budget. Check what a failed unit left, then restart it:

- `hausv-backup-snapshot` is retired (HAUSV-918). Preserve its snapshot and any prior recovery directories. Do not restart the old application to satisfy that absent unit; only the retirement coordinator may perform the documented routing rollback.
- A failed canary stop can leave its container running or exited; restarting the unit recreates it.

Store-only protection can retain extra images until an operator collects the corresponding unrooted Nix systems. The summary reports extra systems, references, image count and bytes. Store GC is outside this automation.

| Exit | Meaning                                                                                                                                                                         |
| ---- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 0    | done, baseline not met, another run active, busy/switch for 300 s, or run budget used                                                                                           |
| 1    | SIGTERM without a Fatal                                                                                                                                                         |
| 2    | malformed input, cap, read/device error, Engine error (including full accept queue), destructive deadline, or batch ended before a single DELETE; takes precedence over SIGTERM |
| 64   | invalid CLI arguments                                                                                                                                                           |

```bash
# Dry run: any invocation outside systemd changes nothing and takes no locks.
sudo docker-image-gc
journalctl -u docker-image-gc --since -2d --no-pager
sudo systemctl start docker-image-gc
```

🔴 No manual prune of any kind on csb1. Only this GC's age-filtered build-cache prune is allowed. Image/system/volume prunes drop release images, stopped-container protection or data volumes that no running container mounts (for example `csb1_ppm_data`). For disk pressure, run the GC. To keep an otherwise eligible image, have the owning release kit add its digest to keep.d under the compose lock.

### View Logs

```bash
# Current boot
ssh mba@cs1.barta.cm -p 2222 "journalctl -b -e"

# Follow logs
ssh mba@cs1.barta.cm -p 2222 "journalctl -f"
```

---

## Web Interfaces

| Service    | URL                        | Auth                          |
| ---------- | -------------------------- | ----------------------------- |
| Paperless  | https://paperless.barta.cm | Paperless login               |
| Docmost    | https://docmost.barta.cm   | Docmost login                 |
| Excalidraw | https://draw.barta.cm      | Cloudflare Access (email OTP) |

### Excalidraw Access Management

Protected via **Cloudflare Zero Trust** → Access → Applications → `Excalidraw`.

- Auth method: One-time PIN (email)
- Policy: email allowlist (family + friends)
- To add/remove users: Cloudflare Zero Trust dashboard → Access → Applications → Excalidraw → Edit policy

---

## Services to Archive Post-Migration

### Hedgedoc ❌ DECOMMISSIONED

- **Status**: Will not be migrated
- **Volumes to archive**: `csb1_hedgedoc-app-uploads`, `csb1_hedgedoc-db-data`

---

## Related Documentation

- [csb1 README](../README.md) - Full server documentation
- [SECRETS.md](../secrets/SECRETS.md) - All credentials (gitignored)
- [DEPRECATED-RUNBOOK.md](../secrets/DEPRECATED-RUNBOOK.md) - Old runbook with inline secrets
- [csb0 Runbook](../../csb0/docs/RUNBOOK.md) - Smart home hub (dependency)
