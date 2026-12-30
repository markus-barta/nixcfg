# mbp2607 — MacBook Pro (Markus)

| Fact         | Value                                                             |
| ------------ | ----------------------------------------------------------------- |
| Commissioned | 2026-07 (first host on the YYMM scheme — see PPM KB below)        |
| Hardware     | Apple Silicon MacBook Pro (high-RAM successor to mbp0)            |
| User         | `markus` (first non-`mba` host; `mba` retired for new machines)   |
| Config       | Home Manager only: `home-manager switch --flake .#markus@mbp2607` |
| Theme        | teal (`theme-palettes.nix`)                                       |
| Network      | DHCP for now; fixed IP planned via hsb0 DHCP reservation          |

## Provenance

Fresh start by design — **no key material or config carried over from mbp0**.
Items get pulled from mbp0 individually when actually missed, never wholesale.

- Naming scheme: PPM Knowledge `NIX / guideline / host-naming-scheme`
- Commissioning ticket + provisioning log: **NIX-215** (epic NIX-214)

## State of workstation modules

`inspr.secrets.agents` and `inspr.git.atelier.personal` are **on** since
2026-07-03 (host keys registered as agenix recipients,
`mbp2607-personal-userkey` minted — NIX-215). `atelier.bytepoets` stays off
permanently (former-work history). Classic `inspr.paimos-cli` was retired
(NIX-584); `paimos` is the Aeon client (`uzumaki.aeon.cli`, paimosAlias
default on). `at.inspr.aeon-agentd` is the owned-session daemon.

### Aeon agentd (NIX-583)

**Since 2026-09-30, disabled on mbp2607**: agentd runs from the Homebrew tap
(`brew install inspr-at/tap/aeon-agentd`, paired with `aeon-agentd pair`,
LaunchAgent `cm.aeon.agentd`); the Aeon CLI stays in Nix. The module below
remains available as a fallback.

`uzumaki.aeon.agentd` is a separate LaunchAgent (when enabled):
`at.inspr.aeon-agentd`, using `aeon-agentd` from the signed release asset pinned
in `pkgs/aeon-agentd-signed` (same tag as the `aeon` input, currently
`v261228053525.0.0`).
The classic package, label, registry, journal and children were retired in NIX-584.
This input also versions the Aeon CLI; its compatibility checks run during the
package build. There is no daemon `version` command: use the derivation/store
identity and locked source as provenance.

The stable opaque daemon ID is declared in `home.nix` and enrolled with the
dedicated Aeon agent principal and exact account UUID/key pairs.
The workspace is the physical `~/Code` directory. Pinned Cursor and Codex
adapters are selected initially. The daemon uses
Nixpkgs Codex 0.154.0 independently of the interactive npm CLI; both authenticate
through the existing approved vendor context, without copying authentication.
Grok and Claude enrollment is deferred to the next operator-directed rollout.
Codex requires the existing browser refusal guard. Native non-Codex launchers
use the shared NIX-578 policy.

Enrollment files live in `~/Library/Application Support/aeon/agentd/`:
`agent.key` (raw dedicated Aeon agent key) and `accounts.json` (Aeon's registry,
with `accounts` entries containing `harness`, `key`, `account_id` and the
approved vendor `home` or `identity` as applicable). The directory must be
owner-owned mode 0700; both files must be regular, owner-owned, single-link
mode 0600. Keep all contents outside Nix, the store and tickets. Do not reuse
classic registries or the shared CLI consumer key; do not copy vendor auth.
The generic consumer-key materializer writes 0400 and is intentionally unused.

State and logs use only `~/Library/Application Support/aeon/agentd/state`
(0700, logs 0600), outside the OS cache-cleanup area. The workspace cannot
contain enrollment files or daemon state.
Activation checks metadata before the Home Manager write boundary, without
reading either enrollment file. It rejects symlinks, unsafe owners/modes and
classic paths, and never repairs an unsafe existing file. The daemon validates
registry/key contents itself. At least one explicitly reviewed
`estimates.requests`, `estimates.tokens` or `estimates.cost-micros` must be
positive before enabling. These are per-run reservation estimates, not account
allowance windows. Markus approved one short acceptance run per account on
2026-09-27: `estimates.requests = 1` reserves one request for each run. The
required one-run windows must expire after that verification; they are an
operator cap, not a claim about vendor subscription limits. Account registration
and the private registry are complete, but no allowance window has been created.
The window endpoint requires a person (`agentaccounts.Module.requirePermission`);
an agent setup key cannot create one. The daemon can publish sign-in probes
without a window, but dispatch and the acceptance runs wait for that prerequisite.

The enrollment permission matrix below was derived from that exact release's
`internal/auth/module.go`, `internal/authz/{require,route_map}.go` and
`internal/agentd/api.go`.
It is a review input, **not evidence of a live enrollment test**.

| Runtime routes                                    | Required key scope and role permission   | Additional gate                                                              |
| ------------------------------------------------- | ---------------------------------------- | ---------------------------------------------------------------------------- |
| GET `/api/me`                                     | self identity, any valid key             | self-agent route                                                             |
| GET `/api/models`, nodes and node lookup          | `models.read`, `nodes.read`              | project visibility                                                           |
| GET work order; POST evidence                     | `work_orders.read`, `work_orders.write`  | project scope / run binding                                                  |
| GET queued/run; POST claim/telemetry              | `run.read`, `run.claim`, `run.telemetry` | assigned run or live person-approved claim; reservation and exact generation |
| GET inbox; POST ack/send                          | `inbox.read`, `inbox.send`               | recipient/sender identity                                                    |
| POST harness registration                         | `harness.write`                          | project, run and worker identity binding                                     |
| POST heartbeat/yield/drain/complete-delivery/stop | `harness.worker`                         | exact worker lease and generation                                            |
| POST harness control completion                   | `harness.worker`                         | exact worker lease                                                           |
| POST account route/probe                          | `account.route`, `account.probe`         | exact owner/daemon/account                                                   |

`coreAgentScope` labels account routes `account.manage` and control completion
`harness.control`, but the middleware uses these labels only to allowlist routes
(except `/api/me`). `authz.RequirePattern` and `permitEffective` enforce the
exact route permission in **both** key scopes and role grants. Those legacy
labels are not extra key scopes to grant. Do not grant administrator/wildcard
roles, account registration/window management, `run.create`, approval grants,
or human force-stop/recovery authority.
`work_orders.write` covers creating work orders, general work-order updates,
evidence and criterion checks in both authorization layers. Resource and handler
restrictions still apply, but an evidence-only grant cannot be expressed with
that permission. Optional comments require
`comments.write`; approval requests require `approvals.request`. Neither is
needed for the minimal polling worker, and neither grants approval authority.
The person creating the key must also hold every requested permission: effective
agent grants are intersected with the key creator's grants. Re-derive this matrix
whenever the Aeon pin changes; legacy scope-label comments are not the contract.
Before activation, exercise allowed and denied routes with the actual enrolled
principal. If the narrow combination fails, record an AEON prerequisite; never
broaden roles to make polling work.

Activation remains a separate supervised gate: retain the current HM generation
and classic executable/PID/label baseline, review the generated activation diff,
and enable only this new label after enrollment review. Use a newly approved
disposable managed session to verify its run binding, ownership age below 45 s,
daemon generation and root process/group identity. An authorized person must
see `force_stop_available` in recovery preview; the agent must receive 403 for
force/recovery. Let the session exit naturally. Do not force-stop an existing
worker or claim ownership of classic/unmanaged registrations.

Rollback after owned work drains disables only the Aeon service (or restores
its reviewed package/config); preserve its audit/state and the previous HM
generation. Never blanket-kill process names, stop classic, revoke its key, or
wipe state. Active runs require a supervised handoff before rollback.
AEON-228/231 retain final runtime recovery acceptance; OPS-231 retains classic
retirement. NIX-528 remains the pending configuration-version adoption proposal;
this candidate retains Git/HM generation identity and the dependency's calendar
version.

### Nix garbage collection (NIX-603)

mbp2607 is standalone Home Manager (no nix-darwin), so the daemon-side
`min-free`/`max-free` cannot be declared here, and nothing collected the store
until 2026-10-01 (362 GB on disk, 85% dead paths). `uzumaki.nixGc.enable`
(`modules/uzumaki/nix-gc.nix`, enabled in `home.nix`) installs two user launchd
agents: `nix-gc` (Sunday 04:00, all dead paths) and `nix-gc-lowspace` (every
30 min, only below 100 GiB free, capped at 60 GiB per run). Dead paths only: no
generation is deleted. Log: `~/Library/Logs/nix-gc.log`.

- Status: `launchctl list | grep nix-gc`. Run now:
  `launchctl kickstart gui/$(id -u)/org.nix-community.home.nix-gc`.
- Pause: `launchctl bootout gui/$(id -u)/org.nix-community.home.nix-gc` (and
  `...nix-gc-lowspace`). A `home-manager switch` re-loads them, so set
  `uzumaki.nixGc.enable = false` to keep them off.
- Never copy a store-linked binary out of the store: on 2026-10-01 a copied
  `aeon` CLI lost `libresolv` after a collection. Link it with
  `nix build -o <link>` (an indirect GC root) instead.
- Enable it for one user per Mac only; the store is shared by every account.

## Codex accounts (OPS-1061)

`codex-accounts` reads the three named homes and the default `~/.codex` in
parallel. It shows the percentage used and local reset time for the primary
window and, when available, the secondary window. In `--json`, the primary
`usedPercent` and `resetsAt` stay at the top level of each row. The optional
`secondary` object has the same two fields. Both formats include email addresses,
so keep the output private. A failed read gets its own error row.

`codex-pick` prints the first launcher with ordinary usage available, in order
of preference `codex-agentone`, `codex-markus`, then `codex-admin`. Use `--home`
for its `CODEX_HOME` path. It stops pending reads once the first eligible home
is known and exits 1 if none qualifies. Only `ordinaryUsageAllowed: true`
qualifies a home, regardless of window usage, credits or reset grants.

Both commands only query the app server. Before printing results or exiting,
they terminate and reap their own children, killing any still running after
two seconds. SIGINT, SIGTERM and SIGHUP exit quietly with status 130, 143
and 129 respectively. A closed or broken stdout pipe exits quietly with
status 1, including for `--help`. Invalid arguments exit 2. If stderr is
unavailable, both commands drop diagnostics and keep their exit status.
The launcher scripts in `~/.local/share/inspr/codex/bin` remain operator-owned.

## night-levels (OPS-595)

Home Manager runs the OPS-300 `night-levels.sh` loop every 180 s as
`org.nix-community.home.night-levels`, with KeepAlive. Its two helpers come
from the Nix store. The loop writes mbp2606's remote policy and run budget;
`/Users/markus/.aeon/lead/aeon/host-level.sh`, `HOST-LEVEL` and
`HOST-LEVEL.heartbeat` belong to LEAD and stay outside nixcfg.

From OPS-602, mbp2606's policy is maxload 28 every day and blocks only on RED.
The `WEEKEND-MODE` file is no longer read; MAC-LEAD retires it after the switch.

Logs and state are under `~/.local/share/ops-qa/state/`: the loop keeps using
`brake-night-levels.log`, and the five-minute
`night-levels-stale` agent uses `night-levels-stale.log` and
`night-levels-stale.state` (`ok` or `stale`). It sends mac-lead one alert when
the heartbeat is missing, malformed or over 900 s old, and one on recovery.
On the transition to stale it logs the alert, attempts one launchd kickstart,
logs its exit code and includes the attempt in the alert. It does not retry
while still stale. mbp2606's guard fallback on a stale policy is **maxload 12,
maxruns 1, level UNKNOWN**.

Cut over in this order on mbp2607:

1. Before switching, find any old loop with these read-only checks; do not
   trust the pidfile:

   ```sh
   pgrep -fl '[o]ps-qa/night-levels.sh'
   ps -p "$(cat ~/.local/share/ops-qa/state/brake-night-levels.pid 2>/dev/null)" -o command= 2>/dev/null
   ```

   Retire the old start paths before the switch. This is MAC-LEAD's or OPS's
   step outside nixcfg, tracked on OPS-595: rename
   `~/.local/share/ops-qa/night-levels.sh` to `night-levels.sh.retired-ops595`,
   and remove `night-levels` from `brake-mode.sh`'s default `names=`. A running
   old loop keeps its open file, so renaming is safe while it runs. After the
   rename, `brake-mode.sh on night-levels` still prints "started pid N", but
   the job exits 127; the error goes to `brake-night-levels.log`, and the
   pidfile then holds a dead PID. Never use it.

2. Inspect each candidate with `ps -p <pid> -o pid=,ppid=,command=`. Stop only
   a PID whose full command line is exactly
   `/bin/bash /Users/markus/.local/share/ops-qa/night-levels.sh` (or
   `bash /Users/markus/.local/share/ops-qa/night-levels.sh`) **and whose PPID
   is 1**: the nohup loop was reparented. Use `kill <pid>` only after both
   checks. Never stop editors, pagers, grep, or a shell that merely mentions
   the path. The bash loop has no children worth keeping. Never run
   `brake-mode.sh off night-levels` against a stale pidfile: on 2026-11-16 it
   still held a PID from 2026-11-03, and a reused PID would be killed.
3. Remove the stale pidfile with
   `trash ~/.local/share/ops-qa/state/brake-night-levels.pid`. A bare
   `brake-mode.sh off` is safe only after this step. MAC-LEAD or OPS must also
   switch `brake-mode.sh`'s `status`/`wake` liveness check to the launchd label.
   `~/.local/share/ops-qa/host-health.sh` around line 62 reads the pidfile and
   must switch to the launchd label too. These changes are outside nixcfg,
   tracked on OPS-595.
4. Run the Home Manager switch.
5. Verify all three conditions:

   ```sh
   ps -axo pid,ppid,command | awk '$2==1 && /[n]ight-levels.sh/'
   launchctl print gui/$(id -u)/org.nix-community.home.night-levels
   ```

   Count only loop processes with PPID 1: the first command must show exactly
   one, with the `/nix/store` script path. Its PID must equal the `pid =` line
   of `launchctl print`, which must show the job running. Command-substitution
   subshells briefly show extra PIDs with the same command line; they are not
   additional loops and must not be killed. Finally, the `epoch=` value in
   `~/.aeon/lead/aeon/HOST-LEVEL.heartbeat` must change within 4 minutes
   (one cycle is 180 s plus ssh time).

`brake-mode.sh status`, `wake` and the pidfile no longer reflect this loop.
The only liveness signals are the launchd job and the heartbeat epoch.
`brake-mode.sh on night-levels` must no longer be used. A duplicate loop is
harmful: it shares tmp files, halves the swapout delta and causes HOST-LEVEL
flapping. Its heartbeat also hides the launchd agent's death from the watcher.

Stop the loop with
`launchctl bootout gui/$(id -u)/org.nix-community.home.night-levels`.
To stop its watcher too, use
`launchctl bootout gui/$(id -u)/org.nix-community.home.night-levels-stale`.
`launchctl bootout` stops an agent only until the next Home Manager switch or
login. Logout, or a reboot without login, stops both agents; mbp2606's guard
fallback is the only protection then.

## Coding with Pi

Run `pi-local` from the repository or subdirectory you want to work in. Pi stays
in that directory and terminal; arguments such as `--continue` pass through.
The launcher connects to the **MTPLX app-owned engine**, discovering its current
port, model and context. It never starts `mtplx serve`, downloads a model, changes
fan settings or stops another process. App and Pi requests therefore appear in
one app dashboard. Exiting Pi leaves the app engine running.

When the app is closed, `pi-local` opens it and waits for its engine. Enable
**Start MTPLX when opening the app** in MTPLX for this one-command cold start.
If you explicitly stopped the engine while keeping the app open, press Start in
MTPLX; the launcher waits for readiness and reports a clear timeout after 120 s.
The installed app currently has no external start-engine command, so this case
requires its Start button. A separately launched CLI engine is rejected instead
of creating a second copy. The selected API must be localhost without API auth.

The app owns MTP/depth, profile, context, sampler, reasoning and thermal controls.
**Standard** uses Apple's automatic fan curve; no launcher code selects Smart or
Max. Current workstation setup: Qwen 3.8 27B Optimized Speed, MTP D2, 262,144
context, Standard fans. Pi's provider extension omits sampler/reasoning overrides,
so changes in the app apply on the next request. Use the app for those controls,
including reasoning; Pi's thinking selector is not an override in this profile.
Pi keeps a 16,384-token output budget for context management. Restart Pi after
changing the model, port or context so it discovers their new metadata.

The terminal footer shows **MTPLX · TPS · RAM** right-aligned above the model.
It polls the same app engine every two seconds, only in interactive Pi. TPS is
the current decode rate across the engine; prefill shows progress instead. Idle
and unreachable states never reuse a completed request's TPS. RAM is active MLX
allocation in GiB (weights, KV/session caches and working buffers), excluding
unused allocator cache and other Mac processes. Memory-pressure warnings use
the app's macOS pressure signal. No prompts or telemetry are logged or added to
the model context. Restart with `pi-local --continue` after installing this
extension; `/reload` refreshes it in sessions already launched with it.

`pi-local.nix` owns the launcher/extensions. MTPLX owns its app, runtime, settings
and downloaded weights. Pi itself comes from `ai-clis-npm`; its local sessions,
settings and trust decisions live in `~/.local/share/pi-local/agent/`. Ordinary Pi
configuration is separate. Startup network checks are disabled with `--offline`.
Home Manager owns `models.json` for cloud model overrides only. The MTPLX
provider discovers the app's actual endpoint and model instead of hardcoded
port 8000.

For cloud coding through a **ChatGPT subscription**, run `pi-chatgpt` or
`pi-chatgpt --continue` from the same repository. It shares the Pi profile,
sessions and doctrine loader with `pi-local`, but does not start or query MTPLX.
Its default is `openai-codex/gpt-5.6-terra` with low reasoning effort; additional
CLI options pass through, so `--model gpt-5.6-sol --thinking medium` overrides
those defaults. ChatGPT owns model availability and subscription limits.

GPT-6 Astra has a declarative **750,000-token context budget** in this shared
profile, overriding Pi's built-in 272,000-token default only for
`openai-codex/gpt-6-astra`. Automatic compaction remains enabled by Pi's default;
its standard 16,384-token reserve triggers compaction around 733,616 tokens.
Other models and the app's local context setting are unchanged. This is Pi's
client budget, not a change to the provider's server limit. After installing an
override, restart the conversation with
`pi-chatgpt --continue --model gpt-6-astra` to pick up the new model metadata.
To roll back this budget, remove the Astra override and switch Home Manager.

First-time authentication is Pi's `/login openai-codex` browser OAuth flow.
Credentials are stored and refreshed by Pi in its mutable profile `auth.json`,
never in Nix, Git, shell arguments or environment variables. No API key is
configured. To switch an existing local conversation to the cloud, use
`/model openai-codex/gpt-5.6-terra`; `/model mtplx/<app-model-id>` switches back
when that session was launched with `pi-local`. From a cloud-only launch,
resume with `pi-local --continue` to return to the app engine. Both launchers
preserve the calling directory. The cloud-only launch uses Pi's native footer.

The context extension expands standalone Markdown `@imports` from the selected
repository's neighboring `CLAUDE.md`. This loads the INSPR kernel and the repo's
own operator/domain packs, including SYSOP in OPS, with order, duplicate and
cycle protection. Imports must stay within their repository, including symlink
targets; `AGENTS.override.md` retains precedence. Missing/invalid imports block
tools. Private doctrine is read at runtime and never copied into the Nix store.
This loads instructions; it does not add another harness's sandbox or approval UI.

Validation: `python3 tests/test_pi_local.py` and
`node --test tests/pi-local-*.test.mjs`,
then build/switch the native `markus@mbp2607` Home Manager configuration. Verify
only one engine PID, app ownership, Apple fan mode and the app's counters/TPS
while Pi generates. To roll back, revert the launcher module and host import and
switch again; app preferences remain managed in MTPLX.

## Keyboard & input tools (2026-07-04, NIX-215)

- **Karabiner-Elements**: app via Brewfile baseline (`just bundle`); JSON
  config Nix-managed fleet-wide (`modules/config/karabiner.json` →
  `~/.config/karabiner/`). Input Monitoring granted manually.
- **BetterTouchTool**: cask in `extraCasks`; settings + license are **not**
  Nix-managed. One-shot migration from mbp0 (2026-07-04): rsync of
  `~/Library/Application Support/BetterTouchTool/` (incl.
  `bettertouchtool.bttlicense`) + `defaults export/import` of the prefs
  domain. Changes since then live only in BTT's own data store.
- **SSH identity**: `~/.ssh/id_ed25519` (`markus@mbp2607`, in ssh-keyring
  `personalHosts`; 1Password backup "mbp2607 id_ed25519"). Distinct from the
  atelier `mbp2607-personal-userkey` (git only) — deliberate separation.

## On-demand Linux CI VM (OPS-669)

`modules/ci-vm/default.nix` declares `services.ciVm`, enabled here for
`inspr-at/hausnetz`.
The shared module also serves `ci@mbp2606` (OPS-871). `hostName` selects runner
identity, host label and heavy-lock metadata; VM defaults remain 4 vCPU,
16 GiB RAM and 150 GiB disk (`cpus`, `memoryGiB`, `diskGiB`).
Memory must be at least 16 GiB: the fixed guest caps are 9G for Nix and 6G for
runners. This host retains the default `mode = "on-demand"`; mbp2606 uses
`"always-on"` without a host GitHub token. The aeon-builder interlock is wired
only where that module is enabled, so it does not apply on mbp2607.
Each `repositories.<id>` has `repository`, `runnerName` and `labels` options;
it gets Unix user `ci-<id>` and systemd unit `ci-runner-<id>.service` in the VM.
Changing an existing enrollment's repository, name or labels requires
coordinator-led re-enrollment; already configured runners skip the token read.
The hausnetz identity is `mbp2607-hausnetz`. Its workflow selector is:

```yaml
runs-on: [self-hosted, Linux, ARM64, mbp2607, hausnetz, kvm]
```

To let either mbp2606 or mbp2607 serve the job, omit the host label:

```yaml
runs-on: [self-hosted, linux, arm64, hausnetz, kvm]
```

Keep jobs host-pinned unless mbp2606 is online. This host remains on-demand:
shared demand still makes mbp2607 acquire its heavy lock (blocking PAPP), boot
the 16 GiB VM and idle for about 20 minutes if mbp2606 takes the job first.
The shared selector does not defer mbp2607's boot to the always-on runner.

The hausnetz owner must also change explicitly selected `checks.x86_64-linux.*`
to `checks.aarch64-linux.*`. That repository's workflows are maintained there.

Only Colima profile `ci` is managed. It uses VZ, nested virtualization,
**4 vCPUs, 16 GiB RAM and one 150 GiB disk** (`runtime: none`, no container
engine). Nix stores and runner workspaces live inside that disk. Exactly two
host directories are mounted, both read-only. `~/.local/state/ci-vm/secrets`,
mode 0700, is mounted at
`/etc/ci-vm-private/secrets`; its root-owned guest parent is 0700 so virtiofs
cannot expose host-owned token files to job users. The separate
`${config.xdg.stateHome}/ci-host-load` directory is mounted at
`/var/lib/ci-host-load` for numeric host-load samples. The host home is not
shared. SSH-agent forwarding, Docker/Kubernetes context activation, Rosetta and
application port forwarding are disabled. The starter copies the declared config
into `~/.config/colima/ci/colima.yaml` before each stopped start; Colima may
rewrite this regular writable file. An existing profile without `.nixcfg-ci-vm`
is refused.
The module explicitly sets `COLIMA_HOME` to `${config.xdg.configHome}/colima`
and `LIMA_HOME` to `$COLIMA_HOME/_lima` for the command, dispatcher and QoS
helper. With this host's XDG configuration, `ci` lives alongside the other
profiles in `~/.config/colima`; the dispatcher refuses missing or mismatched
homes before calling Colima or creating directories. The QoS pidfile is
`$COLIMA_HOME/_lima/colima-ci/ha.pid`.

#### Host-load samples (OPS-1020)

The user Home Manager launchd agent `ci-host-load` samples the Mac every 15 s
without root or sudo, allowing CI quiet-night proofs to account for host load
as well as guest load. It is enabled with `services.ciVm`. The host directory
`${config.xdg.stateHome}/ci-host-load` (normally `~/.local/state/ci-host-load`)
is 0755, outside the private `ci-vm` tree; `host-load.json` is 0644. The guest
path is `/var/lib/ci-host-load/host-load.json`. The existing `ProtectHome`
and `ProtectSystem=strict` policy needs no additional hardening exception;
the offline unit-text check does not prove live mount readability. The sampler,
activation and dispatcher refuse symlinked, non-directory or foreign-owned
host-load paths. Paths are lexically normalised before the public/private tree
check.

Contract v1 contains exactly `v` (integer 1), `atMs` (epoch milliseconds,
integer), `load1`, `load5`, `load15` (finite nonnegative numbers from
`os.getloadavg()`), `ncpu` (positive integer from `sysctl -n hw.ncpu`),
and `therm`. That object contains exactly `cpuSpeedLimit`, `cpuSchedulerLimit`,
`cpuAvailableCpus`, and `thermalWarningLevel`, each an integer or `null` parsed
from `pmset -g therm`. All four fields are best-effort: they remain `null`
unless one unambiguous standalone label/value line is found. Lines with a
leading timestamp are ignored. Missing or unparseable fields, including “No
thermal warning level has been recorded”, remain `null`; absence does not
establish a measured zero. If `pmset` fails, times out or cannot be decoded, the
load is still published with all four thermal fields `null`. No process, user,
host or app identifiers are published.

The helper runs with `python3 -I`. Its two remaining commands have a three-second
timeout and an explicit C locale and system-only PATH. `atMs` is taken after
those commands, just before serialisation. Each sample uses a same-directory
temporary file renamed atomically over the destination; SIGTERM unwinds cleanup
and removes an interrupted temporary file. Load, CPU-count or publication
failure leaves the previous sample untouched. Value-free status in the private
`ci-vm/host-load.status` file suppresses repeat log messages: only failure,
changed failure reason and recovery are logged. If private status cannot be
written, the helper stays silent. The reader owns refusal of missing, invalid
or older-than-60-second samples; the sampler does not turn stale data into a
quiet-night result.

Every boot verifies the pinned Nix 2.31.2 installer archive and Actions runner
2.338.2 archive against the SHA256 literals in `modules/ci-vm/default.nix`.
Nix enables flakes
and `nixos-test benchmark big-parallel kvm`, with two build jobs and three
cores per build. `/dev/kvm` is 0666, as on NixOS, so sandboxed `nixbld*`
users can open it without supplementary groups. Nix starts garbage collection
below 5 GiB free and targets 10 GiB free (`min-free`/`max-free`).
The runner has automatic updates disabled so upgrades require a reviewed pin
and digest update. Keep that pin current with GitHub's runner update deadlines.

The runner executes the archive's `bin/runsvc.sh` with `Type=exec`. Its unit
uses `NoNewPrivileges`, a read-only system with its runner directory writable,
`ProtectHome`, `PrivateTmp` and `RestrictSUIDSGID`.
The runner uses `MemoryHigh=5G` / `MemoryMax=6G` with 2048 tasks, allowing room
for Nix evaluation in the client process.
The Nix daemon and its builds use `MemoryHigh=8G` / `MemoryMax=9G`, 4096 tasks
and low CPU/I/O weights. The combined runner/daemon caps leave 1 GiB on paper;
the guest sees less than 16 GiB, so roughly 0.5 to 0.7 GiB remains for the kernel
and other services.
`ssh.service` and `lima-guestagent.service` have `OOMScoreAdjust=-900` drop-ins
that protect the control path during guest-wide OOM from their next start on.
Provisioning also applies the value to the running guest agent, without a
restart; this matters on the first boot. It leaves sshd alone: the listener
already runs at -1000, and with socket activation it may not run yet. Guest
nftables
blocks the `ci-*` and `nixbld*` UIDs from Lima's Mac-localhost alias
`192.168.5.2` (`host.lima.internal`), while leaving guest DNS destinations allowed.
Provisioning waits for Ubuntu DNS, bounds apt operations with retries, and runs
`dpkg --configure -a` before installation to recover interrupted package setup.

Chromium/Playwright's namespace sandbox needs unprivileged user namespaces;
Ubuntu's AppArmor restriction otherwise prevents the nixpkgs `headless_shell`
from mapping its sandbox UID. The guest sets
`kernel.apparmor_restrict_unprivileged_userns = 0` using
`/etc/sysctl.d/99-ci-vm-userns.conf` (see
[Ubuntu's description of the persistent override](https://discourse.ubuntu.com/t/ubuntu-24-04-lts-noble-numbat-release-notes/39890)).
Every provisioned boot rewrites this drop-in idempotently, applies it
immediately with `sysctl -p` for this file only, and requires a read-back value
of `0` before writing the boot readiness marker. The readiness helper checks the
live value again before opening the runner gate, including during provision-only
inspection. A failed apply, missing sysctl or value other than `0` refuses
readiness. This relaxation
applies only inside the capped **4-vCPU, 16-GiB CI guest**; the runner unit,
firewall, resource limits, host-mount isolation and Mac configuration retain
their existing hardening.

The relaxation relies on `NoNewPrivileges=true` and the empty
`CapabilityBoundingSet=` of the runner unit; do not change either. They keep a
job from using setuid helpers such as `newuidmap` to obtain other UIDs, which
the UID-based firewall rule above would not match. A test pins both.

To roll the relaxation back, remove the drop-in block from `provision.sh` and
the value checks from `provision.sh` and `control.sh`. The guest disk persists,
so also delete `/etc/sysctl.d/99-ci-vm-userns.conf` in the guest and restart
`ci`, or recreate the VM.

At every start, before runners take jobs, the guest clears its Nix store when 22 GiB
or more of its disk are in use, and trims the disk so that the Mac gets the space back
(OPS-1185). The next run then fetches its build inputs again. By hand, while no job runs:
`nix-collect-garbage` and `fstrim /` as root in the guest.

The launchd agent `org.nix-community.home.ci-vm-dispatcher` polls every 60 s.
With `services.ciVm.githubApp.enable`, set `githubApp.appId` and
`githubApp.installationId` for the installation limited to `inspr-at/hausnetz`.
The host reads a raw PEM from `githubApp.privateKeyFile` (default
`~/.inspr/secrets/agents/CI_DISPATCHER_APP_KEY.env`) to mint a fresh installation
token for each request. Keep the PEM at mode `0600` or `0400`. The dispatcher
refuses group- or world-readable keys before signing. Neither a rejected key
nor a failed mint falls back to the workstation token.
Until enabled, only the request subshell sources the workstation token.
Both modes pass authorization to curl on stdin and keep it out of argv and
curl's environment. The scan has a 45-second API budget. Queued jobs
must match every offered label (case-insensitive); in-progress jobs count only
when `runner_name` is this runner. A queued job counts only when its run comes
from this repository, not from a fork. Matching demand starts `ci`. Idle shutdown
requires 20 minutes without demand or a local `Runner.Worker`. Before stopping,
the guest freezes listeners, checks again for a worker, and drains idle units.

GitHub's `status=` filter can miss a queued run (OPS-769). While `ci` is stopped
and the filtered lists show no demand, the dispatcher takes one extra look at
most every five minutes: the newest 30 runs of one repository, then the jobs of
up to three runs that the filtered lists did not return. The clock decides which
repository and which runs have their turn. That is at most 4 requests per look
and 48 an hour for the whole host, or 96 with the token requests of the GitHub
App. Only a queued job that matches the labels and has no runner counts, from a
run of this repository that started in the last six hours. The look can start
`ci` and does nothing else. After such a start it pauses for an hour, because
the pickup limit below does not cover it. If the heavy lock is busy, the next
look tries again and cancels nothing. The state file is `recent-look`.

API/auth/response failures and a missing token use a bounded, API-free guest
worker check. They stop `ci` after 20 minutes without a verified worker, with
an absolute 60-minute cap on continuous unknown state even if a worker remains.
Queued-only demand that picks up no job for 10 minutes stops `ci`, logs
`UNSERVABLE` and backs off. A local worker without API-confirmed active work
starts `worker-without-api-demand-since`; it has an absolute 60-minute cap,
including during queued-only demand or when discovered during drain. The cap
skips drain, clears on API-confirmed active work or a verified worker exit,
and cannot be reset by an SSH failure.
Startup, provisioning and readiness failures persist
exponential backoff in `~/.local/state/ci-vm/backoff` (60 seconds to one hour);
unservable queues start at five minutes. An existing `.runner` whose name has
disappeared from GitHub requires coordinator-led re-enrollment and backs off
for one hour. Enrollment state is fetched once after activation; token retirement
and runner inventory checks run only at startup or when no active work is
verified. On an already-running VM, a transient activation failure retains
API-confirmed or local work and retries next tick; idle failures use the drain
path. In on-demand mode a failed QoS check still stops immediately. An
already-running always-on VM is retained through the first two consecutive
health failures, including QoS failures; recovery can stop it from the third.
Known demand in another repo can still be served when an API
fails. Backward clocks and missing/corrupt timestamps begin a new grace period.
Colima status/start/SSH/stop and QoS checks all have process-group deadlines.
Colima 0.10.3 collapses nonzero guest exit codes to 1. The guest instead emits
one `CI_VM_STATUS` stdout record and exits 0: `worker-busy`, `no-worker`,
`drained`, `unknown`, or `enrolled:` followed by comma-separated repository IDs
(an empty suffix means none). The host requires exactly that one newline-ended
record, the expected status for the operation, and configured, unique enrollment
IDs. SSH failure, missing/extra output and malformed records mean unknown;
among guest responses, only a verified `no-worker` record can clear the
local-worker cap. Unknown drain state still follows the bounded shutdown policy
and never claims verified idle.
Runner 2.338.2 sessions use `ACTIONS_RUNNER_INPUT_ONCE=true` through the shipped
`bin/runsvc.sh`: each listener exits after one job, retaining its registration.
Systemd restarts clean exits while enabled. `RestartSec=60` also applies after
each successful job, leaving up to about 60 seconds between sequential jobs;
dispatcher activation on a tick can shorten the wait. The delay is retained
to limit restart churn on enrollment or listener failures with `Restart=always`.
Drain first creates the local
`/run/ci-vm-draining` gate, blocking new service sessions, then freezes runner
cgroups and stops each idle listener. Busy sessions thaw and keep renewing
their job leases until completion; they cannot run a second job. GitHub can
still hand an exiting one-job listener another job: the runner skips it and
a systemd restart normally gets it redelivered. During disable-drain, the gate
blocks that restart, so even a shared-selector job may wait until `ci-vm enable`.
Pin jobs to the intended available host when switching VM roles; a shared
selector does not guarantee immediate failover from a draining runner. Successful
runner activation clears the gate; provision-only inspection preserves it.
After deploying this change, stop and restart an existing CI VM while idle
so all sessions start with the one-job setting. Do not pause a busy listener
with SIGSTOP: the listener owns the active job's lease renewal.
The host helper selects named operations from fixed command arrays scoped to
`ci`. The module pins its lock, hostagent PID and dispatcher script paths in
the immutable helper, including the configured XDG home.
The dispatcher lock remains in a parent process so detached Lima daemons cannot
inherit it. Logs: `~/.local/share/ops-qa/state/ci-vm-dispatcher.log`.

The agent uses `ProcessType=Standard` and starts ci at standard priority.
Decision: HNET-569, Markus 2026-11-26 (C): background QoS favored efficiency
cores and throttled I/O, making CI about twice as slow; standard priority with
4 vCPUs accepts competition for performance cores. `host.py` verifies the ci
hostagent's PID, owner and executable, finds its Virtualization XPC service
in **that PID's launchd domain**, and requires that service to hold **that
instance's disk** open. It requires Darwin's background flags to be absent
on both PIDs. A single `taskpolicy -B -p` attempt clears only the external
flag (`0x10000`), then `proc_pidinfo` re-verifies. An inherited internal flag
(`0x8000`) fails closed and requires restarting ci from the new starter.
A remaining flag or failed verification stops `ci`. For rollout, switch while
ci is stopped, then restart ci after this change. The
`/run/ci-vm-host-qos-ready` marker means host policy verified.
Runner services retain `Nice=10`,
`CPUWeight=10` and `IOWeight=10` inside the VM.

Colima can say READY after a failed provision, so a successful provision must
write the current Linux boot ID to `/var/lib/ci-vm/ready`. After verifying QoS,
the host calls the declared `host-ready` helper, which checks that boot ID,
opens a gate in `/run`, and starts the repo services. Registration and jobs
cannot start before that gate. Each service must pass `systemctl is-active`;
a condition-skipped or failed service is not ready. The host's GitHub runner
inventory detects deleted registrations. There is no immediate post-start
journal scan: it cannot reliably cover the listener's first failure or restart.
If the inventory API is unavailable, the 10-minute unservable-queue limit and
the worker/unknown-state caps still bound uptime. Historical journal lines
cannot reject a fresh registration.
Activation installs the agent and directories;
it never starts a VM directly. Login with an empty queue leaves `ci` stopped.

### Coordinator-only enrollment

The builder never mints a token or registers a runner. After review, activate
the Home Manager generation through the normal operator path. With `ci`
stopped, run this **once** in Bash. It makes one POST, saves the complete JSON
response outside the mount as a 0600 file, prints only its expiry and filename,
and atomically publishes the one-shot token as `secrets/hausnetz.token` (0600).
No token goes into argv or the Nix store. If a token file already exists, this
command refuses to replace it; retire an expired token explicitly first.

```bash
(
  set +x
  set -euo pipefail
  umask 077
  set +a
  unset GH_TOKEN
  source "$HOME/.inspr/secrets/agents/GH_TOKEN.env"
  [ -n "${GH_TOKEN:-}" ]
  set +a
  export -n GH_TOKEN
  ci_state="$HOME/.local/state/ci-vm"
  install -d -m 0700 "$ci_state" "$ci_state/secrets"
  [ ! -e "$ci_state/secrets/hausnetz.token" ]
  [ ! -L "$ci_state/secrets/hausnetz.token" ]
  ci_response=$(mktemp "$ci_state/hausnetz-registration.XXXXXXXX")
  chmod 0600 "$ci_response"
  printf 'header = "Authorization: Bearer %s"\n' "$GH_TOKEN" |
    curl -q --config - --request POST --fail --silent --show-error \
      --max-time 30 --proto '=https' \
      --header 'Accept: application/vnd.github+json' \
      --header 'X-GitHub-Api-Version: 2022-11-28' \
      --output "$ci_response" \
      https://api.github.com/repos/inspr-at/hausnetz/actions/runners/registration-token
  unset GH_TOKEN
  jq -er '.expires_at | select(type == "string" and length > 0)' "$ci_response"
  ci_token_stage=$(mktemp "$ci_state/secrets/.hausnetz.token.XXXXXXXX")
  jq -er '.token | select(type == "string" and length > 0)' "$ci_response" >"$ci_token_stage"
  chmod 0600 "$ci_token_stage"
  mv "$ci_token_stage" "$ci_state/secrets/hausnetz.token"
  printf 'registration response retained at %s\n' "$ci_response"
)
```

Then run `ci-vm start` before the printed expiry. The root pre-start helper
reads that token only if `.runner` is absent, then runs `config.sh` as the
dedicated user with `ACTIONS_RUNNER_INPUT_URL`, `_TOKEN`, `_NAME`, `_LABELS`,
`_UNATTENDED`, `_REPLACE` and `_DISABLEUPDATE`. This mechanism was checked
against [the pinned runner's CommandSettings.cs](https://github.com/actions/runner/blob/v2.338.2/src/Runner.Listener/CommandSettings.cs)
(constructor, `GetArg`, `TestFlag`); the constructor registers TOKEN with its
secret masker and removes the input environment variables. The exchanged
runner credentials remain in the guest's private runner directory; the
registration token is never copied there.
Enrollment also refuses to proceed if a negative read test shows that the
runner user can read the mounted token.
The pinned runner's `env.sh` persists PATH and an explicit build-environment
allowlist; it does not persist any `ACTIONS_RUNNER_INPUT_*` variable.

Verify without printing credentials:

```bash
colima --profile ci ssh -- sudo systemctl is-active ci-runner-hausnetz.service
colima --profile ci ssh -- sudo -u ci-hausnetz test -f /var/lib/ci-runners/hausnetz/.runner
```

The host automatically uses `trash` on the mounted one-shot token once `.runner`
exists, including when a later service start fails. Confirm the runner name and
six labels in GitHub, then use `trash` on the retained response file. Enrollment persists across
boots; an already configured runner never rereads the registration token.
Switch hausnetz workflows in its owning repository, verify a green Mac run,
and retire the old agm2 runner in that repository's separate lane.

### Coordinator-only re-enrollment

Before minting a replacement token, remove the old `.runner` and `.credentials*`
from the guest runner directory. Otherwise registration is skipped and host
cleanup treats the new token as already consumed. Retire any expired host token
explicitly, then wait for current jobs to finish. Pause the loaded dispatcher
with `launchctl bootout "gui/$(id -u)/org.nix-community.home.ci-vm-dispatcher"`
(leave it unloaded if already paused), and keep it paused throughout reset and
enrollment. This prevents queued demand from opening the activation gate during
the provision-only window. Then run:

```bash
ci-vm stop
ci-vm start --provision-only
COLIMA_HOME="${XDG_CONFIG_HOME:-$HOME/.config}/colima" \
  LIMA_HOME="${XDG_CONFIG_HOME:-$HOME/.config}/colima/_lima" \
  colima --profile ci ssh -- sudo /usr/local/libexec/ci-vm/control reset-enrollment hausnetz
ci-vm stop
```

Require each command to succeed before continuing. The fresh provision-only
boot keeps the activation gate closed. `reset-enrollment` validates the repo ID,
freezes an active listener, refuses active or uncertain local work, stops its
unit, and moves only `.runner` / `.credentials*` to the printed root-only
0700 rollback directory under `/var/lib/ci-vm`. Workspaces and runner binaries
remain in place. It never contacts GitHub or reads credential contents.

Now use the enrollment snippet above to mint and publish a fresh token, then
run `ci-vm start` before expiry. Explicit start retries immediately despite an
earlier failure backoff. Readiness does not scan old registration diagnostics,
so the reset does not cost another failure cycle. After enrollment and runner
verification, resume dispatch with
`launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/org.nix-community.home.ci-vm-dispatcher.plist"`.
Changing repository, runner name or labels uses this same reviewed procedure.

Operation: `ci-vm`/`ci-vm tick` performs one poll; `ci-vm start` and `ci-vm stop`
are explicit operator overrides. Normal stop parses the guest's `worker-busy`
record, retains the VM and returns host exit 3, unless its local-only 60-minute
cap has expired. It does not expect guest exit 3 to survive Colima. `ci-vm stop --force`
skips drain for an explicit forced shutdown, including a stuck worker after the
cap. `ci-vm start --provision-only` boots and checks
provisioning/QoS/firewall without opening the runner activation gate, for
pre-enrollment inspection. `ci-vm prepare` only refreshes a stopped profile's
config. `ci-vm disable` sets `~/.local/state/ci-vm/disabled` and drains/stops
the VM, retaining active workers with exit 3 and retrying on each tick. The
flag blocks both automatic and explicit starts before any API polling.
`ci-vm enable` clears it; the next tick resumes normal dispatch. To uninstall
automatic dispatch, set `services.ciVm.enable =
false` through the reviewed Home Manager path and stop `ci` when its jobs
finish. Keep the VM disk/enrollment for rollback. No other profile is managed.

A manual diagnostic run in the guest is not a `Runner.Worker`, so idle shutdown
ignores it. To keep a running VM, write the current time to the acceptance lease.
It ends after 60 minutes. Then `ci` stops, at the latest after the normal
20 idle minutes, even if the manual run is still active. Renewing a lease before
it ends does not extend this, unless GitHub reported a job of this runner in the
meantime: the 60 minutes then start again.

```bash
date +%s >"$HOME/.local/state/ci-vm/acceptance-demand"
```

Exit 75 also reports dispatcher-lock contention (for example during another
boot or poll); retry the command after it finishes. A contended disable saves
the flag with drain pending; a contended enable leaves the flag set and must
be retried. The hausnetz-cd acceptance adapter maps any exit 75 from
`start --provision-only` to `heavy_lock_busy`, including dispatcher contention.
That adapter has been disabled since OPS-705. The shared exit code cannot
identify which lock was busy without a richer dispatcher result, so this
mapping remains unchanged.

### Shared heavy-CI lock (OPS-707)

The dispatcher and PAPP share `/Users/Shared/ci-locks/mbp2607-heavy.lock.d`
under **OPS-669 detail spec v1.1**. The first holder creates the parent with mode
1777; it is never deleted. `services.ciVm.heavyLockPath` bakes the path into
the helper at build time; the production CLI accepts no path override. Tests
invoke a separate fixture entry point. Atomic `mkdir` precedes every stopped-VM boot,
including operator start. An atomic `owner.json` write records the dispatcher
PID, then the validated Colima `ci` hostagent PID immediately after boot.
An already-running VM keeps a valid hostagent record unchanged. If a lock is
missing or still records a dead boot tick, the dispatcher reasserts its verified
live hostagent without breaking a foreign lock. The lock directory is 0755 and
the record is made 0644 before its atomic rename. A failed retain attempt logs
its cause and continues to the existing health checks and stop policy; release
still requires verified stopped status and no live hostagent.

Busy runs persist their first-seen time per run ID and attempt across the
60-second ticks. Waits reset when a run leaves the queue, acquires the lock or
is cancelled; a rerun gets its full wait. Run state older than seven days is
pruned. Cancellation applies only when **every queued job in the run requires
this host's own label** (`mbp2607`, case-insensitive), across all job pages.
Shared-selector and mixed shared/pinned runs only log and stay queued for the
other runner; mbp2607's heavy lock must not cancel their whole workflow. The
`.github/workflows/nightly.yml` wait is 45 minutes; `.github/workflows/nix.yml`
and all other workflows wait 10 minutes. At the limit, the dispatcher cancels
the run and comments with its URL and the holder/reason on the PR, or, for runs
without a PR, on the open issue titled `CI nightly: host busy / cancellations`
in the same repository (created once if absent). Only a confirmed HTTP 202
cancellation permits a comment. Definite HTTP 4xx failures are logged once as
`cancel_failed`, without a comment. Uncertain
cancellations retry on subsequent ticks, at most three times per run attempt,
then remain marked uncertain for operator inspection. Comment failures are
logged and retried up to three times. Confirmed outcomes prevent repeated
cancels and comments. An incomplete or failed demand scan never cancels runs.
The fixed issue number is cached and rechecked for open/unlocked status before
reuse. Closed, locked or deleted issues are replaced through title lookup.
Definite creation rejections permit retry; uncertain creation is reconciled by
title without repeating creation. If creation remains uncertain and no issue
exists, an operator must verify the repository and prior API outcome, then trash
only `heavy-issue-<owner>-<repo>.create-uncertain` in the dispatcher state directory
to permit another create. Each run still has at most three comment attempts.

The dispatcher App needs **Administration: read** to list repository runners,
**Actions: write** to inspect and cancel runs, and **Issues: write** for issue
creation and comments (including PR issue comments). Each token covers only
the requested repository and one permission. GETs request read access for
runners (Administration), runs and jobs (Actions), or issues (Issues). Only
run cancellation requests Actions write. Issue creation and comments request
Issues write.

A foreign lock is stale only when its PID is dead **and** its start is over
three hours old. Each owner field is parsed independently: UTC timestamps
accept fractional seconds and `Z` or `+00:00`; an absent or invalid URL is
shown as unknown without discarding the owner or PID. An unparseable start
uses the directory mtime. Only a truly missing record inside a readable
directory, or malformed but readable JSON, also uses the mtime. Permission
failures and other I/O errors on the record or directory mean busy with an
unknown owner, never stale; normal waits and cancellation still apply. An
invalid PID in a readable record is unknown, never evidence of death.
Across users, `kill -0` returning `EPERM` means the PID is alive; only a missing
process proves death. Cancellation comments include an inspection hint for
lock I/O failures or a `.blocked` marker, even when the holder is unknown.
Stale locks are atomically renamed to `.stale-<UTC>-<pid>` siblings and logged;
the coordinator trashes them later. A changed record detected after the stale
rename leaves a sibling `.blocked` marker that prevents further boots. The
coordinator must inspect both paths, restore any live holder and remove the
marker only after resolving ownership. Our own residue can be released sooner
only after verifying `ci` is stopped, no `ci` hostagent is present, and its
recorded PID is dead or reused. Never release while the VM or a hostagent
runs. Operator start uses `https://github.com/<configured-repo>/actions` for
its ownership URL. Stop `ci` before rolling out the lock protocol to an
already-running VM. Normal
idle/drain/failure/operator stops and failed boots release only our own holder
record, after verifying stopped status, by removing `owner.json` then the empty
lock directory. The parent remains.

Inspect the shared, value-free ownership record with:

```bash
cat /Users/Shared/ci-locks/mbp2607-heavy.lock.d/owner.json
```

Offline tests (Bash 5 is required by the test's false-pass guard):

```bash
nix-shell -p bash jq python3 coreutils --run 'bash tests/ci-vm-dispatcher-test.sh'
```

The test evaluates the actual module, executes guest helpers and the rendered
service start path in filesystem fixtures, and checks demand, pagination,
uptime caps, backoff, token retirement, deadlines and daemon-lock isolation.
The Colima stub preserves stdout and maps every nonzero exit to 1; mutants that
restore guest exit-code parsing at the drain or the worker check fail the status
protocol contract.
Mutants cover labels, timing, the runner path, nixbld KVM access, token isolation,
archive verification, the Colima home, and missing, restrictive or unapplied
user-namespace policy. CI runs it in
`.github/workflows/check.yml`. Live proof additionally requires the real cached
archive, `systemd-analyze verify`/`security`, a sandboxed KVM derivation, and a
Mac-loopback positive control alongside denied CI/nixbld connections and working
guest DNS. It does not require a registration token.
