# T19: Agenix Secret Management - Manual Test

> OPS-846: the agenix files and their rules (`secrets.nix`, `secrets-pq.nix`) live in the private repo `markus-barta/nixcfg-secrets`, at its root. Run `agenix` commands from that checkout (`just edit-secret NAME.age` does), commit and push there, then `just secrets-pin` in nixcfg.

Tests that agenix is properly configured and can decrypt secrets for DHCP static leases.

## Prerequisites

- SSH access to hsb8
- Agenix CLI installed on server
- `static-leases-hsb8.age` exists in the private nixcfg-secrets input and is wired into the running system

## Manual Test Procedure

### Step 1: Verify Agenix CLI is Available

```bash
ssh mba@192.168.1.100
which agenix
```

**Expected**: `/nix/store/.../bin/agenix` or similar path

### Step 2: Verify rage (encryption tool) is Available

```bash
ssh mba@192.168.1.100
which rage
```

**Expected**: `/nix/store/.../bin/rage` or similar path

### Step 3: Check Secrets Configuration

```bash
ssh mba@192.168.1.100
cd ~/nixcfg
cat hosts/hsb8/configuration.nix | grep -A 5 "age.secrets"
```

**Expected**: Configuration should reference `static-leases-hsb8.age`

### Step 4: Verify the Secret Is Wired into the Running System

OPS-846: the ciphertext lives in the private repo nixcfg-secrets, not in the nixcfg
checkout. The running system references it by store path:

```bash
ssh mba@192.168.1.100
grep -q -- "-static-leases-hsb8.age" /run/current-system/activate && echo "✅ Secret wired" || echo "❌ Secret not wired"
```

**Expected**: "✅ Secret wired"

### Step 5: Check Host Key in secrets.nix

The rules come from the host's locked private input (the host reads it with its own
read-only deploy key). The login shell is fish, so run bash:

```bash
ssh mba@192.168.1.100
bash -c 'd=$(nix eval --raw --no-update-lock-file ~/Code/nixcfg#commonArgs.secretsDir) && grep "hsb8 =" "$d/secrets.nix" -A 1'
```

**Expected**: Should show hsb8 host SSH key

### Step 6: Verify Secret is Decrypted at Runtime

```bash
ssh mba@192.168.1.100
test -f /run/agenix/static-leases-hsb8 && echo "✅ Secret decrypted" || echo "❌ Secret not decrypted"
```

**Expected**: "✅ Secret decrypted" (only if DHCP enabled and system activated)

### Step 7: Validate JSON Format (if decrypted)

```bash
ssh mba@192.168.1.100
if [ -f /run/agenix/static-leases-hsb8 ]; then
  cat /run/agenix/static-leases-hsb8 | jq empty && echo "✅ Valid JSON" || echo "❌ Invalid JSON"
fi
```

**Expected**: "✅ Valid JSON"

### Step 8: Count Static Leases

```bash
ssh mba@192.168.1.100
if [ -f /run/agenix/static-leases-hsb8 ]; then
  jq 'length' /run/agenix/static-leases-hsb8
fi
```

**Expected**: Should show number of static leases (e.g., 27)

## Expected Results

- ✅ Agenix CLI available on server
- ✅ rage encryption tool available
- ✅ Secret file exists in repository
- ✅ hsb8 host key configured in secrets.nix
- ✅ Secret decrypts properly (when DHCP enabled)
- ✅ JSON format is valid

## Troubleshooting

### Secret Not Decrypted

If `/run/agenix/static-leases-hsb8` doesn't exist:

1. Check if DHCP is enabled in configuration
2. Check if `useSecrets = true` in hokage config
3. Check systemd logs: `sudo journalctl -u agenix -n 50`
4. Verify host key matches: `cat /etc/ssh/ssh_host_rsa_key.pub`

### Invalid JSON

If JSON validation fails:

```bash
cd ~/Code/nixcfg-secrets   # OPS-846: the leases live in the private checkout
agenix -e static-leases-hsb8.age
# Fix JSON format, save; commit + push there, `just secrets-pin` in nixcfg, redeploy
```

### Permission Denied

If agenix can't decrypt:

1. Verify your SSH key is in `secrets.nix` (markus key)
2. Verify hsb8 host key is in `secrets.nix`
3. Check file ownership in the checkout: `ls -la ~/Code/nixcfg-secrets/static-leases-hsb8.age`

## Test Results Log

| Date | Manual | Auto | Notes |
| ---- | ------ | ---- | ----- |
|      |        | ⏳   |       |

## Notes

- Static leases stored encrypted in git (`nixcfg-secrets/static-leases-hsb8.age`)
- Dual-key encryption: Markus' SSH key + hsb8 host key
- Decrypted at boot by agenix to `/run/agenix/static-leases-hsb8`
- Format: `[{"mac": "AA:BB:CC:DD:EE:FF", "ip": "192.168.1.X", "hostname": "device"}]`
- Based on Pi-hole backup data from parents' network
- Contains ~27 static leases for critical devices (Orbi routers, Shelly switches, cameras, etc.)
