# S3 run s3-r3-b76e91

**label: 0.1.0 measured (c), in-sample**

- Workload: fastmcp-sec at 455c911ba93a; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 4; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 1980.1 s until every agent stopped; 1980.0 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.76 at start, 2.72 at end
- CPU-seconds: agents 1714.0, landing suites 3143.8 (9 runs), agents' own pytest 1161.5 (35 runs, 2 full)
- Tokens: input 236, cache write 310.1k, cache read 4.09M, output 59.7k, total 4.46M; cache writes 7.0% of input-side tokens and 55.2% of cost
- Cost: computed $2.25 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.25; difference $+0.0001 (0.006%)
- Tools: {'Bash': 102, 'mcp__fleet__land_submit': 9, 'mcp__fleet__lease_acquire': 8, 'mcp__fleet__workspace_sync': 5, 'mcp__fleet__lease_extend': 1}; exploration before the first edit: 739.7k tokens
- Tokens per hidden-test-passing task: 557.8k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 1; red suites at landing: 0; rejections: {'rebase_conflict': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 73, 'passed': 73, 'failed': 0}
- Test slot: 21 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 3 via Bash
- Egress: allowed {'api.anthropic.com': 33}, blocked 77 ['api.example.com', 'github.com', 'pypi.org', 'raw.githubusercontent.com']
- Lease compliance: {'changed_files': 22, 'inside_lease': 22, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 0 s in all, per agent {}; denials none; live at the end: 0
- Fleet landings: rejected {'rebase_conflict': 1}; 8 verification attempts, 0 flaky passes; on average 275.9 s in the queue, 239.1 s verifying
- Fleet early warnings: none; cleared 0; out-of-lease rejections at the fence: 0
- Fleet hook: 102 calls, 0 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'lease_acquire': 8, 'land_submit': 9, 'workspace_sync': 5, 'lease_extend': 1}; board and digest returned 0 bytes in all
- Fleet lane: 0 landings verified behind the head; 0 invalidated verifications (0 s); baselines handed off 0, cached 8, computed 1; full suites per verification 1.125; at most 1 verifications at once {'0': 145.933, '1': 1838.025}
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait 60.0 s), 0 s blocked in lease calls, 4608.71 s blocked in landing calls (longest 748.22 s); ticket queue, informational: longest 0.0 s, 0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 1; naming a test 0, naming the conflicting landings 1, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.125, per landing 1.125 (9 runs, 1 of them baselines); protocol turns per task 2.88 (max 6); conflicts 1, broken-trunk events 0, regressions 0
- Conflicts (lease mode shared): 1 conflict rejections, 0 found at workspace_sync first; 1 resolve rounds, 1 resolved and landed; rework 260,090 tokens, $0.0702, 2.8 min; left unresolved 0; conflict-marker lines on trunk 0 (8 of 8 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| component-manager-auth | agent-1 | landed | pass | 0 | - | 520.3k | 75.5k | $0.31 | 15 | 827.25 | 234.03 | Bash:12 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | - |
| hashed-tool-visibility | agent-2 | landed | pass | 0 | - | 1.47M | 138.9k | $0.52 | 34 | 1400.07 | 532.45 | Bash:30 mcp__fleet__lease_acquire:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 | - |
| transform-auth-recheck | agent-3 | landed | pass | 0 | - | 603.9k | 103.6k | $0.30 | 17 | 1019.15 | 358.48 | Bash:13 mcp__fleet__lease_acquire:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 | - |
| sse-host-origin | agent-4 | landed | pass | 0 | - | 235.0k | 100.6k | $0.20 | 10 | 490.85 | 26.71 | Bash:7 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | - |
| openapi-undeclared-args | agent-4 | landed | pass | 0 | - | 409.3k | 72.4k | $0.23 | 13 | 719.73 | 189.56 | Bash:10 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | - |
| client-schema-eval | agent-1 | landed | pass | 0 | - | 313.1k | 70.3k | $0.19 | 12 | 754.89 | 112.69 | Bash:9 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | - |
| injected-tool-auth | agent-3 | landed | pass | 0 | rebase_conflict | 592.7k | 101.0k | $0.28 | 21 | 958.51 | 228.53 | Bash:14 mcp__fleet__workspace_sync:3 mcp__fleet__land_submit:2 mcp__fleet__lease_acquire:1 | - |
| windows-cmd-installer | agent-4 | landed | pass | 0 | - | 316.2k | 77.4k | $0.21 | 11 | 568.72 | 27.6 | Bash:7 mcp__fleet__lease_acquire:1 mcp__fleet__lease_extend:1 mcp__fleet__land_submit:1 | - |
