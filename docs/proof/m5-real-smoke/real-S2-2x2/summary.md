# S2 run real-s2-2x2-0d92ed

- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 2
- Hidden tests: 2/2 tasks pass (100%); landed: 2/2
- Wall-clock: 106.0 s to last landing; reported throttle waits 0.0 s; load 4.12 at start, 5.54 at end
- CPU-seconds: agents 60.1, landing suites 17.0 (2 runs), agents' own pytest 18.9 (3 runs, 3 full)
- Tokens: input 32, cache write 19.3k, cache read 219.9k, output 4.8k, total 244.1k; list-price cost $0.15
- Tokens per hidden-test-passing task: 122.0k; wasted (never landed): 0; rework (fix rounds): 76.5k over 1 rounds
- Conflicts: 1; red suites at landing: 0; rejections: {'conflict': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 9, 'passed': 9, 'failed': 0}
- Test slot: 9 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 3 via Bash
- Egress: allowed {'api.anthropic.com': 9}, blocked 0 

| task | agent | status | hidden | fix rounds | rejections | tokens | cost | turns | agent s | cpu s |
|---|---|---|---|---|---|---|---|---|---|---|
| tty-interactive | agent-1 | landed | pass | 1 | conflict | 157.0k | $0.09 | 9 | 91.66 | 43.61 |
| print-empty-end | agent-2 | landed | pass | 0 | - | 87.1k | $0.06 | 6 | 37.21 | 15.22 |
