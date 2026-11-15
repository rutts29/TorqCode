# S3 run s3-r2-075601

**label: 0.1.0 measured (c), in-sample**

- Workload: fastmcp-sec at 455c911ba93a; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 4; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 7/8 tasks pass (88%); landed: 8/8
- Wall-clock: 1945.8 s until every agent stopped; 1945.8 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 1.95 at start, 2.27 at end
- CPU-seconds: agents 1897.7, landing suites 3076.2 (9 runs), agents' own pytest 1547.2 (48 runs, 1 full)
- Tokens: input 260, cache write 317.2k, cache read 4.77M, output 66.6k, total 5.16M; cache writes 6.2% of input-side tokens and 52.6% of cost
- Cost: computed $2.41 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.41; difference $-0.0001 (-0.005%)
- Tools: {'Bash': 113, 'mcp__fleet__lease_acquire': 8, 'mcp__fleet__land_submit': 8, 'mcp__fleet__workspace_sync': 3, 'mcp__fleet__lease_extend': 1}; exploration before the first edit: 949.7k tokens
- Tokens per hidden-test-passing task: 736.5k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 59, 'passed': 59, 'failed': 0}
- Test slot: 22 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 4 via Bash
- Egress: allowed {'api.anthropic.com': 32}, blocked 74 ['api.example.com', 'github.com', 'pypi.org', 'raw.githubusercontent.com']
- Lease compliance: {'changed_files': 23, 'inside_lease': 23, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 0 s in all, per agent {}; denials none; live at the end: 0
- Fleet landings: rejected none; 8 verification attempts, 0 flaky passes; on average 357.3 s in the queue, 230.5 s verifying
- Fleet early warnings: {'commit': 1}; cleared 1; out-of-lease rejections at the fence: 0
- Fleet hook: 113 calls, 0 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'lease_acquire': 8, 'workspace_sync': 3, 'land_submit': 8, 'lease_extend': 1}; board and digest returned 0 bytes in all
- Fleet lane: 0 landings verified behind the head; 0 invalidated verifications (0 s); baselines handed off 0, cached 8, computed 1; full suites per verification 1.125; at most 1 verifications at once {'0': 70.315, '1': 1882.447}
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait 60.0 s), 0 s blocked in lease calls, 4704.6 s blocked in landing calls (longest 856.08 s); ticket queue, informational: longest 0.0 s, 0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming the conflicting landings 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.125, per landing 1.125 (9 runs, 1 of them baselines); protocol turns per task 2.5 (max 4); conflicts 0, broken-trunk events 0, regressions 0
- Conflicts (lease mode shared): 0 conflict rejections, 1 found at workspace_sync first; 1 resolve rounds, 1 resolved and landed; rework 345,368 tokens, $0.0565, 1.1 min; left unresolved 0; conflict-marker lines on trunk 0 (8 of 8 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| sse-host-origin | agent-1 | landed | pass | 0 | - | 278.3k | 100.4k | $0.22 | 11 | 656.56 | 40.1 | Bash:8 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | - |
| injected-tool-auth | agent-2 | landed | pass | 0 | - | 581.5k | 104.5k | $0.31 | 17 | 1114.26 | 307.38 | Bash:14 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | - |
| client-schema-eval | agent-3 | landed | FAIL | 0 | - | 489.1k | 145.5k | $0.26 | 18 | 437.98 | 40.32 | Bash:15 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | - |
| windows-cmd-installer | agent-4 | landed | pass | 0 | - | 355.0k | 75.0k | $0.22 | 13 | 850.22 | 46.91 | Bash:9 mcp__fleet__lease_acquire:1 mcp__fleet__lease_extend:1 mcp__fleet__land_submit:1 | - |
| component-manager-auth | agent-3 | landed | pass | 0 | - | 476.6k | 170.6k | $0.28 | 14 | 936.72 | 196.22 | Bash:11 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | - |
| hashed-tool-visibility | agent-1 | landed | pass | 0 | - | 1.77M | 143.3k | $0.57 | 35 | 907.67 | 549.44 | Bash:30 mcp__fleet__workspace_sync:2 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | - |
| transform-auth-recheck | agent-4 | landed | pass | 0 | - | 829.8k | 141.8k | $0.34 | 21 | 1092.9 | 578.43 | Bash:17 mcp__fleet__lease_acquire:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 | - |
| openapi-undeclared-args | agent-2 | landed | pass | 0 | - | 374.8k | 68.5k | $0.21 | 12 | 638.3 | 134.88 | Bash:9 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | - |
