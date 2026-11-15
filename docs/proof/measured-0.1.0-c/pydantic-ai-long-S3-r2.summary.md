# S3 run s3-r2-57435c

**label: 0.1.0 measured (c), in-sample**

- Workload: pydantic-ai-long at 0fc199f7f26b; suite: uv run --no-sync pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 5/5 tasks pass (100%); landed: 5/5
- Wall-clock: 1670.6 s until every agent stopped; 1670.5 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.65 at start, 2.35 at end
- CPU-seconds: agents 1236.7, landing suites 2088.8 (9 runs), agents' own pytest 832.9 (51 runs, 1 full)
- Tokens: input 354, cache write 579.1k, cache read 14.66M, output 155.9k, total 15.40M; cache writes 3.8% of input-side tokens and 43.4% of cost
- Cost: computed $5.34 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $5.34; difference $+0.0001 (0.002%)
- Tools: {'Bash': 163, 'mcp__fleet__land_submit': 9, 'mcp__fleet__lease_acquire': 5, 'mcp__fleet__lease_extend': 3, 'Read': 2, 'mcp__fleet__workspace_sync': 2, 'bash': 1, 'Mcp__fleet__lease_acquire': 1}; exploration before the first edit: 2.51M tokens
- Tokens per hidden-test-passing task: 3.08M; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 1; red suites at landing: 3; rejections: {'verification_failed': 3, 'rebase_conflict': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 162, 'passed': 162, 'failed': 0}
- Test slot: 17 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 11 via Bash
- Egress: allowed {'api.anthropic.com': 20}, blocked 0 
- Lease compliance: {'changed_files': 53, 'inside_lease': 53, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 0 s in all, per agent {}; denials none; live at the end: 0
- Fleet landings: rejected {'verification_failed': 3, 'rebase_conflict': 1}; 8 verification attempts, 0 flaky passes; on average 187.2 s in the queue, 160.6 s verifying
- Fleet early warnings: {'call': 1, 'commit': 1}; cleared 2; out-of-lease rejections at the fence: 0
- Fleet hook: 163 calls, 0 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'lease_acquire': 5, 'land_submit': 9, 'lease_extend': 3, 'workspace_sync': 2}; board and digest returned 0 bytes in all
- Fleet lane: 0 landings verified behind the head; 0 invalidated verifications (0 s); baselines handed off 0, cached 8, computed 1; full suites per verification 1.125; at most 1 verifications at once {'0': 448.552, '1': 1244.897}
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait 60.0 s), 0 s blocked in lease calls, 2755.12 s blocked in landing calls (longest 462.99 s); ticket queue, informational: longest 0.0 s, 0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 4; naming a test 3, naming the conflicting landings 1, naming files only 0, naming nothing 0; verification attempts per landing 1.6, full-suite runs per attempt 1.125, per landing 1.8 (9 runs, 1 of them baselines); protocol turns per task 3.8 (max 8); conflicts 1, broken-trunk events 0, regressions 0
- Conflicts (lease mode shared): 1 conflict rejections, 0 found at workspace_sync first; 1 resolve rounds, 1 resolved and landed; rework 535,345 tokens, $0.0708, 0.2 min; left unresolved 0; conflict-marker lines on trunk 0 (5 of 5 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| approval-reviewer | agent-1 | landed | pass | 0 | verification_failed | 2.61M | 238.6k | $0.96 | 35 | 1043.08 | 253.9 | Bash:31 mcp__fleet__land_submit:2 mcp__fleet__lease_acquire:1 | clean |
| detect-loops | agent-2 | landed | pass | 0 | verification_failed | 2.20M | 499.7k | $0.91 | 30 | 1205.23 | 215.29 | Bash:25 mcp__fleet__land_submit:2 mcp__fleet__lease_acquire:1 bash:1 | clean |
| run-timeout | agent-3 | landed | pass | 0 | - | 2.49M | 410.4k | $0.82 | 36 | 879.23 | 244.22 | Bash:32 mcp__fleet__lease_acquire:1 mcp__fleet__lease_extend:1 mcp__fleet__land_submit:1 | guessable |
| artifact-scanner | agent-4 | landed | pass | 0 | verification_failed,rebase_conflict | 3.07M | 421.3k | $1.22 | 40 | 1377.56 | 181.24 | Bash:29 mcp__fleet__land_submit:3 mcp__fleet__lease_extend:2 mcp__fleet__workspace_sync:2 Mcp__fleet__lease_acquire:1 mcp__fleet__lease_acquire:1 Read:1 | guessable |
| fallback-attempts | agent-3 | landed | pass | 0 | - | 5.03M | 940.4k | $1.42 | 50 | 785.69 | 332.17 | Bash:46 Read:1 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | guessable |
