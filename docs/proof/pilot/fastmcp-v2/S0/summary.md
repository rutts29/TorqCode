# S0 run s0-035ed6

- Workload: fastmcp-v2 at 6884153bfe5b; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 3; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 3364.9 s until every agent stopped; 3364.9 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 0.9 at start, 2.44 at end
- CPU-seconds: agents 1046.6, landing suites 3481.6 (8 runs), agents' own pytest 935.0 (31 runs, 3 full)
- Tokens: input 208, cache write 339.3k, cache read 3.77M, output 89.7k, total 4.20M; cache writes 8.3% of input-side tokens and 51.6% of cost
- Cost: computed $2.63 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.63; difference $-0.0000 (-0.0%)
- Tools: {'Bash': 97, 'Read': 1}; exploration before the first edit: 1.27M tokens
- Tokens per hidden-test-passing task: 525.0k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 72, 'passed': 72, 'failed': 0}
- Test slot: 21 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 2 via Bash
- Egress: allowed {'api.anthropic.com': 24}, blocked 66 ['github.com', 'pypi.org', 'raw.githubusercontent.com']

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| provider-cache | agent-1 | landed | pass | 0 | - | 798.9k | 205.7k | $0.48 | 15 | 241.22 | 311.82 | Bash:13 Read:1 | guessable |
| mount-no-middleware | agent-1 | landed | pass | 0 | - | 876.5k | 276.0k | $0.39 | 21 | 135.35 | 45.6 | Bash:20 | guessable |
| openapi-client-factory | agent-1 | landed | pass | 0 | - | 304.9k | 44.8k | $0.24 | 9 | 139.78 | 83.27 | Bash:8 | clean |
| sync-tool-cancel | agent-1 | landed | pass | 0 | - | 553.3k | 66.3k | $0.33 | 16 | 444.41 | 323.43 | Bash:15 | clean |
| template-transform | agent-1 | landed | pass | 0 | - | 765.7k | 427.7k | $0.50 | 18 | 250.55 | 104.09 | Bash:17 | guessable |
| tool-tree | agent-1 | landed | pass | 0 | - | 183.3k | 38.9k | $0.20 | 6 | 77.49 | 36.17 | Bash:5 | clean |
| openapi-refresh | agent-1 | landed | pass | 0 | - | 440.5k | 131.7k | $0.27 | 13 | 159.36 | 93.39 | Bash:12 | clean |
| task-by-id | agent-1 | landed | pass | 0 | - | 276.8k | 74.8k | $0.22 | 8 | 92.64 | 44.72 | Bash:7 | guessable |
