# S4 run s4-18ae39

- Workload: fastmcp-v2 at 6884153bfe5b; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 3; flaky (passed on a rerun): 1 [('scoring', 'tests/test_hidden_task_by_id.py::test_cancel_through_a_recovered_handle')]; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 2430.7 s until every agent stopped; 2430.7 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.44 at start, 1.81 at end
- CPU-seconds: agents 2622.5, landing suites 3695.0 (8 runs), agents' own pytest 2359.3 (40 runs, 2 full)
- Tokens: input 262, cache write 352.2k, cache read 5.47M, output 92.6k, total 5.91M; cache writes 6.0% of input-side tokens and 48.9% of cost
- Cost: computed $2.88 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.88; difference $-0.0002 (-0.006%)
- Tools: {'Bash': 120, 'Read': 3, 'Write': 2, 'bash': 1}; exploration before the first edit: 1.21M tokens
- Tokens per hidden-test-passing task: 739.1k; wasted (never landed): 0; rework (fix rounds): 289.6k over 1 rounds
- Conflicts: 1; red suites at landing: 0; rejections: {'conflict': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 71, 'passed': 71, 'failed': 0}
- Test slot: 21 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 3 via Bash
- Egress: allowed {'api.anthropic.com': 30}, blocked 88 ['github.com', 'pypi.org', 'raw.githubusercontent.com']
- Lease compliance: {'changed_files': 39, 'inside_lease': 3, 'share': 0.077}

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| provider-cache | agent-1 | landed | pass | 1 | conflict | 1.29M | 211.5k | $0.57 | 23 | 870.19 | 794.63 | Bash:21 | guessable |
| mount-no-middleware | agent-2 | landed | pass | 0 | - | 1.61M | 278.7k | $0.53 | 31 | 598.48 | 527.28 | Bash:30 | guessable |
| openapi-client-factory | agent-3 | landed | pass | 0 | - | 301.0k | 45.3k | $0.23 | 10 | 109.83 | 56.5 | Bash:8 bash:1 | clean |
| sync-tool-cancel | agent-4 | landed | pass | 0 | - | 874.0k | 63.8k | $0.40 | 23 | 910.58 | 1080.15 | Bash:22 | clean |
| template-transform | agent-3 | landed | pass | 0 | - | 991.0k | 317.6k | $0.53 | 21 | 205.77 | 52.05 | Bash:15 Read:3 Write:2 | guessable |
| tool-tree | agent-2 | landed | pass | 0 | - | 180.5k | 39.4k | $0.20 | 6 | 52.84 | 11.97 | Bash:5 | clean |
| openapi-refresh | agent-3 | landed | pass | 0 | - | 422.9k | 121.6k | $0.25 | 13 | 147.9 | 82.33 | Bash:12 | clean |
| task-by-id | agent-4 | landed | pass | 0 | - | 237.2k | 129.9k | $0.18 | 8 | 45.83 | 12.38 | Bash:7 | guessable |
