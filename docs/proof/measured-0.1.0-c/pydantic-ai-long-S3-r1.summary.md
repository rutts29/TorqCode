# S3 run s3-r1-c2920b

**label: 0.1.0 measured (c), in-sample**

- Workload: pydantic-ai-long at 0fc199f7f26b; suite: uv run --no-sync pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 4/5 tasks pass (80%); landed: 5/5
- Wall-clock: 1530.5 s until every agent stopped; 1530.5 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.41 at start, 1.87 at end
- CPU-seconds: agents 1565.6, landing suites 1897.0 (8 runs), agents' own pytest 1123.3 (50 runs, 0 full)
- Tokens: input 384, cache write 601.9k, cache read 16.42M, output 168.6k, total 17.19M; cache writes 3.5% of input-side tokens and 42.0% of cost
- Cost: computed $5.74 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $5.74; difference $+0.0001 (0.002%)
- Tools: {'Bash': 178, 'mcp__fleet__land_submit': 9, 'mcp__fleet__lease_acquire': 5, 'mcp__fleet__workspace_sync': 4, 'bash': 3, 'Read': 2, 'mcp__fleet__lease_extend': 2, 'Edit': 1}; exploration before the first edit: 2.54M tokens
- Tokens per hidden-test-passing task: 4.30M; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 2; red suites at landing: 2; rejections: {'rebase_conflict': 2, 'verification_failed': 2}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 161, 'passed': 161, 'failed': 0}
- Test slot: 17 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 21 via Bash
- Egress: allowed {'api.anthropic.com': 17}, blocked 0 
- Lease compliance: {'changed_files': 56, 'inside_lease': 56, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 0 s in all, per agent {}; denials none; live at the end: 0
- Fleet landings: rejected {'rebase_conflict': 2, 'verification_failed': 2}; 7 verification attempts, 0 flaky passes; on average 64.5 s in the queue, 184.5 s verifying
- Fleet early warnings: {'commit': 1}; cleared 1; out-of-lease rejections at the fence: 0
- Fleet hook: 179 calls, 1 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'lease_acquire': 5, 'land_submit': 9, 'lease_extend': 2, 'workspace_sync': 4}; board and digest returned 0 bytes in all
- Fleet lane: 0 landings verified behind the head; 0 invalidated verifications (0 s); baselines handed off 0, cached 7, computed 1; full suites per verification 1.143; at most 1 verifications at once {'0': 340.407, '1': 1216.783}
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait 60.0 s), 0 s blocked in lease calls, 1686.6 s blocked in landing calls (longest 318.53 s); ticket queue, informational: longest 0.0 s, 0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 4; naming a test 2, naming the conflicting landings 2, naming files only 0, naming nothing 0; verification attempts per landing 1.4, full-suite runs per attempt 1.143, per landing 1.6 (8 runs, 1 of them baselines); protocol turns per task 4.0 (max 7); conflicts 2, broken-trunk events 0, regressions 0
- Conflicts (lease mode shared): 2 conflict rejections, 0 found at workspace_sync first; 2 resolve rounds, 2 resolved and landed; rework 1,174,667 tokens, $0.1575, 0.9 min; left unresolved 0; conflict-marker lines on trunk 0 (5 of 5 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| fallback-attempts | agent-1 | landed | pass | 0 | - | 4.16M | 737.6k | $1.29 | 47 | 786.38 | 246.54 | Bash:41 bash:2 mcp__fleet__lease_acquire:1 Edit:1 mcp__fleet__land_submit:1 | guessable |
| run-timeout | agent-2 | landed | pass | 0 | - | 3.80M | 578.2k | $1.06 | 49 | 1108.95 | 748.53 | Bash:43 Read:2 mcp__fleet__lease_acquire:1 mcp__fleet__lease_extend:1 mcp__fleet__land_submit:1 | guessable |
| artifact-scanner | agent-3 | landed | FAIL | 0 | rebase_conflict | 4.24M | 273.6k | $1.45 | 42 | 946.53 | 197.97 | Bash:34 mcp__fleet__land_submit:2 mcp__fleet__workspace_sync:2 mcp__fleet__lease_acquire:1 bash:1 mcp__fleet__lease_extend:1 | guessable |
| approval-reviewer | agent-4 | landed | pass | 0 | - | 2.22M | 541.1k | $0.91 | 32 | 583.89 | 156.94 | Bash:29 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| detect-loops | agent-4 | landed | pass | 0 | rebase_conflict,verification_failed,verification_failed | 2.77M | 411.0k | $1.03 | 39 | 942.26 | 206.49 | Bash:31 mcp__fleet__land_submit:4 mcp__fleet__workspace_sync:2 mcp__fleet__lease_acquire:1 | clean |
