# S0 calibration, dspy (2026-11-07)

Protocol §5.2, amendment A1: the calibration run of the dspy workload, one real Sonnet 5.5 agent, all 8 tasks in sequence, on the development box (4 cores, 7.7 GB; load 2.07 at start, 1.71 at end, nothing else running). Labelled calibration; never in a measured table. Command:

    uv run bench/harness/run.py --workload bench/workloads/dspy --setup S0 --tasks all --out .work/bench/cal/s0-dspy --usage-gate 90

Files: `summary.md` and `run.json` (schema 2), `logs/` (every agent session as stream-json plus stderr), `landed-diffs/`, `CLAUDE.md.used`.

Result in one line: 8/8 landed, 7/8 hidden tests pass, one rejection (`stream-cancel`: the agent's own new thread-cancel test failed on both suite runs; fixed in one round), $1.88, 79 minutes to the last landing.

The hidden failure: `stream-cancel` landed with all of its own tests green, then failed one of the four hidden tests, `test_cancel_a_sync_stream` (the sync stream kept yielding after cancel: 8 chunks where 3 were expected), identically on the scoring run and both retries. The agent implemented cancellation for the async path and the cross-thread case, which the hidden tests also cover and which pass; the sync generator path was missed. This is the first task in any calibration where the agent's own tests pass and the hidden tests do not: the correctness guard (R2) has something to measure on this workload.

What it sets:

- longest agent time 1359 s (`stream-cancel`, two invocations; 872 s for the first), most turns 18. The 2× rule puts `--task-timeout` at about 2700 s for this workload, against the 1400 s guess in `workloads.json`; the guess would have cut this task off;
- per-task cost $0.13–0.57, mean $0.23, standard deviation $0.14 (61% of the mean; without the outlier, $0.19 ± $0.05);
- the too-easy gate does not trip: one hidden failure, and the median agent time (85 s) is below the landing suite (about 190 s) only because five of the tasks were small; the two streaming tasks took 20 and 23 minutes.
