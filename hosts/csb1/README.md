# csb1 - Cloud Server Barta 1

**Status**: ✅ Running (Hokage + Uzumaki)
**Type**: Cloud Server (Netcup VPS 1000 G11)
**OS**: NixOS 26.05 (Warbler)
**Config**: External Hokage (`github:pbek/nixcfg`) + Uzumaki modules
**Primary Domain**: cs1.barta.cm
**Last Deploy**: 2025-12-06 (reboot verified ✅)

---

## Quick Reference

| Item              | Value                                                                                        |
| ----------------- | -------------------------------------------------------------------------------------------- |
| **Hostname**      | csb1                                                                                         |
| **Domain**        | cs1.barta.cm                                                                                 |
| **Dashboard**     | https://cs1.barta.cm/ (Zitadel-gated)                                                        |
| **Dashboard IPs** | Redirect to canonical HTTPS dashboard                                                        |
| **IP (v4)**       | 152.53.64.166                                                                                |
| **Tailscale**     | 100.64.0.4                                                                                   |
| **IP (v6)**       | 2a0a:4cc0:80:2d5:e8e8:c7ff:fe68:03c7                                                         |
| **SSH**           | `ssh -p 2222 mba@cs1.barta.cm` or `qc1`                                                      |
| **GitHub runner** | `csb1-hausv` retired 2026-11-25 (OPS-678); [rollback](docs/RUNBOOK.md#github-actions-runner) |
| **Provider**      | Netcup VPS 1000 G11                                                                          |
| **Location**      | Vienna (VIE)                                                                                 |
| **Server ID**     | 646294                                                                                       |
| **FQDN**          | v2202407214994279426.bestsrv.de                                                              |
| **Exposure**      | Internet-exposed (ports 80, 443, 2222)                                                       |

---

## Features

| ID  | Technical         | User-Friendly                         | Test |
| --- | ----------------- | ------------------------------------- | ---- |
| F00 | NixOS Base System | Stable foundation with generations    | T00  |
| F01 | Docker Services   | Container orchestration (15 services) | T01  |
| F04 | Traefik           | Reverse proxy with auto SSL           | T04  |
| F05 | Backup System     | Restic to Hetzner                     | T05  |
| F06 | SSH Access        | Hardened SSH on port 2222             | T06  |
| F07 | ZFS Storage       | Reliable storage with compression     | T07  |
| F08 | Paperless-ngx     | Document management                   | -    |
| F09 | Docmost           | Documentation wiki                    | -    |

---

## Folder Structure

```
hosts/csb1/
├── configuration.nix       # Main NixOS configuration (Hokage)
├── hardware-configuration.nix
├── disk-config.zfs.nix
├── README.md              # This file
│
├── docs/                  # 📚 Documentation
│   ├── MIGRATION-PLAN-HOKAGE.md
│   └── RUNBOOK.md
│
├── tests/                 # ✅ Repeatable health checks (T00-T07)
│   ├── T00-nixos-base.sh
│   ├── T01-docker-services.sh
│   ├── T04-traefik.sh
│   ├── T05-backup-system.sh
│   ├── T06-ssh-access.sh
│   └── T07-zfs-storage.sh
│
├── scripts/               # 🔧 Operational utilities
│   ├── netcup-api.sh      # API connectivity test
│   └── restart-safety.sh  # Pre-restart checklist
│
├── migrations/            # 📦 One-time migration scripts
│   └── 2025-11-hokage/    # ✅ Completed 2025-11-29
│
├── archive/               # 📂 Historical configurations
│   └── 2025-11-29-pre-hokage/  # Pre-migration backup
│
└── secrets/               # 🔒 Sensitive data (gitignored)
    ├── runbook-secrets.md # Emergency procedures & credentials
    └── netcup-api-refresh-token.txt
```

---

## Services (Docker)

| Service            | Domain                                  | Purpose                                                                                                            |
| ------------------ | --------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| barta-public       | barta.cm / www.barta.cm                 | Personal mailbridge homepage and privacy                                                                           |
| bytepoets-memorial | bytepoets.com / www.bytepoets.com       | Memorial page: BYTEPOETS logo, 2011–2026 (OPS-337)                                                                 |
| barta-pages        | barta.cm/&lt;word&gt;-&lt;name&gt;      | Single private pages (files in /var/lib/csb1-docker/barta-pages), encrypted, noindex (OPS-1152)                    |
| stichfest          | stichfest.barta.cm                      | Turns a picture into an embroidery file; behind Zitadel (role and address list), own update timer (STICH-2)        |
| workshop           | sd.barta.cm                             | A small tool for one person; behind Zitadel (role and subject id), image built outside, nightly copy (NIX-615)     |
| jhw22-wp           | jhw22-wp.hausv.org                      | Public WEG heat-pump page (content in /var/lib/csb1-docker/jhw22-wp), PIN only, noindex (OPS-343)                  |
| hausv-pause        | hausv-legacy.barta.cm / jhw22.hausv.org | Approved static retirement page, immutable Nix content, priority-1 fallback behind hausv-org (HAUSV-918 / OPS-675) |
| PAIMOS (ppm)       | pm.barta.cm                             | Project management (paimos v1.x)                                                                                   |
| Docmost            | docmost.barta.cm                        | Documentation/wiki                                                                                                 |
| Paperless-ngx      | paperless.barta.cm                      | Document management                                                                                                |
| Hedgedoc           | hdoc.barta.cm                           | Collaborative markdown                                                                                             |
| HostDash           | cs1.barta.cm                            | Zitadel-gated service dashboard                                                                                    |
| Traefik            | cs1.barta.cm/api                        | Reverse proxy & SSL                                                                                                |

All services run via Docker Compose with Traefik handling SSL (15 containers).

---

## Common Operations

### Health Check

```bash
# Run all health tests
cd hosts/csb1/tests
for f in T*.sh; do ./$f; done
```

### Update Configuration

```bash
ssh -p 2222 mba@cs1.barta.cm
cd ~/nixcfg
git pull
sudo nixos-rebuild switch --flake .#csb1
```

### Pre-Restart Safety

```bash
cd hosts/csb1/scripts
./restart-safety.sh
```

### Rollback

```bash
# Via SSH
sudo nixos-rebuild switch --rollback

# Via VNC (if SSH broken)
# 1. Netcup SCP → VNC Console
# 2. GRUB menu → Select previous generation
```

---

## Migration History

### Hokage + Uzumaki Migration (2025-12-06) ✅

Migrated to external Hokage + new Uzumaki pattern with StaSysMo.

| Milestone                   | Status |
| --------------------------- | ------ |
| External Hokage deployed    | ✅     |
| Uzumaki new pattern         | ✅     |
| StaSysMo monitoring enabled | ✅     |
| Static IP lockout fix       | ✅     |
| Reboot verified             | ✅     |

See `docs/MIGRATION-PLAN-HOKAGE.md` for incident report (2025-12-05).

---

## Backup

| Target          | Method | Content                |
| --------------- | ------ | ---------------------- |
| Hetzner Storage | restic | Docker volumes, config |

See `secrets/runbook-secrets.md` for credentials and restore procedures.

### Docmost, Paperless and ZITADEL (OPS-1056)

Each persistent `<app>-postgres-backup-snapshot.timer` runs a separate
PostgreSQL 16 dump before the 01:30 Restic job. Times are local to csb1.
The paths below are relative to `/var/lib/csb1-docker/`.

| Time  | Container           | Recovery point                                      |
| ----- | ------------------- | --------------------------------------------------- |
| 00:05 | csb1-docmost-db-1   | `docmost-postgres-backup-snapshot/docmost.dump`     |
| 00:20 | csb1-paperless-db-1 | `paperless-postgres-backup-snapshot/paperless.dump` |
| 00:35 | zitadel-postgres    | `zitadel-postgres-backup-snapshot/zitadel.dump`     |

The jobs use the container's local PostgreSQL role and database. Each has
12 minutes to run before the next slot. A nonempty `pg_dump -Fc` archive
must pass `pg_restore --list` before publication alongside `SNAPSHOT-CREATED-UTC`.
A failed dump or validation leaves the previous pair in place. Check the
service result and UTC marker for freshness even when Restic reports success.
Restic skips the five dump staging directories and still captures the raw
volumes. Exit 3 means a partial snapshot was saved. Check its contents.
If the backup fails, check the `restic-cron-hetzner` container log for
Restic's `Fatal:` and `error:` lines. Email and Pharos show summaries only.

**Restore order**

1. Keep application writers stopped. Restore the selected dump and marker
   from `/backup/var/lib/csb1-docker/` into a private work directory. Check
   the marker and list the archive with PostgreSQL 16 `pg_restore --list`.
2. Provision the original roles and empty databases on clean PostgreSQL
   volumes. Restore each archive with `pg_restore --exit-on-error` as its
   database owner. Do not overlay live PostgreSQL data files. Recover ZITADEL
   with its original master key and verify sign-in before starting SSO clients.
3. Before starting Docmost and Paperless, restore their files from the same
   Restic snapshot under `/backup/var/lib/docker/volumes/` (`csb1_docmost_data`,
   `csb1_paperless_data`, `csb1_paperless_media`, `csb1_paperless_consume`).
   Verify attachments and documents after startup. Files and databases are
   captured at different times, so reconcile any changes between them.

### PAIMOS AEON (AEON-73)

| Path                                                 | Content                                                                            | Schedule                                           |
| ---------------------------------------------------- | ---------------------------------------------------------------------------------- | -------------------------------------------------- |
| `/var/lib/csb1-docker/aeon-files`                    | Attachments (`AEON_FILES_DIR=/data/files`), 0750, distroless nonroot UID/GID 65532 | covered by the daily restic run (01:30)            |
| `/var/lib/csb1-docker/aeon-postgres-backup-snapshot` | Validated `pg_dump -Fc` of the aeon database plus `SNAPSHOT-CREATED-UTC`           | `aeon-postgres-backup-snapshot.timer`, 00:50 daily |

The dump has 14 minutes, ended inside the container, and waits at most 60 s for a table lock. If a run
fails or is stopped, the unit ends its own leftover session (`application_name` `aeon-postgres-backup-snapshot`)
and no other. `fleet-backup-watch` checks hourly and sends a Telegram alert when two checks in a row see a
failed run or a dump older than 26 hours (OPS-936).

Files and database are separate recovery points: restore the dump, then the files directory; `aeon files verify` reports referenced files that are missing or corrupt.

Caveat until AEON-557 ships (code audit AEON-545, finding S1-001): the inventory behind `aeon files verify` only knows attachment rows. It cannot see avatars (`personal_profiles`), quote confirmation PDFs (`quote_confirmation_receipts`) or quote document profile assets, so a clean result does **not** prove those files are present. Never run `aeon files gc --apply` on csb1 (or any instance) until AEON-557 ships: it would delete exactly those files once they are 7+ days old. Nothing schedules the GC; do not add a timer for it.

---

## Network

### Static IP Configuration

| Setting        | Value                 |
| -------------- | --------------------- |
| **IP Address** | `152.53.64.166/24`    |
| **Gateway**    | `152.53.64.1`         |
| **DNS**        | `8.8.8.8`, `8.8.4.4`  |
| **Interface**  | `ens3` (NM unmanaged) |

### SSH (Hardened)

- Port: **2222** (not 22)
- Password auth: **tailnet only** for `sos` and `mba` (OPS-1090). See [Emergency login `sos`](docs/RUNBOOK.md#emergency-login-sos-ops-1090).
- Root login: **disabled**
- Key auth: Primary method from anywhere (mba + hsb1/miniserver24)

### Firewall

| Port | Service         | Access     |
| ---- | --------------- | ---------- |
| 2222 | SSH             | Open       |
| 80   | HTTP (redirect) | Open       |
| 443  | HTTPS (Traefik) | Open       |
| 22   | SSH (standard)  | **Closed** |

---

## Related

- **csb0**: Node-RED, MQTT broker
- **hsb1**: Monitors csb0/csb1 via Netcup API (daily at 19:00)

---

## Emergency

See `secrets/runbook-secrets.md` for:

- VNC console access
- Netcup API commands
- Recovery procedures
- Backup restore
- All credentials

---

## SSH Fingerprints

```
ED25519: SHA256:XdDgST6kJOAsTOiiBCe04sEK5KbX1qDeS9DkeGAUa5s
RSA:     SHA256:FZiajhINn73JIXq5gCFWBdQLlwvPzLbHCyWcv5mdkJ4
ECDSA:   SHA256:U/94/tD0laaeI48MaxA0wqGE1LHq6OlBE3WH8jYN5OM
```

## HostDash runtime status (OPS-775)

`hostdash-status.timer` refreshes same-origin `/status/status.json` every minute. It
reports Docker containers and the configured systemd units, plus a `pharosd` HTTP probe
at `http://127.0.0.1:8088/healthz`. The existing Zitadel board authentication also protects
this status path.

The board mounts `/var/lib/hostdash-status:/srv/hostdash-status:ro` outside the
immutable app root and the shared `/etc/hostdash-nginx.conf` as nginx `default.conf`;
its `/status/` alias serves JSON with `Cache-Control: no-store`.
