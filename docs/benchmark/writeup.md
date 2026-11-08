# Pilot write-up (skeleton, 2026-11-07; filled after the pilot)

Written to `docs/benchmark/protocol.md`. Every number here comes from a `run.json` under `docs/proof/pilot/<workload>/<setup>/` and is reproduced by `bench/harness/run.py report`. Nothing is dropped: every run, including instrument failures and aborted runs, is listed in §6.

## 1. Claim and verdict

The thesis (`DESIGN-BRIEF.md` §1) and the three pre-registered rules (protocol §1): R1 cost per landed change S3 vs S2, R2 correctness S3 vs S0, R3 wall-clock S3 vs S0. For each: the paired mean difference, its 95% bootstrap interval over the 24 tasks, and the verdict (supported / falsified / not shown). The minimum detectable effect the pilot could show (protocol §1, from the calibration's σ_d) sits beside the verdicts, so a "not shown" is read against it.

_To fill._

## 2. What was measured

Workloads and pins (`docs/benchmark/tasks.md`), the four setups and what is identical across them (protocol §1), the machine per workload with its remeasured gate (protocol §5.1), model and CLI version and flags (protocol §3), the freeze tag.

_To fill: table of machine per workload; freeze tag and commit._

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

_To fill._

## 4. Transcript reading

The failure taxonomy (protocol §5.5): every task that passed in one setup and failed in another, read in both, sorted into wrong spec reading / test gaming / rework after conflict / timeout / harness, with one line each.

_To fill._

## 5. Threats to validity

Fixed in advance and kept here whatever the result:
- One run per setup: the pilot shows only large effects; headline runs (≥5) are the next release.
- Headless runs only; fleet makes no headless assumption (`docs/proof/interactive-session/`).
- Hidden-test pass is not mergeability.
- Four agents on a shared box: contention is in the numbers, load is in every table.
- Memorisation: the probe verdict per task is a covariate, shown per task, never a filter.
- Exploration tokens are an approximation (Bash read as text).
- The shared instruction file is the same in every setup and was not varied.
- Three machines (one per workload): no cross-repo comparison is made.

## 6. Every run

| workload | setup | run id | machine | complete | note |
|---|---|---|---|---|---|
| langchain_v1 | S3 | s3-632a69 | development box | yes | 6/8; `docs/proof/pilot/langchain_v1/S3` |
| langchain_v1 | S4 | s4-bb88b3 | development box | yes | 8/8 |
| langchain_v1 | S0 | s0-7166cc | development box | yes | 8/8 |
| langchain_v1 | S2 | s2-56668f | development box | yes | 7/8 |
| fastmcp | S0 (calibration) | s0-fastmcp-2d9f50 | development box, 4c/7.7 GB | yes | 8/8 hidden pass; `docs/proof/calibration-fastmcp/` |
| dspy | S0 (calibration) | s0-dspy-f1b191 | development box | yes | 7/8 hidden pass; `docs/proof/calibration-dspy/` |
| langchain_v1 | S0 (calibration) | s0-langchain-v1-3df8db | development box | yes | 8/8 hidden pass; `docs/proof/calibration-langchain_v1/` |

_To fill: all runs, including calibration (labelled), aborted and instrument-failed ones._

## 7. Scale evidence (LLM-free, after the pilot)

Synthetic agents from the pilot's event logs at N=100 and 1,000 with faults (protocol §5.6): p50/p99 against N, queue wait against 3600/V, invariants held.

_To fill._
