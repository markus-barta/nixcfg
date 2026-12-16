# Tests

This directory contains tests for the nixcfg repository.

## Test Types in This Repository

### 1. NixOS VM Tests (Nix-based)

**Location:** `tests/*.nix`, `tests/common/`

These are NixOS integration tests that run in a VM using the NixOS test framework. Originally from pbek's repository for testing packages like QOwnNotes.

```bash
# Run a NixOS VM test
nix build .#checks.x86_64-linux.qownnotes
```

### 2. Host-Specific Tests (Shell scripts)

**Location:** `hosts/<hostname>/tests/`

Shell scripts that verify ongoing functionality a host must provide (DNS, DHCP, services, security). These are permanent tests that should pass after any rebuild.

Example: `hosts/hsb0/tests/T01-system-health.sh`

```bash
# Run host tests
bash hosts/hsb0/tests/T01-system-health.sh
```

### 3. General/Structural Tests (Shell scripts)

**Location:** `tests/T*.sh`

Shell scripts for repository-wide verification:

- Repository structure conventions
- Cross-host consistency
- Migration verification
- Security checks (no plain secrets, etc.)

```bash
# Run all general tests
for t in tests/T*.sh; do bash "$t"; done

# Verify explicit markus SSH route declarations while preserving mba defaults
bash tests/T04-markus-ssh-routes.sh
```

## HostDash runtime status (OPS-775)

csb0, csb1 and hsb8 enable the shared `hostdash-status.timer` writer, refreshing
container and configured systemd state every minute. Each board mounts
`/var/lib/hostdash-status:/srv/hostdash-status:ro` outside its immutable app root
and `/etc/hostdash-nginx.conf:/etc/nginx/conf.d/default.conf:ro`. The shared nginx
config serves board pages/assets and `/status/status.json` with `Cache-Control: no-store`;
board pages/assets also disable ETag and If-Modified-Since validation (OPS-784). csb0/csb1 retain
their existing board router and Zitadel authentication for this path.

hsb8 probes Home Assistant on loopback port 8123 and AdGuard on port 3000;
its manifest binds the cards to their unit/container evidence. csb1 probes
`pharosd` at `http://127.0.0.1:8088/healthz`. csb0 has no HTTP probes;
Traefik's API is container-local on both csb hosts and uses container evidence.

`bash tests/T52-hostdash-http-status.sh` checks the shared HTTP probe offline
with curl stubs and a small Nix string-escaping fixture (requires Bash 4+, jq,
Nix and a local `<nixpkgs/lib>`). It also checks the HTTP round's single delayed
recheck, timing limits, malformed responses and literal arguments using probe,
clock and sleep stubs, with must-fail controls for the retry and 10-second guard.
It does not build or evaluate a host configuration.
`tests/T05-hostdash-manifest.sh` checks the generated hsb8 manifest and its
csb1 mirror, but evaluates `nixosConfigurations`; leave it to target-host/CI
validation when only cheap local checks are authorized. Live timer freshness,
HTTP serving and authentication still require post-deployment checks.

## Agentd Codex wrapper (T133 / OPS-778)

Run `bash tests/T133-agentd-codex.sh` with Bash 5, Python 3, GNU coreutils
first in PATH and the locked `nixpkgs` source already cached. Offline evaluation
checks wrapper text, versioned naming, Codex/guard input sensitivity,
shadow input names against evaluated launcher names, agentd exclusion from shadow
paths, unchanged shadow derivations across the option toggle, unrelated-setting stability,
parent-guard dependency, host isolation and absence from the profile PATH. The real
writeTextFile builder runs in a temporary directory; a fake Codex proves guard
environment and argument forwarding. Mutants remove exec or the prefix, install
the package on PATH, add agentd to the shadow paths, or enable another host.
No downloads, host activation,
privileged profile changes or real Codex execution occur.

## Grok native package (T132 / OPS-796)

Run `bash tests/T132-grok-native.sh` with Bash 5, Python 3, GNU coreutils first
in PATH and the locked `nixpkgs` source already cached. The runner uses its own
Bash for package phases. Tests check the pinned package contract, overlay and
Apple Silicon package entry, host isolation and unchanged browser guard. Phase
fixtures verify digest rejection and the agentd discovery layout in temporary
directories; mutants must fail for their specific hash, layout or host violation.
No host activation, build, network access, or native binary execution occurs.

## Aeon MCP registration (T131 / OPS-794)

Run `bash tests/T131-aeon-mcp.sh` with Bash 5, Python 3.11+ and the locked
`nixpkgs` source already cached. The runner uses its own Bash for the evaluated
activation. Tests run offline in temporary homes with fake Claude/Codex CLIs.
Codex fixtures drop unrelated empty lists on add and remove; ownership checks
ignore recursively empty lists/dicts only for unrelated Codex entries. Real
value changes, removed entries, added keys, and edits to Aeon's own entry remain
guarded; Claude comparisons remain exact. Tests also cover fixed updater-disable
environment values, the home working directory, process-group cleanup on timeout
and exceptional waits, and mutants removing or broadening these protections.
No host activation, build, network access, or real client config writes occur.

## AEON operator Mac kernel (T129 / OPS-737)

```bash
nice -n 10 bash tests/T129-aeon-operator-mac.sh
```

Requires Python 3, Nix, and the exact `nixpkgs` and `inspr-modules` sources
from `flake.lock` already cached. Runs offline scoped module evaluation with
inert Home Manager/package surfaces, then executes the evaluated marker
writers in a temporary home. It compares default/explicit OFF against the
previous file set and activation, checks the enabled two-source inventory,
compares payload bytes, preserves personal text, verifies idempotency and the
disable rewrite, and rejects six source mutants. It checks that Claude imports
run after Home Manager's `linkGeneration` step and that either missing or broken
kernel link leaves CLAUDE.md unchanged with a warning. It performs no host build,
switch, or network access.

The option `inspr.aeonOperatorMac.enable` defaults to false and is enabled
nowhere. A later opt-in requires a clean committed flake before switching.
The Claude import writer runs only after both kernel files are present; a
missing file preserves the existing CLAUDE.md block and prints a warning.
Disabling removes the account marker, inventory, and two kernel links through
Home Manager and restores Claude's upstream inline marker writer. Codex, Pi,
and Grok retain their existing payloads; no composite files enter the inventory.

## hausnetz continuous delivery (T125 / OPS-705)

```bash
bash tests/T125-hausnetz-cd.sh
```

Offline executor/orchestrator transactions use fixture Git repositories and
PATH fakes for SSH, systemd, Nix, HTTP, switching and notifications. No network,
NixOS evaluation/build or fleet access. Each core safety contract also runs
against a guard-removal mutant that must fail. This `T*.sh` entry is included
by the general runner above. With no argument it runs every phase. CI splits
it across four transaction jobs, one mutant job and one cheap coverage job.
Each has a 25-minute timeout and retains the pin-only success path:

```bash
bash tests/T125-hausnetz-cd.sh transactions-1  # shard 1, adapter, deploy lock, Nix checks
bash tests/T125-hausnetz-cd.sh transactions-2  # shard 2 (also transactions-3 and transactions-4)
bash tests/T125-hausnetz-cd.sh mutants         # adapter mutants, pooled mutants, controls
bash tests/T125-hausnetz-cd.sh coverage        # no Nix setup, independent of shard runs
```

On full CI the always-run `Pharos fleet release compatibility` check requires
`pharos-hausnetz-cd-transactions-1` through `-4`,
`pharos-hausnetz-cd-mutants` and `pharos-hausnetz-cd-coverage` plus all four
contract shards to succeed. The aggregate tests every terminal-result combination
for those ten jobs. The classifier and JoeDesk contracts must also succeed.

Transaction assignment is SHA256 of the fully qualified class/method name
modulo four (one-based); discovery includes every local unittest class. Each
shard runs sequentially in one Python process. Coverage compares their union
with an independent unittest inventory, rejects missing and duplicated cases,
and checks assignment across discovery orders, hash seeds and processes. New
cases inherit the same rule. The coverage job runs without waiting for shards.
The local `transactions` mode still runs all transaction phases. CI sizing
uses a conservative 2.5x local wall-time projection, targeting at most six
minutes locally (15 minutes projected), plus checkout and Nix/cache setup.
These jobs need no private inputs: their only real Nix evaluation is a local
expression with stubbed inputs, guarded by T113's standalone-job checks.

Transaction cases stay sequential. Transaction mutants run in a pool of four
workers, each with its own temporary source tree and subprocess. Mutants whose
target is listed in `TIMING_WINDOW_TARGETS` run sequentially after the pool:
these tests use short deadlines or process-handshake windows that CPU contention
could otherwise turn into false kills. The same failure handling applies to
both groups; the final count includes every selected case exactly once.

Pooled output stays in case order; survivors, invalid runs, worker exceptions
and the `MUTANT_TIMEOUT_SECONDS = 120` subprocess cap fail the suite. The 14
adapter mutants stay sequential with their existing 20-second cap. T125 injects
surviving, crashing, timed-out and invalid
controls at `check_mutant` through the real `--mutants` CLI dispatcher. The timeout
control checks the production `timeout=120` argument before exercising a real
subprocess with a short fixture cap. A separate must-fail test proves that
removing or raising the production cap fails that check. Each adapter and
transaction mutant prints elapsed seconds in its killed line; T125 also prints
every phase duration.

Child-lifecycle fixtures check the actual cancellation outcome: success must
stop the descendant group and clear ownership; denied cleanup must retain the
exact ownership record even if the group exits just afterward. This avoids
racing a second liveness probe against asynchronous process termination.

## CI guest cgroup delegation (T126 / OPS-719)

```bash
bash tests/T126-ci-vm-cgroup-delegation.sh
```

Offline text check of `modules/ci-vm/files/provision.sh`: the guest's
nix-daemon drop-in resets the stock `Delegate=yes` and delegates only cpu, io,
memory and pids (no cpuset in `/system.slice`, which hausnetz's nightly host
sampler refuses), and Nix is not configured to use cgroups. The Delegate lines
must be exactly the reset and that list, inside `[Service]`. Seven
guard-removal mutants must fail.

## Retired csb1 HAUSV runner (T123 / OPS-678)

```bash
bash tests/T123-csb1-hausv-runner.sh
```

Evaluates the complete csb1 configuration offline without building. It asserts
that the `csb1-hausv` runner entry, its systemd unit and its retired GHCR pull
credential are absent. In-memory mutations must fail at their respective
assertions. CI runs this gate in the csb1 evaluation job. Run from a clean
commit because the deployment evidence requires a Git revision.

## Aqara nightlight (T117 / OPS-496)

```bash
python3 -B tests/test_aqara_nightlight.py
node --test tests/test_aqara_nightlight_ui.cjs
nix shell nixpkgs#bash -c bash tests/T117-aqara-nightlight.sh
```

T117 requires Python 3, Node 18+ and Bash 5. It runs both offline suites,
parses the service module, then evaluates the scoped unit and full hsb1
configuration without building. The Python suite covers the actual HTTP
parser, network/header guards, private atomic preset storage, restart and
concurrent writers, the packaged page/CSP, and existing counter/miio behavior.
The Node suite executes the shipped page script with a minimal DOM, mocked
fetch and controlled time, including holds, release-only brightness, stale
replies, 403 handling and save/reset/Undo. It opens no browser or sockets;
Tick's rendered-page checks remain a separate design gate.

- `T134-farbspiel.sh` (OPS-805/OPS-814/OPS-890): retained v1.1 producer/page/fake regressions cover fake clock/MQTT, `now.sent`, timing, retries, persistence, HTTP guards, ordered POSTs and bundle tripwires. They do not certify upstream v2. Production checks cover the immutable lightycon rev/hash, sibling `library.py` packaging, pinned page/scene/checker, three hash/build flags, exact network/topic/broker/state environment, v3 unset, StateDirectory and scoped/full unit hardening/LoadCredential. The config build constructs the real v3 Runtime offline, checks LAN/loopback acceptance and foreign Host/peer refusal through its production boundary using the unit's allow-lists, and imports a v1.1 settings seed with a fractional timestamp without saving or starting the Runtime. Set `FARBSPIEL_TEST_LIGHTYCON_SOURCE` to the pinned extraction under `/tmp`, Python's temporary directory or `/nix/store` (after resolving symlinks) to run that same proof locally; other locations are refused. The local VM fixture-builder proof skips with a reason if the source or Paho MQTT is missing from that Python environment; CI sets `FARBSPIEL_REQUIRE_VM_FIXTURE=1` to make either omission fail. Optional `FARBSPIEL_TEST_LIGHTYCON_OLD_SOURCE` demonstrates the previous source's LAN refusal. The Hue proof checks bridge-only unpaired status, 11 refused mutants and 60 mock seconds of pairing-only scheduling without bridge requests or scheduler diagnostics. Optional `FARBSPIEL_TEST_LIGHTYCON_HUE_NEGATIVE_SOURCE` selects `eb767e7` to prove its missing-binding refusal independently. The orientation proof (OPS-979) executes the declared one-shot staging and actual pinned Nanoleaf CLI with the upstream in-process fake: 20 mock seconds, on/off restoration, lock/HA-route/listed/unpaired refusals, foreign-change preservation and unconfirmed restoration. It stages only 0600 config, uses stored direct authority, forbids sockets, preserves private state custody and never sets orientation confirmation. The same pinned-source CI step runs both operator proofs. Local checks retain the HA/Sky absent/present staging matrix and synthetic recipient contracts (OPS-967). The scoped fixture selects upstream example rows by ID. `--local-only` skips evaluation; `--module-only` skips the full flake. Requires Bash 5, Python 3 and Node. CI requires the legacy page and loopback smoke, builds the production scene, producer and page, and verifies the packaged v2 sibling import. NixOS evaluation/build modes are CI/Linux-only; macOS workers use parsing and `--local-only`.
- `bash tests/farbspiel-v3-vm.sh` (OPS-890/OPS-958/OPS-971): hosted x86_64 Linux/KVM only. After the four migration/MQTT cases, stop the idle producer and start each declared manual one-shot through systemd. The HA checker must pass read/apply/three-second hold/restore with independent fake readbacks; orientation must refuse `not-direct` and the unpaired Hue readout must refuse `not-paired`. Include the panel readout when declared. VM-only pre/post hooks report actual unit UID/GID, custody metadata and the pinned parser's configuration field/check without changing production scripts or sandboxes. Preserve CLI JSON, exit status, journals and HA evidence in copied guest artifacts, including on assertion failures; restart the producer and check its v2 seed and idle baseline after every one-shot. A configuration refusal fails the VM. Local driver tests prove failure evidence and restart handling; they do not prove systemd behaviour.
- `python3 -B tests/test_hsb1_lights_fake.py -v` (OPS-815): stdlib-only real-handler fakes, real worker/clock, queued failures and delays, streaming cuts, call capture, literal HTTP contract with temporary service mutants, network tripwires and process lifecycle; shares T134's CI job, where `HSB1_LIGHTS_REQUIRE_LOOPBACK=1` forbids socket skips. [Usage/control protocol](../hosts/hsb1/docs/SMARTHOME.md#offline-light-service-fakes-ops-815).

## Traefik API containment (T103 / OPS-365)

Traefik API is not served on public entrypoints. `T103-traefik-api-auth.py`
evaluates every Compose spec and checks Docker labels, `dynamic.yml`, and
rendered file-provider fragments. An `api@internal` router must explicitly use
entrypoints bound to `127.0.0.1`; their ports and 8080 must have no Docker
publication. Static, CLI and environment settings cannot enable `api.insecure`.
The dashboard stays disabled, and Traefik retains its container network namespace.

The csb0/csb1 operator route is `traefik-api-local` on container loopback
`127.0.0.1:8099`, reachable through `docker exec`. HostDash excludes API and
dashboard paths. Its remaining exact SSO chain, backend address and shared
network are checked, each with rejection mutations. Additional mutations
exercise public, unknown, omitted and mixed entrypoints in every provider,
non-loopback binds, short/long/ranged publications and insecure overrides.

```bash
# Offline, including equivalence to the pre-change revision:
python3 tests/T103-traefik-api-auth.py --compare-ref 68ae6846
# OPS only, after switching both hosts, before rotation:
python3 tests/T103-traefik-api-auth.py --live
```

Requires Nix, Python, Ruby/Psych, yq and the pinned public doctrine Git objects
(`git submodule update --init doctrine` if unavailable). Synthetic renderer
fixtures use a dummy token and the exact routing compiler pinned in
`flake.lock`; no secret files are read and nothing is built. CI runs offline.
An offline worktree can instead pass `--routing-source /nix/store/...-source`;
the test verifies that complete source's NAR hash against `flake.lock` before use.
Equivalence permits only API-router label removal, HostDash API/dashboard path
exclusions, and the loopback entrypoint/router; OPS separately proves the
NixOS drvPath/nix-diff A/B.

Live mode sends anonymous **and synthetic-cookie** GET/HEAD requests to
`/api/rawdata`, `/api/version`, `/api/http/routers` and `/dashboard/` on both
public hosts. Only **404**, 401 or 403 pass. A 200, 302 (including SSO), 000
or any other status fails. It prints request identities and statuses only,
never reads bodies or response headers, and never follows redirects or uses
real cookies. The offline fixtures prove all 32 probes and rejection statuses.
See the csb1 runbook for containment-first rotation and inode/recreate details.

## Cloudflare edge pin probe (T58 / NIX-526)

Run the offline retry tests and the live pin comparison with the same Python
environment used by CI:

```bash
nix-shell -p 'python3.withPackages (ps: [ ps.pyyaml ])' \
  --run 'python3 tests/test_inspr_auth_edge_fetch.py -v && tests/T58-inspr-auth-edge.py --online'
```

Each Cloudflare IP-list fetch allows three attempts, with 1- and 2-second
backoffs and the existing 10-second request timeout. Connection failures,
timeouts, truncated reads, HTTP 429 and HTTP 5xx are retried with a diagnostic.
Other HTTP errors (including 401/403), TLS errors and pin mismatches fail
immediately. Exhausted retries still fail the gate. The offline tests inject
failures and replace sleep, so they need neither network access nor delays.
This gate never changes the reviewed ranges or their hashes.

## JoeDesk board pin PRs

`scripts/joedesk-pin.py` requires exactly the seven regular-file modifications
listed in `PIN_FILES`, both from the merge base to the PR head and from the base
to the tested merge commit. The shared flake files may only move the JoeDesk
input. Missing history, mixed changes and non-PR events select full CI.

On a match, the eval matrix selects only the csb0 system toplevel. The
`joedesk-contracts` job runs the same seven checks on both paths, including
both T100 suites. The Pharos gate accepts only ten deliberate fleet skips
alongside successful classification and JoeDesk contracts. The Farbspiel gate
also checks the skip. Janus and Aeon jobs skip at job level. Formatting and
CodeQL remain independent.

```bash
python3 -B -m unittest discover -s tests -p 'test_joedesk_pin.py' -v
```

## Aeon pin CI fast lane (NIX-591)

`.github/workflows/check.yml` keeps the Pharos job reporting on every run. It
also omits expensive shard steps when the complete merge-base-to-head diff replaces
exactly the Aeon `image` line in `hosts/csb1/docker/compose-spec.nix`. Both lines
must contain an Aeon calendar version and immutable SHA256 digest. Any additional
line, file, service change, or mode change runs the full suite. Pin automation
must leave the separate release header comment unchanged to qualify.

The independent `aeon-pin-gate` job reports on every run. Exact pin replacements must
resolve on public GHCR by both tag and digest, with matching manifest bytes and
digest headers, and their release tag's commit must be reachable from paimos
`main`. Other changes report `not_applicable`. Attestation verification remains
deferred to AEON-407; it is not claimed by this gate. The repository's required
checks must include `aeon-pin-gate` when the workflow change lands.

PRs use the checked-out merge commit; merge queues use the whole group against
`merge_group.base_sha`; pushes use `before`. Manual dispatch without a base runs
the full suite. Pin runs log `pharos_fast_lane=pin_only tests_ran=0`.

Portable fixtures need Python, Git, and Ruby/Psych, without NixOS or live services:

```bash
python3 -m unittest discover -s tests -p 'test_aeon_pin_gate.py' -v
```

## Pharos shared public Nix cache (OPS-453)

The four contract shards, four hausnetz transaction jobs and dedicated mutant
job use `.github/actions/pharos-nix` immediately after
diff classification. It installs Nix without downloading a mutable channel,
restores one shared store snapshot, verifies the public nixpkgs source against
`flake.lock`'s NAR hash, and sets `NIX_PATH` to that same source for `nix-shell`.
The cache key includes OS, architecture, `flake.lock`, the action and its helper.
An exact miss or failed restore downloads the public tool set normally,
including when a corrupt exact-key entry reports a hit before failing. The
snapshot key is independent of restore outputs, which may be absent on failure.
Cache hits never skip contract tests. No prepare job serializes the shards.

The Python helper prints validated single-line `KEY=value` records on stdout;
the action's shell appends them to `GITHUB_ENV`. Python never opens an
environment-supplied output path, and newline-bearing values are rejected.

Only shard 1 writes the cache, synchronously **before any contract test or
private input access**. The restore-only/save-only actions have no post-job
save. This boundary matters: T38 subsequently puts a private source in that
runner's store. Never move the snapshot after tests or replace it with an
action that saves the final store. The other contract jobs restore the same public
snapshot without competing uploads. Existing private-key cleanup, exact
pin-only classification and T33's exactly-once guard remain in place (one
invocation per T125 CI mode in its dedicated job). The
always-run aggregate requires all ten contract jobs to succeed, including the
independent coverage job (which needs no Nix setup).

The brief supplies a 19.9 runner-minute baseline and a 23% M1 increase:

| Quantity (unrounded runner time)            |               Minutes |
| ------------------------------------------- | --------------------: |
| M1 estimate: `19.9 * 1.23`                  |                24.477 |
| Budget: `19.9 * 1.15`                       |                22.885 |
| Required net saving across four shards      | 1.592 (95.52 seconds) |
| Illustrative 30-second net saving per shard |      22.477 (+12.95%) |

The target therefore needs **23.88 seconds saved per shard**, after restore
overhead. Reusing public sources/tools and removing the second nixpkgs tree
targets that repeated work. The 30-second example is a projection, not a
measurement. A first cache miss still pays public downloads plus one upload;
both cold and warm runs need validation, including the approximately five-minute
shard ceiling. Recent GitHub run access and the Nix daemon were unavailable in
the implementation sandbox, so this change does not claim a measured improvement
or a real cache restore/save validation.

For each representative full-suite PR run, collect `gh run view <run-id>
--json jobs`, retaining job/step start and completion timestamps. Separate
checkout/classification, Nix installation, public cache/input/tool setup,
contracts and job cleanup. Earlier runs download inputs and tool closures
inside contract steps, so step timestamps alone cannot separate fetch/build
time from assertions; inspect their logs before attributing those seconds.
Composite setup substep timings likewise require the logs; the helper emits
`pharos_public_input_seconds`, and cache misses emit `pharos_public_tools_seconds`.
Compare sums of
shard plus aggregator durations and the longest shard over several cold/warm
runs; use the same job population as the supplied baseline.

Portable cache-boundary and pin/hash failure fixtures run in `aeon-pin-gate`:

```bash
python3 -m unittest discover -s tests -p 'test_pharos_ci.py' -v
bash tests/T33-bash-version-guards.sh # Bash 5, plus Ruby/Psych
```

## Test Philosophy

### When Tests Live Where

| Test Type              | Location                  | Purpose                            |
| ---------------------- | ------------------------- | ---------------------------------- |
| **NixOS VM tests**     | `tests/*.nix`             | Package/integration testing in VMs |
| **Host-specific**      | `hosts/<hostname>/tests/` | Ongoing functionality verification |
| **General/structural** | `tests/T*.sh`             | Repository-wide checks             |
| **PM task-specific**   | PPM issue AC / comments   | One-time verification for changes  |

### PM Task Test Requirements

Every tracked PM task that moves to `done` in PPM **should** have:

| Test Type          | Description                                          | Required |
| ------------------ | ---------------------------------------------------- | -------- |
| **Manual Test**    | Human verification steps documented in the PPM issue | ✅ Yes   |
| **Automated Test** | Script that can verify the change                    | ✅ Yes   |

## Shell Test Naming Convention

```
T##-descriptive-name.sh
```

Examples:

- `T01-repo-structure.sh` — Verify expected folder structure
- `T02-no-plain-secrets.sh` — Ensure no unencrypted secrets in repo
- `T03-hostname-consistency.sh` — Check old hostnames aren't referenced
- `T48-paimos-delivery-stage.sh` — NIX-584: classic Paimos container/delivery retired; Aeon redirects remain
- `T56-paimos-agentd-home-manager.sh` — NIX-584: classic paimos-cli/agentd retired; aeon-agentd remains
- `test_aeon_agentd.py` — Opt-in Aeon HM service, pinned upstream argv, no classic agentd, private-file metadata and isolated state
- `T71-pharos-flow-host.sh` — csb1 Pharos Flow host config contract (NIX-442)
- `T74-public-routing-consumer.sh` — published routing-edge pin + active csb1 consumer, Traefik 3.7.20 under allowUnpinnedTraefik (NIX-447, OPS-1077)
- `T75-csb1-traefik-3713-isolated.sh` — csb1 Traefik 3.7.20 digest pin (OPS-1077; file name kept) + isolated provider/plugin/redirect proof (NIX-448)
- `T76-janus-flow-host.sh` — csb1 Janus Flow host config contract (NIX-481)
- `test_janus_flow_private_files.py` — synthetic private-file validation, unchanged-byte inode retention and atomic credential rotation (NIX-574)
- `janus_flow_mount_ci.py` — hosted-Linux-only nested read-only Docker mounts using a locally built scratch probe; never run this on a production host (NIX-574)
- `T85-cursor-agent-package.sh` — pinned Cursor CLI package, its consumers, the `update-ai-clis` bump step and manual review reports with short region-path diff headers (NIX-514, NIX-525, NIX-527)
- `T86-update-cursor-agent-safety.sh` — offline Cursor CLI update lock and unsupported-host safety (NIX-519)
- `T87-ir-bridge-watch.sh` — hsb1 IR bridge witness wiring + unit/engine tests, and the bridge's send/stale-event/SIGTERM contracts (OPS-223, OPS-224, OPS-225)
- `T88-model-role-lint.sh` — agent-instruction surfaces name roles, never models; runs the pinned doctrine's `model-role-doctrine.sh --lint` (NIX-568)
- `T89-tm-watch.sh` — hsb1 Time Machine: Samba `max size` ≤ refquota pairing, 7-day sanoid, tm-watch witness wiring + unit/engine tests (OPS-226)
- `T90-aeon-remote-guard.sh` — mbp2606 mba remote-test admission: hold, policy freshness and decimal load checks under GNU awk (matching the Nix wrapper), actual local pushes through an executable symlink hook, and Home Manager wiring eval (OPS-300)
- `T90-nix-gc-home-manager.sh` — macOS standalone Home Manager: weekly dead-paths-only Nix GC (Sunday 04:00) plus a 30 min low-space guard exist on exactly one account per Mac, the one owning the console session (markus@mbp2607, ci@mbp2606), none elsewhere; eval-only, no GC runs (NIX-603)
- `T92-headscale-policy.sh` — csb0 headscale 0.29 ACL: stage 1 is allow-all and referenced; stage 2 keeps markus@ and gerhard@ on `*:*` and limits amy@ to tcp 100.64.0.6:8470 (OPS-266)
- `T84-pi-inspr-kernel.sh` — Pi global AGENTS.md via inspr.agent-kernel (NIX-508)
- `T95-aeon-review-app.sh` — OPS-269: evaluated AEON review App environment, private mounts, agenix metadata and synthetic atomic credential rotation; Bash 5 and coreutils, no NixOS build or real secret reads

## Janus Flow private-file lifecycle (NIX-574)

Janus Flow activation remains off until the separately provisioned encrypted
projection credential and `markus ++ csb1` recipient declaration are added and
reviewed together with the activation change. A missing ciphertext revision
rejects activation. The root-only agenix generation is copied after the `agenix`
activation anchor into a root-owned 0700 parent, with the mounted file owned by
100:101 and mode 0400. Equal bytes preserve the inode; changed ciphertext changes
the Compose revision and recreates Janus for a new key inode. The publisher
creates an empty protected child target before the read-only mounts; Janus
rejects the empty file if its credential overlay is absent.

The publisher admits only the csb1 agenix source, stable credential destination,
and Janus mount placeholder declared by this deployment. Its CLI refuses other
paths before file access. Imported tests must explicitly use a helper-created
`FixtureScope`; traversal, other temporary roots and symlink ancestors are
refused. The test scope is unavailable through the production CLI.

The CI mount job uses only `A`/`B` fixtures in a new scratch image, with no network,
real credentials, service access, or production containers. It builds and reads
only `tests/fixtures/janus-mount-probe` in its checkout, with no probe-path option.
Local portable tests
use `PYTHONDONTWRITEBYTECODE=1 python3 tests/test_janus_flow_private_files.py`.
After approved live activation, verify metadata and a fresh uncached Flow
projection: Janus can retain a projection until the next ten-minute boundary.
Rollback disables `hosts/csb1/janus-flow-host.nix`'s `active` selector and uses the
normal checked switch; it does not remove any existing operator role or secret.

## Writing Shell Tests

### Template

```bash
#!/usr/bin/env bash
# T##-test-name.sh
# Description: What this test verifies
# Related PPM issue: NIX-123 (if applicable)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

PASSED=0
FAILED=0

pass() {
    echo -e "${GREEN}✓${NC} $1"
    ((PASSED++))
}

fail() {
    echo -e "${RED}✗${NC} $1"
    ((FAILED++))
}

warn() {
    echo -e "${YELLOW}⚠${NC} $1"
}

# ============================================================================
# TESTS
# ============================================================================

echo "=== T##: Test Name ==="
echo ""

# Test 1: Description
if [[ some_condition ]]; then
    pass "Test 1 passed"
else
    fail "Test 1 failed: reason"
fi

# ============================================================================
# SUMMARY
# ============================================================================

echo ""
echo "=== Summary ==="
echo -e "Passed: ${GREEN}${PASSED}${NC}"
echo -e "Failed: ${RED}${FAILED}${NC}"

if [[ $FAILED -gt 0 ]]; then
    exit 1
fi
```

## Running Tests

```bash
# Run all shell tests
for t in tests/T*.sh; do bash "$t"; done

# Run specific shell test
bash tests/T01-repo-structure.sh

# Run host-specific tests
bash hosts/hsb0/tests/T01-system-health.sh

# Run NixOS VM test
nix build .#checks.x86_64-linux.qownnotes
```

## Related Documentation

- `paimos` / PPM (`pm.barta.cm`) — How tests fit into the review process
- [hsb0 Tests](../hosts/hsb0/tests/) — Example host-specific test suite

## StaSysMo v2 (T91 / NIX-604)

```sh
nix-shell tests/stasysmo-shell.nix --run 'bash tests/T91-stasysmo.sh'
nix-shell tests/stasysmo-shell.nix --run 'bash tests/T91-stasysmo.sh --benchmark'
```

The shell uses the hosts' pinned nixpkgs. Tests use private HOME/snapshot/git/proc
fixtures and a controlling fish PTY rendered by pyte. They assert all eleven
requested widths, directory visibility, monotonic removals, rail priority,
powerline cell colours, glyph widths, hostile files and fallback behaviour.
The Linux collector test checks atomic generations and one child per tick;
the Darwin test compiles the native sampler and checks real output on macOS.
The check workflow runs both the Linux suite and a native macOS job. Local
sandbox API denials are explicit skips, never reported as runtime proof.

### Shared CI VM and mbp2607 identity (OPS-871)

`tests/mbp2607-ci-vm-eval.nix` covers both `markus@mbp2607` and `ci@mbp2606`
identities, modes, default VM caps, custom sizing (minimum 16 GiB), labels,
per-user paths and automatic aeon-builder CLI wiring. Run:

```bash
nix-instantiate --readonly-mode --eval --strict --json --arg root "$PWD" tests/mbp2607-ci-vm-eval.nix
bash tests/ci-vm-dispatcher-test.sh # Bash 5 + GNU coreutils on macOS
python3 -B tests/ci-vm-host-test.py # Python >= 3.11
bash tests/T126-ci-vm-cgroup-delegation.sh
```

OPS-911 tests the dispatcher with fake OpenSSL and curl. The suite checks
the JWT claims, per-request repository and permission scope, authorization via
stdin, and the absence of tokens in arguments, logs and state. A group- or
world-readable key must fail before signing. Neither an unsafe key nor a failed
mint may trigger workstation credential fallback. The module checks cover
enabled and disabled App authentication and missing App IDs.

OPS-1020 extends the existing module gate with the exact two-directory,
read-only mount list, the 15-second user launchd sampler, public directory
permissions, custom XDG state paths and disabled-module behavior. The host
fixtures exercise the production sampler with stubbed `os.getloadavg()` and
`sysctl`/`pmset` output: exact v1 keys and numeric/null types, synthetic tabbed
pmset input, a captured Apple Silicon absence fixture and a synthetic variant,
timestamp-prefixed line rejection, the explicit subprocess
environment, timestamps after commands, atomic replacement and private-umask
permissions. They check that thermal-command failures (including decode errors)
publish load with null thermal fields, while load, CPU-count or publication
failures retain the old sample. Publication failure injection reaches the
temporary file's descriptor and verifies cleanup. They also cover
symlink/non-directory/foreign-owner rejection, private
persisted status that logs only failure/reason/recovery transitions, and real
subprocess SIGTERM cleanup. They never sample the Mac. Evaluation forces helper
paths for custom XDG and second-host configurations, rejects private-tree path
aliases containing `//`, `.` or `..`, and requires isolated Python execution.
Dispatcher fixtures execute activation and prepare/start refusal cases against
disposable paths. The guest unit-text test checks namespace directives only;
live mount readability still requires the live guest proof.

The full module gate runs read-only without Nix daemon access. For only the
identity/provisioning subset:

```bash
nix-instantiate --eval --strict --json --arg root "$PWD" \
  --arg identityOnly true tests/mbp2607-ci-vm-eval.nix
```

Run all runtime/guest fixtures while explicitly skipping the full module
gate and its mutation tests with `CI_VM_TEST_IDENTITY_ONLY=1 bash
tests/ci-vm-dispatcher-test.sh`. Use Bash 5 and GNU coreutils on macOS, as in the
`nix-shell` invocation in the host README. The runtime fixtures cover both modes,
the persistent disabled flag and drain, real aeon-builder mode checks, and
shared-only/mixed/paginated queued-job labels. `python3 -B
tests/test_aeon_builder.py` also tests reverse admission with a live colima-ci
PID, unknown Colima status, `--force`, and contention on the dispatcher lock.

Compare actual CLI derivation outPath/drvPath, both helper paths, dispatcher
source path, colima.yaml and repositories JSON outPaths, plus launchd and
activation settings, against the task's main baseline with identical nixpkgs:

```bash
ci_baseline=$(mktemp -d /tmp/ops871-main.XXXXXXXX)
git archive b7dc9ac9 hosts/mbp2607/ci-vm.nix hosts/mbp2607/files/ci-vm |
  tar -x -C "$ci_baseline"
nix-instantiate --readonly-mode --eval --strict --json --arg root "$PWD" \
  --arg baselineRoot "$ci_baseline" tests/ci-vm-compat-eval.nix
trash "$ci_baseline"
```

The default comparison asserts strict equality and prints both snapshots.
OPS-871 round 2 changes the shared dispatcher and host-helper bytes for the
runtime switch and host-pinned cancellation, so strict identity is expected to
fail. To check the unchanged configuration with those reviewed runtime changes,
add `--arg allowRuntimeChanges true`: it requires `configurationEqual = true`
and still reports `equal = false`. Only CLI package identity, dispatcher and
host-helper references, and the launchd executable path may differ; Colima,
provisioning, repositories, heavy-lock helper/path, all other wrapper bytes,
activation and remaining launchd settings must compare equal.
OPS-871 round 4 also changes guest drain control and runs listener sessions
once, with clean-exit restarts gated by `/run/ci-vm-draining`. Add
`--arg allowDrainChanges true` alongside `allowRuntimeChanges`: only that
helper's exact bytes and the three unit directives (once environment, restart
policy and drain condition) are normalized back to the baseline for comparison,
plus the resulting Colima config reference.
All other Colima/provisioning bytes still have to match; actual config and CLI
identities remain in both snapshots. Without this explicit flag, the old
configuration comparison must reject the drain change.
OPS-1020 intentionally adds a host-load mount, agent and activation directory;
this historical equality gate must reject those changes even with both flags.
Use the module gate above for the current host-load contract.
It uses real nixpkgs derivations without building them, with a minimal Home
Manager option harness fixed to `/Users/markus` (the actual `markus@mbp2607`
config; this host has no `mba@mbp2607` output). The dispatcher is rendered with
`writeText "dispatcher.sh"`, preserving the basename expected by consumers
while allowing read-only evaluation without materializing its source.
Its dependent store paths change alongside the approved runtime changes.
The shell suite also forces `--readonly-mode` for the full module gate and its
mutation tests.
For complete Home Manager evaluation, including new untracked module files
before the coordinator stages them, use a `path:` input explicitly:

```bash
nix eval --offline --impure --json --expr 'let f = builtins.getFlake ("path:" + toString ./.); in builtins.mapAttrs (_: h: { package = h.config.services.ciVm.package.outPath; launchd = h.config.launchd.agents.ci-vm-dispatcher; colima = h.config.home.file.".config/ci-vm/colima.yaml".source.outPath; repositories = h.config.home.file.".config/ci-vm/repositories.json".source.outPath; }) { inherit (f.homeConfigurations) "markus@mbp2607" "ci@mbp2606"; }'
```
