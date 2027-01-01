# Runbook: hsb0 (DNS/DHCP Server)

> OPS-846: the agenix files and their rules (`secrets.nix`, `secrets-pq.nix`) live in the private repo `markus-barta/nixcfg-secrets`, at its root. Run `agenix` commands from that checkout (`just edit-secret NAME.age` does), commit and push there, then `just secrets-pin` in nixcfg.

**Host**: hsb0 (192.168.1.99)  
**Role**: Primary DNS and DHCP server running AdGuard Home  
**Criticality**: HIGH - Network infrastructure depends on this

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

After approval and merge, use `gitpl && flock -w 900 /run/hsb0-deploy.lock just switch` on hsb0; hsb8 uses `gitpl && just switch`. Agenix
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
connection (hsb0: under the deploy lock, see the locked rollback procedure in the
hausnetz section; `--rollback` is correct only while the previous generation is
the recorded one). Coordinate the rollback of the other hosts switched in the
same rotation. This restores the previous generation, including its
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
ssh mba@192.168.1.99
# or
ssh mba@hsb0.lan
```

---

## HostDash

**URL**: http://hsb0/ or http://hsb0.lan/ or http://192.168.1.99/
**Container**: `hsb0-home` | **Unit**: `compose-hsb0.service` | **Source**: `github.com/markus-barta/hostdash`

The dashboard is mounted from `/etc/hostdash/hsb0/share/hostdash-hsb0` and
reconciled by `compose-hsb0.service`. Nginx config changes trigger its
`postRecreate = [ "hsb0-home" ]` hook during a switch. Check the reconcile unit:

```bash
sudo systemctl status compose-hsb0.service
```

### CI access to the Paimos input (OPS-480)

`.github/actions/paimos-private-inputs` reads the root mapping for `aeon`
in `flake.lock` (the node name may differ), validates the locked
owner/repository/revision and NAR hash, and prefetches over pinned-host-key
SSH. The read-only `PAIMOS_DEPLOY_KEY` repository secret grants access to
`inspr-at/paimos`. No host key is discovered at runtime. The SSH override
applies only to the prefetch; files are 0600 in a 0700 temporary directory
and are deleted both on failure and immediately after the prefetch. An
offline canary then checks reuse through the original `github` fetcher with
auth and network fallback denied, on the Nix version installed by that job.
A missing or invalid mapping fails closed. NIX-585 removed the classic Paimos
CLI, its flake input and the use of its second deploy key; T56 and T113 fail
if any of them returns.

The action precedes flake consumers in these workflows/jobs:

- `check.yml`: `pharos-contracts-1` through `pharos-contracts-4`, after the
  public dependency setup/cache snapshot, and every host in `check` after
  Nix installation. The matrix has no Nix cache. Exact image-only pin
  replacements still skip the four contract shards.
- `pharos-system-update.yml` / `propose`: host discovery, update and fleet
  evaluation; `pharos-release-rollout.yml` / `propose`: release contracts.
- `update-flake-lock.yml` / `update-and-merge`: selected lock updates.
  Both this weekly updater and the Pharos system updater exclude `hausnetz`
  and `aeon`; these pins advance only through explicit review.
  Prefetching the old NAR does not authorize resolving new private tags.

Trusted runs require the key even while the source remains public, so
provisioning errors surface before a visibility change. Fork and
Dependabot PRs have `require-keys` disabled: they skip SSH only when an
anonymous probe of the exact archive succeeds, even on a warm store. A
private source or probe outage fails with the missing secret's name. Such
PRs need a maintainer's trusted validation path during the private interval;
Dependabot secrets are not configured by this change. Never expose repository
secrets through `pull_request_target` or execute untrusted code with them.

The independent `aeon-pin-gate` passes `PAIMOS_DEPLOY_KEY` only to its verifier.
It uses `git ls-remote` and a blob-less fetch of the release tag and main,
checks that refs did not change during verification and that the peeled tag
commit is an ancestor of main, then removes its temporary key and Git data.
Without a key it attempts anonymous Git access only, which fails clearly if
the repository is private. Its digest/tag output and public GHCR verification
remain unchanged: `ghcr.io/inspr-at/aeon` must remain anonymously pullable.
The signed Darwin agent's private GitHub release-asset URL is a separate
unresolved consumer; SSH input prefetch does not make that asset accessible.

`build.yml` and `format-check.yml` use standalone
Nix expressions or external tool packages, without consuming this flake.
The Bash 5 contract `bash tests/T113-paimos-private-inputs.sh` scans every
workflow, recursively inspects local script/action references, checks these
explicit exceptions, and exercises failure/cleanup fixtures and the pin
verifier's real local Git transport. With Nix installed it also runs the
actual composite against local Git and an isolated store/cache with network
fallback denied. In CI the action runs the source-reuse canary against the
real locked input after authenticated prefetch, on each installed Nix pin.

### hausnetz (OPS-207)

OPS-774 restores HostDash at `http://hsb0/`, `http://hsb0.lan/` and
`http://192.168.1.99/`, using the standard `modules/files/hostdash-nginx.conf`.
Unknown Host headers also reach that default server. hausnetz moves to its own
origin, `http://hausnetz.lan/`, in the separate
`docker/hsb0-home-hausnetz.conf` server mounted under nginx `conf.d/`.
OPS-783: bare `http://hausnetz/` redirects LAN GET/HEAD requests with 301 to
`http://hausnetz.lan$request_uri`, preserving the raw escaped path and query;
the browser retains the fragment. Other methods return 404. Non-LAN clients
receive 403 before any redirect. This keeps browser-local settings on one origin;
AdGuard's bare-name DNS rewrite remains in place.
Settings stored under `http://hausnetz/` are not migrated; reload any tab still open at that address.
The hausnetz package, executor and native unit are unchanged.

Browser-local hausnetz UI preferences (prefs, folded groups, layout, camera, map levels, plan layers and local log) are per site address and reset once on `http://hausnetz.lan/`; re-install any standalone hausnetz app from that address; server-side data is unaffected.

On the **hausnetz origin**, `/ops` and `/ops/...` GET/HEAD requests return 301
to `/` and `/...`, preserving the raw escaped path, query and browser fragment.
Other methods are internally rewritten to the root API so a legacy POST keeps
its method/body; imports still reach the exact `/api/import` location.
On port 80, root and old-prefix entrypoints retain the IPv4 LAN-only `192.168.1.0/24`
policy. Tailnet, IPv6 and same-host/bridge clients receive 403 by design;
redirects run after access checks. The app keeps its 13 MiB limit and
`/api/import` keeps 257 MiB for the raw ZIP capped at 256 MiB. SSE buffering
and cache stay disabled, the read timeout stays one hour, and nginx still
emits no-store, noindex/nofollow and no-referrer.

The trusted TCP peer remains `hsb0-home` on `docker_default`
(`172.18.0.0/16`, in `services.hausnetz.allowFrom`); both proxy locations still
dial `host.docker.internal:8377`. In the pinned hausnetz source,
`internal/server/audit.go` trusts the rightmost X-Forwarded-For hop only after
`allowPeer` accepts the TCP peer. The new vhost stays in the same container
and preserves `Host $host`, `X-Forwarded-For $proxy_add_x_forwarded_for` and
`X-Forwarded-Proto $scheme`, with an empty `Connection` for HTTP/1.1 SSE.
Neither old location set `X-Real-IP` or `Upgrade`; those remain absent.
The peer allowlist controls TCP access independently of forwarded headers.

On the **HostDash origin**, `/hausnetz` and `/hausnetz/` serve a static page
whose CSP hash permits only its fragment-preserving
`location.replace("http://hausnetz.lan/" + location.hash)` script. A visible
plain link works without JavaScript. Old `http://hsb0/#/devices` bookmarks
reach HostDash because fragments never reach nginx. Use
`http://hausnetz.lan/#/devices`. Old `/ops` and `/ops/...` bookmarks on the
default server redirect GET/HEAD to the fixed `http://hausnetz.lan/` host,
preserving the remaining escaped path and query; other methods return 404.
A HostDash root hint is optional follow-up
for P-OPS. HostDash assets and
`/status/status.json` now live at `/`, with `/inflight/`, `/videos/` and
`/fleet/` retaining their aliases and policies. OPS-780: `curl -I http://hsb0.lan/hostdash/`
and `curl -I http://hsb0.lan/hostdash` must return 301 with `Location: /`;
queries are dropped, other methods and deeper paths return 404 on HostDash only.
The local HostDash package override sets the hausnetz card to
`url: "http://hausnetz.lan/", sameHost: false, path: "/"`; P-OPS still owns
the corresponding change in the upstream board source.

**`/hausnetz/` is a human-only convenience and never an acceptance target.**
Every acceptance invocation must use `http://hausnetz.lan/` directly. The
Chromium checker uses the system resolver and rejects redirects by design
(`known-bad-redirect`), including the JavaScript redirect page.

#### A new release without a switch (OPS-1184)

Which hausnetz runs is not a matter of this configuration. One command on the host brings a release, in about two minutes
with two or three seconds of pause:

```bash
sudo hausnetz-version put v261227122823.0.0   # build beside the running one, stop, copy the data, start, look, else back
sudo hausnetz-version back                    # back to the one before, right after a put, with the data as it is now
sudo hausnetz-version list                    # what counts, where `back` leads, what the configuration pins
sudo hausnetz-version check                   # is what runs what counts?
```

- Exit code: 0 it runs, 2 nothing was changed, 3 what counted before runs again by itself, 4 somebody has to look now.
  Another one means that the command itself was killed: the log says how it ended.
- **Two links say which one runs.** The profile `/nix/var/nix/profiles/hausnetz-<pinned commit>` holds what counts; without
  it the pinned release counts. The units start the link of the same name in `/run/hausnetz-version`, which is made from
  the profile at every start and switch. A try only moves the link in `/run`; what is well after it gets into the profile.
  So a power cut or a killed command ends at what counts.
- **The pin is the frame.** Each pinned commit has links of its own. When the pin moves on, its release runs; after a
  rollback of the host the one that ran with that configuration runs again. As ever with a rollback over more than one
  release, look whether it can read the data; the copies below are from before each change by command.
- **What is taken:** a release tag on hausnetz's main, newer than the one that runs, whose message has the line
  `By command: from vA vB ...` with the running version in it (HNET's review compared the data formats with those, and
  nothing new leaves the house). Since the pin, the module, the list of capabilities, the flake, the Go dependencies and
  the code around the invoice reader must be unchanged. A release with another option, right, listener or connection still
  comes through the pin, a pull request and a switch, with Markus's own go.
- **Well** means: this very program runs, `/readyz` names its version and every check is true, the copy of the leases ran
  and the radio is up if it was up before. After a minute without that the one before starts again.
- **Data:** 6 MB, copied before each change to `/var/lib/hausnetz-version/data/`, the last five stay. Old data never comes
  back by itself: the version before can read what the newer one wrote. That is known for one step only, so `back` works
  once after a `put`, and not after a try that failed. If what counts does not start with the data that a try left behind
  (exit 4, or after a power cut in the middle; the log names the copy):

  ```bash
  sudo systemctl stop hausnetz
  sudo mv /var/lib/private/hausnetz /var/lib/private/hausnetz.broken
  sudo cp -a /var/lib/hausnetz-version/data/<the copy that was named> /var/lib/private/hausnetz
  sudo systemctl start hausnetz
  ```

  If it is the version that counts which does not work, go one state of the profile back by hand:

  ```bash
  sudo nix-env --profile /nix/var/nix/profiles/hausnetz-<pinned commit> --rollback
  sudo /run/current-system/activate && sudo systemctl restart hausnetz && sudo hausnetz-version check
  ```

- Somebody stopped hausnetz: it stays stopped, the command refuses.
- The invoice reader always runs the pinned release: its root only holds its own closure.
- `hausnetz-version-check.timer` looks every 15 minutes whether what runs is what counts; a failed unit is reported.
- Log `/var/lib/hausnetz-version/log`. It holds `/run/hsb0-deploy.lock` during a change and refuses while a switch runs.

#### OPS-774 attended switch and rollback

MAC-LEAD switches separately after r87's manual acceptance, at a quiet moment.
AdGuard's declarative `user_rules` rewrites `hausnetz.lan` and bare `hausnetz`
to `192.168.1.99`. DHCP option 15 already supplies the `lan` search domain;
the bare-name rule covers clients sending single-label DNS queries directly.
hsb0's existing `networking.hosts."192.168.1.99"` list preserves `hsb0` and
`hsb0.lan` and adds `hausnetz.lan` and `hausnetz`. Its system resolver can
therefore find hausnetz while AdGuard is unavailable; the public `1.1.1.1`
fallback cannot resolve `.lan`. The CI VM must independently resolve the name
through LAN DNS; hsb0's hosts file does not propagate to it.
**Activation restarts `adguardhome`, causing a brief DNS blip.** It also
recreates `hsb0-home` to apply the bind-mounted nginx configs. It must not
restart hausnetz or change its package. Record the current NixOS generation
(the pre-OPS-774 rollback target),
`readlink -f /run/current-system`, and hausnetz `MainPID`, `InvocationID` and
`sudo readlink -f /proc/$(systemctl show hausnetz --property=MainPID --value)/exe`
on the OPS ticket before switching. Inspect the candidate dry-activation:
if hausnetz would restart or unrelated changes appear, stop the switch.

On hsb0, capture the no-restart baseline **before** switching and retain it
with the OPS ticket's previous-generation record:

```bash
# Record the current generation number (marked current) and system store path.
sudo nix-env -p /nix/var/nix/profiles/system --list-generations
readlink -f /run/current-system
systemctl is-active hausnetz.service
systemctl show hausnetz.service --property=MainPID --property=InvocationID > /tmp/ops774-hausnetz.before
sudo readlink -f "/proc/$(systemctl show hausnetz.service --property=MainPID --value)/exe" >> /tmp/ops774-hausnetz.before
```

MAC-LEAD runs this verification block immediately after the hsb0 switch.
Run each section in its labelled context; resolver checks must all report
`192.168.1.99`. App root HEAD requests on `hausnetz.lan` must return 200 without
a Location header; bare `hausnetz` must return 301 to the canonical host,
keeping the path and query. Do not follow redirects. These readbacks do not
replace acceptance.

```bash
# From an IPv4 LAN Mac: authoritative DNS and the Mac system resolver.
dig @192.168.1.99 hausnetz.lan A +short
dig @192.168.1.99 hausnetz A +short
dig @192.168.1.99 +search +domain=lan hausnetz A +short
dscacheutil -q host -a name hausnetz
curl -sI http://hausnetz.lan/
# 200, no Location header.
curl -sI http://hausnetz/
# 301, Location: http://hausnetz.lan/
curl --noproxy '*' --path-as-is -sI 'http://hausnetz/%2Ftest?q=2'
# 301, Location: http://hausnetz.lan/%2Ftest?q=2 (encoded path and query unchanged).
# From the Mac: Chromium's CI VM must resolve the direct acceptance hostname.
COLIMA_HOME=$HOME/.config/colima colima --profile ci ssh -- getent hosts hausnetz.lan

# On hsb0: /etc/hosts provides resolution independently of AdGuard.
getent hosts hausnetz.lan
systemctl is-active adguardhome.service hausnetz.service
systemctl status compose-hsb0.service --no-pager
sudo docker exec hsb0-home nginx -t
systemctl show hausnetz.service --property=MainPID --property=InvocationID > /tmp/ops774-hausnetz.after
sudo readlink -f "/proc/$(systemctl show hausnetz.service --property=MainPID --value)/exe" >> /tmp/ops774-hausnetz.after
diff -u /tmp/ops774-hausnetz.before /tmp/ops774-hausnetz.after
# Require no diff: native hausnetz PID, invocation and executable unchanged.
# hausnetz has no app container; hsb0-home (nginx) is intentionally recreated.

# From the IPv4 LAN Mac: HostDash and human-only redirect convenience.
curl -sI http://192.168.1.99/
curl -sI http://hsb0/hausnetz/
# The latter serves the HTML redirect page (200), never an acceptance target.
for host in hsb0 hsb0.lan 192.168.1.99 unknown.invalid; do
  curl --noproxy '*' -fsS -H "Host: $host" http://192.168.1.99/
done
# Each response must be HostDash, including the unknown Host.
curl --noproxy '*' -fsS http://hausnetz.lan/
curl --noproxy '*' -fsS http://hausnetz.lan/api/meta
for path in /hausnetz /hausnetz/; do
  curl --noproxy '*' -fsS -H 'Host: hsb0' "http://192.168.1.99$path"
done
# Both return the HTML redirect page, its hash-authorized script and plain link.
# Human-only legacy compatibility probe; not a checker invocation.
curl --noproxy '*' --path-as-is -sS -D - -o /dev/null \
  'http://hausnetz.lan/ops/api/meta?check=a%2Fb&check=two'
# Expected here only: 301, Location: /api/meta?check=a%2Fb&check=two
curl --noproxy '*' --path-as-is -sS -D - -o /dev/null -H 'Host: hsb0' \
  'http://192.168.1.99/ops/api/meta?check=a%2Fb&check=two'
# Default site: 301, Location: http://hausnetz.lan/api/meta?check=a%2Fb&check=two
curl --noproxy '*' -sI -H 'Host: hsb0' http://192.168.1.99/ops
# HEAD: 301, Location: http://hausnetz.lan/
curl --noproxy '*' -sS -D - -o /dev/null -X POST -H 'Host: hsb0' http://192.168.1.99/ops/
# POST on the default site: 404, no Location header.
for path in /config.js /status/status.json /inflight/ /videos/ /fleet/; do
  curl --noproxy '*' -fsS -H 'Host: hsb0' "http://192.168.1.99$path"
done
# In a LAN browser, open http://hausnetz.lan/ and perform an audited action.
# In Activity, "client" must show that Mac's real LAN IP, not nginx's bridge IP.
# Record the observed LAN/client addresses on OPS-774; mismatch blocks sign-off.
```

Compare hausnetz's PID, invocation ID and executable to the pre-switch record;
all must be unchanged. Check `adguardhome` and `compose-hsb0` are healthy and
`docker exec hsb0-home nginx -t` succeeds. From a LAN browser, verify
the human-only `/hausnetz/#/devices` convenience reaches
`http://hausnetz.lan/#/devices`. Run acceptance at `http://hausnetz.lan/`
directly, never via the convenience page.
The packaged acceptance adapter uses `http://hausnetz.lan/` directly;
retain that configured URL when applying this switch.

Rollback on hsb0 must hold the deploy lock. Use
`sudo flock -w 900 /run/hsb0-deploy.lock nixos-rebuild switch --rollback`
**only while the current generation is still OPS-774's** and its immediately
previous generation is the recorded pre-OPS-774 generation. Otherwise use the
**recorded pre-OPS-774 generation number**, replacing `RECORDED_GENERATION`
below; set the system profile and activate it under the same lock so the
rollback also survives a reboot:

```bash
sudo flock -w 900 /run/hsb0-deploy.lock sh -eu -c '
  nix-env -p /nix/var/nix/profiles/system --switch-generation "$1"
  /nix/var/nix/profiles/system/bin/switch-to-configuration switch
' sh RECORDED_GENERATION
```

Retain that generation and `/var/lib/private/hausnetz`.
It restores the old nginx mounts, HostDash override and DNS rules; expect
another short AdGuard DNS blip. Verify the old hausnetz root at `http://hsb0.lan/`,
HostDash at `/hostdash/`, `dig` for existing LAN names and the unchanged hausnetz
PID/invocation/executable. No hausnetz release rollback or state restore is
needed. Revert the routing change through the normal review path before any
later forward switch. Preparing this branch does not switch or deploy it.

Runtime status adds `hausnetz.service`, `ncps-warmer.timer`,
`ib-gateway-session.timer`, `uptime-kuma.service`, `compose-hsb0-update.timer`
and `lg-devmode-renew.timer` to `services.hostdash.status.units`. Uptime Kuma
is a native NixOS service here, not a compose container. These are lifecycle
states; an active timer proves scheduling, not the success of its last run.
In flight binds to its real serving container, `hsb0-home`, which the status
generator already enumerates. Its HTTP check probes `http://127.0.0.1:80/inflight/`
under `http.hsb0-home`, measuring the page separately from nginx's container state.
No MQTT extra is needed.

After switching, GET HostDash `/config.js`: hausnetz must declare
`url: "http://hausnetz.lan/", sameHost: false, path: "/"`, and In flight must declare
`container: "hsb0-home"`. After the next status tick (normally within 70 seconds),
GET `/status/status.json`: check the six `units` entries above, the existing
`containers.hsb0-home` entry and `http.hsb0-home` with the page's actual HTTP code.
An inactive unit or HTTP failure must remain visible; presence is not health.

The native `hausnetz.service` listens on `0.0.0.0:8377`, with TCP 8377 opened
only on `br-+` and `docker0`, never the LAN interface. Since
`v261101042314.0.0` (HNET-417) the process also answers 403 to any TCP peer
outside `services.hausnetz.allowFrom`: loopback and `172.18.0.0/16`
(`docker_default`, the bridge `hsb0-home` uses). That covers direct tailnet
access, which the firewall does not stop. If `docker_default` ever comes back
with another subnet, nginx gets 403 until the list is updated.

OPS-1013 adds permanent access at `http://100.64.0.6:8378/` for three family
tailnet nodes. The owner accepted access without a hausnetz login. Docker
publishes 8378 only on that IPv4 tailnet address. Tailscale masquerades
forwarded tailnet traffic (`ts-postrouting`), so nginx sees every tailnet client
as the `docker_default` gateway `172.18.0.1`; the separate nginx server allows
only that address, then denies all. The Headscale ACL (policy-stage2) decides
which tailnet nodes reach `100.64.0.6`; a per-node filter on the true source
address is OPS-1014.
It forwards every path to hausnetz with `Host $host:8378` (hausnetz's
same-origin check compares Origin with Host, so the port must stay); DNS, the existing LAN
servers, and hausnetz's `allowedHosts`/`hostCheck` remain unchanged. OPS-521's
existing `net.ipv4.ip_nonlocal_bind` handles the Docker/Tailscale boot race.
Which nodes get in is set by the Headscale ACL until OPS-1014 lands. Rollback: remove that server block and
the `100.64.0.6:8378:8378` compose port, retaining both LAN blocks. Acceptance:
GET `/healthz` and `/api/lights/farbspiel` at the tailnet URL return 200 from an
ACL-permitted node; LAN access and redirects behave as before.

mDNS discovery opens UDP 5353 only on `enp2s0f0`. SSDP uses fixed source UDP 1901 and opens
replies only on that same interface (`ssdpInterfaces` defaults to
`mdnsInterfaces`), never globally or on Docker bridges. UDP 1900 remains the
remote SSDP query destination, not an additional inbound opening. The module
also allows AF_NETLINK for Go interface enumeration. State starts empty in
`/var/lib/private/hausnetz` (DynamicUser, exposed as `/var/lib/hausnetz`), with no
seed. Since `v261017120723.0.0` (HNET-228) the DHCP leases are optional
enrichment: because AdGuard runs DHCP here, `discovery.leasesFile` defaults to
`/var/lib/AdGuardHome/data/leases.json`; the root `hausnetz-leases` service
(path unit on change plus a 5-minute timer) copies it to
`/run/hausnetz-leases/leases.json` (0640 root:hausnetz-leases, 8 MiB bound) and
hausnetz reads only that copy via a supplementary group. Limits: 512M memory, 50% CPU quota, nice 10.
The `br-+` iptables wildcard intentionally covers every user-defined Docker
bridge, not only hsb0-home's bridge; this round leaves that rule unchanged.

The private flake input is pinned to `4fdb77813be237290b8093b524ed62347cd9c43a`
(`v270101041140.0.0`, HNET pin 146, release sequence 218; OPS-1184).
Since pin 65, hausnetz reads floors, areas and devices from Home Assistant on
hsb1 (`services.hausnetz.homeAssistant`, http to the literal LAN IP inside
`localNetworks`; Markus's go recorded on HNET-556). It authenticates as the
non-admin HA user `hausnetz` (group system-read-only, local_only, OPS-673)
with agenix `hsb0-hausnetz-ha-token` (root 0400, LoadCredential only).
Acceptance after each switch that changes this link: a write with that token
(`POST /api/services/light/turn_on` on a non-existent entity) must get 401.
Any other status means: roll back to the previous generation and revoke the
token. Roll back pin 65 with the previous generation. A re-pin below 65 must
drop the `homeAssistant` block in the same change (older modules lack the option).
Rollback 62 -> 61 (pin `fd85516a`) has two data caveats (HNET-528 gate):
pin 61 refuses to start if pin 62 left an interrupted import
(`/var/lib/private/hausnetz/.import-commit` staging `mesh-follow.json`), and
pin 61 rejects any pin 62 export ZIP that contains `mesh-follow.json`. So:
take the `GET /api/export` backup under pin 61 before the switch and keep it
as the rollback restore artifact; run no imports during the switch window;
before rolling back, confirm `.import-commit` is absent (if present, finish or
recover the import under pin 62 first). Completed pin 62 state is safe: pin 61
leaves `mesh-follow.json` in place and omits it from its exports.
The existing passive ARP/DHCP listener stays on `enp2s0f0` with `CAP_NET_RAW`
and `AF_PACKET`; ports, listeners and capabilities are unchanged by this bump.
The web source and Starlink status keep their approved outgoing-only defaults
(on); `discovery.webCheck = false` or `starlink = false` turns either off.
The module now retries hausnetz indefinitely with a five-step 2s..60s restart
backoff, offers an empty-by-default `onFailure` hook, and limits lease copies
to 30s plus 5s stop grace. Lease-copy start limiting is disabled for DHCP bursts.

`services.hausnetz.energy.enable = true` turns on the private energy store and
the invoice reader (OPS-1089 / HNET-871; Markus's go of 2026-12-17). hausnetz
keeps the data in `/var/lib/private/hausnetz/energy` (folders 0700, files 0600).
The socket `/run/hausnetz-invoice-reader.sock` (`root:hausnetz-invoice`, 0660)
starts one confined `hausnetz-invoice-reader@` process per PDF, without network.
There is no new port, outbound connection or credential. The page has no login
yet (HNET-840), so anyone in the home network can open it, and so can the family
tailnet nodes that the Headscale ACL lets reach `http://100.64.0.6:8378/`
(OPS-1013).
Restic covers the folder; only the short-lived `current.json.pending` and
`.pending` files may vanish during a run, which Restic reports as a warning.
Never write invoice file names into tickets or logs.
After the switch: the socket is listening with that owner and mode, hausnetz is
active, and this prints the store's revision (a number; every request needs a
session header of 32 lowercase hex characters, without it the answer is 403):

```bash
curl -fsS -H "X-Hausnetz-Energy-Session: $(openssl rand -hex 16)" \
  http://hausnetz.lan/api/energy/summary | jq -e .revision
```

Rollback: remove the option and switch; the folder stays. A re-pin below 122
must remove the option in the same change (older modules lack it).

`services.hausnetz.car` (since pin 144; the go is on HNET-979) lets
hausnetz charge the car when power is cheap. It reads the car and the hourly
prices with the reading token above. For its commands it has a token of its own:
Home Assistant user `hausnetz-car` (no admin, `local_only`, no password), agenix
`hsb0-hausnetz-car-control-token` (root 0400, LoadCredential only). Home Assistant
has no finer rights, so that token could switch other devices too; the program
sends four fixed commands only: charging on, charging off, charge limit 50 to 100,
read the car again. After the installation the mode is "Aus", which sends nothing,
until someone chooses another one on the Energy page. The page has no login, so
anyone in the home network can choose it.

- **Stop the automation at once:** choose "Aus" on the page. If the page is down, stop
  the service (`sudo systemctl stop hausnetz`). Neither ends a charge that runs: the
  car keeps its last limit and its last state.
- **Stop a charge that runs:** choose "Aus" first, then stop it in the Tesla app. In
  another mode hausnetz starts it again within minutes while its plan says charge.
- **Take its right away:** delete the user `hausnetz-car` in Home Assistant; the
  token is dead at once, and the page says that it can only read. Or remove
  `controlTokenFile` and switch.
- **Way back:** choose "Aus", then the previous generation. A re-pin below 146 must
  drop `model` and `modelTurn` in the same change, one below 144 the whole `car` block
  (older modules lack them).
- **Picture:** `/var/lib/hausnetz-car/model-x.webp` (0644, at most 4 MiB), put there
  by hand and read once at the start. Its licence is for private use only: never
  into a repo or the store. Without the file the page draws a car.
- **3D model:** `/var/lib/hausnetz-car/model-x.glb` (since pin 146; 0644, at most 4 MiB),
  same place, same licence, also read once at the start: after a change restart hausnetz.
  Without the file, or in a browser without WebGL, the page shows the picture.

`services.hausnetz.sheetsDir = "/var/lib/hausnetz-sheets"` enables static HTML
sheets in Smarthome (OPS-582 / HNET-469). The module creates the directory
as `2775 root:hausnetz-sheets` and gives the service that supplementary group
and a directory-level `ReadOnlyPaths` entry. The host's memory/CPU/nice
override merges with those settings. `mba` joins `hausnetz-sheets` to publish:
write mode 0640 temporary files in that directory, atomically rename the HTML
files first, then atomically replace the `sheets.json` manifest last. Start a
fresh login after activation to acquire the group. Keep the publications
outside `/home` and `/tmp`; the service sandbox hides those locations.

The FRITZ!Box mesh source (HNET-329, Markus Desk dacb2bcf) stays off until
configured in Settings > Sources. Enabling it adds outbound requests only
to the configured FRITZ!Box. Its login state is
`<data>/fritzbox-source.json`, mode 0600, excluded from backups. No new
host-managed credential, unit, inbound listener or firewall opening is needed.
Root's SSH client selects `/root/.ssh/hausnetz_deploy` for `github.com`. This
hand-provisioned private file is a **read-only deploy key registered on
markus-barta/hausnetz**, not a Nix-managed secret. On a reinstall/recovery,
generate a new ed25519 key as root on hsb0 (0600), register only its public
half as a read-only deploy key on markus-barta/hausnetz, and remove the old
deploy key there; do not add it to Git, copy it to other hosts or grant `mba`
access.

**Who fetches the input.** `just switch` runs `nh os switch` as **mba**: the
flake evaluation (and any `git+ssh` fetch of hausnetz) happens as mba, and nh
uses sudo only for activation. The root SSH declaration therefore does **not**
serve `just switch`; it serves root evaluations only (`just nix-build`,
`just nix-switch`, `sudo nixos-rebuild`). `just switch` works because the
locked hausnetz source is already in `/nix/store` (Nix reuses a locked input
by its hash). Consequence: **after every hausnetz revision change (each pin
bump) or on a fresh store, run `just nix-build` (root) first, then `just
switch`**; if that fails, use `just nix-switch`. The
declarative known-host entry uses GitHub's published Ed25519 key. CI uses its
own read-only deploy key, repository secret `HAUSNETZ_DEPLOY_KEY`, scoped to
jobs that can evaluate hsb0, with a 0600 runner-temp key file, `IdentitiesOnly`
and pinned known_hosts. The nixcfg automation App is restricted to nixcfg
and cannot read hausnetz. Both automated lock-update jobs still exclude
hausnetz from their input selection.

For each pin bump, update the explicit revision in `flake.nix` and only the
hausnetz node in `flake.lock`; verify the release revision and NAR hash and
run the local contracts and full CI evaluation below. On hsb0, after the
reviewed change is merged and pulled, run `just nix-build` first (root fetch
and build), then `just switch`. Rollback of the current pin: see the pin
paragraph above (previous generation; a re-pin below 65 drops the
`homeAssistant` block). Historical, for the pin 60 bump only: roll back by
reverting its reviewed commit(s), restoring pin 59
`429d590760b0cb8b5742a68991714111163155fb` (`v261102165603.0.0`), its lock
node and the T99 pin/hash/time expectations. Remove `sheetsDir` and mba's
`hausnetz-sheets` membership, and restore the previous reader-group contract
and fixture. Keep `smarthomeFile` and `hausnetz-smarthome`; pin 59 supports them.
Repeat the same root-build-before-switch sequence. Retain `/var/lib/private/hausnetz` and
download a state backup from `GET /api/export` (legacy `GET /ops/api/export` redirects) on the LAN before activation;
reverting a source pin does not undo imported data. The nginx snippets
(`hsb0-home-hausnetz.conf`, `hsb0-home-hausnetz-redirect.conf`,
`hsb0-home-inflight.conf`, `hsb0-home-videos.conf`, `hsb0-home-fleet.conf`
and the shared `modules/files/hostdash-nginx.conf`) are compose restart
triggers, so a normal switch recreates `hsb0-home` when any of them changes.

For OPS's first attended switch, start from the reviewed, merged clean `main`
checkout on **hsb0**, with the root deploy key present (0600). The first root
build needs an explicit key and the literal published host key because root's
SSH declaration only arrives with this switch. Run in `bash` (the operator
shell is fish); `sudo env` preserves the command for root:

```bash
known_hosts=$(mktemp)
printf '%s\n' 'github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl' > "$known_hosts"
sudo env GIT_SSH_COMMAND="ssh -F /dev/null -i /root/.ssh/hausnetz_deploy -o IdentitiesOnly=yes -o UserKnownHostsFile=$known_hosts -o StrictHostKeyChecking=yes" \
  nixos-rebuild build --flake .#hsb0
```

Only after that build succeeds, switch (`just switch` now works as mba
because the source is in the store; OPS's first switch used `sudo nixos-rebuild
switch` with the same explicit key). The build also verifies the Go/npm
fixed-output hashes under nixcfg's followed nixpkgs pin. After switch, test the
declarative root SSH path (used by later root builds) without that temporary
override:

```bash
sudo ssh -G github.com | grep -iE '^identit'
sudo ssh -T git@github.com
```

Expect the hausnetz deploy-key greeting (`Hi markus-barta/hausnetz!`); GitHub
returns status 1 even on successful authentication because it offers no shell.
Check resolved identities because root's personal SSH config is read first.

hsb8 has no hausnetz access either: seed the source before a build there
(hsb8 RUNBOOK, "hausnetz"). CI's full fleet evaluation remains mandatory and includes hsb0.

`ncps-warmer` runs as `mba`, which has **no hausnetz access**. Warming hsb0 can
work only while the pinned private source is already available to that user;
a root pre-fetch does not grant access or guarantee a cache hit for `mba`.
After cache eviction, its evaluation/dry-run may fail. The unit logs that
failure, continues warming the other LAN targets, and exits non-zero rather
than claiming hsb0 is already cached. Inspect `journalctl -u ncps-warmer`;
do not distribute the root deploy key to make this optional warm succeed.

OPS-600: only mbp2607 opts into skipping GitHub source downloads refused with
HTTP 401/403/404, logging the owner/repo warning and a final list of skipped
hosts; hsb0 and hsb1 retain their existing failure behavior. Other mbp2607
failures still fail the unit and log the last five error lines with URL query
strings removed.

### Guarded hausnetz CD (OPS-705 / OPS-752 / OPS-753)

**Switched off since OPS-1184** (`allowLive = false`, and `enable = false` on mbp2607): releases come with `hausnetz-version`,
see "A new release without a switch". It was last used on 2026-12-06 and will be removed; what follows is history.

The host configuration opts hsb0 into `allowLive = true` and mbp2607's two-minute
launchd agent into `enable = true`, `mode = "live"`, with the packaged acceptance
adapter and `acceptanceUrl = "http://hausnetz.lan/"`. This is OPS-705 point 4,
LEAD go 2026-11-27: **host-inert hausnetz pins only; first three live runs attended**.
These settings become effective only through the reviewed merge and operator
switch on each host; editing them does not activate CD. Module defaults remain
`allowLive = false`, orchestrator `enable = false`, `mode = "dry-run"`.
Stop immediately on the Mac:
`hausnetz-cd --disable --reason 'operator requested CD stop'`. This works during
a tick and persists across restarts. A stop observed before backup acknowledgment
withholds the acknowledgment: the live executor exits before switching with
`backup_copy_not_acknowledged` and needs no rollback. A stop observed before an
acceptance decision write forces FAIL. If a stop lands during the backup ack SSH
write (up to 45 seconds), one switch may proceed; the next poll sends FAIL and
the executor rolls back. If the stop lands during the SSH write of
an already-decided PASS (up to 45 seconds), that one PASS may still be consumed;
the next poll cannot undo a completed pass. After switching, a pending live
executor receives FAIL and rolls back (or rolls back at its deadline if unreachable).
A rehearsal honors FAIL before switching, or finishes its own rollback if already
switched. Stopped reports record `operator_disabled`. Outcomes caused by the stop
remain retryable after clearing it; if the executor already started, its revision
tombstone refuses the same nixcfg main (`revision_already_attempted`). Retry at a
new nixcfg main instead. That refusal does not tombstone the hausnetz target.
Real failures, including checker FAIL and rollback failures, keep their target
tombstones even when a stop is also seen.
A malformed stop marker fails closed and logs once per tick. Alarm/report retries
continue while stopped after reconciliation, outside an acceptance window.
Resume is OPS only, after recovery inspection, with
`hausnetz-cd --clear-disable --reason 'operator inspected recovery and readbacks'`;
this clears only the operator stop and requires no pending run. The separate
rollback/unknown/acceptance safety latch stays in place. After independently
inspecting its cause, clear it explicitly with
`hausnetz-cd --clear-disable --latch --reason 'operator inspected safety latch'`.
Each command prints which stop/latch it cleared.

A prior controller's live child group or malformed child record blocks ticks and
clear-disable/clear-failed (the clear commands exit non-zero with the reason).
After inspecting the recorded pid/pgid and verifying the group has exited, recover
with `hausnetz-cd --clear-child --reason 'verified previous child group dead'`.
This recovery is lock-free. It refuses live or unverifiable records; a malformed
record requires
`hausnetz-cd --clear-child --force --pgid <verified-group> --reason 'operator verified recorded group dead'`.
Force verifies pgid liveness only, for the supplied pgid and every readable
recorded pgid; it does not verify pid identity. An unparseable record can be
cleared only with an explicit `--pgid` whose group is verified dead.
TERM cancellation gives adapters up to three seconds before KILL. Descendants
which create their own session with setsid are outside the tracked group.
A reused group leader PID remains a fail-closed block requiring inspection.
Disabling the timer option and applying Home Manager also pauses future ticks. A detached executor finishes its transaction;
pausing the timer does not interrupt recovery. Apply live settings only in the
coordinator's approved order after the attended dry-run/rehearsal evidence and
HNET-570 readiness are verified: **switch hsb0 first, then mbp2607**. An executor
`live_disabled` refusal stays retryable with one alarm per pair; it never
tombstones the pin. The OPS-752 builder does not deploy them.

The gates compare with the **running** `source_revision` from
`/etc/pharos-deployment/evidence.json`, never a merge parent:

- G1 permits only the hausnetz URL/adjacent comments, its lock leaf values, and
  the existing RUNBOOK/T99 pin lines. Regular files may be 0644 or 0755, with
  unchanged modes. An unchanged running hausnetz pin is silently ignored.
  If source fetches or running evidence are unavailable before the pair is
  known, the tick writes only a local diagnostic and retries next time: no
  ticket comment, attempted reservation or failed-target tombstone. The log line
  `tick skipped; source or running evidence unavailable at=<UTC time> phase=<phase> reason=<word>`
  names `fetch` (nixcfg source), `evidence` or `generation` (reads from hsb0)
  and the closed reason word, never command output. After six
  continuous hours it raises one preflight alarm through the mac-lead mailbox and
  csb1, including in dry-run mode. A successful preflight resets that episode.
  After a fully evaluated tick, the controller caches the nixcfg main revision
  and running revision. With unchanged main it re-reads running evidence at most
  every 30 minutes; main movement invalidates the cache immediately. Failed
  preflight/fetches remain retryable and do not populate this cache.
  An executor failed-unit preflight refusal backs off for 30 minutes for the
  same main/running pair; either revision changing triggers immediate evaluation.
  Every controller G1 refusal is retryable: it writes no attempted reservation
  or failed tombstone. The controller sends exactly
  `hausnetz-cd paused: G1 <reason>, running <short rev>, main <short rev>, expected pin <short pin>; operator: RUNBOOK §catch-up`
  once on the release ticket and through the existing alarm routes, including
  Telegram. G1 refusals in dry-run/trial mode are local output only: no alarm,
  ticket line, reminder or marker; they still save preflight recovery and the
  evaluated cache, and a change from dry-run to live forces re-evaluation.
  A persistent marker set (newest 200 entries)
  deduplicates by (running nixcfg revision, expected pin, G1 reason), including
  across restarts. A change to any key part permits a new alarm; main movement
  alone does not. While the same pause remains open, one reminder per 24 hours
  goes to the same channels and the release ticket:
  `hausnetz-cd still paused since <UTC time of first alarm>: G1 <reason>, main moved <N> commits since; running <short rev>, expected pin <short pin>; operator: RUNBOOK §catch-up`
  The first-alarm time/main and last-reminder time survive restarts. N counts
  first-parent commits since that main revision (bounded to `1000+`; `?` if Git
  fails or times out). The off switch, operator stop and unknown/safety latch
  suppress G1 notifications, including queued ones. Stable IDs live in queue
  and receipt metadata; text-only transports cannot carry them separately, so
  indistinguishable duplicates after a delivery-before-receipt crash are accepted.
  Unchanged main/running pairs use
  the evaluated cache; running evidence is checked each tick so an attended
  switch triggers re-evaluation immediately. The controller computes no
  catch-up target. After recording the pause it fetches the running and the
  expected hausnetz revision into its clone, so an acceptance by hand finds its
  checker; a failed fetch is only logged and leaves the pause as it is.
  The executor's own baseline/G1 recheck still writes attempted/failed
  tombstones on refusal; the controller's retryable behavior does not apply there.

  #### catch-up

  On a "paused: G1 …" alarm, a **human decides** how to proceed.
  A "still paused since …" reminder means the same pause remains unresolved;
  inspect its reason and running revision and follow the matching route below.
  - Pin-scope/extra/mode refusals: a human decides between safe catch-up and
    an attended release, or fixes the pin PR.
  - `command_failed`: usually the running rev is not an ancestor of main;
    check hsb0's actual running revision before choosing a recovery route.
  - `command_unavailable_or_timeout`, `unreadable_json`,
    `unsafe_state_directory`, `input_error`: local/transient failures; the next
    ticks re-check automatically. Investigate locally if reminders persist.

  Commits after the pin, being two or more releases behind, or a pin PR carrying
  extras require an attended release through the normal process, or fixing the
  pin PR. The **release commit** is the **first-parent commit on main that moves
  the pin**. For other cases, identify it and inspect its first parent
  (`<release>^1`). If that parent equals hsb0's running revision, there is nothing
  to catch up: use an attended release or fix the pin PR.
  If that parent holds the running hausnetz pin,
  MAC-LEAD or OPS may
  perform a normal attended hsb0 catch-up switch to **exactly `<release>^1`**,
  including backup, dry-activate and deployment-evidence/running package
  read-back. Before activation, the closure diff against the running system
  must show **NO hausnetz store path change: all hausnetz paths must be SAME**.
  **If any hausnetz path differs, STOP** and arrange an attended release through
  the normal release process. After a safe catch-up switch, the next tick
  re-evaluates the same release through ordinary strict G1 over running..main,
  G2/G4, acceptance, the data guard and rollback.
  If that parent does not hold the running pin, use the normal attended release
  process, or fix the pin PR.
  **While a release is pending, never use main HEAD as the catch-up target:**
  it already includes the pin and would install the release outside those CD gates.
  The operator's decision of 2026-11-29 (Desk
  `3ff56b59-03fb-4dc4-baaa-46317fb1af47`) makes hsb0 the sole exception to
  the 2026-11-28 standing rule that private hosts switch to current main, even
  with drift, only while a hausnetz release is pending: main's hausnetz pin
  differs from the pin hsb0 runs, whatever the reason (G1 pause, G2 refusal,
  waiting for or past an attended ack, or manual handling by decision).
  While pending, hsb0 catch-up switches to exactly `<release>^1`; without
  a pending hausnetz release, the current-main rule applies to hsb0 too.
  After G1/G4 pass, a release changing the acceptance checker or another
  non-inert path (for example r88's `scripts/qa-acceptance.mjs`) is refused at G2 with
  `G2_prepare_exit_1`: the controller writes attempted + failed with status
  `manual`, one ticket line, no alarm and no ack; the lead switches it by hand,
  and if main later pins that same revision again while hsb0 runs another one,
  it stays skipped until `--clear-failed`.
  If a G1-paused release is rolled back by hand, revert the pin or run
  `--disable` so a later catch-up cannot make CD deploy it again.
  For G1 tombstones written before this retryable behavior, OPS first checks
  the reason and release diff, then uses the existing attended
  `hausnetz-cd --clear-failed <hausnetz-rev> --reason 'operator verified G1 recovery'`
  recovery command if appropriate; old tombstones are not migrated automatically.

- The Mac maintains and fetches a **full-history working clone** under
  `~/.local/share/hausnetz-cd/hausnetz`. Nix must be on PATH. G2 runs
  `nix run --offline --no-write-lock-file "git+file://<percent-encoded-clone>?rev=<running>#cd-prepare" -- --repo <clone> --rev <new> --running <running>` (600 s budget).
  The clone is checked out at the running hausnetz revision, so the running
  release's explicitly pinned checker grades the candidate. Its app PATH supplies
  git and esbuild; nix comes from the orchestrator. It runs no repository code. An independent
  `git merge-base --is-ancestor <running> <new>` check must pass first.
  Exactly one JSON object must report exit 0, the expected rev and locked
  narHash, a valid package CalVer, `persisted_ok = true`, unchanged manifests,
  matching 64-hex manifest digests, `changed_paths_total == 0`,
  `changed_paths == []`, `checker_rev == running`, and `problems == []`.
  The exact stdout keys are `rev`, `narHash`, `version`, `persisted_ok`,
  `manifest_changed`, `manifest_sha256`, `running_manifest_sha256`,
  `changed_paths`, `changed_paths_total`, `checker_rev`, and `problems`.
  `changed_paths` is a sorted array of at most 100 strings; `changed_paths_total`
  is an integer (`-1` means no diff taken and always requires manual handling).
  Missing app, missing/unknown keys, schema drift,
  extra output or any error is manual. Exit 1 (manual), 2 (bad usage), or any
  other nonzero exit is manual. The JSON `changed_paths` and `problems` are
  retained in the result and log line, including manual outcomes, bounded to
  20 entries of at most 200 characters per list. Truncated lists end with an
  explicit `+N more` entry. The same bounds apply to alarm evidence and ticket
  arguments, even if the checker schema is invalid.
  The app does not fetch and refuses shallow/non-descendant revisions.
  Health reads `/api/meta`'s `capabilities_sha256` and compares it with both
  cd-prepare's trusted digest and `sha256(GET /api/host-capabilities response bytes)`.
  A hausnetz fetch failure after G1 is reported as `fetch_failed` with G1 still
  passing. It is reported once per pair and retried on a later tick without a
  failed-target tombstone. Actual gate failures keep the no-automatic-retry rule.
- G4 requires byte-identical hausnetz `nix/`, `flake.nix` and `flake.lock`
  between those revisions. A module change always needs a human; its reason is
  `G4_nix_changed`, while `command_failed` is a git error. The release ticket says
  `G4:manual (nix files changed)` or `G4:manual (git command failed)`. G4 runs before
  cd-prepare. The controller passes the validated version/manifest digest to
  the executor alongside the gated running nixcfg revision. A changed baseline
  makes the run manual. G2 and G4 are labelled `controller_evidence` in executor
  status, with the supplied baseline, target, version and manifest digest;
  they are not repeated app runs on hsb0.
- After the root build (`--max-jobs 1 --cores 2`), G3 permits only the hausnetz
  replacement and named `etc`/deployment-evidence closure churn. Added or removed
  secrets (including `hsb0-hausnetz-ha-token.age`) fail the gate. Dry-activate may
  stop/start/restart only hausnetz/polkit and reload only dbus-broker. All output
  is parsed, including stderr; unknown lines, extra units and errors are manual.
  Only SGR colour escapes are stripped; other escapes/control characters fail.
  `diff-closures` hides same-version changes under 8 KiB. G4 guards module changes
  that this closure summary cannot reveal.
- G5 vm-test reads the hosted `vm-test.yml` workflow via the existing `gh` auth
  on mbp2607 (`gh api`, GET only, no new token). The newest returned workflow run
  must be for the exact candidate hausnetz revision, completed with conclusion
  `success`. A completed run with `failure`, `cancelled`, `timed_out`,
  `action_required`, `neutral`, `skipped`, `stale` or `startup_failure` permanently
  fails that hausnetz revision in the controller, before starting the executor.
  After inspecting the cause and verifying a successful workflow rerun for that
  exact revision, an operator can run:
  `hausnetz-cd --clear-failed <40-character-hausnetz-rev> --reason 'operator verified successful workflow rerun'`.
  This requires no pending executor, records time/revision/reason, and clears
  the controller's failed revision and associated attempted-pair tombstones,
  including entries outside the newest-200 summaries. It preserves reports,
  other revisions, the disable latch and executor-side attempt tombstones.
  The next tick reevaluates all gates; this command grants no live approval.
  Missing, pending, mismatched or unavailable API evidence refuses live
  execution before starting the executor. A G5 outage is retryable:
  `vm_test_wait` never reserves the pair or marks the hausnetz revision failed.
  Later ticks retry the bounded API call; after `vmTestWaitTimeout` (1800 s by
  default), one alarm reports the continuing wait. A successful G5 resets the
  outage. Repeated hausnetz fetch failures also persist the preflight-outage
  reset, even when their report has already been sent. `fetch_failed` is a
  controller status and is rejected at the executor-result boundary.
  Dry-run records G5 and
  its reason but continues the build/report even when G5 is manual.

Dry-run builds and checks gates, then reports proposed actions with
`acceptance: not_run`. Export and acceptance run only in live mode. The explicit
operator rehearsal below can switch the identical running system and send TEST
notifications while both live gates remain disabled. The executor rechecks G1,
the running system after G3, and the running evidence/system/profile immediately before
switching, after the backup-copy acknowledgement.

For one attended full-chain trial with the timer still disabled, configure the
release ticket (`inspr.hausnetzCdOrchestrator.releaseTicket`) and apply the
reviewed Home Manager package, then run:

```bash
hausnetz-cd --once --dry-run
```

Both flags are mandatory. This overrides timer enable and forces dry-run even
if the saved mode is live. It runs G1/G2/G4/G5, starts the dry-run executor on
hsb0 for build + G3, polls to completion and writes the ticket line. It refuses
an existing live pending transaction; it cannot resume a live switch, export
or send Telegram for a dry run. This one-shot trial does **not** reserve the
running→target pair, create an executor revision tombstone, or blacklist a
revision on a trial failure. A subsequent normal live tick can deploy that pair.
Existing failed-revision tombstones still apply.
Unsubstituted source entrypoints refuse execution, even if a file literally
named `@CONFIG@` exists in the working directory.

**Every manual hsb0 switch must hold `/run/hsb0-deploy.lock`**, including the
manual examples elsewhere in this RUNBOOK. Run `just switch` as mba; the
`switch`, `switch-simple` (alias `ss`), `nix-switch`, `nix-build`, `test`,
`flake-rebuild-current`, `rollback` and `cleanup` recipes enforce the same lock
on hsb0 only, including the entire cleanup/GC body. They wait up to 900 seconds
and fail closed if busy or if the hostname cannot be determined. Before the module has
created the lock file, they print `no hsb0 deploy lock yet` and proceed.
The root-owned lock is 0644 so mba can open it; the executor preserves its mode.
While the lock is held, the weekly `compose-hsb0-update.service` ends without a
change (`compose update skipped`, exit 0, OPS-789).
The weekly `nh clean` GC runs without the deploy lock. This is safe because the
executor's old-system indirect GC root and new-system build output root protect
both systems throughout the transaction and remain after completion.
An inherited lock from the manual wrapper is reused to avoid nested locking:

```bash
sudo flock -w 900 /run/hsb0-deploy.lock nixos-rebuild switch --flake /path/to/nixcfg#hsb0
# Or, from the reviewed checkout:
flock -w 900 /run/hsb0-deploy.lock just switch
```

Run root recipes directly without an outer flock: `just nix-switch`,
`just nix-build` or `just test`. Those recipes take the lock under sudo, which
closes inherited descriptors. The helper detects an ancestor holding the lock
and refuses immediately with a clear message, instead of waiting on itself.

Hold it around the entire build/switch, and around both profile selection and
activation for a manual rollback. A busy lock skips the CD run and may retry.
The transient root unit uses Nice=19, CPUQuota=200%, IOSchedulingClass=idle,
MemoryHigh=1G and MemoryMax=1500M. Its runtime observation limit exceeds the
shared executor/poll budgets. Polls are 15 s apart, with up to five minutes of
SSH retries before an UNKNOWN alarm. Activation has no killing timeout;
KillMode=process and SendSIGKILL=no keep systemd from killing the activation
child. A hung switch retains the deploy lock and requires operator inspection.

Root-only status and the latest export live in `/var/lib/hausnetz-cd/` (0700).
Status/export files are 0600; acknowledgement files are made 0600 if possible.
Each executor first writes `starting` with its run ID; inspect
`sudo cat /var/lib/hausnetz-cd/results/<run-id>.json`. Status includes phases,
timestamps, old/new systems, package proofs, expected version/manifest digest,
gates, health, backup and rollback. The controller accepts only its own run ID.
Dry-run status records `memory_peak_bytes` from the running transient unit's
systemd `MemoryPeak` after build/G3; the same value appears in the ticket line.
Unavailable accounting is explicit (`null`, with `memory_peak_reason`), never
treated as zero. `MemoryAccounting=yes` enables the observation; the existing
MemoryHigh/MemoryMax settings are unchanged in this readiness round.
Pre-lock refusals are terminal `manual` records. A duplicate run ID preserves
the original status and writes its terminal refusal under `refusals/<run-id>.json`.
Nix builds use `--out-link /var/lib/hausnetz-cd/new-system`; the recorded old
system has an indirect GC root at `/var/lib/hausnetz-cd/old-system`. Both roots
remain through completion and are replaced only by a later locked transaction.
The Mac's state is `~/.local/share/ops-qa/state/hsb0-hausnetz-cd.json`;
exports are `~/.local/share/ops-qa/hsb0-hausnetz-exports/` (newest 20).
`failed`, `attempted` and `reports` retain the newest 200 entries. Durable
`hausnetz-cd-ledger/` tombstones beside the state prevent retries after pruning:
attempts are keyed by running→new hausnetz rev. Only an ack timeout and the
`revision_already_attempted` refusal after a stop are scoped to that nixcfg main.
Everything else is pair-wide, including G2, G4 and executor gate refusals and
`deploy_lock_missing_or_unreadable`; these also mark the target rev as failed.
Failed target revs stay blocked even if another nixcfg commit pins them again.

`attempt history malformed or unreadable; pair blocked` means the controller
cannot safely interpret the pair's attempt history and blocks it without sending
an alarm. Check the ledger file and the `failed` list first. `--clear-failed`
removes the attempts of **every** running→target pair with that target, `trial-`
keys included, and the target's failed tombstone: in the state file and in
`hausnetz-cd-ledger/attempted/` and `hausnetz-cd-ledger/failed/`. It would
therefore also reopen a genuinely failed release.

Every completed acceptance adapter invocation keeps sanitised JSON at
`<cache_dir>/acceptance-evidence/<run-id>.json` (the Mac's configured cache),
written by same-directory atomic rename with directory 0700 and file 0600;
symlinked cache/evidence directories and destination files are refused. Only
the newest 20 run JSON files by mtime are retained. Checker fields are kept:
schema, verdict/readiness, versions/capability hashes, server counts, view
states, CSP directive names, error counts/text, request diagnostics and timing,
or the adapter's infrastructure object. At every level, keys containing
cookie, authorization, token, secret, password or header (case/punctuation
insensitive) are dropped; query/fragment suffixes and URL userinfo are stripped
from strings and keys. Strings/keys are capped at 500 characters, arrays and
objects at 50 entries, nesting at 16 and traversal at 2000 values (excess values
become `[truncated]`). Unparsable stdout keeps only `unparsable`, its UTF-8 byte
count and SHA-256, never raw bytes. The controller result and per-run
`hausnetz-cd-ledger/acceptance-evidence/<run-id>.json` record the path or
`not_stored: <closed reason>` and `evidence_not_stored` warning. Evidence or
ledger failures never change pass/fail/infra decisions; a ledger failure is
reported as `ledger_unavailable` in the result, with any stored path retained.
An adapter killed before returning stdout records `not_stored: no_stdout`.

Live mode requires a parsed, nonempty local `/api/export` backup (JSON or ZIP),
copied and checksum-acknowledged by the Mac. Before switching, the executor
records OLD and NEW binary store paths and package versions from each system's
hausnetz unit ExecStart; NEW must match cd-prepare's version. Within 120 s after
switch, **all** of these must hold on hsb0:

- `/proc/<hausnetz.service MainPID>/exe` resolves to the recorded NEW binary;
- loopback `GET /api/meta` returns HTTP 200, the recorded `.version`, and
  `.capabilities_sha256` equal to cd-prepare's `manifest_sha256`;
- loopback `GET /api/host-capabilities` returns HTTP 200 and its exact response
  bytes have a SHA-256 equal to `/api/meta`'s `.capabilities_sha256`;
- loopback `GET /readyz` returns HTTP 200, JSON `ok == true`, the expected
  `.version`, and exactly four `.checks` keys: `instance`, `engine`, `site`,
  and `ui`, each literal JSON `true`. Missing/extra checks and truthy numbers,
  strings, arrays and objects fail.

A mismatch, missing path, unreadable value or timeout fails closed and rolls
back to the recorded OLD system, verified with the same OLD path/version/readiness
proof. `/healthz` is only liveness. `requireReadyz` defaults to true; setting it
false refuses live mode. No configurable version endpoint or rev field remains.
The existing local bot reports `auto-rollback` or `ROLLBACK FAILED`. Rollback
failure also persists a Mac alarm and invokes the configured independent csb1
sender without moving credentials. Rollback and six-hour preflight alarms send
the same short revision/generation/reason message on stdin to `mac-lead` only.
The remote endpoint comes only from the local, non-repo file
`~/.config/inspr/mbx-remote` (`mailboxRemoteFile` option); nixcfg supplies no
default mailbox host. This file is not a secret, must stay outside nixcfg, and
contains exactly three `key=value` lines: `host`, `port`, and `user`, in any
order. Set them to the coordinator-confirmed hostname/IP, port (1–65535), and
SSH user (`[a-z_][a-z0-9_-]*`). Duplicate/extra/missing keys, comments, blank
lines, whitespace, shell syntax, and invalid values reject the whole file.
The remote command is:

```bash
ssh -T -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes \
  -p <port> <user>@<host> \
  'PATH=$HOME/.local/bin:$PATH mbx send <recipient> -f mac-ops -t <ticket> -m -'
```

If the file is missing/invalid or the remote send fails, the message
also goes to the local mailbox via `~/.local/bin/mbx send <recipient> -f mac-ops
-t <ticket> -m -` (`localMailboxCommand` option). Mailbox failure cannot suppress
the independent Telegram attempt. Route failures are
logged by route/recipient without endpoint values or command diagnostics.
`secondaryTelegramCommand` defaults to SSH to csb1 running
`sudo -n /run/current-system/sw/bin/hausnetz-cd-alert` with the message on stdin.
That one-shot sender reads csb1's existing `csb1-watchtower-env` notification
target in-process; no credential leaves csb1 or enters process arguments/logs.
csb1 is attempted exactly once per event, including fallback events; its failure
is logged. The optional `alarmCommand` local hook is retained. Before go-live,
set the approved release ticket and local endpoint file, then run once on the
Mac:

```bash
hausnetz-cd --test-alarm
```

This explicit mode sends one `TEST` message to the remote mac-lead mailbox,
the same fallback rules, and csb1 Telegram, even while the timer is disabled.
Confirm receipt at mac-lead and in Telegram and inspect route-failure logs.
It does not read/write deployment state, overwrite the persisted alarm, create
deploy/cache/export paths, or contact the deployment target. It refuses
`--once`/`--dry-run` combinations. The separate live gate was approved on
2026-11-27; preserve the attended policy and verified alarm routes when applying it.

One failed alarm route does not suppress the other routes. The existing hsb0
hausnetz-bot path is unchanged. A running result with an inactive/unknown
unit becomes failed/UNKNOWN once, stops polling, and cannot auto-retry. Dry-run
records the result without alarming; live sends `ROLLBACK STATUS UNKNOWN`.
The explicit rehearsal/test commands, persisted disabled-latch notification,
and six-hour preflight outage can alarm while the configured mode is dry-run.
A durable outbox retries ticket delivery without repeating deployment, with a
maximum of five attempts per report. Exhaustion logs once locally and keeps
the unsent report under `hausnetz-cd-ledger/outbox/`, even after its bounded
state summary is pruned; later ticks do not send a sixth attempt.

#### Operator rehearsal A / B (go-live gate 6)

Keep `allowLive = false` and the orchestrator timer disabled. Install the reviewed
packages on both ends through the normal operator release process first. These
commands are intentionally operator-run only; no timer selects rehearsal mode.
Orchestrator commands run only from the operator's shell or launchd with a working SSH agent.
Configure the existing release ticket, hsb0 bot credential, mailbox endpoint and
independent csb1 sender, then run on the Mac:

```bash
hausnetz-cd rehearse --variant A --reason 'operator verifying rollback health and readbacks'
# Inspect the completed result and confirm the single hsb0 bot message first.
hausnetz-cd rehearse --variant B --reason 'operator verifying rollback failure alarms and latch'
```

`--reason` is mandatory: quote it as one shell argument, use nonempty text
(after trimming), at most 500 characters, and no control characters. The reason
is retained as `rehearsal_reason` in the controller result/report and ticket line.
Before writing state or creating a token, the controller checks alarm routes
from the invoking shell without sending a message: it replaces the csb1
`secondary_telegram_command` remote command with `true`, and runs SSH `true`
against the remote mailbox endpoint when its local `mbx-remote` file exists.
An absent endpoint file leaves the existing local mailbox fallback in use;
an invalid file or failed probe refuses with `alarm route unavailable: <route>`.

After these checks, the controller creates a random, run-scoped one-shot token and writes it into
hsb0's private state directory before giving it to the detached executor.
`hausnetz-cd-execute rehearse --variant A|B --token <one-shot> --run-id <run-id>`
is the executor contract; it accepts no target revision argument. Missing,
incorrect, reused or malformed tokens refuse. The executor consumes the token
under `/run/hsb0-deploy.lock`. Neither rehearsal builds NixOS. It resolves only
the running nixcfg source's hausnetz pin through the existing source cache,
binding the package proof to that running revision; source unavailability
aborts. Its target closure is **exactly** `/run/current-system`, proved again
before activation and before rollback. It invokes the same real
`switch-to-configuration switch` and automatic rollback paths as live delivery.
It leaves the profile on its recorded generation rather than calling
`nix-env --set`, so **zero extra generations are expected** (even an identical
extra generation is rejected by this implementation).

Before switching, the running system must pass its original health proof and
`dry-activate` must report no units to start, stop, restart or reload. Unknown
output, an action line, nonzero exit or timeout aborts without a switch. Both
forward activation and rollback use this empty-activation gate. The executor
accepts the exact chatter line `Not checking switch inhibitors (action = dry-activate)`
alongside `would activate the configuration...`; unit lines and unknown lines
still abort, including when mixed with this chatter. The executor
records `readback_before`, `readback_after_switch` and `readback_after`:

- `nix-env --profile /nix/var/nix/profiles/system --list-generations`, the profile
  symlink and resolved `/run/current-system`;
- the resolved boot default and its complete entry (including kernel, initrd,
  init and system paths), GRUB settings and `grubenv` saved/next selectors, or
  systemd-boot `loader.conf`, entry bodies and `bootctl --json=short list`
  default selection (including EFI overrides). Missing/ambiguous defaults or
  entries refuse. Every non-default entry must also match, except removal of a
  generation absent from the system profile; those removals are recorded in
  `removed_stale_boot_entries` and the ticket line. This permits cleanup of
  boot entries left stale by weekly `nh clean`, without permitting additions
  or changes to surviving entries;
- hausnetz.service `MainPID` and `InvocationID`, both required and compared.

Inspect the complete readbacks in the Mac's latest `reports` result and the
root-owned `results/<run-id>.json` on hsb0. Readbacks must match except for
those explicitly reported stale boot-entry removals;
hausnetz must retain its PID **and** invocation ID. Any drift or unavailable
readback yields `rehearsal_aborted` and a `TEST (no action): REHEARSAL ABORTED`
alarm through the normal mailbox/csb1 chain. Drift stops any further switch;
do not repeat a rehearsal until the operator has inspected it.

A deliberately wrong expected hausnetz revision (the all-zero sentinel) makes
the forward health check fail against the recorded running pin. The same
revision comparison is a proof-to-expected consistency check in normal live
health; G1 already binds both values to the lock pin. Live health independently
checks the process executable, version, capabilities and readiness, and the
switch path verifies the running nixcfg deployment evidence. Variant A then
activates the recorded old system
(the same closure and generation) and passes its original health proof:
`status=rolled_back`, `rollback=succeeded`, `rollback_health=pass`.
Variant B also sets the old proof's expected revision to the wrong sentinel:
the real rollback activation still runs, its health proof fails, and `status=rollback_failed`
engages the persistent disabled latch. The service itself must remain healthy
and unchanged in both variants; only the supplied expected proofs are wrong.

Exact expected notification counts with healthy delivery routes:

| Variant | hsb0 bot Telegram | csb1 Telegram |         mbx messages | Final status      |
| ------- | ----------------: | ------------: | -------------------: | ----------------- |
| A       |                 1 |             0 |                    0 | `rolled_back`     |
| B       |                 1 |             1 | 1 (to mac-lead only) | `rollback_failed` |

**Every** rehearsal notification starts with the exact `TEST (no action): `
prefix. There is one hsb0 bot send attempt, never a second bot message for the
latch. B's full chain uses remote mailbox delivery and the existing fallback:
missing/invalid endpoint means one local mbx attempt instead of a remote send;
if the remote mac-lead send fails, the local mac-lead mailbox is additionally
attempted (one remote + one local attempt, possible duplicate receipt).
csb1 is attempted once in every B outcome, including fallback. The optional
local alarm hook also receives the TEST prefix. Each rehearsal has its own
ticket result line and never reserves a production revision pair.

#### Persistent disable latch and attended live releases (gate 7)

The operator stop marker is atomically written with mode 0600, reason, ISO time
and `operator: true`, without taking the tick lock. Each tick merges it into the
latch and each reconcile poll checks it again. Operator stops log once per tick
and do not send `CD DISABLED`. Clear-disable waits up to five seconds for the
tick lock; contention reports `busy: a tick holds the lock; retry`.
Controller children have durable PID/process-group ownership records. TERM/INT,
errors, timeouts and normal exit cancel their entire groups. A surviving earlier
group quietly blocks new ticks; after 30 minutes one alarm is durably queued.

The first `rollback_failed`, including B, every live/rehearsal controller `unknown` outcome
(interrupted switch, executor crash, status unavailable or poll timeout), and
any rehearsal drift/unreadable readback after a switch durably write `disabled`
with the reason in the Mac state **before** reporting the alarm. Every later
tick, including
`--once --dry-run` and operator rehearsal, refuses to start work while latched
and logs the refusal. The triggering failure is the one alarm event; subsequent
ticks do not repeat it. Dry-run `unknown`, including `--once --dry-run`, does
not set a latch or send an alarm. An unannounced persisted latch alarms once.
Alarms are durably queued before marking them announced. A receipt is written
only after at least one delivery route succeeds; total delivery failure keeps
the alarm pending for the next tick. This also applies to `CD DISABLED`.
A crash between delivery and receipt can repeat a message with the same stable
`alarm_id`. Disable
cannot clear itself after a restart, success, dry-run or a changed revision.
Before clearing an uncertain result, the operator must read the executor's
**final** root-owned result on hsb0, including `status`, `phase`, `rollback`,
`rollback_health` and `reason`, and confirm that its systemd unit is inactive or
failed. The executor may have finished rollback after the controller stopped
polling. On hsb0, run `sudo cat /var/lib/hausnetz-cd/results/<run-id>.json` and
`sudo systemctl show hausnetz-cd-<run-id>.service --property=ActiveState --value`;
inspect the current system/profile and rehearsal readbacks as appropriate.
An active/deactivating unit or unavailable final result is unresolved: keep the
latch set. After inspection, with no pending executor, clear it explicitly:

```bash
hausnetz-cd --clear-disable --reason 'operator inspected recovery and readbacks'
```

A nonempty reason is mandatory and is retained with the time. This command
preserves attempted/failed history; clearing the latch does not authorize
retrying a failed release. Do not clear a pending/uncertain active switch.

The first enabled live tick initializes `attended_remaining` to **3**, persisted
across restarts and mode changes. Until it reaches zero, each live run stops
at `pending.phase=awaiting_ack`, exposes `pending.run_id` as its run token, and
alarms `awaiting attended ack`. The operator must write the exact run token
into a matching file beside the Mac state within `attendedAckMinutes` (30 by
default):

```bash
umask 077
printf '%s\n' '<run_token>' > "$HOME/.local/share/ops-qa/state/ack-live-<run_token>"
```

The next tick checks the token, rejects symlinks/wrong tokens, and passes a
run-scoped acknowledgement to hsb0 before starting its executor. The executor
independently refuses a live switch without that acknowledgement. Before the
first three successful releases the controller never creates this approval
without the operator file; afterwards it can acknowledge automatically.
Awaiting-ack alarms include the recorded generation, reason, run token and
exact file-writing command. There is no executor start or switch while waiting.
At the deadline the controller alarms
`ack timeout, nixcfg main paused; later main needs fresh ack; use --disable to stop CD`,
completes `ack_timeout` and pauses that nixcfg main only. Late files do not
restart it. A later main with the same hausnetz pair requests a fresh ack in
attended mode; the executor still requires its run-scoped acknowledgement.
If the operator means **no**, use `hausnetz-cd --disable --reason '<reason>'`
to stop CD until explicitly cleared. `--clear-failed` opens a retry path; it
does not stop CD.
Only a completed, healthy **and acceptance-green** live release decrements the
counter. Dry-run, rehearsal, timeout, failed switch and rollback do not.

After an operator stop is explicitly cleared (OPS-748), the executor's
reservation of that nixcfg main on hsb0
(`/var/lib/hausnetz-cd/attempted/<nixcfg-rev>.json`) decides:

- **It still exists** (usual once the executor had started): the controller makes
  one attempt at that same main through all gates. In attended mode it requests
  an ack before starting the executor, which then refuses the already-attempted
  revision. The controller reports that refusal once; further ticks at that main
  repeat neither gates nor an attended ack request. A second stop during the ack
  wait of that attempt does not change this: no deploy at that main. A later main
  with the same hausnetz pair can proceed, in attended mode after a fresh ack.
  None of this applies if the stopped run ended in a real failure: then the pair
  stays blocked until `--clear-failed`.
- **There is none**: the stop landed while idle, during the gates or the startup
  preflight, or while awaiting ack; or it met an executor that ended with
  `lock_busy`, `preflight_refused`, `live_disabled` or a recovery after
  `infra_unavailable`. The same main can still deploy after clearing: after an
  ack in attended mode, without one in unattended mode.

After an ack timeout on that main, there is no new attempt at all. A stop always
ends a run that awaits its ack as `operator_disabled`, also if the Mac slept past
the poll budget: no executor exists, so nothing is unknown and no latch is set.

The persistent latch and attended operator-ack policy are **controller-only**.
The executor requires a controller-provided run ack, but a direct root invocation
can supply it and is an operator action outside CD. The one-shot rehearsal token
also binds the controller invocation; it is not protection against root on hsb0.
Before the forward switch, the executor requires `systemctl --failed` to be
empty. Live mode checks before the build/export/backup and again immediately
before the forward switch. Existing failed unit names are recorded and
refuse activation: `rehearsal_aborted` for rehearsal, retryable
`preflight_refused` before live activation, without failing or reserving the pair.
Fix the units through the normal operator process before retrying. Failed units
after activation never prevent the rollback switch, live or rehearsal; there
is no failed-unit preflight before rollback. After that switch the executor
records `failed_units_after_activation` as diagnostics in the result, ticket
and rollback alarm. Successful rollback with these diagnostics is `rolled_back`
and sets no latch. For rehearsal A, including a unit that fails during its
deliberate health failure, the counts remain **1 hsb0-bot Telegram, 0 csb1,
0 mailbox**. A nonzero rollback switch (including exit 4 after activation),
failed rollback health or mismatched readbacks is a real rollback failure;
`rollback_failed` retains diagnostics and sets the latch (rehearsal counts:
**1 hsb0-bot Telegram, 1 csb1, 1 mailbox**, as for B). Readback drift still
aborts rehearsal and latches after a switch under the readback safety rules.

#### Trusted acceptance invocation (gate 3 / HNET-611)

In live mode, the OPS-753 data guard reads `GET <acceptanceUrl>api/site` and
`GET <acceptanceUrl>api/layout` on the Mac after the backup-ready acceptance
preflight and before writing the backup acknowledgment. It reads them again
after the switch and before invoking acceptance. Each response is capped at
4 MiB with a 10-second read timeout; proxies and redirects are disabled. Bodies
remain in-process and are reduced to integers: site revision, devices, floors
and rooms; layout revision and the sum of its levels, zones, nodes and links.
Omitted layout maps count as zero. Site and layout use their own revisions:

| Case | Comparison for either side                     | Action                                                            |
| ---- | ---------------------------------------------- | ----------------------------------------------------------------- |
| 1    | Same revision and equal counts                 | Continue to acceptance.                                           |
| 2    | Same revision and any count differs            | Reject acceptance, roll back and alarm.                           |
| 3    | Revision lower or reset                        | Reject acceptance, roll back and alarm.                           |
| 4    | Revision higher (owner save during the window) | Keep the release, continue acceptance and alarm for human review. |

A case 2 or 3 on either side takes precedence over case 4 on the other. Read
failure includes non-200 responses, oversized bodies, malformed JSON, missing
fields, and non-integer revisions (including booleans). Before the switch it
withholds the backup acknowledgment: no switch, no failed-target tombstone, no
safety latch, retryable with one infrastructure alarm per outage. After the
switch it always rejects through the existing acceptance rollback path and
sets the failed-target tombstone and safety latch. A controller resumed without
the saved before-read also rejects; it cannot manufacture a baseline.

Alarms identify site/layout, case and the numeric before/after summaries;
read-failure alarms identify the side and phase without exception text. No
body or name enters state, the ledger or logs. The checker verdict remains
separate. Case 4 records `data_guard.outcome = "owner_save"` in state, the
attempt ledger and the release report, without a failed-target tombstone or
safety latch from the guard. On that alarm, inspect the numeric differences and
confirm the owner's save in hausnetz, check that the expected data is present,
and decide whether recovery or further investigation is needed. A rollback
does not restore data, so case 4 never triggers automatic rollback; any later
checker failure still follows normal acceptance recovery.

The checker belongs to hausnetz (HNET-611); nixcfg supplies only the call and
rollback contract. Configure `acceptanceCommand` as an argv array for the Mac's
CI-VM adapter, and `acceptanceUrl` as `http://hausnetz.lan/` directly.
`/hausnetz/` is human-only; redirects fail the checker (`known-bad-redirect`).
Defaults are `[]` and an empty URL: live mode refuses before starting an
executor. A missing acceptance
entry point in the trusted revision uses the same 30-minute evaluation shortcut
as other refusals; a changed main revision triggers fresh checks. The array must
include `{trusted_rev}`, `{url}`, `{version}` and `{caps_sha256}` placeholders.
The first value is the **pre-switch running hausnetz revision** validated by G1
and G2, persisted in the pending run, never the candidate revision. The VM
adapter must materialize that exact trusted revision in the Mac CI VM and run:

```text
just acceptance http://hausnetz.lan/ <version> <caps_sha256>
```

Before a live switch, the controller checks the running trusted revision's
root `justfile`, `Justfile` or `.justfile` for the `acceptance` recipe. Missing
entry points cause a retryable `trusted_acceptance_entrypoint_missing` refusal,
no switch and one preflight alarm. One-time bootstrap: through the reviewed
manual release process, deploy a hausnetz revision containing HNET-611's root
`just acceptance` recipe, verify its acceptance contract manually, then enable
CD through its separate go-live gates. A candidate adding the recipe cannot
bootstrap its own trusted checker.

The adapter is an operator-configured invocation, not a generic checker. It
must forward stdout/exit status and handle SIGTERM by terminating its VM-side
child. Commands start in a new process group. On timeout the controller sends
SIGTERM to the entire group, allows up to three seconds for pipe cleanup, then
sends SIGKILL to the group even if the adapter already exited. Reaping the
adapter and draining its pipes each have a one-second bound; pipes still held
by an escaped descendant are closed. No timeout path waits indefinitely.
SIGKILL cannot be trapped.
Cancellation cleanup therefore must complete within that grace period. The
adapter must emit exactly one JSON object with literal `"ok": true` for green. Log
chatter, duplicate JSON keys, missing/malformed JSON, missing checker, red,
nonzero exit or timeout fails closed. `acceptanceTimeout` defaults to 600 s
and is bounded to 1–600 s by the option and controller (within the executor's
recovery budget). Coordinate this output contract with HNET-611 before live.

The packaged Mac command is
`hausnetz-cd-acceptance <trusted_rev> <url> <version> <caps_sha256>`.
It rejects malformed revisions, calendar coordinates, capability digests and
any URL other than the exact configured URL with exit 2 and one JSON error.
Each readiness check makes exactly one HTTP GET of `/readyz` from inside the
guest as `ci-hausnetz`; the trusted hausnetz checker makes the subsequent
acceptance requests. Its `scripts/qa-acceptance.mjs` was unavailable in the local
`~/Code/hausnetz` checkout during OPS-752 implementation, so its precise request
inventory has not been verified here; inspect that script at the trusted
revision as part of the attended release evidence. No checker was run by the builder.

On macOS the adapter uses absolute Nix-packaged Colima, Git and `ci-vm` paths,
profile `ci`, and `COLIMA_HOME=$HOME/.config/colima`. It starts a stopped VM only
through `ci-vm start --provision-only`, which acquires the shared heavy-CI lock.
A busy lock returns infrastructure-unavailable; it never bypasses the lock.
An already-running VM is left running. A VM started by the adapter has a private
run-scoped lease under the controller cache's `acceptance/` directory. Successful
`--preflight <url>` leaves it up; the later acceptance or `--release` stops only
that leased VM through `ci-vm stop`, without `--force`. A failed/deferred stop
retains the lease for recovery. A fresh host `ci-vm/acceptance-demand` stamp
counts as active work for dispatcher idle detection and drain; release clears
it before stopping. Crash residue expires after one hour. Explicit `--force` and
the unknown-API uptime cap still apply while the stamp is active; the worker
uptime cap is skipped. Do not remove leases to work around
a busy guest.

Guest commands pass arguments as a list after `colima ssh --`, because Colima/Lima
quotes each word individually and a joined command string becomes one command name.
Packaging asserts Colima 0.10.3 and its explicitly selected `lima-full` 2.3.0;
before changing either version, re-prove preflight, argument round trips, checker
PASS/FAIL and lease release on the real VM (OPS-788).

The acceptance adapter hands the guest remaining seconds, capped to its configured
budget; the guest accepts only finite values greater than zero and at most 600 s.
Wall-clock skew does not affect that budget. A `budget_refused` result remains
retryable infrastructure unavailability (exit 75), including insufficient setup
time to fit the checker and its exit grace.

The controller runs startup preflight **before requesting attended ack** and
before executor submission (cold VM provisioning has a 950-second bound).
Failure submits no executor and requests no attended ack. Preflight proves SSH
as `ci-hausnetz`, its home directory and availability of `nix`, then makes exactly
one GET of the configured acceptance URL's `/readyz` from that guest user with
`/usr/bin/curl -q --fail --silent --show-error --max-time 8 --output /dev/null`.
Curl ignores the job-writable home's `.curlrc` because `-q` is its first option.
Every argument, including the URL, is a separate Colima SSH word. DNS failure,
HTTP error or timeout returns exit 75, `infra=unavailable` and
`reason=guest_url_unreachable`; it never becomes a checker verdict. The running
VM probes have a combined 50-second command cap (30 list + 10 home/Nix + 10 URL),
inside the existing 70-second second preflight and 100-second reserved budget.
`just` comes from the trusted hausnetz dev shell. Guest apt dependencies retain
their v2 marker.
Before the backup ack, a second 70-second preflight must fit the executor's
published 120-second deadline with two 10-second transfers and 10 seconds of
margin. Insufficient time refuses readiness before ack; copy/ack also recheck
the remaining budget. Unavailable readiness writes **no backup ack**; a submitted
executor exits `backup_copy_not_acknowledged`, `switched=false`, without rollback.
The controller records `acceptance_infra_unavailable`. Pre-switch outages remain
retryable without a cap, with the normal 30-minute evaluated backoff and one
durable alarm per outage. Recovery is marked only by an acceptance PASS.
The adapter's `run()` repeats readiness after the switch: one LAN `/readyz` GET
failure becomes `infra_unavailable`, triggers rollback and permits one retry
(bounded at two attempts), rather than producing FAIL.

Colima's `user-v2` network is shared between profiles: starting another VM first
can assign the CI guest `192.168.5.3`. Colima setupDNS writes the current
`getIPAddress("eth0")` into its stock config; the observed `.1` is frozen from VM
creation, rather than an assumed address, and can become stale on later boots.
The CI guest therefore runs `ci-vm-dns.service` as the dedicated non-CI
`vm-resolver` user, listening only on `127.0.0.54:53` and forwarding only to
`192.168.5.2`. Its own config ignores resolv.conf, `/etc/hosts` and dnsmasq.d;
static records map `host.docker.internal` and `host.lima.internal` to `.2`, and
`colima-ci` to `127.0.0.1`. No repository CI consumer needs `colima.internal`.
The CI/nixbld UID firewall still rejects direct access to `.2`; only the resolver
and other non-job UIDs can use that gateway. No neighbour VM is a DNS dependency.
Lima runs the root system provision on every boot. It starts the isolated
resolver before downloads and atomically replaces `/etc/resolv.conf` (including
a symlink itself, preserving its target) with only `nameserver 127.0.0.54`.
Colima 0.10.3 runs setupDNS after `limactl start` returns, on both start and
resume. Today it skips setup because apt reports dnsmasq `[upgradable from ...]`
rather than `[installed]`; an upgrade or VM rebuild can restore the post-provision
overwrite and stock dnsmasq restart. After `colima start` returns, `host-ready`
atomically re-asserts our resolver file before checking the boot marker, active
service and a direct local `host.lima.internal` DNS query (up to three 2-second
attempts). This also applies to `--provision-only`. Readiness never starts or
restarts the resolver to hide a crash. Re-provision is the recovery: it restores
the service and readiness repairs any subsequent Colima file overwrite.

The Mac makes a local Git bundle with one advertised head, exactly `trusted_rev`,
from the same configured `cache_dir/hausnetz` used by the orchestrator. No fetch
from an external origin is permitted by the adapter. The bundle streams over
Colima SSH stdin to `ci-hausnetz` with HOME `/var/lib/ci-runners/hausnetz`.
The guest clones into a fresh `cd-acceptance/run-<token>/checkout`, detaches at
the trusted revision, verifies HEAD and an empty `git status --porcelain`, then runs
`nix develop -c just acceptance <url> <version> <caps_sha256>` with
PATH `/nix/var/nix/profiles/default/bin:/usr/bin:/bin`. If that revision's
`scripts/qa-acceptance-schemas` lists `hausnetz.acceptance.v2`, the recipe also gets
`--schema hausnetz.acceptance.v2` (OPS-811); otherwise v1 runs as before. Its checker timeout is
below the controller's acceptance timeout. Git ignores global/system config,
hooks and fsmonitor. A flushed checker-start transport marker distinguishes
setup expiry (infra 75) from post-start expiry (FAIL 1). The transport uses the
adapter's full remaining budget, rather than checker timeout plus two seconds.
Run directories are removed afterwards; residue pruning retains the three newest
owned directories, always skips unrelated paths, symlinks, locked runs and
unreadable records, and uses guarded signal-zero probes without identity to keep live or permission-denied
groups and remove dead groups (including legacy and damaged v1 records), while
unparseable or invalid/unrepresentable-PGID residue beyond those three directories is removed;
file-based cancellation requires an integer PGID greater than 1 with a
matching Linux `/proc` leader, session and start time, otherwise sending no signal
and emitting a closed reason.

The last checker JSON object with a `schema` decides and is the sole stdout
result; checker chatter and preceding objects go to stderr. If its schema is not the
requested one, or a later JSON object cannot be read, the acceptance is a FAIL
(`checker_json_missing`), whatever came before it. Exit 0 plus
`ok=true` is PASS, in v2 only with `outcome=pass`; a checker FAIL retains its JSON
and returns 1. Other checker exits normalize to FAIL 1, with one exception: v2 exit
69 with `ok=false` and `outcome=not-reached` means that nothing accepted a connection
on the instance. It becomes infrastructure unavailability (exit 75,
`instance_not_reached`) and keeps the checker's JSON under `result`. A bare 69, any
other combination and any other schema stay FAIL. Cleanup errors only reach stderr.
The guest carries its result and status in an internal zero-exit transport
envelope because Colima normalizes nonzero guest exits to 1; the Mac unwraps it
before emitting the public result. A failed SSH transport remains infrastructure
unavailability, independently of the checker's status.
Infrastructure failures emit exit 75 and
`{"schema":"hausnetz-cd.acceptance-adapter.v1","ok":false,"infra":"unavailable","reason":"<closed word>"}`.
`checker_commit_missing` also carries `checker_rev` (short): the controller's
hausnetz clone does not hold the trusted revision yet; `bundle_failed` is any
other git error there.
After a switch, exit 75 still forces rollback: a candidate cannot be kept without
PASS. The first successful infrastructure rollback for a running→candidate
pair is retryable with no tombstone or latch; its alarm says rollback succeeded.
The durable per-pair counter makes the second such outcome tombstone the target
as failed and alarm once: `acceptance infrastructure failed after switch twice;
manual`. It does not latch; use the existing manual recovery route. The count
belongs to the running→candidate pair: neither another candidate in between nor a
restart resets it, only `--clear-failed` does. The newest 200 pairs are kept.
Real checker FAILs retain failure tombstones, while failed/unknown rollback retains the safety latch. Both sides also retire reservations for a proven pre-switch `live_disabled`
refusal. Otherwise the executor retires its reservation only for proven infrastructure recovery; the controller retires its
reservation only while that pair remains retryable. `checker_verdict` remains
separate from forced FAIL.

The guest records its child process group under the run token. SIGTERM/SIGINT
causes a second Colima SSH command to kill that group, synchronized with PID
publication, then a nonzero result. Controller release always launches a detached
process group. Cancellation also hands leased-VM shutdown to an
isolated `--release` process because the dispatcher's safe drain/stop may exceed
the controller's three-second TERM grace. A long checker can likewise defer stop
to preserve the adapter budget. The durable lease survives cleanup interruption;
`hausnetz-cd-acceptance --release` retries safe shutdown explicitly. If SSH itself
is unreachable, immediate remote cancellation cannot be confirmed; the guest's
independent checker timeout bounds its lifetime.

After hsb0's live health passes, its executor holds the deploy lock at
`acceptance_ready` while the controller runs the trusted invocation with the
candidate's validated version/capability digest. Only an explicit `pass`
decision allows `succeeded`; `fail` or a missing controller decision invokes
the executor's real automatic rollback and old-system health check. The
controller persists its acceptance decision before acknowledging it to hsb0,
so polling/restarts reuse that decision. The remote decision is written to a
0600 temporary file in the same directory, then atomically renamed into place;
the executor never observes a partial decision. Acceptance failure, awaiting-ack
and ack-timeout alarms persist their generation/reason and pending alarm before
sending. The next tick drains pending alarms; stable alarm IDs permit recipient
deduplication if a crash occurs after delivery but before the local receipt.
Completed ticks do not resend delivered alarms. Acceptance failure also alarms
through the mac-lead mailbox and csb1. A lost controller times out on hsb0 and rolls
back;
missing/uncertain status follows the existing UNKNOWN alarm path. Dry-run
records `acceptance=not_run` and never invokes the adapter.

**Clearing a stuck pending reservation:** disable the timer first. Inspect the
pending run ID, its root status, `sudo systemctl show hausnetz-cd-<run-id>.service --property=ActiveState --value`, and the running system/package proof. Wait for
any active/deactivating executor to finish. Never clear an uncertain active
switch. After manual reconciliation is recorded on OPS-705, run this on the
Mac with the inspected run ID; it preserves an archive and failure tombstone,
then clears only `pending`. It does not authorize retrying that release.

```bash
python3 -B - '<run-id>' <<'PYCLEAR'
import json, os, pathlib, re, sys, tempfile
root = pathlib.Path.home() / '.local/share/ops-qa/state'
path = root / 'hsb0-hausnetz-cd.json'
state = json.loads(path.read_text())
pending = state['pending']
assert re.fullmatch(r'[0-9a-f]{32}', sys.argv[1])
assert pending['run_id'] == sys.argv[1]
rev = pending['hausnetz_rev']
assert re.fullmatch(r'[0-9a-f]{40}', rev)
def write(target, value):
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=target.parent)
    with os.fdopen(fd, 'w') as out:
        os.fchmod(out.fileno(), 0o600)
        json.dump(value, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(name, target)
write(root / ('hsb0-hausnetz-cd-before-clear-' + sys.argv[1] + '.json'), state)
write(root / 'hausnetz-cd-ledger/failed' / (rev + '.json'),
      {'status': 'manual-reconciliation', 'run_id': sys.argv[1]})
state['failed'] = ([item for item in state['failed'] if item != rev] + [rev])[-200:]
state['pending'] = None
write(path, state)
PYCLEAR
```

TODO (outside v1): rehearse restoring an export in a throwaway hausnetz **only
in the workstation Colima VM**, after HNET supplies its import contract.
Never run the restore drill on a fleet host.

Local contracts: `bash tests/T125-hausnetz-cd.sh`,
`nix-shell -p python3 nginx nodejs --run "bash tests/T99-hausnetz-hsb0.sh"`
(the offline T99 harness needs nginx and Node on PATH) and, under Bash 5,
`bash tests/T14-pharos-system-update.sh`. If the Codex macOS sandbox denies
nginx startup (`sysctlbyname` EPERM), record the full run as blocked and use
`bash tests/T99-hausnetz-hsb0.sh --static-only` for offline declarations,
rendered-file assertions and the Node fragment/CSP check. That mode explicitly
skips native nginx validation; CI and switch-day `nginx -t` remain required.
OPS runs this exact CI command from
the clean committed checkout, with network/private-input access (root on hsb0
after activation, or the CI-specific key and pinned known_hosts above):

```bash
nix eval --impure --no-update-lock-file --json .#nixosConfigurations.hsb0 \
  --apply 'system: import ./tests/hausnetz-hsb0-eval.nix { inherit (system) config lib; }' \
  | python3 -c 'import json, sys; checks = json.load(sys.stdin); failed = [k for k, v in checks.items() if v is not True]; assert not failed, failed; print("OPS-207 full hsb0 evaluation: OK")'
```

The source-path contract uses `lib.hasSuffix` so checkout/store roots may
differ. Before accepting a deployment,
verify `http://hausnetz.lan/`, its assets, API reads/writes and `/api/events`
from the LAN; all app checks below use that origin.
The legacy redirect probes below are manual compatibility checks, outside
the Chromium acceptance invocation.
Check `GET /ops/api/meta?check=a%2Fb&check=two` returns a 301 Location of
`/api/meta?check=a%2Fb&check=two`, and `/ops/?check=1#/devices` reaches
`/?check=1#/devices` on hausnetz. On `http://hsb0/`, verify `/`, `/config.js`,
`/status/status.json`, `/inflight/`, `/videos/` and `/fleet/`, plus both
`/hausnetz` redirect entrypoints.
Confirm both root and old-prefix app requests are refused off-LAN and direct
LAN connections to port 8377 still fail. POST an invalid `application/zip`
body larger than 13 MiB to both `/api/import?dry_run=1` and
`/ops/api/import?dry_run=1`: both must reach the app (422 for invalid ZIP),
with no redirect or nginx 413. Confirm another host's board is unchanged.
Preparing this configuration does not deploy it.

### In-flight page (OPS-353)

**URL**: http://100.64.0.6/inflight/ (tailnet) or http://hsb0.lan/inflight/ (home). Never public: hsb0 has no port forward.

AEON-LEAD's progress overview for Markus, served by `hsb0-home` from `/var/lib/inflight`
(mba, 0755, tmpfiles), mounted read-only at `/srv/inflight`. The location comes from
`docker/hsb0-home-inflight.conf`, included through the HostDash nginx include point
`/etc/nginx/hostdash-extra/*.conf`. Headers: `Cache-Control: no-store`,
`X-Robots-Tag: noindex, nofollow`, `Referrer-Policy: no-referrer`; dotfiles return 404.

Push atomically (the temp dotfile is never served):

```bash
scp -q aeon-progress.html mba@100.64.0.6:/var/lib/inflight/.index.html.tmp && ssh mba@100.64.0.6 'mv -f /var/lib/inflight/.index.html.tmp /var/lib/inflight/index.html'
```

### Video overview page (OPS-380)

**URL**: http://100.64.0.6/videos/ (tailnet) or http://hsb0.lan/videos/ (home). Never public: hsb0 has no port forward.

VID's scored overview of the planned videos (AEON-1480): one self-contained `index.html`
(inline CSS and JS, no external requests, no private or client content). Same pattern as the
In-flight page: `/var/lib/videos` (mba, 0755, tmpfiles), mounted read-only at `/srv/videos`,
location from `docker/hsb0-home-videos.conf` through the HostDash include point, same headers,
dotfiles return 404. Push atomically:

```bash
scp -q index.html mba@100.64.0.6:/var/lib/videos/.index.html.tmp && ssh mba@100.64.0.6 'mv -f /var/lib/videos/.index.html.tmp /var/lib/videos/index.html'
```

### Fleet overview page (OPS-508, OPS-509)

**URL**: http://100.64.0.6/fleet/ (tailnet) or http://hsb0.lan/fleet/ (home). Never public: hsb0 has no port forward.
The address before OPS-509, `/pharosfleet` and everything below it, answers 301 to `/fleet/` with the rest of the path and the query.

The fleet overview: one self-contained `index.html`, regenerated from `fleet.json` in the ops repo.
Same pattern as the Video overview page: `/var/lib/pharosfleet` (mba, 0755, tmpfiles), mounted
read-only at `/srv/fleet`, location from `docker/hsb0-home-fleet.conf` through the
HostDash include point, same headers, dotfiles return 404. From mbp2607, mba publishes atomically
(scp to `.index.html.tmp`, then mv) by running this in the ops repo:

```bash
scripts/pharosfleet/publish.sh --apply
```

The data directory keeps the old name on purpose (OPS-509): the page stays up across the switch, a rollback
finds the same files, and the publisher needs no change at the same moment.

**Rollback**: re-run `scripts/pharosfleet/publish.sh --apply` from an earlier ops commit;
the page is regenerated from that commit's `fleet.json`.

---

## IB Gateway (paper)

**Status (OPS-1127)**: planned off from 22:55 Vienna to 02:00 New York and at weekends; only `ib-gateway-session` starts it, once per day. 🔴 A generation from before OPS-1127 logs in by itself, also from the boot menu: read "Rollback" in the file below first. Credentials via agenix. After a daytime reboot of hsb0 or a switch that restarts Docker it stays off until it is started by hand. Schedule, manual start, clear and rollback: **[IB-GATEWAY.md](./IB-GATEWAY.md)**.

**Container**: `ib-gateway` | **API**: `100.64.0.6:4002` (Tailscale only) | **Data**: `/var/lib/ib-gateway/tws_settings` (uid/gid 1000)

Mac must **not** run Gateway or an SSH `-L` tunnel. Desks connect directly over Tailscale to `100.64.0.6:4002`. The live account (port 4001) stays OFF.

Alerts on this host are enabled with transport `email-agent-bus`: email uses the managed house relay, while chat stays skipped until the Aeon notifier key is enrolled. When `destinations.json` loads, a null key path or absent key file logs exactly one `grok notification not enrolled: Aeon notifier key absent, chat channel skipped` line per run, even if the private chat section is missing or unusable. If the destination file cannot load, both channels report `notification unavailable: configuration or receiver missing` when delivery is attempted. On confirmed recovery, skipped chat's pending state retires with a value-free record without claiming delivery; email still completes its own delivery and recovery sequence.

A healthy `api_ready` run exits 0 once email succeeds; the planned off time and a normal startup exit 0 and send nothing. A `halted` gateway or an outage also exits 0 once its page is delivered (hausnetz deploys refuse a host with failed units), so read the state in `/run/ib-gateway-session/status.json`, not `systemctl --failed`. Errors of the supervisor, a gateway that does not stop and a refused request exit 3. An enrolled but unusable chat configuration, an unreadable enrolled key, or failed email delivery retains the configured channel's retries and exits 2 while its event is undelivered, including when a session problem occurs in the same run. A nonzero mail relay result logs only `email notification failed: relay exit status N`. This unit accepts only exit 0, so an uncaught Python crash (exit 1) is red. Other fleet units retain their own exit conventions. Intentionally disabled adapters still log one `warning: alert adapter disabled; reason=...` line and retire stale alerts only on confirmed recovery.

## Paper desk executor admission (OPS-384)

The executor still binds only hsb0's tailnet address on TCP 8470. The host's
`tailnet-peer-sync.service` reads `tailscale status --json` every 30 seconds,
and after tailscaled or firewall starts/reloads. The configured rule requires
both `tag:paper-desk` and exact Tailscale `HostName=grok-amy-box`, mapping
the current IPv4 address to `amy`. Additional desks require explicit identity
rules; a rule can omit the hostname when the tag alone is the intended identity.
HostName is self-reported; the tag is the admission boundary.
OPS remains static at `100.64.0.14`; the executor admin allowlist is unchanged.

Static rules remain in `paper-desk-peers` and `agent-mailbox-peers` in raw
PREROUTING, before Tailscale's input acceptance. Each jumps to its own dynamic
sub-chain. The sync replaces only the dynamic chains using
`iptables-restore --noflush`, with matching source-specific filter rules.
A shared lock serializes these updates with the modules' firewall hooks.
Firewall hooks create the lock directory and wait at most 30 seconds; lock
or async trigger failure is logged without aborting the host firewall script.
A refused tailnet packet increments the final DROP counter; LOG is limited to
two packets per minute with a burst of two. Refusal alerts contain only the
host and port; kernel packet logs remain in the local journal.

The `1000:1000`, mode `0600` `/run/tailnet-peers/peers.json` is atomically
replaced inside a `root:1000`, mode `0710` directory. Ownership is set before
publication; the directory permits group traversal only, and `state.json`
stays root-owned with mode `0600`. Both containers run as
`1000:1000` and mount that directory read-only at `/run/tailnet-peers`.
Mounting the directory lets atomic file replacements become visible.
Neither container receives the tailscaled socket or new privileges. The
executor reads the snapshot on each request; missing, unsafe or malformed
snapshots allow only static peers. Tagged peers never gain admin permissions.
The reader accepts only this fixed production path; test overrides require
Node's test runner and a canonical file under the source checkout's
`tests/.tmp`. The sync accepts only resolved `/nix/store` settings paths,
with an explicit `--test-config` override restricted to `tests/.tmp`. The
settings file carries data only: the `tailscale`, `iptables-restore`,
`iptables-save` and `docker` paths are substituted into the script at build
time, and an unbuilt copy refuses to start.
No trading brakes, HALT, ledger, Gateway ports or Results enablement change.

A daemon/status/parse error retains the last good admission and alerts.
A malformed individual peer is skipped and alerted without freezing admission
or tag revocation for healthy peers. Changes to the admitted node set and
multiple nodes matching one rule produce deduplicated, value-free notices.
An explicitly removed tag or changed hostname revokes immediately. A node
absent from an otherwise valid status (including a transient empty map) keeps
its last good admission for `nixcfg.tailnetPeers.staleSeconds` (default 300
seconds), then expires. Status errors never age out the last good list.
After reboot, /run starts empty and admission is static-only until a valid
status is read. Headscale has no static-IP reservation feature; re-joins can
receive new addresses, so identity rules replace manual pin updates.

Admission alerts reuse the existing Gateway notifier's managed email adapter
(`notification_delivery.email_sender`, `docker-smtp-1`, destinations loaded
directly from the existing Gateway notification declaration by the root sync
process, with the same private-file custody checks). Missing notification
configuration cannot prevent identity sync from starting; adapter failures are
logged in the journal. State load/write and unexpected snapshot failures also
attempt a value-free alert through this adapter on every failed tick.
No new receiver, credential or channel is introduced. Alerts cover an online
configured peer missing from the installed admission rules, status/sync failures
(including escalation after two minutes), and increments of either refusal
counter. Pending notices are batched into one bounded relay call per tick,
survive relay failure and retry on the next sync;
identical delivered notices are bounded to once per five minutes. Relay
acceptance means queued mail, not proof of inbox delivery.

On hsb0, inspect without opening private state or credentials:

```bash
systemctl status tailnet-peer-sync.service tailnet-peer-sync.timer
journalctl -u tailnet-peer-sync.service -n 40 --no-pager
cat /run/tailnet-peers/peers.json
sudo iptables -t raw -L paper-desk-peers -nvx
sudo iptables -t raw -L agent-mailbox-peers -nvx
```

The stage-2 Headscale policy grants `amy@` and `tag:paper-desk` TCP access
only to `paper-desk:8470` and `paper-desk:8471`, where `paper-desk` is
hsb0's /32. That file labels itself staged; verify its activation through the
owning operations workflow. No broader ACL or csb0 change is required here.

## Agent mailbox admission (OPS-384)

The mailbox still binds only the tailnet address on TCP 8471. It resolves the
socket source to a caller identity from the same snapshot on every request;
forwarded headers and message bodies cannot claim an identity. Missing or
invalid data allows static OPS only, while the configured Amy inbox remains
available as a recipient. Existing SSE/long-poll connections check admission
every 15 seconds and close if their source is revoked. Use the sync status,
public JSON and mailbox refusal counter checks above. Private message storage
and all existing container hardening stay in force.

## OpenClaw Gateway (Merlin + Nimue) — retired

Retired 2026-12-05 (OPS-860; operator: "retired and safe to archive and delete"). The
container, its config, the `oc-*` recipes, the port 18789 opening, 18 secrets and hsb1's `merlin`
user were removed; the data under `/var/lib/openclaw-*` is archived and deleted on hsb0 (see OPS-860).
`hsb0-openclaw-hass-token` stays: agents use it in place on hsb0 for Home Assistant (decision A,
2026-11-28; PPM runbooks host-hsb0 and host-hsb1).

## Docker / Secrets

### Add a New Secret to a Container

Use this pattern whenever a Docker container on hsb0 needs a new API key or token.

**Four files + one human step:**

| File                                   | What to add                                                    |
| -------------------------------------- | -------------------------------------------------------------- |
| `secrets.nix`                          | `.age` entry with `publicKeys = markus ++ hsb0`                |
| `hosts/hsb0/configuration.nix`         | `age.secrets.hsb0-<name>` block (`mode = "444"`)               |
| `hosts/hsb0/docker/docker-compose.yml` | Volume mount: `/run/agenix/hsb0-<name>:/run/secrets/<name>:ro` |
| Container entrypoint                   | Read secret into var + export to `.env`                        |

**1. Register in `secrets.nix`** (in the private nixcfg-secrets checkout, OPS-846):

```nix
# <Description> — Format: Plain text token
# Edit: just edit-secret hsb0-<name>.age
"hsb0-<name>.age".publicKeys = markus ++ hsb0;
```

**2. Declare in `hosts/hsb0/configuration.nix`:**

```nix
age.secrets.hsb0-<name> = {
  file = secretPath "hsb0-<name>.age";
  mode = "444";
};
```

**3. Mount in `hosts/hsb0/docker/docker-compose.yml`** (under the relevant service volumes):

```yaml
- /run/agenix/hsb0-<name>:/run/secrets/<name>:ro
```

**4. Read in the container entrypoint** (or env block if no entrypoint):

```sh
MY_KEY=$(cat /run/secrets/<name>)
# then export / write to .env as needed
```

**5. Encrypt (you do this on mbp0):**

```bash
(cd ~/Code/nixcfg-secrets && agenix -e hsb0-<name>.age)
```

**6. Deploy:**

```bash
# Commit + push in nixcfg-secrets, `just secrets-pin` + PR in nixcfg (OPS-846); after the merge, on hsb0:
gitpl && flock -w 900 /run/hsb0-deploy.lock just switch && just <container>-rebuild
# 'just switch' is required — agenix only decrypts on NixOS switch, not docker rebuild
```

---

## Common Tasks

### Update & Switch Configuration

```bash
ssh mba@192.168.1.99
cd ~/Code/nixcfg
git pull
flock -w 900 /run/hsb0-deploy.lock just switch
```

### Fix Git Issues & Update

If git has merge conflicts or local changes blocking pull:

```bash
ssh mba@192.168.1.99
cd ~/Code/nixcfg
git status                           # Check what's wrong
git checkout -- .                    # Discard all local changes
# OR for specific file:
git checkout -- path/to/file
git pull
flock -w 900 /run/hsb0-deploy.lock just switch
```

### Rollback to Previous Generation

**Paper gateway rollback floor (NIX-461 / HOSTD-38):** generation **204**,
activated from commit `fac2f53ae02e6851476416e2374f20f77e1ed977` on
2026-09-10, preserves the running gateway's `READ_ONLY_API=no` setting and the
previous Joe board producer. Its retained system is
`/nix/store/n4c8ym7m2vhdpqjqp8cg5gv92acqpmbm-nixos-system-hsb0-26.11.20260718.61b7c44`.
For the J-family producer rollout, select this verified checkpoint rather than
blindly assuming the previous generation is suitable. Do not roll back below
204 without a separate gateway plan: older declarations can recreate the paper
gateway in read-only mode and leave API clients waiting for write-access dialogs.
Keep the checkpoint and previous producer image until live acceptance is complete;
never overwrite the current trading journals or JoeDesk history during rollback.

```bash
ssh mba@192.168.1.99
sudo flock -w 900 /run/hsb0-deploy.lock nixos-rebuild switch --rollback
```

---

## Health Checks

### Quick Status

```bash
ssh mba@192.168.1.99 "systemctl status adguardhome && zpool status | head -10"
```

### DNS Check

```bash
# External Resolution
dig @192.168.1.99 google.com

# Internal (.lan) Resolution
dig @192.168.1.99 hsb1.lan

# DNS Rewrites (Internal Overrides)
dig @192.168.1.99 csb0  # Should return cs0.barta.cm
```

### DHCP Verification

```bash
# Check if service is managing DHCP
systemctl status adguardhome | grep -i "dhcp"

# Check for new lease assignments in logs
sudo journalctl -u adguardhome | grep -i "dhcp"
```

### DHCP Leases

```bash
ssh mba@192.168.1.99 "sudo cat /var/lib/private/AdGuardHome/data/leases.json | jq"
```

### Search Static Leases (Encrypted Source)

```bash
# Find a host by name
(cd ~/Code/nixcfg-secrets && agenix -d static-leases-hsb0.age) | jq 'map(select(.hostname == "mbp0"))'

# Find a host by IP
(cd ~/Code/nixcfg-secrets && agenix -d static-leases-hsb0.age) | jq 'map(select(.ip == "192.168.1.197"))'

# Count total static leases
(cd ~/Code/nixcfg-secrets && agenix -d static-leases-hsb0.age) | jq 'length'
```

### ZFS Pool Status

```bash
ssh mba@192.168.1.99 "zpool status"
```

---

## AdGuard Home DNS Management

### Web Interface

Access at: http://192.168.1.99:3000

### View Query Logs

Query logs are stored at `/var/lib/private/AdGuardHome/data/querylog.json`

```bash
# Find all domains a device requested (replace IP with target device)
ssh mba@192.168.1.99 "sudo grep '192.168.1.235' /var/lib/private/AdGuardHome/data/querylog.json | jq -r '.QH' | sort -u"

# Recent queries from a device
ssh mba@192.168.1.99 "sudo grep '192.168.1.235' /var/lib/private/AdGuardHome/data/querylog.json | tail -20 | jq '{time: .T, domain: .QH, result: .Result.Reason}'"

# Find blocked queries for a device
ssh mba@192.168.1.99 "sudo grep '192.168.1.235' /var/lib/private/AdGuardHome/data/querylog.json | jq 'select(.Result.IsFiltered == true) | .QH' | sort -u"
```

### Add Domains to Allowlist (Whitelist)

Allowlist rules bypass ad-blocking for specific domains. Managed declaratively in NixOS config.

**1. Find domains to whitelist:**

```bash
# Get all unique domains a device is trying to access
ssh mba@192.168.1.99 "sudo grep 'DEVICE_IP' /var/lib/private/AdGuardHome/data/querylog.json | jq -r '.QH' | sort -u"
```

**2. Add to configuration:**

Edit `hosts/hsb0/configuration.nix` and add to `services.adguardhome.settings.user_rules`:

```nix
user_rules = [
  # Existing rules...
  # Device Name (IP / hostname)
  "@@||domain.example.com^"  # Purpose of this domain
];
```

For hsb8 (ww87), add to the `dnsAllowlist` variable at the top of `hosts/hsb8/configuration.nix`.

**Format:** `@@||domain^`

- `@@` = allowlist rule (exception)
- `||` = match domain start
- `^` = domain separator/end

**3. Deploy:**

```bash
# For hsb0
ssh mba@192.168.1.99 "cd ~/Code/nixcfg && git pull && flock -w 900 /run/hsb0-deploy.lock just switch"

# For hsb8 (from any machine)
nixos-rebuild switch --flake .#hsb8 --target-host hsb8 --use-remote-sudo
```

### Query Log Field Reference

| Field                | Description                                          |
| -------------------- | ---------------------------------------------------- |
| `.T`                 | Timestamp                                            |
| `.QH`                | Queried hostname (domain)                            |
| `.IP`                | Client IP address                                    |
| `.Result.Reason`     | Why processed (Filtered, NotFilteredAllowList, etc.) |
| `.Result.IsFiltered` | true if blocked                                      |
| `.Elapsed`           | Response time in nanoseconds                         |

---

## Maintenance

### LG beamer Developer Mode (OPS-309)

`lg-devmode-renew` renews the webOS Developer Mode session daily with up to one
hour of jitter and catches up after downtime; the beamer can be off. It retries
three times after 1, 5 and 15 minutes, logs HTTP/LG status and validated remaining
time, and keeps the last success and failed calendar-day streak in
`/var/lib/lg-devmode-renew/state.json`. Run manually with
`sudo systemctl start lg-devmode-renew`; inspect `journalctl -u lg-devmode-renew`.
Two consecutive failed days send one notice per streak through the existing
encrypted Gateway email destination (Amy) and managed mail relay. Alerts go by
email only; Telegram is deferred until hsb0 has a declared Telegram target.
A delivered failure notice is followed by one recovery notice. Failed recovery
delivery gets one initial attempt and at most three retries on later runs, then
is dropped with a journal entry; channels without a sender are dropped immediately.
At most one queued recovery is processed per run. A refused or corrupt state file
is quarantined as `state.json.corrupt-<timestamp>` with a `state-reset` journal
entry, and renewal continues with fresh state; this can repeat a previous alert.
Missing configured credential files are checked by the script, logged as
`credential-missing`, and exit with status 3. The unit is never silently skipped.
The renewal start timeout is 30 minutes, covering the 1400-second bounded work
plus 400 seconds of margin with hsb0's email transport.

Credential and notification paths, the state directory, and curl/Docker/sendmail
commands are fixed by Nix at build time. Environment variables such as
`CREDENTIALS_DIRECTORY`, `STATE_DIRECTORY`, and `LG_DEVMODE_*` cannot override
them; path changes require a reviewed rebuild. File reads reject relative and
traversal paths and require regular files; token and email config custody checks
remain in place. Optional transports are enabled only by declared Nix paths.

After the approved deployment, run `sudo systemctl start lg-devmode-notify-test`
once and inspect `journalctl -u lg-devmode-notify-test`. This invokes
`--test-notify` with the same protected paths, mail relay and sandbox, sending one
`[TEST] LG Developer Mode renew alert path check` email without reading the LG
token, touching renewal state or calling LG. Status 0 means relay acceptance;
status 2 means failure or no transport. Confirm receipt in Amy's inbox as well.

Replace the token using `just edit-secret hsb0-lg-devmode-token.age`
(run from nixcfg; agenix edits it in the nixcfg-secrets checkout; then commit + push there and `just secrets-pin`), preserving one line `LG_DEVMODE_TOKEN=<64 hex characters>`; apply it in
the normal approved hsb0 deployment. Developer Mode reinstallation changes the
token. Never send it by message, print it, or put it in a command argument.

### Clean Up Disk Space

```bash
ssh mba@192.168.1.99 "cd ~/Code/nixcfg && just cleanup"
```

### ZFS Scrub (Manual)

```bash
ssh mba@192.168.1.99 "sudo zpool scrub zroot"
```

### View Logs

```bash
# Current boot
ssh mba@192.168.1.99 "journalctl -b -e"

# Previous boot
ssh mba@192.168.1.99 "journalctl -b-1"

# Follow logs
ssh mba@192.168.1.99 "journalctl -f"
```

---

## Troubleshooting

### AdGuard Home Not Responding

```bash
ssh mba@192.168.1.99
systemctl status adguardhome
journalctl -u adguardhome -n 50 --no-pager
sudo systemctl restart adguardhome
```

### DNS Not Resolving

1. Check if AdGuard Home is running
2. Check upstream DNS: `dig @1.1.1.1 google.com`
3. Check AdGuard config: `sudo cat /var/lib/AdGuardHome/AdGuardHome.yaml`

### DHCP Not Assigning IPs

1. Check AdGuard Home status
2. Verify DHCP is enabled in config
3. Check static leases file: `/run/agenix/static-leases-hsb0`

---

## Security Policy (SSH Hardening)

### The Markus-Only Rule

As a personal infrastructure server, `hsb0` accepts SSH **keys** only from Markus' keyring (user `mba`). Passwords work only for
`sos` and `mba`, and only from the tailnet and 192.168.1.0/24 (see [Emergency login `sos`](#emergency-login-sos-ops-1090)).
`sos` has no key; its login every day at 09:00 from hsb0's own tailnet address is the self-test, not an intrusion.

**Hokage Override:**
The `hokage` module (role `server-home`) automatically injects external developer keys (omega@\*). To keep them out,
`configuration.nix` declares the keys of `mba` through `inspr.ssh.authorized` with the `personalHosts` trust preset and
`force = true`, which replaces everything else.

**Verification:**

```bash
ssh mba@192.168.1.99 'cat /etc/ssh/authorized_keys.d/mba'
# Only keys of the personalHosts preset; no omega@* key
```

---

## Emergency Recovery

### Emergency login `sos` (OPS-1090)

User `sos` gets in with a password and becomes root with `sudo`. It needs no SSH key, no fish, no Home
Manager and no `/home`. Enabled with the hsb0 rollout step (OPS-1090).
The password is in 1Password, item **`sos hsb0`**, and on this host only. SSH accepts it from the
tailnet and this house's LAN, never from the internet.

No such item, or `sos` refused: `mba` with its old password, 1Password **`hsb0 - system login`**, by SSH from the same networks and on the console.

**Getting in, in this order**

1. Key login as usual: `ssh mba@100.64.0.6`.
2. Password login, then `sudo -s` (not `sudo -i`, root's login shell is fish):

   ```bash
   ssh -o PreferredAuthentications=password sos@100.64.0.6   # tailnet
   ssh -o PreferredAuthentications=password sos@192.168.1.99   # in the house
   ```

   No Tailscale on your device, but a key: add `-J mba@89.58.63.96:2222`. The password stays on your device.

3. Screen and keyboard on the machine. Type `sos`, the password, then `sudo sh`.
4. `sos` refused: the same with `mba` and its old password (1Password `hsb0 - system login`), by SSH (step 2) or here.
5. No prompt, both refused or `sudo` broken: restart and choose an older generation in the boot menu, **number 530 or
   newer** if there is one. Those before it (switched before 2026-12-22, 22:55) start the trading gateway by themselves:
   then follow [IB-GATEWAY.md](IB-GATEWAY.md#rollback-to-a-generation-from-before-ops-1127) at once.
   Generations up to 532 know only `mba`.
6. Does not boot: NixOS ISO on a USB stick.

**Upkeep**

| What                       | How                                                                                                                                                                                                                                                                                                                    |
| -------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Test now                   | `sudo systemctl start emergency-login-test` (no output means it works; reasons: `journalctl -u emergency-login-test`). A failed run leaves a failed unit, and hausnetz-cd refuses every deploy while any unit has failed: fix the cause, then `sudo systemctl reset-failed emergency-login-test emergency-login-daily` |
| Scheduled test             | every day 09:00, `emergency-login-daily`. csb0 sends a Telegram message if a run failed or is missing, but only from the day the login is on there as well, as the last host. Until then read it once a day: `nc 100.64.0.6 9108`, the first number is the last success (`date -d @NUMBER`)                            |
| Save the copy in 1Password | `scripts/emergency-login-1password.sh hsb0` in the private `ops` repo. The host counts as done only after it printed `identical`                                                                                                                                                                                       |
| New password               | `sudo emergency-login new-password`, then save the copy again. Also after a clean reinstall                                                                                                                                                                                                                            |
| Rollback                   | an older generation (530 to 532, see step 5 above) removes `sos`; the next switch brings it back with the same password                                                                                                                                                                                                |

Read `/var/emergency-login` only through these commands; never print it.

### Network Fallback

If hsb0 is completely down:

- Devices will use fallback DNS (1.1.1.1) if configured.
- Static IPs continue working.
- DHCP renewals will fail (24-hour lease).

### Recovery Scenarios

| Scenario               | Impact                     | Action                                                                                                                                                    |
| ---------------------- | -------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **AdGuard Home Stops** | CRITICAL - No DNS/DHCP     | `sudo flock -w 900 /run/hsb0-deploy.lock nixos-rebuild switch --rollback` or `sudo systemctl restart adguardhome`                                         |
| **DNS Broken**         | HIGH - No internet by name | `nslookup google.com 127.0.0.1`. If fails, check upstream DNS in AdGuard Web UI.                                                                          |
| **DHCP Broken**        | MEDIUM - New devices fail  | Verify `/run/agenix/static-leases-hsb0` exists and is valid JSON.                                                                                         |
| **SSH Lockout**        | MEDIUM - No remote access  | `sos` with its password from tailnet or LAN ([Emergency login `sos`](#emergency-login-sos-ops-1090)); else monitor/keyboard, `sos` or `mba`, and rollback |

### Restore from Generation

```bash
# List available generations
sudo nix-env --list-generations -p /nix/var/nix/profiles/system

# Switch to specific generation
sudo flock -w 900 /run/hsb0-deploy.lock bash -c '
  nix-env --switch-generation "$1" -p /nix/var/nix/profiles/system &&
  /nix/var/nix/profiles/system/bin/switch-to-configuration switch
' -- N
```

### Restore from Backup

**Restore static leases from git history:**

```bash
# OPS-846: the leases live in the private repo nixcfg-secrets (since 2026-12-04;
# older versions: git log -- secrets/static-leases-hsb0.age in nixcfg).
cd ~/Code/nixcfg-secrets
# Find the commit with the desired version
git log -- static-leases-hsb0.age

# Extract the file from a specific commit, verify, commit and push
git show COMMIT:static-leases-hsb0.age > static-leases-hsb0.age
agenix -d static-leases-hsb0.age | jq empty
git add static-leases-hsb0.age && git commit -m "restore static leases" && git push

# Pin the restored version in nixcfg (PR + review as usual), then redeploy
cd ~/Code/nixcfg && just secrets-pin
flock -w 900 /run/hsb0-deploy.lock just switch
```

**Restore from ZFS snapshot:**

```bash
# List available snapshots
zfs list -t snapshot | grep zroot

# Rollback to a snapshot (destroys newer data!)
sudo zfs rollback zroot/root@SNAPSHOT_NAME
```

**Emergency: Recover from Time Machine (on Mac):**

1. Navigate to `~/Code/nixcfg` in Time Machine
2. Restore desired files
3. Commit and push: `git add . && git commit -m "restore: from Time Machine backup"`
4. Deploy to hsb0: `ssh mba@hsb0 "cd ~/Code/nixcfg && git pull && flock -w 900 /run/hsb0-deploy.lock just switch"`

### Nightly Restic backup

`restic-cron-hetzner` reads `/etc`, `/var/lib`, `/home` and `/root` through
read-only mounts under `/backup`. Restore AdGuardHome, hausnetz and uptime-kuma
data from `/backup/var/lib/private/`. Restic saves their service symlinks as
links, so each data directory appears once.

- Keep Docker named volumes under `/var/lib/docker/volumes`. Skip the rest of
  Docker, `containerd`, `ncps` and `ncps-db` under `/var/lib` because images,
  layers and binary caches can be rebuilt.
- Skip generated `/var/lib/videos`, crash dumps in `/var/lib/systemd/coredump`,
  cache contents (`/backup/**/cache/*`) and logs ending in `.log`, `.log.gz`
  or a numbered rotation such as `.log.1.gz`. Under `/home` and `/root`,
  also skip `.cache`, `.npm`, `.cargo/registry`, `node_modules`, `.local/share/Trash`
  and `go/pkg/mod`.
- Skip temporary writes in Hausnetz and Joe state directories, including the
  pusher's `*.tmp` files and v2 staging and retirement directories. Keep
  published state and committed `pair-*` directories.

#### Credentials omitted from snapshots (OPS-1059)

- Under `/var/lib`, activation restores `nixcfg-secrets-access` and agenix
  re-seeds `samba/private`. Regenerate `systemd/credential.secret` and
  re-authenticate Tailscale instead of restoring `tailscale` node keys.
- Skip `AdGuardHome.yaml` and `data/sessions.db` in both AdGuardHome paths
  to omit the admin verifier and login sessions. Keep leases and other
  `data/` files. Skip Plex Media Server's
  `Preferences.xml` because it holds `PlexOnlineToken`. Re-claim Plex after restore.
- In user and root homes, re-provision private SSH keys (including deploy
  keys), `.secrets`, Codex and CodexBar credentials, Docker login and token
  seed, and the Atuin key. Keep only `config`, `known_hosts*`,
  `authorized_keys` and `*.pub` directly under `.ssh/`. Recreate any
  subdirectories such as `config.d/` separately.
- Skip the SMTP environment file, FleetCom bridge private key and Speedtest
  TLS key. Treat old Speedtest config archives and the retired OpenClaw
  archive as potential credential copies and leave them out too.

#### Backup status and troubleshooting

On Restic exit 3, Pharos updates `last_success_at` and warns “snapshot saved;
some files changed or were unreadable during backup”. A failed repository
check still takes priority. Before deleting its temporary log, the backup
script writes Restic's `error:` and `warning:` lines to container stdout on
exit 3 and `Fatal:` and `error:` lines on other failures. Email and Pharos
show summaries only.
Run `docker logs --since 24h restic-cron-hetzner` to identify affected paths.
Check for repeated read errors and verify the files you need before restoring.

Only an explicit “repository is already locked” message counts as a lock
warning. Other lock creation errors count as backup failures. Cleanup at
03:15 and the monthly repository check both wait for their next scheduled
run after a failure.

After pulling or reverting a change to `run_backup.sh`, `run_check.sh`,
`run_cleanup.sh`, `start_cron.sh` or `ssh_known_hosts`, run `just switch`
outside active Restic jobs. Git can replace a file while the container
still sees the old inode. The changed `ops.restic-binds-sha256` label
makes Compose recreate `restic-cron-hetzner` automatically. Supervisor
settings are baked into the image. For `supervisor_restic.ini` changes,
rebuild the image and recreate the container.

#### Hausnetz export and recovery

`hausnetz-export.timer` runs `hausnetz-export.service` daily at 01:50 local
time. It requests `/api/export` on loopback port 8377 with `Host: hausnetz.lan`.
The ZIP includes in-memory changes that may be missing from the raw files.
The service tests the ZIP with `unzip -t`, rejects login filenames and publishes
it atomically in `/var/lib/hausnetz-export` (root only, 0700). It keeps the
newest seven `hausnetz-export-<UTC timestamp>.zip` files. The existing
`/var/lib` mount includes these ZIPs. Restic skips partial downloads.

A failed download or validation leaves earlier ZIPs intact. Check
`systemctl status hausnetz-export.service` and `journalctl -u hausnetz-export.service`.
Restic runs independently at 02:00. If no ZIP is less than 12 hours old,
the backup report flags it. Pharos shows “no recent Hausnetz export” on a
successful backup and appends it to the partial snapshot warning on exit 3.

- Keep raw JSON, floor plans and icons under `/var/lib/private/hausnetz`
  (`/var/lib/hausnetz`). Exclude `fritzbox-source.json*`, `ai-assist.json*`
  and their temporary names `.fritzbox-source-*` and `.ai-assist-*` at every
  depth. Reject ZIPs containing any of these names. Logins must stay on the
  host. Also skip transient locks and files awaiting rename.
- Skip `.import-stage` and `.import-prev` unless `.import-commit` exists at
  the data root. That marker signals an interrupted import. Keep both trees
  for recovery, still excluding logins and locks.
- Copy `/var/lib/hausnetz-smarthome/` and `/var/lib/hausnetz-sheets/` as-is.
  Exclude `/var/lib/hausnetz-sheets-backup/strom-elternhaus-*` because the
  old pages must stay on the host pending deletion.

**Restore on a workstation only.** Recover the newest ZIP from
`/backup/var/lib/hausnetz-export/` in Restic, verify it with `unzip -t` and
import it into a throwaway Hausnetz instance. Never test a restore or import
on hsb0. Re-enter the FRITZ!Box login after restore.

### Backup Frequency

| Backup Type        | Frequency                 | Location               |
| ------------------ | ------------------------- | ---------------------- |
| Git repository     | On each commit/push       | GitHub (remote origin) |
| Hausnetz export    | Daily at 01:50            | Local, included below  |
| Restic             | Daily at 02:00            | Hetzner Storage Box    |
| ZFS auto-snapshots | Hourly/Daily (if enabled) | Local zroot pool       |
| Time Machine       | Automatic (on Mac)        | External drive / NAS   |

**Last Verified:** TODO - Set date after verification

**Note:** Check if ZFS auto-snapshots are enabled in configuration:

```bash
ssh mba@hsb0 "grep -A5 'autoSnapshot' ~/Code/nixcfg/hosts/hsb0/configuration.nix"
```

---

## Related Documentation

- [Static Leases](../README.md#static-dhcp-leases) - Managing DHCP leases

## JoeDesk household v2 local staging (OPS-392)

The pusher vendors the exact 17-file JoeDesk contracts rev 9 closure from
`84c47b647cf06a38a3f61ce7f928a10ed10eeef3`, set digest
`000045fb7843a16be95f6a7e42d46d4b4ecb34b0efd39fc987bee444817fc9d5`.
Unmapped stage0 rows now stage a complete pair with `desk:null`,
`reasons.desk:desk_unmapped`, and all five valuation fields null with individual
`not_exact_yet` reasons. KEEP rows retain `scope:keep`, `desk:null` and no desk
reason; mapped stage0 rows also have no desk reason. Older contract-set pairs
still fail closed: preserve state and obtain coordinator review before promotion.
See the [pusher README](../docker/joe-board-pusher/README.md) for enrollment,
recovery and rollback. Local staging is not board acceptance or deployment.

OPS-392 cycle binding keeps the stager isolated: only the pusher stores exact v1
POST bytes under `/var/lib/joe-board-pusher/v1-cycles/<seq>.json` (0600; directory
0700), after v1 settles and the stager reserves the sequence. Pair receipts and
the value-free append-only receipt log bind that sequence to a unique
`observationId`, `v1Sha256`, `v1RepliedAt` and POST outcome. A failed write or
1500 ms acknowledgement timeout records `v1Status: "v1_unbound"`, preserving
the POST result in `v1PostStatus`; v1 publication remains independent. The
stager has no body mount or body frame. The pusher prunes bodies using the
stager's retained pair sequence set (10 by default), including after reconnect;
preserve both stores and sequence high water on rollback. The executor's
existing read-only `/pusher-state` mount exposes `v2` and `v1-cycles` for the
operator collector. Matching timestamps alone never establish cycle proof;
require matching digest, sequence, observation and a successful POST receipt.

**Stager cold-start checkpoint (JOED-102).** The stager keeps its receipt-scan
progress in `/var/lib/joe-household-v2-stage-checkpoint` (0700, uid 1000, via
`JOE_V2_STAGE_CHECKPOINT_DIR`). JOED-100's full validation of `receipts.jsonl` (~11 MB,
2.6–3.3 s at 1 CPU on 10-28 and growing) blew the old 5 s ready watchdog. JOED-102
gives startup its own 60 s watchdog (the 5 s limit now applies to jobs after
readiness). A resumed start still hashes the whole receipt prefix; the checkpoint
bounds the expensive JSON and binding validation, not the bytes hashed.
Only the stager may write the checkpoint. Isolating it from the pusher matters
for two reasons.

- The pusher has rw on all of `/var/lib/joe-board-pusher`, which reaches `v2/` on the v1 schema too.
- It shares the `/run/joe-household-v2` IPC dir under the same uid.

A checkpoint the pusher could write could therefore hide malformed receipts.
An eval-time assertion in `configuration.nix` blocks other services from
naming the variable or mounting paths at, under or above the checkpoint.
It checks canonical paths, `volumes_from` the stager and named volumes bound
to host paths. The only exception is `restic-cron-hetzner` with the exact
bind `/var/lib:/backup/var/lib:ro`. This read-only backup mount cannot write
the checkpoint. All other mounts on that service remain subject to the guard.
The assertion also refuses a stager that lost the variable or mount, for
example when an overlay replaced a list instead of appending to it. Recovery is
always safe: an empty, missing or corrupt checkpoint makes the next start do the
original full strict scan, and rollback ignores it. After a stager restart, a
`v2_stage_ready` line with `scanMode` `"tail"` and no
`v2_stage_checkpoint_disabled` line shows the checkpoint is in use.

Desk state follows [rev 9 `desks[].state`](../docker/joe-board-pusher/contracts/data.schema.json):
`stuck` when any desk evidence is unavailable/stale, `working` for positions,
active orders or executions on the executor's current NY day, and `sit-out`
otherwise. Evidence comes from the pusher's existing broker position/all-open-order
replies and completed family execution cycles, using the same dated ownership
policy and shared 420-second freshness bound as its readers; unknown ownership is
unavailable, never inferred. Read-only `reqAllOpenOrders` runs on connect and
every 60 seconds via the existing 5-second maintenance tick, with one reply
in flight. Each reply starts a fresh `(orderId, clientId)` set; `openOrderEnd`
atomically replaces the previous set (even when empty) and stamps its own
completion clock. Pending replies retain the last completed set and clock;
without an end marker no overlapping request is sent, and the old clock expires
after 420 seconds to `stuck`. Publication and cached executor order rows never
renew it. A new connection generation discards the pending reply. Executions
already use read-only `reqExecutions` 30 seconds after each completed cycle,
with a 20-second request timeout and existing retry backoff; identical completed
replays renew activity evidence, missing `execDetailsEnd` cannot prove absence,
and unchanged money keeps its original timestamp. NY midnight requires a new
current-day execution reply, and the mirrored day function is tested against
executor `brakeUsage`, including DST and weekends. No executor API or code change is added. Desk action
says "Valuation is not exact yet."; money remains null with `not_exact_yet`.
KEEP rows retain their existing scope and reasons.

R14 (`household-v2-switch-set-r14-202610201330`) parses completed raw IB fill
times with the family classifier's `executionTime` path, compares epochs and
stores canonical ISO activity times. Client 229 belongs to J from
`2026-10-06T13:40:47Z` inclusive; one second earlier remains unowned.

R15 (`household-v2-switch-set-r15-202610201500`, rollback
`household-v2-switch-set-r14-202610201330`) adds intent-only
attribution for the configured executor clients (700/705). The pusher reads
`/var/lib/paper-desk-executor/ledger.json` through a read-only directory mount;
the executor source and authority stay unchanged. Exactly one place intent's
`result.bracket` client/parent-or-stop key, or flatten intent's submitted
`result.flattened` client/order key, must match the execution's `(clientId,
orderId)`. Retained rows without that key require an exact execution-ID/client/
account lookup in the executor's own executions first. Missing/pruned evidence,
ambiguity and desks outside the explicit table stay unclaimed; orderRef prefixes
never assign ownership. OPS-403 applies Amy's fixed intent-desk table:
`j → j`, `j2 → j`, `j5 → j`, `joe → joe`, `joel → joel`. The original intent
desk is kept on the internal attributed execution as `subDesk` and in history
evidence, with no rev 9 output field. Unknown desks emit the value-free
`executor_intent_desk_unclaimed` event with the desk token and fixed cause only.
KEEP is excluded first, and dated/static assignments including 229 are unchanged.
The shared rule covers v1 valuation and v2 activity; `v2_desk_state` includes
value-free matched/unmatched counts per executor client when available. Its
policy hash selects a new baseline without changing retained history or files.

R16 (`household-v2-switch-set-r16-202610201700`, rollback
`household-v2-switch-set-r15-202610201500`; OPS-404) generates v2 at the worker's
observation-receipt instant, captured at sequence reservation before the v1
body-store handshake. Each roughly 30-second cycle advances `generatedAt` even
when the book stays unchanged for roughly three minutes. Pair v1 and v2 by
`v1Sha256`, never timestamp equality; v1 generation remains inside the stored v1
body. The receipt's `generatedAdvancedAt` tracks advancing v2 generations.
The existing durable `lastGeneratedAt` clamps the generation floor across
restart. The sequence-state keys stay unchanged, but **r16 pairs with source
times different from `generatedAt` are not readable by r15**: r15 requires
account and position `observedAt` to equal `generatedAt`, whereas r16 preserves
source times. R15 validates every retained pair on open; leaving even one such
pair causes `stage_storage_invalid` / `startup_invalid`.

R17 candidate (`household-v2-switch-set-r17c-202610202345`; OPS-408) flips
publication in the pusher only when the selected release set's
`board.data_schema == "v2"`. The current v1 set retains r16d images and its exact
environment/mounts; the source build context/restart trigger still changes with
production `.mjs`. Pusher and stager use `joeSet.pusher.image`, executor uses
`joeSet.executor.image`. The OPS activation commit (OPS-354) selects the matching
r17 images in the release set and moved the joedesk lock to 6eacd6c7 (JOED-58 retry; d36b5295 was the first attempt).
Since JOED-39 the v2 set pinned r18a (ops_test), since JOED-57 r18c (gateway heartbeat + CodeQL timer bound), since JOED-62 r18f (attribution memory; r18d and r18e were its pre-CodeQL-fix folds, never live), since JOED-63/HOSTD-77 r19a (FX stale clock on IB's raw rate; unknown gateway evidence omitted, never false), since JOED-60 the joedesk lock was a60f4c56 (sequence 28; JOED-59 was 040d6756, sequence 27), since JOED-75 it was cdf843a5 (sequence 29), since JOED-78 it was d4eb6627 (sequence 30), since JOED-84 it was 20c37cdd (sequence 31), since JOED-87 it was 8be38581 (sequence 32), since JOED-90 it was e96ff9a5 (sequence 33), since JOED-97 a3a3683d (sequence 34), since JOED-99 2d36c7b4 (sequence 35), since JOED-106 b1863082 (sequence 36), since JOED-122 aedc6664 (sequence 37), since JOED-159 95aa9342 (sequence 39; sequence 38, 9ec65b46, was published but never deployed), since JOED-171 2ad81321 (sequence 40), since JOED-172 daa49125 (sequence 41), since JOED-174 a76621e4 (sequence 42, published, never live), since JOED-177 36fecfeb (sequence 43, live 2026-11-01T11:14:45Z), and since JOED-183 it is fa97f884 (sequence 44).
Release 44's board (like release 43's) accepts contract revision 11 beside revision 10 and still accepts existing revision-9 payloads. JOED-149 prepares the r21 pusher with the complete vendored revision-11 set and revision 11 configured for pusher and stager; host activation and live producer sign-off remain separate gates.
JOED-100 prepares `household-v2-switch-set-r20c-202610271530`: r20b's JOED-86
pusher code plus the bounded ownership history (JOED-100, #1159). r20a and r20b
carried the JOED-86 code (r20a was its first prestage: its build context had
mode-600 files, USER node could not read `/app`, and the switch rolled itself
back on 2026-10-26, never live; r20b went live). The image carries the merged
pusher code, with revision 9 still the default. Phase B activation and real
producer sign-off remain separate; this tag does not set `JOE_V2_CONTRACT_REV=10`.
Prestage the immutable image before one validated host build and activation.

JOED-100 prepared `household-v2-switch-set-r20e-202610291640`:
r20e = r20d + OPS-497 (pusher two-rate Today via proven SOD FX); r20d = r20c (#1159 bounded ownership history) + #1171 (JOED-102 bounded
stager cold start, stager-only checkpoint). r20c was built but rolled back on
2026-10-27 and is never deployed by this combined re-land. The new tag prevents
reuse of the earlier r20c image without the checkpoint code.

JOED-149 prepared `household-v2-switch-set-r21-202611031258` from the
committed rev-11 implementation `729ddf040951a5a0f4ee3acada8613d62255227e`.
Both `v2.pusher.nixcfg_rev` and `v2.executor.nixcfg_rev` name that commit;
`git rev-parse REV:SOURCE_PATH` derives pusher tree
`eda3c8d69c3b555c9136bf30195d1ffafa82f99f` and unchanged executor tree
`92e261d0dd504b30d8ec8850641310e129f7a8fe`. Tag-related docs/tests are outside
the filtered image context, and the executor comment changes no copied runtime
source. Build this new tag from that runtime tree before an approved activation;
switch never rebuilds it. Every board entry and both legacy rollback sets stay
intact. The csb0 Compose values and joedesk source pin stay unchanged.

OPS-557/OPS-567 prepared `household-v2-switch-set-r22-202611102200` from the committed
implementation `0faf0a8d5f276ef15e1487bc01766f79df9a6ffd` (#1228). The pusher source changed, so the
deployment needs a new immutable tag: services are `build` = source with
`pull_policy = "never"` and the switch runs no `--build`, so an unchanged tag
would silently keep running r21. Both `v2.pusher.nixcfg_rev` and
`v2.executor.nixcfg_rev` name that commit; `git rev-parse REV:SOURCE_PATH`
derives pusher tree `c7ae810fb0e9f153cbd37fb2ae2773d8895ee844` and unchanged
executor tree `123eefa72d3a8484a4e3c7cf474306aa5ab87628`. Seed r22 on hsb0 from that
runtime tree before the switch, never over an existing tag; keep r21 as the
immediate rollback (OPS-557 procedure). Before seeding: refuse if the r22 tag
already exists on hsb0 (never build over a published tag). Before switching:
refuse unless the seeded r22 image's recorded source tree is the pinned pusher
tree, and refuse if the selected tag equals the running image while the pinned
pusher tree differs from the running one. Merge #1228 with a merge
commit (not squash) so the pinned commit stays reachable from main.

OPS-556 prepared `household-v2-switch-set-r23-202611131200` from
`5b754845115206c7d8469b1629eb644874f32185` (#1249). The v2 pusher pin is tree
`fc9f97db3b022df988bbd473481404611b1df111`; the executor pin is tree
`fc279405adfeaf54a7253ebc228542d2015ab77f` at the same revision. The executor
module subtree changed only in its r22 comment since the r22 pin. Its effective
runtime code also includes the reviewed Results producer source when capture is
on: `server.mjs` imports `results/capture.mjs`, which imports the changed `fifo.mjs`.
That bundled source changes the executor source volume's Nix store hash.
The stager files are unchanged and follow the pusher source/image pin.
Seed r23 once from `git archive 5b754845115206c7d8469b1629eb644874f32185:hosts/hsb0/docker/joe-board-pusher`,
verify its recorded tree against the release set and new image ID, then switch
all four services together: pusher, stager, executor and `agent-mailbox`.
Refuse if the selected tag equals the running image while the pinned pusher
tree differs from the running one. Never rebuild a published tag. Retain r22
`household-v2-switch-set-r22-202611102200`, full image ID
`sha256:8a768c6551ddc4500c7885bad1a6b71d8375a70b6014383408b9306bf02829b0`,
and record the exact pre-switch generation for rollback. Merge #1249 as a merge
commit so the pinned source revision remains reachable. Build the system from
that merge commit M, never prebuild a toplevel from the PR head (configurationRevision differs).
This is step 2 of the ordered OPS-556 deployment: `equityCloseFirstDay` stays
null, the pusher's `JOE_EQUITY_CLOSE_FIRST_DAY` is empty, and the Results
producer has no such environment variable. tmpfiles creates
`/var/lib/joe-desk-equity-closes` with mode 0700 and uid/gid 1000:1000; only
that handoff directory is added read-only to Results. Pusher private state
remains unbound and hidden by InaccessiblePaths. The later step 3 separately
sets a reviewed fixed Vienna first day on or after the r23 activation day and
switches again; do not derive it from the clock. Preserve recorder state,
outcomes and pin across rollback. An r22 rollback disables the new recorder;
never truncate outcomes or move the pin backward.

OPS-556 / JOED-196 now prepare `household-v2-switch-set-r24-202611172230` from
`141676c543ce1f3c0e5fb3f0d24117432fa7c1c4` (the merge of #1251 and #1260). The v2 pusher pin is tree
`ff8daede6c668cf60783b0ceea7a9eb77fc0edc4`; the executor pin is tree
`01683d51760c31ed8c2b23668a38649210a3c5ba` at the same revision. Only README/tests
change under the pusher path in this release commit; they are excluded from the
image build context. The executor's image-comment edit changes no runtime source.
Seed r24 once from `git archive 141676c543ce1f3c0e5fb3f0d24117432fa7c1c4:hosts/hsb0/docker/joe-board-pusher`,
verify its recorded tree against the release set and new image ID, then switch
all four services together. Never rebuild a published tag. Retain r23
`household-v2-switch-set-r23-202611131200` and the asserted pre-switch generation for rollback.
The first-day pin remains the reviewed fixed `2026-11-18` from #1251; preserve
recorder state, immutable outcomes and that pin across rollback. Build the system
from the reviewed merge commit, retaining the pinned source revision's reachability.

The pusher, stager, executor and mailbox share the tag and recreate together;
the existing compose post-recreation also recreates `hsb0-home`. The exact allowed
r23 runtime delta is the shared r22-to-r23 image selection, the pusher
read-write bind `/var/lib/joe-desk-equity-closes:/var/lib/joe-desk-equity-closes:rw`
and empty `JOE_EQUITY_CLOSE_FIRST_DAY=` entry, plus the Results producer
read-only bind of that directory and new `InaccessiblePaths` entries
`-/var/lib/joe-board-pusher` and `-/var/lib/joe-household-v2-stage-checkpoint`.
The producer's `ExecStart` source hash changes for the reviewed OPS-556 source;
its invocation otherwise stays unchanged. With capture on, the executor also
bundles that source: allow only the store hash in the single
`/nix/store/<32-char-hash>-paper-desk-executor-source:/executor:ro` volume entry to
change, preserving its list position, destination and read-only mode. Prove with
Git from the running revision to C (check-only) or M (switch) that
`modules/paper-desk-executor` changes only in the exact reviewed `default.nix`
comment, including unchanged file modes/types, and `modules/tailnet-peers` has no
changes. The volume content changes only through the bundled producer source;
the code the executor reaches is unchanged: `results/capture.mjs` is untouched and
imports only unchanged `fifo.mjs` exports (`resultsDesk`, `unavailable`,
`invalidFillField`); the `fifo.mjs` change is in `dayCloses`, which capture never
calls. All other store paths and runtime fields stay equal. The handoff
tmpfiles rule is exactly
`d /var/lib/joe-desk-equity-closes 0700 1000 1000 - -`. Reject any other runtime
definition change. The gateway container stays unchanged. For the r23
promotion, rollback activates the asserted pre-switch generation with retained r22.
Print the recorded activation command for the operator; never roll back automatically.
For the historical r22 promotion, rollback activated the
asserted pre-switch generation with its retained r21 image through the
[OPS-557 rollback procedure](../docker/joe-board-pusher/README.md#ops-557-rollback-to-the-pre-change-image)
(archive/move-aside; moving only the pointer cannot recover). Earlier
promotions rolled back to r19a; that is historical.

In v2 mode, only the `current.json` committed pair is eligible. The existing
stager reader validates it and returns the exact snapshot bytes for POST.
The pusher gets a nested read-only bind of exactly `v2`; staging stays
network-none with a writable v2 mount. No new committed sequence means no POST,
with no v1 fallback. V1 still produces stored evidence with
`v1PostStatus: "not_posted_v2_active"`; only a real body-store failure uses
`v1Status: "v1_unbound"`. OPS-392 collectors must not count either as successful
v1 board acceptance; require a numeric successful HTTP outcome. Match v2
acceptance by seq/body hash in the pusher-owned posting state.

Preserve `/var/lib/joe-board-pusher/v2-post-state.json` (0600) outside `v2`.
It atomically stores the last-posted sequence/hash, uncertain attempt and the
latest 128 value-free POST outcomes, bounded to 65536 bytes. ReceivedAt is null
when no board receipt is available; recordedAt still records the local outcome
time. Only a greater committed sequence can advance the cursor. A 422
`sequence_replayed` records a terminal outcome for retry/migrated-pair handling;
OPS must migrate from the same retained bytes and preserve the allocator,
because the response itself does not attest remote byte identity.

**2026-11-10 — OPS-557 / OPS-567 pusher attribution deployment.** Planned
window: 22:25–22:40 Europe/Vienna. Before activation, run the
[OPS-557 pre-deploy replay gate](../docker/joe-board-pusher/README.md#ops-557-pre-deploy-replay-gate)
offline on **fresh, consistent deploy-day copies** of `family-history.json`,
the executor `ledger.json`, `executor-attribution-memory.json` and
`family-ledger.json`. Pass `--deploy-date` with the intended activation instant
(22:25 Vienna = `2026-11-10T21:25:00Z`); history `updatedAt` and family-ledger
`coverageThrough` must be within the preceding **60 minutes**, inclusive, with
no future clocks. Require exactly one fill per override in effective history
and both raw and merged family-ledger rows, agreeing with the README table (conId 4815747,
client, side, quantity, time), **J NVDA +8 before → 0 after**, Joe NVDA 0 after,
and every other symbol's lots and realised results unchanged. Keep value-free
PASS/FAIL output and counts as evidence. **Any FAIL or nonzero exit: do not
deploy.** Re-copy and re-run if inputs change before activation.
The expected rollback target is JOED-149 (#1224), merge
`84ae0f6219eb36784376c8d49fde7b797d9a2005`, image
`household-v2-switch-set-r21-202611031258`, contract revision 11, scheduled
for 2026-11-09 23:20–2026-11-10 01:00 Europe/Vienna. Verify that pre-switch
target and follow the [OPS-557 rollback procedure](../docker/joe-board-pusher/README.md#ops-557-rollback-to-the-pre-change-image):
stop the matched pusher/stager, archive the pointer and every retained pair
outside `v2`, preserve allocator/lock inode, receipts, posting state and all
baselines, then verify a fresh committed/published sequence above high-water
**and J/all-desk money availability and reconciliation** in that snapshot.
The old worker rejects the new basis on revisions 9, 10 and 11; moving only
the pointer cannot recover it. Preserve the archive as evidence.
Also archive the live `executor-attribution-memory.json` and make no manual
edits, trims or restores to it (the worker itself may add new proofs): once it
contains a j3/j4 proof, r21 rejects the **entire** file and J/all-desk money
stays unavailable despite a fresh sequence. Never remove or edit those proofs or
restore an older memory to make rollback pass. The recovery path is coordinated
**roll-forward** to the reviewed OPS-557/OPS-567 runtime using the preserved
memory: the activation procedure again, with fresh deploy-day copies and a new
`--deploy-date` replay (every PASS), then the switch and live checks. Money is
recovered only when the next published snapshot shows desk J's
`desks[].pnlSources.open.status` = `available` (and `pnlSources.day.status`
once SOD proof exists) with all-desk aggregates no longer withheld; transport
recovery alone is not desk-money recovery. r21 also rejects a live j3/j4 intent without a saved proof.

**History, do not use:** since the v2 activation there is no way back to r16d and
the v1 board (OPS-410); r16d posts v1, which the v2 board refuses.

The r17 rollback image was `household-v2-switch-set-r16d-202610201800`.
**Before activation, r17 → r16d needs no move-aside. After activation, it does:**
r16d's receipt validator rejects `not_posted_v2_active`, including in the
append-only stager log. The new sibling posting-state file and its `.tmp` are
ignored by r16d and need no move. Use the normal separately authorized,
coordinated release-set/board rollback, with a verified private backup:

1. Apply the existing executor restart guards: **0 claimed intents** and healthy
   executor before restart, then verify health/reconciliation after it. All three
   services share the image, so r17 selection also restarts the executor. No
   executor admission, replay, health or ownership guard changes in r17.
2. With pusher and stager stopped, archive **all** `v2/pair-*`, `v2/current.json`
   and `v2/receipts.jsonl` into a new dated sibling directory outside `v2`.
   Also copy `v1-cycles` into that archive before pruning can resume. Preserve
   unexpected residue for review. Never put the archive inside `v2`.
3. Keep `v2/sequence-state.json` and `v2/.allocator.lock` untouched, including
   the lock inode, `lastReservedSeq`, `lastGeneratedAt` and gateway high-water.
   Keep the new posting-state file and v1 evidence in place. r16d opens the
   empty retained-pair set, creates a fresh receipt log and reserves strictly
   above the saved high-water; no re-enrollment or log rewriting is needed.
4. Select the retained r16d image and matching v1 board/release set through the
   reviewed rollback path. r16d posts v1, so it cannot publish to a v2-only board.
   Verify the new stager pair exceeds the high-water and executor health is
   sound. Preserve the archive and posting-state file as evidence.

After migrate-v2 seeds board seq N, a first flip POST can be N with identical
bytes if no newer pair committed, or greater than N otherwise. Strictly greater
is not guaranteed: `StageStore.reserve` durably increments `lastReservedSeq`
before staging; `open` restores it. Preserve this allocator and migrate the
exact retained pair. Do not claim that an independent board seed is synchronized.

R16d (`household-v2-switch-set-r16d-202610201800`; OPS-404) refreshes
read-only positions every 120 seconds on the existing five-second tick while
the session is ready, issuing `cancelPositions` then `reqPositions`. Requests
never overlap, even when an end is overdue. A fresh accumulator replaces the
last completed position set only at `positionEnd`; missing rows disappear.
During a reply, retain the previous completed rows and coverage clock. Partial
positions, portfolio updates and account-download completion never refresh
coverage. A missing end therefore fails closed at age 421 seconds. Both the
all-desk and J family activity paths use the completed coverage clock, rather
than accounting/mark ages. A reconnect retires the pending reply and rejects
its late callbacks. KEEP classification and identical-input v1 POST bytes stay
unchanged.

The R16d rollback image is `household-v2-switch-set-r16-202610201700`.
**R16d → R16 rollback needs no pair move-aside**: the stager, pair/store format,
source-clock semantics and sequence-state keys are unchanged. Select the
retained R16 image through the normal reviewed rollback path and preserve all
`v2/pair-*`, `v2/current.json`, `v2/sequence-state.json`, `v2/.allocator.lock`,
`v2/receipts.jsonl` and `v1-cycles` in place. Verify retained pairs open and the
next sequence exceeds the saved high-water. The R16 positions-age bug returns
on rollback; it does not justify editing source clocks or resetting the store.

For an authorized **r16 → r15 rollback**, first confirm the previous NixOS
generation selects `household-v2-switch-set-r15-202610201500`, then perform these
steps on hsb0 (never run the rebuild on macOS):

1. Stop the stager and pusher so no pair or v1 body changes during the move:
   `sudo docker stop joe-household-v2-stage joe-board-pusher`.
2. Move **every** `v2/pair-*` directory and `v2/current.json` into a new dated
   backup **outside `v2`**. Keep `v2/sequence-state.json`, `v2/receipts.jsonl`,
   `v2/.allocator.lock` and `v1-cycles` in place; never reset or re-enroll the
   allocator. Also copy `v1-cycles` into the backup: the pusher's normal reconnect
   pruning follows the now-empty pair set, so the archived bodies preserve the
   moved pairs' provenance. In a root Bash shell, with both containers stopped:

   ```bash
   set -euo pipefail
   state_root=/var/lib/joe-board-pusher
   backup_dir="$state_root/rollback-r16-$(date -u +%Y%m%dT%H%M%SZ)"
   mkdir -m 0700 -- "$backup_dir"
   if [[ -d "$state_root/v1-cycles" ]]; then
     cp -a -- "$state_root/v1-cycles" "$backup_dir/"
   fi
   shopt -s nullglob
   pairs=("$state_root/v2"/pair-*)
   if ((${#pairs[@]})); then
     mv -- "${pairs[@]}" "$backup_dir/"
   fi
   if [[ -e "$state_root/v2/current.json" ]]; then
     mv -- "$state_root/v2/current.json" "$backup_dir/"
   fi
   sync
   ```

   Never delete the backup or put it inside `v2`: unknown entries there fail
   closed. Preserve any unexpected residue for coordinator review.

3. Run `sudo flock -w 900 /run/hsb0-deploy.lock nixos-rebuild switch --rollback`. Verify the r15 stager opens with
   no retained pairs and continues above the saved sequence high-water; keep the
   dated backup as evidence. No sequence or receipt-log edit is required.
4. Accept the bounded source-clock transient: r15 uses retained `lastGeneratedAt`
   as a floor on `book.ts`. It returns `source_time_invalid` until `book.ts`
   reaches or passes the r16 wall-clock floor, normally within one IB account
   update cycle (about 180 seconds with a healthy source and clock). Do not reset
   `lastGeneratedAt`; verify a new pair commits at a higher sequence once the
   source catches up. If the source does not advance within that cycle, investigate
   source/clock health rather than changing the allocator.

Desk reader times are fresh inclusively from v2 generation minus 420 seconds
through generation plus 30 seconds. Missing or unparseable times are unavailable;
older times or times beyond the future allowance are stale. Reader observations newer
than the book stay fresh, and diagnostics use the observation clock. NAV/cash
summary callbacks and completed position replies keep separate
source clocks in the private handoff, so unrelated callbacks cannot renew them.
Account `observedAt` is the oldest emitted money source; positions retain their
coverage observation time. Legacy frames fall back to book time. A source older than 420
seconds at generation withholds NAV/cash with `source_unavailable`; stale
positions keep values null with that reason and clear unproven desk ownership.
Readiness still requires a completed API reply younger than 60 seconds. At over
420 seconds its reason is `snapshot_stale`, with `apiSessionReady:false` because
rev 9 requires a boolean rather than null. Contracts remain revision 9.
The shared 420-second freshness bound covers desk readers and source honesty,
about twice IB's 180-second cadence plus margin. The separate board-side
five-second generation allowance remains unchanged.

The ownership change selects
`/var/lib/joe-board-pusher/day-baseline.<policyHash>.json` automatically.
Preserve legacy `day-baseline.json` and all other policy files; no retirement
command is required on switch. Before R14, a policy mismatch blocked v1 DAY
permanently, including across NY midnight and restart. R14 starts the new policy
without reusing old values. V1 DAY is unavailable/null until a complete fresh
KEEP-excluded equity vector is proven from retained execution/fee history,
ownership, marks and FX and saved durably. That sample supplies today's fixed,
explicitly approximate `session_open_proxy`, initially zero relative to its
actual sample time; earlier day change is excluded. A restart keeps that
reference. Bad/stale evidence, corrupt active-policy files and persistence
failures stay unavailable (`day_pnl_unavailable`). The next NY calendar-day
midnight can promote exact SOD only with a candidate no more than five minutes
old, continuous authoritative execution coverage and the matching boundary
history digest. Otherwise the next valid new-day sample supplies a new proxy.
V2 `dayPnl` remains null with `not_exact_yet` through either v1 recovery path.
R16d rollback uses `household-v2-switch-set-r16-202610201700`; preserve the legacy file
that the old image reads and every policy-keyed file.

Staging retains the newest **N=10 pairs by sequence count**, never age; the
reviewable `StageStore.retainPairs` constant override supports 10–1024. Preserve
`current.json`, `sequence-state.json`, `.allocator.lock` and `receipts.jsonl` on
restart. For r16 → r15 rollback, use the move-aside procedure above: preserve
the pairs and pointer in the backup, and keep sequence state, lock and log in
place. The 0600 append-only log records one sequence/outcome
(`committed`, `rejected` or crash-recovered `staged`), timestamps and snapshot hash
per staged/resolved sequence, without payload values; pruning never removes log
records. Pruning uses checked `.retired-<seq>` tombstones for interrupted cleanup.
A local commit emits `{event:"v2_stage_committed",seq}`; it proves local staging,
not board acceptance. Recovery validates retained pairs and log integrity before
pruning; torn logs or unknown files fail closed and preserve evidence for review.

## JoeDesk Results producer (JOED-39, enabled in config; switch pending)

On 2026-10-20, JOED-39 sets `nixcfg.joeResultsProducer.enable = true` in hsb0's
configuration. The OPS-354 csb0 cutover is live since 2026-10-21 (the token-only
`POST /joe/inbox/results` answers 401 without a token); Amy's JOED-38 sign-off and
the JOED gate remain before the host switch. No live enablement is claimed.
The household pusher tree (`hosts/hsb0/docker/joe-board-pusher/`, its README
included) stays byte-identical, so the pinned pusher source is unaffected.
The endpoint is exactly `https://cs0.barta.cm/joe/inbox/results`, on the board's
`https://cs0.barta.cm/joe/` origin (csb0 RUNBOOK and JoeDesk README).
`ingressHost = "cs0.barta.cm"` and `ingressAddress = "89.58.63.96"` pin TLS and
egress to csb0's declarative `networking.interfaces.ens3.ipv4.addresses` address.
The module retains the default KEEP set (`SXR8`, `TSLA`) and applies it to the
already enabled executor capture. It uses the existing
`age.secrets.joe-board-push-token.path`, from the same agenix file as the
household pusher's read-only token mount. Systemd `LoadCredential` supplies a
private raw-token copy; there is no new secret or format conversion.
The producer runs as uid 1000 with group `users`, reads executor files by owner-uid access through a read-only mount, and keeps its own state directory private (`0700`, umask `0077`).

Local gates on 2026-10-20 passed: T100's 277 producer tests, its 10 module
evaluations and actual hsb0 wiring evaluation; T93's 850 executor tests and its
module/guard checks; and all six applicable pre-commit hooks (the justfile hook
had no matching file). T100 also verifies the IP against csb0's configuration,
the shared agenix file/path, capture KEEP agreement and the systemd sandbox.
Full hsb0 `nix eval` of `system.build.toplevel.drvPath` was attempted offline,
but the worker sandbox denied Nix daemon/store access; that gate remains
unverified and must pass outside this sandbox before activation. No NixOS build
ran. The operator must also complete the paper proof and approval gates at the
end of this section. The board deployment pin is unchanged.

Non-200 responses and refused redirects from `POST /joe/inbox/results` count as
delivery failures. The producer
keeps both journals, logs value-free diagnostics and retries with a fresh,
durably reserved sequence and recomputed snapshot. Failure backoff grows through
1, 2, 4, 8 and 16 seconds to a 25-second ceiling, bounded by the normal
25-second cadence. No failed delivery becomes accepted output. Capture continues;
the append-only producer journal grows with sequence reservations, source events
and changed health, so monitor disk space during a prolonged outage. Never
truncate either journal or reset sequence state to clear a delivery failure.

Rollback, producer only: `git revert -m 1 <#1059 merge>` through a reviewed PR
and the separately approved hsb0 switch. A JoeDesk v2 rollback (release set
`active` away from `v2`) turns the producer off in the same switch, because
`enable` follows `joeRelease.active == "v2"`. Retain
`/var/lib/joe-results-producer/results.jsonl` and
`/var/lib/paper-desk-executor/results-input.jsonl`; executor capture remains
explicitly enabled. Keep the prior generation and compatible pins for recovery.

Household v2 health/account and equity fragments are outside v1 scope: the
service neither reads nor mounts the household producer directory. No fixtures
are selected by the service. No LIVE mode or Gateway client exists in the producer.

The already enabled executor capture writes
`/var/lib/paper-desk-executor/results-input.jsonl` before admission pruning,
recon compaction and ordinary saves. Each hash-chained, fsynced line commits a
whole capture cut or a small FX-only event. Cuts contain only owned Stage-0
fills, commissions, close FX and reconciliation evidence with hashed identifiers.
Capture exceptions retain the full ledger without pruning or recon compaction;
admission/save proceeds within the capacity limits below if the ledger remains
writable. If ledger publication itself fails (including ENOSPC, EDQUOT, EROFS,
EIO or EFBIG on the shared state volume), the existing intent failure remains:
HTTP 500 `status: "rejected"` for a failed claim save, no broker call and no
in-memory claim carried into later loads. If rename/link succeeded before a
directory-fsync or cleanup error, the visible claim remains on disk for the
existing uncertain/replay handling; that failed save still makes no broker call.
A failure after a durable claim keeps
that claim's existing uncertain/replay behavior; an alert never authorizes
execution without durable evidence. Legacy migration remains pending with its
complete evidence until capture succeeds.

Book polls load read-only snapshots without initialization or migration. Failed
capture during a migration never publishes that reader's snapshot; the exclusive
save publishes its diagnostics alongside the current claim and delivery receipts.
Startup capture also runs on that exclusive queue. Journal initialization,
append/fsync or migration-publication failures leave the executor listening with
its capture hook installed and evidence retained. If diagnostics cannot be saved,
health retains them in memory until a later exclusive publication succeeds,
for both startup and ordinary save failures. It reports
`resultsCapture.persisted: false`; only diagnostics and delivery bookkeeping
are retained, never undurable intent/evidence changes. An unsaved diagnostic
cannot survive process termination, but startup redetects a continuing outage.
Exception text and filesystem paths are excluded from these capture diagnostics.

Executor `/v1/health` and loopback Results health (`127.0.0.1:8472`) report
`status: "degraded"` after a capture/catch-up failure. This is executor health:
it does not set HALT or change trading brakes. The Results producer projects it
to the board contract's existing executor `status: "degraded"`, keeping its
`halt`, `brakes` and gateway fields independent. Board rendering and changes to
the pinned board contract belong to JoeDesk. The executor endpoints expose
the following fields for that consumer; size diagnostics are not added to the
pinned Results wire contract here:

| Field                                                  | Meaning                                                                                                                                                         |
| ------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `resultsCapture.ok`, `resultsCapture.degraded`         | False/true during an unresolved capture or catch-up failure                                                                                                     |
| `resultsCapture.persisted`                             | False while capture/delivery diagnostics live only in memory; true after their ledger publication succeeds                                                      |
| `resultsCapture.state`, `reason`                       | `ok` with no reason; otherwise `degraded` with `results_capture_failed`, or `ledger_size_limit` when new admissions are blocked                                 |
| `resultsCapture.since`, `lastErrorAt`, `code`, `count` | Outage start, latest failure, fixed value-free error class, cumulative failure count                                                                            |
| `ledgerBytes`, `ledgerMaxBytes`, `ledgerPercent`       | Current on-disk ledger bytes, 16 MiB cap (16,777,216 bytes), percent used; also repeated inside `resultsCapture`                                                |
| `resultsCapture.ledgerCapBytes`                        | Alias of the existing `ledgerMaxBytes`; both remain 16,777,216 bytes                                                                                            |
| `resultsCapture.admissionThresholdBytes`               | 15,099,494 bytes: 90% of the existing ledger cap, rounded down                                                                                                  |
| `resultsCapture.newAdmissionsBlocked`                  | Capture degraded and ledger at/above that threshold; new placement admissions are refused                                                                       |
| `resultsCapture.lastRecoveredAt`                       | Most recent successful capture, catch-up compaction/prune and ledger publication                                                                                |
| `resultsCapture.alertDelivery`, `lastAttemptAt`        | `unconfigured` without the local mailbox; otherwise `pending`, `delivered` or `failed`, plus latest UTC delivery attempt when present                           |
| `resultsCapture.durability`, `durabilityCode`          | `uncertain` plus a fixed code (allowlisted, otherwise `unavailable`) while a capture-durability warning is held (set/cleared: see 'Capture-durability warning') |

The allowed-peer `GET /v1/health` on port 8470 exposes these names, as does
loopback Results health. JOED-45 replaces the JOED-43 interim board mapping
with the vendored rev-9 contract: capture failure below the admission bound maps
to `safety.executor.status: "degraded"` with `reason: "results_capture_failed"`;
`newAdmissionsBlocked` or `reason: "ledger_size_limit"` maps to `degraded` with
`reason: "ledger_size_limit"`. `executor_broker_disagreement` takes priority
over both. The producer includes `ledgerBytes` and `ledgerCapBytes` together
when both are known safe integers (bytes ≥ 0, cap ≥ 1); otherwise it omits both.
Bytes above the cap remain valid telemetry. No cap is sent without bytes, and
byte counts alone never infer an admission block. The data contract id remains
`inspr.joe.household.v2`.

At the threshold, NEW placement intents fail closed with HTTP 422 and both
`code` and `reason` equal to `results_capture_degraded_ledger_cap`. They receive
no claim and make no broker call. Failed capture still skips all pruning: never
destroy uncaptured evidence to make space. Idempotent replay remains available.
Recon, cancel, flatten and modify-stop remain allowed at this new threshold so
existing positions can be reconciled or made safer. Existing ownership, KEEP,
HALT, order checks, claim/execution budgets and the hard persistence cap remain
enforced for those actions. The 10% margin reserves headroom for in-flight work
and safety actions; it cannot promise unlimited reconciliation growth or writes
on an already full filesystem. Restore capture/storage before exhausting it.

Persisted `resultsCaptureAlerts` receipts have one active row per fixed error
class, plus at most 128 resolved outage receipts. Each class alerts/logs once per unresolved outage,
including across alternating errors, repeated saves and executor restarts; no
exception messages or broker values are included. Active receipts remain until
recovery; resolved receipts expire from their last observation using the
foreign-alert retention period. A successful capture alone, admission pruning,
legacy migration or health polling cannot clear degradation. A save must capture,
successfully catch up recon compaction and retention pruning, and publish the
ledger before setting `ok: true`, `lastRecoveredAt`, and each active receipt's
`resolvedAt`. Capture success followed by catch-up failure retains full evidence
and degraded health for retry. The same class can alert again after recovery.
Health polling does not retry a pending capture migration.

When both executor and mailbox modules are enabled, capture alerts also go to
Amy's existing mailbox inbox. A separate Unix listener at
`/run/agent-mailbox-local/sender/mailbox.sock` constructs the
`paper-desk-executor` sender identity. The host parent is 0750 root:1000;
its socket directory is 0700 1000:1000 and the socket is 0660. Only the mailbox
and executor containers mount it; the executor mount is read-only. The socket
creation umask stays restrictive through asynchronous listen and final chmod,
and is restored after success or failure. The socket
accepts only `POST /v1/messages`, recipient `amy`, JSON ticket `JOED-43` and
`X-Ticket: JOED-43`. Every read, health, ack and events route is 403. TCP peers
cannot claim this identity. Existing TCP source identity, firewall rules and
message UTF-8/control/bidi checks still apply.

The background sender sends one value-free message per class outage and one
resolution, containing only event, fixed class code, since/at timestamps,
ledger bytes/cap and admission-block flag. It never waits on the intent path.
Each attempt has a one-second absolute deadline; five attempts use bounded
backoff of 250 ms, 1 s, 4 s and 15 s. Attempts and delivered markers normally
persist on the outage receipt. When the shared volume cannot persist an
attempt marker, the sender still posts best effort, with one in-memory delivery
record per class and at most one post in flight. It uses the same five-attempt
budget and backoff, without growing a retry list. This volatile attempt budget
lasts for the process lifetime; a restart during unwritable storage redetects
the fault and can retry, while the mailbox still deduplicates the message.
For a never-persisted receipt, its class, last durable ledger digest and
modification time anchor the stable delivery key; its message's since/at
timestamp is that modification time (a lower bound on the outage start).
The publication time distinguishes a later healthy rewrite of identical bytes.
This reconstructs the same key and body across restart while the ledger is
unchanged. The first
successful publication adopts that receipt's identity, body and attempt state.
Persisted receipts keep their original identity, so restart does not reset
their retry budget or repeat a delivered message.
Every ledger-store atomic write shares one publication outcome: an error before rename/link
throws with `published: false`; a successful publication returns
`published: true` and `durability: "ok"` or `"uncertain"`, plus an allowlisted
error class when uncertain. A later directory open/fsync/close or temporary
cleanup error cannot turn visible bytes into a failed capture. Published recon
evidence (including its rotated generation) permits the receipt swap and recovery;
a published exclusive migration backup permits migration. An existing regular
backup is validated and kept immutable on `EEXIST`. HALT and both audit
generations use the same writer; audit rotation copies the complete old generation
before publishing the new one. The attribution journal publishes in the ledger.

Capture-durability warning: a published-but-uncertain ledger-store publication, or an audit failure after HALT is published, sets `durability: "uncertain"` with a fixed `durabilityCode` (an allowlisted error code, otherwise `unavailable`). It is held in memory only: a later ledger.json publication that completes with durability ok clears it, provided no other warning arose during that save, migration or single ledger.json write. Publications of other files never clear it, and a restart starts without it. `/halt` 200 reports it whenever it is set; health reports the same value under `resultsCapture` whenever the ledger has `resultsCapture` or capture is on.

`audit()` reads the whole file and atomically rewrites up to 1 MiB, plus fsync
per row. This is safe only while every caller is synchronous and runs in the
single executor Node process. No second process (CLI or tool) may ever write
`audit.jsonl`. Near a full volume, the rewrite needs about 1 MiB free where an
append needed only one row.
After HALT is published, an audit failure still returns HTTP 200 with
`status: "halted"`, `active: true`, `source: "local"`, plus
`durability: "uncertain"` and a fixed `durabilityCode` (an allowlisted capture error code, otherwise `unavailable`); see 'Capture-durability warning'. The halt response reports the current capture-durability warning (see 'Capture-durability warning'), so a healthy halt can carry a warning from an earlier publication or halt. The visible halt is retained;
a failure before HALT publication keeps the existing error response. Repeated
halt requests keep the halt active.
Once a ledger rename or initial hard link succeeds, its published body becomes
the in-memory state, including capture recovery, resolved receipts and delivery
records. Initialization, migration, normal saves, delivery updates and OPS re-arm
all adopt it before a separate, value-free `durability: "uncertain"` warning is
propagated. Ledger persistence still throws on that warning so a claim fails
closed without a broker call. It cannot hide a published recovery or turn
`persisted` false. Only an error before publication may preserve the old state or
pending capture diagnostics.
Pending diagnostics reconcile by outage ID, adopting the published resolution
and delivery record when another generation appears. An unresolved on-disk
receipt also supplies the canonical identity for a never-persisted outage of
that class. Same-generation memory retains newer unsaved attempt results.
Each resolved outage keeps one resolution; a later failure of the same class
gets a new outage ID and mailbox key. Recovery reopens the 90% admission cap
as soon as the recovered body is published, including during a durability warning.
The mailbox deduplicates a stable local delivery key against
its durable inbox and 30-day archive, covering lost replies and acknowledgement.
Resolved receipt retention still applies. `failed` requires operator attention;
restoring delivery does not automatically reset an exhausted receipt's budget.
With the mailbox disabled, only the existing receipt/log remains and delivery
health is `unconfigured`.

After a separately reviewed deployment, OPS can verify the live path without
causing a capture failure:

```sh
sudo docker exec paper-desk-executor node /executor/send-test-alert.mjs
```

This sends exactly one `[TEST] JOED-43 capture alert path check` message to
`amy` over the same socket, exits zero on delivery or nonzero on failure and
prints one value-free line. It never reads or changes the ledger, receipts or
health. Verify receipt in Amy's existing watcher/inbox; do not infer receipt
from a log line alone. The builder does not run this command against production.

### Re-arming a failed capture alert delivery

After fixing the mailbox, OPS can re-arm unresolved receipts whose failure
delivery exhausted its five attempts. From an existing admin-allowed OPS peer
(the executor's `PAPER_DESK_ADMIN_ALLOW`, not an ordinary order peer), run:

```sh
curl --fail --silent --show-error --request POST \
  http://100.64.0.6:8470/v1/admin/capture-alerts/rearm
```

The value-free response is `{"status":"ok","rearmed":N}`. The endpoint
uses the exclusive intent/save queue. It resets only unresolved `failed`
failure-delivery counters/status/backoff, keeping their original body and
Idempotency-Key. It does not capture, compact, prune, clear degradation or
change evidence, claims, resolved receipts, pending deliveries or delivered
markers. The background sender retries; verify `alertDelivery` and Amy's
inbox. A lost reply can safely re-use the same key. If ledger publication
fails before rename, the endpoint returns HTTP 500 without resetting the budget;
restore storage before re-arming. A post-publication HTTP 500 leaves the reset
budget on disk, and the background sender retries that published receipt.
Verify health and Amy's inbox before re-arming again. Do not edit the ledger or
evidence files.

Once the executor transmits a `place` bracket or attempts to send a `flatten`,
`cancel` or amend-stop (`modify-stop`) request to the broker, the POST returns
HTTP 409 `uncertain` if a later ledger save or final result audit fails.
The response includes the bracket IDs for `place` or the closing order IDs
for `flatten` when available.
Before a send, a post-publication intent-save error still returns HTTP 500.

`GET /v1/intents/<intentId>` reports the stored claim or result.
Check GET first; 404 means nothing was stored and a retry will run.
Retrying a stored intent replays its result or returns HTTP 409 `uncertain`
if only the claim was published.

On stderr, `place_save_failed` records the intent ID, error class, publication
flag and stage (`plan`, `receipt` for foreign alerts, `acknowledgement` or
`acknowledgement_retry`).

Mailbox recovery alone does not re-arm an exhausted receipt. Capture
degradation clears by itself only after a successful capture, catch-up and
durable ledger save; that marks receipts resolved and schedules a resolution
message. A failed failure-delivery marker remains `failed` even after a
resolution is delivered, until the resolved receipt ages out under normal
retention. No forced-clear operation is provided. A later outage after
confirmed recovery receives a fresh receipt and retry budget.

Persistent failure grows the ledger: monitor these health fields, alert receipts
and `ledgerPercent`. Journal write/fsync failures latch the writer: restore
storage, retain both journals and the ledger, then restart the executor. Never
truncate or rebuild a damaged journal to clear the failure. Capture disabled
adds no fields and follows the existing retention and admission paths.
FX-only events update samples/status without repeating position or history
proofs; older producers ignore that event type on rollback; samples carried only
by FX-only events are then unseen, so USD days fail closed as partial until
roll-forward. Health rows in the
producer journal record changed health values; every transmission still reserves
a sequence durably, even when health is unchanged. Legacy, unowned and external
activity and policy KEEP symbols do not enter FIFO. The producer opens that
input read-only and keeps
its own append-only `/var/lib/joe-results-producer/results.jsonl`; retain and
back up **both** files. Never reconstruct them from the bounded executor ledger,
rotate them as ordinary logs, truncate a damaged tail, or reset sequence state
to satisfy the board. A damaged journal holds output for operator recovery.

FIFO uses independent `j`, `joe`, `joel` books and emits each closed portion.
M-2 (a) and L-6 (b), approved 2026-10-17: EUR-denominated commissions
use an eight-decimal BigInt allocation budget. Each non-final share is
`halfEvenUnits(fee * portionQuantity, executionQuantity)`; the final portion
takes `originalFee - sharesAlreadyAllocated` without additional rounding.
For seven shares and EUR 3, closing three allocates `1.28571429` and closing
four allocates `1.71428571`, conserving exactly `3.00000000`.
USD and other non-EUR commission shares stay rational (`fee * portionQuantity /
executionQuantity`), with no allocation rounding or final remainder adjustment.
Convert both opening and closing shares at that close's FX, combine them exactly,
then round the combined EUR commission once, half-even, to eight decimals.
A closing execution spanning several entry lots has its own allocation;
a reversal carries the EUR budget or foreign rational shares into its residual
opening lot. Pre-tracking and excluded portions consume their quantities and
EUR allocation budgets, so later portions cannot reuse either.
USD gross uses the exact quantity × price move × close rate product and rounds
once, half-even; EUR gross retains its exact conversion policy. Daily and range
totals sum emitted EUR portions exactly, without further rounding. The final
remainder/conservation rule applies only to EUR commissions; independently
rounded foreign portions need not always sum to a separately rounded total,
and different close FX rates do not imply a fixed EUR total.
The producer reads decimal strings only; the capture SDK boundary converts
Numbers per I-2 (a), as detailed below. Missing or stale USD FX excludes its
portion and marks its day partial with a value-free `conversion-exclusion`
journal record whose `kind` is `fx_missing`.
A missing opening or closing commission temporarily excludes its portion and marks its day partial with journal-only `broker_evidence_missing`, without a durable portion guard, scoped gap or `portionExclusions` count; the next snapshot can emit the trade and restore full coverage when the commission arrives.
Other unexpected failures (for example third-currency commissions or invalid
rates) are excluded with the existing journal-only `source_not_authoritative`
kind. An inexact fee split alone no longer excludes an EUR portion. Their journal
records contain only day/time and hashed desk, instrument and portion identity.
The quantity book advances even on exclusion; other portions keep producing.
A rollback to round 12b and roll-forward keeps any durable `source_not_authoritative` guards that 12b wrote for EUR fee splits; harmless while capture is off.
Coverage is per day across all desks: an affected desk makes the shared day partial while other desks retain their trades and totals.
Each such exclusion adds a 1 ms history gap at the affected close, scoped to
its desk and instrument. Its day stays partial, and later days with fills in
that book stay partial until position evidence covers the gap under the existing
proof rules. Producer health `portionExclusions` counts distinct exclusions
of this kind across polls and restart. Rev-6 wire diagnostics map the guarded
portion and its scoped 1 ms gap to `history_gap`; the original value-free
journal diagnostics remain replayable. Round-9b journals still
replay without rewriting old exclusions
or resetting sequence state. Days previously excluded only for precision now
include their rounded USD portions on the next snapshot and can become full
when the existing coverage and broker-evidence gates pass. With the JOED-20
sampler, USD fills use their own day's latest RTH
observation provisionally (same day, at most 30 minutes old) and the frozen
16:05 New York close when available.
The rate and sample timestamp travel together; a later day's rate never fills
historical holes. Legacy capture evidence keeps its execution-local 60-second
rule. EUR uses identity FX. Existing open lots can seed the
book, but round trips closing before capture began are omitted. `trackingStart`
is the Vienna date capture began; display earlier coverage as **since that
date**, never as a complete lifetime result.

Daily activity rows come from captured executor activity on each Vienna day.
Every Vienna day touching an explicit history or fill gap (including
unattributed own fills) also emits a partial row. Without attributed activity
its desk map stays empty and its total is unknown, not zero. OPS-556 outcomes
never create days or desk rows; exact closes enrich existing activity rows.
Null outcomes remain diagnostics. The v2 contract requires no extra desk rows.

OPS-556 fills `equityClose` from the pusher's dedicated
`/var/lib/joe-desk-equity-closes/outcomes.jsonl` handoff. It uses the same
`calculateDeskEquities` path and exact-value gates as live v2, retaining each
desk's last exact EUR observation of the Vienna day. At the first tick after
midnight (including restart), age is measured **against Vienna midnight**,
with a **120-second** bound: four publication intervals from
`JOE_PUSH_INTERVAL_SEC=30` in `hosts/hsb0/docker/compose-spec.nix`, scheduled in
`pusher.mjs` and enforced by `closeMaxAgeMs` in `desk-equity-closes.mjs`.
Alternative cadences are capped at the unchanged live input-age limit of
300 seconds. The observation clock decides the day: a 23:59:58 valuation
processed at 00:00:02 is credited before rollover; an observation exactly at
midnight belongs to the new day. DST follows Vienna civil midnights.
Missing, stale and inexact outcomes remain null. `restart_gap` is reserved for
whole intervening days before this recorder instance's first tick;
`recorder_gap` identifies days missed while it was running. A broker snapshot
under revision < 10 yields `contract_unsupported`. Producer `no_record`
diagnostics cover every closed day/desk since trackingStart without a record,
including days with no activity. Reasons stay outside Results fields and FIFO
partialReasons. Open-day closes remain null; never substitute a later valuation.

Deploy in this order, after OPS-557 is live and JOED approves the change:

1. Commit the reviewed OPS-556 implementation and prepare the **r23 release
   set**, using a new immutable pusher/stager image tag pinned to that committed
   runtime source tree. Apply the release-set/source-tree checks above; keep
   the preceding release for rollback and refuse to overwrite any existing tag.
2. Prestage the new image on hsb0 and activate r23 with the close pin still
   unset. Services have `pull_policy = "never"`; switch runs **no `--build`**.
   Verify the running tag and source tree include OPS-556. Setting
   `equityCloseFirstDay` alone while r22 still runs yields all-null closes.
3. Set `nixcfg.joeResultsProducer.equityCloseFirstDay` in
   `hosts/hsb0/configuration.nix` to a real fixed Vienna YYYY-MM-DD **on or after
   the Vienna day the new image became live**, then apply the reviewed switch.
   Nix passes `JOE_EQUITY_CLOSE_FIRST_DAY`. The next eligible midnight finalizes
   the first recorded day. Checked-in `null`/unset records nothing.

No earlier day is written, and a fresh install never backfills. Keep the fixed
pin across rollback; a mismatch with durable state disables recording. For a
changed pin, restore the original value through reviewed Nix configuration.
For invalid state, stop the pusher and restore **ONLY the private observation
state file** from a verified backup. Without a valid state backup, preserve the
corrupt observation file in an owner-only archive and move aside **ONLY that
state file** under operator control. Retain the pin and current immutable
outcomes; replay preserves their committed closes. Restart without state starts
on today's Vienna day, leaving missed days unknown. Restore a matched backup
pair **ONLY when the outcomes file itself is lost or corrupt (after preserving
the corrupt copy)**. An older outcomes backup
discards later committed closes and can turn previously published exact closes
into null. Preserve a corrupt outcome stream for operator recovery; do not
truncate it to make validation pass. Never hand-edit or reconstruct historical
values.

The new directory has its own tmpfiles rule, mode 0700 and uid/gid 1000;
outcome files are 0600, readable through the producer's existing uid 1000.
Bind exactly that directory read-only into Results; never bind the pusher's
state directory. The producer's `InaccessiblePaths` also hides
`/var/lib/joe-board-pusher` and `/var/lib/joe-household-v2-stage-checkpoint`.
Private observations stay at
`/var/lib/joe-board-pusher/desk-equity-observations.json`. Both files use
temp-write + file fsync + rename + directory fsync. Outcomes are immutable by
`(vienna_day, desk)` and logically append-only; replay adds no bytes and a
conflict is rejected/logged. Outcomes commit before state advances. Retain
both paths; do not rotate, truncate, reconstruct or hand-edit either.
Nightly Restic covers both files through the read-only `/var/lib` mount.
Restic can read them on opposite sides of a publish. For a matched manual
backup, stop the pusher, copy both files together to an owner-only
off-host archive (directory 0700, files 0600), verify a matched restore in an
isolated location, then restart the pusher. Outcomes cannot be reconstructed.
Startup cleans only this writer's stale UUID `.tmp` files. Repeated recorder
errors log at most once per reason per 15 minutes. Results logs only new/changed
diagnostics, at most 20 entries plus per-reason counts for the entire new batch
when truncated. Integrity warnings come first, with newest days first within
each priority group. The first 50 value-free entries in that order are atomically
saved locally at `/var/lib/joe-results-producer/equity-close-diagnostics.json`
(0600), as an object with `diagnostics` and `reasonCounts` counting all entries,
including dropped ones. Writes start only after outcomes evaluation, including
failed publication attempts after evaluation; an evaluated empty list clears
old warnings. Unchanged content is not rewritten. Startup removes only matching
`<filename>.<uuid>.tmp` regular files in that directory, ignoring cleanup errors.
A missing diagnostics file is written again after the next evaluation. The
writer never reads the file, so a corrupt one stays until the content changes
or the service restarts; copy it first if an investigation needs it. Write failures
log at most once per 15 minutes and do not stop Results publication.
Private observations still fsync each tick.
The side file contains only closes and clock evidence, no ledger or credentials.
Results strictly rejects malformed records and duplicate keys; missing,
unreadable or invalid input gives null + diagnostics without stopping results
publication. The stream has a 64 MiB reader limit; monitor storage and preserve
the archive when planning any future retention change. Results v2 is unchanged;
old household observation journal events are still ignored on replay. Day realised
net, fees and trade counts sum every included closed FIFO portion across all
active desks, including opening-only desks with zero realised totals. Both legs'
fees are charged to each closed portion. Revision-6 validation still checks
missing traded desks, exact counts and exact net/fee sums on full days.

Under rev 6, every CLOSED partial Vienna day (date before the producer's send
day) emits a nonempty, unique `partialReasons` array. The OPEN day stays partial
("so far") and omits reasons when there is no real cause; it never gets
`capture_gap` merely because it has not closed. Real causes use the same
nonempty list on open and closed days, in this canonical order:

| Code                           | Producer evidence                                                                                                                         |
| ------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `capture_gap`                  | Capture refusals/issues or a real tracking start after Vienna midnight                                                                    |
| `history_gap`                  | Unknown/malformed/missing history bounds, real history gaps, earlier fill gaps lacking position proof, guarded conversion/fill exclusions |
| `broker_trade_count_mismatch`  | Closed-day broker closing-execution count differs from FIFO portion count                                                                 |
| `broker_realised_pnl_mismatch` | Exact broker net differs by more than EUR 0.01                                                                                            |
| `unattributed_activity`        | Current capture cut reports own unattributed fills; `unattributedCount` is included only when known and positive                          |
| `avg_cost_mismatch`            | Reserved by the board; producer never emits it                                                                                            |
| `fx_disabled`                  | Required USD day FX is incomplete while the sampler is disabled                                                                           |
| `fx_missing`                   | Missing/stale portion FX, refused close FX or FX samples, stale/missing samples, sampler failures or missed fixed close                   |
| `broker_evidence_missing`      | Missing broker reports or commissions, including transient missing commissions; refused broker evidence                                   |

Full days carry neither reasons nor a count. Corrections may heal transient
commission and unattributed-activity diagnostics; capture refusals and guarded
history gaps retain their existing durable behavior. Old capture cuts without
unattributed metadata cannot distinguish an unattributed 1 ms gap from another
history gap: emit `history_gap` and omit the unknown count. Capture writes only
value-free day/count metadata for current unattributed activity; it deduplicates
logical fills, excludes KEEP/foreign/pre-tracking/out-of-window activity, and
updates the cut when attribution changes even at the same timestamp.
At ingress, the board and local validator reject a closed partial day without
reasons with 422 `partialReasonsRequired` at `$.days[i].partialReasons`. Local
validation always supplies `receivedAt`: the producer's reserved send time
(`generatedAt`), also used by snapshot validation and the push. Offline calls
without an explicit option use that same payload send time, never silently skip
the rule. Served legacy data uses its persisted board receipt. Strict producer
validation rejects the reserved code; only the open day without a real cause
may omit reasons. The board's open-day note rule shows no generic note when
that day has no reasons, and shows a real FX reason when present.
A reasonless open day built just before Vienna midnight and received just after
it gets one 422 `partialReasonsRequired`; the runner silently recomputes and
resends once without failure logging or counter changes. Only that sole error
on the day open at generation qualifies; other rejections use normal backoff.
New cuts journal reported `historyGaps` separately from value-free 1 ms
`fillGaps`, tagged `unattributed_activity` or `capture_gap`. They revoke coverage and
remain in earlier-gap position-proof maths; their own day carries its own reason
only, while later unproven days retain `history_gap`. A separate real history
gap still adds `history_gap` on the fill day. Legacy cuts without fill-gap
provenance keep their conservative `history_gap` label. The existing
`historyCoverage.gaps` field retains the combined omissions for conservative
older readers on rollback; the new producer uses the separate provenance for
labelling, without removing omissions from coverage or earlier-gap proof.
Fill-gap labels start at the tracking instant; pre-tracking fill gaps remain in
the proof maths without creating earlier day rows. Combining fill gaps is
idempotent across capture initialization, authority hashing and producer replay;
the round-14 authority hash stays unchanged.
Refused FX samples and close FX keep the journal kind `broker_evidence_missing`
for round-12b/13 rollback readers. The new producer maps fields `sample.rate`
and `closeFx.rate` to the Results reason `fx_missing`; other broker issues keep
their existing reason. Round-14 journals that already use `fx_missing` remain
readable by the new producer.
There is no exact rev-6 code for an unexpected conversion failure: `history_gap`
is used because containment creates that scoped gap. No provisional FX reason is emitted.

**P3 — per-desk close basis:** Amy approved the single `CLOSE_BASIS` constant
`execution-fifo-net-current-fx`, versioned by `manifest_revision`, for v1.
Changing that basis requires a manifest revision bump and matching contract
review; `backstop.test.mjs` preserves the approved close-basis baseline. A per-desk
close-basis wire field remains P3, requiring a future JoeDesk contract revision.
Pinned Results at `84c47b647cf06a38a3f61ce7f928a10ed10eeef3` (revision 9)
forbids adding an unversioned basis field to `days[]`.

KEEP fills are excluded at capture and again at FIFO, including pre-existing
captured fills. They contribute nothing to trades, day counts, realised net or
fees. The protected SXR8/TSLA floor cannot be removed.
Results never contains account/order IDs, receipts or broker account equity.
The runner reads only the executor's loopback health endpoint for local status,
halt, brakes and Gateway diagnostics; account fields are discarded before any
write. That status is never reconciliation evidence and no household handoff is
produced. Concrete owned-fill quantity vs complete broker-position evidence can
produce `executor_broker_disagreement` in Results' permitted `reason`.
Foreign/netted residuals and incomplete broker cuts do not prove disagreement;
gateway reachability changes alone never do.

Reserved ports: executor tailnet `8470`, mailbox tailnet `8471`, capture health
loopback `8472`. Capture OFF writes no `resultsFx`, `resultsHistoryCoverage`,
`resultsFxSampler` or `ownershipSnapshot.observedAt` into executor state/ledger.

The optional executor listener on `127.0.0.1:8472` serves only `GET /v1/health`; no intent/admin/halt route is exposed.

The Results runner posts one `results.v2` snapshot to the configurable board
origin at **`POST /joe/inbox/results`**, with `Content-Type: application/json`
and the contracts package's 8 MiB limit. Authentication uses the **same** raw
machine token as the household pusher: systemd `LoadCredential` copies
`config.age.secrets.joe-board-push-token.path` into a private credential
directory. The runtime reads only that copy and sends `Authorization: Bearer …`.
There is no new secret or token value in Nix, Git or logs.

It attempts a fresh, strictly increasing producer sequence every 25 seconds,
reserving it durably before sending. Failed or ambiguous sends burn the
sequence, including across restart. Generated time comes from the system clock;
an explicitly requested future instant is clamped to now. A clock rollback
holds output until time catches up, without stamping ahead. The unit orders
after `time-sync.target`; verify hsb0 NTP is synchronized before enablement.
Board receipt rejects generation more than 5 seconds ahead with `clock_ahead`.
Retries use 1/2/4/8/16/25-second bounded backoff, capped by the original 25-second
cycle deadline so request time does not extend the cadence. Every retry builds
a new snapshot and sequence. It never sends `receivedAt`, `missingDays` or
`X-Joe-Received-At`; ingress stamps receipt time and uses `acceptSnapshot('results')`. HTTP redirects
are refused. A 200 updates the last-good snapshot; 422 retains it and logs only
an allowlisted reason and up to 20 safe `{path, rule}` pairs. 400/401/413/503
and network failures also back off with value-free diagnostics. The board is
stale after 60 seconds without an accepted push; retries do not fake freshness.

JOED-45 vendors JOED-52 rev 9 from `84c47b647cf06a38a3f61ce7f928a10ed10eeef3`,
superseding the JOED-49 rev-8 pin `dcdf850d06a5087b674a533875ebaec6127e9819`.
The complete self-contained `contracts/` directory (manifest revision 9,
including `vienna-date.mjs`) is vendored byte-for-byte. `contracts.lock.json`
pins its source revision, each file's byte count and SHA-256, and set digest
`000045fb7843a16be95f6a7e42d46d4b4ecb34b0efd39fc987bee444817fc9d5`.
Rev 9 adds household `positions.rows[].reasons.desk` and `desk_unmapped`.
A `stage0` row may have a null desk only with a desk reason (`deskRequired`
otherwise); a desk reason with a non-null desk or on any KEEP row is rejected
as `contradictoryDesk`. KEEP remains `scope: keep`, with a null desk and no desk
reason. Rev-8 payloads remain valid, including nullable household cash/position
quantity with per-field reasons and `not_exact_yet` / `source_unavailable`.
The `results.v2` schema and executor safety mapping remain unchanged: this
producer emits Results snapshots, not household positions rows.
A round-12b producer against the rev-6 board gets 422s on closed reasonless
days; the contract pin mismatch already blocks activation.
`verify-contracts.mjs` checks the complete file set and reproduces JoeDesk's
`scripts/check-release.mjs` set hash: SHA-256 of the UTF-8 compact JSON array
of sorted `{path,size,sha256}` entries with `contracts/`-prefixed paths.
Build/CI checks reject changed, missing, extra or symlinked contract files,
including a changed closure with a rewritten per-file lock.
CI also runs `scripts/test-joe-results-contracts-pin.py`: it fetches the exact
lock revision via the existing private Nix GitHub transport and recreates the
closure in a temporary directory, checking bytes and both digest layers. Fetch
failure is fatal in GitHub Actions; unavailable local/offline sources explicitly
print SKIP. `--source <checkout>` proves a clean local checkout at the exact pin.
The deterministic CPU test covers 4,320 synthetic fills across three desks over
60 Vienna days in each DST season, including KEEP, with a 2,500 ms CPU bound
per operation: ingest of 1,920 cuts with per-cut position proofs and a persistent
earlier gap plus snapshot build/validation, and
separately restart replay plus prefix verification and snapshot build/validation.
Both the test and runtime transport check the 8 MiB
served-size limit including the board's `receivedAt` overhead; no broker or
account data is used.

Coverage uses the executor history's explicit `fromInclusive`/`toExclusive`
bounds minus gaps, persisted with capture cuts even when fills do not change.
The executor persists only status, target bounds and gap bounds, excluding
receipt lists. Own-account non-KEEP fills awaiting attribution at or after the
cutover add a 1 ms gap at their execution time inside the history target.
Attribution removes that gap on the next cut. Coverage-only cuts are written
when the gap set changes or another closed Vienna day is proved, rather than
for each movement of intraday bounds; fill and authority changes stay immediate.
The producer unions proven intervals across restart and subtracts newly
declared gaps from earlier proof too, using the vendored Vienna
date helper for 23/25-hour DST days. Missing/unknown bounds, any uncovered part
of a closed day, a mid-day window start, and the current day emit
`"coverage":"partial"`; a stale capture never extends proof to generation time.
For the open day, the reason check ends at the largest validated authoritative
history target's `toExclusive` or the send time, whichever is earlier.
The trailing unproven stretch is "so far",
without a `history_gap` label. Explicit gaps and holes between Vienna midnight
and that instant still produce `history_gap`; closed-day checks
continue to require proof through the next midnight.
Full days omit `coverage`, using the README's documented default of `"full"`.
An earlier gap also makes a day partial unless every captured Stage-0
fill on that day has a post-gap baseline for its instrument before that fill
(openings included): either a broker-flat
snapshot with every desk flat, or exact captured quantities reconciled to the
broker at the start of the proven interval containing the fill, or the last
proven interval for fills at or after its end under the open-day "so far" rule.
A later snapshot inside that interval can establish the start quantity by subtracting the same
captured intervening fills from both books. The executor records the complete
broker `positionEnd` time as `positionsObservedAt`, persists it with
`ownershipSnapshot.observedAt`, positions and ownership completeness, and
capture journals only hashed instruments, decimal quantities, the hashed foreign
instrument set and that time. Every non-KEEP broker-position instrument and
known instrument is listed; an absent instrument is proven broker-flat only
in a complete receipt that does not mark it foreign, with every desk also flat.
Legacy receipts lacking the foreign set prove only explicitly listed positions.
Missing, future, mismatched, equal-time ambiguous or pre-gap proof fails closed;
an activity timestamp never refreshes an old position snapshot. Opposing desk
positions do not count as flat. A gap after the day does not change its coverage;
the current Vienna day remains partial. Proof and corrections replay from the
same journals after either service restarts.

The I1/I2 coverage rules above remain in force. Their residual risk is a missed
open+close pair inside an earlier gap: quantities may net to zero while FIFO
prices shift. The automated broker backstop now compares each closed Vienna day
and desk before every push, using existing executor `executions` and
`commissions` only. `execution.execId` joins `commissionReport.execId` privately;
`time`, `shares`, `side`, contract currency and attributed desk establish the day
and closing execution count. Only hashed fill/instrument keys and an allowlisted
`brokerRealised: {amount,currency}` or `{unset:true,currency}` projection of `commissionReport.realizedPNL`
and `currency` enter the capture. Broker realised PnL is net (fees are not
subtracted again); the already captured close FX converts it to EUR exactly.
Broker net sums retain the exact PnL × rate products at 10⁻¹⁶ EUR with no
rounding, then compare against realised net scaled to the same precision.
IB unset realised PnL (null or Double.MAX_VALUE) is accepted only on quantity-book
openings with a commission report; closes require an exact amount.
No new IB request is added. At the SDK boundary, `Number.MAX_VALUE` (and its
String form), `2147483647`, null and missing values map to unset before conversion.
Unset PnL on closes still keeps D partial; unset opening PnL follows the quantity
book rules above. Numbers are accepted only when `String(n)` is a finite plain
decimal with at most 15 significant digits and fits the eight-decimal contract;
`-0` normalises to `0`. Exponents, NaN, infinities and excess precision are refused.
Decimal strings retain the existing exact policy. Converted fields carry additive
`src: "sdk_number_roundtrip"` provenance (fill fields use a `provenance` list);
older replays ignore it. A later string-source adapter can replace this boundary.
Every refused field produces a value-free `captureIssues` journal record with
`day`, hashed identity/desk, field name and kind: `capture_gap` for fill fields,
`broker_evidence_missing` for broker evidence. Its day stays partial on replay;
no refused numeric value or raw identifier is stored. Unset required fill fields
also record a gap, without counting as a conversion refusal. A refused fill
adds a 1 ms history gap at its timestamp, so later fills cannot silently pair
against an incomplete FIFO book even when broker PnL is exactly zero.
A capture issue keeps its day partial even after a clean correction arrives,
by design. The loopback health `resultsCapture.refusals` and producer
`captureRefusals` count distinct refused field records, deduplicated across
polls and restart. Missing reports and incompatible currencies also keep D partial.

A per-desk absolute net difference **above EUR 0.01**, or any count mismatch,
downgrades D to `partial` on the next push. Broker count is closing executions,
independent of FIFO price lots: one execution closing multiple FIFO portions
therefore conservatively remains partial even if amounts match. Missing broker
evidence also downgrades D. Unknown capture bounds remain partial regardless of
broker agreement; executor health and household fragments cannot restore full.
A `broker-mismatch` journal record contains only `{day, deskHash, kind}` (no
amounts or raw identifiers), deduplicated across heartbeats and replay. Late
commission/correction updates trigger a new capture cut; corrected evidence is
recompared without erasing old mismatch records. Capture/producer restarts retain
the same result. Private broker rehearsal on hsb0 remains an enablement gate.
The producer and fixture ingress call the vendored validator directly: partial
days skip day/trade reconciliation while schema and trade checks still apply;
full days reconcile every trading desk with exact counts and decimal sums.
KEEP contributes nothing to either array, including partial-day totals.
The revision-4 closed reason enum no longer permits `results_not_wired`.
Since JOED-39 the module is enabled in hsb0's configuration while the v2 release
set is active; the gates and switch procedure are in the JOED-39 section above.
The systemd sandbox uses executor uid 1000 with group `users` and read-only input mounts,
one writable state directory, empty capabilities, no added groups/Docker socket, and
IP egress limited to loopback and the pinned ingress address. The private hosts
file resolves the TLS hostname without DNS egress. Endpoint and health paths
are fixed by configuration/code; systemd's IP filter operates at address scope.
The module independently pins `JOE_RESULTS_INGRESS_ORIGIN` (scheme, host, port);
settings/state cannot redirect transport, and redirects are refused. Settings
must be an immutable Nix-store file; state/input paths are fixed. The credential
reader accepts only systemd's fixed service directory and fixed token basename,
refusing traversal and directory/file symlinks.

Paper proof, for the operator **after** separate enablement approval:

1. On the workstation/CI, run `bash tests/T100-joe-results-producer.sh` and
   `bash tests/T93-paper-desk-executor.sh`. Confirm the vendored bytes against
   `contracts.lock.json`. Keep synthetic compaction, torn-write and gateway-flap
   simulations in this lab; hsb0 remains a production paper host.
2. Before the approved hsb0 switch, retain its previous generation and compatible
   board/pusher/executor pins plus private backups of both Results journals (if
   present). Record the rollback path on JOED-20/OPS. The board endpoint, KEEP
   policy and IP/TLS pin are in hsb0's configuration (JOED-39).
   Verify the revision-4 contract pin, exact decimal source evidence and broker
   report backstop with JoeDesk/Amy first. Follow the normal remote NixOS build
   and human-controlled switch procedure; no local NixOS build on macOS.
   csb0's exact-path token-only router for `POST /joe/inbox/results` (JoeDesk README:425–429; OPS-354, PR #1007) is live since 2026-10-21.
3. On hsb0, inspect `systemctl status joe-results-producer` and the unit sandbox.
   Read `http://127.0.0.1:8472/v1/health` privately and verify paper Gateway
   configuration, halt and brakes. Do not copy its raw body/account into tickets,
   Git, public logs or fixtures. Verify non-GET/other paths return 404 and the
   optional listener is bound only to loopback. The producer never submits an
   intent to perform this check.
4. Observe an **already authorized paper** desk open/partial close/full close
   through the normal desk workflow. Compare private broker fill/commission/FX
   evidence to every Results portion and Vienna close; check the constant close
   basis and value-free broker mismatch journal records. Verify KEEP holdings
   are untouched. Observe two accepted Results generations within 30 seconds, strictly increasing sequence and
   server-stamped receipt; board freshness must remain below 60 seconds. Do not
   create trades or force a gateway outage solely for this proof.
5. Restart only the producer through the approved procedure and confirm its
   sequence advances and accumulated history is unchanged. Verify production
   evidence contains no fabricated pre-tracking days. Use the offline fixtures
   for a true disagreement and a clean gateway flap; do not tamper with the
   production ledger. Record value-free counts/digests and Amy's explicit sign-off
   on JOED-20. If proof fails, disable the producer through the reviewed config,
   retain both journals and the prior pins, and keep Results explicitly unwired.

Open ingress gates: exact route/auth and credential handoff; response receipt
contract; exact broker source evidence; immutable deployment pins and Amy's
paper reconciliation approval. Household fragments are excluded from v1; the
per-desk close-basis field is P3. Amy's 2026-10-17 JOED-20 approval permits only
the isolated USD/EUR sampler described below; it does not widen any other IB
scope. Local fixture ingress is a test adapter, not an installed service.

### Close-FX sampler (JOED-20, local candidate)

When Results capture is enabled, the paper executor runs a separate background
FX reader using
client 709 and request IDs in 920000000..929999999. Reserve client 709 separately
from order/recon, quote and book clients. It requests only EUR/USD CASH on
IDEALPRO (`reqMktData`, snapshot=true, regulatorySnapshot=false), then inverts
the bid/ask midpoint to a USD→EUR observation at eight decimal places. This rate
is a float-derived observation, unlike the exact decimal financial inputs.
Sampler client-ID conflicts or invalid client-ID JSON disable the sampler with
a value-free reason. It uses
`cancelMktData` on success, error or timeout and disconnects its dedicated
client; it requests no account, order, execution or historical data.
The snapshot/cancellation mechanics follow the [IB API documentation](https://interactivebrokers.github.io/tws-api/md_request.html).

The one-second scheduler interprets America/New_York wall time: 09:30–16:00
RTH in 15-minute buckets, plus the fixed 16:05 close minute. Each RTH attempt
also requires a rolling 15-minute gap. A durable reservation precedes the IB
request, including across restart; this implementation chooses **zero retries**
(within the approved maximum of one). No catch-up request runs outside its
slot. RTH holidays and 13:00 early closes use the reviewed
[NYSE 2026–2028 calendar](https://ir.theice.com/press/news-details/2025/NYSE-Group-Announces-2026-2027-and-2028-Holiday-and-Early-Closings-Calendar/);
unknown years make no requests until that calendar is reviewed. For an
exceptional unscheduled market closure, OPS disables the sampler. The 16:05
sample remains fixed even on a scheduled early-close trading day. During
26–30 October 2026, 16:05 New York is **21:05 Vienna** (20:05 UTC), not 22:05.

`/var/lib/paper-desk-executor/results-fx.json` stores up to 14 sampled days,
each with bounded bucket reservations, attempt timestamp/reason and at most
27 `{rate, sampleAt, kind}` observations; the file cap is 256 KiB. It is a
separate executor state sidecar, never part of `ledger.json`. Capture copies
only changed dates’ samples and enabled/reason metadata into its durable cuts;
attempts and pending reservations remain private to the sidecar. Capture and
producer stream replay without retaining journal entries, and normal producer
polls verify the appended suffix plus a bounded tail anchor. The full source
prefix is checked again on restart. The producer retains frozen
historical closes after sidecar/ledger pruning. Preserve the two Results
journals when rolling back. A missing close is never backfilled the next day.
A day with USD activity is partial/yellow when disabled, sampling fails, or its
latest
RTH observation is more than 30 minutes old during RTH. A failed/missed close
keeps that USD day partial. Missing all usable FX excludes USD portions and
marks the day partial; EUR-only days are unaffected. Pending requests do not
publish a transient partial state.
Known limitation: a directory-sync error after sidecar rename can report
`state_unavailable` despite visible bytes; that bucket is not retried in the
same process. This affects only the FX sidecar, never the trading ledger,
capture-outage state or admission cap (unchanged in JOED-43).

Runtime kill switch, no rebuild or restart: OPS creates the regular file
`/var/lib/paper-desk-executor/FX-SAMPLER-OFF`, owned by 1000:1000, for example
`sudo install -m 0600 -o 1000 -g 1000 /dev/null /var/lib/paper-desk-executor/FX-SAMPLER-OFF`.
Contents are irrelevant. The next idle scheduler tick observes it; an already
in-flight snapshot finishes or times out within ten seconds. No later request
runs while it is present. An unreadable/invalid switch also disables requests.
OPS can remove its own switch with `trash` to resume in the next eligible
unreserved bucket. Disabling only affects Results completeness: it never
changes order admission, ownership, brakes, recon, HALT or `/v1/health`.

Live verification belongs to OPS after a separately reviewed deployment. Keep
all broker/account payloads private. Inspect the sidecar with a local script
that prints **only** day keys, sample counts, `sampleAt`, `kind`, attempt reasons
and file byte count; never print rates or the whole JSON. Check one request
per bucket and a single close, using timestamps rather than values. Confirm
that the OFF file suppresses the next eligible bucket and capture records
`enabled:false`; confirm producer day coverage is partial. Compare the
loopback health projection's ledgerBytes/ledgerPercent, status, brakes and
HALT before/after sampling, without printing its account field. Confirm the
sampler's client disconnects and has no remaining market-data lines in the
Gateway. Verify fills/recon through Amy's normal private paper workflow;
record only counts, digests and pass/fail on JOED-20.

Rollback starts by creating the OFF file and retaining it. Preserve the
sidecar and both journals (do not reset bucket reservations or producer
sequence). OPS then uses the normal reviewed rollback to the prior executor
source pin; round-8 baseline is `d1dbec84`. Keep Results disabled unless its
existing ingress and paper-reconciliation gates pass. This candidate neither
deploys nor changes producer enablement or board pins.
