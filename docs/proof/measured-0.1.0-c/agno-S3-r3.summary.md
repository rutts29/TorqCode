# S3 run s3-r3-a3754b

**label: 0.1.0 measured (c), in-sample**

- Workload: agno at f9272ec2dfd7; suite: uv run --no-sync pytest tests/unit; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 7/8 tasks pass (88%); landed: 8/8
- Wall-clock: 1725.9 s until every agent stopped; 1725.8 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.27 at start, 2.96 at end
- CPU-seconds: agents 736.7, landing suites 2959.7 (9 runs), agents' own pytest 387.6 (21 runs, 0 full)
- Tokens: input 342, cache write 422.5k, cache read 7.08M, output 111.3k, total 7.62M; cache writes 5.6% of input-side tokens and 48.1% of cost
- Cost: computed $3.51 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $3.51; difference $+0.0000 (0.001%)
- Tools: {'Bash': 157, 'mcp__fleet__land_submit': 9, 'mcp__fleet__lease_acquire': 8, 'bash': 2, 'mcp__fleet__lease_extend': 2, 'Read': 1}; exploration before the first edit: 1.70M tokens
- Tokens per hidden-test-passing task: 1.09M; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 92, 'passed': 92, 'failed': 0}
- Test slot: 21 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 1 via Bash
- Egress: allowed {'api.anthropic.com': 32}, blocked 6 ['api.openai.com']
- Lease compliance: {'changed_files': 51, 'inside_lease': 51, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 0 s in all, per agent {}; denials none; live at the end: 0
- Fleet landings: rejected none; 8 verification attempts, 0 flaky passes; on average 327.7 s in the queue, 207.1 s verifying
- Fleet early warnings: {'commit': 1, 'submit': 1}; cleared 1; out-of-lease rejections at the fence: 0
- Fleet hook: 157 calls, 0 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'lease_acquire': 8, 'land_submit': 9, 'lease_extend': 2}; board and digest returned 0 bytes in all
- Fleet lane: 0 landings verified behind the head; 0 invalidated verifications (0 s); baselines handed off 0, cached 8, computed 1; full suites per verification 1.125; at most 1 verifications at once {'0': 21.134, '1': 1713.834}
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait 60.0 s), 0 s blocked in lease calls, 4281.74 s blocked in landing calls (longest 658.46 s); ticket queue, informational: longest 0.0 s, 0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming the conflicting landings 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.125, per landing 1.125 (9 runs, 1 of them baselines); protocol turns per task 2.38 (max 4); conflicts 0, broken-trunk events 0, regressions 0
- Conflicts (lease mode shared): 0 conflict rejections, 0 found at workspace_sync first; 0 resolve rounds, 0 resolved and landed; rework 0 tokens, $0.0000, 0.0 min; left unresolved 0; conflict-marker lines on trunk 0 (8 of 8 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| multi-workflow-tools | agent-1 | landed | pass | 0 | - | 265.4k | 122.8k | $0.25 | 11 | 377.1 | 10.75 | Bash:7 Read:1 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | guessable |
| background-summary | agent-2 | landed | pass | 0 | - | 676.8k | 203.8k | $0.33 | 22 | 793.0 | 54.29 | Bash:18 mcp__fleet__lease_acquire:1 bash:1 mcp__fleet__land_submit:1 | clean |
| output-parse-error | agent-3 | landed | pass | 0 | - | 2.13M | 318.6k | $0.72 | 41 | 977.67 | 180.35 | Bash:38 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| replay-fixtures | agent-4 | landed | pass | 0 | - | 655.9k | 134.2k | $0.37 | 18 | 581.51 | 32.81 | Bash:13 mcp__fleet__land_submit:2 mcp__fleet__lease_acquire:1 mcp__fleet__lease_extend:1 | clean |
| steer-run | agent-1 | landed | FAIL | 0 | - | 1.45M | 366.3k | $0.62 | 31 | 784.06 | 260.32 | Bash:27 mcp__fleet__lease_acquire:1 mcp__fleet__lease_extend:1 mcp__fleet__land_submit:1 | clean |
| workflow-hooks | agent-4 | landed | pass | 0 | - | 1.01M | 318.4k | $0.57 | 22 | 767.75 | 99.29 | Bash:19 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | guessable |
| trailing-context | agent-2 | landed | pass | 0 | - | 519.2k | 171.0k | $0.29 | 17 | 745.64 | 59.3 | Bash:14 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| refresh-tools | agent-3 | landed | pass | 0 | - | 912.8k | 65.5k | $0.36 | 25 | 745.12 | 34.09 | Bash:21 mcp__fleet__lease_acquire:1 bash:1 mcp__fleet__land_submit:1 | clean |
