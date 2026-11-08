# S2 run fake-s2-langchain-v1-854ee7 (FAKE AGENT, synthetic tokens)

- Workload: langchain_v1 at 98e4a0bd185c; suite: uv run --no-sync pytest tests/unit_tests --disable-socket --allow-unix-socket --benchmark-disable; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-fake (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 425.0 s to last landing; reported throttle waits 0.0 s; load 1.24 at start, 2.13 at end
- CPU-seconds: agents 9.3, landing suites 599.3 (8 runs), agents' own pytest 0 (0 runs, 0 full)
- Tokens: input 800, cache write 1.6k, cache read 8.0k, output 400, total 10.8k; cache writes 15.4% of input-side tokens and None of cost
- Cost: computed $0.00 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.08; difference $-0.0800 (-100.0%); no price for ['claude-fake']
- Tools: {'Read': 16, 'Edit': 8, 'Bash': 8}; exploration before the first edit: 32 tokens
- Tokens per hidden-test-passing task: 1.4k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 0, 'passed': 0, 'failed': 0}
- Test slot: 18 full-suite runs, 0 overlaps; files seen by more than one task: 1 via Read, about 1 via Bash
- Egress: allowed {}, blocked 0 

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| fork-agent | agent-1 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 6.1 | 0.73 | Read:2 Edit:1 Bash:1 | clean |
| final-response-stream | agent-2 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 4.04 | 0.72 | Read:2 Edit:1 Bash:1 | clean |
| middleware-errors | agent-3 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 6.91 | 0.8 | Read:2 Edit:1 Bash:1 | clean |
| early-return | agent-4 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 3.84 | 0.68 | Read:2 Edit:1 Bash:1 | clean |
| hitl-decision-ids | agent-4 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 5.95 | 0.27 | Read:2 Edit:1 Bash:1 | clean |
| hitl-decision-record | agent-2 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 5.79 | 0.34 | Read:2 Edit:1 Bash:1 | clean |
| limit-exit-marker | agent-1 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 4.19 | 0.29 | Read:2 Edit:1 Bash:1 | clean |
| pii-pseudonymize | agent-3 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 2.84 | 0.32 | Read:2 Edit:1 Bash:1 | clean |
