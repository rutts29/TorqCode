# S3 run s3w1-cab3cb (FAKE AGENT, synthetic tokens)

- Workload: tasks at 9d8f9a372cc5; suite: python -m pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-fake (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 164.3 s until every agent stopped; 164.3 s to the last landing (protocol §3); reported throttle waits 1.5 s; load 0.75 at start, 1.64 at end
- CPU-seconds: agents 20.0, landing suites 108.2 (10 runs), agents' own pytest 13.8 (2 runs, 2 full)
- Tokens: input 800, cache write 1.6k, cache read 8.0k, output 400, total 10.8k; cache writes 15.4% of input-side tokens and None of cost
- Cost: computed $0.00 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.08; difference $-0.0800 (-100.0%); no price for ['claude-fake']
- Tools: {'Read': 16, 'Bash': 11, 'mcp__fleet__workspace_sync': 10, 'mcp__fleet__land_submit': 9, 'mcp__fleet__land_wait': 9, 'mcp__fleet__board_intents': 8, 'mcp__fleet__trunk_digest': 8, 'mcp__fleet__lease_acquire': 8, 'Edit': 8}; exploration before the first edit: 84 tokens
- Tokens per hidden-test-passing task: 1.4k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 1; rejections: {'verification_failed': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 0, 'passed': 0, 'failed': 0}
- Test slot: 22 full-suite runs, 0 overlaps; files seen by more than one task: 1 via Read, about 2 via Bash
- Egress: allowed {}, blocked 0 
- Lease compliance: {'changed_files': 13, 'inside_lease': 13, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 76.42 s in all, per agent {'agent-2': 51.56, 'agent-3': 24.86}; denials none; live at the end: 0
- Fleet landings: rejected {'verification_failed': 1}; 10 verification attempts, 0 flaky passes; on average 17.5 s in the queue, 15.3 s verifying
- Fleet early warnings: none; cleared 0; out-of-lease rejections at the fence: 0
- Fleet hook: 16 calls, 16 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'board_intents': 8, 'trunk_digest': 8, 'lease_acquire': 8, 'workspace_sync': 10, 'land_submit': 9, 'land_wait': 9}; board and digest returned 6689 bytes in all
- Fleet lane: 0 landings verified behind the head; 0 invalidated verifications (0 s); baselines handed off 0, cached 9, computed 1; full suites per verification 1.1; at most 1 verifications at once {'0': 20.04, '1': 137.907}
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait 60.0 s), 0 s blocked in lease calls, 0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 51.56 s, 76.42 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 1; naming a test 1, naming files only 0, naming nothing 0; verification attempts per landing 1.25, full-suite runs per attempt 1.1, per landing 1.375 (11 runs, 1 of them baselines); protocol turns per task 6.5 (max 8); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| tty-interactive | agent-1 | landed | pass | 0 | - | 1.4k | 10 | $0.01 | 3 | 29.28 | 0.58 | Read:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 Bash:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | - |
| softwrap-style | agent-2 | landed | pass | 0 | - | 1.4k | 12 | $0.01 | 3 | 96.03 | 0.57 | Read:2 mcp__fleet__workspace_sync:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 Bash:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | - |
| print-empty-end | agent-3 | landed | pass | 0 | - | 1.4k | 12 | $0.01 | 3 | 56.15 | 0.51 | Read:2 mcp__fleet__workspace_sync:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 Bash:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | - |
| live-empty | agent-4 | landed | pass | 0 | - | 1.4k | 10 | $0.01 | 3 | 43.19 | 0.46 | Read:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 Bash:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | - |
| progress-disabled | agent-1 | landed | pass | 0 | - | 1.4k | 10 | $0.01 | 3 | 39.39 | 0.32 | Read:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 Bash:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | - |
| proxy-isatty | agent-4 | landed | pass | 0 | - | 1.4k | 10 | $0.01 | 3 | 59.37 | 7.73 | Read:2 Bash:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | - |
| prompt-case | agent-3 | landed | pass | 0 | - | 1.4k | 10 | $0.01 | 3 | 80.62 | 7.51 | Read:2 Bash:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | - |
| panel-title-bg | agent-1 | landed | pass | 0 | verification_failed | 1.4k | 10 | $0.01 | 3 | 93.88 | 0.4 | Read:2 Bash:2 mcp__fleet__land_submit:2 mcp__fleet__land_wait:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 mcp__fleet__workspace_sync:1 | - |
