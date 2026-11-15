# S3 run s3-r3-510c24

**label: 0.1.0 measured (c), in-sample**

- Workload: pydantic-ai-long at 0fc199f7f26b; suite: uv run --no-sync pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 5/5 tasks pass (100%); landed: 5/5
- Wall-clock: 1813.0 s until every agent stopped; 1812.9 s to the last landing (protocol §3); reported throttle waits 119.2 s; load 2.15 at start, 2.87 at end
- CPU-seconds: agents 1661.6, landing suites 2093.5 (9 runs), agents' own pytest 1138.2 (58 runs, 3 full)
- Tokens: input 396, cache write 562.7k, cache read 16.69M, output 169.8k, total 17.42M; cache writes 3.3% of input-side tokens and 40.1% of cost
- Cost: computed $5.62 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $5.62; difference $+0.0001 (0.002%)
- Tools: {'Bash': 188, 'mcp__fleet__land_submit': 9, 'mcp__fleet__lease_acquire': 5, 'mcp__fleet__lease_extend': 3, 'mcp__fleet__workspace_sync': 2, 'bash': 1}; exploration before the first edit: 2.49M tokens
- Tokens per hidden-test-passing task: 3.48M; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 1; red suites at landing: 3; rejections: {'verification_failed': 3, 'rebase_conflict': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 167, 'passed': 167, 'failed': 0}
- Test slot: 19 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 18 via Bash
- Egress: allowed {'api.anthropic.com': 17}, blocked 0 
- Lease compliance: {'changed_files': 48, 'inside_lease': 48, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 0 s in all, per agent {}; denials none; live at the end: 0
- Fleet landings: rejected {'verification_failed': 3, 'rebase_conflict': 1}; 8 verification attempts, 0 flaky passes; on average 55.8 s in the queue, 176.0 s verifying
- Fleet early warnings: {'commit': 1}; cleared 1; out-of-lease rejections at the fence: 0
- Fleet hook: 188 calls, 0 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'lease_acquire': 5, 'lease_extend': 3, 'land_submit': 9, 'workspace_sync': 2}; board and digest returned 0 bytes in all
- Fleet lane: 0 landings verified behind the head; 0 invalidated verifications (0 s); baselines handed off 0, cached 8, computed 1; full suites per verification 1.125; at most 1 verifications at once {'0': 576.287, '1': 1262.146}
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait 60.0 s), 0 s blocked in lease calls, 1882.8 s blocked in landing calls (longest 318.88 s); ticket queue, informational: longest 0.0 s, 0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 4; naming a test 3, naming the conflicting landings 1, naming files only 0, naming nothing 0; verification attempts per landing 1.6, full-suite runs per attempt 1.125, per landing 1.8 (9 runs, 1 of them baselines); protocol turns per task 3.8 (max 7); conflicts 1, broken-trunk events 0, regressions 0
- Conflicts (lease mode shared): 1 conflict rejections, 0 found at workspace_sync first; 1 resolve rounds, 1 resolved and landed; rework 659,907 tokens, $0.0903, 0.6 min; left unresolved 0; conflict-marker lines on trunk 0 (5 of 5 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| run-timeout | agent-1 | landed | pass | 0 | - | 3.51M | 473.4k | $0.98 | 49 | 1322.91 | 717.52 | Bash:44 mcp__fleet__lease_acquire:1 bash:1 mcp__fleet__lease_extend:1 mcp__fleet__land_submit:1 | guessable |
| approval-reviewer | agent-2 | landed | pass | 0 | verification_failed,rebase_conflict | 2.84M | 266.2k | $0.97 | 40 | 1024.46 | 175.17 | Bash:32 mcp__fleet__land_submit:3 mcp__fleet__workspace_sync:2 mcp__fleet__lease_acquire:1 mcp__fleet__lease_extend:1 | clean |
| artifact-scanner | agent-3 | landed | pass | 0 | - | 1.92M | 189.4k | $0.95 | 24 | 787.91 | 111.14 | Bash:21 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | guessable |
| detect-loops | agent-4 | landed | pass | 0 | verification_failed,verification_failed | 5.10M | 772.7k | $1.48 | 54 | 1646.88 | 418.93 | Bash:48 mcp__fleet__land_submit:3 mcp__fleet__lease_acquire:1 mcp__fleet__lease_extend:1 | clean |
| fallback-attempts | agent-3 | landed | pass | 0 | - | 4.06M | 784.4k | $1.23 | 46 | 1020.61 | 229.38 | Bash:43 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | guessable |
