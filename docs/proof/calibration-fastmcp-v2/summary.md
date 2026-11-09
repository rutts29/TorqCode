# S0 run s0-fastmcp-v2-5455f0

- Workload: fastmcp-v2 at 6884153bfe5b; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 3; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 3746.5 s until every agent stopped; 3746.5 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 0.24 at start, 2.37 at end
- CPU-seconds: agents 2746.7, landing suites 3680.7 (8 runs), agents' own pytest 2210.7 (50 runs, 6 full)
- Tokens: input 226, cache write 348.7k, cache read 4.32M, output 90.5k, total 4.76M; cache writes 7.5% of input-side tokens and 51.0% of cost
- Cost: computed $2.73 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.73; difference $+0.0001 (0.003%)
- Tools: {'Bash': 108, 'Read': 1}; exploration before the first edit: 1.36M tokens
- Tokens per hidden-test-passing task: 594.8k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 71, 'passed': 71, 'failed': 0}
- Test slot: 24 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 2 via Bash
- Egress: allowed {'api.anthropic.com': 24}, blocked 91 ['github.com', 'pypi.org', 'raw.githubusercontent.com']

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| provider-cache | agent-1 | landed | pass | 0 | - | 991.4k | 274.5k | $0.55 | 21 | 349.78 | 629.08 | Bash:20 | guessable |
| mount-no-middleware | agent-1 | landed | pass | 0 | - | 1.07M | 274.5k | $0.47 | 21 | 289.24 | 549.17 | Bash:20 | guessable |
| openapi-client-factory | agent-1 | landed | pass | 0 | - | 384.9k | 44.9k | $0.25 | 11 | 147.48 | 93.25 | Bash:10 | clean |
| sync-tool-cancel | agent-1 | landed | pass | 0 | - | 475.6k | 63.8k | $0.30 | 14 | 487.85 | 1148.0 | Bash:13 | clean |
| template-transform | agent-1 | landed | pass | 0 | - | 838.3k | 343.6k | $0.48 | 18 | 198.1 | 149.48 | Bash:17 | guessable |
| tool-tree | agent-1 | landed | pass | 0 | - | 180.6k | 38.9k | $0.19 | 6 | 48.06 | 12.61 | Bash:5 | clean |
| openapi-refresh | agent-1 | landed | pass | 0 | - | 350.0k | 161.8k | $0.24 | 11 | 108.16 | 50.76 | Bash:10 | clean |
| task-by-id | agent-1 | landed | pass | 0 | - | 470.0k | 162.3k | $0.23 | 15 | 190.0 | 110.14 | Bash:13 Read:1 | guessable |
