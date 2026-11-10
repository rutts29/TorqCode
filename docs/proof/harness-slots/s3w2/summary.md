# S3 run s3w2-91b1a9 (FAKE AGENT, synthetic tokens)

- Workload: tasks at 9d8f9a372cc5; suite: python -m pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-fake (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 105.3 s until every agent stopped; 105.3 s to the last landing (protocol §3); reported throttle waits 1.5 s; load 1.36 at start, 1.28 at end
- CPU-seconds: agents 19.7, landing suites 104.9 (10 runs), agents' own pytest 13.3 (2 runs, 2 full)
- Tokens: input 800, cache write 1.6k, cache read 8.0k, output 400, total 10.8k; cache writes 15.4% of input-side tokens and None of cost
- Cost: computed $0.00 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.08; difference $-0.0800 (-100.0%); no price for ['claude-fake']
- Tools: {'Read': 16, 'mcp__fleet__workspace_sync': 12, 'Bash': 11, 'mcp__fleet__land_submit': 9, 'mcp__fleet__land_wait': 9, 'mcp__fleet__board_intents': 8, 'mcp__fleet__trunk_digest': 8, 'mcp__fleet__lease_acquire': 8, 'Edit': 8}; exploration before the first edit: 88 tokens
- Tokens per hidden-test-passing task: 1.4k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 1; rejections: {'verification_failed': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 0, 'passed': 0, 'failed': 0}
- Test slot: 22 full-suite runs on 2 slots, at most 2 at once; seconds at each level {'0': 5.137, '1': 141.321, '2': 58.811}; files seen by more than one task: 1 via Read, about 2 via Bash
- Egress: allowed {}, blocked 0 
- Lease compliance: {'changed_files': 13, 'inside_lease': 13, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 60.79 s in all, per agent {'agent-2': 37.27, 'agent-3': 23.52}; denials none; live at the end: 0
- Fleet landings: rejected {'verification_failed': 1}; 10 verification attempts, 0 flaky passes; on average 2.5 s in the queue, 15.3 s verifying
- Fleet early warnings: none; cleared 0; out-of-lease rejections at the fence: 0
- Fleet hook: 16 calls, 16 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'board_intents': 8, 'trunk_digest': 8, 'lease_acquire': 8, 'workspace_sync': 12, 'land_submit': 9, 'land_wait': 9}; board and digest returned 6800 bytes in all
- Fleet lane: 5 landings verified behind the head; 0 invalidated verifications (0 s); baselines handed off 6, cached 3, computed 1; full suites per verification 1.1; at most 2 verifications at once {'0': 2.027, '1': 51.56, '2': 45.752}
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait 60.0 s), 0 s blocked in lease calls, 0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 37.27 s, 60.79 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 1; naming a test 1, naming files only 0, naming nothing 0; verification attempts per landing 1.25, full-suite runs per attempt 1.1, per landing 1.375 (11 runs, 1 of them baselines); protocol turns per task 6.75 (max 8); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| tty-interactive | agent-1 | landed | pass | 0 | - | 1.4k | 10 | $0.01 | 3 | 27.98 | 0.48 | Read:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 Bash:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | - |
| softwrap-style | agent-2 | landed | pass | 0 | - | 1.4k | 12 | $0.01 | 3 | 59.55 | 0.52 | Read:2 mcp__fleet__workspace_sync:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 Bash:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | - |
| print-empty-end | agent-3 | landed | pass | 0 | - | 1.4k | 12 | $0.01 | 3 | 41.86 | 0.56 | Read:2 mcp__fleet__workspace_sync:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 Bash:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | - |
| live-empty | agent-4 | landed | pass | 0 | - | 1.4k | 10 | $0.01 | 3 | 28.69 | 0.45 | Read:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 Bash:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | - |
| progress-disabled | agent-1 | landed | pass | 0 | - | 1.4k | 12 | $0.01 | 3 | 18.08 | 0.42 | Read:2 mcp__fleet__workspace_sync:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 Bash:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | - |
| proxy-isatty | agent-4 | landed | pass | 0 | - | 1.4k | 10 | $0.01 | 3 | 37.23 | 7.39 | Read:2 Bash:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | - |
| prompt-case | agent-3 | landed | pass | 0 | - | 1.4k | 12 | $0.01 | 3 | 34.54 | 7.5 | Read:2 mcp__fleet__workspace_sync:2 Bash:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | - |
| panel-title-bg | agent-1 | landed | pass | 0 | verification_failed | 1.4k | 10 | $0.01 | 3 | 57.7 | 0.43 | Read:2 Bash:2 mcp__fleet__land_submit:2 mcp__fleet__land_wait:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 mcp__fleet__workspace_sync:1 | - |
