# S3 run s3-c6dc01

- Workload: fastmcp-v2 at 6884153bfe5b; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 3; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 6/8 tasks pass (75%); landed: 6/8
- Wall-clock: 4852.9 s until every agent stopped; 4852.9 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 1.81 at start, 1.91 at end
- CPU-seconds: agents 1163.0, landing suites 7950.5 (8 runs), agents' own pytest 599.4 (27 runs, 0 full)
- Tokens: input 256, cache write 385.0k, cache read 5.21M, output 62.3k, total 5.66M; cache writes 6.9% of input-side tokens and 57.4% of cost
- Cost: computed $2.68 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.00; difference $+0.6861 (34.326%)
- Tools: {'Bash': 91, 'mcp__fleet__lease_acquire': 14, 'mcp__fleet__land_wait': 14, 'mcp__fleet__board_intents': 8, 'mcp__fleet__land_submit': 8, 'mcp__fleet__trunk_digest': 7, 'Read': 4, 'Write': 2, 'mcp__fleet__lease_extend': 1, 'mcp__fleet__workspace_sync': 1, 'bash': 1}; exploration before the first edit: 1.25M tokens
- Tokens per hidden-test-passing task: 943.4k; wasted (never landed): 1.76M; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 2; rejections: {'verification_failed': 2}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 37, 'passed': 37, 'failed': 0}
- Test slot: 18 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 3 via Bash
- Egress: allowed {'api.anthropic.com': 42}, blocked 53 ['github.com', 'pypi.org', 'raw.githubusercontent.com']
- Lease compliance: {'changed_files': 20, 'inside_lease': 20, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 5121.25 s in all, per agent {'agent-1': 1685.48, 'agent-2': 3435.77}; denials {'timeout': 6}; live at the end: 0
- Fleet landings: rejected {'verification_failed': 2}; 8 verification attempts, 0 flaky passes; on average 659.7 s in the queue, 550.5 s verifying
- Fleet early warnings: {'call': 3}; cleared 2; out-of-lease rejections at the fence: 0
- Fleet hook: 93 calls, 2 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'board_intents': 8, 'trunk_digest': 7, 'lease_acquire': 14, 'lease_extend': 1, 'workspace_sync': 1, 'land_submit': 8, 'land_wait': 14}; board and digest returned 14909 bytes in all

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| provider-cache | agent-1 | agent_failed | FAIL | 0 | verification_failed | 1.20M | 240.3k | $0.44 | 0 | 3500.28 | 288.93 | Bash:13 Read:4 mcp__fleet__lease_acquire:3 mcp__fleet__land_wait:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_extend:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 | guessable |
| mount-no-middleware | agent-2 | agent_failed | FAIL | 0 | - | 559.8k | 196.5k | $0.25 | 0 | 3500.32 | 15.96 | Bash:9 mcp__fleet__lease_acquire:5 mcp__fleet__board_intents:1 bash:1 | guessable |
| openapi-client-factory | agent-3 | landed | pass | 0 | verification_failed | 584.0k | 48.8k | $0.31 | 19 | 1895.3 | 115.81 | Bash:10 mcp__fleet__land_wait:3 mcp__fleet__land_submit:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 | clean |
| sync-tool-cancel | agent-4 | landed | pass | 0 | - | 1.04M | 69.3k | $0.46 | 27 | 1244.82 | 558.3 | Bash:21 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | clean |
| template-transform | agent-4 | landed | pass | 0 | - | 937.2k | 379.2k | $0.46 | 22 | 1304.03 | 45.61 | Bash:15 mcp__fleet__land_wait:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | guessable |
| tool-tree | agent-3 | landed | pass | 0 | - | 325.9k | 77.3k | $0.24 | 14 | 1289.5 | 14.58 | Bash:5 Write:2 mcp__fleet__land_wait:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| openapi-refresh | agent-4 | landed | pass | 0 | - | 482.4k | 112.7k | $0.28 | 16 | 1647.22 | 58.66 | Bash:9 mcp__fleet__land_wait:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| task-by-id | agent-3 | landed | pass | 0 | - | 524.7k | 122.6k | $0.26 | 16 | 1665.82 | 61.48 | Bash:9 mcp__fleet__land_wait:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | guessable |
