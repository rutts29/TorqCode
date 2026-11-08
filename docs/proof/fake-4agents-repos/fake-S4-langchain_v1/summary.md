# S4 run fake-s4-langchain-v1-9d4384 (FAKE AGENT, synthetic tokens)

- Workload: langchain_v1 at 98e4a0bd185c; suite: uv run --no-sync pytest tests/unit_tests --disable-socket --allow-unix-socket --benchmark-disable; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-fake (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 370.7 s to last landing; reported throttle waits 0.0 s; load 2.13 at start, 1.74 at end
- CPU-seconds: agents 8.8, landing suites 516.2 (8 runs), agents' own pytest 0 (0 runs, 0 full)
- Tokens: input 800, cache write 1.6k, cache read 8.0k, output 400, total 10.8k; cache writes 15.4% of input-side tokens and None of cost
- Cost: computed $0.00 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.08; difference $-0.0800 (-100.0%); no price for ['claude-fake']
- Tools: {'Read': 16, 'Edit': 8, 'Bash': 8}; exploration before the first edit: 32 tokens
- Tokens per hidden-test-passing task: 1.4k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 0, 'passed': 0, 'failed': 0}
- Test slot: 18 full-suite runs, 0 overlaps; files seen by more than one task: 1 via Read, about 1 via Bash
- Egress: allowed {}, blocked 0 
- Lease compliance: {'changed_files': 16, 'inside_lease': 0, 'share': 0.0}

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| fork-agent | agent-1 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 5.65 | 0.31 | Read:2 Edit:1 Bash:1 | clean |
| final-response-stream | agent-2 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 4.24 | 0.87 | Read:2 Edit:1 Bash:1 | clean |
| middleware-errors | agent-3 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 6.5 | 0.49 | Read:2 Edit:1 Bash:1 | clean |
| early-return | agent-4 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 4.09 | 0.91 | Read:2 Edit:1 Bash:1 | clean |
| hitl-decision-ids | agent-4 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 5.95 | 0.3 | Read:2 Edit:1 Bash:1 | clean |
| hitl-decision-record | agent-2 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 5.75 | 0.31 | Read:2 Edit:1 Bash:1 | clean |
| limit-exit-marker | agent-1 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 4.14 | 0.27 | Read:2 Edit:1 Bash:1 | clean |
| pii-pseudonymize | agent-3 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 2.78 | 0.27 | Read:2 Edit:1 Bash:1 | clean |
