# JoeDesk delivery scripts

Run one driver for a unique cycle ID. Workers may finish in any order. The driver
can take a green PR while the others are still running. It waits for the full
roster before cutting a release. The integration script is a separate fallback.

| Entry point          | What it prepares                                                                                                                                                                                                                          |
| -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `jd-integrate PR...` | For ready, green JoeDesk PRs, merge the heads in argument order onto main. Verify every parent and make one closure commit. Run package, contracts, UI and server checks.                                                                 |
| `jd-release`         | Check green main, reserve the current UTC second through `reserveVersion`, generate the coordinate and reseal in two commits. Run the r59 package, release, UTC, account and preview, adoption, signed-out, contracts and UI checks.      |
| `jd-pin VERSION`     | Find the main coordinate merge by version, verify its successful push CI and download `joedesk-release-set`. Verify its SHA256 and committed metadata, prefetch the NAR, update the seven nixcfg paths and run T100 twice and T76 labels. |
| `jd-driver [--once]` | Poll workers, coordinate and pin PRs. Check CI at the exact head, merge eligible PRs, run hooks and verify the health version.                                                                                                            |

Each entry point supports `--help` and `--dry-run`. Builders print PR URLs on
stdout and progress on stderr. A fresh dry run has no PR URL. It logs the
proposed title, branch, tree and files. Add `--print-diff` to send the patch to
stdout. Builders run tests in temporary detached Git worktrees and remove them
on exit. They may fetch missing objects, populate tool caches and leave
unreferenced Git objects. They never push or create PRs during a dry run.
The driver dry run reads state and GitHub, skips builds, approval, hooks and
health requests, and creates no lock or state file.

## Requirements

Use Bash 5, Git with a commit identity, authenticated gh 2.107 or later,
jq, coreutils (including sha256sum and timeout), util-linux flock, Node 22 or newer and npm.
Use complete JoeDesk history, with GitHub origin and the corresponding nixcfg clone.
The server test runner needs its normal isolated Linux test environment.
Pinning needs Python 3 and Nix with `nix-command flakes` and access to the
JoeDesk GitHub input. The driver also needs curl. Install the selected
review CLI only for optional reviews. Keep `lib/` beside the entry points.

Use a service account trusted to execute code in the named worker branches.
Only same-repository PRs targeting main qualify. Configure gh and Git for
that account, with access to the two repositories, contents and PR write
access, and Actions, checks and status read access. Verify with `gh auth status`
and a read-only main run lookup. Keep credentials out of configuration,
logs, hook output and command lines. The scripts do not request workflow
changes or rerun CI.

## Configuration

Use absolute paths. All times printed by the scripts use Europe/Vienna,
except canonical UTC reservations and machine evidence.

| Variable                             | Default and use                                                                                                                                                                                |
| ------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `JD_JOEDESK_DIR`, `JD_NIXCFG_DIR`    | `/workspace/joedesk`, `/workspace/nixcfg`. The checked-out branch can be stale. The builders resolve GitHub main and fetch missing objects without updating tracking branches.                 |
| `JD_GH`, `JD_TMP_ROOT`               | `/home/box/bin/gh` and `/workspace`. Temporary worktrees live under `jd-bin-scratch-*`.                                                                                                        |
| `JD_STATE_DIR`                       | `$HOME/.local/state/jd-driver` for the lock, atomic `state.json` and `live.json`. Use a private, persistent directory.                                                                         |
| `JD_CYCLE`                           | Initial lowercase alphanumeric batch ID. Reserve `r<number>` for release branches. Leave unset for idle monitoring. Stored state takes precedence.                                             |
| `JD_LANES`                           | Space-separated worker suffixes, default `data server ux`. Include all expected lanes. The branch pattern is `work/joed-<cycle>-<lane>`.                                                       |
| `JD_DONE_DIR`                        | Parent of this bin directory. An empty `<cycle>-<lane>.done` or one containing `rc=0` can close a no-PR lane. An open PR still has to land.                                                    |
| `JD_INTERVAL`                        | 30 seconds between ticks. `--once` performs one tick.                                                                                                                                          |
| `JD_REVIEW_GATE`                     | `none` by default. See CI and optional reviews below for `codex`, `claude` and per-repository check lists.                                                                                     |
| `JD_LIVE_VERSION`, `JD_LIVE_AT`      | Bootstrap when no `live.json` exists. Supply the verified previous version and observation time with seconds and UTC offset. They must match the previous release and precede the reservation. |
| `JD_HEALTHZ_URL`                     | `https://cs0.barta.cm/joe/healthz`. The top-level JSON `version` must match exactly.                                                                                                           |
| `JD_SWITCH_HOOK`                     | Optional trusted Bash command. Without it the driver logs `switch needed` and waits for an external switch. The driver contains no host-switch command.                                        |
| `JD_NOTIFY_HOOK`                     | Optional trusted Bash command after version confirmation. Defaults to a local log message.                                                                                                     |
| `JD_NEXT_CYCLE_HOOK`                 | Optional trusted Bash command. Print only the next unique cycle ID on stdout. Without it the driver stays in `done`.                                                                           |
| `JD_WORKER_HOOK`                     | Optional local launcher for the new cycle's workers on the driver's always-on machine.                                                                                                         |
| `JD_EXPECT_BASE`, `JD_EXPECT_SOURCE` | Internal race guards supplied by the driver to bind the target main SHA and the released source SHA.                                                                                           |
| `JD_REPLAY_TIME`, `JD_REPLAY_NOTES`  | Historical dry runs only. Set a UTC reservation second or the absolute path to a JSON object with `readme` and `runbook` prose. Live builds reject these inputs.                               |

Switch, notification and next-cycle hooks receive `JD_CYCLE`, `JD_VERSION`, `JD_SOURCE` and `JD_PIN_SHA`.
Use idempotent commands keyed by version. A crash between an external effect
and the state write may repeat a hook. A nonzero hook result blocks the
transition. Reserve exit 75 for transient errors that can safely retry.
The health observation time records when the version was seen. No adoption
record or release ticket is synthesized.

## Continuous merge state machine

Continuous merge is the driver's only mode. Each poll can request one merge
or repair one worker. A ready worker has priority over a sibling that needs a
reseal. Run `jd-integrate` separately only for an explicitly chosen fallback.

1. **Workers.** Arm a unique `JD_CYCLE` with the full `JD_LANES` roster.
   If configured, the worker hook starts the roster on this machine. Match
   each `work/joed-<cycle>-<lane>` branch to one same-repository PR targeting
   main. A worker can land while siblings are still working. Pending CI,
   drafts, unresolved GitHub requirements and pending Codex verdicts leave
   that PR waiting while the driver polls its siblings.
2. **Update or merge.** If the head lacks current main, or package or Docker
   failed with a stale closure, the driver uses a detached worktree to bring
   in main and regenerate the closure and checker from tracked files. It
   runs the repository release and package checks, rechecks main and the
   branch, then pushes a normal fast-forward to that worker only. Any merge
   conflict, contract or coordinate change, unexpected checker edit or
   unexplained failure produces `JD-STOP`. The updated head needs fresh CI
   and any configured review. The only merge command is
   `GH_REPO=owner/repo gh pr merge N --merge --match-head-commit SHA`.
   Every merge goes through the checks below. A later tick must observe
   `MERGED` and verify the actual parents and tree.
3. **Release.** Each roster member must have merged or explicitly finished
   without a PR. At least one must have merged. The driver checks the open
   PR inventory for extra cycle branches and requires main to be the
   latest worker merge with successful push CI. Only then can it call
   `jd-release`. It records the returned PR, branch, head and base, then
   monitors the release PR with the same merge gate.
4. **Pin build and pin.** After confirming the coordinate merge, wait for
   green main CI on that exact source and require main to still point to
   it. Run `jd-pin` against the current nixcfg main. Monitor the pin PR
   with the nixcfg gate. Verify its merged board version and source.
5. **Switch, health and notify.** Run the optional switch hook or log
   `switch needed`. Wait until healthz reports the exact version, record
   `live.json` atomically, then run the optional notification.
6. **Next or done.** With a next-cycle hook, persist the next authorized
   cycle ID and return to workers. Without one, persist `done`. A failed
   child cannot advance the phase or write a success marker.

## CI and optional reviews

The 2026-12-14 policy defaults to `JD_REVIEW_GATE=none`. CI and GitHub's
merge requirements apply in every mode.

| Setting  | Additional decision                                                                                                                                             |
| -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `none`   | No reviewer is called.                                                                                                                                          |
| `codex`  | Start a read-only review of the diff as soon as the open PR head is known. CI continues in parallel. Require a zero exit and exactly `VERDICT: PASS` on stdout. |
| `claude` | After green CI, run Claude Opus 5 at xhigh through Bash without tools. Require a single matching model and the exact result `ok`.                               |

Codex runs with `codex exec -m gpt-6.3-astra -c model_reasoning_effort='"xhigh"' -c service_tier='"fast"'`.
Only the verdict or failure code is cached in `$JD_STATE_DIR/reviews`, keyed by
repository, PR, head and base. A per-key lock prevents duplicate reviews
across polls. A changed head or base needs a new review. A transient diff
read can retry. A rejection, missing model, ambiguous verdict or reviewer
timeout (300 seconds) blocks the merge. There is no model fallback.

The PR must still be open, ready for review, mergeable and clean on main.
The driver checks the current rollup, cross-checks the exact commit's
check runs and repeats the checks with a fresh PR and main read before
merging. It compares head SHA, check names, details URLs, conclusions
and providers. GitHub Actions supplies the jobs except nixcfg's `CodeQL`,
which comes from GitHub Advanced Security. Incomplete inventories, duplicate
names, missing jobs and unknown mergeability do not authorize a merge.

Each required name must appear. **Every reported check**, including new
jobs, must be `COMPLETED` with `SUCCESS`. Only explicitly listed names can
return `SKIPPED`. A skipped dependent `release-set` after a failed package
or Docker job can lead to a reseal attempt only. The merge gate still
applies to the new head. The four settings below take JSON arrays of
unique, case-sensitive strings. Required lists must be nonempty.

| Variable                     | Default                                                                                                                                                                                                                                                                   |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `JD_JOEDESK_REQUIRED_CHECKS` | `["package","browser","docker","release-set"]`, observed on JoeDesk #220.                                                                                                                                                                                                 |
| `JD_NIXCFG_REQUIRED_CHECKS`  | Exact names from the previous merged board pin on first-parent main. Its merge and head must match Git history. The previous inventory must contain at least the 29 jobs observed on #1603. An override replaces the names and preserves the previous count as a minimum. |
| `JD_JOEDESK_ALLOWED_SKIPS`   | `[]`                                                                                                                                                                                                                                                                      |
| `JD_NIXCFG_ALLOWED_SKIPS`    | `[]`                                                                                                                                                                                                                                                                      |

Main CI must match `.github/workflows/ci.yml`, event `push`, branch `main`
and the exact merge SHA. Select the newest matching run and its latest
attempt before testing for success. A pending or failed rerun supersedes
earlier success. The pin builder downloads only `joedesk-release-set` from
that run ID into fresh scratch space. It verifies the checksum, source,
tree, version, run ID and attempt, then checks the selection again.

## Running workers on always-on compute

Run the driver **and the actual worker sessions** on the same approved
always-on machine. Model sessions on a sleeping box freeze even if a
remote poller stays awake. Use a separate worker account or supervisor
with its own credentials. Workers should never inherit controller
credentials for merges or deployment.

`JD_NEXT_CYCLE_HOOK` selects the next authorized ID after notification.
It receives the completed cycle's context and must print only a new ID.
`JD_WORKER_HOOK` runs on entry to the workers phase for the initial or
next cycle. It receives the new `JD_CYCLE`, space-separated `JD_LANES`
and `JD_DONE_DIR`. For example, an environment file can point to two
operator-provided local programs.

```ini
JD_NEXT_CYCLE_HOOK=/home/USER/bin/next-approved-cycle
JD_WORKER_HOOK=/home/USER/bin/launch-local-workers
```

The launcher should submit all lanes to a durable local supervisor,
return zero only after every launch is confirmed and let the driver
start polling immediately. Use the cycle and lane as an idempotency key.
The driver records `workersStarted` atomically after success. A crash
between launch and that write may repeat the command. If the existing
next-cycle hook already launches workers, leave `JD_WORKER_HOOK` unset.

A worker wrapper must preserve the child's exit code and publish a
no-PR marker only after success, for example inside a supervised lane job
where the supervisor supplies `lane` and the worker command as arguments.

```bash
set -euo pipefail
(( $# >= 2 )) || exit 64
lane=$1
shift
"$@" || exit "$?"
marker=$JD_DONE_DIR/$JD_CYCLE-$lane.done
printf 'rc=0\n' >"$marker.tmp"
mv "$marker.tmp" "$marker"
```

The launcher must surface asynchronous failures to the orchestrator.
The driver never manufactures worker markers. It accepts a legacy empty
marker or `rc=0` for a lane with no PR. Any other marker content stops
the cycle. An open PR still has to land.

## Recovery

- Failed, blank or malformed GitHub reads and timed-out reads return 75.
  The persistent loop retries without advancing. Pending checks stay
  pending across ticks. There is no polling deadline that grants a merge.
  `--once` returns the tick status. A `JD-STOP: <reason>` exits nonzero.
  Child checks and hooks retain their failure codes. The service restarts
  on abnormal termination and leaves explicit failure exits stopped.
- Inspect the journal, PR head and state before restarting. Preserve state
  across restarts. To start another cycle manually after `done`, stop the
  unit, archive only `state.json`, change `JD_CYCLE` and restart. Keep
  `live.json`.
- Builders reuse matching PRs. For a pushed branch with no PR they rebuild
  from the saved reservation when applicable, require a matching tree and
  create the missing PR. A closed unmerged PR stops the driver. If no
  changes have landed since the last coordinate, `jd-release` returns the
  existing URL.
- Release generation expects first-parent GitHub merge commits. For a
  historical integration it verifies each original head against its
  octopus parent and uses the feature titles. Unknown formats, conflicting
  evidence, changed contracts and unexpected file sets require review.

## Read-only replay

Run from the jobs directory. Historical `--base` is accepted only with
`--dry-run`. It bypasses branch reuse and allows a batch of already merged
worker heads whose pre-reseal checks failed. Open inputs still need green CI.

```bash
bin/jd-integrate --dry-run --base 269c18f8 216 217 218
JD_LIVE_VERSION=261213220421.0.0 JD_LIVE_AT=2026-12-14T03:21:00+01:00 \
  bin/jd-release --dry-run --base 802a493d
bin/jd-pin --dry-run --base e2df6c33 261214071025.0.0
JD_REPLAY_NOTES="$PWD/speed/a-r59-prose.json" \
  bin/jd-pin --dry-run --base e2df6c33 --print-diff 261214071025.0.0 | cmp r59-pin-pr.diff -
bin/jd-driver --dry-run --once
bin/tests/driver.sh
bin/tests/gates.sh
bin/tests/coordinate.sh
bin/tests/guards.sh
shellcheck bin/jd-{driver,integrate,release,pin} bin/lib/*.sh bin/tests/*.sh
```

The pin replay needs access to the retained CI artifact. The two optional
editorial inputs reproduce historical human wording only. Ordinary pin runs
derive both summaries from the release note. The coordinate test builds two
synthetic successors of r59 entirely in a scratch worktree.

## hsb0 user service installation plan

The supplied `jd-driver.service` is a template. Perform the following only
when installation and continuous delivery have been authorized.

1. Copy the four executable files and `lib/` to `~/.local/lib/jd-driver/`
   and the unit below to `~/.config/systemd/user/jd-driver.service`.
   Create `~/.config/jd-driver.env` with mode 0600. Set absolute paths for
   this machine, including the Nix profile, Node, gh and any selected reviewer. A user service
   does not inherit the interactive login shell's PATH.
2. Authenticate gh for the service user, verify repository access, configure
   Nix access, check any selected reviewer model and verify previous live evidence.
   Run the dry tick and inspect the planned roster before arming.
3. For unattended operation an administrator can enable lingering with
   `loginctl enable-linger USER`. As the service user, run
   `systemctl --user daemon-reload` followed by
   `systemctl --user enable --now jd-driver.service`.
4. Inspect with `journalctl --user -u jd-driver.service -f`. Stop with
   `systemctl --user stop jd-driver.service`. To keep it stopped after login use
   `systemctl --user disable --now jd-driver.service`. Explicit failure exits
   are excluded from automatic restart.

Example environment file, initially idle

```ini
PATH=/home/USER/.local/bin:/home/USER/.nix-profile/bin:/run/current-system/sw/bin:/usr/bin:/bin
JD_GH=/home/USER/.nix-profile/bin/gh
JD_JOEDESK_DIR=/home/USER/code/joedesk
JD_NIXCFG_DIR=/home/USER/code/nixcfg
JD_TMP_ROOT=/home/USER/tmp
JD_DONE_DIR=/home/USER/joedesk-jobs
JD_LANES="data server ux"
JD_INTERVAL=30
JD_REVIEW_GATE=none
```

`jd-driver.service`

```ini
[Unit]
Description=JoeDesk continuous delivery driver

[Service]
Type=simple
EnvironmentFile=%h/.config/jd-driver.env
ExecStart=%h/.local/lib/jd-driver/jd-driver
Restart=on-abnormal
RestartSec=120
UMask=0077
KillMode=control-group

[Install]
WantedBy=default.target
```
