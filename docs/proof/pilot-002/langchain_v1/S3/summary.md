# S3 run s3-eaaaa5

**development rerun (in-sample, A7): never pooled with the pilot**

- Workload: langchain_v1 at 98e4a0bd185c; suite: uv run --no-sync pytest tests/unit_tests --disable-socket --allow-unix-socket --benchmark-disable; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 7/8 tasks pass (88%); landed: 8/8
- Wall-clock: 894.8 s until every agent stopped; 894.7 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 0.32 at start, 1.82 at end
- CPU-seconds: agents 354.6, landing suites 849.3 (8 runs), agents' own pytest 242.8 (21 runs, 7 full)
- Tokens: input 212, cache write 287.5k, cache read 3.23M, output 86.6k, total 3.61M; cache writes 8.2% of input-side tokens and 49.2% of cost
- Cost: computed $2.34 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.34; difference $-0.0000 (-0.002%)
- Tools: {'Bash': 82, 'mcp__fleet__lease_acquire': 9, 'mcp__fleet__land_submit': 8, 'mcp__fleet__lease_wait': 7, 'Read': 2, 'mcp__fleet__workspace_sync': 2}; exploration before the first edit: 1.19M tokens
- Tokens per hidden-test-passing task: 515.1k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 76, 'passed': 76, 'failed': 0}
- Test slot: 27 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 24}, blocked 0 
- Lease compliance: {'changed_files': 23, 'inside_lease': 23, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 532.62 s in all, per agent {'agent-1': 177.06, 'agent-2': 355.56}; denials {'conflict': 1}; live at the end: 0
- Fleet landings: rejected none; 8 verification attempts, 0 flaky passes; on average 50.2 s in the queue, 85.4 s verifying
- Fleet early warnings: none; cleared 0; out-of-lease rejections at the fence: 0
- Fleet hook: 82 calls, 0 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'lease_acquire': 9, 'land_submit': 8, 'lease_wait': 7, 'workspace_sync': 2}; board and digest returned 0 bytes in all
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 355.56 s (configured wait 60.0 s), 532.62 s blocked in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.125, per landing 1.125 (9 runs, 1 of them baselines); protocol turns per task 3.25 (max 9); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| hitl-decision-ids | agent-1 | landed | pass | 0 | - | 203.3k | 13.9k | $0.24 | 8 | 188.49 | 14.88 | Bash:4 mcp__fleet__lease_acquire:1 Read:1 mcp__fleet__land_submit:1 | clean |
| fork-agent | agent-2 | landed | pass | 0 | - | 450.9k | 256.3k | $0.22 | 19 | 620.4 | 43.96 | Bash:9 mcp__fleet__lease_wait:5 mcp__fleet__lease_acquire:2 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 | clean |
| middleware-errors | agent-3 | landed | pass | 0 | - | 312.3k | 59.4k | $0.26 | 12 | 363.62 | 76.67 | Bash:9 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| pii-pseudonymize | agent-4 | landed | pass | 0 | - | 457.8k | 97.2k | $0.35 | 15 | 293.86 | 42.05 | Bash:12 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| early-return | agent-1 | landed | FAIL | 0 | - | 267.1k | 52.9k | $0.20 | 12 | 246.01 | 19.22 | Bash:9 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| limit-exit-marker | agent-4 | landed | pass | 0 | - | 182.9k | 36.5k | $0.16 | 9 | 237.2 | 10.0 | Bash:5 mcp__fleet__lease_acquire:1 Read:1 mcp__fleet__land_submit:1 | clean |
| hitl-decision-record | agent-3 | landed | pass | 0 | - | 593.2k | 120.1k | $0.37 | 17 | 331.1 | 43.35 | Bash:14 mcp__fleet__lease_acquire:1 mcp__fleet__land_submit:1 | clean |
| final-response-stream | agent-1 | landed | pass | 0 | - | 1.14M | 552.6k | $0.53 | 26 | 458.09 | 100.83 | Bash:20 mcp__fleet__lease_wait:2 mcp__fleet__lease_acquire:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 | clean |
