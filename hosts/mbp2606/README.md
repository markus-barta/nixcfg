# mbp2606

> OPS-846: the agenix files and their rules (`secrets.nix`, `secrets-pq.nix`) live in the private repo `markus-barta/nixcfg-secrets`, at its root. Run `agenix` commands from that checkout (`just edit-secret NAME.age` does), commit and push there, then `just secrets-pin` in nixcfg.

Private Apple Silicon M5 Max MacBook Pro. Renamed from `mbp0` on 2026-08-07
(NIX-216) when it was handed to Mailina; the name follows the YYMM
commission-month scheme and is immutable thereafter.

Provisioned 2026-06-15 from the retired work host's config and key material
(June 2026 employer exit), so agenix access continues intentionally. It is not
a former-work work host.

## Users

Three Home Manager users share this machine. HM standalone gives each account
its own `$HOME`, profile and generations, so accounts cannot clobber each other.

| user      | role                      | config               | flake output                                           |
| --------- | ------------------------- | -------------------- | ------------------------------------------------------ |
| `mailina` | primary (Mailina Barta)   | `./home-mailina.nix` | `homeConfigurations."mailina@mbp2606"`                 |
| `mba`     | backup/admin (Markus)     | `./home.nix`         | `homeConfigurations."mba@mbp2606"` (alias `"mbp2606"`) |
| `ci`      | CI runners (console user) | `./home-ci.nix`      | `homeConfigurations."ci@mbp2606"`                      |

`home-mailina.nix` deliberately omits `modules/shared/markus-defaults.nix` and
`ssh-fleet.nix` — Markus's identity, agent-secret roots and fleet SSH matrix
are not hers.

### One shared resource: Homebrew

`/opt/homebrew` and `/Applications` are machine-wide, not per-user, and the
prefix is owned by `mba`. `just bundle` is additive and safe from either
account. **`just bundle-cleanup` is not** — it uninstalls every cask absent
from the _invoking_ user's Brewfile, so running it from either account removes
the other user's apps. Do not run it on this host (NIX-216).

Homebrew is single-user by design: `mailina` cannot complete cask installs
(the prefix and existing Caskroom entries are `mba`-owned, mode 755). Cask
work runs from the `mba` account.

## Profile

- Architecture: `aarch64-darwin`
- Theme: `lightGray` — per-HOST, so both users see the same machine colour
  (palette entry in `modules/uzumaki/theme/theme-palettes.nix`)
- Agent secrets root: `nixcfg-secrets/agents/host/mbp2606` (private repo, OPS-846)

`agent-secrets` selects host secrets with `agents/host/${hostname}/`, so this
directory MUST track the hostname. It was missed during the 2026-08-07 rename
and sat at `mbp0` for a day — nothing matched, and the next `home-manager
switch` dropped `GH_TOKEN.env`, `ONSHAPE.env` and `m5-personal-userkey.env` as
orphans, which is what broke `gh auth` on the host. Renaming the directory and
its keys in `secrets.nix` restores them; recipients are unchanged, so
no re-encryption is involved. The `m5-*` filename and the `root@mbp0` /
`mba@mbp0` key comments are retained by intent — a key comment is not key
material, and rewriting it would force a pointless rekey.

## System Xcode selection (OPS-563)

The system selection was CommandLineTools, which has no `simctl`; Xcode test
diagnostics then failed with exit 72. A small root guard pins the system
selection to the root-owned `/Library/Developer/Xcode-27.1.app` (27.1, build
27A9275), checking ownership, permissions, Apple signature, version, license
and first-launch status before each switch. CI jobs with their own
`DEVELOPER_DIR` keep using that override.

`ci` is in group `admin`, as are `mailina` and `mba`. `/Applications` is
root:admin and group-writable, so ci can replace a bundle there. That is why
the pin lives under `/Library/Developer`. A root-owned bundle there is not
writable by ci unless ci can use sudo; that is the open isolation item on
OPS-563. The guard checks every parent up to `/` as well as the bundle.

This is a root LaunchDaemon, installed once by hand, outside Home Manager.
The switch affects **all users without `DEVELOPER_DIR`**: every `/usr/bin`
developer shim (`git`, `clang`, `make`, `swift`, `lldb`, `python3`, `pip3`)
follows the selection. Command Line Tools stays installed. If versions differ,
mba's jobs get a different compiler, SDK and `/usr/bin/python3` interpreter;
expect compiler-cache misses and possibly changed warnings or Python packages.

Use the checkout `/Users/mba/Code/nixcfg` on this Mac, never the
group-writable `/Users/Shared/nixcfg`. FLEET-OPS must first record the merged
commit and its script and plist SHA-256 values on OPS-563. Use these recorded
values below: `<SCRIPT_SHA256_FROM_OPS-563_MERGED_COMMIT>` and
`<PLIST_SHA256_FROM_OPS-563_MERGED_COMMIT>`. They are placeholders to look up
on the ticket, not values to compute from this checkout and trust.
Check the checkout before using any source files:

```sh
/usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/git -C /Users/mba/Code/nixcfg rev-parse HEAD
```

Require the exact merged commit recorded on OPS-563; stop on a mismatch.

Run **one command at a time**, inspecting its result before continuing. Before step 6, stop on
any failure except the required absent-destination result in step 3 or the
unloaded-service bootout error explained below. Never merge into an existing
destination bundle or staging tree. For a first installation, from step 6
onward use **Abort** below on any failure; updates use the update failure
instructions below. Do not leave the daemon armed after a failure.

0. Before anything, record this baseline as each of `mailina`, `mba` and `ci`
   where possible. Every command uses a clean environment and the system PATH:

   ```sh
   /usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/xcode-select -p
   ```

   Require `/Library/Developer/CommandLineTools`. If any user's reading differs,
   stop before step 1 and have FLEET-OPS review it.

   ```sh
   /usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/clang --version
   ```

   ```sh
   /usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/xcrun --show-sdk-path
   ```

   ```sh
   /usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/git --version
   ```

   ```sh
   /usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/python3 --version
   ```

   After **Abort**, if the bundle is already in place and verified, restart at
   step 4 once FLEET-OPS has reviewed the failure; do not repeat the copy.

1. FLEET-OPS confirms no ci worker and no lease, and LEAD has paused leases.
   Keep ci and mba paused through the PASS line in step 7. Confirm the
   designated requirement and identifier on this Mac:

   ```sh
   /usr/bin/sudo /usr/bin/codesign -d -r- /Users/ci/Applications/Xcode-27.1.app
   ```

   The expected designated requirement is
   `identifier "com.apple.dt.Xcode" and anchor apple`. This remains unverified
   against real Xcode 27.1. `anchor apple generic` fails the pinned check;
   if that or any other requirement appears, stop for review. Verify
   the source before copying; if verification fails, stop (re-expand the
   original Xcode archive rather than cleaning the bundle by hand):

   ```sh
   /usr/bin/sudo /usr/bin/codesign --verify --deep --strict -R='anchor apple and identifier "com.apple.dt.Xcode"' /Users/ci/Applications/Xcode-27.1.app
   ```

2. Check free space before copying a second Xcode bundle:

   ```sh
   /usr/bin/sudo /usr/bin/du -sh /Users/ci/Applications/Xcode-27.1.app
   ```

   ```sh
   /bin/df -h /private/var /Library/Developer
   ```

   Require comfortably more free space than the source size on the staging
   and destination volumes, with room left for normal work. Stop if space is
   insufficient. Stage the copy inside a new root-only directory. `mkdir`
   must fail if it already exists; stop rather than reuse it:

   ```sh
   /usr/bin/sudo /bin/mkdir -m 700 /var/root/xcode-guard-install
   ```

   ```sh
   /usr/bin/sudo /usr/bin/ditto --noacl --noqtn /Users/ci/Applications/Xcode-27.1.app /var/root/xcode-guard-install/Xcode-27.1.app
   ```

3. Normalize ownership and permissions while the copy is inaccessible to other
   users, remove ACLs, and verify this staged copy before moving it into place:

   ```sh
   /usr/bin/sudo /usr/sbin/chown -R root:wheel /var/root/xcode-guard-install/Xcode-27.1.app
   ```

   ```sh
   /usr/bin/sudo /bin/chmod -R go-w /var/root/xcode-guard-install/Xcode-27.1.app
   ```

   ```sh
   /usr/bin/sudo /bin/chmod -RN /var/root/xcode-guard-install/Xcode-27.1.app
   ```

   ```sh
   /usr/bin/sudo /usr/bin/codesign --verify --deep --strict -R='anchor apple and identifier "com.apple.dt.Xcode"' /var/root/xcode-guard-install/Xcode-27.1.app
   ```

   ```sh
   /usr/bin/sudo /usr/bin/find /var/root/xcode-guard-install/Xcode-27.1.app -xdev \( ! -user root -o \( ! -type l \( -perm -g+w -o -perm -o+w -o -perm -4000 -o -perm -2000 -o -acl \) \) \) -print -quit
   ```

   The signature command must succeed; the scan must succeed and print nothing.
   On failure, leave the staged copy inaccessible and stop for review. Inspect
   the destination's parents; all must be real root-owned directories without
   group/other write access and no allow ACL entries (a deny entry may remain):

   ```sh
   /bin/ls -lde /Library/Developer /Library /
   ```

   Immediately before moving, this command **must report No such file or
   directory**. Any existing file, directory or symlink means stop:

   ```sh
   /bin/ls -ld /Library/Developer/Xcode-27.1.app
   ```

   ```sh
   /usr/bin/sudo /bin/mv /var/root/xcode-guard-install/Xcode-27.1.app /Library/Developer/Xcode-27.1.app
   ```

   ```sh
   /usr/bin/sudo /bin/rmdir /var/root/xcode-guard-install
   ```

4. Create the script directory and inspect both parent directories:

   ```sh
   /usr/bin/sudo /usr/bin/install -d -o root -g wheel -m 755 /usr/local/sbin
   ```

   ```sh
   /bin/ls -lde /usr/local /usr/local/sbin
   ```

   Both must be real root-owned directories without group/other write access
   and no allow ACL entries.
   Stop otherwise. Install the guard from the named checkout:

   ```sh
   /usr/bin/sudo /usr/bin/install -o root -g wheel -m 755 /Users/mba/Code/nixcfg/hosts/mbp2606/xcode-guard.sh /usr/local/sbin/xcode-guard.new
   ```

   Immediately check the installed SHA-256 against
   `<SCRIPT_SHA256_FROM_OPS-563_MERGED_COMMIT>` recorded by FLEET-OPS:

   ```sh
   /usr/bin/printf '%s  %s\n' '<SCRIPT_SHA256_FROM_OPS-563_MERGED_COMMIT>' /usr/local/sbin/xcode-guard.new | /usr/bin/shasum -a 256 -c
   ```

   Require `OK`. On a mismatch, leave the rejected file at
   `/usr/local/sbin/xcode-guard.new` for review, never execute it, and stop.
   After a match, move it into place:

   ```sh
   /usr/bin/sudo /bin/mv /usr/local/sbin/xcode-guard.new /usr/local/sbin/xcode-guard
   ```

   Then create its readable log only if absent; retries preserve the existing log:

   ```sh
   /usr/bin/sudo /bin/sh -c 'if [ ! -e /var/log/cm.barta.xcode-guard.log ] && [ ! -L /var/log/cm.barta.xcode-guard.log ]; then /usr/bin/install -o root -g wheel -m 644 /dev/null /var/log/cm.barta.xcode-guard.log; fi'
   ```

5. Run the dry run; nothing has switched yet. Note its elapsed time for the
   bootstrap wait limit in step 7:

   ```sh
   /usr/bin/sudo /usr/local/sbin/xcode-guard --check
   ```

   Require the final `PASS enforce would preserve…` line. Stop on any FAIL.
   Repeat without sudo to verify that an ordinary user can read the bundle:

   ```sh
   /usr/local/sbin/xcode-guard --check
   ```

   Require the same PASS results. Stop on any FAIL.
   Check 6 runs `xcodebuild -license check` and `-checkFirstLaunchStatus` with
   the pinned developer directory in a clean environment; both flags remain
   unverified on real Xcode. The guard never accepts a license or installs
   first-launch components for you. Verify once that root ignores overrides:

   ```sh
   /usr/bin/sudo XG_APP=/tmp/x /usr/local/sbin/xcode-guard --check
   ```

   It must still report `/Library/Developer/Xcode-27.1.app`, with the same PASS
   results. Stop on any FAIL. If step 5 fails, keep the installed bundle in
   place, do not run `--enforce` or install/bootstrap the plist, and have
   FLEET-OPS review the failed check. Replace or remove the bundle only in a
   separately reviewed repair; do not fall back to the ci-owned source.

6. Disable the label before installing any plist:

   ```sh
   /usr/bin/sudo /bin/launchctl disable system/cm.barta.mbp2606.xcode-guard
   ```

   FLEET-OPS confirms no ci worker and no lease, and LEAD has paused leases.
   Keep ci and mba paused until step 7's PASS line. Mailina's developer shims
   switch too: schedule this for a time she is not using the Mac, and keep
   her work paused through verification. A compile running across the switch
   would see two toolchains. Installing the plist may show Mailina a
   background-item notice she can switch off. Stage the plist outside launchd
   first. This creates the staging directory if step 3 removed it and also
   preserves an existing directory for inspection:

   ```sh
   /usr/bin/sudo /bin/sh -c 'if [ ! -e /var/root/xcode-guard-install ] && [ ! -L /var/root/xcode-guard-install ]; then /usr/bin/install -d -o root -g wheel -m 700 /var/root/xcode-guard-install; fi'
   ```

   Inspect it before installing; require a real root:wheel directory, mode 700,
   with no contents; only an empty directory may be reused. Stop otherwise:

   ```sh
   /usr/bin/sudo /bin/ls -lade /var/root/xcode-guard-install
   ```

   ```sh
   /usr/bin/sudo /bin/ls -la /var/root/xcode-guard-install/
   ```

   ```sh
   /usr/bin/sudo /usr/bin/install -o root -g wheel -m 644 /Users/mba/Code/nixcfg/hosts/mbp2606/cm.barta.mbp2606.xcode-guard.plist /var/root/xcode-guard-install/cm.barta.mbp2606.xcode-guard.plist
   ```

   Immediately check against `<PLIST_SHA256_FROM_OPS-563_MERGED_COMMIT>`
   recorded by FLEET-OPS:

   ```sh
   /usr/bin/printf '%s  %s\n' '<PLIST_SHA256_FROM_OPS-563_MERGED_COMMIT>' /var/root/xcode-guard-install/cm.barta.mbp2606.xcode-guard.plist | /usr/bin/sudo /usr/bin/shasum -a 256 -c
   ```

   Require `OK`. On a mismatch, leave the rejected plist at that staging path
   for review and follow **Abort** for a first install. During an update, use
   the update failure instructions below. After a match, move it into place:

   ```sh
   /usr/bin/sudo /bin/mv /var/root/xcode-guard-install/cm.barta.mbp2606.xcode-guard.plist /Library/LaunchDaemons/cm.barta.mbp2606.xcode-guard.plist
   ```

   ```sh
   /usr/bin/sudo /bin/rmdir /var/root/xcode-guard-install
   ```

   After a match, enable directly before bootstrap. Keep the host running
   and all three users' work paused. **Bootstrap switches the system
   selection**, because RunAtLoad starts the guard immediately:

   ```sh
   /usr/bin/sudo /bin/launchctl enable system/cm.barta.mbp2606.xcode-guard
   ```

   ```sh
   /usr/bin/sudo /bin/launchctl bootstrap system /Library/LaunchDaemons/cm.barta.mbp2606.xcode-guard.plist
   ```

7. The run takes minutes, including the deep signature scan. Bootstrap
   returns before the guard finishes. Keep all three users' work paused.
   Set the wait limit to **three times the longest step-5 dry run, at least
   15 minutes after bootstrap**, for completion and the PASS line below.
   Repeat this command within that limit until it shows
   `state = not running` and `last exit code = 0`. On a nonzero exit, any
   other failure, or no PASS within that limit, follow **Abort** for a first
   installation or the update failure instructions for an update:

   ```sh
   /usr/bin/sudo /bin/launchctl print system/cm.barta.mbp2606.xcode-guard
   ```

   Log timestamps are UTC (`Z`). Require this fresh log line from this run:
   `PASS selected pinned Xcode and verified system simctl, git and clang`.
   For an already-selected
   installation, require a fresh `valid pinned Xcode is already selected`
   line instead; it also verifies all three shims. Do not resume work before
   that success line. Missing it at the measured wait limit means **Abort**
   for a first installation or the update failure instructions for an update:

   ```sh
   /usr/bin/tail -n 20 /var/log/cm.barta.xcode-guard.log
   ```

   Check that the first prior selection matches the baseline:

   ```sh
   /bin/cat /var/db/cm.barta.xcode-guard/prior-selection
   ```

   As `ci`, with no `DEVELOPER_DIR` and the system PATH:

   ```sh
   /usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/xcrun --find simctl
   ```

   Require `/Library/Developer/Xcode-27.1.app/Contents/Developer/usr/bin/simctl`.
   Repeat every baseline command as all three users where possible, then run
   one representative mba compile job before resuming normal work.

**Abort (first installation):** For any failure from step 6 onward, or no success
line within step 7's measured wait limit after bootstrap, keep work paused and run
these commands one at a time. Disable first, then unload; an already-unloaded
service's `bootout` error is expected. Confirm the service is gone before the
selection comparison:

```sh
/usr/bin/sudo /bin/launchctl disable system/cm.barta.mbp2606.xcode-guard
```

```sh
/usr/bin/sudo /bin/launchctl bootout system/cm.barta.mbp2606.xcode-guard
```

```sh
/usr/bin/sudo /bin/launchctl print system/cm.barta.mbp2606.xcode-guard
```

Require `Could not find service`; if it still exists, stop for FLEET-OPS review
with work paused before attempting rollback.

```sh
/usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/xcode-select -p
```

Compare with the baseline recorded in step 0. Only if it differs, run:

```sh
/usr/bin/sudo /usr/local/sbin/xcode-guard --rollback
```

Then repeat the selection comparison. In this installation flow, "prior
selection is missing" means the guard never switched. If the selection still
differs, use the manual baseline fallback in Rollback below and have FLEET-OPS
review the failure before resuming work. Do not enable or bootstrap again
until the failure has been reviewed.

App Management may block bundle `chown`, `chmod` or `mv` over ssh; this fails
closed. Stop on such a failure, leaving the protected copy for review.

The guard refuses a broken, missing or unreadable current selection; it does
not repair one automatically, because it needs a valid restore target. It
also refuses setuid, setgid or ACL entries in the bundle. If already selected
and bundle or shim validation fails, it logs ALERT and leaves the selection for
operator repair. An unsafe state directory fails earlier with FAIL only.
Post-switch selection, simctl, git or clang failure restores the selection read
immediately before switching; failed restoration logs ALERT.

During launchd runs, ALERT lines only reach
`/var/log/cm.barta.xcode-guard.log` (mode 644). FLEET-OPS reads that log and
the job's last exit status read-only; there is no other watcher. Manual
enforce/rollback failures also print to stderr outside launchd, including
pipes and non-terminal sessions. The `XPC_SERVICE_NAME` launchd detection is
unverified on mbp2606. A busy rollback prints `busy` to stderr and fails, so
retry after the guard finishes.
Only enforce under launchd quietly exits 0 on lock contention.

`/usr/local/sbin/xcode-guard --check` can run without root and makes no changes.
Checks 1, 2, 3 and 5 run before bundle code. If any fails, checks 4 and 6
report "not run". Dry runs preserve tool stderr for diagnosis. Enforcement
requires explicit `--enforce` (also passed by the plist); a bare invocation
prints usage and exits 1.
The first prior selection stays in
`/var/db/cm.barta.xcode-guard/prior-selection` and is never overwritten.

To remove the pin on purpose, use these separate rollback commands in order:

```sh
/usr/bin/sudo /bin/launchctl disable system/cm.barta.mbp2606.xcode-guard
```

```sh
/usr/bin/sudo /bin/launchctl bootout system/cm.barta.mbp2606.xcode-guard
```

```sh
/usr/bin/sudo /bin/launchctl print system/cm.barta.mbp2606.xcode-guard
```

Require `Could not find service` before continuing.

```sh
/usr/bin/sudo /usr/local/sbin/xcode-guard --rollback
```

If the service is already unloaded, `bootout` errors; continue with the
selection comparison and `--rollback` only if it differs from step 0. If the
guard cannot restore the baseline, the manual fallback must use the recorded
path from step 0's `/usr/bin/env -i PATH=/usr/bin:/bin`
`xcode-select -p` reading, which must be `/Library/Developer/CommandLineTools`:

```sh
/usr/bin/sudo /usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/xcode-select --switch /Library/Developer/CommandLineTools
```

Verify the selection equals that baseline. Rollback leaves the plist,
installed script, state directory and prior record, log, and pinned Xcode
bundle in place. The successful bundle move removes its empty staging
directory; a plist rejected before its move remains staged for review.
These files are not deleted automatically.

Bootout alone allows the daemon to reload at the next boot; disable keeps it
off. Rollback alone does not unload or disable it. Rollback refuses an unsafe
or missing prior record or a recorded developer directory that no longer
exists.

For a script update, pause all three users' work, then run the disable and
bootout commands above before replacing anything, then confirm with
`launchctl print` that the service is gone. For any failure before re-bootstrap,
run only disable and bootout, confirm the service is gone, and leave the system
selection unchanged for FLEET-OPS review. Do not use first-install **Abort** or
`--rollback` during an update; `--rollback` removes the pin on purpose.
Repeat step 4's script installation to `.new`,
compare that file's SHA-256 against the new merged-commit value FLEET-OPS
records on OPS-563, then move it into place only after a match. On a mismatch,
keep the daemon disabled and unloaded and leave `.new` off the live path.
Do not truncate the existing log. Repeat step 5, requiring the final
`PASS enforce would keep…` line for an already-selected installation, then
repeat steps 6 and 7 to enable, bootstrap and verify. Every plist reinstall
requires its hash comparison before enable/bootstrap.
If verification after re-bootstrap fails, disable and bootout, confirm the
service is gone, and have FLEET-OPS review the selection before any repair.
A new Xcode needs new constants and a reviewed change. The daemon
runs at load and daily at 05:30 local time, catching up on wake if that time
was missed during sleep.

## Notes

- `inspr.git.atelier.personal` is **disabled** since NIX-216 (m5 userkey
  retired 2026-07; remotes rewritten to HTTPS).
- `inspr.git.atelier.bytepoets` (former work context) is disabled for this
  private machine.
- The `m5-*` key names are retained because the material was deliberately
  carried forward.
- Nix garbage collection (NIX-603): the store is shared by every account on
  this Mac, so exactly one account collects it. `ci` runs the weekly (Sunday
  04:00, all dead paths) and low-space (below 100 GiB free) user launchd
  agents of `uzumaki.nixGc` (`home-ci.nix`); `mba` and `mailina` deliberately
  do not. It has to be `ci`: user agents only load in a graphical session, `ci`
  owns the console session, and `mba` has none (agents installed there fail
  with `Bootstrap failed: 125`). Operate and pause as `ci` (log
  `/Users/ci/Library/Logs/nix-gc.log`); the rule for store-linked binaries is
  in `hosts/mbp2607/README.md`. If `ci` is ever logged out, no collection runs.

## Hausnetz CI VM (OPS-871)

`ci@mbp2606` enables the shared `modules/ci-vm/default.nix` module: Colima
profile `ci`, VZ with nested virtualization, 4 vCPU / 16 GiB RAM / 150 GiB disk.
Runner `mbp2606-hausnetz` serves `inspr-at/hausnetz` with labels
`self-hosted, Linux, ARM64, mbp2606, hausnetz, kvm`.
`services.ciVm.mode = "always-on"` starts it at graphical login and keeps the
runner listening, with a 60-second retry/health tick. There is no host demand
polling, GitHub API access, busy cancellation or idle shutdown in this mode.
While somebody uses the Mac, new jobs wait (OPS-1082): with
`pauseUntilInputIdleSeconds = 1200`, each tick reads the host's input idle time
and, below 20 minutes or if it can't be read, takes the idle runner offline with
the guest drain. The VM stays up, and a job that is already running continues;
whoever started it must cancel it if the Mac is needed. The runner returns on
the first tick after 20 idle minutes. State changes are in the dispatcher log.
The `ci` account needs **no GH_TOKEN or agent secrets**; none are to be created.
After one-shot enrollment the runner uses its own guest-side registration.
Workflows can use the shared selector
`[self-hosted, linux, arm64, hausnetz, kvm]` or pin `mbp2606` explicitly.

Before the first Home Manager switch, set the persistent disabled flag as `ci`
(`mkdir -p ~/.local/state/ci-vm` then `touch ~/.local/state/ci-vm/disabled`).
If `ci-vm` is already installed, run `ci-vm disable` and wait for shutdown;
exit 3 means the worker is still draining. Check the old pf anchor **before
that switch or the first `aeon-builder off`**:

```bash
sudo pfctl -a com.apple/aeon-builder -sr
```

Keep ci-vm disabled throughout. Loaded rules must be cleared after the pool
finishes shutdown, as described below, and the empty-anchor check must pass
before `ci-vm enable`.

FileVault requires a console unlock **and a graphical `ci` login after every
reboot** so the user launchd dispatcher can load. With the disabled flag in
place and the pf check complete, apply `home-ci.nix` as `ci`.
`ci` owns the console session (verified 2026-12-05). Follow the coordinator-only
enrollment and operating procedure in
[mbp2607's CI VM notes](../mbp2607/README.md#on-demand-linux-ci-vm-ops-669),
using `/Users/ci/.local/state/ci-vm/secrets` for the one-shot enrollment token.
The coordinator mints the short-lived registration token elsewhere and supplies
only that one-shot token through the approved path. Do not copy the mbp2607
agent-token sourcing snippet or another user's credential setup to `ci`.
The runner/Nix archives and digests are shared.
The first enrollment is the first real test that
`ACTIONS_RUNNER_INPUT_ONCE=true` reaches `config.sh` through the unit environment;
the offline fixtures do not establish that deployed enrollment behavior.
Each successful one-job session also incurs `RestartSec=60`: up to about
60 seconds between sequential jobs, shortened by dispatcher activation ticks.
The delay limits restart churn on enrollment or listener failures.

On this 36 GiB host, the two VM roles are mutually exclusive. Both CLIs share
the dispatcher lock across the start checks and startup: `ci-vm` requires
aeon-builder mode **off**, no occupied slots, no controller and only Stopped
`aeon-*` VMs in ci's default `~/.lima` home (including bases and probes). **Paused with
no controller is still blocked**; run `aeon-builder off` and wait for success.
`aeon-builder on` and `rebuild-base` refuse a live same-user colima-ci
hostagent, running VM or uncertain VM state, even with `--force` on `on`.
Failed base preparation attempts stop the base before releasing the lock;
the readiness check blocks ci-vm if cleanup leaves it running.
The default Lima inventory read retries once before blocking ci-vm, avoiding
a drain on a single transient read failure. For any instance that is not
Stopped (including Running or Broken), use `aeon-builder rebuild-base` for
`aeon-base`, or `aeon-builder off` for `aeon-job-*` and `aeon-probe`, and wait
for success. With no controller, `off` force-deletes job/probe leftovers and
verifies their removal; it does not repair the base. Inspect any other
`aeon-*` instance by hand in the default Lima home.

To switch to paimos, run `ci-vm disable` as `ci`. This creates
`~/.local/state/ci-vm/disabled`, drains the listeners and stops the VM when its
worker finishes. Exit 3 means a worker is still active; the flag stays set and
the dispatcher retries the drain every 60 seconds. Always-on drain has no
60-minute on-demand worker cap: it waits for the current job, including jobs
older than an hour. Each listener serves one job and keeps renewing its lease
while it finishes; a local drain gate blocks restarts and idle listeners stop
under the cgroup freeze, so draining runners cannot run a second job.
GitHub can still hand an exiting listener a job that it skips; a systemd
restart normally gets it redelivered, but disable-drain blocks the restart.
Even a shared-selector job may then wait until `ci-vm enable`. Pin jobs to
the intended available host while switching roles; shared labels do not
guarantee immediate failover from the draining runner.
Unknown guest state also retains the VM during
disable; `ci-vm stop --force` remains the explicit emergency stop.
Exit 75 means dispatcher contention: disable saved the flag and drain is
pending; retry to confirm shutdown. Enable on contention does not clear the
flag and reports that it must be retried. Once stopped, run
`aeon-builder on` (or its existing `--resume` flow after investigating a pause).
To return to hausnetz, keep ci-vm disabled, run `aeon-builder off`, wait for
success, verify the pf anchor is empty as below, then run `ci-vm enable`.
Enable removes only the flag; the next tick starts the VM if
the interlocks and heavy lock allow it. `ci-vm start` also respects the flag
and pool state. `ci-vm stop` alone is temporary in always-on mode.
The flag can also be set with `mkdir -p ~/.local/state/ci-vm` then
`touch ~/.local/state/ci-vm/disabled`; use `ci-vm enable` to clear it.

Before enabling hausnetz, repeat the old aeon-builder pf anchor check:

```bash
sudo pfctl -a com.apple/aeon-builder -sr
```

It must have no loaded rules while ci-vm runs. The pool's loopback TCP block
permits only ports 41019–41023 and would block Colima SSH to its dynamic port.
If rules are loaded, first finish `aeon-builder off`, keep ci-vm disabled, then
clear **only this anchor** with `sudo pfctl -a com.apple/aeon-builder -F rules`
and repeat the check before `ci-vm enable`. Do not disable pf globally.
Measured 2026-12-05: `/etc/pf.anchors/at.inspr.aeon-builder` exists (2026-09-30),
its LaunchDaemon is `at.inspr.aeon-builder-pf.plist.disabled`, and `/etc/pf.conf`
has no aeon entry; the file's existence alone does not mean rules are loaded.

An already-running always-on VM is retained through the first two consecutive
health failures (including guest SSH and QoS failures). Recovery begins on the
third consecutive failure and may stop an unverifiable or unhealthy VM.
Locally confirmed workers still retain
the VM unless QoS enforcement failed. A successful ensure resets both the
failure streak and startup backoff, so a later boot failure starts at the
initial delay. This recovery policy never calls GitHub. It is separate from
disabled drain, which waits for verified completion without a time ceiling.

The 150 GiB VM disk is additional host storage; host nix-gc's **100 GiB free**
threshold does not reclaim the guest's store/workspaces. The guest has its own
5 GiB Nix free-space reserve. Measured host free space was **534 GiB** on
2026-12-05; even allocating a full new 150 GiB disk leaves about 384 GiB at
that snapshot. Monitor host free space as other data grows; host GC cannot
shrink the VM disk. Keep its enrollment/disk when disabling for rollback.

## CI runner pool: main ruleset pin (OPS-264)

The pool serves `push`, `workflow_dispatch`, same-repository `pull_request`,
and `merge_group` runs of the allowlisted workflows in `inspr-at/paimos`.
Push and dispatch still require `main` and a SHA reachable from it; PR and
merge-queue runs may use their own branches and SHAs. Forks remain rejected.
Jobs request `[self-hosted, Linux, ARM64, mbp2606, <class>]`, with exactly one
class: `mbp2606-push`, `mbp2606-dispatch`, `mbp2606-pr`, or `mbp2606-mq`,
respectively. Only pushes write the persistent cache; other events use a
disposable clone. The pool has four slots of four CPUs and 6 GiB each, leaving
host RAM for remote-test.
The `ci` user's `~/.lima` and `~/.local/state/aeon-builder` are excluded from
Time Machine by default because they are rebuildable and churn heavily
(OPS-303); set `services.aeonBuilder.timeMachineExclude = false` to opt out.

The host gate stops taking new jobs above a 1-minute load of 12.0 and resumes
only below 8.0 (`services.aeonBuilder.loadHigh` / `loadLow`). It also gates when
macOS reports less than 35% free memory, releasing at 45% or more (`memFreeLow`
/ `memFreeHigh`). Both gates must clear before claims resume. If `memory_pressure`
has never been readable, the memory gate is disabled and logs once. After a
successful reading, transient failures retain the previous memory gate state,
including across controller restarts, for up to 600 seconds (`memHoldSeconds`).
The hold starts with one log line; expiry releases and disables the memory gate
until a successful reading restores normal hysteresis and logs recovery once.
`status` shows when the gate was held or disabled. The controller claims
at most one slot per tick, at least 180 seconds apart (`claimSpacingSeconds`);
the last claim time survives restarts. A backwards wall-clock jump allows the
next claim immediately and starts a new spacing interval. While gated, admitted
jobs stay queued, running jobs and VMs continue, network proofs are skipped, and availability
advertises zero idle runners (`busy=true`) so CI routes new work to hosted
runners. `aeon-builder status` shows both gates, their last samples, the combined
reason, and seconds since the last claim; each gate transition is logged once.
Spacing also applies while draining: `aeon-builder off` with a backlog can take
queued jobs × 180 seconds, plus job runtime and any time held by host gates.
The default `--wait 30` waits 30 minutes and returns 2 if still draining. Use
`aeon-builder off --now` when the machine is needed back; it cancels queued and
running mbp2606 runs and stops the pool.
On every publish and mode change, the controller atomically writes
`N/4 <unix-epoch>` (busy slots) to `/Users/Shared/ci-pool-busy` (`busyFile`, mode 0640,
group `staff` by default via `busyFileGroup`) in every mode, counting slots still
occupied while off or paused. Mode and group are set before rename; group lookup
or ownership failures skip the write. The
`aeon-builder-busy` launchd agent runs the hidden `aeon-builder busy-file` command
every 60 seconds and at load, keeping the timestamp fresh without a controller.
It runs as `ci` whenever the builder module is enabled, regardless of pool mode;
an off pool with no occupied slots reports `0/4 <unix-epoch>`, using the same
state snapshot and slot count as `aeon-builder status`. No GitHub credentials,
API calls or Lima inspection are needed by the refresh command.
That per-user agent only runs inside ci's launchd GUI domain. Historically another account held the console, so since OPS-409 (Markus, Decision Desk e79ff740, 2026-10-21) a system LaunchDaemon `at.inspr.aeon-builder-busy` runs the same `busy-file` refresh every 60 seconds and at load **as ci** (UserName ci, HOME /Users/ci, ci's profile binary). Since 2026-12-05, ci owns the console; the system daemon still refreshes independently of GUI login. It writes only the busy file and ci's own state dir. Install it once on mbp2606 with `sudo /Users/ci/.nix-profile/bin/aeon-builder busy-install`, the same pattern as `pf-install`; repeat that only if the plist itself changes. Remove it with `sudo launchctl bootout system /Library/LaunchDaemons/at.inspr.aeon-builder-busy.plist` and trash the plist. Logs: `~ci/.local/state/aeon-builder/busy-file.daemon.{out,err}`. Set `busyFileRefresh = false` to disable the per-user agent. Its logs live alongside the
controller logs in `~/.local/state/aeon-builder`. The last write error is saved
in `busy-file.lasterror`; repeated failures log only when the error changes,
including across refresh processes, and a successful write clears the error.
Failures do not stop the controller or fail the refresh command.

The `ci` user's `aeon-builder` pool deliberately fails closed when paimos's
main ruleset differs from `modules/aeon-builder/paimos-main-ruleset.json`,
including tightenings and merge-queue tuning. CI falls back to hosted runners
automatically while the pool is unavailable.

OPS-329 quarantines mismatching reads only when ruleset history is unchanged:
availability clears, minting stops, running jobs finish and queued jobs wait.
Two consecutive exact reads at the normal cadence, with no new history version
ids, recover automatically. The baseline retains every id seen, so a dropped id
does not pause. History is read before content, and a new id before a mismatch
or between exact reads pauses; `on` and controller start reset that baseline.
Queued pool runs created from the last exact read through recovery are cancelled
and remain ineligible after restart, while earlier runs are preserved. If history
lags, a new id widens the rejected window to the earlier of that last exact read
and the new ids' earliest `updated_at`. Missing or unreadable new timestamps fall
back to the baseline's creation time, retained across exact reads and recovery.
Changed, empty or unreadable history at entry pauses immediately; errors in quarantine
reset clean reads without extending grace. Defaults: 600 seconds, two clean
reads, three quarantines per rolling 24 h (`rulesetQuarantineGraceSeconds`,
`rulesetQuarantineCleanReads`, `rulesetQuarantineMaxPerDay`). Expiry or the next
anomaly beyond that limit pauses with cancellation and requires `on --resume`.
Pause and stop also close and reject the uncertain window, including a pause
between exact reads or at the daily limit. A drain during quarantine goes off
once no queued pool jobs, slots or workers remain. Queued jobs wait for recovery
and continue draining, or grace expiry pauses and cancels them. Failed cancels
retry only in the pre-mint sweep, which also cancels re-runs of earlier-cancelled
runs, because a re-run keeps its run id and queues new pool jobs.
Outside quarantine, content read errors skip that publish/mint; exact-read history
errors keep the old baseline without pausing. Persistent read errors log at most
once a minute.
`status` shows progress;
`rulesetQuarantineEnable = false` skips history and pauses on confirmed drift.

After an intentional ruleset change, regenerate the five pinned keys from the
live ruleset, from the nixcfg checkout (Bash):

```bash
set -o pipefail
gh api repos/inspr-at/paimos/rulesets/24240960 \
  | jq -S '{enforcement, target, conditions, bypass_actors, rules}' \
  > modules/aeon-builder/paimos-main-ruleset.json
```

Review the diff for weakening, run `python3 tests/test_aeon_builder.py -v`,
and ship the pin through nixcfg's normal review path. Deploy the `ci@mbp2606`
Home Manager generation, then run `aeon-builder on --resume` as `ci`.
The regression tests require the five checks (`go`, `web`, `release-check`,
`e2e`, `migration-compat`), PR protection, active enforcement and a merge queue.
The supplied live policy retains the existing role-5 PR-only bypass; tests
permit its removal but reject additional actors or broader bypass permissions.

## Remote-test admission (OPS-300, OPS-385)

The `mba` profile supplies `aeon-remote-guard` and manages the executable
pre-receive hook in `~/aeon-remote.git/hooks/`. It rejects pushes that create
or update refs while `~/.hold-mbp2606` exists (`touch ~/.hold-mbp2606` to hold),
while a fresh OPS watch policy in `~/.aeon-remote-policy` says `block=1`, or when the
1-minute load exceeds the policy's `maxload` (default 12). The policy is one
line: `block=<0|1> maxload=<number> level=<GREEN|YELLOW|RED> epoch=<unix>`;
policies older than 900 seconds, more than 60 seconds in the future, or
malformed policies use the default load limit. The policy writer must replace
the file atomically (write a temporary file in the same directory, then `mv`
it into place); OPS's writer already does. Pushes that only delete refs are
allowed while busy so cleanup can run. Clients must match both `remote busy`
and `remote paused`; refusals include retry guidance and exit 3. Clients should also call
`/Users/mba/.nix-profile/bin/aeon-remote-guard || exit 3` first in their
`bash -s` scripts to check again before running tests and get a clean exit 3.
Non-login `ssh mba@mbp2606 bash -s` sessions run via `fish -c` and do not have
`~/.nix-profile/bin` on PATH, so clients must use the absolute guard path.

OPS also writes `~/.aeon-remote-maxruns`, exactly one line
`maxruns=<0-9> epoch=<unix>`. The guard never sources either input. A missing,
malformed or stale budget uses `services.aeonRemoteGuard.defaultMaxRuns`
(default 1); freshness uses the same `staleSeconds` (default 900) and at most
60 seconds of future skew as the unchanged four-field policy. The writer
must replace the budget atomically too. `maxRunsFile` and `leaseDir` are
configurable absolute paths; the lease directory defaults to
`~/.aeon-remote-leases`. `reservationTtlSeconds` defaults to 120 and must be
positive, as must `defaultMaxRuns`.

For a push with exactly one non-deletion update under `refs/runs/<RUN>`,
the hook calls `aeon-remote-guard reserve <RUN>`, including pushes that also
update main or tags. More than one run update or an invalid run ID refuses
with exit 3. IDs use 1–64 ASCII letters, digits, dots, underscores or hyphens;
`.` and `..`, the internal `.reservation.*` prefix and `.recent-rounds` are excluded. Under one
exclusive kernel lock, the guard checks hold, policy, load and budget, counts
other run IDs, and atomically writes a mode-0600 reservation containing
`reserved=<unix>`. A re-push refreshes that ID and preserves its live pids.
The persistent lock file is adjacent at `~/.aeon-remote-leases.lock`; never
remove it while guards may run. Lock acquisition times out after 30 seconds;
the kernel releases the lock when the guard dies. Pushes without run updates
use the ordinary check; deletion-only pushes bypass admission for cleanup.

Live run IDs are deduplicated across leases with any live `pid=` line, leases
whose file mtime is younger than the TTL, live
`~/.aeon-remote-test/<RUN>.pid` markers,
`~/ci.noindex/aeon-runs/<RUN>` directories whose mtime is younger than the
same TTL (the start window), and live
`~/aeon-ui-runs/<RUN>/supervisor.pid` markers. Older run directories without
a live lease or marker do not count: killed or interrupted runs leave them
behind until the client sweep, and they must not block the budget. The guard
never deletes run directories. Marker paths use the configured
Home Manager home, independently of the caller's `HOME`. Legacy
`ci.noindex/slots/s*` directories do not count. Symlinks and non-regular lease
entries are ignored. Malformed regular leases still count while fresh or
while any pid lives; only fully parsed dead and expired leases are collected.
Internal `.reservation.*` temporary files never count and are collected once
stale. Lease timestamps allow at most 60 seconds of future skew. The lease
directory and persistent lock file must belong to the guard's user. Unreadable
lease or marker directories and unreadable `.aeon-remote-test/*.pid` files
refuse admission. Client markers and run
directories stay client-owned.

Bare guard calls make no reservation and refuse only when the count is
**greater than** the budget, so an admitted run passes its second check at the
limit. A reservation refuses when other IDs are **at least** the budget.
Refusals print `remote busy: <N>/<M> runs active (OPS budget)` and exit 3.
A zero budget refuses admission with
`remote paused: OPS budget is 0 (level <L>)`; the level comes from a fresh
policy, or is `UNKNOWN` without one. Existing refusal reasons stay combined.
Unexpected failures print `remote busy: guard error` with retry guidance and
exit 3.

At run start, clients call `aeon-remote-guard adopt <RUN> <pid>` with their
own live shell pid. Adoption validates same-user ownership and atomically
records the pid under the same lock as collection, recreating the lease if
its reservation was already collected. Exit 0 means the pid was recorded;
adoption also succeeds while admission is paused or held and grants no new
admission. Clients should treat adoption failure as non-fatal: the admitted
run still counts through `ci.noindex/aeon-runs/<RUN>` during the start
window. Run directories cover only that window (`reservationTtlSeconds`), so
clients must adopt to stay counted for the whole run. A live pid keeps the
lease counted regardless of TTL. Clients should call `aeon-remote-guard release <RUN>` after stopping work
and removing their own markers. Legacy clients may unlink their lease, or let
GC collect it once dead and expired. Live client pid
markers also keep runs counted after the TTL; run directories do not. The bare
check remains compatible with existing clients.

### Joint lane budget (OPS-393)

The pinned defaults come from `MBP2606-BUDGET` (OPS-393). That coordinator-side
file is a specification, never a runtime dependency on this host. Clients pass
literal trailing arguments, with no shell evaluation:

```sh
aeon-remote-guard reserve <RUN> lane=<aeon|ait|ops> kind=<test|browser> round=<ROUND> [phase=finish]
aeon-remote-guard adopt <RUN> <pid>
aeon-remote-guard release <RUN>
```

`ROUND` is 1–64 ASCII letters, digits, dots, underscores or hyphens. With any
metadata, both `kind` and `round` are required. Omit `phase` for new work;
`phase=finish` is its only accepted explicit value. Refresh and adoption preserve
all metadata when arguments are omitted. A reserve refresh that changes classified
metadata for a live ID refuses. Adoption always records the live pid and keeps
stored metadata; mismatched or invalid client metadata is ignored
with a value-free warning and exit 0. Only an existing unclassified lease can be
classified during adoption, and only through the same gates as reserve. If those
gates refuse classification, the requested lane and kind still count the running
work, but the lease keeps an empty round and `phase=new`; it gains no finishing
eligibility. This can expose an existing overage and prevents further admissions
against the affected caps. Missing
leases are recreated as unknown new test units. Adoption never writes round
history or grants admission. A pre-receive reservation starts unclassified; the
caller can classify it with `reserve` before starting work. The lease records `lane`, `kind`, `round`
and `phase` alongside `reserved` and live `pid` lines.

| Limit                                                            | Pinned default                                      |
| ---------------------------------------------------------------- | --------------------------------------------------- |
| All live units (`unitsTotal`)                                    | 7 (mbp2606 override; module default 4)              |
| New units (`unitsNewMax`)                                        | 6 (mbp2606 override; module default 3)              |
| Finishing units (`unitsFinishingReserve`)                        | 1                                                   |
| New units per lane (`aeonNewMax`, `aitNewMax`, `opsNewMax`)      | 2 / 6 / 1 (ait: mbp2606 override; module default 1) |
| Browsers across lanes and phases (`browserMax`)                  | 2 (mbp2606 override; module default 1)              |
| New units while any browser is live (`unitsNewMaxDuringBrowser`) | 2, including a new browser                          |
| Fresh YELLOW policy                                              | new ≤ 1, browsers = 0                               |
| Fresh RED policy                                                 | new = 0, browsers = 0; finishing reserve only       |

Every live ID costs one unit, deduplicated with the existing marker sources.
The candidate and existing units are checked together under the budget lock, so
a browser cannot enter after the coupled new limit is already reached. Finishing
requires a live unit with the same lane and round, or recent proof that this
lane and round held a unit within `finishWindowSeconds` (1800). `release` records completion under the lock;
it remains available while held or paused. Atomic `.recent-rounds` history holds
at most `recentRoundLimit` (128) lane/round pairs as `epoch lane:round`.
On the first deploy of this format, old `epoch round` history lines are dropped
once. Finishers within 30 minutes of that switch need a live lease of their lane
and round until scoped history has been populated again.
A symlink, directory, unreadable history or write failure refuses only finish
admissions (`finish history unavailable`); bare checks, new reservations, adoption
and release keep working. Over-limit history refuses finishing on that call and
is trimmed to its newest entries. Legacy unlink/GC retains the last observed
activity conservatively; clients should use `release` for an exact finish time.
History eviction can require a new admission rather than a finishing retry.

A missing lane defaults to `unknown`, counts against total/new/browser limits,
and has no lane cap while `allowUnknownLane = true` (default). Harness-install
will set it to false after migrating callers. With that setting, clients reserve
with metadata before pushing; the hook then refreshes the classified lease.
Bare preflight checks and main/tag pushes start no unit: they skip joint, lane,
browser and finishing caps and retain the pre-OPS-393 hold, policy block, load
and maxruns gates (including maxruns' strict `>` comparison).
Reservations intersect these caps with maxruns,
hold, policy block and load gates; the most restrictive rule applies. Missing,
invalid or stale policy preserves the existing default fallback. Bare checks do
not claim a unit; clients must reserve before work and adopt to keep it live.

Joint refusals exit 3 with one value-free reason: `joint total cap`, `joint new
cap`, `lane new cap`, `browser cap`, `new cap during browser`, `finishing reserve
cap`, or `finish round not recent`. Client validation uses `invalid lane`,
`invalid kind`, `invalid round`, `invalid phase`, `incomplete client parameters`,
`duplicate client parameter`, `invalid client parameters`, `run metadata mismatch`
or `lane required`. Existing maxruns/load/hold diagnostics remain unchanged.

OPS can tighten caps without a switch by atomically replacing `~/.aeon-remote-budget`
(`budgetFile`) with one line of cap `key=value` tokens and `epoch=<unix>`, in any
order, for example `units_new_max=2 browser_max=0 epoch=<unix>`. Keys are
`units_total`, `units_new_max`, `units_finishing_reserve`, `aeon_new_max`,
`ait_new_max`, `ops_new_max`, `browser_max`, `units_new_max_during_browser`,
`yellow_units_new_max`, `yellow_browser_max`, `red_units_new_max`, and
`red_browser_max`. Values are canonical integers 0–999; each key occurs once. Unspecified caps keep their Nix
defaults. Each effective cap is the minimum of its pin and override. Any attempt
to raise a pinned cap (including YELLOW/RED keys) in a fresh override discards the
whole file with a value-free warning. After taking these minima,
`units_new_max` is clamped to at most `max(units_total - 1, 0)`; finishing and
browser caps cannot exceed total units, and dependent new/browser caps cannot
exceed their parent caps. Lowering only `units_total` remains valid.
An unknown/duplicate key, invalid value, missing epoch, multiple lines,
unreadable/symlink input, age over `staleSeconds` (900), or future skew over 60
seconds discards the entire override. Stale files produce no warning.
The wrapper pins all Nix options; caller
environment variables cannot retune production admission.

Each browser counts as one of the two new units allowed by
`units_new_max_during_browser`, which stays at 2: two new browsers can run
together, or one new browser beside one new pool test. A third new unit is
refused while a browser is live. Browsers in the finishing phase still count
against `browserMax`; the total cap is 7 on mbp2606 (OPS-599; module default 4) and the finishing reserve stays at 1.
Fresh YELLOW and RED policies still allow no browser admissions.
`browser_hold_max_min` (20 minutes) is a client obligation, enforced by the
harness timeout. The guard does not enforce browser duration; a live adopted
browser holds its slot until the client stops and releases it.

## Inbound SSH (declarative)

Since 2026-07-04 (NIX-215) `~/.ssh/authorized_keys` is managed by
`inspr.ssh.authorized` (marker-block render; lines outside the block are
preserved but unmanaged — audit ticket exists for those). Trust preset:
`personalHosts` from `modules/shared/ssh-keyring.nix`. Admits
`markus@mbp2607` for the mbp2607 → mbp2606 workflow.

Applies to the `mba` account only.

## Apply

```bash
# Markus's account
nix run home-manager -- switch --flake ".#mba@mbp2606"

# Mailina's account
nix run home-manager -- switch --flake ".#mailina@mbp2606"

# Dedicated runner account (run as ci)
nix run home-manager -- switch --flake ".#ci@mbp2606"
```

For OPS-409, switch Home Manager as both `mba` (browser cap) and `ci` (the
independent busy-file writer and launchd agent). Run the commands from each
user's owned checkout containing the reviewed commit. No nix-darwin switch or
`mailina` switch is required for these changes. The writer refreshes at agent
load even when the pool is off; it does not turn the pool on.

### First activation from a shared checkout (NIX-216)

The command above **fails on a first activation** when the flake checkout is
owned by another user — e.g. the shared `/Users/Shared/nixcfg`, owned by `mba`:

```
error: … while fetching the input 'git+file:///Users/Shared/nixcfg'
       repository path '…' is not owned by current user (libgit2 error code = 7)
```

`programs.git.extraConfig.safe.directory` in `home-mailina.nix` exists to fix
exactly this — but it is _delivered by_ the activation, so the activation
cannot read the flake in order to deliver it. Nix uses libgit2, which ignores
`GIT_CONFIG_GLOBAL` and reads global config from XDG. Break the loop by
building the activation package under a scoped `XDG_CONFIG_HOME`, then
activating with the real environment:

```bash
scratch=$(mktemp -d) && mkdir -p "$scratch/git"
printf '[safe]\n\tdirectory = /Users/Shared/nixcfg\n' > "$scratch/git/config"
out=$(XDG_CONFIG_HOME="$scratch" nix build --no-link --print-out-paths \
  '/Users/Shared/nixcfg#homeConfigurations."mailina@mbp2606".activationPackage')
"$out/activate"
```

One-time per user. Once the generation is live, `safe.directory` is in
`~/.config/git/config` and the plain `nix run home-manager` command works.

## Shared checkout permissions

`/Users/Shared/nixcfg` is owned by `mba` but used by both accounts. It is
group-`staff` and group-writable, with setgid on directories so new files
inherit the group, and `core.sharedRepository = group` so git itself creates
group-writable objects and refs. Without that last part, `.git/index` and
`.git/FETCH_HEAD` stay mode 644 and the non-owning user cannot commit, fetch
or pull — only read.

## Memory guard (OPS-341)

mba's aithema browser tests once ran this Mac out of memory (2026-10-15). A guard
(`./mem-guard.sh`, linked to `~/.local/bin/mbp2606-mem-guard`) samples free memory
every 10 s; below 10 % it stops the most recently started test browser under
`~/ci.noindex/aithema-runs/`. It is started by one marked line in mba's crontab
(`# OPS-341 mem-guard`, kept by Home Manager activation), runs under a `lockf`
kernel lock (one instance), and logs to `~/ci.noindex/mem-guard.log`. mba has no
graphical session here, so a LaunchAgent would never load; cron runs without one.

Check: `crontab -l | grep 'OPS-341'`, `kill -0 "$(cat ~/ci.noindex/mem-guard.pid)"`,
`tail ~/ci.noindex/mem-guard.log`.

Disable or roll back (as mba, in bash; order matters, cron restarts a killed guard):

```bash
# 1. No new starts. Writes only after a successful read and filter, so other jobs survive a failed read;
#    "no crontab" means there is nothing to remove.
t=$(crontab -l) && f=$(printf '%s\n' "$t" | awk 'index($0, "# OPS-341 mem-guard") == 0') && printf '%s\n' "$f" | crontab -
# 2. Stop the running guard.
kill "$(cat ~/ci.noindex/mem-guard.pid)"
# 3. Lock free = no guard left.
sleep 2; /usr/bin/lockf -t 0 ~/ci.noindex/mem-guard.lock true && echo stopped
```

Then activate the previous Home Manager generation if the whole change is to go.
A later `home-manager switch` of this config re-installs the cron line.
