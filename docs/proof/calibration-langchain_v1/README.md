# S0 calibration, langchain_v1 (2026-11-07)

Protocol §5.2, amendment A1: the calibration run of the langchain `libs/langchain_v1` workload, one real Sonnet 5.5 agent, all 8 tasks in sequence, on the development box (4 cores, 7.7 GB; load 1.71 at start, 2.06 at end, nothing else running). Labelled calibration; never in a measured table. Command:

    uv run bench/harness/run.py --workload bench/workloads/langchain_v1 --setup S0 --tasks all --out .work/bench/cal/s0-langchain_v1 --usage-gate 90

Files: `summary.md` and `run.json` (schema 2), `logs/` (every agent session as stream-json plus stderr), `landed-diffs/`, `CLAUDE.md.used`.

Result in one line: 8/8 landed, 8/8 hidden tests pass, no rejections, $2.12, 29 minutes to the last landing (the suite is about a minute here).

What it sets:

- longest agent time 332 s (`early-return`), most turns 20; `--max-turns` 60 stays (floor), `--task-timeout` stays at the floor plus slot room;
- per-task cost $0.16–0.39, mean $0.27, standard deviation $0.09 (34% of the mean);
- the too-easy gate: S0 passed all 8 and the median agent time (141 s) is above the landing suite (about 60 s), so the literal gate does not trip; the memorisation probe marked all 8 clean. The tasks are the most token-hungry of the three repos (361k per task) despite the short suite.
