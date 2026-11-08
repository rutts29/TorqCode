# S2 run fake-s2-dspy-8b298a (FAKE AGENT, synthetic tokens)

- Workload: dspy at c4005960089a; suite: uv run --no-sync pytest tests -m 'not extra and not deno' --ignore=tests/signatures/test_adapter_image.py --ignore=tests/examples; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-fake (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 1173.7 s to last landing; reported throttle waits 0.0 s; load 2.0 at start, 1.79 at end
- CPU-seconds: agents 7.2, landing suites 1985.1 (8 runs), agents' own pytest 0 (0 runs, 0 full)
- Tokens: input 1.0k, cache write 2.0k, cache read 10.0k, output 500, total 13.5k; cache writes 15.4% of input-side tokens and None of cost
- Cost: computed $0.00 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.10; difference $-0.1000 (-100.0%); no price for ['claude-fake']
- Tools: {'Read': 20, 'Edit': 10, 'Bash': 10}; exploration before the first edit: 32 tokens
- Tokens per hidden-test-passing task: 1.7k; wasted (never landed): 0; rework (fix rounds): 2.7k over 2 rounds
- Conflicts: 2; red suites at landing: 0; rejections: {'conflict': 2}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 0, 'passed': 0, 'failed': 0}
- Test slot: 18 full-suite runs, 0 overlaps; files seen by more than one task: 1 via Read, about 1 via Bash
- Egress: allowed {}, blocked 0 

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| evaluate-latency | agent-1 | landed | pass | 1 | conflict | 2.7k | 4 | $0.02 | 6 | 6.45 | 0.61 | Read:4 Edit:2 Bash:2 | clean |
| evaluate-partial | agent-2 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 3.18 | 0.39 | Read:2 Edit:1 Bash:1 | guessable |
| parallel-rate-limit | agent-3 | landed | pass | 1 | conflict | 2.7k | 4 | $0.02 | 6 | 6.16 | 0.65 | Read:4 Edit:2 Bash:2 | guessable |
| stream-adapter-protocol | agent-4 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 3.94 | 0.35 | Read:2 Edit:1 Bash:1 | clean |
| stream-cancel | agent-2 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 3.14 | 0.22 | Read:2 Edit:1 Bash:1 | guessable |
| tool-approval | agent-4 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 2.93 | 0.24 | Read:2 Edit:1 Bash:1 | clean |
| fs-tools | agent-3 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 4.19 | 0.23 | Read:2 Edit:1 Bash:1 | clean |
| settings-json | agent-2 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 5.53 | 0.23 | Read:2 Edit:1 Bash:1 | clean |
