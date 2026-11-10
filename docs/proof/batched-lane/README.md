# Batched (speculative) verification: proof, 2026-11-09

> **Rerun on the final tree, 2026-11-10 (commit 975c00b: all of 0.0.3, baseline accept and live width merged).** The whole proof passed again and the files in this directory (`throughput.tsv`, `summary.txt`, `runs/`, `red/`, `kill/`, `scale-n100/`) are from that rerun. Width 1: median 124.4 s, 231.5 landings per hour (229.0–233.0). Width 2: median 68.8 s, 418.4 per hour (415.9–427.0). **Width 2 lands 1.81× as many per hour as width 1** (medians of five alternating runs each, 9 containers per run at both widths). Scale at N=100, width 2: 155 landings, 36 verified behind the head, 27 invalidations, every batched invariant true. The text below describes the first run, on the isolation commit, which gave 1.82×; its tables and per-run details (hand-off counts, the red head's seconds, the scale table's latencies) are that run's and were not re-derived.


This proof covers the design in `docs/design/0.1.0-batched-verification.md`. Script: `scripts/proof/batched-lane.sh`.

It ran on the real `fleetd`, built from the batched lane merged on top of the verifier-isolation commit (`0a11dcd`; tree on `da20e35`). It used the real verifier container, `fleet-verifier:batched`, built from this tree's `verifier/` (the two-uid checker with the deferred hand-off), and the Rich smoke trunk (`064180b2`). The coordinator reran every part on the merged tree on 2026-11-09 evening; every figure below is from that rerun. The builder's first run on the pre-isolation tree gave 1.76×.

The box has 4 cores. A Daytona proof was being followed from the box during these runs (network polling only). Load is recorded per run.

## W=1 against W=2: four fake agents, eight disjoint tasks

The eight tasks are six Rich tasks plus two probes: live-empty, panel-title-bg, print-empty-end, progress-disabled, prompt-case, proxy-isatty, probe-rule and probe-padding. Each agent did two tasks in turn. There were five runs per width, alternating between widths, and each run started only once the 1-minute load was under 2.0.

| width | runs | wall median (range) | landings/h median (range) | containers per run | load1 mean per run |
|---|---|---|---|---|---|
| 1 | 5 | 124.7 s (124.5–125.7) | 230.9 (229.2–231.2) | 9 | 1.28, 1.79, 1.57, 1.55, 1.62 |
| 2 | 5 | 68.6 s (67.6–69.6) | 420.0 (413.7–426.2) | 9 | 1.80, 1.91, 1.59, 1.38, 1.83 |

W=2 gives **1.82×** the landings per hour of W=1, comparing medians. That is inside the design note's expected 1.6–1.9×. The limiter is the cores: two verifier containers at `verify_cpus` 2 each fill the 4-core box.

Every run asserted all of the following:

- All 8 jobs landed.
- The landed chain equals trunk's first-parent history.
- Landings came in queue order.
- Each landing's pass-to-pass baseline count equals the promoted baseline of the trunk it landed on.
- No more than W verifications were in flight at once.
- At W=1 there was no speculation.
- At W=2 two verifications overlapped and the baseline was handed off.

The data is in `throughput.tsv`, per-run records are under `runs/`, and transcripts are in `throughput-w*-r*.txt`.

Both widths ran 9 containers for 8 verifications. The one extra is the first job's baseline of the fresh trunk. W=2 therefore ran no extra suites: no speculative verification fell back to computing a baseline inline.

### Baseline hand-off, as observed across the five W=2 runs (40 verifications)

| Source of the baseline | Verifications | Wait |
|---|---|---|
| `handoff` (the suite ran first; the comparison read the job ahead's `next_baseline` once its pass was logged) | 26 | 21 waited ≤ 0.5 s; 5 waited 10.5–11.0 s |
| `cached` (rebased speculatively, but the job ahead landed and promoted its result before this verification started) | 9 | none |
| `computed` (each run's first job, on the fresh trunk) | 5 | n/a |
| fell back to an inline baseline | 0 | n/a |

All five long waits are the second job of a run. The job ahead of it was the first job, which also ran trunk's baseline in its own container, so it finished about 10 s later than its dependant's suite.

## Red head (`red.txt`, `red/`)

- **Setup:** J1 adds a test that asserts nothing, which fails with `vacuous_test`, a static code that is not retried. J2 (panel-title-bg) was rebased onto J1's commit with `speculative_on: ["J1"]` and started verifying.
- **Rejection:** J1 was rejected with `verification_failed`. In the same batch, J2 got `job_verify_invalidated` with `built_on J1`, `reason "J1 was rejected (verification_failed)"`, and 23.9 s of spent verification logged.
- **Cut speculative attempt:** J2's speculative attempt held a slot for 23.6 s and was cancelled with no verdict.
- **Re-verification:** J2 was rebased onto trunk `064180b2` with no `speculative_on`. Attempt 2 used trunk's cached baseline (945 passing tests) in one container, passed, and landed with `old` equal to trunk.

## kill -9 mid-speculation (`kill.txt`, `kill/`)

- **At the kill:** J1 and J2 were both `verifying`, with J2 speculating on J1. fleetd got `kill -9` while two containers were running: J1's baseline and J2's check.
- **After restart:** the orphan containers were removed and both jobs were verified again on attempt 2. J2 used the hand-off again.
- **Outcome:** J1 landed on trunk, then J2 landed on J1's commit with J1's landed tree's baseline (946 passing). Each job landed exactly once, trunk's history is J1 then J2, and no containers were left.

## Scale driver, N=100, 600 s, kill -9 at 300 s, verify_width 2 (`scale.txt`, `scale-n100/`)

This used the stub verifier with the same driver, compression and seed as `docs/proof/scale-fixes/run-n100`.

**`bench/scale/check.py` assumes a serial lane, and two of its checks fail by design:**

- `lane_serial` fails because jobs now interleave.
- `landing_chain_cas` fails because it reads `job_landing`, which a job behind the head now writes before the head lands. That event's `old` is the head's commit, not yet trunk.

Every other check.py invariant passed: fences, epochs, disjoint grants, no duplicate landings, trunk equals the landed events, dead holders, zombies, and the restart replay.

The script checks the batched lane's own invariants from the event log, and all passed:

- The landed chain is the log's: `old` equals trunk at every `job_landed`.
- Trunk's first-parent history is that chain.
- Landings came in queue order.
- At most 2 verifications were in flight.
- No landing used a verification older than its last invalidation or rebase.

There were 167 landings: 38 verified behind the head and 34 invalidations.

Figures against the serial run. These come from one run each and are not vetted:

| run | landed | board p99 | acquire p99 | fleetd CPU | lander overhead p99 |
|---|---|---|---|---|---|
| scale-fixes n100 (W=1) | 172 | 47.6 ms | 17.1 ms | 5.1% | 0.26 s |
| batched n100 (W=2) | 167 | 49.6 ms | 6.5 ms | 4.9% | 0.77 s |

At compression 1000 the stub verifier takes milliseconds, so the scale run is bound by leases, not by the lane, and width cannot raise its landings. For reference, the serial lane's own three reference runs landed between 167 and 203. The scale run proves safety at W=2, not throughput.
