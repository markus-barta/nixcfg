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
║ • PAIMOS (PM): https://pm.barta.cm                         ║
║ • Paperless:   https://paperless.barta.cm                  ║
║ • Docmost:     https://docmost.barta.cm                    ║
║ • Excalidraw:  https://draw.barta.cm                       ║
╠════════════════════════════════════════════════════════════╣
║ ⚠️  CRITICAL DEPENDENCIES                                  ║
║ • Cleanup → Managed by csb0 (not here!)                    ║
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
| csb1-restic-cron-hetzner-1  | Backup (cleanup on csb0!)                                     |
| csb1-smtp-1                 | Mail relay                                                    |
| csb1-excalidraw-1           | Whiteboard (draw.barta.cm)                                    |
| ppm                         | PAIMOS PM (pm.barta.cm)                                       |
| minio                       | S3 for ppm attachments                                        |
| paimos-www                  | Idle caddy; Traefik off, pending separate retirement          |
| inspr-www                   | inspr.at family edge + paimos.com (caddy)                     |
| inspr-auth                  | OIDC session backend (inspr.at/{enter,login,welcome,logout})  |
| zitadel                     | 🔴 Identity provider (auth.inspr.at)                          |
| zitadel-postgres            | 🔴 IdP database (volume inspr-at_zitadel_postgres_data)       |

`inspr-www` also serves `paimos.com` and `www.paimos.com` (Cloudflare-proxied). The `paimos` TLS router retains `cloudflarewarp@file` and `paimos-www-redirect@docker` for the permanent www-to-apex redirect, and uses the shared `inspr-sites` service. Both hosts join `inspr-sites-http` for permanent HTTP-to-HTTPS upgrades. `paimos-www` remains idle with `traefik.enable=false` and no HTTP router, middleware, or service labels, pending retirement in a separate ticket (INSPR-572).

`inspr-www` mounts `/home/mba/docker/inspr-at/media:/srv/media:ro`; tmpfiles creates the host directory as `0755 mba:users`. The inspr-site-owned Caddyfile serves `media.inspr.at` from `/srv/media` once inspr-site's INSPR-572 release deploys; until then Caddy answers 404. This hostname is DNS-only; its Traefik router omits `cloudflarewarp` and limits in-flight requests to 16 per source IP using an explicit `ipStrategy` with depth 0: the connection address, which Docker port forwarding preserves. Viewers behind a shared NAT/CGNAT share one bucket (about 8 concurrent viewers). Excess requests receive an immediate 429, with no `Retry-After` and no queueing.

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
service including Traefik, Janus and the IdP. Reconcile a single service:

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
re-encrypt both `.age` files together so the hash matches the token, merge, switch csb1,
then recreate `pharosd` with the first command from `compose-csb1-start` plus
`--force-recreate --no-deps pharosd`, because compose sees no change. Activate Home
Manager on mbp2607 and check that the CLI authenticates and a wrong token gets 401.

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
- **Rollback:** once a beacon has measured a CalVer3 container, Pharos 1 refuses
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

### Janus shutdown and local Pharos beacon auth (OPS-514)

OPS-514 supersedes the OPS-280 runtime state below. Pharos uses
`PHAROS_BEACON_TOKEN_MODE=local`, requires a bearer token, and explicitly
disables local registration. It verifies the existing host hash in
`pharos_data`; it no longer mounts Janus hash/provider projections, managed
setup credentials or managed-service declarations. OIDC remains configured.
Pharos 2 removed alerts, nixcfg dispatch and the hsb8 manifest.

The `janus`, `janus-placeholder`, `janus-engine-staged`,
`janus-managed-transactiond` and `janus-managed-canary` Compose services are
retained under `janus-retired`. Janus restore, host agent, canary, central seed
and transaction daemon units are disabled, as are the managed declaration
publisher and Pharos provisioning/retirement executors and their timers.
Host removal dispatch and its workflow job are disabled to protect the only
active copy of beacon hashes. Volumes, custody directories, encrypted files
and agenix declarations remain available for rollback.

Routing is deliberately unchanged, including the private-source assertions:
`vault.barta.cm` and `flow.inspr.at/janus` reach an unavailable upstream (502
after any existing redirects). `janus.inspr.at` remains the separate product
site served by `inspr-www`. Both app Flow readers remain inactive; the shared
Flow edge remains active for its other applications.

Before an attended switch, verify there is no active provisioning, removal or
retirement job, and record a private backup/restore path for `pharos_data`.
Verify matching hashes exist for csb0, csb1, hsb0, hsb1, hsb8 and hsb9 without
printing credential values. Losing this store or restoring stale hashes
breaks beacon authentication; new enrollment and rotation need the separate
PHAROS-336 lifecycle work.

After the approved deployment, check `docker ps` and explicitly stop any
remaining Janus containers with `docker stop` using those exact five names
(select only containers that exist). An inactive Compose profile does not
stop an existing container; `removeOrphans` remains false. Verify the old
transactiond/canary units ran their stop commands, every retired unit/timer is
inactive, and a second normal stack reconciliation leaves Janus stopped.
Do not remove containers or volumes. Check Pharos readiness, reports from all
six hosts, 401 for missing/wrong/unknown-host tokens, 410 for registration,
normal OIDC/alerts, accepted Janus route failures and the working product site.

hsb8 is unchanged. Its action agent authenticates through the local beacon
hash, but Pharos's Janus action-readiness gate returns false in local mode:
new Janus-guarded actions are unavailable. Authentication alone does not
prove guarded delivery works; resolve queued work before cutover.

Rollback is an attended reversal of OPS-514: restore the prior configuration,
switch csb1, explicitly restart only the previously active retained Janus
containers/units, and verify projections before returning Pharos to Janus
mode. Keep the existing data; do not reset the store or re-enrol hosts.

### Janus v1 retirement (OPS-280, historical)

The `janus` service is retained under the `janus-retired` Compose profile with
`restart = "no"`. Normal boot, switch and weekly reconciliation skip it.
Its image, volumes, environment and secret mounts remain available for rollback.

`janus-placeholder` serves the repository's `docker/janus-placeholder/` files
read-only at `10.253.253.6:8080` on `csb1_shared-flow`. The shared routing-edge
Janus upstream points there, covering the existing `vault.barta.cm` routes
and `flow.inspr.at/janus`; browser redirects and router priorities remain intact.
Every public page returns 503 with `Retry-After: 86400`, `Cache-Control: no-store`
and `X-Robots-Tag: noindex`. `/internal` and `/internal/*`, including their
`/janus`-prefixed forms after legacy routing, return empty 204 responses so
the managed host agent stays idle and quiet. Enrollment, token rotation and
the Hetzner token link show the placeholder while Janus is being rebuilt.

Before switching, check Uptime Kuma on hsb0/csb0 for `vault.barta.cm` monitors
and pause any. After the reviewed change is merged, switch csb1 and then
`docker stop janus`; retain the container. Verify the page through both public
origins, 204 from an authorized private host-agent request, quiet host-agent
journal, healthy Pharos/transactiond and Janus still stopped after a second
`compose-csb1` reconcile. Transactiond may restart briefly during the switch.
Public internal routes retain their existing access denial.

The staged engine, managed pipeline, Pharos environment, data volumes, eight
csb1 Janus secrets, `janusFlowHost` and `janus.inspr.at` remain unchanged.
Rollback: revert the OPS-280 change, switch csb1, then `docker start janus`.
No data restore is needed. The HostDash stopped-container card is a follow-up.

### Janus Staged Engine Smoke

After OPS-514 the staged engine uses the `janus-retired` profile and remains
outside normal reconciliation and Traefik. The commands below are retained
manual smoke/rollback tools, not part of the active production pipeline. Its
non-prod smoke uses the signed digest-pinned engine image, Docker-volume
non-prod age material, a non-prod metadata overlay, and a permit-bound
`janusd-use run` launched through the staged compose service; no production secret
or host SSH key is used.
The staged image pin in `hosts/csb1/docker/compose-spec.nix` is the source of
truth; do not duplicate its release or digest here. (`just janus-engine-up`
uses the rendered /etc closure file since NIX-361; NIX-338 is closed.)

```bash
cd ~/Code/nixcfg
just janus-engine-pin-check
just janus-engine-smoke
```

Expected evidence:

```text
value_returned=false output=suppressed permit_consumed=true
```

`just janus-engine-pin-check` is read-only and also runs in GitHub Actions on a
daily schedule plus relevant pin/workflow changes (OPS-452). It requires Nix,
Python 3.9+ and Cosign 3.0.6 (installed by the workflow), plus the existing
`JANUS_ENGINE_GITHUB_TOKEN` read token for private release metadata.

The checker always uses the repository's `compose-spec.nix` and fixed Janus
image/release repositories; environment variables cannot override those inputs.
The placeholder must retain its read-only repository bind, with no additional
mount shadowing the placeholder directory or its Caddyfile.

The check evaluates only local Compose/Flow metadata, without a NixOS build or
private flake fetch. It asserts the retired `janus` profile and disabled restart,
the retired read-only placeholder and retained routing, and the retired isolated
staged engine. The retained Pharos renderer/retirement tooling references the
staged pin; its production executors are disabled. Transactiond retains its
separate pin, environment digest and verified admission
receipt. Neither pin must track the newest upstream release. For each retained
pin the check requires its exact published stable release, the actual
`rust-engine-sbom.spdx.json` release asset, the matching GHCR tag and manifest
bytes, and a Cosign signature from `rust.yml` at that exact tag with GitHub's
OIDC issuer. Missing evidence, failed verification and configuration drift fail
closed; `--quiet` suppresses successful output only.

The former check required a digest in an SBOM asset filename even though the
retained release workflows publish a fixed filename, then compared the retained
staged pin with the newest release. Neither condition described the retained
deployment. This check does not attest live container state or HTTP responses;
keep the retirement live-verification procedure above and the existing release
admission/provenance gates. Contract fixtures run with Bash 5 via
`bash tests/T112-janus-engine-pin-check.sh` in the required check suite.

To keep a staged Rust engine instance running internally after the smoke:

```bash
just janus-engine-up
just janus-engine-status
```

The running container is profile-gated, networkless (`network_mode: none`), not
on Traefik, and still uses only the non-prod smoke volumes. It is an MCP stdio
process with a Docker healthcheck, not the public `vault.barta.cm` route. Stop
it with `just janus-engine-down`.

To prove a local MCP client path into the running staged container:

```bash
just janus-engine-mcp-smoke
```

This uses `docker exec -i janus-engine-staged janus-warden` over MCP stdio and
checks `initialize`, `tools/list`, `health`, and `list_secrets` without exposing
values or adding a network listener.

To prove the negative side of that boundary:

```bash
just janus-engine-mcp-negative-smoke
```

This uses the same local MCP stdio path and verifies that raw resolve/reveal
tools are not advertised, raw `JANUS_SMOKE` names are denied, caller-supplied
destination/executor/TTL overrides are denied, and no negative response exposes
a value or permit id.

To prove the approved-use execution boundary rejects bad permits:

```bash
just janus-engine-run-negative-smoke
```

This issues real non-prod permits through Warden, then uses `janusd-use run` to
verify malformed and unknown permit ids, consumed permit reuse, wrong executor,
wrong destination, expired permit metadata, and unreviewed command args all
fail without secret-bearing command output.

To run the current staged engine assurance gate:

```bash
just janus-engine-assurance
```

This primes the non-prod smoke state once, keeps `janus-engine-staged` running,
then runs the current value-free boundary matrix:

| Boundary                        | Evidence                                                                                                           |
| ------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| Permit-bound positive execution | `janus-engine-smoke` proves one reviewed `request_use` + `janusd-use run` path, suppressed output, consumed permit |
| Local MCP client path           | `mcp-exec-smoke.sh` proves `initialize`, exact `tools/list`, `health`, and `list_secrets` stay value-free          |
| MCP default-deny boundary       | `mcp-negative-smoke.sh` proves raw resolve/reveal, raw names, and caller policy overrides are denied               |
| Approved-use execution boundary | `run-negative-smoke.sh` proves malformed, unknown, reused, wrong-bound, expired, and unreviewed permits fail       |

### Janus Production Role Authorization

The continuously running staged engine and every production Pharos credential
or lifecycle subprocess use `JANUS_ROLE_AUTHORIZATION_MODE=enforced`.
Their different scopes have separate private durable registries under
`/var/lib/janus-role-authorization-csb1/{staged,production}`. NixOS owns the
directories, binding registries, and value-free audit files at modes
`0700`/`0600`; do not edit their contents by hand. Each posture keeps role-admin
decisions in `audit.jsonl` and the potentially long-running Warden sink in
`warden-audit.jsonl`. The split preserves each hash chain's exclusive writer
while keeping status and renewal available. One-off non-production renderer
fixtures remain isolated and explicitly unsafe.

After deploying a release that adds the first-binding bootstrap, initialize an
empty production registry exactly once:

```bash
cd ~/Code/nixcfg
just janus-role-bootstrap
just janus-role-status
```

The first command bootstraps each empty scope separately. Each requires the
explicit one-shot acknowledgement internally, mints a 15-minute
`unsafe_bootstrap` `security_admin`, switches to a reviewed admin, revokes the
bootstrap grant, and proves an unbound actor is denied. Production receives
six reviewed one-year bindings under `NIX-345`; staged receives three. Expected
terminal evidence is:

```text
janus_role_bootstrap=ready posture=production source_reference=NIX-345 value_returned=false
janus_role_bootstrap=ready posture=staged source_reference=NIX-345 value_returned=false
```

`just janus-role-status` must then show one revoked `unsafe_bootstrap` row in
each scope, six active production `local_reviewed` rows, and three active staged
rows. Two reviewed security-admin identities per scope let each renew the other
without bypassing the self-grant rule. The command is value-free. If bootstrap
stops after the reviewed security-admin binding was written, do not empty the
registry or rerun it blindly: use that reviewed admin identity to finish the
remaining grants, then revoke the bootstrap binding.

Rollback is the reviewed previous engine pin plus the previous explicit
`unsafe_disabled_dev` production arguments. Keep the role directory intact
during rollback so evidence and reviewed bindings survive; the old posture
ignores them. Never remove binding state merely to make authorization pass.

### Pharos Janus Generation Cutover

Deploy a new Janus producer before restarting a Pharos release that consumes a
new sidecar schema. Janus keeps its complete output private. The production
renderer validates the immutable generation, copies only that value-free
generation into the dedicated Pharos projection, and atomically advances the
projection's `current` pointer. It then proves the projection is readable as
the exact non-root identity declared by the `pharosd` Compose service. Its
success output is value-free.

After the reviewed nixcfg change is merged and `just switch` has completed on
csb1, run the cutover in this order:

```bash
cd ~/Code/nixcfg
just janus-engine-pin-check
cd hosts/csb1/docker
docker compose pull pharosd pharos-beacon
cd ../../..
just janus-pharos-production-seed-projection
cd hosts/csb1/docker
docker compose up -d --no-deps --force-recreate pharosd
cd ../../..
just janus-pharos-production-render
cd hosts/csb1/docker
docker compose ps pharosd pharos-beacon
curl -fsS http://100.64.0.4:8088/healthz
```

The render recipe deliberately crosses the root privilege boundary with
`sudo`: the NixOS-owned identity custody root and its parent remain
`0700:65532:65532`, so an `mba` shell must not inspect or relax them directly.
Run the documented `just` recipe from the operator checkout; do not invoke the
renderer script directly or change the custody-root permissions. A missing
root and an intact but non-traversable root are reported as distinct failures.

The seed step is the no-downtime migration from the legacy shared-volume mount:
it copies the already-reviewed current generation into the isolated projection
without changing the private producer volume. On a new installation with no
existing generation, run the production render before starting `pharosd`.

Do not recreate `pharosd` if the production render fails. The existing
consumer projection and running Pharos container remain the rollback boundary.
If a recreated container fails its health check, restore the previous reviewed
image pins in Git, merge and pull that rollback, render with the matching Janus
profile, and recreate the two Pharos services again. Never edit the compose
file, private Janus output, or projected generation directly on csb1.

### Pharos Hetzner Provider Credential Handoff

Pharos consumes the Hetzner project token only from the isolated external
volume `janus_pharos_production_provider_out`. The agenix enrollment source is
root-only and is never mounted into `pharosd`; the reviewed importer extracts
the one expected key as data, re-encrypts it into the Janus age store, consumes
one provider-only permit with networking disabled, and restores the rendered
file to the exact non-root identity declared by `pharosd` with mode `0600`.
The provider volume and value-free hash projection are mounted independently;
`pharosd` never mounts Janus's private producer volume.

Enrollment is an attended human step. From the workstation, edit
`nixcfg-secrets/csb1-hetzner-cloud-provider-env.age` with agenix and enter exactly one
`PHAROS_HCLOUD_API_TOKEN=...` assignment. Never paste the value into a shell
argument, agent chat, PPM, Git plaintext, or command output. After the encrypted
artifact is reviewed and deployed with `just switch`, run on csb1:

```bash
cd ~/Code/nixcfg
sudo bash hosts/csb1/docker/janus/pharos-production/import-agenix-hetzner-provider.sh
cd hosts/csb1/docker
docker compose up -d --no-deps pharosd
```

Expected value-free evidence includes `value_returned=false`,
`hash_format=none`, `mode=600`, and `permits_consumed=true`. The one-time
`pharosd` recreation installs the isolated nested volume mount; later
credential re-renders are read per operation and need no restart.

OPS-921 (2026-12-16) retired the executor identity and its agenix secret; the
steps below need a new identity and Hetzner key registration first.

Managed creation is activated only after the dedicated executor identity is
deployed root-only, its derived public key exactly matches the
`pharos-csb1-executor` key selected in the attended Hetzner project, and the
three reviewed gates agree:

- `inspr.pharosProvisioningExecutor.enable = true`
- `PHAROS_PROVISIONING_EXECUTOR_READY=1`
- `PHAROS_HCLOUD_EXECUTE=1`

Deploy the host executor before exposing managed creation in `pharosd`. From a
clean `main` checkout at the reviewed remote revision on csb1:

```bash
bash -c '
set -euo pipefail
cd ~/Code/nixcfg
pharos_container_before=$(docker inspect --format "{{.Id}}" pharosd)
just switch
pharos_container_after=$(docker inspect --format "{{.Id}}" pharosd)
if [ "$pharos_container_before" != "$pharos_container_after" ]; then
  printf "pharosd was unexpectedly recreated during just switch; stop here\n" >&2
  exit 1
fi
systemctl is-enabled pharos-provisioning-executor.timer
systemctl is-active pharos-provisioning-executor.timer
sudo systemctl start pharos-provisioning-executor.service
systemctl show pharos-provisioning-executor.service \
  --property=ConditionResult --property=Result --property=ExecMainStatus --no-pager
cd hosts/csb1/docker
docker compose up -d --no-deps --force-recreate pharosd
curl --fail --silent --show-error http://127.0.0.1:8088/readyz >/dev/null
'
```

The container identity comparison is a mandatory guard: the NixOS switch must
not recreate `pharosd` before the executor check. Both timer checks must
succeed and the pre-activation one-shot service must report `Result=success`
and `ExecMainStatus=0`, with `ConditionResult=yes`, before recreating
`pharosd`. Because the still-running Pharos instance has managed creation
disabled, this poll cannot claim paid work; it validates the executor's local
runtime conditions and safe deferral path. The readiness request must then
return success. Do not inspect secret files, process environments, or raw
request output.

Each claimed bootstrap lease lasts two hours. The executor admits only a
bounded future lease, caps `nixos-anywhere` at 110 minutes, and shortens that
timeout when necessary so at least five minutes remain for verification and
result reporting. A lease that cannot preserve this reserve fails closed
before installation starts; do not extend a lease or replay a pending result
by hand.

After deployment, open the Pharos Hetzner connection and run **Test
connection** once. This is an authenticated read-only catalog refresh and must
show the dedicated executor key, selected firewall, and location as ready.
Opening the server assistant and reviewing a plan do not mutate the provider.
Stop before the final create confirmation: the first paid server remains a
separate attended PHAROS-146 action after its exact server type, location,
image, and displayed price are reviewed.

If the timer, readiness request, or no-job executor check fails, do not attempt
server creation. Restore all three gates to their disabled values in one
reviewed rollback, and restore the corresponding disabled-state assertions in
T06 and T28 so the rollback remains CI-green. After pulling that rollback on
csb1, recreate `pharosd` first so `PHAROS_HCLOUD_EXECUTE=0` removes the
paid-provider capability, verify its readiness, and only then run `just switch`
to disable the executor timer.

To validate Pharos credential retirement without touching production material:

```bash
just janus-pharos-retirement-smoke
```

The smoke uses one retiring host and one active peer in isolated volumes and
authority state. It must prove a destroyed metadata pre-state, complete
retirement, idempotent retirement replay, `metadata_detached=true` on the first
detach and `metadata_detached=false` on replay, a readable metadata file without
the retired binding, and a real one-host render that retains only the active
peer. Provider material must remain unchanged, and every result must report
`value_returned=false` and `provider_deleted=false`.

Production retirement is target-local and derives its disposition from the
reviewed `retired-hosts.json` entry. The checkout must be clean `main` at the
reviewed remote revision. Reconcile first; apply only after the corresponding
host-removal proposal is merged and deployed:

```bash
just janus-pharos-retirement-reconcile <host>
just janus-pharos-retirement-apply <host>
```

Only after apply reports `state=complete`, merge the reviewed contract change
that removes the host from Secretspec and the active render inventory while
retaining its value-free managed-env binding, retirement record, and tombstone.
Then detach the terminal metadata overlay:

```bash
just janus-pharos-retirement-detach-metadata <host>
```

Accept `state=complete metadata_detached=true value_returned=false
provider_deleted=false` on the first detach. A deliberate replay must return
the same complete/value-free posture with `metadata_detached=false`. Do not run
retirement apply again after metadata detachment: detach is terminal for that
host. Render production sidecars next and require the active-host count and
public generation to exclude the retired host before removing its retained
managed-env binding in a later reviewed cleanup.

In normal operation, `pharos-retirement-executor.timer` performs the apply on
csb1 after Pharos observes the reviewed declaration removal. It authenticates
with csb1's existing machine identity, rejects csb1 as a target, and persists
only a value-free result for retry if Pharos is temporarily unavailable. Check
its posture without exposing credentials:

```bash
systemctl status pharos-retirement-executor.timer
journalctl -u pharos-retirement-executor.service -n 30 --no-pager
```

Mutable lifecycle metadata, progress records, and tombstones live in dedicated
Janus Docker volumes. The encrypted provider artifact is retained. The renderer
excludes every reviewed retired host, so a later sidecar render cannot silently
recreate its runtime access.

### Managed-Service Secret CRUD Canary

The first production consumer is deliberately boring: one networkless canary,
one declared secret slot, and no reveal path. The browser can create, replace,
or remove the slot. Janus keeps central custody encrypted, delivers a
host-bound signed envelope, and the root-only host agent recreates only the
declared Compose service. The canary itself runs as uid `65534` with no
capabilities and proves that it loaded the current generation by comparing
hashes in private tmpfs; neither the hash nor the value is displayed in UI or
operator output.

Before any activation, upgrade, or recovery action:

```bash
cd ~/Code/nixcfg
just janus-managed-secret-readiness declarative
sudo just janus-managed-secret-readiness live
```

Both modes print stable reason codes and `value_returned=false`. Declarative
readiness verifies the exact release pins, catalog, declaration fingerprint,
closed host profile, Nix unit wiring, and container hardening. Live readiness
also verifies private file metadata, the admitted transaction daemon and Unix
socket, the active host restore/agent units, the Pharos host-token generation,
and the healthy canary.

Normal status checks:

```bash
systemctl status \
  janus-managed-central-seed.service \
  janus-managed-transactiond.service \
  janus-host-secret-restore.service \
  janus-managed-host-agent.service \
  janus-managed-canary.service
docker inspect --format \
  'name={{.Name}} state={{.State.Status}} health={{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' \
  janus-managed-transactiond janus-managed-canary
```

Do not inspect environment variables, print `/run/agenix` files, open the host
ciphertext cache, or copy the runtime file. The UI and readiness command are
the supported operator surfaces.

#### Janus or Pharos unavailable

An already-running service continues with its installed generation. The host
cache also permits reboot restore without central Janus, but no create,
replace, or remove operation may be started or declared successful. Leave the
cache, runtime file, outbox, and transaction journal untouched. Restore the
failed control plane, then rerun live readiness; the idempotent workers resume
the exact recorded phase.

#### Canary health failure

Do not repeatedly recreate the service by hand. A failed create stops without
claiming success. A failed replacement automatically restores the previous
encrypted generation and must prove that generation healthy. Check only the
value-free unit/container states and the Pharos operation reason code. If
automatic rollback cannot prove health, stop new operations and preserve the
transaction, host cache, and audit directories for review.

#### Stuck or interrupted operation

Stop new browser submissions. Confirm that the current catalog still contains
the exact host/service/slot/kind/source entry and that both control planes are
on the reviewed release. Never delete a `webtx_` journal or synthesize a
completion result. Restart `janus-managed-transactiond`, then the host agent,
and rerun live readiness. Startup reconciliation either resumes the exact
removal or rolls back an interrupted create/replace; an incompatible or stale
catalog fails closed.

#### Lost or retired host

Disable its agent token, mark the host retired declaratively, increase the
minimum revocation epoch, and add any known envelope reference to the revoked
set before deleting provider resources. Rotate every secret that host could
consume. Keep tombstones and audit evidence. Never reassign the old host ref,
SSH host key, cache, or agent token to a replacement host.

#### Signing key, Age identity, or agent-token compromise

Stop new operations and disable the host agent. Rotate the affected agenix
material through the normal reviewed Git flow. For a host-envelope signing-key
incident, remove the old verification key and raise the revocation epoch. For
an Age identity incident, generate a new identity/recipient and replace every
active secret through the UI. For an agent-token incident, rotate the token,
republish the Pharos Janus hash generation, and recreate Pharos before
re-enabling the agent. Rerun both readiness modes before resuming.

#### Release rollback and break glass

Rollback is a reviewed Nix generation or Git revert, never an on-host compose
edit. First confirm there is no nonterminal managed operation. Keep schema-v2
readers in place while any removal journal or tombstone exists. If a release
must be rolled back, pin its exact signed digest and matching admission receipt,
switch NixOS, recreate only `janus`, `pharosd`, and
`janus-managed-transactiond`, then run live readiness.

Break glass does not enable reveal. Its only supported outcome is restoring the
last healthy declared generation or leaving the canary stopped. Record the
reason and exact reviewed revision in PPM before resuming normal operations.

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

## Paimos external-stage activation (NIX-381 / PAI-810) — retired

**NIX-584:** this classic Paimos v1 adapter was never activated (`active = false`)
and is unwired. The host switch file was removed. Do not recreate it. The
procedure below is historical.

The Pharos owner adapter (PHAROS-206) and the Janus dependency reporter
(JANUS-441) were wired declaratively and landed **inert**.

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

Flow navigation and projection grant **no** delivery, provider or Janus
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

## Janus Flow host (NIX-481 / JANUS-458)

The Janus Flow adapter is declarative and initially inert. The single switch
and bindings live in `hosts/csb1/janus-flow-host.nix`; `active = false` and an
empty binding list mean the rendered Compose service has no
`JANUS_FLOW_CONFIG_FILE`, Flow mounts, credential, or config revision label.
The Flow adapter settings remain available for rollback; OPS-280 keeps the
Janus v1 container stopped behind the placeholder described above.

Janus parses and validates a configured Flow document during startup before it
checks `enabled`. Merely mounting an `enabled=false` document with no binding
would make the whole envelope fail startup. The inactive contract is absence.
When active, `janus-flow-host-config.service` publishes the exact
`inspr.janus.flow-host-config.v1` document atomically as a fresh mode-`0400`
inode below a mode-`0700` directory owned by the container uid `100`. Compose
binds that directory read-only, then overlays the dedicated API key as a
separate read-only inode. A config revision label forces Janus to recreate when
its startup-cached project authorization changes.

### Activation prerequisites

Activation is a separate reviewed change. Complete every item before changing
the switch:

1. Record the real Paimos `project_id` and, when supplied by Paimos, its exact
   `paimos:proj-...` project ref. Do not derive either from a label or
   organisation.
2. Record the exact authenticated Janus session subjects authorized for that
   project. The server compares `principal_refs` directly with the session
   subject. Use opaque non-email subjects only; never join identities by email.
3. Mint a dedicated least-privilege Paimos Flow API key. It must be 32-512
   printable ASCII bytes with no whitespace or trailing newline. Enrol it as a
   separate agenix secret at `/run/agenix/csb1-janus-flow-api-key`, owned by uid
   `100`, mode `0400`, link count `1`. Do not reuse a managed-setup, delivery,
   reporter, or Pharos credential.
4. If common-origin navigation is being activated, first approve the actual
   native route, OIDC callbacks, and public base paths. Only then set
   `paimosBrowserUrl`. This adapter does not set `JANUS_PUBLIC_BASE_PATH`, alter
   Traefik, or claim common-origin acceptance.
5. On csb1, inspect metadata only; never print the key:

   ```bash
   stat -c '%n %u %a %h %s' /run/agenix/csb1-janus-flow-api-key
   ```

   Expect uid `100`, mode `400`, link count `1`, and size `32` through `512`.

6. Add one reviewed binding and flip `active = true` in
   `hosts/csb1/janus-flow-host.nix`. Use the normal signed PR, protected checks,
   native NixOS build, managed switch, and authenticated live proof. Do not run
   raw Compose commands or hand-edit the host.

### Disable / rollback

Set `active = false`, use the normal review and managed switch path, and verify
the rendered Janus service again omits the Flow env, mounts, and revision label.
The unmounted runtime config may remain until reboot but has no process-visible
effect. Keep JANUS-458 open until the real configured projection, principal
scope, safe navigation, and chosen common-origin flow are proven live.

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
│     ├─ Try password SSH (see SECRETS.md)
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

1. With Markus's rotation approval recorded on OPS-365, use a clean,
   root-owned checkout of the private repo `markus-barta/nixcfg-secrets` on csb1
   (OPS-846: the agenix files and `secrets.nix` live at its root; clone it over
   the host's read-only deploy key, at the revision nixcfg pins). Run the
   following **on csb1**, as root from that checkout, in Bash with tracing disabled. Record the printed previous Git
   revision on the ticket as the rollback/old-token reference. The script
   decrypts only inside the process, generates 64 lowercase hex characters on
   the host without printing them, replaces exactly one unquoted token value,
   encrypts for exactly `secrets.nix`'s recipients, checks the round trip,
   and atomically replaces only this ciphertext. Unexpected line shape or
   concurrent changes fail closed; other ciphertexts remain untouched.

   ```bash
   set +x
   nix shell nixpkgs#python3 nixpkgs#age -c python3 - <<'PY'
   import json, os, pathlib, re, secrets, stat, subprocess, tempfile

   def run(argv, data=None):
       result = subprocess.run(argv, input=data, capture_output=True, check=False)
       if result.returncode:
           raise RuntimeError("rotation subprocess failed; output suppressed")
       return result.stdout

   def replace_token(plain):
       matches = list(re.finditer(rb"(?m)^ENTER_EDGE_TOKEN=([0-9a-f]{64})\r?$", plain))
       assignments = re.findall(rb"(?m)^[ \t]*(?:export[ \t]+)?ENTER_EDGE_TOKEN[ \t]*=", plain)
       if len(matches) != 1 or len(assignments) != 1:
           raise RuntimeError("expected exactly one unquoted 64-hex token line")
       match = matches[0]
       token = secrets.token_hex(32).encode("ascii")
       while token == match[1]:
           token = secrets.token_hex(32).encode("ascii")
       updated = plain[:match.start(1)] + token + plain[match.end(1):]
       assert re.fullmatch(rb"[0-9a-f]{64}", token)
       assert updated[:match.start(1)] == plain[:match.start(1)]
       assert updated[match.end(1):] == plain[match.end(1):]
       return updated

   os.umask(0o077)
   target = pathlib.Path("csb1-inspr-auth-env.age")
   assert os.geteuid() == 0 and target.is_file() and not target.is_symlink()
   assert not run(["git", "status", "--porcelain", "--", str(target)]).strip()
   previous = run(["git", "rev-parse", "HEAD"]).decode().strip()
   recipients = json.loads(run([
       "nix", "eval", "--offline", "--json", "--file", "secrets.nix",
       "--apply", 'secrets: secrets."csb1-inspr-auth-env.age".publicKeys',
   ]))
   assert recipients and len(recipients) == len(set(recipients))
   original = target.read_bytes()
   identity = ["age", "--decrypt", "--identity", "/etc/ssh/ssh_host_ed25519_key"]
   plain = run(identity, original)
   updated = replace_token(plain)
   encrypt = ["age", "--encrypt"]
   for recipient in recipients:
       encrypt.extend(["--recipient", recipient])
   ciphertext = run(encrypt, updated)
   assert run(identity, ciphertext) == updated
   assert target.read_bytes() == original
   mode = stat.S_IMODE(target.stat().st_mode)
   with tempfile.TemporaryDirectory(dir=target.parent, prefix=".ops365-") as staging:
       replacement = pathlib.Path(staging) / "ciphertext"
       with replacement.open("xb") as output:
           output.write(ciphertext)
           output.flush()
           os.fsync(output.fileno())
       os.chmod(replacement, mode)
       os.replace(replacement, target)
   print("previous_revision=" + previous)
   print("rotation=encrypted only_ENTER_EDGE_TOKEN_changed=true values_returned=false")
   PY
   ```

2. On csb1, run the recipient check with the required tools available:

   ```bash
   nix shell nixpkgs#python3 nixpkgs#age -c \
     bash tests/T47-agenix-recipient-integrity.sh
   ```

   This proves the actual age recipient stanzas equal the declared set
   (currently `markus ++ csb1`). Run T58 offline plus its `--online`
   Cloudflare-pin gate using the Python/PyYAML environment documented in
   `tests/README.md`. T47 reads ciphertext headers, not secret values; it is
   part of this separately approved OPS procedure. Stop on failure or a
   suspicious header-only ciphertext. Never globally rekey.

   Transfer **only ciphertext** from the root-owned csb1 checkout to a clean,
   mba-owned nixcfg-secrets worktree (the root checkout's key is read-only). Let
   `rotation_worktree` name that existing worktree; first confirm its owner,
   branch and clean status. As root, copy only the encrypted artifact:

   ```bash
   install -o mba -g users -m 0600 -- csb1-inspr-auth-env.age \
     "$rotation_worktree/csb1-inspr-auth-env.age"
   ```

   Verify the source/destination ciphertext SHA256 digests match. As mba in
   that worktree, inspect `git diff --stat`, `git diff` and `git status`, commit
   **only** `csb1-inspr-auth-env.age` and push it to nixcfg-secrets main (hosts
   consume nothing until nixcfg pins it). Then, in a nixcfg PR branch, run
   `just secrets-pin`, rerun T47 through the same Nix shell (it reads the newly
   pinned input), and open the PR; merge requires CI and the adversarial
   approval gate. No plaintext, decrypted
   file or root SSH identity is copied; the previous ciphertext remains in
   Git history. These are operator instructions, not builder authorization.

3. After merge, use the managed csb1 refresh/switch procedure. Agenix decrypts
   on **switch**, not container rebuild. The ciphertext is a restart trigger
   for both `inspr-edge-config.service` and `compose-csb1.service`; their
   Requires/After ordering renders the private fragment before reconciliation.
   The renderer publishes with `mv -f`, replacing the file with a new inode.
   An existing single-file bind mount can retain the previous inode even
   after file-provider watch events. The `ops.inspr-edge-inputs-sha256` label
   hashes that ciphertext and the edge renderer script, so Compose recreates
   Traefik when either changes, binding the new fragment before it loads
   configuration. Shared-flow renderer inputs have their own recreate label;
   csb1 no longer lists Traefik in `postRecreate` (OPS-338).
   Compose must recreate `inspr-auth` with the new env_file; a Docker restart
   alone retains its old environment. Confirm the renderer and reconcile
   units are active/successful and confirm the new `inspr-auth` start:

   ```bash
   systemctl show inspr-edge-config.service compose-csb1.service \
     -p ActiveState -p Result -p ActiveEnterTimestamp
   docker ps --filter 'name=^/inspr-auth$' --format '{{.Names}} {{.Status}}'
   ```

   Do not dump unit environments or logs containing runtime configuration.

4. Confirm file-provider reload and the running app generation with the
   value-free check below, as root on csb1 from step 1's nixcfg-secrets checkout
   (fetched to the pinned revision). Replace `<previous-revision>` with the
   nixcfg-secrets revision recorded in step 1. No SSO cookie or
   interactive prompt is used. The script compares SHA256 digests and lengths
   for the old ciphertext's token, the new agenix value, the runtime fragment,
   Traefik's loaded middleware from the **container-loopback API via docker
   exec**, and the running application's process environment inside one
   process. Only verdicts are emitted; API bodies and values remain in memory.

   ```bash
   nix shell nixpkgs#python3 nixpkgs#age -c python3 - <previous-revision> <<'PY'
   import hashlib, hmac, json, pathlib, re, subprocess, sys

   def run(argv, data=None):
       result = subprocess.run(argv, input=data, capture_output=True, check=False)
       if result.returncode:
           raise RuntimeError("verification subprocess failed; output suppressed")
       return result.stdout

   def token(plain):
       found = re.findall(rb"(?m)^ENTER_EDGE_TOKEN=([0-9a-f]{64})\r?$", plain)
       assert len(found) == 1
       return found[0]

   def same(left, right):
       return len(left) == len(right) and hmac.compare_digest(
           hashlib.sha256(left).digest(), hashlib.sha256(right).digest())

   try:
       old_ciphertext = run(["git", "show", sys.argv[1] + ":csb1-inspr-auth-env.age"])  # nixcfg-secrets revision
       old = token(run(["age", "--decrypt", "--identity",
                        "/etc/ssh/ssh_host_ed25519_key"], old_ciphertext))
       current = token(pathlib.Path("/run/agenix/csb1-inspr-auth-env").read_bytes())
       rendered = pathlib.Path("/run/inspr-edge/dynamic.yml").read_bytes()
       found = re.findall(rb'X-Inspr-Edge-Token: "([0-9a-f]{64})"', rendered)
       assert len(found) == 1 and same(found[0], current) and not same(old, current)
       pids = run(["docker", "top", "inspr-auth", "-eo", "pid"]).splitlines()[1:]
       assert len(pids) == 1
       pid = int(pids[0].strip())
       process = pathlib.Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
       app = [item.split(b"=", 1)[1] for item in process
              if item.startswith(b"ENTER_EDGE_TOKEN=")]
       assert len(app) == 1 and same(app[0], current) and not same(app[0], old)
       active = json.loads(run([
           "docker", "exec", "csb1-traefik-1", "busybox", "wget", "-qO-",
           "http://127.0.0.1:8099/api/http/middlewares/inspr-auth-edge-token@file",
       ]))
       assert active["status"] == "enabled" and active["provider"] == "file"
       loaded = active["headers"]["customRequestHeaders"]["X-Inspr-Edge-Token"].encode()
       assert same(loaded, current)
       print("renderer=ok file_provider_reload=ok app_generation=ok old_attestation=mismatched values_returned=false")
   except Exception:
       print("rotation_generation_check=failed values_returned=false", file=sys.stderr)
       raise SystemExit(1)
   PY
   ```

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
   behavior without publishing response bodies or credentials. Record only
   revisions, image digest, recipient/generation verdicts and status codes.

**Rollback:** restore the previous `.age` from the recorded Git revision in a
reviewed PR, pass T47 + CI, merge, then perform the managed csb1 switch again.
The same restart triggers restore both consumer generations. Rerun the reload,
app-generation and T58/T103 checks against the rollback generation. The
previous token generation returns with this rollback, so keep API containment
active, require Markus's decision and arrange a fresh rotation promptly.

### Shared Flow origin (NIX-501)

`hosts/csb1/shared-flow.nix` is the single active deployment selector for
`https://flow.inspr.at`. It serves Aithema at `/aithema`, Paimos at `/paimos`,
Pharos at `/pharos`, and the Janus placeholder at `/janus` (OPS-280).
`/` opens Aithema. Each running app verifies
its own Zitadel client/session; shared routing grants no execution authority.

Aithema initially uses the approved direct OpenRouter provider. Deploy its
separate `paimosHarness.enable` selector only after real CLI enrollment and
its protected conversation credential are verified. Existing email delivery
and application image pins are unchanged by this activation.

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

For the approved NIX-501 activation-test binding, the operator applies the
prepared structural update through agenix in an interactive terminal only
(never through a pipe, redirected stdin, or an agent shell). Agenix replaces
EDITOR with stdin copying outside a terminal, so the TTY guard is required:

```sh
test -t 0 && EDITOR="$PWD/scripts/nix501-paimos-provider-editor.sh" just edit-secret csb1-aithema-workspace-config.age
git -C "${NIXCFG_SECRETS:-$HOME/Code/nixcfg-secrets}" diff --stat -- csb1-aithema-workspace-config.age
```

Run from the reviewed candidate worktree. Before committing, verify the
ciphertext remains nonempty and its size change is plausible; an unexpectedly
small/header-only result must not be committed. This attended editor preserves the
OpenRouter entry/default, existing policy fields, and inherited project
providers. It adds only `paimos-codex-worker-1` and refuses a conflicting binding
or changed cost-policy prerequisite without printing the configuration.
Install the already-downloaded encrypted enrollment file separately as
`nixcfg-secrets/csb1-aithema-paimos-conversation-key.age`; its approved SHA256 is
`cdeb17fd2d006fba14387d9e24666ba5d1a0db403dcb461b950c38742eaee0b1`.
Its recipients are csb1 and the two current personal ed25519 keys, as declared
in `secrets.nix`. Do not rekey other files or add the legacy RSA key.
The projected credential is a regular file at
`/run/aithema-paimos-conversation-key`, outside agenix's rotating directory;
changing its encrypted source restarts Aithema to refresh LoadCredential.
Aithema's policy exposes this provider in its organization-wide selector;
Paimos enforces the grant's single-project boundary and rejects other project
references. Selectability is not authorization.
The enabled candidate must not merge or switch until both encrypted inputs
are present and required checks pass. Keep the Mac agentd generation unchanged
for this first conversation proof; the binding is generation-bound.

Traefik is pinned at v3.7.20 (OPS-1077: CVE-2026-137478, CVE-2026-147639). The shared compiler uses `web-secure`,
`public-http` ACME (HTTP challenge on `web`, port 80), and the existing file
provider. The renderer combines the compiler output and legacy compatibility
routes in `/run/inspr-shared-flow/dynamic.yml`. Keep the separate existing
`inspr-edge` auth fragment and token untouched. Legacy browser navigation
moves to the shared origin; existing machine API origins retain prefix-aware
compatibility and their original TLS names. Private internal paths remain
restricted to reviewed bridge callers.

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
switch record the previous system generation/source and confirm the four
OIDC callbacks, tenant membership, DNS target, and protected config. No browser
or provider success may be inferred from source validation alone.

Verify all four public prefixes, actual login/callback behavior, a real
Aithema provider response, and existing Paimos/Pharos/Janus machine endpoints.
Check Aithema/network/config services, Pharos and the Janus placeholder.
The retained Janus v1 readiness probe uses `/janus/readyz` and requires
`ready:true` when restored for rollback; the disabled selector retains the
image's root-path probe. During OPS-280 retirement, the placeholder returns
503 on readiness paths; its container healthcheck uses the empty 204 endpoint.
T74 checks the actual activated consumer and disabled-library behavior;
T48/T71/T76 retain inactive shared-origin adapter fixtures; T80/T81 cover
routing and the protected direct-provider/CLI boundary.

Rollback is a reviewed `active = false` change with matching production-state
test expectations, followed by the same normal switch. It restores legacy
public paths and disables the native workspace while preserving app state
and immutable image pins. Keep the previous Nix generation until live proof;
never downgrade an application or restore its database merely to undo this
routing change.

---

## Emergency Recovery

### Access Priority

1. **Primary**: SSH with key (`~/.ssh/id_rsa`)
2. **Backup**: SSH with mba password (see 1Password: "csb0 csb1 recovery")
3. **Emergency**: Netcup VNC console + mba password
4. **Recovery**: Netcup control panel access (with 2FA)

### Recovery Password

The `mba` user has a `hashedPassword` set in `configuration.nix` for emergency
VNC console access. Password stored in 1Password under "csb0 csb1 recovery".

### Network Configuration

Static IP `152.53.64.166/24` is configured declaratively in NixOS.
Gateway: `152.53.64.1` | DNS: `8.8.8.8`, `8.8.4.4`

### 🚨 Historical Incident: 2025-12-05 Network Loss

**Symptom:** Server became unreachable immediately after `nixos-rebuild switch`.
**Root Cause:** The configuration used NetworkManager (`networking.networkmanager.enable = true`) but did not define a static IP declaratively. On a fresh generation switch, the imperative connection profile was lost, and NetworkManager didn't know how to bring up the interface.
**Recovery:** Had to boot with `init=/bin/sh`, manually bring up `ens3` with `ip addr add` and `ip link set`, and then start `sshd -o UsePAM=no` to regain access and fix the configuration.
**Fix:** Always define static networking declaratively for servers (`networking.interfaces.ens3...`) and set a `hashedPassword` for the `mba` user for VNC console recovery.

### If SSH Fails

1. Login to Netcup SCP (https://www.servercontrolpanel.de/SCP)
2. Navigate to server, open VNC console
3. Login as `mba` with recovery password (see 1Password)

### VNC Console Recovery (Netcup)

⚠️ **Netcup VNC has German keyboard layout issues!**

**Keys that WORK:**

- Letters (a-z, A-Z), Numbers (0-9)
- Forward slash `/`, Period `.`, Spaces
- Dollar `$`, Parentheses `()`, Equals `=`, Underscore `_`
- Arrow keys, Tab completion (in bash, NOT busybox)

**Keys that DO NOT WORK:**

- Hyphen `-` (critical for commands!)
- Backslash `\`, Colon `:`, Pipe `|`

**If login prompt works** → Use mba password from 1Password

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

### ⚠️ Shared Repository with csb0

- Both servers backup to the same Hetzner repository
- Snapshots identified by hostname (csb0 vs csb1)
- **Cleanup managed by csb0** (runs at 03:15 AM daily)

### Schedule

| Task                  | Time                   | Container                              |
| --------------------- | ---------------------- | -------------------------------------- |
| HAUSV PostgreSQL dump | 01:10 AM daily         | `hausv-postgres-backup-snapshot.timer` |
| Backup                | 01:30 AM daily         | csb1-restic-cron-hetzner-1             |
| Cleanup               | N/A (done on csb0)     | -                                      |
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

### Aeon API Watch (aeon-watch, OPS-307)

`aeon-watch.timer` checks every 30 seconds, starting 120 seconds after boot.
Each run captures its start time once, then reads
`docker logs --since <window_start ISO> --until <run_start ISO> aeon`, where
`window_start` is 30 seconds before `run_start`, using the same interval constant
as the timer. Probe duration cannot shift these windows and count one short burst
in two checks. It pages after two consecutive bad checks and clears after two clean
checks: at least 3 API 5xx in a 30-second window, at least 10 total API requests
and at least a 10% error rate. These thresholds apply to each window separately.
Exclude `POST /api/github/webhook`, `GET /api/health` (all statuses), and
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
request-log, container or alert state resets that file and logs one value-free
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

```bash
systemctl status garage-bot-watch.timer --no-pager
sudo systemctl start garage-bot-watch.service
journalctl -u garage-bot-watch.service --since "1 hour ago" --no-pager
```

Recovery: the Node-RED flow has no message-age guard, so restarting it with
queued commands can replay stale gate-open requests. **Never restart
`csb0-nodered-1` before the queue reads 0.** The watcher only observes the queue;
it never consumes or drops updates.

On csb1, run this Python heredoc as root to discard the stale updates. It reads
`WATCHTOWER_NOTIFICATION_URL` from `/run/agenix/csb1-watchtower-env` in place,
keeps the credential in memory, calls `deleteWebhook?drop_pending_updates=true`,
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

try:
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
        and re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token)
    ):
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
confirm the bot answers and the watcher reports an empty queue.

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

🔴 No manual prune of any kind on csb1. Only this GC's age-filtered build-cache prune is allowed. Image/system/volume prunes drop Janus engine images, stopped-container protection or the unmounted Janus volumes that produce Pharos beacon tokens. For disk pressure, run the GC. To keep an otherwise eligible image, have the owning release kit add its digest to keep.d under the compose lock.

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
