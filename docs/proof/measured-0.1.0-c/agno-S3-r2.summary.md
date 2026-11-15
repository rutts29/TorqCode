# S3 run s3-r2-09f9cc

**label: 0.1.0 measured (c), in-sample**

- Workload: agno at f9272ec2dfd7; suite: uv run --no-sync pytest tests/unit; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 1735.5 s until every agent stopped; 1735.4 s to the last landing (protocol §3); reported throttle waits 69.3 s; load 2.38 at start, 2.12 at end
- CPU-seconds: agents 983.1, landing suites 2924.1 (9 runs), agents' own pytest 391.2 (31 runs, 0 full)
- Tokens: input 344, cache write 383.4k, cache read 7.37M, output 108.1k, total 7.86M; cache writes 5.0% of input-side tokens and 45.8% of cost
- Cost: computed $3.35 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $3.35; difference $-0.0001 (-0.002%)
- Tools: {'Bash': 157, 'mcp__fleet__land_submit': 9, 'mcp__fleet__lease_acquire': 8, 'Read': 1, 'bash_placeholder': 1, 'mcp__fleet__workspace_sync': 1, 'mcp__fleet__lease_extend': 1}; exploration before the first edit: 1.19M tokens
- Tokens per hidden-test-passing task: 982.6k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 90, 'passed': 90, 'failed': 0}
- Test slot: 19 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 31}, blocked 11 ['example.com']
- Lease compliance: {'changed_files': 50, 'inside_lease': 50, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 0 s in all, per agent {}; denials none; live at the end: 0
- Fleet landings: rejected none; 8 verification attempts, 0 flaky passes; on average 267.2 s in the queue, 192.2 s verifying
- Fleet early warnings: {'commit': 1, 'submit': 1}; cleared 1; out-of-lease rejections at the fence: 0
- Fleet hook: 157 calls, 0 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'lease_acquire': 8, 'land_submit': 9, 'workspace_sync': 1, 'lease_extend': 1}; board and digest returned 0 bytes in all
- Fleet lane: 0 landings verified behind the head; 0 invalidated verifications (0 s); baselines handed off 0, cached 8, computed 1; full suites per verification 1.125; at most 1 verifications at once {'0': 21.515, '1': 1714.921}
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait 60.0 s), 0 s blocked in lease calls, 3678.59 s blocked in landing calls (longest 663.69 s); ticket queue, informational: longest 0.0 s, 0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming the conflicting landings 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.125, per landing 1.125 (9 runs, 1 of them baselines); protocol turns per task 2.38 (max 4); conflicts 0, broken-trunk events 0, regressions 0
- Conflicts (lease mode shared): 0 conflict rejections, 0 found at workspace_sync first; 0 resolve rounds, 0 resolved and landed; rework 0 tokens, $0.0000, 0.0 min; left unresolved 0; conflict-marker lines on trunk 0 (8 of 8 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| steer-run | agent-1 | landed | pass | 0 | - | 1.86M | 209.5k | $0.68 | 36 | 969.37 | 243.44 | Bash:33 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| trailing-context | agent-2 | landed | pass | 0 | - | 714.9k | 174.9k | $0.33 | 20 | 586.32 | 104.4 | Bash:17 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| background-summary | agent-3 | landed | pass | 0 | - | 702.5k | 59.2k | $0.32 | 21 | 853.19 | 119.67 | Bash:18 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| multi-workflow-tools | agent-4 | landed | pass | 0 | - | 232.5k | 66.4k | $0.20 | 9 | 391.84 | 86.89 | Bash:5 Read:1 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | guessable |
| replay-fixtures | agent-4 | landed | pass | 0 | - | 422.1k | 97.2k | $0.27 | 14 | 768.95 | 31.42 | Bash:11 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| workflow-hooks | agent-2 | landed | pass | 0 | - | 1.46M | 308.5k | $0.64 | 26 | 954.14 | 287.29 | Bash:21 bash_placeholder:1 mcp__fleet__lease_acquire:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 | guessable |
| refresh-tools | agent-3 | landed | pass | 0 | - | 937.5k | 39.5k | $0.36 | 26 | 497.12 | 44.42 | Bash:21 mcp__fleet__land_submit:2 mcp__fleet__lease_acquire:1 mcp__fleet__lease_extend:1 | clean |
| output-parse-error | agent-1 | landed | pass | 0 | - | 1.53M | 235.4k | $0.54 | 34 | 763.02 | 60.26 | Bash:31 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
