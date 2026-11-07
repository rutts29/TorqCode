# S0 run calibration-fd338b

- Workload: tasks-heavy at 9d8f9a372cc5; suite: python -m pytest tests; quarantined tests: 0; flaky in scoring: 0 
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 956.0 s to last landing; reported throttle waits 0.0 s; load 8.87 at start, 10.09 at end
- CPU-seconds: agents 164.0, landing suites 76.1 (8 runs), agents' own pytest 73.1 (19 runs, 10 full)
- Tokens: input 122, cache write 133.8k, cache read 1.02M, output 53.8k, total 1.21M; cache writes 11.6% of input-side tokens and 45.5% of cost
- Cost: computed $1.18 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $1.18; difference $+0.0001 (0.012%)
- Tools: {'Bash': 53}; exploration before the first edit: 258.1k tokens
- Tokens per hidden-test-passing task: 150.8k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 57, 'passed': 57, 'failed': 0}
- Test slot: 28 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 7 via Bash
- Egress: allowed {'api.anthropic.com': 24}, blocked 0 

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| print-json | agent-1 | landed | pass | 0 | - | 90.5k | 26.8k | $0.12 | 5 | 69.92 | 31.53 | Bash:4 | memorised |
| console-pager | agent-1 | landed | pass | 0 | - | 256.2k | 40.9k | $0.15 | 13 | 285.67 | 23.53 | Bash:12 | memorised |
| console-status | agent-1 | landed | pass | 0 | - | 77.5k | 24.5k | $0.09 | 5 | 41.78 | 11.5 | Bash:4 | memorised |
| progress-file-io | agent-1 | landed | pass | 0 | - | 146.1k | 40.2k | $0.20 | 7 | 85.14 | 12.35 | Bash:6 | memorised |
| progress-columns | agent-1 | landed | pass | 0 | - | 238.7k | 26.2k | $0.19 | 11 | 97.82 | 24.69 | Bash:10 | memorised |
| table-vertical | agent-1 | landed | pass | 0 | - | 225.7k | 58.1k | $0.16 | 11 | 85.65 | 26.66 | Bash:10 | memorised |
| prompt-module | agent-1 | landed | pass | 0 | - | 75.3k | 12.8k | $0.13 | 4 | 57.96 | 10.87 | Bash:3 | memorised |
| logging-handler | agent-1 | landed | pass | 0 | - | 96.2k | 28.6k | $0.14 | 5 | 74.16 | 19.88 | Bash:4 | memorised |
