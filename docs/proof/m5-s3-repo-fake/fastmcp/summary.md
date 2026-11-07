# S3 run s3-fastmcp-fake-851a34 (FAKE AGENT, synthetic tokens)

- Workload: fastmcp at 6884153bfe5b; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 3; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-fake (requested claude-sonnet-5-5, effort medium); agents: 2
- Hidden tests: 2/2 tasks pass (100%); landed: 2/2
- Wall-clock: 1302.2 s to last landing; reported throttle waits 0.0 s; load 5.44 at start, 2.2 at end
- CPU-seconds: agents 3.1, landing suites 2121.9 (2 runs), agents' own pytest 0 (0 runs, 0 full)
- Tokens: input 200, cache write 400, cache read 2.0k, output 100, total 2.7k; cache writes 15.4% of input-side tokens and None of cost
- Cost: computed $0.00 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.02; difference $-0.0200 (-100.0%); no price for ['claude-fake']
- Tools: {'Read': 4, 'mcp__fleet__land_wait': 3, 'mcp__fleet__board_intents': 2, 'mcp__fleet__trunk_digest': 2, 'mcp__fleet__lease_acquire': 2, 'Edit': 2, 'Bash': 2, 'mcp__fleet__workspace_sync': 2, 'mcp__fleet__land_submit': 2}; exploration before the first edit: 20 tokens
- Tokens per hidden-test-passing task: 1.4k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 0, 'passed': 0, 'failed': 0}
- Test slot: 6 full-suite runs, 0 overlaps; files seen by more than one task: 1 via Read, about 1 via Bash
- Egress: allowed {}, blocked 0 
- Lease compliance: {'changed_files': 4, 'inside_lease': 4, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 0 s in all, per agent {}; denials none; live at the end: 0
- Fleet landings: rejected none; 2 verification attempts, 0 flaky passes; on average 350.2 s in the queue, 647.4 s verifying
- Fleet early warnings: none; cleared 0; out-of-lease rejections at the fence: 0
- Fleet hook: 4 calls, 4 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'board_intents': 2, 'trunk_digest': 2, 'lease_acquire': 2, 'workspace_sync': 2, 'land_submit': 2, 'land_wait': 3}; board and digest returned 344 bytes in all

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| server-stop | agent-1 | landed | pass | 0 | - | 1.4k | 10 | $0.01 | 3 | 706.13 | 0.78 | Read:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 Bash:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 mcp__fleet__land_wait:1 | guessable |
| trim-capabilities | agent-2 | landed | pass | 0 | - | 1.4k | 10 | $0.01 | 3 | 1301.02 | 0.78 | Read:2 mcp__fleet__land_wait:2 mcp__fleet__board_intents:1 mcp__fleet__trunk_digest:1 mcp__fleet__lease_acquire:1 Edit:1 Bash:1 mcp__fleet__workspace_sync:1 mcp__fleet__land_submit:1 | clean |
