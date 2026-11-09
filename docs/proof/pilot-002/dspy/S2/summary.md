# S2 run s2-872d83

**development rerun (in-sample, A7): never pooled with the pilot**

- Workload: dspy at c4005960089a; suite: uv run --no-sync pytest tests -m 'not extra and not deno' --ignore=tests/signatures/test_adapter_image.py --ignore=tests/examples; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 6/8 tasks pass (75%); landed: 8/8
- Wall-clock: 1169.3 s until every agent stopped; 1169.3 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 0.55 at start, 1.9 at end
- CPU-seconds: agents 323.8, landing suites 1868.2 (8 runs), agents' own pytest 243.3 (28 runs, 0 full)
- Tokens: input 182, cache write 250.8k, cache read 2.66M, output 85.4k, total 3.00M; cache writes 8.6% of input-side tokens and 47.2% of cost
- Cost: computed $2.12 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.12; difference $-0.0001 (-0.004%)
- Tools: {'Bash': 82}; exploration before the first edit: 551.6k tokens
- Tokens per hidden-test-passing task: 499.3k; wasted (never landed): 0; rework (fix rounds): 563.8k over 2 rounds
- Conflicts: 2; red suites at landing: 0; rejections: {'conflict': 2}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 49, 'passed': 49, 'failed': 0}
- Test slot: 20 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 14 via Bash
- Egress: allowed {'api.anthropic.com': 30}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 2; naming a test 0, naming files only 2, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (8 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 2, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| evaluate-latency | agent-1 | landed | pass | 0 | - | 129.6k | 48.4k | $0.15 | 6 | 40.7 | 8.94 | Bash:5 | clean |
| stream-adapter-protocol | agent-2 | landed | pass | 0 | - | 322.9k | 58.0k | $0.26 | 11 | 84.89 | 25.66 | Bash:10 | clean |
| stream-cancel | agent-3 | landed | FAIL | 1 | conflict | 1.29M | 122.3k | $0.65 | 24 | 596.54 | 169.5 | Bash:22 | guessable |
| settings-json | agent-4 | landed | FAIL | 0 | - | 241.3k | 69.1k | $0.19 | 11 | 62.16 | 11.79 | Bash:10 | clean |
| evaluate-partial | agent-1 | landed | pass | 0 | - | 334.2k | 120.2k | $0.26 | 13 | 129.11 | 38.14 | Bash:12 | guessable |
| parallel-rate-limit | agent-4 | landed | pass | 1 | conflict | 246.4k | 29.6k | $0.18 | 10 | 69.51 | 15.97 | Bash:8 | guessable |
| fs-tools | agent-2 | landed | pass | 0 | - | 167.8k | 25.5k | $0.24 | 7 | 98.08 | 12.33 | Bash:6 | clean |
| tool-approval | agent-1 | landed | pass | 0 | - | 267.8k | 78.4k | $0.21 | 10 | 85.72 | 37.17 | Bash:9 | clean |
