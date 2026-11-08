# S4 run fake-s4-dspy-70c57e (FAKE AGENT, synthetic tokens)

- Workload: dspy at c4005960089a; suite: uv run --no-sync pytest tests -m 'not extra and not deno' --ignore=tests/signatures/test_adapter_image.py --ignore=tests/examples; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-fake (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 1164.6 s to last landing; reported throttle waits 0.0 s; load 1.79 at start, 1.75 at end
- CPU-seconds: agents 7.3, landing suites 1973.8 (8 runs), agents' own pytest 0 (0 runs, 0 full)
- Tokens: input 1.0k, cache write 2.0k, cache read 10.0k, output 500, total 13.5k; cache writes 15.4% of input-side tokens and None of cost
- Cost: computed $0.00 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.10; difference $-0.1000 (-100.0%); no price for ['claude-fake']
- Tools: {'Read': 20, 'Edit': 10, 'Bash': 10}; exploration before the first edit: 32 tokens
- Tokens per hidden-test-passing task: 1.7k; wasted (never landed): 0; rework (fix rounds): 2.7k over 2 rounds
- Conflicts: 2; red suites at landing: 0; rejections: {'conflict': 2}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 0, 'passed': 0, 'failed': 0}
- Test slot: 18 full-suite runs, 0 overlaps; files seen by more than one task: 1 via Read, about 1 via Bash
- Egress: allowed {}, blocked 0 
- Lease compliance: {'changed_files': 23, 'inside_lease': 0, 'share': 0.0}

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| evaluate-latency | agent-1 | landed | pass | 1 | conflict | 2.7k | 4 | $0.02 | 6 | 6.25 | 0.64 | Read:4 Edit:2 Bash:2 | clean |
| evaluate-partial | agent-2 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 3.36 | 0.4 | Read:2 Edit:1 Bash:1 | guessable |
| parallel-rate-limit | agent-3 | landed | pass | 1 | conflict | 2.7k | 4 | $0.02 | 6 | 6.28 | 0.64 | Read:4 Edit:2 Bash:2 | guessable |
| stream-adapter-protocol | agent-4 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 4.09 | 0.46 | Read:2 Edit:1 Bash:1 | clean |
| stream-cancel | agent-2 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 3.13 | 0.22 | Read:2 Edit:1 Bash:1 | guessable |
| tool-approval | agent-4 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 2.88 | 0.23 | Read:2 Edit:1 Bash:1 | clean |
| fs-tools | agent-1 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 4.18 | 0.23 | Read:2 Edit:1 Bash:1 | clean |
| settings-json | agent-3 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 5.49 | 0.26 | Read:2 Edit:1 Bash:1 | clean |
