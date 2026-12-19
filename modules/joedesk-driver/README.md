# JoeDesk delivery driver on hsb0 (DRAFT, disabled)

This module packages the JoeDesk pipeline driver from `src/` (see `src/README.md`) as a
systemd **user** service for `mba` on hsb0, plus an optional forced-command trigger on csb0.
**Merging this PR changes neither host.** Both modules default to `enable = false`; the
`system.build.toplevel` of hsb0 and csb0 is identical with and without this change (checked by
evaluation, see the PR description).

`src/` is a formatting-only copy (`shfmt -i 2`, `prettier` on the README) of the scripts that were
written on the Grok box under `/workspace/joedesk-jobs/bin/`. `SOURCE.sha256` lists the hashes of the
original files so a later sync can be compared.

## What the driver does (one tick, every 30 s)

1. **Workers**: for the armed cycle `JD_CYCLE` finds the PRs `work/joed-<cycle>-<lane>` in
   `markus-barta/joedesk` (same repository, base `main`). A ready PR whose CI is green at the exact head is
   **merged** with `gh pr merge --merge --match-head-commit`. A PR behind main or with a stale closure
   is **updated by the driver itself**: merge main, regenerate the closure, run `npm ci` and the repository
   checks in a detached worktree, then **push** to that worker branch.
2. **Release**: when all lanes landed and main is green, runs `jd-release`: pushes `work/joed-rN-release`
   and **opens a PR** in joedesk, then merges it with the same gate.
3. **Pin**: downloads the `joedesk-release-set` artifact of main CI, verifies it, runs `jd-pin`:
   pushes `work/joed-rN-pin`, **opens a PR in markus-barta/nixcfg** (7 files: flake.lock, flake.nix,
   hosts/csb0/joedesk-release.json, docs, T100) and **merges it** when the nixcfg checks match the previous pin.
4. **Switch**: runs `JD_SWITCH_HOOK` (here: ssh to csb0, see below) or logs "switch needed", then polls
   `/joe/healthz` until the version matches, writes `live.json`, runs the optional notify and
   next-cycle hooks.

Locking and stops: an exclusive `flock` on `$JD_STATE_DIR/lock`; state is written atomically; a transient
GitHub or network failure exits 75 and is retried; any inconsistency prints `JD-STOP: <reason>` and exits

1. The unit uses `Restart=on-abnormal`, so a JD-STOP stays stopped until a human looks.

## Unattended actions (each needs a conscious yes)

| Action                                                                                       | Where                    | Gate in code                                                         |
| -------------------------------------------------------------------------------------------- | ------------------------ | -------------------------------------------------------------------- |
| Merge worker PRs, release PR                                                                 | joedesk main             | CI rollup + check-runs at the head, mergeable CLEAN, optional review |
| Push repair commits to worker branches                                                       | joedesk work/\* branches | only mechanical main merge + reseal, any other diff is a JD-STOP     |
| Push release and pin branches, open PRs                                                      | joedesk and nixcfg       | tree rebuilt from immutable inputs, exact file set                   |
| Merge the pin PR                                                                             | **nixcfg main**          | same check names as the previous pin (>= 29 jobs) all SUCCESS        |
| ssh to csb0 and run `just switch`                                                            | **csb0, production**     | forced command, exact merged SHA, fast-forward only, path allow-list |
| Run worker-branch code (`npm ci`, repo checks, `node scripts/*.mjs`, T100 `python3`) on hsb0 | hsb0 as the service user | none: the code comes from the PR branch                              |
| Optional: launch workers, next-cycle, codex/claude review                                    | hooks / `JD_REVIEW_GATE` | off by default                                                       |

## Risks to decide before enabling

- **Worker code runs with the driver's credentials.** Repairing a worker PR executes its `npm`/node/python
  code on hsb0 as `mba` with `GH_TOKEN` in the environment. The README of the driver says so
  ("service account trusted to execute code in the named worker branches"). A PAT limited to two public
  repos limits the blast radius, but the token can still merge into nixcfg main.
- **joedesk main has no branch protection** (checked with the GitHub API: `protected: false`); the driver is
  the only gate there. nixcfg main is protected (rules not readable with the current token).
- **Review gate defaults to `none`**: a PR is merged on green CI alone.
- **The pin PR is the production deploy trigger.** Merging it changes `hosts/csb0/joedesk-release.json`,
  and hsb0 reads the same file. The csb0 hook then deploys.
- **`just switch` deploys the whole checkout**, not only the pin: everything merged on main between
  csb0's HEAD and the pin commit is deployed. The hook therefore refuses (exit 5) when that range
  touches files outside the seven pin paths (`restrictToPinPaths`, default true) and when the tree
  is dirty or not a fast-forward.
- **`JD_*_HOOK` values are arbitrary bash** from the unit environment (the Nix store, world readable).
  No secrets in them.
- **No sandboxing** beyond `NoNewPrivileges`/`UMask=0077`: a user unit runs with the account's file access
  (including `~/.ssh/id_ed25519_github_deploy` and `~/.codex/auth.json` on hsb0). `GIT_CONFIG_GLOBAL`
  is replaced so the account's git config cannot redirect pushes to the deploy key.
- Codex as unattended worker/reviewer is not wired. If `JD_REVIEW_GATE=codex` is chosen the CLI runs
  `--sandbox read-only` on a diff; a _worker_ hook is operator-supplied and out of scope here.

## Enable sequence (nothing below is done by this PR)

1. Create the fine-grained PAT and the csb0 key pair; store them as agenix secrets
   `hsb0-jd-driver-env` and `hsb0-jd-csb0-switch-key` (private `nixcfg-secrets`), see
   `hosts/hsb0/configuration.nix` for the placeholder block.
2. Resolve the gh and codex version gap (nixpkgs pins gh 2.105 and codex 0.171; the README asks for
   2.107 / 0.177). The module asserts the gh minimum when enabled.
3. Create the two dedicated clones in `~/.local/share/jd-driver/` (`joedesk`, `nixcfg`; GitHub origin).
4. Set `nixcfg.joedeskDriver.enable = true` (autoStart false), switch hsb0, run
   `jd-driver --dry-run --once` as mba and review it.
5. Optionally enable `nixcfg.joedeskSwitchTarget` on csb0 (public key, switch csb0 once by hand to
   bring the checkout current), then set `csb0SwitchHook` and `autoStart`.
