# Pilot write-up (2026-11-09, 24 tasks: langchain_v1, dspy, fastmcp v2 set)

Written to `docs/benchmark/protocol.md`. Every number here comes from a `run.json` under `docs/proof/pilot/<workload>/<setup>/` and is reproduced by `bench/harness/run.py report`. Nothing is dropped: every run, including instrument failures and aborted runs, is listed in §6.

## 1. Claim and verdict

The thesis (`DESIGN-BRIEF.md` §1): with leases enforced at landing, one verified landing lane and a shared intent feed, four agents finish related tasks on one repo at lower cost per landed change than the GitHub-style workflow, without lower correctness, and faster than one agent. Rules and arithmetic: protocol §1 and §4; numbers: `docs/proof/pilot/rules.txt` (`bench/harness/analysis/pilot_rules.py`), 16 tasks (langchain_v1 and dspy, amendment A3), paired bootstrap, 10,000 resamples.

| rule | paired mean difference | 95% interval | verdict |
|---|---|---|---|
| R1, primary, as §3 defines it: cost per landed passing change, S3 − S2 | +$0.075 (+24%, S3 dearer) | [+$0.018, +$0.193] | **falsified** under the pre-registered rule (interval entirely above zero). Correction of 2026-11-09 after review D: the first version of this table tested plain cost per task, which is not the §3 measure; that figure (+$0.020, [−$0.017, +$0.065], not shown) is kept below as descriptive |
| R2, guard: hidden pass, S3 − S0 | −0.21 (5 of 24 tasks fewer, 0 the other way) | [−0.375, −0.042] | **falsified** under the pre-registered bootstrap. Review D's caveat, accepted: the paired bootstrap excludes zero as soon as 4 of 24 pairs all point one way, so it is a weak instrument here; the exact test (McNemar, 5 against 0) gives p = 0.031 one-sided and 0.0625 two-sided, which does not reject at 95% two-sided. Both are reported; the pre-registered one decides, and the next protocol uses the exact test |
| R3: wall-clock to last landing, S3 − S0 | langchain −1.5 min (8 of 8); dspy −5.9 min (7 of 8, run 119 min longer); fastmcp +24.8 min (6 of 8) | run-level, no interval | **not shown**; S3 was 12–43 min slower than S2 on every repo |
| R4, secondary: cost per task, S3 − S4 | +$0.010 | [−$0.030, +$0.050] | not shown |

Numbers: `docs/proof/pilot/rules.txt` (24 tasks; the 16-task interim is `rules-16tasks.txt`).

**Review D's corrections (2026-11-09), applied.** (a) R1 above now uses the §3 measure; the earlier per-task figure is descriptive. (b) The sentence "R2 is falsified either way" was false under the exact test (4 against 0 gives p = 0.0625 one-sided) and is withdrawn; under the pre-registered bootstrap it still excludes zero. (c) dspy `stream-cancel` should be scored, not dropped: S3's candidate passes all 16 hidden tests (`rules-24-alt-stats.txt`, `D-evidence/stream-cancel-hidden.txt`), so S3 was the only multi-agent setup whose agent produced a correct change there and the verifier hang kept it off trunk; scored as a pass with its cost kept, R1 on the §3 measure is +$0.056 [+$0.014, +$0.132] and R2 is 4 against 0. (d) The two fastmcp correctness losses are one event (one agent held `server.py`, the other never got it), and 96–98% of those two sessions' 3,500 s was spent blocked on fleet inside a session budget that was never calibrated for S3. (e) R3 measures time to the last landed task, which flatters a setup that abandons one; dspy S3 is 33.7 min to its last landing and 159 min until every agent stopped. (f) Killed sessions' output tokens are undercounted by about tenfold (stream-json truncated at the kill), which understates fastmcp S3's cost by about a third. **The sentence this section was missing:** of S3's five correctness losses, three came from the harness and the configured waits rather than from code an agent landed, and S3 landed two wrong changes, the same number as S2.

**Sensitivity to the one harness failure** (`rules-24-sensitivity.txt`, `pilot_rules.py --drop=dspy/stream-cancel`): dspy `stream-cancel`'s S3 result was the verifier's fault (§4), yet it counts against fleet above. Without that pair: R2 is −0.17 (4 of 23 fewer), interval [−0.348, −0.043], still entirely below zero, so **R2 is falsified either way**; R1's paired mean falls to +$0.003 [−$0.022, +$0.026], so that single pair carried most of the per-task cost difference. Two cost figures appear in this write-up and they diverge on purpose: the per-task paired difference charges a task that never landed only what its session spent, which is little when the session spent its time waiting, while the protocol's primary measure, cost per landed and passing change, charges every token of the run to the changes that landed. The second is against fleet on all three repos ($0.38 against $0.30, $0.35 against $0.29, $0.45 against $0.35) and is the figure a user pays. Minimum detectable effect at 24 tasks: about 16% of mean cost (protocol §1); the measured R1 difference is +7% of mean cost, inside what the pilot cannot resolve, and on the wrong side. Descriptively, S3 used more tokens than S2 (interval entirely above zero). Cost per landed, hidden-passing change: langchain S0 $0.26, S2 $0.30, S4 $0.27, S3 $0.38; dspy $0.23, $0.29, $0.31, $0.35; fastmcp $0.33, $0.35, $0.36, $0.45.

**Verdict of v0:** the coordination core works as specified on real repos with real agents (every landed change inside a lease, no broken trunk, no regression, zero conflicts under fleet, in every run), and the thesis that it pays for itself is **not supported**: cost per landed passing change is against fleet on every repo and its interval excludes zero, wall-clock is worse than the uncoordinated four-agent baseline on every repo, and the correctness guard is **falsified**, because five tasks that one agent finished were never landed or landed wrong under fleet. Section 4 says where every one of those five went; each cause is mechanical, none was tuned before the pilot because the protocol forbade it, and the write-up does not soften the verdict on the promise of fixes.

## 2. What was measured

Workloads and pins (`docs/benchmark/tasks.md`), the four setups and what is identical across them (protocol §1), the machine per workload with its remeasured gate (protocol §5.1), model and CLI version and flags (protocol §3), the freeze tag.

| workload | machine | idle gate (`-n 2` median) | calibration | measured runs |
|---|---|---|---|---|
| langchain_v1 | development box: 4 vCPU, 7.7 GB, Linux 7.0, Docker, `docs/proof/gate-idle-devbox-20261107.txt` | 44.7 s | `docs/proof/calibration-langchain_v1/` | `docs/proof/pilot/langchain_v1/`, seed 39477, order S3 S4 S0 S2 |
| dspy | same box | 138.1 s | `docs/proof/calibration-dspy/` | `docs/proof/pilot/dspy/`, seed 50352, order S0 S4 S3 S2 (S3 and S2 rerun after instrument aborts) |
| fastmcp (v2 set, A5) | same box | 255.8 s | `docs/proof/calibration-fastmcp-v2/` (and `calibration-fastmcp/` for the first set) | `docs/proof/pilot/fastmcp-v2/`, tag `pilot-freeze-v1`, seed 56896, order S2 S0 S4 S3 (S0 S4 S3 restarted after a run-start token refusal, A6) |

Freeze tag `pilot-freeze-v0` at 45bdfba. Model `claude-sonnet-5-5`, effort medium, Claude Code 2.1.319, `bypassPermissions`, default tool set.

## 3. Results

### 3.1 Primary: cost per landed change
Per workload and pooled: S0, S2, S4, S3; tokens by class beside the cost; cache-write share per setup; the paired per-task differences S3−S2 as a table (one row per task) and the bootstrap interval.

### 3.2 Correctness
Hidden-test pass per task and setup; regressions on final trunk; broken-trunk events; agent-written tests; `test_config_edits`; instrument failures listed apart.

### 3.3 Wall-clock and the lane
Time to last landing; lane wait; suite runs per setup (landing reruns and scoring reruns, with the flaky list); the Amdahl ceiling per workload from `overlap.txt` against what S2/S4/S3 reached.

### 3.4 Leases
Out-of-lease edits caught at landing (S3) and what the advisory log saw (S4); time from edit to detection from `edit_warned`; how many landings were refused at `land_submit` and what the agent did next.

### 3.5 Exploration and diffs
Exploration tokens before the first edit per setup (with its stated approximation); pairwise similarity of landed diffs across setups per task.

Per-setup and per-task numbers for 3.1–3.5 are in `docs/proof/pilot/<workload>/README.md` (langchain_v1, dspy, fastmcp-v2) (tables), `report.txt` (tokens by class, cache-write share, exploration tokens, slot and lane figures) and each run's `summary.md`. Headlines: cache writes were 46–54% of cost in every setup, with no systematic difference between one and four agents; S3's lease waits were 1,377 s (langchain) and 1,139 s (dspy); verifier time per landing was 110–187 s (langchain) and 273–293 s (dspy) against suite times of 50 s and 138 s, because baseline and candidate both ran; S3 had 0 conflicts and 0 out-of-lease edits in both repos, S2/S4 had 1–3 conflicts per run, each reworked in minutes. Diff similarity across setups is not computed in v0.

### 3.6 Agent-friendliness, as counts

the maintainer's framing (2026-11-09): the pivot condition for fleet is "not agent-friendly", not "not cheaper"; the cost and speed rules are the stronger claim and keep their pre-registered test. What the harness recorded about the agent's experience under each workflow, per repo, from the measured runs (`run.json` fields `merge_conflicts`, `broken_trunk_events`, `regressions_count`, `lease_compliance`, `extras.fleet`):

| | langchain_v1 | dspy | fastmcp-v2 |
|---|---|---|---|
| rebase conflicts the agent had to rework: S2 / S4 / S3 | 1 / 2 / 0 | 3 / 3 / 0 | 1 / 1 / 0 |
| broken-trunk events, S3 | 0 | 0 | 0 |
| regressions on final trunk, S3 | 0 | 0 | 0 |
| changed files inside the agent's lease, S3 | 24 of 24 | 28 of 28 | 20 of 20 |
| out-of-lease edits refused at the fence, S3 | 0 needed | 0 needed | 0 needed |
| rejections with the failing test named, S3 | 1 | 0 | 2 (static codes) |
| rejections naming nothing, S3 | 0 | 8 (verifier timeouts) | 0 |
| seconds agents spent blocked in a lease call, S3 | 1,377 | 1,139 | 5,121 |
| sessions that timed out waiting for a lease, S3 | 0 | 0 | 2 |

What fleet gave the agent that the GitHub-style workflow did not: no collisions, nothing unverified on trunk, mistakes caught before landing with the test named, every edit inside a declared intent, and the same behaviour headless or interactive with no forced tools (`docs/proof/interactive-session/`). What fleet did to the agent that it should not: a tool call that blocks for ten minutes with nothing to do, two sessions that spent their whole budget waiting, a rejection that names nothing, a landing that takes 28 minutes on a 4-minute suite, and six to eight extra model turns per task spent on the protocol (S3 used 151–170 turns per run against 77–108; the MCP calls themselves were 5.8–8.3 per task). The second list is the whole explanation of §1's result and is v1's first work; the first list is what v0 proved.

## 4. Transcript reading

The failure taxonomy (protocol §5.5): every task that passed in one setup and failed in another, read in both.

| task | passed in | failed in | class | one line |
|---|---|---|---|---|
| fastmcp provider-cache | S0, S2, S4 | S3 (never landed) | lease wait, then verifier static rejection (`new_test_passes_on_trunk`, `vacuous_test`; the codes say what the tests did, not why) | denied the hub lease twice (20 min), granted, submitted at minute 36; the verifier rejected a new test that passes on trunk and a vacuous test; the session had already hit its 58 min timeout |
| fastmcp mount-no-middleware | S0, S2, S4 | S3 (never landed) | lease wait | denied the hub lease four times, 3,436 s of waiting, session timeout with the lease never granted; in S2/S4 the same task landed after one rebase conflict |
| langchain fork-agent | S0, S4 | S2, S3 | wrong spec reading (one detail) | the same single hidden test in both failures: parent state's private counters carried over; the model misses this detail about half the time regardless of workflow |
| langchain middleware-errors | S0, S2, S4 | S3 | wrong spec reading | the S3 agent built a different error-context design; 5 of 7 hidden tests failed; its own 69 tests passed |
| dspy stream-cancel | S0 | S2, S4 (hidden FAIL), S3 (never landed) | **harness** (S3); wrong spec reading (S2, S4) | S2/S4 missed the sync cancel path. In S3 the candidate passes the full suite in 143 s outside the verifier and its own seven tests in 3 s; what hung was the verifier's fail-to-pass step, which runs the candidate's new tests against trunk source, where a test that waits for a cancel that trunk cannot deliver never returns, and dspy has no per-test timeout plugin, so the 900 s check limit was the only stop. Eight timeouts over five fix rounds, and the rejection named nothing to fix. Checked after the pilot: `.work/bench/diag-*` runs, 2026-11-08 |

Where S3's extra cost and time went (all three repos): (a) exclusive leases on a hub file turned contention into waiting, 600 s per blocked call at the default (1,377 s on langchain, 1,139 s on dspy, 5,121 s on fastmcp, where two sessions waited until they timed out), where S2/S4 turned the same contention into a rework round of 2–3 minutes; (b) the verifier ran trunk's baseline again for every landing because every landing moves trunk; (c) the verifier runs a candidate's new tests against trunk source to prove they fail there, with no per-test timeout of its own, and a timeout rejection carries no detail, so a test that blocks on trunk costs 900 s per attempt and the agent resubmits blind; (d) the fleet protocol itself costs turns (board, digest, lease, submit, wait, sync: S3 used 151–170 turns per run against 77–108, six to eight extra per task). None is a correctness defect of the core; all four are product decisions to revisit before headline runs, and none was changed during the pilot.

## 5. Threats to validity

Fixed in advance and kept here whatever the result:
- One run per setup: the pilot shows only large effects; headline runs (≥5) are the next release.
- Headless runs only; fleet makes no headless assumption (`docs/proof/interactive-session/`).
- Hidden-test pass is not mergeability.
- Four agents on a shared box: contention is in the numbers, load is in every table.
- Memorisation: the probe verdict per task is a covariate, shown per task, never a filter.
- Exploration tokens are an approximation (Bash read as text).
- The shared instruction file is the same in every setup and was not varied.
- One machine for all three measured workloads, the development box (amendments A1–A2, A5); no cross-repo comparison is made.
- fastmcp is measured on its second task set (A5), under tag `pilot-freeze-v1`; its first set is published as calibration only. The too-easy gate as worded trips on fastmcp whatever the set, because the suite is 256 s.
- dspy's S3 and S2 are reruns after instrument aborts (token lifetime); the aborted runs are published beside them.
- The verifier's 900 s limit and the lease default wait of 600 s are configuration, not measured constants; both shaped S3's numbers.

## 6. Every run

| workload | setup | run id | machine | complete | note |
|---|---|---|---|---|---|
| dspy | S0 | s0-001e4b | development box | yes | 8/8 |
| dspy | S4 | s4-2be4cd | development box | yes | 7/8 |
| dspy | S3 (first) | s3-615c10 | development box | **no**: token_refused at task 5 | 4 landed, 4 pass; `S3-aborted/` |
| dspy | S2 (first) | s2-219fc2 | development box | **no**: token_refused at task 8 | 7 landed, 7 pass; `S2-aborted/` |
| dspy | S3 (rerun, measured) | s3-rerun-8ab010 | development box | yes | 7/8 landed, 7/8 pass |
| dspy | S2 (rerun, measured) | s2-rerun-989bb3 | development box | yes | 7/8 pass |
| fastmcp-v2 | S2 | s2-963519 | development box | yes | 8/8 |
| fastmcp-v2 | S0 (first) | s0-fastmcp-v2 refused | development box | **no**: token check at run start, no agent started; `S0-refused-token/` |
| fastmcp-v2 | S0 | s0-035ed6 | development box | yes | 8/8 |
| fastmcp-v2 | S4 | s4-18ae39 | development box | yes | 8/8 |
| fastmcp-v2 | S3 | s3-c6dc01 | development box | yes | 6/8 landed and pass; two hub tasks timed out waiting |
| fastmcp-v2 | S0 (calibration) | s0-fastmcp-v2-… | development box | yes | 8/8; `docs/proof/calibration-fastmcp-v2/` |
| langchain_v1 | S3 | s3-632a69 | development box | yes | 6/8; `docs/proof/pilot/langchain_v1/S3` |
| langchain_v1 | S4 | s4-bb88b3 | development box | yes | 8/8 |
| langchain_v1 | S0 | s0-7166cc | development box | yes | 8/8 |
| langchain_v1 | S2 | s2-56668f | development box | yes | 7/8 |
| fastmcp | S0 (calibration) | s0-fastmcp-2d9f50 | development box, 4c/7.7 GB | yes | 8/8 hidden pass; `docs/proof/calibration-fastmcp/` |
| dspy | S0 (calibration) | s0-dspy-f1b191 | development box | yes | 7/8 hidden pass; `docs/proof/calibration-dspy/` |
| langchain_v1 | S0 (calibration) | s0-langchain-v1-3df8db | development box | yes | 8/8 hidden pass; `docs/proof/calibration-langchain_v1/` |

Six zero-token four-agent runs (S2 and S4 on each repo) are in `docs/proof/fake-4agents-repos/`; they are harness checks, not measurements.

## 7. Scale evidence (LLM-free, after the pilot)

`docs/proof/scale/` (README, tables, per-run data, profiles, four transcript parts; `scripts/proof/scale.sh`, `bench/scale/`). Synthetic agents resampled from the three pilot S3 event logs (lease-to-submit times, paths per lease, hub share, wait behaviour, verifier verdict rates) drove the real fleetd, real event log, real lane and real `git update-ref` into a real bare trunk, with the verifier replaced by a sampled-sleep command (`verifier_command`, the one core change, `internal/verify/command.go`). Agent times, TTL and waits compressed 10×, verification times 1,000×. Measured: N=100 for 600 s ×3 and N=1,000 for 900 s ×3, alternating, plus a no-hub control at N=1,000 and a 100×-chattier overload run. Every run included a `kill -9` of fleetd at half-time, agents dying while holding leases and returning as zombies, and duplicate idempotency keys.

**Safety: every invariant held in every run.** Event ids contiguous, lane serial, epochs monotone, granted paths disjoint from live leases, every landing's lease live and fenced, CAS chain intact, no two landings share a candidate, trunk's first-parent history equals the landed events, duplicate keys deduplicated, zombie submits refused, dead holders' leases expired, restart replayed from the log with nothing lost or doubled. 7 measured runs and the overload run, 17 assertions each.

**Throughput does not scale to N=1,000 with the pilot's hub contention.**

| | N=100 | N=1,000, pilot hub share | N=1,000, no hub files |
|---|---|---|---|
| API p50 | 2–24 ms | 7–42 s | 0.03–1.0 s |
| API p99 (non-blocking calls) | under 200 ms | 50–93 s | 2–19 s |
| fleetd CPU | about 20% of a core | 108% | 33% |
| lane capacity, verifications/h | about 5,000 | about 250 | 5,100 |
| landings | 167–203 per 600 s | 16–21 per 900 s | 654 per 900 s |
| queue wait p50 | 0.4–0.6 s | 622–686 s | 336 s |

The limiter, by CPU profile, is the engine mutex held by `GET /v1/board`: for each of about 480 waiting agents it sorts and scans every lease ever granted (78% of fleetd's CPU at N=1,000), and the lander's writes queue behind it, so the lane collapses with the API. Not the limiter: SQLite fsync (37 commits/s against a probed 91–2,216/s), memory (fleetd ≤102 MB), the driver. Findings for the core, none fixed in v0: board cost O(waiters × leases ever); `trunk_digest` from cursor 0 rescans the whole log on the single connection; lease-history sorts on every call; a blocked `lease_acquire` cut by a crash can never be retried under its idempotency key (409 forever, 100% of cut waits at N=100); one unexplained empty replay of a retried key; a false `out_of_lease` at submit in the window between `git update-ref` and `job_landed` (4 in the control run, landing-time fence unaffected); hub starvation at N=1,000 (1–3 hub grants of about 519). Not exercised: registered workspaces (early-warning cost), the edit hook, the `checkDone` epoch fence, a real repository tree.

Read with §3.6: at N=100 the core is comfortably correct and fast; at N=1,000 it is correct and slow, for reasons that are two or three index-and-cache changes in `internal/api` and `internal/engine`, listed above with profiles.
