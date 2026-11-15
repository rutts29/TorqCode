# S3 run s3-r1-7fed63

**label: 0.1.0 measured (c), in-sample**

- Workload: agno at f9272ec2dfd7; suite: uv run --no-sync pytest tests/unit; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 1810.2 s until every agent stopped; 1810.1 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 3.61 at start, 2.68 at end
- CPU-seconds: agents 1187.4, landing suites 2874.5 (9 runs), agents' own pytest 363.6 (26 runs, 0 full)
- Tokens: input 342, cache write 418.4k, cache read 7.42M, output 109.3k, total 7.94M; cache writes 5.3% of input-side tokens and 47.7% of cost
- Cost: computed $3.51 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $3.51; difference $-0.0001 (-0.002%)
- Tools: {'Bash': 158, 'mcp__fleet__land_submit': 9, 'mcp__fleet__lease_acquire': 8, 'mcp__fleet__lease_extend': 3, 'Read': 1, 'bash': 1}; exploration before the first edit: 1.60M tokens
- Tokens per hidden-test-passing task: 993.0k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 75, 'passed': 75, 'failed': 0}
- Test slot: 19 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 32}, blocked 14 ['api.openai.com', 'example.com']
- Lease compliance: {'changed_files': 53, 'inside_lease': 53, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 0 s in all, per agent {}; denials none; live at the end: 0
- Fleet landings: rejected none; 8 verification attempts, 0 flaky passes; on average 269.7 s in the queue, 215.4 s verifying
- Fleet early warnings: {'commit': 1, 'submit': 1}; cleared 1; out-of-lease rejections at the fence: 0
- Fleet hook: 158 calls, 0 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'lease_acquire': 8, 'land_submit': 9, 'lease_extend': 3}; board and digest returned 0 bytes in all
- Fleet lane: 0 landings verified behind the head; 0 invalidated verifications (0 s); baselines handed off 0, cached 8, computed 1; full suites per verification 1.125; at most 1 verifications at once {'0': 21.306, '1': 1797.135}
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait 60.0 s), 0 s blocked in lease calls, 3883.89 s blocked in landing calls (longest 677.65 s); ticket queue, informational: longest 0.0 s, 0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming the conflicting landings 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.125, per landing 1.125 (9 runs, 1 of them baselines); protocol turns per task 2.5 (max 4); conflicts 0, broken-trunk events 0, regressions 0
- Conflicts (lease mode shared): 0 conflict rejections, 0 found at workspace_sync first; 0 resolve rounds, 0 resolved and landed; rework 0 tokens, $0.0000, 0.0 min; left unresolved 0; conflict-marker lines on trunk 0 (8 of 8 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| background-summary | agent-1 | landed | pass | 0 | - | 358.4k | 110.8k | $0.26 | 14 | 630.76 | 123.58 | Bash:11 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| multi-workflow-tools | agent-2 | landed | pass | 0 | - | 198.1k | 66.4k | $0.22 | 8 | 411.01 | 13.87 | Bash:4 Read:1 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | guessable |
| workflow-hooks | agent-3 | landed | pass | 0 | - | 1.74M | 559.4k | $0.70 | 32 | 1021.42 | 307.43 | Bash:29 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | guessable |
| refresh-tools | agent-4 | landed | pass | 0 | - | 974.2k | 59.0k | $0.41 | 28 | 833.49 | 141.29 | Bash:23 mcp__fleet__land_submit:2 mcp__fleet__lease_acquire:1 mcp__fleet__lease_extend:1 | clean |
| trailing-context | agent-2 | landed | pass | 0 | - | 718.0k | 113.4k | $0.32 | 22 | 1025.38 | 228.21 | Bash:18 mcp__fleet__lease_acquire:1 mcp__fleet__lease_extend:1 mcp__fleet__land_submit:1 | clean |
| replay-fixtures | agent-1 | landed | pass | 0 | - | 456.2k | 103.7k | $0.29 | 14 | 612.32 | 23.37 | Bash:11 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| output-parse-error | agent-4 | landed | pass | 0 | - | 2.18M | 243.9k | $0.73 | 42 | 788.81 | 215.64 | Bash:39 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| steer-run | agent-3 | landed | pass | 0 | - | 1.33M | 342.3k | $0.58 | 28 | 785.5 | 128.5 | Bash:23 mcp__fleet__lease_acquire:1 bash:1 mcp__fleet__lease_extend:1 mcp__fleet__land_submit:1 | clean |
