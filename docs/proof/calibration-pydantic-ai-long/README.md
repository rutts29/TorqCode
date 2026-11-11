# Calibration of `pydantic-ai-long`: one agent alone, 2026-11-11

One S0 invocation per task, each from a fresh trunk at the pin, on the development box while fake-agent runs and builders took turns with it. Not the single serial S0 run of protocol §5.2: it sets the timeouts and gives a labelled reference line (protocol A12 item 4). Model claude-sonnet-5-5, headless. `fallback-attempts` has three complete runs: the harness's secret scan took a token-shaped fixture of pydantic-ai's own tests for a leak and exited 1 after a finished run, and the loop ran the task again (fixed in ebcc7b4); all three are listed, and a fourth was stopped part-way.

| task | run | hidden tests | agent's active time | turns | tokens | cost at list price |
|---|---|---|---|---|---|---|
| fallback-attempts | fallback-attempts-try7 | pass (11/11) | 850 s | 59 | 6.85M | $1.77 |
| fallback-attempts | fallback-attempts-try8 | pass (11/11) | 1340 s | 79 | 10.09M | $2.15 |
| fallback-attempts | fallback-attempts-try9 | pass (11/11) | 608 s | 51 | 5.05M | $1.39 |
| run-timeout | run-timeout-try0 | pass (14/14) | 657 s | 40 | 2.88M | $0.96 |
| approval-reviewer | approval-reviewer-try0 | pass (31/31) | 363 s | 24 | 1.58M | $0.76 |
| detect-loops | detect-loops-try0 | pass (27/27) | 463 s | 38 | 3.43M | $1.15 |
| artifact-scanner | artifact-scanner-try0 | pass (16/16) | 427 s | 24 | 2.04M | $1.08 |

Every run passes every hidden test. Longest active time 1340 s, most turns 79. The tasks were expected to take a lone agent 30 to 90 minutes; they take 6 to 22.

**Timeouts set from this** (`bench/harness/workloads.json`): task timeout max(900, 2 x 1340) + 3 x the gate's median (154.8 s) = 3150 s of active time; turns max(60, 2 x 79) = 160; suite timeout 3 x 154.8 = 465 s.
