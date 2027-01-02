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

## Notes

- `inspr.git.atelier.personal` is **disabled** since NIX-216 (m5 userkey
  retired 2026-07, sealed file removed in OPS-926; remotes rewritten to HTTPS).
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
Pull-request runs have a second class, `paimos-ci-entry-arm` (AEON-2428,
`services.aeonBuilder.extraClassLabels`), for the short entry jobs `ci-plan`
and `runner-route`. They request
`[self-hosted, Linux, ARM64, mbp2606, paimos-ci-entry-arm]` and only get a
runner of that class; the four classes above are unchanged. The pool mirrors
paimos's `ci.yml` and the smaller set wins: until `ci.yml` lists the label on
those jobs (a separate paimos PR) no job carries it and the class is inert.

GitHub gives a runner any queued job its labels fit, so a runner can take a
sibling of the job it was minted for. Attribution is therefore pool-level
(AEON-2428): the controller accepts the job the API names for the runner when
it belongs to a verified run and no other slot has claimed it, records it in
the slot (`aeon-builder status` shows `runner took job …`), and looks for it
first among the jobs the pool itself admitted, through the single-job endpoint
rather than the `runs/*/jobs` listing. A job the API cannot attribute, a job of
an unverified run, or a second slot resolving to an already claimed job still
pauses the pool; an unreachable API retires only that VM, cache locked.
The `ci` user's `~/.lima` and `~/.local/state/aeon-builder` are excluded from
Time Machine by default because they are rebuildable and churn heavily
(OPS-303); set `services.aeonBuilder.timeMachineExclude = false` to opt out.

The host gate stops taking new jobs above a 1-minute load of 28 and resumes
only below 22 (`services.aeonBuilder.loadHigh` / `loadLow` in `home-ci.nix`;
the module defaults are 12.0 / 8.0). 28 matches the `maxload` of MAC-LEAD's
console brake while mailina is logged in (AEON-2428); the gap of 6 is one job
VM (four CPUs) plus margin, so a slot claimed right after the gate opens does
not close it again. It also gates when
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

| Limit                                                            | Pinned default                                     |
| ---------------------------------------------------------------- | -------------------------------------------------- |
| All live units (`unitsTotal`)                                    | 7 (mbp2606 override; module default 4)             |
| New units (`unitsNewMax`)                                        | 6 (mbp2606 override; module default 3)             |
| Finishing units (`unitsFinishingReserve`)                        | 1                                                  |
| New units per lane (`aeonNewMax`, `aitNewMax`, `opsNewMax`)      | 2 / 6 / 3 (ait, ops: mbp2606 overrides; default 1) |
| Browsers across lanes and phases (`browserMax`)                  | 2 (mbp2606 override; module default 1)             |
| New units while any browser is live (`unitsNewMaxDuringBrowser`) | 2, including a new browser                         |
| Fresh YELLOW policy                                              | new ≤ 1, browsers = 0                              |
| Fresh RED policy                                                 | new = 0, browsers = 0; finishing reserve only      |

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
