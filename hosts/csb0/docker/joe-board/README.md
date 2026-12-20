# JoeDesk deployment (csb0)

The application now lives in https://github.com/markus-barta/joedesk. The
`joedesk` flake input pins its complete Docker build context; `configuration.nix`
overrides only the existing `joe-board` service with that store source, a
source-revision image name, and a build-only pull policy. The weekly updater
also excludes this host-built image from registry pulls.
The Compose spec retains OAuth, inbox routing, the push-token mount and real data
volume. HostDash is independently pinned for service navigation.

Do not edit application files here. Publish a reviewed JoeDesk release and
update the `joedesk` input and the matching declarative release set in one reviewed commit. After merge, deploy on csb0 with a fast-forward
Git pull followed by `just switch`. The existing compose unit owns
`/run/lock/compose-csb0.lock` and its configured post-recreate sequence; do not
run raw Compose commands or wrap the switch in another `flock`. Keep the
previous image and NixOS generation until browser/data checks pass. Rollback
selects that previous generation and exact image; never overwrite the live
history volume.

See `SECURITY.md` for deployment trust boundaries and producer responsibilities.

## OPS-354 routing preparation

The exact `/joe/healthz` GET/HEAD router has priority 400 and no SSO. The
legacy db621bf board has no such endpoint: a 404 is expected until the approved
v2 switch and never counts as a passed v2 smoke. `/joe/healthz/`,
`/joe/healthz-extra`, UI, assets and all six reads stay behind SSO.
`joe-identity-strip-csb0` removes client `X-Auth-Request-User`,
`X-Auth-Request-Email` and `X-Forwarded-User` before forwardAuth; its
`authResponseHeaders` inject the authenticated user/email. Health and inbox
also strip identity. No host port is published. The edge never manipulates
`X-JoeDesk-Origin`. Static gate: `python3 tests/T76-joe-slash-routing.py`
(`--labels-only` omits full flake evaluation).

After the approved v2 switch, run T76 with `--live --joedesk-source SOURCE`.
It checks no-cookie GET/HEAD health and calls the exact source's
`scripts/smoke-release.mjs` for its full metadata/freshness/anonymous/spoof
matrix. Health redirects mean `auth_required`; protected denials must carry
no app-origin stamp. Use no production credentials in this check.

## One compatible release set

`hosts/csb0/joedesk-release.json` is shared by csb0, the hsb0 pusher and
executor. `active = v2` (OPS-354 activation) selects bf8da12 (sequence 79, continuous merge) with the r24
pusher/executor pins (OPS-556 / JOED-196, fixed first day 2026-11-18; r23 is the shared-image rollback); `current` retains db621bf, legacy `calendar`
26.09.21.12.00, sequence 23, no release tag. v1 has neither contracts.json nor
public `/joe/healthz`. Pusher and executor record their nixcfg source commits,
source trees and existing runtime image. The current downstream pins match
main 1034a7c5 (#1063, including #1061/#1062) and its live OPS-404 r16d switch-set image; `previous` preserves the
earlier flat-net runtime and the same legacy board. Preserve that rollback
history when promoting v2. Exact image IDs, NixOS
generations and verified private backup coordinates belong in the private
operator rollback record; null generation fields are outstanding evidence.

The active `v2` set records main bf8da12 (release 79; supersedes cd4013f / sequence 78, live 2026-12-20 10:49 Europe/Vienna with `/joe/healthz` verified and no adoption record, 70492ab / sequence 77, live 2026-12-19 20:14 Europe/Vienna with `/joe/healthz` verified and no adoption record, 36b33b1 / sequence 76, live 2026-12-19 13:45 Europe/Vienna with `/joe/healthz` verified and no adoption record, 6cab988 / sequence 75, live 2026-12-19 09:35 Europe/Vienna with `/joe/healthz` verified and no adoption record, 6612282 / sequence 74, live 2026-12-19 01:25 Europe/Vienna with `/joe/healthz` verified and no adoption record, 27ed695 / sequence 73, live 2026-12-18 19:27 Europe/Vienna with `/joe/healthz` verified and no adoption record, 5100bbf / sequence 72, live 2026-12-18 15:10 Europe/Vienna with `/joe/healthz` verified and no adoption record, 7f8cdf1 / sequence 71, live 2026-12-18 10:34 Europe/Vienna with `/joe/healthz` verified and no adoption record, d9ec3f7 / sequence 70, live 2026-12-18 06:54 Europe/Vienna with `/joe/healthz` verified and no adoption record, 6f65926 / sequence 69, live 2026-12-18 02:30 Europe/Vienna with `/joe/healthz` verified and no adoption record, 33f9cb2 / sequence 68, live 2026-12-17 23:26 Europe/Vienna with `/joe/healthz` verified and no adoption record, 1550507 / sequence 67, live 2026-12-17 17:37 Europe/Vienna with `/joe/healthz` verified and no adoption record, b1841d3 / sequence 66, live 2026-12-17 13:44 Europe/Vienna with `/joe/healthz` verified and no adoption record, 3cb755c / sequence 65, live 2026-12-17 06:33 Europe/Vienna with `/joe/healthz` verified and no adoption record, 3d5448c / sequence 64, live 2026-12-16 20:26 Europe/Vienna with `/joe/healthz` verified and no adoption record, 5b0f5ca / sequence 63, live 2026-12-16 14:23 Europe/Vienna with `/joe/healthz` verified and no adoption record, c1656e3 / sequence 62, live 2026-12-16 07:21 Europe/Vienna with `/joe/healthz` verified and no adoption record, 1a03bd4 / sequence 61, live 2026-12-15 19:15 Europe/Vienna with `/joe/healthz` verified and no adoption record, e1d909f / sequence 60, live 2026-12-15 15:52 Europe/Vienna with `/joe/healthz` verified and no adoption record, c239d26 / sequence 59, live 2026-12-15 09:59 Europe/Vienna with `/joe/healthz` verified and no adoption record, 269c18f / sequence 58, live 2026-12-14 03:21 Europe/Vienna with `/joe/healthz` verified and no adoption record, f3e13b4 / sequence 57, live 2026-12-13 18:45 Europe/Vienna with `/joe/healthz` verified and no adoption record, fe130b4 / sequence 56, live 2026-12-13 11:28 Europe/Vienna with `/joe/healthz` verified and no adoption record, 673f122 / sequence 55, live 2026-12-13 04:44 Europe/Vienna with `/joe/healthz` verified and no adoption record, 3d28755 / sequence 54, live 2026-12-12 07:32 Europe/Vienna with `/joe/healthz` verified and no adoption record, eaabf7e5 / sequence 53, live 2026-12-11T14:51:22Z with `/joe/healthz` verified and no adoption record, eaa00905 / sequence 52, live 2026-12-11T00:23:43Z with `/joe/healthz` verified and no adoption record, bbcc4c01 / sequence 51, live 2026-12-10T03:31:58Z with `/joe/healthz` verified and no adoption record, 31a75e1e / sequence 50, live 2026-12-09 19:22 Europe/Vienna with `/joe/healthz` verified and no adoption record, 8e38f632 / sequence 49, adoption record missing, 1097160c / sequence 48, adoption record missing, dad48e07 / sequence 47, adoption record missing, 6d5d2570 / sequence 46, live 2026-11-12T10:28:41Z, 6ba8051a / sequence 45, live 2026-11-09T08:53:35Z, fa97f884 / sequence 44, live 2026-11-08T11:31:16Z, 36fecfeb / sequence 43, live 2026-11-01T11:14:45Z, a76621e4 / sequence 42, published, never live, daa49125 / sequence 41, live 2026-10-31T05:04:23Z, 2ad81321 / sequence 40, live 2026-10-30T11:34:29Z, 95aa9342 / sequence 39, live 2026-10-30T08:44:03Z, 9ec65b46 / sequence 38, published, never deployed, aedc6664 / sequence 37, live 2026-10-29T07:51:18Z, b1863082 / sequence 36, live 2026-10-28T20:23:05Z, 2d36c7b4 / sequence 35, live 2026-10-27T20:18:18Z, a3a3683d / sequence 34, live 2026-10-27 03:30Z, e96ff9a5 / sequence 33, live 2026-10-26 20:06Z, 8be38581 / sequence 32, live 2026-10-26, 20c37cdd / sequence 31, d4eb6627 / sequence 30, cdf843a5 / sequence 29, a60f4c56 / sequence 28, 040d6756 / sequence 27, 6eacd6c7 / sequence 26 and d36b5295 / sequence 25), CalVer3
261220144810.0.0, sequence 79 from the main-CI release-set artifact (release-coordinate #335; continuous merge; release 78 was the previous release set) and the published `release/contracts.json`
record at manifest revision 12. Release 79 changes. Desk: per-desk time since last trade (r99-a) (#333). Account: max drawdown over selected range (r99-b) (#334). Release 79's contract set is unchanged from release 78. Release 78 changes. Speed up board fixtures and Account hero browser checks (r91-b) (#316). Speed up the P5 gate browser checks by 24% locally (r92-b) (#317). Speed up phase-b browser checks by reusing settled Desk views (r92-a) (#318). r94-b · Speed up P3 Desk browser sessions (#322). Show average up and down days in the visible Account window (#312). Show open paper positions ahead, behind and average size by desk (r91-a) (#315). Show average win, average loss and current streak in Results (r93-a) (#319). r93-b · Show up and down days and the current streak in History (#320). r95-a · Speed up P3 header navigation browser checks (#324). r95-b: Speed up Board and Results browser budget checks (#326). r96-a: Speed up Chrome startup, CDP commands and page setup (#327). r96-b: Speed up browser contract smoke and Results gate orchestration (#328). r97-b · Speed up P5 Settings browser checks (#329). r97-a · Speed up P6 viewport and signed-out browser checks (#330). CI: run release-set and docker on hosted Ubuntu (agm2 runner starvation) (#331). Settings: show closed paper trade coverage (r94-a) (#321). Release 78's contract set is unchanged from release 77. Release 77 changes. Speed up P3 History and Desk browser checks (#305). Speed up static board UI checks by removing redundant scans and copies (#308). r90-b · Speed up P4 Results browser checks (#313). Results: show closed paper trades by desk in Trade profile (r88-a) (#307). History: show the best and worst days without reporting gaps (r89-a) (#310). r89-b — Show paper history coverage in Settings (#311). Release 77's contract set is unchanged from release 76. Release 76 changes. Speed up P6 browser checks and preserve all 18 screenshots (r82-a) (#295). r80-a: Reduce repeated work in the signed-out browser gate (#296). r83-a: Speed up synthetic preview capture in CI (#299). Rank desks by euro change in the visible History window (r81-b) (#292). r83-b · Summarize feed and broker readiness in Settings (#293). Results: show Long vs Short in Trade profile (r84-a) (#297). r87-a · Speed up the P5 Settings browser gate (#304). r86 · Retain paper history without age pruning, isolate desk faults and import historical observations (#303). Account · Show distance from the visible window high (r85-a) (#300). Desk: Show the largest symbol’s share and oldest open position (r84-b) (#301). Release 76's contract set is unchanged from release 75. Release 75 changes. r78-a · Speed up the P4 Results browser gate (#285). r79-b: Speed up the package CI test suites (#286). Speed up P3 browser checks by balancing groups and reusing sweep settings (#287). Results: show top winning and losing symbols (r80-b) (#288). Show Long, Short and net exposure in Desk open positions (r81-a) (#290). r82-b · Show up days and the current streak in the Account window (#291). Release 75's contract set is unchanged from release 74. Release 74 changes. Cut CI preview time by 39.5% locally with parallel proxy and actor captures (#275). Run signed-in P6 desktop and phone checks in parallel on 4+ CPUs (#276). r78-b · Speed up the P5 Settings browser gate (#284). Show best and worst days in the visible Account window (#277). History: summarize daily moves in the visible window (#278). Results: summarize active trading days in Trade profile (r76-b) (#279). r77-b · Show paper desk check-ins and runtime status in Settings (#280). Desk: Show unrealized P&L movers for open paper positions (#281). Release 74's contract set is unchanged from release 73. Release 73 changes. Cut signed-out PR browser time by 16.5% with a third browser slot (#273). Show maximum drawdown and recovery for the visible History window (#265). Show a Trade profile for the selected Results period and desks (#268). Show open paper exposure and concentration in Desk positions (#270). Show feed and broker freshness in Settings (#271). Release 73's contract set is unchanged from release 72. Release 72 changes. Stabilize the History pinch check and speed up functional PNG captures (#266). Show highs, lows and the biggest drop in the visible Account window (#269). Release 72's contract set is unchanged from release 71. Release 71 changes. Speed up browser CI with parallel signed-out widths under one lock (#262). Show gross, fees and net by symbol in paper Results (#264). Release 71's contract set is unchanged from release 70. Release 70 changes. Compare today’s closed paper trades with the week on each desk (#261). Release 70's contract set is unchanged from release 69. Release 69 changes. Show elapsed time and gaps in Desk sparklines (#259). Release 69's contract set is unchanged from release 68. Release 68 changes. Show what happened and what to check next on each paper desk (#257). Release 68's contract set is unchanged from release 67. Release 67 changes. Show each desk’s latest paper trades and after-fee outcomes (#254). Release 67's contract set is unchanged from release 66. Release 66 changes. Explain incomplete desk totals and surface rollback and Account History failures (#251). Speed up browser CI with CPU-limited parallel groups and exact DOM reuse (#253). Speed up package tests, OCI builds and release-set verification (#252). Release 66's contract set is unchanged from release 65. Release 65 changes. Withhold incomplete desk totals and correct feed ages and Account History headers (#249). Release 65's contract set is unchanged from release 64. Release 64 changes. r64: UX polish (Tick r63 L1 + remaining P-items) (#247). Release 64's contract set is unchanged from release 63. Release 63 changes. JoeDesk UX r63-a: Results absorbs History (Curve), Desk · Results nav (#242). JoeDesk UX r63-b: Desk home order and scope lines (#244). Release 63's contract set is unchanged from release 62. Release 62 changes. JoeDesk UX r62-b: Results: Trades tile instead of repeated Result (#238). JoeDesk UX r62-a: Desk polish: info popover, tap targets, empty space (#239). JoeDesk UX r62-c: Settings: section list follows scroll (#240). Release 62's contract set is unchanged from release 61. Release 61 changes. JoeDesk UX a: header freshness pill and Desk caveats (#234). JoeDesk UX b: Settings and System split (#233). JoeDesk UX c: Results tiles and phone collapsed cards (#232). JoeDesk UX d: phone first screen: Today and desks first (#231). Release 61's contract set is unchanged from release 60. Release 60 changes. Keep Results feed health intact on exact retries after Vienna midnight (#221). CI: shard browser tests and skip them for server-only changes (#224). CI: revert browser sharding, keep server-only skip (#225). Results: end the Day chart at the finished day’s exact close (#222). Settings: keep keyboard focus visible in long change reviews (#223). Account: keep the range change and chart on the headline snapshot (#226). Keep History tooltips and crosshairs inside the visible window (#227). Desk and Settings: stop showing board receipt ages as broker checks (#228). Withhold account balances observed after snapshot generation (#229). Release 60's contract set is unchanged from release 59. Release 59 moves keyboard focus to a Settings section heading when a section link or Desk's "set in Settings" link opens it, so the next Tab continues in that section (#216); makes the shared `readBody` request reader answer 413 as soon as a declared Content-Length is over the limit, so Inbox, board-settings and Fleet propagate writes do not wait for the rest of the upload while chunked writes remain bounded as bytes arrive (#217); and dates History snapped observed values at their observation instant so the tooltip timestamp, crosshair and values agree, while all-estimated gaps keep their interpolated pointer time (#218). Release 59's contract set is unchanged from release 58. Release 58 labels repeated Vienna fallback-hour timestamps in Account and History with CEST or CET across tooltips, axes, accessibility, comparisons and event text, while fallback-day axis labels stay clear (#211); rejects an invalid complete stored Fleet Config action log before serving or bounded-ring truncation so propagation cannot silently erase its evidence (#212); and says whether the current Settings draft is saved in this browser and asks before a reload, close or navigation loses changes that are neither saved nor sent (#213). Release 58's contract set is unchanged from release 57. Release 57 keeps a fleet-settings draft when a newer version is saved, names that version, marks same-setting conflicts and requires review again, and migrates saved release-56 drafts when possible or retains them with an explanation (#206); labels repeated Vienna fallback-hour times with CEST or CET so the two real instants stay distinct while ordinary compact times stay unchanged (#207); and keeps an already-committed normalized Fleet Config available and enforced while a stranded audit write remains pending for retry and can later finalize (#208). Release 57's contract set is unchanged from release 56. Release 56 makes Account tooltips report an instant strictly after the last observation inside a visible trailing no-data interval as unrecorded, while the exact last endpoint remains readable (#201); reports a valid unrejected static Fleet Config revision as `current` with its real age instead of calling it `fresh` (#202); and uses the page's setting names in Settings change logs and send messages (#203). Release 56 changes the published contract set to manifest revision 12 for Fleet Config healthz state `current`; external smoke checks must accept `current`. Release 55 keeps every reason for a refused fleet setting at its field and in the edit bar until fixed (#196, JOED-208); makes Account tooltips report an instant strictly inside a visible history gap as unrecorded instead of borrowing a recorded close, while exact gap edges remain readable (#197); and keeps the executor's own daily close for every finished day, using the board's last exact observation only where none was supplied (#198). This corrects release 54's #192 note: release 54 also replaced supplied producer daily closes that differed from that observation although its note mentioned only null or omitted closes. Release 55's contract set is unchanged from release 54. Release 54 keeps the six newest Settings About releases visible and puts older release history in a collapsible disclosure (#190); derives the Today percentage starting baseline only when the cells share a contract-valid receipt instant (#191); used an exact per-desk close ledger for null or omitted producer closes and also replaced supplied producer closes that differed from the board's last exact observation, without carrying money across an unobserved Vienna date (#192); and removes closed older-release rows from layout and makes manual refresh wait for its pending render (#194). Release 54's contract set was unchanged from release 53. Release 53 ran the real board Settings modules under plain Node in the test suite, test-only with board behavior unchanged (#185); treated a History row whose only number is Open result as the start of its bookkeeping basis, so Results cuts at the actual boundary (#186); and durably rejected malformed UTF-8 bytes on the data and Results inboxes as `400 contract_invalid` without replacing the exact last-good snapshots (#187, #184). Release 53's contract set was unchanged from release 52. Release 52 gave the right-hand Open result figure in phone position rows a visible label and one complete accessible name (#179, JOED-207); preserved every safely representable cent in validated Settings account starts for the Since start comparison and basis (#180); and left last-good feed health and rejection storage unchanged after aborted authenticated inbox uploads, while complete invalid payloads remained durable rejections (#181). Release 52's contract set was unchanged from release 51. Release 51 made signed-out section labels take their own line without displacing grid cells; separated Positions and Kept holdings shared panel/price health from each row's Today's-result precision and kept healthy closed phone summaries quiet; omitted valuation-status sentences from History > Desk changes and rendered v2 issue codes in board wording; showed a short holding's magnitude once without a duplicate minus; and preserved the account base-currency chip's word spacing (#174, JOED-206). Release 51's contract set was unchanged from release 50. Release 50 kept the phone Market title state on its own line (#171, JOED-205), rejected duplicate daily Results summaries under the unique-day rule (#172), and failed closed when the inbox token secret was unreadable (#173). Release 50's published contract set changed from release 49 for the Results unique-day rule; the shared `sets.v2.contracts` declaration still records the release-49 downstream set and is unchanged by this board-only pin. Release 49 rejected mismatched persisted History receipt clocks, preserved exact account values beyond signed 64-bit, and named another-day position updates in the tablet/phone holding line (JOED-204). Release 48 brought JOED-201 (the Positions Updated column names its day when the update is not from today) and JOED-202 (Fleet audit keys stay unique, invariant hardening). Release 47 changed only a CI check (JOED-197: a timing breach measured while the build host is still overloaded is inconclusive, not a failure). Release 46 changed only CI checks (JOED-190 sharded signed-out matrix, JOED-191, JOED-192 nightly full Results). Release 45 changed only CI checks (JOED-187 calibrated ratio guard). Release 44 brought JOED-185 honest account chart; Signal Tuesday edition 3 CI work (JOED-178–182, 184, 186, 188). Release 43 brought JOED-173 honest signed-out
board (frozen at the last good figures, labelled and inert; never
readable as live), JOED-175 sign-in check across a restored tab, JOED-149 acceptance of revision 11. JOED-149 now prepares the r21 pusher with the complete vendored revision-11 set and revision 11 configured for pusher and stager; image build, host activation and live producer sign-off remain separately gated. The board still accepts revision-9
payloads; revision 9 remains the pusher's fallback for an absent or unrecognized setting.
The full source/tree, release-set, image and contract hashes are in the RUNBOOK. Its
downstream deployment pins are `v2.pusher`/`v2.executor` in the release set (OPS-556; image `household-v2-switch-set-r24-202611172230`, revision 11 configured; rollback `household-v2-switch-set-r23-202611131200`). Fixtures do not
establish JOED-20 compatibility. In one approved cutover commit, record the
published board rev/image, final digest/IDs and approved immutable pusher and
executor pins, update flake URL/lock, select the complete compatible v2 set,
and retain `previous = db621bf set`. Never pin rebuild/v2 or fabricate a tag.
JOED-26 live adoption remains gated; current legacy metadata stays intact.
The published source's `release.json` still says candidate; OPS uses the exact
bf8da12 commit and published revision-12 contract hashes rather than treating that field as activation.

`python3 tests/T100-joedesk-release.py --prove-current --joedesk-source SOURCE`
proves the csb0 static spec against 68ae6846 (routing held constant) and
hsb0 against main 1034a7c5: image, full Compose spec, executor service, units,
firewall, users and real source derivation paths. The hsb0 evaluator uses a
disposable local Nix store, evaluates Linux packages and never builds. OPS
must also compare Linux `config.system.build.toplevel.drvPath` on the states
before/after the release-set item, with the routing item applied to both.
This is evaluation only; do not build a NixOS configuration on macOS.

## Rehearsal and rollback

Use `just rehearse-joedesk SOURCE --dry-run` to print the named-volume data
command plan and run T101's actual offline backup, verification, migration,
shared forward/rollback swaps and recovery guards without Docker. Ownership
on the Linux volume remains pending. `just rehearse-joedesk SOURCE` builds the
exact v1/v2 images, uses extracted Traefik v3 rules with a stub forwardAuth,
runs upstream forward smoke and signed-in spoof actor replacement, then
checks exact-image v1 rollback with private probes and authenticated reads.
It refuses fleet lab hosts and remote Docker contexts. Fixtures and their
fixed receipt clock prove lab behavior only. Output is value-free; private
source inputs/images are retained. Mutable synthetic data and every swap
sibling live in a per-run `ops354-<uuid>-data` Docker named volume: helpers
mount it at `/lab`, and both board images at `/var/lib`. Fixtures are seeded
through a helper from read-only host inputs. Backup reads and strict
1000:1000 / 0700/0600 checks run inside containers, avoiding macOS bind-mount
ownership emulation. The run removes only its own volume in `finally`,
including on failure; host store paths are never mounted.

The production procedure and required private rollback record are in
`hosts/csb0/docs/RUNBOOK.md`, OPS-354 sections. `just rollback-joedesk` on csb0
selects the recorded compatible previous set through a separately reviewed
rollback commit and normal `just switch`; it restores the verified v1 backup
into a new sibling, then calls `scripts/joedesk-data-swap.mjs` for ownership,
0700/0600 modes, same-filesystem rename and failure recovery. That same script
provides the forward swap used by the lab and cutover runbook. Stop all
writers first; the activation script's chown of the fixed store does not
prepare staged directories. Retain the unique old sibling, backup, exact
image tags/IDs, NixOS generations and v2 preparation source. The previous
selector uses declarative `pull_policy = never` to retain the old image.

The command prompts y/N at each action and prints cross-host commands for
hsb0; it never SSHs. Its legacy smoke uses private `/healthz` and `/readyz`,
the exact retained image/release and authenticated public v1 version/data
checks against the matching backup. New-smoke 404s never establish rollback.

## Production host gate

P1's gate is the actual `isCanonicalJoeHost` in legacy `public/joe/joe.js`;
P3 moved it to `public/joe/host.js`, imported by `app.js`.
`tests/T102-joedesk-host-gate.mjs --joedesk-source SOURCE` executes those real
functions from Git objects at the active/previous/candidate pins and checks
that the app invokes them. It requires `cs0.barta.cm` and its uppercase form,
and rejects foreign/suffix lookalikes. This is the browser privacy stub,
not a network/auth boundary; it adds no route exemption. Run
`just test-joedesk SOURCE` before review and the full T76 flake gate on Linux.
The rehearsal also requires this host gate before it creates lab artifacts.

### Separate Results ingress (OPS-354 item 5) — live since 2026-10-21

OPS-354 item 5 deliberately exceeds README P6b item 4. It went live with the OPS-354
cut-over on 2026-10-21 (a token-less POST answers 401) and is the JOED-39 Results producer's
target. The live board a60f4c56 (sequence 28; like 040d6756, 6eacd6c7 and d36b5295 before it)
includes JOED-27's merged ingress implementation (b323c0a).
The proposed exact `/joe/inbox/results` router uses identity stripping and
app-level Bearer checking, without SSO. It does not use PathPrefix. T76 tests
the exact route, priority and strip-only chain, while `/joe/inbox/results/`
and `/joe/inbox/resultsx` still require SSO, including anonymous/spoofed live
GET/HEAD/POST probes. Source publication does not establish producer/results
sign-off, OPS rehearsal or permission to activate this infrastructure proposal.
