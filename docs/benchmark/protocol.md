# Pilot protocol (pre-registered, draft of 2026-11-07)

This is the decision rule and the measurement plan for the v0 pilot, written before any measured run. It implements `docs/benchmark/plan.md` and the checklist in `research/eval-design-notes.md` §3 (row numbers below refer to it). It is frozen, with the tasks, in a tagged commit before the first measured run; anything changed after that is listed in "Amendments" with the date and the reason. Status of each item is marked **fixed** (decided here) or **filled at calibration** (a number the S0 calibration run supplies, written in before the freeze tag).

## 1. The claim and what falsifies it

The thesis (`DESIGN-BRIEF.md` §1): with leases enforced at landing, one verified landing lane and a shared intent feed, four agents finish a set of related tasks on one repo at **lower cost per landed change than the fair GitHub-style workflow**, **without lower correctness**, and faster than one agent.

**Setups.** S0: one agent, serial. S2: four agents, GitHub-style (own clone, branch per task, rebase and full suite at landing, no coordination). S4: S2 plus an advisory lease log that nothing enforces. S3: fleet. S1 (free-for-all on one tree) is a smoke control, not measured. Everything that is not the thing compared is identical: model, effort, turn cap, timeouts, fix-round budget, instructions, one test slot, the flaky-rerun rule, the quarantine.

**Decision rules, fixed.** Each is evaluated on the pooled 24 tasks (3 repos × 8) with the task as the paired unit (§4). A rule holds if its 95% bootstrap interval is entirely on the stated side of zero; otherwise the result is "not shown", never "shown the other way" unless the interval is entirely on the other side.

| # | Rule | Sign that supports the thesis | Falsified if |
|---|---|---|---|
| R1, primary | cost per landed change, S3 against S2 (computed cost, §3) | S3 lower | S3's interval entirely above S2 |
| R2, correctness guard | hidden-test pass rate, S3 against S0 | S3 not lower by more than one task out of 24 (4.2 points) | S3 passes two or more fewer tasks than S0 and the paired interval excludes zero |
| R3 | wall-clock to last landing, S3 against S0 | S3 lower | S3's interval entirely above S0 |
| R4, secondary | cost per landed change, S3 against S4 | S3 lower | reported either way; not part of the falsification |

R1 replaces the brief's "tokens per landed change" with cost, per the 2026-11-06 decision: tokens by class are reported beside it, and the cache-write share per setup is reported, since one serial agent reuses a warm cache while four agents each pay cache writes (plan.md, Measures). R2's margin is one task because at 24 tasks one task is the resolution of the instrument; the brief's "5 points" was written for an 8-task set where it meant zero tasks.

**What the pilot can and cannot show (row 3).** The pilot is one run per setup. It can falsify R1–R3 only when the paired effect is large against task-to-task spread. The minimum detectable effect is computed from the S0 calibration run's per-task cost spread and written here before the freeze: **filled at calibration (2026-11-07):** over the 24 calibration tasks the per-task cost is $0.25 ± $0.10 (sd, 40% of the mean; fastmcp $0.25 ± $0.06, dspy $0.23 ± $0.14, langchain_v1 $0.27 ± $0.09), so with σ_d taken equal to that spread the pilot's MDE on R1 is about 2 × 0.10/√24 = **$0.041 per task, 16% of mean cost**. A paired effect smaller than that is "not shown" in the pilot whatever its sign. The per-task spread in the pilot's S2 and S3 will be larger than S0's (contention, rework), so 16% is a floor, not the figure. Arithmetic to be used: the paired mean difference has standard error σ_d/√24, and the 95% interval must exclude zero, so the smallest effect the pilot can show is about 2 × σ_d/√24, where σ_d is the standard deviation of per-task paired differences; until measured, σ_d is assumed equal to the per-task cost standard deviation in the calibration run (the Rich tasks-heavy calibration had given 27% and an MDE near 11%; the three repo calibrations gave 40% and 16%). If the pilot shows nothing, that is the published result of v0; headline runs (≥5 per setup, next release) are what the thesis is finally judged on. All pilot runs are published, including instrument failures and aborted runs (row 5).

## 2. Workloads and tasks, fixed

Three repos, 8 novel feature tasks each, built and validated per `bench/workloads/README.md`; the 24 specs are in `docs/benchmark/tasks.md` for the maintainer's spot-check before the freeze. Per repo: pin, verifier command, quarantine with reasons, overlap graph (≥3 pairs on a hub file, ≥2 disjoint pairs), and the Amdahl ceiling are in `bench/workloads/<repo>/{repo.json,gate.json,quarantine.txt,overlap.txt}`. Rich (`bench/tasks`, `bench/tasks-heavy`) is smoke and calibration only, never in a measured table.

Task validity evidence per task (rows 9, 11, 12): hidden tests fail on the pin and pass on the reference solution, in isolation and in three application orders; the AST anti-vacuity check; the interface check (names in the spec match the tests); the memorisation probe transcript (`docs/proof/memorisation-<repo>/`), with the probe's positive control on `bench/tasks-heavy` (8 of 8 flagged) and its negative control. Quarantined tests are deselected identically in landing, scoring and the verifier.

**Freeze (row 22).** Tag `pilot-freeze-v0` on the commit holding tasks, specs, hidden tests, prompts, instructions, `workloads.json` timeouts and this protocol. No S3 tuning on these tasks after the tag; a change needs an amendment line here and a new tag, and runs before it are reported as pre-amendment.

## 3. Measures, fixed

- **Primary: cost per landed change.** Tokens by class per task × the official per-model price (`bench/harness/pricing.json`: source URL and fetch date inside), cross-checked against Claude Code's own list-price figure. Numerator: all tokens of the setup's run, including tasks that never landed and every fix round (row 18). Denominator: tasks that landed and pass their hidden tests.
- **Correctness:** hidden-test pass rate over tasks scored; regressions on final trunk; broken-trunk events; agent-written tests; `test_config_edits`.
- **Wall-clock:** first assignment to last landing; throttle waits reported apart.
- **Tokens:** input, cache write, cache read, output; cache-write share; exploration tokens before the first edit (approximate: Bash is read as text, the matched command is recorded).
- **Leases (S3, S4):** out-of-lease edits caught at landing, and time from edit to detection via `edit_warned` events. Hook firing counts are not a measure.
- **Diffs:** pairwise similarity of landed diffs across setups per task.
- **Covariates recorded, not conditioned on:** memorisation probe verdict per task; 1-minute load at start and end of every run and every suite run; account usage before and after; model and effort reported by the CLI against requested (row 20).
- **Instrument failures (row 6):** `harness_error`, `token_refused`, `rate_limited`, `not_started` abort or exclude the task from the denominator and are reported apart; a run with `complete: false` is not used and is still published. Agent timeouts and rejections stay in the denominator: they are the agent's result.

Benchmark agent: `claude-sonnet-5-5`, effort medium, Claude Code 2.1.319 (SHA-256 recorded per run), `--permission-mode bypassPermissions` inside the sandbox with the CLI's default tool set and `--disallowedTools` removing only web, subagent, scheduling and remote tools, identical in every setup (`bench/README.md`, Flags). Nothing in any setup forces tools on; fleet is not a harness.

## 4. Analysis, fixed

- **Unit (row 2):** the task, paired across setups (same task, same repo, same trunk). With more than one run per setup (headline), runs are nested inside tasks: resample tasks, then runs within each task.
- **Interval (row 1):** paired bootstrap, 10,000 resamples of the 24 tasks with replacement, percentile 95% interval of the mean paired difference. Per-task differences are shown beside every aggregate (row 26). The pooled interval is primary; per-repo intervals (8 tasks each) are shown and labelled as too small to decide on their own.
- **Noise floor (row 7):** the one-machine rule below, load columns in every table, and the headline's run-to-run spread; the pilot's gaps are read against the MDE of §1, not against a leaderboard rule of thumb.
- **No post-hoc metric choice:** the rules in §1 are the only ones tested; everything else is description.

## 5. Procedure, fixed

1. **One machine per workload.** Every measured run of a workload (S0, S2, S4, S3, and its calibration) runs on the same machine, because the pairing is within a task across setups; different workloads may run on different machines, since repos are never compared with each other, and their absolute figures (suite times, wall-clock) are not comparable across repos. Before a workload's pilot, its gate (5 serial and 5 `-n 2` suite runs) is remeasured on its machine with nothing else running; those figures replace the loaded-machine figures in `gate.json`, and the suite timeout is 3× the median `-n 2` wall. Each machine's provider, cores, memory, kernel, Docker and the guaranteed-against-kill resource settings are published with that workload's runs. Running the three workloads on three providers' VMs doubles as a portability check of fleetd and the harness on plain Linux hosts; it is not evidence about fleet's remote workspace providers, which are a later milestone.
2. **Calibration, one S0 run per workload**, labelled calibration and never in a measured table: sets `--max-turns` (rule in `bench/harness/workloads.json`), supplies σ_d for §1, and applies the pilot gates: too easy if S0 passes all 8 with a median task time near the landing test time; too hard if no setup passes a task. Rewrite or drop, re-validate, then freeze. Amendment A1 (2026-11-07): the calibration runs on the development box (4 cores, 7.7 GB), before the pilot machines exist, so that everything serial is done first. Its machine-independent outputs carry over: the difficulty gates, the turn cap, and σ_d of per-task cost (tokens do not depend on the host). Its wall-clock figures do not: `--task-timeout` and `--suite-timeout` for the measured runs are set from the agent times here scaled by the ratio of the pilot machine's remeasured `-n 2` suite median to this box's, and the rule stays 2× the longest agent time, floors as in `workloads.json`. The calibration run is published under `docs/proof/calibration-<workload>/` with its load columns.
3. **Run order (row 24):** per repo, the order of setups is drawn at random with a recorded seed (`--setup-order random:<seed>`); the task list is in the same recorded order in every setup of a repo; each run starts from a fresh trunk cache at the pin. The S0 calibration run precedes the measured runs and is not reused as the measured S0.
4. **Measured pilot:** S0, S2, S4, S3 once per repo. A run that aborts for an instrument reason is rerun once, both runs published.
5. **Transcript reading (row 25):** before the write-up, every task that passed in one setup and failed in another is read in both setups and sorted into a short failure taxonomy (wrong spec reading, test gaming, rework after conflict, timeout, harness). The taxonomy table is part of the write-up.
6. **Scale evidence, LLM-free, after the pilot** (plan.md): synthetic agents from the pilot's event logs at N=100 and 1,000 with faults; p50/p99 against N; invariants held. Reported apart from the agent runs.

## 6. Scope statements, fixed

- The benchmark measures **headless** runs (`claude -p`) in a sandbox. fleet itself assumes nothing about headless or interactive use; the interactive-session proof is a separate check that fleet works the same there, not a measurement.
- Hidden-test pass is not "mergeable" (METR): no code-review quality claim is made.
- Four agents on one 4-core (pilot) or 8-core box: contention is part of the measurement and is reported as load; an 8-agent run waits on a separate decision.
- The memorisation probe is a covariate, not a filter: a task flagged "memorised" stays, and the per-task table shows the verdict.

## 7. Amendments

- **Calibration results, 2026-11-07, before the freeze** (`docs/proof/calibration-{fastmcp,dspy,langchain_v1}/`): fastmcp 8/8 hidden pass, one real rejection, $2.01, 70 min; dspy 8/8 landed, 7/8 hidden pass (`stream-cancel` passes its own tests and fails a hidden one), one rejection, $1.88, 79 min; langchain_v1 8/8, no rejections, $2.12, 29 min. Timeouts and the MDE written into `workloads.json` and §1. The too-hard gate (no setup passes a task) is not tripped in S0; it is read again after the pilot. The too-easy gate, read literally (S0 passes all 8 and the median agent time is near the landing suite time), trips on fastmcp (median agent 186 s, suite about 280 s) and not on langchain_v1 (141 s against about 60 s) or dspy (one hidden failure). The fastmcp tasks are not trivial (10–16 turns, $0.25, one attempt broke five existing tests), and the gate was written to catch tasks an agent finishes in a few turns; whether to rebuild harder fastmcp tasks or keep the set and record that correctness will not separate the setups on fastmcp is the maintainer's decision before the freeze tag, recorded here as A2 when taken.
- **A1, 2026-11-07, before the freeze.** Calibration runs on the development box, not on each workload's pilot machine (§5.2). Reason: the maintainer's instruction to run everything serial on the existing machine first; the pilot VMs are not yet chosen. Nothing measured is affected: the calibration is not in any table, and the paired comparison stays within one machine per workload.
