# Runbook: hsb8 (Parents' Home Server)

**Host**: hsb8 (192.168.1.100)  
**Role**: DNS/DHCP (AdGuard Home) + Home Automation at parents' home  
**Location**: ww87 (parents' home) - currently configured for this location  
**Criticality**: MEDIUM - Parents' network infrastructure  
**Owner**: Gerhard (gb) - primary admin when Markus is unavailable

---

## Hybrid age identity (OPS-841 / OPS-898)

Activation creates this host's ML-KEM-768 + X25519 identity at
`/etc/age/pq-identity.txt` (root:root, 0400), public recipient at
`/etc/age/pq-recipient.txt` (0444), and validated agenix copy at
`/run/age-pq/identity.txt`. Future hybrid files also name csb1's recipient for
recovery. No secret uses this identity yet; keep its private file on this host.

## AdGuard admin rotation (OPS-372)

Desk decision `aafbeaa2` is answered (option 1). OPS runs this procedure under that decision. Keep
both hosts in one reviewed PR; merge only with both users ciphertexts provisioned,
T105/T47 green, and independent approval recorded. Missing either host's users
ciphertext fails evaluation on both hosts. Never switch a preparation branch,
print credentials or verifiers, globally rekey, or rewrite Git history.

### Back up both hosts before generation or switching

Keep a live root session to each host open **by IP or tailnet IP** throughout
cutover. DNS names may stop resolving if AdGuard fails. On each host, from the
repo root, run as root:

```bash
sudo nix-shell -p python3 --run 'python3 -' <<'PYBACKUP'
import datetime, os, pathlib, shutil, subprocess, sys
os.umask(0o077)
try:
    backup = pathlib.Path('/var/backups/ops372') / datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup.mkdir(parents=True, mode=0o700)
    backup.parent.chmod(0o700)
    (backup / 'generation').write_text(os.readlink('/run/current-system') + '\n')
    generations = subprocess.run(['nix-env', '--list-generations', '--profile', '/nix/var/nix/profiles/system'], check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
    (backup / 'generations').write_bytes(generations)
    for name in ('AdGuardHome.yaml', 'data/leases.json'):
        target = backup / pathlib.Path(name).name
        shutil.copyfile(pathlib.Path('/var/lib/private/AdGuardHome') / name, target)
        target.chmod(0o600)
    for name in ('generation', 'generations'):
        (backup / name).chmod(0o600)
except Exception:
    sys.exit('Backup failed; do not proceed.')
print('backup complete')
PYBACKUP
```

Do not display backup contents: they include runtime verifiers and lease data.
Keep the previous encrypted users files and their reviewed Git revision for
later rotations. Record backup paths and generation references on OPS-372.
`/var/backups/ops372` holds lease data and the old verifier (root 0700); trash it after the cutover is verified and one clean day has passed, and record that on OPS-372.

### Generate once on hsb0, two hybrid verifier files

Since OPS-927 (PQC R19) both users files are hybrid-only (`pq.<host>` + `pq.csb1`
in `secrets-pq.nix`), and the admin password's only durable copy is the operator's
1Password. The classic operator-only `adguard-admin-password.age` is retired: a new
value must never be wrapped to the classic (X25519-only) keys again.

Run the following **only on hsb0** as root. It refuses a non-tmpfs `/run`, refuses
to overwrite an earlier attempt, checks hsb0's own hybrid recipient, sends the
verifier payloads to `age` only through stdin, proves that hsb0's file decrypts on
hsb0, and prints only SHA-256 digests of the two payloads. The recipient map is
evaluated from the reviewed nixcfg-secrets checkout on the workstation:
`nix eval --json --file secrets-pq.nix --apply 's: { hsb0 = s."hsb0-adguard-users.age".publicKeys; hsb8 = s."hsb8-adguard-users.age".publicKeys; }' > recipients.json`,
copied to hsb0 as `/tmp/recipients.json`. The hsb8 file intentionally excludes `gb`.

```bash
sudo nix-shell -p 'python3.withPackages (p: [ p.bcrypt ])' --run 'python3 -I - /tmp/recipients.json' <<'PYROTATE'
# OPS-927 (PQC R19): AdGuard admin, generated once on hsb0, two hybrid verifier files.
# Adapted from the OPS-372 runbook procedure. Prints only SHA-256 digests of the payloads.
import bcrypt, hashlib, json, os, pathlib, secrets, subprocess, sys
os.umask(0o077)
AGE = '/run/current-system/sw/bin/age'
try:
    if os.geteuid() != 0:
        raise ValueError('not root')
    fs = subprocess.run(['findmnt', '-n', '-o', 'FSTYPE', '-T', '/run'], check=True,
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.strip()
    if fs != b'tmpfs':
        raise ValueError('/run is not tmpfs')
    recipients = json.loads(pathlib.Path(sys.argv[1]).read_text())
    if sorted(recipients) != ['hsb0', 'hsb8']:
        raise ValueError('recipient map')
    for rs in recipients.values():
        if len(rs) != 2 or not all(r.startswith('age1pq1') for r in rs):
            raise ValueError('recipients are not two hybrid keys')
    if pathlib.Path('/etc/age/pq-recipient.txt').read_text().strip() not in recipients['hsb0']:
        raise ValueError('hsb0 recipient differs')
    work = pathlib.Path('/run/ops927-adguard')
    work.mkdir(mode=0o700)  # An earlier attempt exists: stop, do not overwrite.
    out = work / 'ciphertexts'
    out.mkdir(mode=0o700)
    password = secrets.token_urlsafe(24).encode()
    report = {}
    for host in ('hsb0', 'hsb8'):
        verifier = bcrypt.hashpw(password, bcrypt.gensalt(rounds=12)).decode()
        payload = json.dumps([{'name': 'admin', 'password': verifier}]).encode()
        name = f'{host}-adguard-users.age'
        args = [AGE, '--encrypt', '--output', str(out / name)]
        for r in recipients[host]:
            args += ['--recipient', r]
        subprocess.run(args, input=payload, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        report[name] = hashlib.sha256(payload).hexdigest()
    p = subprocess.run([AGE, '-d', '-i', '/run/age-pq/identity.txt', str(out / 'hsb0-adguard-users.age')],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if p.returncode != 0 or hashlib.sha256(p.stdout).hexdigest() != report['hsb0-adguard-users.age']:
        raise ValueError('hsb0 file does not decrypt here')
    with (work / 'admin').open('xb') as handle:
        handle.write(password)
        os.fchmod(handle.fileno(), 0o400)
    (work / 'sha256.json').write_text(json.dumps(report))
    for name in report:
        os.chmod(out / name, 0o644)
except Exception as e:
    sys.exit('Generation failed: ' + type(e).__name__ + (': ' + str(e) if isinstance(e, ValueError) else ''))
print(json.dumps(report))
PYROTATE
```

The only plaintext file is `/run/ops927-adguard/admin` (root:root, 0400, tmpfs).
Before any switch, the operator (never an agent) saves it in 1Password through the
clipboard, on their own Mac:

1. Pause clipboard history and clipboard sync to other devices.
2. `ssh mba@hsb0.lan sudo cat /run/ops927-adguard/admin | pbcopy`
3. Paste it as the password of the 1Password item (username `admin`) and save.
4. Clear the clipboard with `pbcopy < /dev/null`. Without this step the next
   digest could match the old clipboard contents instead of the saved copy.
5. Reopen the saved item, copy the password out of it, then `pbpaste | shasum -a 256`.
   The digest must equal `ssh mba@hsb0.lan sudo sha256sum /run/ops927-adguard/admin`
   (compare digests only; the file has no trailing newline).
6. Clear the clipboard again and turn history and sync back on.

Agents never print the password. Never copy it to hsb8 or anywhere else.
If the tmpfs file is lost or removed before that confirmation, the candidate
ciphertexts are void: never pin or switch them; generate a new set. On abort,
remove it with root Python `Path('/run/ops927-adguard/admin').unlink(missing_ok=True)`.
Never put plaintext in persistent Trash. Clean failed candidate directories only
through the operator's trash procedure. Do not reuse a partial set.
Copy the ciphertexts off hsb0 with `install`/`scp`, never `cat`. Before commit,
decrypt each new file on its host and on csb1 and compare its SHA-256 with the
printed digest (hsb0's file on hsb0 and csb1, hsb8's on hsb8 and csb1).

OPS installs the two ciphertexts at the root of a nixcfg-secrets checkout,
commits and pushes them there on a branch. `just secrets-pin` accepts only a
revision that is already on nixcfg-secrets `main`, so the review pin is set by
hand: put the branch revision into `flake.nix`, then run
`nix flake lock --update-input nixcfg-secrets`. CI and the hosts could fetch such an
unmerged, pushed revision (2026-12-16); if one reports it as unavailable, merge first.
After the merge, check out the merge commit in the nixcfg-secrets checkout (the recipe
pins its HEAD), run `just secrets-pin`, then confirm in `flake.lock` that `rev` is the
merge commit and `narHash` is unchanged.
Each host receives only `/run/agenix/<host>-adguard-users`
(root:root, 0400). Run T105 with the flake-pinned `NIXPKGS_LIB`, T47 and full-host
evaluations, then obtain review for both PRs (nixcfg-secrets and nixcfg). Merge
the nixcfg-secrets PR only when the switch slot is booked, re-pin the nixcfg PR
to that merge commit (same tree, same narHash), then merge it. Retain the root
tmpfs file only until the operator's 1Password copy is confirmed and both
post-switch probes finish; remove it on any abort or delay and arrange the
operator's own status-only probe instead.

### Switch, verify, remove temporary plaintext

On each host, use `gitpl && just switch` only after approval and merge. Agenix
activation requires the switch; restarting a container or AdGuard alone is
insufficient. `restartTriggers` tracks ciphertext content, so secret-only
rotations restart AdGuard. Verify service state and DNS/DHCP using the existing
host tests (lease contents must stay private). Also require
`adguardhome-users-health.service` to pass after its next minute tick and the
`/run/AdGuardHome/admin-locked` marker to be absent.

Immediately after both switches, run this as root **on hsb0**. The hsb8 address
is discovered from Tailscale and must be in the tailnet IPv4 range; credentials
travel to hsb0 on loopback and hsb8 only through the encrypted tailnet. Redirects
are disabled. It prints HTTP status codes only, never bodies, cookies or headers,
and removes the plaintext in `finally`, including on failure.

```bash
sudo nix-shell -p python3 --run 'python3 -' <<'PYLOGIN'
import ipaddress, json, pathlib, secrets, subprocess, sys, time, urllib.error, urllib.request
admin = pathlib.Path('/run/ops927-adguard/admin')
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
def status(base, path, payload=None):
    request = urllib.request.Request(base + path, data=payload,
        headers={'Content-Type': 'application/json'} if payload is not None else {},
        method='POST' if payload is not None else 'GET')
    for attempt in range(4):  # Initial request plus up to three connection-error retries.
        try:
            with opener.open(request, timeout=10) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code  # Never retry HTTP results, including a positive-login 403.
        except (urllib.error.URLError, TimeoutError):
            if attempt == 3:
                raise
            time.sleep(10)
try:
    password = admin.read_text()
    state = json.loads(subprocess.run(['tailscale', 'status', '--json'], check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout)
    peers = [p for p in state['Peer'].values() if p.get('HostName') == 'hsb8']
    if len(peers) != 1:
        raise ValueError()
    addresses = [ip for ip in peers[0]['TailscaleIPs'] if ipaddress.ip_address(ip) in ipaddress.ip_network('100.64.0.0/10')]
    if len(addresses) != 1:
        raise ValueError()
    valid = json.dumps({'name': 'admin', 'password': password}).encode()
    invalid = json.dumps({'name': 'admin', 'password': secrets.token_urlsafe(24)}).encode()
    for base in ('http://127.0.0.1:3000', 'http://' + addresses[0] + ':3000'):
        positive = status(base, '/control/login', valid)
        negative = status(base, '/control/login', invalid)
        unauthenticated = status(base, '/control/status')
        print(positive, negative, unauthenticated)
        if positive != 200 or negative not in (400, 401, 403) or unauthenticated not in (302, 401, 403):
            raise ValueError()
except Exception:
    sys.exit('login check failed')
finally:
    admin.unlink(missing_ok=True)
PYLOGIN
```

Record only status codes, health/unit results, and DNS/DHCP pass/fail on OPS-372.
The operator keeps the admin password in 1Password (saved before the switch); no
repository file holds it.

### Immediate first-cutover rollback

If the `adguardhome` unit, DNS, or DHCP fails, immediately roll the affected host
back to its recorded pre-switch generation in the live root session, using its IP
connection. On hsb8, `nixos-rebuild switch --rollback` is correct only while the
previous generation is the recorded one. On hsb0, always use the locked rollback
procedure of the hsb0 RUNBOOK (hausnetz section, under `/run/hsb0-deploy.lock`). Coordinate the rollback of the other hosts
switched in the same rotation. This restores the previous generation, including its
old compromised verifier, to recover availability. Record that exposure and the
rollback generation on OPS-372, verify DNS/DHCP recovery, and fix forward with a
reviewed candidate. Keep the dated YAML/leases backup for controlled recovery;
never dump it to a terminal. Remove `/run/ops927-adguard/admin` immediately on abort.
If the unit and DNS/DHCP are healthy and only the login probe fails, stay forward:
the UI is locked or carries an unknown verifier, which is the safe state.
Investigate `adguardhome-users-health.service` and `/run/AdGuardHome/admin-locked`,
record the findings on OPS-372, and fix forward. Never roll back for a login-only failure.
If the negative login or the unauthenticated GET returns 2xx, the UI is open, not
locked: treat it as an incident (stop the UI or roll back) and record it on
OPS-372; this is never a stay-forward case.

For subsequent rotations, revert both ciphertexts together to the recorded
known-good revision via PR and CI, then switch both hosts.

### Runtime failure behaviour

The upstream store template contains no users. After upstream preStart and the
existing static-leases hook, the injector runs as DynamicUser, reads the private
systemd credential and atomically replaces runtime YAML (0600, same ownership).
No root merge or sandbox relaxation is used. `LoadCredential` and agenix are
only declared when the ciphertext exists. There is no fallback for a missing
runtime source (OPS-812): without `/run/agenix/<host>-adguard-users` systemd does
not start AdGuard (`status=243/CREDENTIALS`) and DNS/DHCP are down; roll back as
above. systemd retries every 10 seconds and starts AdGuard once the file is back.
Malformed users cause a fresh random bcrypt user and loopback-only
HTTP binding, preserving DNS/DHCP settings. The unknown password is discarded;
the runtime marker causes the minute health check to fail visibly. Restoring a
valid secret and restarting recopies the template, restores the configured HTTP
listener and clears the marker. Template/parser/write failures still prevent
AdGuard starting, because starting a users-less template would open admin access.
The pre-existing static-leases preStart failure path is outside this change.
Password changes in the UI are overwritten on restart; rotate through agenix.

## Quick Connect

```bash
# At ww87 (parents' home), prefer gb user (primary operator for HA/Docker)
ssh gb@192.168.1.100
ssh gb@hsb8.lan

# Accessing Home Assistant Config (on hsb8)
# Path: /srv/hsb8/mounts/homeassistant/configuration.yaml
# Note: File is owned by root, use 'sudo' for edits.
# Backups: ./Archive/
```

---

## Quick Reference Card

```
╔════════════════════════════════════════════════════════════╗
║ 🌀 hsb8 - Parents' Home Emergency Reference                ║
╠════════════════════════════════════════════════════════════╣
║ SSH:       ssh mba@192.168.1.100                           ║
║ Users:     mba (admin), gb (Gerhard)                       ║
║ Location:  ww87 (parents' home)                            ║
╠════════════════════════════════════════════════════════════╣
║ 🌐 SERVICES (when at ww87)                                 ║
║ • HostDash:       http://192.168.1.100                     ║
║ • Home Assistant: http://192.168.1.100:8123                ║
║ • AdGuard Home:   http://192.168.1.100:3000                ║
║ • DNS Server:     192.168.1.100:53                         ║
║ • Zigbee2MQTT:    http://192.168.1.11:8085 (external)      ║
╠════════════════════════════════════════════════════════════╣
║ 🚨 IF DOWN                                                 ║
║ 1. SSH check: ssh mba@192.168.1.100                        ║
║ 2. Physical access to Mac mini (if SSH fails)              ║
║ 3. Rollback: sudo nixos-rebuild switch --rollback          ║
╚════════════════════════════════════════════════════════════╝
```

---

## Common Tasks

### Update & Switch Configuration

```bash
ssh mba@192.168.1.100
cd ~/nixcfg
git pull
just switch
```

Changed firewall rules reload the NixOS firewall, which drops packets for a
moment. hsb8 serves DNS and DHCP for the house, so switch such a change in the
daytime and check a real DHCP renewal on one device afterwards.

### Rollback to Previous Generation

```bash
ssh mba@192.168.1.100
sudo nixos-rebuild switch --rollback
```

### Switch Location (jhw22 ↔ ww87)

⚠️ **Requires physical access** - Network gateway changes during switch!

```bash
# At physical console (SSH won't work during switch)
enable-ww87    # Switch to parents' home config
# OR manually edit configuration.nix and change location
```

---

## Health Checks

### Quick Status

```bash
ssh mba@192.168.1.100 "systemctl status adguardhome && zpool status | head -10"
```

### AdGuard Home Status (when at ww87)

```bash
ssh mba@192.168.1.100 "systemctl status adguardhome"
curl -I http://192.168.1.100:3000
```

### Docker Status

```bash
ssh mba@192.168.1.100 "docker ps"
```

### ZFS Pool Status

```bash
ssh mba@192.168.1.100 "zpool status"
```

---

## Troubleshooting

### AdGuard Home Not Responding

```bash
ssh mba@192.168.1.100
systemctl status adguardhome
journalctl -u adguardhome -n 50 --no-pager
sudo systemctl restart adguardhome
```

### DNS Not Resolving

1. Check if AdGuard Home is running
2. Check upstream DNS: `dig @1.1.1.1 google.com`
3. Verify location is set to ww87: `grep "location =" ~/nixcfg/hosts/hsb8/configuration.nix`

### Static DHCP Leases Not Loading

```bash
# Check agenix secret
ls -la /run/agenix/static-leases-hsb8

# Validate JSON format
cat /run/agenix/static-leases-hsb8 | jq empty

# Check preStart logs
journalctl -u adguardhome | grep -i "static"
```

### Network Issues After Rebuild

⚠️ If network fails after rebuild, you likely have wrong location setting:

```bash
# Check current location in config
grep "location =" ~/nixcfg/hosts/hsb8/configuration.nix

# ww87 = parents' home (gateway 192.168.1.1)
# jhw22 = Markus' home (gateway 192.168.1.1 since the Starlink/Omada migration)
```

---

## Emergency Recovery

### Emergency login `sos` (OPS-1090)

User `sos` gets in with a password and becomes root with `sudo`. It needs no SSH key, no fish, no Home
Manager and no `/home`. Enabled with the hsb8 rollout step (OPS-1090).
The password is in 1Password, item **`sos hsb8`**, and on this host only. SSH accepts it from the
tailnet and this house's LAN, never from the internet.

No such item, or `sos` refused: `mba` with its old password, 1Password **`hsb8 - system login`**, on the console only.

**Getting in, in this order**

1. Key login as usual: `ssh mba@100.64.0.3`.
2. Password login, then `sudo -s` (not `sudo -i`, root's login shell is fish):

   ```bash
   ssh -o PreferredAuthentications=password sos@100.64.0.3   # tailnet
   ssh -o PreferredAuthentications=password sos@192.168.1.100   # in the house
   ```

   No Tailscale on your device, but a key: add `-J mba@89.58.63.96:2222`. The password stays on your device.

3. Screen and keyboard on the machine. Type `sos`, the password, then `sudo sh`. The household user `gb` can log in there as well.
4. `sos` refused: the same with `mba` and its old password (1Password `hsb8 - system login`), here on the console.
5. No prompt, both refused or `sudo` broken: restart and choose an older generation in the boot menu.
   Generations from before `sos` know only `mba`.
6. Does not boot: NixOS ISO on a USB stick.

**Upkeep**

| What                       | How                                                                                                                                                                                                                                                                                         |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Test now                   | `sudo systemctl start emergency-login-test` (no output means it works; reasons: `journalctl -u emergency-login-test`)                                                                                                                                                                       |
| Scheduled test             | every day 09:00, `emergency-login-daily`. csb0 sends a Telegram message if a run failed or is missing, but only from the day the login is on there as well, as the last host. Until then read it once a day: `nc 100.64.0.3 9108`, the first number is the last success (`date -d @NUMBER`) |
| Save the copy in 1Password | `scripts/emergency-login-1password.sh hsb8=mba@100.64.0.3` in the private `ops` repo. The host counts as done only after it printed `identical`                                                                                                                                             |
| New password               | `sudo emergency-login new-password`, then save the copy again. Also after a clean reinstall                                                                                                                                                                                                 |
| Rollback                   | an older generation removes `sos`; the next switch brings it back with the same password                                                                                                                                                                                                    |

Read `/var/emergency-login` only through these commands; never print it.

### Restore from Generation

```bash
# List available generations
sudo nix-env --list-generations -p /nix/var/nix/profiles/system

# Switch to specific generation
sudo nix-env --switch-generation N -p /nix/var/nix/profiles/system
sudo /nix/var/nix/profiles/system/bin/switch-to-configuration switch
```

---

## Services

### AdGuard Home (when at ww87)

| Item             | Value                         |
| ---------------- | ----------------------------- |
| **Web UI**       | http://192.168.1.100:3000     |
| **DNS Port**     | 53                            |
| **DHCP Range**   | 192.168.1.225-254             |
| **DHCP Gateway** | 192.168.1.1                   |
| **Upstream DNS** | 1.1.1.1, 1.0.0.1 (Cloudflare) |

### Docker

- Gerhard (`gb`) user has Docker access
- Configuration: **declarative** — `hosts/hsb8/docker/compose-spec.nix` in nixcfg,
  rendered into the system closure and reconciled by `compose-hsb8.service`.
  Never hand-edit compose on the host.
- `hsb8-home` serves `/strom/` from `/var/lib/strom`, mounted read-only at
  `/srv/strom`. Until the first `index.html` exists, `/strom/` returns 403.
  Keep content outside Git and the Nix store. To publish, copy to a hidden
  file in the same directory so the rename is atomic. Dotfiles return 404.
  No container restart is needed.

  ```bash
  scp -q index.html hsb8:/var/lib/strom/.index.html.tmp &&
    ssh hsb8 'mv -f /var/lib/strom/.index.html.tmp /var/lib/strom/index.html'
  ```

- Data lives under `/srv/hsb8/mounts/` (NIX-236 moved it off `/home/gb`).
  `/home/gb/docker/` is **retired and gone** — if a doc still points there, it is stale.

### pixdcon (OPS-1126)

Picture page for an e-paper frame in this LAN: it mirrors one shared photo album
and renders the pictures that the frame fetches. It also drives the pixel displays
in this LAN.

| Item             | Value                                                                           |
| ---------------- | ------------------------------------------------------------------------------- |
| **At home**      | <http://192.168.1.100:8080/> for every device in this LAN, no login             |
| **On Tailscale** | <http://100.64.0.3:8080/>, only for the devices listed in `pixdcon-tailnet.nix` |
| **Data**         | `/var/lib/pixdcon`, `/data` in the container, root only                         |
| **Outgoing**     | HTTPS to Apple, every 15 minutes; api.awattar.at once a day (power prices)      |
| **MQTT**         | `mosquitto` on this host, no login; reads values, takes no commands (OPS-1159)  |
| **Memory**       | limit 1 GB; it uses about 40 MB when idle                                       |
| **Version**      | set by `container-version`, see below; the weekly update cannot replace it      |

What is entered on the page is in two places under the data directory. `frames/`
holds the album link (`album/source.json`), paired frames with their token hashes
(`clients.json`) and the mirrored photos. Whoever has the link sees the album, so
nothing from there goes into Git, a ticket or a chat. `config.json` holds the pixel
displays, their scenes and the MQTT names. The system creates it when it is missing
and never overwrites it. A complete restore needs both.

**A new version (OPS-1184)** needs no pull request and no switch. CI builds the
image, then:

```bash
ssh mba@100.64.0.3 sudo container-version put pixdcon TAG@sha256:DIGEST # about half a minute
ssh mba@100.64.0.3 sudo container-version back pixdcon                  # the version before; --with-data also takes its data
ssh mba@100.64.0.3 sudo container-version list
```

The command takes only newer images of the same repository, copies the data, replaces
only this container and asks whether it is well. Otherwise the version and the data
from before come back by themselves. Exit code 0: it runs, 2: nothing changed, 3: the
version from before runs again, 4: somebody must look. Which version runs stands in
`/var/lib/container-versions/hsb8.json`, with a log beside it and the copies under
`data/`; all of it is in the backup, except the log. Nobody edits these files by hand.
`container-versions-check.timer` compares them with what runs every 15 minutes, and
repairs a change that a crash cut off. The image in `docker/compose-spec.nix` only
counts on a host without this record.

**MQTT (OPS-1159).** The broker has no login, so pixdcon must not take commands from
it: `PIXDCON2_MQTT_CONTROL=0` belongs to the two lines that switch MQTT on, and
`tests/hsb8-pixdcon.py` wants all three. An image from before PIXD-228 does not know
that line and would take commands. `container-version` looks into the image for it
before it starts it, and refuses one without it.
The solar values come from Home Assistant, automation `pixdcon_solar_status` in
`/srv/hsb8/mounts/homeassistant/automations.yaml` (not in Git): every 30 seconds to
`home/hsb8/solar/status`. Nothing else reads that topic.

**Solar goal and forecast (PIXD-231).** They are in Home Assistant, not in Git:

- `configuration.yaml`, the last two blocks. `template solar_goal:` makes
  `sensor.solar_tagesziel`, the best day of the last 30. `rest:` makes
  `sensor.solar_prognose_heute` and `sensor.solar_prognose_morgen` from
  api.open-meteo.com, every 30 minutes, without an account, with the position
  rounded to about 1 km.
- The roof: tilt and direction are in the address under `rest:`, the kWp are the `6`
  in its two formulas. The result is multiplied by measured kWh / calculated kWh of
  the last 11 days, limited to 0.6 to 1.3. With fewer than 5 such days, or at most
  5 kWh calculated for them, the factor is 1.1. A day counts only with all 24 hourly
  values (24 also when the clocks change). Right after a restart the factor can be 1.1
  for about a minute.
- `automations.yaml`, `pixdcon_solar_plan`: sends the three values for the clock scene
  in pixdcon to `home/hsb8/solar/plan`, retained. A missing value is `null`, and so is a
  forecast that was fetched yesterday. Shortly after midnight, after a start and when the
  measured days change it fetches the forecast anew.
- REST sensors work only from a block named exactly `rest:`. `rest something:` is
  ignored and the config check does not report it (tried in 2026.12.3), while
  `template something:` works.
- Way back, in `/srv/hsb8/mounts/homeassistant/`: keep a copy of the present
  `configuration.yaml` and `automations.yaml`, then take out the two blocks and the
  automation `pixdcon_solar_plan`. The copies from before, `*.bak.20261226211436`,
  show the old state; put one back as a whole only if `diff` shows no other change
  since then, or that change is lost. Run the config check, restart Home Assistant.
  `*.bak.20261228080030` is the state before the correction of 2026-12-28 (OPS-1159).
  Then clear the retained message, or the clock keeps the last values:
  `sudo docker exec mosquitto mosquitto_pub -h localhost -t home/hsb8/solar/plan -r -n`

After every restart of Home Assistant the Tesla shows open covers and unknown locks
until its next scheduled poll. That is not a fault.

Do not open 8080 in the NixOS firewall: Docker forwards both addresses past it.
After a switch, check from all sides:

```bash
curl -sS -m 5 http://192.168.1.100:8080/api/health # on hsb8 or in its LAN: "status":"ok"
curl -sS -m 5 http://100.64.0.3:8080/api/health    # on a listed device: the same
ssh -p 2222 mba@100.64.0.4 curl -sS -m 5 http://100.64.0.3:8080/ # from csb1: must time out
ssh mba@100.64.0.3 "docker ps --filter name=pixdcon --format '{{.Status}}'" # (healthy)
ssh mba@100.64.0.3 sudo iptables -t raw -vnL pixdcon-tailnet # one RETURN per device, DROP last
```

**Who may open it over Tailscale.** Only the addresses in `devices` in
`hosts/hsb8/pixdcon-tailnet.nix`. To add or change a device, change two lines:
the list and `DEVICES` in `tests/hsb8-pixdcon.py`, with the address from
`tailscale status`. Then merge and switch. That reloads
`pixdcon-tailnet-guard.service` and restarts nothing. The tailnet policy is wider
and does not protect this page: it lets the user devices and the servers reach
every port here.

The guard drops TCP 8080 from `tailscale0` for everyone else, before Docker and
Tailscale accept it. Its rules stay when the service stops, until the next boot.
Look at `journalctl -u pixdcon-tailnet-guard` when it fails:

- **On a changed list** it closes the page for every tailnet device, so that a
  removed one does not stay in. The LAN is not affected. Once the cause is gone,
  `sudo systemctl reload pixdcon-tailnet-guard` opens it for the new list.
- **At boot** the page does not start at all, in the LAN neither: the container
  mounts `/run/pixdcon-tailnet-guard`, which exists only while the guard is
  active. Repair with the command below. The restart of `compose-hsb8` also
  recreates `hsb8-home`, so the front page and hausnetz on 8378 are away for a
  few seconds.

```bash
sudo systemctl restart pixdcon-tailnet-guard && sudo systemctl restart compose-hsb8
```

**Tailnet address off again.** Remove `"100.64.0.3:8080:8080"` and the guard's
mount from `docker/compose-spec.nix`, and `pixdcon-tailnet.nix` with its import
and tests, then switch. That recreates the container and leaves its data alone.
The rules for 8080 stay until the next boot and do no harm. The previous generation
is no way to do this: the address has been there since 2026-12-22 (d1704f0d1).

**Stop for now.** `docker stop pixdcon`, and `docker start pixdcon` to bring it
back. A boot, the weekly update or a switch that changes the compose stack also
starts it again; other switches leave it stopped.

**Take it out.** Remove the `pixdcon` service from `docker/compose-spec.nix`, its
two tmpfiles rules from `configuration.nix`, `pixdcon-tailnet.nix` with its script
and import, and its test (`tests/hsb8-pixdcon.py`, called in T37), then switch:
`removeOrphans` removes the container. The data stays in `/var/lib/pixdcon` until
someone deletes it, and in the backups for as long as they are kept.

**Restore `frames/`.** Paired frames and the album link come back with it, the pixel
displays, scenes and MQTT names do not: those are in `config.json` (below). Not
between 02:30 and 04:00, when backup and cleanup run. `latest` is last night's
state; `docker exec restic-cron-hetzner restic snapshots` lists older ones. In
bash or zsh on a workstation:

```bash
ssh mba@192.168.1.100 'sudo bash -euo pipefail -s' <<'EOF'
new=$(mktemp -d /var/lib/pixdcon-restore.XXXXXX)
docker exec restic-cron-hetzner restic dump latest /backup/var/lib/pixdcon/frames |
  tar -xp -C "$new" --strip-components 4
test -s "$new/frames/clients.json" || test -s "$new/frames/album/source.json"
docker stop pixdcon
if [ -e /var/lib/pixdcon/frames ]; then mv /var/lib/pixdcon/frames "$new/frames.before"; fi
mv "$new/frames" /var/lib/pixdcon/frames
docker start pixdcon
echo "previous state: $new"
EOF
```

If a step before `docker stop` fails, nothing has changed. Remove the directory
with the previous state once the page is right; Restic would keep saving it.

**Restore `config.json`**, for the pixel displays, scenes and MQTT names, at the
same hours and with the same choice of snapshot:

```bash
ssh mba@192.168.1.100 'sudo bash -euo pipefail -s' <<'EOF'
umask 077
now=/var/lib/pixdcon/config.json
new=$(mktemp -d /var/lib/pixdcon-restore.XXXXXX)
docker exec restic-cron-hetzner restic dump latest /backup$now > "$new/config.json"
jq -e '.devices and .scenes' "$new/config.json" >/dev/null
trap 'test -e "$now" || mv "$new/config.json.before" "$now" || true; docker start pixdcon' EXIT
docker stop pixdcon
if [ -e "$now" ]; then mv "$now" "$new/config.json.before"; fi
mv "$new/config.json" "$now"
echo "previous state: $new"
EOF
```

### Home Assistant (Deployed 2025-12-21)

| Item                    | Value                                |
| ----------------------- | ------------------------------------ |
| **Web UI**              | http://192.168.1.100:8123            |
| **User**                | gb (primary operator)                |
| **MQTT Broker**         | `mosquitto` here: 192.168.1.100:1883 |
| **Zigbee2MQTT**         | External: http://192.168.1.11:8085   |
| **Custom Integrations** | HACS, Kostal Piko, Tesla Custom      |

#### Docker Containers

```bash
# Check status
ssh mba@192.168.1.100 "docker ps --format 'table {{.Names}}\t{{.Status}}'"

# Expected containers:
# - homeassistant (HA core)
# - mosquitto (the MQTT broker of this house, no login)
# - hsb8-home (nginx: HostDash on 80, hausnetz on 8378)
# - pharos-beacon (fleet reporting, outbound only)
# - restic-cron-hetzner (backups)
# - pixdcon (picture page for an e-paper frame, LAN and two tailnet devices)
#
# NOT watchtower. It was retired and is actively reaped by
# composeStack removeOrphans = true. If it ever reappears, something
# is running an unmanaged compose file.
```

#### Integrations Configured

| Integration  | Purpose                       | Config Method              |
| ------------ | ----------------------------- | -------------------------- |
| MQTT         | Zigbee devices via z2m        | UI (broker: 192.168.1.100) |
| Zigbee2MQTT  | z2m UI integration            | HACS + UI                  |
| Kostal Piko  | Solar inverter (192.168.1.20) | YAML                       |
| Tesla Custom | Tesla vehicle                 | HACS + UI                  |
| Tasmota      | Smart plugs/switches          | Auto-discovered via MQTT   |

#### HA Logs

```bash
# View logs
ssh mba@192.168.1.100 "docker logs homeassistant --tail 50"

# Follow logs
ssh mba@192.168.1.100 "docker logs -f homeassistant"

# Restart HA
ssh mba@192.168.1.100 "docker restart homeassistant"
```

#### HACS

Installed custom integrations are in `/srv/hsb8/mounts/homeassistant/custom_components/`:

- `hacs` - Home Assistant Community Store
- `kostal` - Kostal Piko solar inverter
- `tesla_custom` - Tesla vehicle integration

To install new integrations: HACS → Integrations → Explore & Download

---

### hausnetz (OPS-506)

Network map of this house, configured in `hosts/hsb8/hausnetz.nix`. It has its
own pin and its own data and shares nothing with hsb0.

| Item             | Value                                                                  |
| ---------------- | ---------------------------------------------------------------------- |
| **At home**      | <http://192.168.1.100:8378/>                                           |
| **On Tailscale** | <http://100.64.0.3:8378/> for the nodes the Headscale ACL lets through |
| **Login**        | none, as on hsb0                                                       |
| **Data**         | `/var/lib/private/hausnetz`, empty at first start                      |
| **On**           | sweep, ARP table, AdGuard leases (copy), mDNS, SSDP, web check         |
| **Nightly copy** | 01:50 to `/var/lib/hausnetz-export`, 7 kept; Restic follows at 02:30   |

Off on purpose, each with a test in T143: Shelly healing, MQTT presence,
Starlink, passive ARP/DHCP capture, sheets, share origin, Farbspiel, automatic
deployment.

The Energy page (HNET-842) takes invoice PDFs. A root-owned Unix socket starts a
confined reader for each of them. The data is in hausnetz's own state directory.

The browser talks to nginx in `hsb8-home` on 8378, nginx to `hausnetz.service`
on 8377. Port 8377 is open for the container bridge only. Tailscale accepts its
own traffic before the NixOS firewall is asked, so
`hausnetz-tailnet-guard.service` drops TCP 8377 and UDP 5353 and 1901 from
`tailscale0`, IPv4 and IPv6. hausnetz does not start without it.
The other containers on that bridge (Mosquitto, Restic) can reach 8377 too. That
is accepted: hausnetz has no login, and every device in the house may open 8378.

`services.hausnetz.car` shows the car and steers its charging (HNET-837). It reads
with the Home Assistant user `hausnetz`; its commands go with a user of their own,
`hausnetz-car` (ordinary user, `local_only`), agenix `hsb8-hausnetz-car-control-token`
(root 0400, LoadCredential only). The program sends four fixed commands only: charging
on, charging off, charge limit 50 to 100, read the car again. After the first switch
the mode is "Aus", which sends nothing. Everybody who may open 8378 can choose another.

- **Stop the automation at once:** choose "Aus" on the page, or stop the service. Neither
  ends a charge that runs; that is done in the Tesla app, after "Aus".
- **Take its right away:** delete the user `hausnetz-car` in Home Assistant, or remove
  `controlTokenFile` and switch. The page then only shows.

For mDNS answers the LAN firewall now lets UDP 5353 in. Home Assistant listens
on the same port, hears them too and may offer newly found devices.

If 8378 answers 403 to everyone, Docker has recreated `docker_default` with
another subnet: update `allowFrom` in `hausnetz.nix` and the gateway address in
`docker/hsb8-home-hausnetz.conf`. 502 means `hausnetz.service` is down; the
front page on port 80 does not depend on it.

`net.ipv4.ip_nonlocal_bind = 1` lets Docker publish 100.64.0.3:8378 at boot
before Tailscale has set the address. Without it `hsb8-home` would come up with
no network at all, front page included (OPS-521).

**Release by command (HNET-842).** From the workstation, copy a full Git bundle
with `main` and the release tags to `/home/mba/hausnetz-version/hausnetz.bundle`
on hsb8. Run `sudo hausnetz-version put vVERSION` for a release reviewed for the
running version and compatible with the pin. Use `sudo hausnetz-version back`
to undo it. Run `put` and `back` separately from a host switch.

**Update the pin.** Take only a release that hsb0 has already accepted. It may
be the one hsb0 runs now. hsb0's pin must be on `main` before the pull request
for hsb8: T143 refuses a change that gives a new release to both. hsb8 has no
key for the private repository, so copy the source there before the build.

1. In `flake.nix` change the revision of `hausnetz-hsb8`. In `flake.lock` copy
   `rev`, `narHash`, `lastModified` and `revCount` from the `hausnetz` node of
   the commit that pinned hsb0 to that release. Run `git fetch origin` and
   `bash tests/T143-hausnetz-hsb8.sh`.
2. On a workstation with access, in the merged checkout:

   ```bash
   src=$(nix eval --impure --raw --expr '(builtins.getFlake (toString ./.)).inputs.hausnetz-hsb8.outPath')
   nix copy --no-check-sigs --to ssh-ng://mba@100.64.0.3 "$src"
   ssh mba@100.64.0.3 nix hash path --type sha256 --sri "$src" # must equal narHash in flake.lock
   ```

3. Build and switch as in "Update & Switch Configuration", with its note on the
   firewall. The system keeps the source, so garbage
   collection does not remove it. A build that asks GitHub for
   `inspr-at/hausnetz` means that step 2 is missing.

**Way back from a pin change.** Roll back to the previous generation to restore
its pin and version profile. A generation from before hausnetz stops it,
removes its firewall rules and recreates `hsb8-home` without 8378. The data stays.
`ip_nonlocal_bind` stays 1 until the next reboot, which is harmless.

### Nightly Restic backup (OPS-1057)

At 02:30, `restic-cron-hetzner` reads `/etc`, `/var/lib`, `/home`, `/root`
and the Home Assistant and Mosquitto directories under `/srv/hsb8/mounts`.
Snapshot paths start with `/backup`. Look for Strom data in
`/backup/var/lib/strom` and DynamicUser state in `/backup/var/lib/private`.
Restic preserves service symlinks. Docker volumes are included. Other Docker
storage, containerd, core dumps, caches, logs and Hausnetz login files are
filtered by `docker/restic-cron/hetzner/run_backup.sh`.

Stop Home Assistant before restoring `/backup/srv/hsb8/mounts/homeassistant`
to `/srv/hsb8/mounts/homeassistant`. Restore the whole directory, including
`secrets.yaml`, `.storage` (auth, integration entries, application credentials
and HomeKit state), `tesla_fleet.key` and `backups/`. Restore any corresponding
state under `/backup/var/lib` from the same snapshot. Protect the restored
files as credentials.

Restore `/backup/srv/hsb8/mounts/mosquitto/config/mosquitto_passwd`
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

## Maintenance

### Clean Up Disk Space

```bash
ssh mba@192.168.1.100 "cd ~/nixcfg && just cleanup"
```

### ZFS Scrub

```bash
ssh mba@192.168.1.100 "sudo zpool scrub zroot"
```

### View Logs

```bash
# Current boot
ssh mba@192.168.1.100 "journalctl -b -e"

# Follow logs
ssh mba@192.168.1.100 "journalctl -f"
```

---

## User Access

| User  | Role                             | SSH Key          | Telegram Chat ID |
| ----- | -------------------------------- | ---------------- | ---------------- | ------------------------------------- |
| `gb`  | Owner/Primary Operator (Gerhard) | Personal RSA key | 873192422        | # Preferred for ww87 ops (HA/Docker)  |
| `mba` | Secondary Admin (Markus)         | Personal RSA key | 855566964        | # Backup access; check keys if denied |

Both users have passwordless sudo.

---

## Container updates — and the notification gap

Watchtower is **retired**. It is gone from the host (no container, not even
stopped) and its env file `/home/gb/secrets/watchtower.env` no longer exists.
`composeStack.removeOrphans = true` actively reaps it, so it cannot drift back.

Updates now run declaratively:

|             |                                                                                   |
| ----------- | --------------------------------------------------------------------------------- |
| Unit        | `compose-hsb8-update.service` (OPS-125) — pulls newer images, converges the stack |
| Schedule    | `compose-hsb8-update.timer`, weekly (Sat ~05:00)                                  |
| Declared in | `hosts/hsb8/configuration.nix` → `composeStack.autoUpdate.enable = true`          |

```bash
systemctl list-timers compose-hsb8-update.timer --no-pager
systemctl status compose-hsb8-update.service --no-pager | tail -20
journalctl -u compose-hsb8-update.service --since '2 weeks ago' | tail -40
```

> 🟡 **Decision (NIX-385): keep this updater intentionally silent for now.**
> `autoUpdate` sends no Telegram, mail or ntfy notification. hsb8 has no
> host-scoped outbound notification transport: its backup reports through a
> Pharos status file, while the Telegram bot is owned remotely by csb0. Reusing
> either path here would widen secret access or couple this family server to a
> different host. A failed update remains durable and visible as a failed
> systemd unit; it is not converted into success. Two cases change nothing and
> end as `compose update skipped: …` with exit 0 (OPS-789): a running switch or
> deploy, and a registry that is not reachable (exact list:
> `modules/shared/compose-stack/registry-attempt.sh`). A second run in a row
> without the registry fails the unit. Check the unit journal after the Saturday
> run.

Revisit this decision when a reviewed fleet-wide host-alert transport exists,
or before increasing the update cadence. At that point, add failure-only
delivery without exposing container environment files to the host service.

The `@janischhofweg22bot` Telegram bot still exists and is managed from csb0
Node-RED, but it is no longer fed by container updates. Treat any doc claiming
"Watchtower sends update notifications" as stale.

If the token itself ever needs replacing, rotate it in BotFather and write the new
value straight into the file with `sudo -e` — never via a command line that would
land in history.

---

## Related Documentation

- [NETWORK.md](./NETWORK.md) - ww87 network topology, device inventory, Orbi mesh, diagnostic playbook
- [hsb8 README](../README.md) - Full server documentation
- [ip-100.md](../ip-100.md) - Identity Card (Static IP, MAC, Gateway)
- [SECRETS.md](../secrets/SECRETS.md) - All credentials (gitignored)
- [enable-ww87.md](./enable-ww87.md) - Location switching guide
- [hsb0 Runbook](../../hsb0/docs/RUNBOOK.md) - DNS server at Markus' home

---

## 🔴 Critical Known Issues (Gotchas)

### 🚨 Historical Incident: 2025-11-22 SSH Lockout

**Symptom:** Complete loss of SSH access after reboot.
**Root Cause:** When migrating to the "External Hokage Consumer" pattern, the default hokage configuration injected external developer keys (omega@\*) and removed local authorized keys.
**Impact:** Required physical console access to recover.
**Fix:** Always use `lib.mkForce` for `users.users.<name>.openssh.authorizedKeys.keys` to block external key injection.
**Security Policy:** Familly servers (`hsb0`, `hsb8`) MUST NOT allow external developer keys.

### 📍 Location Switching (ww87 ↔ jhw22)

**Symptom:** Server reachable via IP but no internet/DNS after transport.
**Cause:** Gateway and DNS settings differ between locations.

- **ww87 (Parents)**: Gateway `192.168.1.1`
- **jhw22 (Markus)**: Gateway `192.168.1.1` (was `.5` pre-Starlink) — DNS/AdGuard
  still differ between locations, which is what makes the switch necessary
  **Fix:** Run `enable-ww87` at the physical console after transport to apply location-specific networking.

---

## 📋 Deployment & Initial Setup

### Phase 1: Configuration Switch

If moving the server between locations:

1. Log in at console as `mba`.
2. Run: `enable-ww87` (one-command deployment).
3. Wait for configuration to apply (~2-3 minutes).
4. Network will reconfigure (may lose console connection briefly).

### Phase 2: DHCP state

✅ **hsb8 IS the ww87 DHCP server** — takeover from the old router
completed months ago (declared `dhcp.enabled = true` in
`configuration.nix`; confirmed live 2026-07-04, NIX-215 fleet rebuild).

If relocating to a site with an existing DHCP server, disable FIRST:

1. Edit `hosts/hsb8/configuration.nix`.
2. Set `services.adguardhome.settings.dhcp.enabled = false;`.
3. `just switch`.
4. Verify DHCP is gone: `ss -ulnp | grep :67` (no listener).

---

## 🔐 Handover Inventory (2025-11-23)

| Service        | Port | URL / Access                        |
| -------------- | ---- | ----------------------------------- |
| AdGuard Home   | 3000 | http://192.168.1.100:3000           |
| Home Assistant | 8123 | http://192.168.1.100:8123           |
| Zigbee2MQTT    | 8085 | http://192.168.1.11:8085 (external) |
| SSH (mba/gb)   | 22   | ssh 192.168.1.100                   |

### System Stats

- **Storage**: ZFS (zroot) on 120GB SSD (~7% used).
- **Users**: `mba` (admin), `gb` (Gerhard/Owner).
- **Backup**: 15+ generations for rollback.
