# Pilot write-up (2026-11-08, 16 tasks: langchain_v1 and dspy; fastmcp pending its harder task set)

Written to `docs/benchmark/protocol.md`. Every number here comes from a `run.json` under `docs/proof/pilot/<workload>/<setup>/` and is reproduced by `bench/harness/run.py report`. Nothing is dropped: every run, including instrument failures and aborted runs, is listed in §6.

## 1. Claim and verdict

The thesis (`DESIGN-BRIEF.md` §1): with leases enforced at landing, one verified landing lane and a shared intent feed, four agents finish related tasks on one repo at lower cost per landed change than the GitHub-style workflow, without lower correctness, and faster than one agent. Rules and arithmetic: protocol §1 and §4; numbers: `docs/proof/pilot/rules.txt` (`bench/harness/analysis/pilot_rules.py`), 16 tasks (langchain_v1 and dspy, amendment A3), paired bootstrap, 10,000 resamples.

| rule | paired mean difference | 95% interval | verdict |
|---|---|---|---|
| R1, primary: list-price cost per task, S3 − S2 | +$0.038 (S3 dearer) | [−$0.001, +$0.096] | **not shown**; the point estimate is against the thesis |
| R2, guard: hidden pass, S3 − S0 | −0.19 (3 of 16 tasks fewer) | [−0.375, 0.000] | **not falsified** (the interval reaches zero), not shown |
| R3: wall-clock to last landing, S3 − S0 | langchain −1.5 min (8 of 8 delivered); dspy −5.9 min to the 7th landing, +119 min until every agent stopped, 7 of 8 delivered against S0's 8 | run-level, no interval | not shown: S3 reached its last landing before S0 on both repos but delivered less on dspy, and was 12–13 min slower than S2 on both |
| R4, secondary: cost per task, S3 − S4 | +$0.028 | [−$0.005, +$0.073] | not shown; against |

Both intervals sit at their boundary, on the side against fleet: R1's lower bound is −$0.0005, and R2's upper bound is exactly zero (about 4% of resamples draw no failing task). One more adverse task on either would have falsified the rule. Minimum detectable effect at 16 tasks (protocol A3): about 20% of mean cost. The measured R1 difference is +15% of mean cost, so a true saving of the size the brief hoped for would have had to be larger than what the pilot can see; what the pilot did see points the other way. Descriptively, S3 used more tokens than S2 on 13 of 16 tasks (interval entirely above zero). Cost per landed, hidden-passing change: langchain S0 $0.26, S2 $0.30, S4 $0.27, S3 $0.38; dspy S0 $0.23, S2 $0.29, S4 $0.31, S3 $0.35.

**Verdict of v0:** the coordination core works as specified on real repos with real agents (every changed file inside a lease, no broken trunk, no regression, in every run), and the thesis that it pays for itself in tokens and time is **not supported by this pilot**. Section 4 says where the cost went; each cause is mechanical and fixable, and none was tuned before the pilot because the protocol forbade it.

## 2. What was measured

Workloads and pins (`docs/benchmark/tasks.md`), the four setups and what is identical across them (protocol §1), the machine per workload with its remeasured gate (protocol §5.1), model and CLI version and flags (protocol §3), the freeze tag.

| workload | machine | idle gate (`-n 2` median) | calibration | measured runs |
|---|---|---|---|---|
| langchain_v1 | development box: 4 vCPU, 7.7 GB, Linux 7.0, Docker, `docs/proof/gate-idle-devbox-20261107.txt` | 44.7 s | `docs/proof/calibration-langchain_v1/` | `docs/proof/pilot/langchain_v1/`, seed 39477, order S3 S4 S0 S2 |
| dspy | same box | 138.1 s | `docs/proof/calibration-dspy/` | `docs/proof/pilot/dspy/`, seed 50352, order S0 S4 S3 S2 (S3 and S2 rerun after instrument aborts) |
| fastmcp | held (A3): its v1 set tripped the too-easy gate; a harder set `bench/workloads/fastmcp-v2/` is authored, not yet validated | 255.8 s | `docs/proof/calibration-fastmcp/` (v1 set) | none |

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

Per-setup and per-task numbers for 3.1–3.5 are in `docs/proof/pilot/<workload>/README.md` (tables), `report.txt` (tokens by class, cache-write share, exploration tokens, slot and lane figures) and each run's `summary.md`. Headlines: cache writes were 46–54% of cost in every setup, with no systematic difference between one and four agents; S3's lease waits were 1,377 s (langchain) and 1,139 s (dspy); verifier time per landing was 110–187 s (langchain) and 273–293 s (dspy) against suite times of 50 s and 138 s, because baseline and candidate both ran; S3 had 0 conflicts and 0 out-of-lease edits in both repos, S2/S4 had 1–3 conflicts per run, each reworked in minutes. Diff similarity across setups is not computed in v0.

## 4. Transcript reading

The failure taxonomy (protocol §5.5): every task that passed in one setup and failed in another, read in both.

| task | passed in | failed in | class | one line |
|---|---|---|---|---|
| langchain fork-agent | S0, S4 | S2, S3 | wrong spec reading (one detail) | the same single hidden test in both failures: parent state's private counters carried over; the model misses this detail about half the time regardless of workflow |
| langchain middleware-errors | S0, S2, S4 | S3 | wrong spec reading | the S3 agent built a different error-context design; 5 of 7 hidden tests failed; its own 69 tests passed |
| dspy stream-cancel | S0 | S2, S4 (hidden FAIL), S3 (never landed) | **harness** (S3); wrong spec reading (S2, S4) | S2/S4 missed the sync cancel path. In S3 the candidate passes the full suite in 143 s outside the verifier and its own seven tests in 3 s; what hung was the verifier's fail-to-pass step, which runs the candidate's new tests against trunk source, where a test that waits for a cancel that trunk cannot deliver never returns, and dspy has no per-test timeout plugin, so the 900 s check limit was the only stop. Eight timeouts over five fix rounds, and the rejection named nothing to fix. Checked after the pilot: `.work/bench/diag-*` runs, 2026-11-08 |

Where S3's extra cost and time went (both repos): (a) exclusive leases on a hub file turned contention into waiting, 600 s per blocked call at the default, where S2/S4 turned it into a rework round of 2–3 minutes; (b) the verifier ran trunk's baseline again for every landing because every landing moves trunk; (c) the verifier runs a candidate's new tests against trunk source to prove they fail there, with no per-test timeout of its own, and a timeout rejection carries no detail, so a test that blocks on trunk costs 900 s per attempt and the agent resubmits blind; (d) the fleet protocol itself costs turns (board, digest, lease, submit, wait, sync: S3 used 151 and 170 turns against 94–108). None is a correctness defect of the core; all four are product decisions to revisit before headline runs, and none was changed during the pilot.

## 5. Threats to validity

Fixed in advance and kept here whatever the result:
- One run per setup: the pilot shows only large effects; headline runs (≥5) are the next release.
- Headless runs only; fleet makes no headless assumption (`docs/proof/interactive-session/`).
- Hidden-test pass is not mergeability.
- Four agents on a shared box: contention is in the numbers, load is in every table.
- Memorisation: the probe verdict per task is a covariate, shown per task, never a filter.
- Exploration tokens are an approximation (Bash read as text).
- The shared instruction file is the same in every setup and was not varied.
- One machine for both measured workloads, the development box (amendments A1–A2); no cross-repo comparison is made.
- 16 tasks, not 24: fastmcp is held (A3) until its harder set is validated and calibrated. The pooled interval is wider than planned (MDE about 20% of mean cost).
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
| langchain_v1 | S3 | s3-632a69 | development box | yes | 6/8; `docs/proof/pilot/langchain_v1/S3` |
| langchain_v1 | S4 | s4-bb88b3 | development box | yes | 8/8 |
| langchain_v1 | S0 | s0-7166cc | development box | yes | 8/8 |
| langchain_v1 | S2 | s2-56668f | development box | yes | 7/8 |
| fastmcp | S0 (calibration) | s0-fastmcp-2d9f50 | development box, 4c/7.7 GB | yes | 8/8 hidden pass; `docs/proof/calibration-fastmcp/` |
| dspy | S0 (calibration) | s0-dspy-f1b191 | development box | yes | 7/8 hidden pass; `docs/proof/calibration-dspy/` |
| langchain_v1 | S0 (calibration) | s0-langchain-v1-3df8db | development box | yes | 8/8 hidden pass; `docs/proof/calibration-langchain_v1/` |

Six zero-token four-agent runs (S2 and S4 on each repo) are in `docs/proof/fake-4agents-repos/`; they are harness checks, not measurements.

## 7. Scale evidence (LLM-free, after the pilot)

Synthetic agents from the pilot's event logs at N=100 and 1,000 with faults (protocol §5.6): p50/p99 against N, queue wait against 3600/V, invariants held.

_To fill._
