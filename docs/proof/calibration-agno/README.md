# Calibration of `agno`: one agent alone, 2026-11-10

One S0 invocation per task, each from a fresh trunk at the pin, on the development box, with the other set's calibration and builders running beside it (load 2 to 4.5); the login token was too short for a new task for about 40 minutes in the middle. This is not the single serial S0 run of protocol §5.2: it sets the timeouts and gives a labelled reference line, and is never tested against S2 or S3 (protocol A12 item 4). Model claude-sonnet-5-5, headless.

| task | hidden tests | agent's active time | turns | tokens | cost at list price | hidden tests not passed |
|---|---|---|---|---|---|---|
| steer-run | pass (8/8) | 600 s | 24 | 1.04M | $0.55 | - |
| output-parse-error | FAIL (11/12) | 494 s | 53 | 2.88M | $0.84 | test_continue_run_fails_the_same_way |
| workflow-hooks | pass (9/9) | 547 s | 27 | 1.51M | $0.64 | - |
| replay-fixtures | pass (6/6) | 239 s | 17 | 0.62M | $0.33 | - |
| background-summary | pass (9/9) | 263 s | 18 | 0.57M | $0.25 | - |
| refresh-tools | pass (9/9) | 500 s | 40 | 1.95M | $0.60 | - |
| trailing-context | pass (8/8) | 129 s | 15 | 0.47M | $0.28 | - |
| multi-workflow-tools | pass (8/8) | 206 s | 10 | 0.27M | $0.21 | - |

7 of 8 tasks pass every hidden test; total $3.70; longest active time 600 s, most turns 53, median active time 494 s.

**Timeouts set from this** (`bench/harness/workloads.json`): task timeout max(900, 2 x 600) + 3 x the gate's median (157.5 s) = 1700 s of the agent's active time; turns max(60, 2 x 53) = 110; suite timeout 3 x 157.5 = 475 s. The run folders are on the volume under `calibration-agno/`; each task's own summary is beside this file.
