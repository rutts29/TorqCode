# S2 run s2-r1-09dd98

**label: 0.1.0 measured (c), in-sample**

- Workload: fastmcp-sec at 455c911ba93a; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 4; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 7/8 tasks pass (88%); landed: 8/8
- Wall-clock: 1878.6 s until every agent stopped; 1878.6 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.13 at start, 2.03 at end
- CPU-seconds: agents 2482.3, landing suites 2463.4 (8 runs), agents' own pytest 2181.4 (40 runs, 6 full)
- Tokens: input 226, cache write 283.9k, cache read 3.70M, output 57.5k, total 4.04M; cache writes 7.1% of input-side tokens and 54.6% of cost
- Cost: computed $2.08 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.08; difference $+0.0000 (0.001%)
- Tools: {'Bash': 102, 'bash': 1}; exploration before the first edit: 727.8k tokens
- Tokens per hidden-test-passing task: 576.8k; wasted (never landed): 0; rework (fix rounds): 553.8k over 2 rounds
- Conflicts: 2; red suites at landing: 0; rejections: {'conflict': 2}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 68, 'passed': 68, 'failed': 0}
- Test slot: 26 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 2 via Bash
- Egress: allowed {'api.anthropic.com': 32}, blocked 93 ['api.example.com', 'github.com', 'pypi.org', 'raw.githubusercontent.com']
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 2; naming a test 0, naming the conflicting landings 0, naming files only 2, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (8 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 2, broken-trunk events 0, regressions 0
- Conflicts: 2 conflict rejections, 0 found at workspace_sync first; 2 resolve rounds, 2 resolved and landed; rework 553,811 tokens, $0.1077, 3.4 min; left unresolved 0; conflict-marker lines on trunk 0 (8 of 8 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| sse-host-origin | agent-1 | landed | pass | 0 | - | 180.3k | 65.7k | $0.17 | 7 | 49.12 | 26.84 | Bash:6 | - |
| injected-tool-auth | agent-2 | landed | pass | 0 | - | 253.3k | 90.3k | $0.22 | 9 | 143.49 | 123.95 | Bash:8 | - |
| openapi-undeclared-args | agent-3 | landed | pass | 0 | - | 236.0k | 70.6k | $0.20 | 8 | 82.83 | 49.84 | Bash:7 | - |
| component-manager-auth | agent-4 | landed | pass | 0 | - | 422.4k | 70.0k | $0.28 | 12 | 260.8 | 329.76 | Bash:11 | - |
| windows-cmd-installer | agent-1 | landed | FAIL | 0 | - | 193.2k | 41.4k | $0.18 | 7 | 80.73 | 34.72 | Bash:6 | - |
| hashed-tool-visibility | agent-3 | landed | pass | 1 | conflict | 1.54M | 158.8k | $0.50 | 35 | 798.27 | 656.15 | Bash:32 bash:1 | - |
| client-schema-eval | agent-2 | landed | pass | 0 | - | 290.8k | 99.4k | $0.16 | 13 | 189.58 | 119.93 | Bash:12 | - |
| transform-auth-recheck | agent-4 | landed | pass | 1 | conflict | 924.4k | 131.7k | $0.37 | 22 | 908.85 | 1135.9 | Bash:20 | - |
