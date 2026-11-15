# S2 run s2-r2-e3dde9

**label: 0.1.0 measured (c), in-sample**

- Workload: fastmcp-sec at 455c911ba93a; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 4; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 7/8 tasks pass (88%); landed: 8/8
- Wall-clock: 1727.0 s until every agent stopped; 1727.0 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.17 at start, 2.19 at end
- CPU-seconds: agents 2086.3, landing suites 2465.7 (8 runs), agents' own pytest 1908.2 (40 runs, 5 full)
- Tokens: input 202, cache write 284.8k, cache read 3.16M, output 55.5k, total 3.50M; cache writes 8.3% of input-side tokens and 56.6% of cost
- Cost: computed $2.01 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.01; difference $+0.0000 (0.002%)
- Tools: {'Bash': 92}; exploration before the first edit: 653.2k tokens
- Tokens per hidden-test-passing task: 500.2k; wasted (never landed): 0; rework (fix rounds): 201.8k over 1 rounds
- Conflicts: 1; red suites at landing: 0; rejections: {'conflict': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 58, 'passed': 58, 'failed': 0}
- Test slot: 25 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 2 via Bash
- Egress: allowed {'api.anthropic.com': 29}, blocked 82 ['api.example.com', 'github.com', 'pypi.org', 'raw.githubusercontent.com']
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 1; naming a test 0, naming the conflicting landings 0, naming files only 1, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (8 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 1, broken-trunk events 0, regressions 0
- Conflicts: 1 conflict rejections, 0 found at workspace_sync first; 1 resolve rounds, 1 resolved and landed; rework 201,759 tokens, $0.0483, 4.4 min; left unresolved 0; conflict-marker lines on trunk 0 (8 of 8 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| sse-host-origin | agent-1 | landed | pass | 0 | - | 203.7k | 64.8k | $0.17 | 8 | 60.16 | 25.55 | Bash:7 | - |
| injected-tool-auth | agent-2 | landed | pass | 0 | - | 249.4k | 90.1k | $0.22 | 9 | 180.97 | 231.91 | Bash:8 | - |
| client-schema-eval | agent-3 | landed | pass | 0 | - | 239.8k | 120.7k | $0.18 | 10 | 143.33 | 77.71 | Bash:9 | - |
| windows-cmd-installer | agent-4 | landed | FAIL | 0 | - | 161.1k | 42.3k | $0.19 | 6 | 57.31 | 15.48 | Bash:5 | - |
| component-manager-auth | agent-4 | landed | pass | 0 | - | 432.5k | 98.0k | $0.29 | 12 | 140.86 | 129.9 | Bash:11 | - |
| hashed-tool-visibility | agent-1 | landed | pass | 0 | - | 1.09M | 96.6k | $0.42 | 25 | 807.04 | 600.7 | Bash:24 | - |
| transform-auth-recheck | agent-3 | landed | pass | 1 | conflict | 856.4k | 97.6k | $0.36 | 22 | 809.68 | 863.11 | Bash:20 | - |
| openapi-undeclared-args | agent-2 | landed | pass | 0 | - | 270.1k | 43.1k | $0.18 | 9 | 139.05 | 136.75 | Bash:8 | - |
