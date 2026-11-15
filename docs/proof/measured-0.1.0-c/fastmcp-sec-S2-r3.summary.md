# S2 run s2-r3-959851

**label: 0.1.0 measured (c), in-sample**

- Workload: fastmcp-sec at 455c911ba93a; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 4; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 1766.1 s until every agent stopped; 1766.1 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.34 at start, 2.76 at end
- CPU-seconds: agents 1954.7, landing suites 2522.8 (8 runs), agents' own pytest 1545.2 (34 runs, 2 full)
- Tokens: input 214, cache write 261.3k, cache read 3.48M, output 57.9k, total 3.80M; cache writes 7.0% of input-side tokens and 53.0% of cost
- Cost: computed $1.97 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $1.97; difference $-0.0000 (-0.002%)
- Tools: {'Bash': 99}; exploration before the first edit: 761.3k tokens
- Tokens per hidden-test-passing task: 474.5k; wasted (never landed): 0; rework (fix rounds): 183.7k over 1 rounds
- Conflicts: 1; red suites at landing: 0; rejections: {'conflict': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 63, 'passed': 63, 'failed': 0}
- Test slot: 20 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 4 via Bash
- Egress: allowed {'api.anthropic.com': 28}, blocked 53 ['api.example.com', 'github.com', 'pypi.org', 'raw.githubusercontent.com']
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 1; naming a test 0, naming the conflicting landings 0, naming files only 1, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (8 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 1, broken-trunk events 0, regressions 0
- Conflicts: 1 conflict rejections, 0 found at workspace_sync first; 1 resolve rounds, 1 resolved and landed; rework 183,725 tokens, $0.0398, 4.6 min; left unresolved 0; conflict-marker lines on trunk 0 (8 of 8 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| component-manager-auth | agent-1 | landed | pass | 0 | - | 521.2k | 131.3k | $0.31 | 14 | 342.75 | 266.97 | Bash:13 | - |
| hashed-tool-visibility | agent-2 | landed | pass | 0 | - | 1.03M | 129.2k | $0.41 | 23 | 416.4 | 371.94 | Bash:22 | - |
| transform-auth-recheck | agent-3 | landed | pass | 1 | conflict | 713.2k | 124.2k | $0.31 | 20 | 785.86 | 837.25 | Bash:18 | - |
| sse-host-origin | agent-4 | landed | pass | 0 | - | 204.6k | 64.5k | $0.10 | 8 | 49.55 | 25.39 | Bash:7 | - |
| openapi-undeclared-args | agent-4 | landed | pass | 0 | - | 345.5k | 96.4k | $0.20 | 12 | 136.28 | 151.89 | Bash:11 | - |
| client-schema-eval | agent-1 | landed | pass | 0 | - | 227.9k | 81.1k | $0.16 | 9 | 120.19 | 115.1 | Bash:8 | - |
| injected-tool-auth | agent-2 | landed | pass | 0 | - | 587.3k | 91.8k | $0.31 | 16 | 155.66 | 159.71 | Bash:15 | - |
| windows-cmd-installer | agent-4 | landed | pass | 0 | - | 162.1k | 42.7k | $0.17 | 6 | 63.45 | 21.61 | Bash:5 | - |
