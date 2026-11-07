# S0 calibration, fastmcp (2026-11-07)

Protocol §5.2, amendment A1: the calibration run of the fastmcp workload, one real Sonnet 5.5 agent, all 8 tasks in sequence, on the development box (4 cores, 7.7 GB; load 0.29 at start, 2.16 at end, nothing else running). Labelled calibration; never in a measured table. Command:

    uv run bench/harness/run.py --workload bench/workloads/fastmcp --setup S0 --tasks all --out .work/bench/cal/s0-fastmcp --usage-gate 90

Files: `summary.md` and `run.json` (schema 2, the harness's own report), `logs/` (every agent session as Claude Code's stream-json, plus stderr), `landed-diffs/`, `CLAUDE.md.used` (the instruction file the agent saw).

Result in one line: 8/8 landed, 8/8 hidden tests pass, one rejection (`server-stop`, a real regression in five uvicorn logging tests, the same five on the automatic rerun, fixed in one round), $2.01, 70 minutes to the last landing.

What it sets (written into `bench/harness/workloads.json` and `docs/benchmark/protocol.md` §1 after all three calibrations):

- longest agent time 434 s, most turns 16, so `--max-turns` 60 stays (floor);
- per-task cost $0.17–0.35, mean $0.25, standard deviation $0.06 (24% of the mean);
- the too-easy gate: S0 passed all 8, median agent time 188 s against a landing suite of about 280 s. Read literally, the gate trips; see the discussion in the protocol's amendment list once all three workloads are in.
