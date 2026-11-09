# S3 run s3-e74b45

**development rerun (in-sample, A7): never pooled with the pilot**

- Workload: dspy at c4005960089a; suite: uv run --no-sync pytest tests -m 'not extra and not deno' --ignore=tests/signatures/test_adapter_image.py --ignore=tests/examples; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 1432.6 s until every agent stopped; 1432.6 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 1.9 at start, 1.78 at end
- CPU-seconds: agents 242.2, landing suites 1974.8 (8 runs), agents' own pytest 157.8 (23 runs, 0 full)
- Tokens: input 204, cache write 297.9k, cache read 3.64M, output 87.2k, total 4.03M; cache writes 7.6% of input-side tokens and 49.1% of cost
- Cost: computed $2.43 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.43; difference $+0.0000 (0.002%)
- Tools: {'Bash': 76, 'mcp__fleet__lease_wait': 10, 'mcp__fleet__lease_acquire': 8, 'mcp__fleet__land_submit': 8, 'Read': 4, 'mcp__fleet__workspace_sync': 3}; exploration before the first edit: 534.5k tokens
- Tokens per hidden-test-passing task: 503.2k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 50, 'passed': 50, 'failed': 0}
- Test slot: 18 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 10 via Bash
- Egress: allowed {'api.anthropic.com': 30}, blocked 0 
- Lease compliance: {'changed_files': 31, 'inside_lease': 31, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 734.26 s in all, per agent {'agent-2': 259.09, 'agent-3': 146.89, 'agent-4': 328.28}; denials none; live at the end: 0
- Fleet landings: rejected none; 8 verification attempts, 0 flaky passes; on average 205.0 s in the queue, 173.0 s verifying
- Fleet early warnings: {'call': 3}; cleared 2; out-of-lease rejections at the fence: 0
- Fleet hook: 76 calls, 0 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'lease_acquire': 8, 'land_submit': 8, 'lease_wait': 10, 'workspace_sync': 3}; board and digest returned 0 bytes in all
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 60.19 s (configured wait 60.0 s), 633.6 s blocked in lease calls, 3025.52 s blocked in landing calls (longest 520.72 s); ticket queue, informational: longest 328.28 s, 734.26 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.125, per landing 1.125 (9 runs, 1 of them baselines); protocol turns per task 3.62 (max 7); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| parallel-rate-limit | agent-1 | landed | pass | 0 | - | 119.9k | 13.8k | $0.18 | 6 | 325.65 | 9.58 | Bash:3 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | guessable |
| evaluate-partial | agent-2 | landed | pass | 0 | - | 604.4k | 63.7k | $0.32 | 20 | 784.18 | 24.97 | Bash:12 mcp__fleet__lease_wait:4 mcp__fleet__lease_acquire:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 | guessable |
| fs-tools | agent-3 | landed | pass | 0 | - | 222.9k | 29.9k | $0.26 | 11 | 623.81 | 19.56 | Bash:8 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| settings-json | agent-4 | landed | pass | 0 | - | 301.5k | 78.8k | $0.23 | 12 | 474.96 | 14.3 | Bash:9 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| stream-adapter-protocol | agent-1 | landed | pass | 0 | - | 341.8k | 58.0k | $0.24 | 13 | 622.28 | 42.26 | Bash:10 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| stream-cancel | agent-4 | landed | pass | 0 | - | 1.89M | 97.8k | $0.81 | 31 | 956.27 | 89.54 | Bash:23 mcp__fleet__lease_wait:4 mcp__fleet__lease_acquire:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 | guessable |
| evaluate-latency | agent-3 | landed | pass | 0 | - | 320.5k | 127.4k | $0.21 | 13 | 473.95 | 12.68 | Bash:4 Read:3 mcp__fleet__lease_wait:2 mcp__fleet__lease_acquire:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 | clean |
| tool-approval | agent-2 | landed | pass | 0 | - | 225.9k | 65.0k | $0.18 | 11 | 463.14 | 26.96 | Bash:7 mcp__fleet__lease_acquire:1 Read:1 mcp__fleet__land_submit:1 | clean |
