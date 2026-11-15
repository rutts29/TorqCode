# S3 run s3-r1-fd8114

**label: 0.1.0 measured (c), in-sample**

- Workload: fastmcp-sec at 455c911ba93a; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 4; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 2418.2 s until every agent stopped; 2418.1 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.89 at start, 2.23 at end
- CPU-seconds: agents 2362.3, landing suites 3594.2 (11 runs), agents' own pytest 2035.7 (42 runs, 3 full)
- Tokens: input 224, cache write 291.1k, cache read 4.19M, output 68.1k, total 4.55M; cache writes 6.5% of input-side tokens and 51.4% of cost
- Cost: computed $2.27 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.27; difference $-0.0001 (-0.002%)
- Tools: {'Bash': 94, 'mcp__fleet__land_submit': 11, 'mcp__fleet__lease_acquire': 8, 'bash': 3, 'mcp__fleet__workspace_sync': 3, 'Edit': 1, 'mcp__fleet__lease_extend': 1}; exploration before the first edit: 739.2k tokens
- Tokens per hidden-test-passing task: 569.3k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 1; red suites at landing: 2; rejections: {'verification_failed': 2, 'rebase_conflict': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 68, 'passed': 68, 'failed': 0}
- Test slot: 24 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 2 via Bash
- Egress: allowed {'api.anthropic.com': 32}, blocked 77 ['api.example.com', 'github.com', 'pypi.org', 'raw.githubusercontent.com']
- Lease compliance: {'changed_files': 23, 'inside_lease': 23, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 0 s in all, per agent {}; denials none; live at the end: 0
- Fleet landings: rejected {'verification_failed': 2, 'rebase_conflict': 1}; 10 verification attempts, 0 flaky passes; on average 299.3 s in the queue, 231.3 s verifying
- Fleet early warnings: {'commit': 1}; cleared 1; out-of-lease rejections at the fence: 0
- Fleet hook: 95 calls, 1 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'lease_acquire': 8, 'land_submit': 11, 'lease_extend': 1, 'workspace_sync': 3}; board and digest returned 0 bytes in all
- Fleet lane: 0 landings verified behind the head; 0 invalidated verifications (0 s); baselines handed off 0, cached 10, computed 1; full suites per verification 1.1; at most 1 verifications at once {'0': 295.999, '1': 2128.89}
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait 60.0 s), 0 s blocked in lease calls, 4802.75 s blocked in landing calls (longest 815.94 s); ticket queue, informational: longest 0.0 s, 0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 3; naming a test 2, naming the conflicting landings 1, naming files only 0, naming nothing 0; verification attempts per landing 1.25, full-suite runs per attempt 1.1, per landing 1.375 (11 runs, 1 of them baselines); protocol turns per task 2.88 (max 8); conflicts 1, broken-trunk events 0, regressions 0
- Conflicts (lease mode shared): 1 conflict rejections, 0 found at workspace_sync first; 1 resolve rounds, 1 resolved and landed; rework 386,159 tokens, $0.0716, 0.6 min; left unresolved 0; conflict-marker lines on trunk 0 (8 of 8 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| sse-host-origin | agent-1 | landed | pass | 0 | - | 260.9k | 70.7k | $0.16 | 10 | 419.19 | 28.83 | Bash:7 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | - |
| injected-tool-auth | agent-2 | landed | pass | 0 | - | 489.4k | 129.9k | $0.28 | 17 | 1085.81 | 218.48 | Bash:12 mcp__fleet__lease_acquire:1 bash:1 Edit:1 mcp__fleet__land_submit:1 | - |
| openapi-undeclared-args | agent-3 | landed | pass | 0 | - | 364.1k | 75.2k | $0.21 | 13 | 813.42 | 139.2 | Bash:10 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | - |
| component-manager-auth | agent-4 | landed | pass | 0 | - | 394.8k | 77.9k | $0.28 | 11 | 616.75 | 58.48 | Bash:7 mcp__fleet__lease_acquire:1 mcp__fleet__lease_extend:1 mcp__fleet__land_submit:1 | - |
| windows-cmd-installer | agent-1 | landed | pass | 0 | - | 233.8k | 49.3k | $0.22 | 9 | 889.79 | 34.06 | Bash:6 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | - |
| hashed-tool-visibility | agent-4 | landed | pass | 0 | verification_failed,rebase_conflict,verification_failed | 1.93M | 179.7k | $0.60 | 40 | 1799.08 | 1450.62 | Bash:30 mcp__fleet__land_submit:4 mcp__fleet__workspace_sync:3 bash:1 mcp__fleet__lease_acquire:1 | - |
| client-schema-eval | agent-3 | landed | pass | 0 | - | 332.7k | 43.3k | $0.19 | 12 | 721.79 | 190.59 | Bash:9 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | - |
| transform-auth-recheck | agent-2 | landed | pass | 0 | - | 552.5k | 113.3k | $0.32 | 17 | 740.8 | 238.04 | Bash:13 mcp__fleet__lease_acquire:1 bash:1 mcp__fleet__land_submit:1 | - |
