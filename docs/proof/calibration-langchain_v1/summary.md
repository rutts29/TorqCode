# S0 run s0-langchain-v1-3df8db

- Workload: langchain_v1 at 98e4a0bd185c; suite: uv run --no-sync pytest tests/unit_tests --disable-socket --allow-unix-socket --benchmark-disable; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 1713.5 s to last landing; reported throttle waits 0.0 s; load 1.71 at start, 2.06 at end
- CPU-seconds: agents 599.7, landing suites 604.2 (8 runs), agents' own pytest 316.5 (22 runs, 10 full)
- Tokens: input 200, cache write 254.9k, cache read 2.55M, output 84.7k, total 2.89M; cache writes 9.1% of input-side tokens and 48.0% of cost
- Cost: computed $2.12 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.12; difference $+0.0000 (0.002%)
- Tools: {'Bash': 94}; exploration before the first edit: 808.7k tokens
- Tokens per hidden-test-passing task: 361.4k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 75, 'passed': 75, 'failed': 0}
- Test slot: 28 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 24}, blocked 0 

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| fork-agent | agent-1 | landed | pass | 0 | - | 171.0k | 67.1k | $0.16 | 8 | 122.59 | 62.74 | Bash:7 | clean |
| final-response-stream | agent-1 | landed | pass | 0 | - | 626.7k | 319.2k | $0.37 | 19 | 158.89 | 53.49 | Bash:18 | clean |
| middleware-errors | agent-1 | landed | pass | 0 | - | 306.0k | 55.4k | $0.25 | 10 | 108.82 | 38.21 | Bash:9 | clean |
| early-return | agent-1 | landed | pass | 0 | - | 335.4k | 65.5k | $0.23 | 13 | 332.13 | 226.12 | Bash:12 | clean |
| hitl-decision-ids | agent-1 | landed | pass | 0 | - | 236.5k | 60.1k | $0.20 | 10 | 62.89 | 12.95 | Bash:9 | clean |
| hitl-decision-record | agent-1 | landed | pass | 0 | - | 589.7k | 73.3k | $0.34 | 20 | 235.37 | 110.33 | Bash:19 | clean |
| limit-exit-marker | agent-1 | landed | pass | 0 | - | 169.1k | 30.7k | $0.18 | 7 | 85.82 | 33.62 | Bash:6 | clean |
| pii-pseudonymize | agent-1 | landed | pass | 0 | - | 456.8k | 137.4k | $0.39 | 15 | 181.16 | 58.11 | Bash:14 | clean |
