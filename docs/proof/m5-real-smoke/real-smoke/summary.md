# S0 run real-smoke-4065c4

- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 1/1 tasks pass (100%); landed: 1/1
- Wall-clock: 51.2 s to last landing; reported throttle waits 0.0 s; load 5.36 at start, 6.63 at end
- CPU-seconds: agents 15.7, landing suites 8.7 (1 runs), agents' own pytest 7.1 (1 runs, 1 full)
- Tokens: input 8, cache write 14.2k, cache read 40.3k, output 910, total 55.4k; list-price cost $0.07
- Tokens per hidden-test-passing task: 55.4k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 2, 'passed': 2, 'failed': 0}
- Test slot: 5 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 6}, blocked 0 

| task | agent | status | hidden | fix rounds | rejections | tokens | cost | turns | agent s | cpu s |
|---|---|---|---|---|---|---|---|---|---|---|
| proxy-isatty | agent-1 | landed | pass | 0 | - | 55.4k | $0.07 | 4 | 28.89 | 13.16 |
