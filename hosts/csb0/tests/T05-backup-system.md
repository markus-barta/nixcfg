# T05: Backup System (csb0)

Test restic backup to Hetzner StorageBox.

> csb0 has its own repository (OPS-1100).

## Host Information

| Property     | Value                       |
| ------------ | --------------------------- |
| **Host**     | csb0                        |
| **Service**  | restic-cron-hetzner         |
| **Schedule** | Backup 01:30, Cleanup 03:15 |
| **Target**   | Hetzner StorageBox          |

## Prerequisites

- [ ] SSH access to csb0
- [ ] Hetzner StorageBox accessible

## Automated Tests

Run: `./T05-backup-system.sh`

## Test Procedures

### Test 1: Restic Container Running

**Command:** `docker ps --format "{{.Names}}" | grep restic`

**Expected:** Container found

### Test 2: Container Stable

**Command:** `docker inspect --format "{{.RestartCount}}" <container>`

**Expected:** < 5 restarts

### Test 3: Recent Backup Activity

**Command:** Check logs for backup/snapshot entries

**Expected:** Recent backup activity in logs

### Test 4: No Critical Errors

**Command:** Check logs for error/fatal

**Expected:** < 3 errors in recent logs

## What Gets Backed Up

```
✅ /var/lib/docker/volumes - Docker volumes
✅ /var/lib/joe-board - JoeDesk store
✅ /var/lib/csb0-docker - Cold pre-upgrade tarballs, status files
✅ /home - All Docker bind mounts
✅ /root - Root user data
✅ /etc - System configuration
❌ Exclusions: */cache/*, *.log*, /var/lib/joe-board/*.next
```

## Manual Verification

```bash
# List snapshots
docker exec csb0-restic-cron-hetzner-1 restic snapshots

# Check repository stats
docker exec csb0-restic-cron-hetzner-1 restic stats
```

## Test Results Summary

| Test | Description        | Status |
| ---- | ------------------ | ------ |
| T1   | Container Running  | ⏳     |
| T2   | Container Stable   | ⏳     |
| T3   | Recent Activity    | ⏳     |
| T4   | No Critical Errors | ⏳     |

## Notes

- csb0 cleans up its own repository at 03:15
