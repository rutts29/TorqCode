# S0 run s0-dspy-f1b191

- Workload: dspy at c4005960089a; suite: uv run --no-sync pytest tests -m 'not extra and not deno' --ignore=tests/signatures/test_adapter_image.py --ignore=tests/examples; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 1
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 7/8 tasks pass (88%); landed: 8/8
- Wall-clock: 4748.2 s to last landing; reported throttle waits 0.0 s; load 2.07 at start, 1.71 at end
- CPU-seconds: agents 302.9, landing suites 2669.9 (10 runs), agents' own pytest 214.9 (24 runs, 0 full)
- Tokens: input 164, cache write 217.9k, cache read 2.16M, output 79.5k, total 2.46M; cache writes 9.2% of input-side tokens and 46.3% of cost
- Cost: computed $1.88 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $1.88; difference $+0.0000 (0.003%)
- Tools: {'Bash': 73}; exploration before the first edit: 454.3k tokens
- Tokens per hidden-test-passing task: 351.3k; wasted (never landed): 0; rework (fix rounds): 323.6k over 1 rounds
- Conflicts: 0; red suites at landing: 1; rejections: {'red_suite': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 49, 'passed': 49, 'failed': 0}
- Test slot: 22 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 13 via Bash
- Egress: allowed {'api.anthropic.com': 31}, blocked 0 

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| evaluate-latency | agent-1 | landed | pass | 0 | - | 140.8k | 46.0k | $0.13 | 7 | 47.24 | 9.51 | Bash:6 | clean |
| evaluate-partial | agent-1 | landed | pass | 0 | - | 302.1k | 66.7k | $0.25 | 12 | 141.42 | 48.8 | Bash:11 | guessable |
| parallel-rate-limit | agent-1 | landed | pass | 0 | - | 104.4k | 26.5k | $0.14 | 5 | 45.0 | 8.37 | Bash:4 | guessable |
| stream-adapter-protocol | agent-1 | landed | pass | 0 | - | 441.9k | 89.2k | $0.27 | 15 | 1218.72 | 96.69 | Bash:14 | clean |
| stream-cancel | agent-1 | landed | FAIL | 1 | red_suite | 925.6k | 90.9k | $0.57 | 18 | 1359.47 | 69.32 | Bash:16 | guessable |
| tool-approval | agent-1 | landed | pass | 0 | - | 186.2k | 51.6k | $0.17 | 8 | 85.15 | 37.87 | Bash:7 | clean |
| fs-tools | agent-1 | landed | pass | 0 | - | 182.7k | 55.9k | $0.19 | 9 | 83.39 | 11.02 | Bash:8 | clean |
| settings-json | agent-1 | landed | pass | 0 | - | 175.3k | 27.5k | $0.15 | 8 | 66.5 | 17.51 | Bash:7 | clean |
