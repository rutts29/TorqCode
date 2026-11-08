# S3 run s3-632a69

- Workload: langchain_v1 at 98e4a0bd185c; suite: uv run --no-sync pytest tests/unit_tests --disable-socket --allow-unix-socket --benchmark-disable; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 6/8 tasks pass (75%); landed: 8/8
- Wall-clock: 1512.6 s to last landing; reported throttle waits 0.0 s; load 0.33 at start, 2.45 at end
- CPU-seconds: agents 459.8, landing suites 1712.4 (9 runs), agents' own pytest 253.0 (23 runs, 6 full)
- Tokens: input 236, cache write 287.9k, cache read 3.41M, output 79.3k, total 3.78M; cache writes 7.8% of input-side tokens and 50.4% of cost
- Cost: computed $2.29 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.29; difference $-0.0000 (-0.002%)
- Tools: {'Bash': 94, 'mcp__fleet__lease_acquire': 9, 'mcp__fleet__land_submit': 9, 'mcp__fleet__land_wait': 9, 'mcp__fleet__board_intents': 8, 'mcp__fleet__trunk_digest': 8, 'mcp__fleet__workspace_sync': 3, 'Read': 2, 'bash': 1}; exploration before the first edit: 772.1k tokens
- Tokens per hidden-test-passing task: 629.5k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 1; rejections: {'verification_failed': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 69, 'passed': 69, 'failed': 0}
- Test slot: 27 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 28}, blocked 0 
- Lease compliance: {'changed_files': 24, 'inside_lease': 24, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 1376.58 s in all, per agent {'agent-1': 797.13, 'agent-2': 342.79, 'agent-3': 236.66}; denials {'timeout': 1}; live at the end: 0
- Fleet landings: rejected {'verification_failed': 1}; 9 verification attempts, 0 flaky passes; on average 60.8 s in the queue, 144.8 s verifying
- Fleet early warnings: none; cleared 0; out-of-lease rejections at the fence: 0
- Fleet hook: 94 calls, 0 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'board_intents': 8, 'trunk_digest': 8, 'lease_acquire': 9, 'workspace_sync': 3, 'land_submit': 9, 'land_wait': 9}; board and digest returned 14152 bytes in all

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| fork-agent | agent-1 | landed | FAIL | 0 | - | 410.9k | 115.2k | $0.25 | 19 | 1371.51 | 75.65 | Bash:10 mcp__fleet__lease_acquire:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__workspace_sync:1 bash:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | clean |
| final-response-stream | agent-2 | landed | pass | 0 | - | 827.4k | 294.4k | $0.46 | 25 | 823.31 | 79.47 | Bash:18 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | clean |
| middleware-errors | agent-3 | landed | FAIL | 0 | - | 603.4k | 62.3k | $0.34 | 22 | 434.96 | 89.28 | Bash:14 Read:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | clean |
| early-return | agent-4 | landed | pass | 0 | - | 329.1k | 29.8k | $0.23 | 16 | 259.79 | 39.39 | Bash:10 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | clean |
| hitl-decision-ids | agent-4 | landed | pass | 0 | verification_failed | 409.2k | 48.1k | $0.24 | 17 | 424.28 | 15.31 | Bash:9 mcp__fleet__land_submit:2 mcp__fleet__land_wait:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 | clean |
| hitl-decision-record | agent-3 | landed | pass | 0 | - | 468.9k | 107.4k | $0.26 | 21 | 797.15 | 61.73 | Bash:14 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | clean |
| limit-exit-marker | agent-4 | landed | pass | 0 | - | 259.2k | 34.0k | $0.17 | 14 | 331.52 | 35.43 | Bash:8 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | clean |
| pii-pseudonymize | agent-2 | landed | pass | 0 | - | 469.2k | 80.6k | $0.33 | 17 | 687.67 | 59.98 | Bash:11 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | clean |
