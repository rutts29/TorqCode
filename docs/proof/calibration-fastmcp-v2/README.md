# S0 calibration, fastmcp-v2 (2026-11-09)

Protocol §5.2 and A1: the calibration run of the harder fastmcp set (`bench/workloads/fastmcp-v2/`, same pin as fastmcp), one real Sonnet 5.5 agent, all 8 tasks in sequence, on the development box (load 0.24 at start, 2.37 at end). Labelled calibration; never in a measured table. Command:

    uv run bench/harness/run.py --workload bench/workloads/fastmcp-v2 --setup S0 --tasks all --out .work/bench/cal/s0-fastmcp-v2 --usage-gate 90

Result: 8/8 landed, 8/8 hidden tests pass, no rejections, $2.73, 62 minutes to the last landing.

| task | cost | agent s | turns | probe |
|---|---|---|---|---|
| provider-cache | $0.55 | 350 | 21 | guessable |
| mount-no-middleware | $0.47 | 289 | 21 | guessable |
| openapi-client-factory | $0.25 | 147 | 11 | clean |
| sync-tool-cancel | $0.30 | 488 | 14 | clean |
| template-transform | $0.48 | 198 | 18 | guessable |
| tool-tree | $0.19 | 48 | 6 | clean |
| openapi-refresh | $0.24 | 108 | 11 | clean |
| task-by-id | $0.23 | 190 | 15 | guessable |

Against the first fastmcp set (`docs/proof/calibration-fastmcp/`): cost per task $0.34 ± $0.14 against $0.25 ± $0.06 (+36%), tokens per task 595k against 411k, most turns 21 against 16, median agent time 194 s against 186 s, longest 488 s against 434 s. The too-easy gate as worded (all 8 pass, median agent time near the landing suite of about 256 s) still trips: on fastmcp the comparison is dominated by the suite length, since any task an agent finishes in under four minutes trips it whatever its size. Decision in protocol amendment A5.

What it sets: `--task-timeout` = max(900, 2 × 488) + 3 × 256 = 1744 → 1750 s; turns 1.5 × 21 = 32, floor 60 decides.
