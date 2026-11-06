# S3 run real-s3-4x4-3cab70

- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 4/4 tasks pass (100%); landed: 4/4
- Wall-clock: 305.1 s to last landing; reported throttle waits 0.0 s; load 6.56 at start, 8.36 at end
- CPU-seconds: agents 106.2, landing suites 129.5 (6 runs), agents' own pytest 31.1 (5 runs, 4 full)
- Tokens: input 64, cache write 33.5k, cache read 459.3k, output 8.9k, total 501.8k; list-price cost $0.27
- Tokens per hidden-test-passing task: 125.5k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 1; rejections: {'verification_failed': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 13, 'passed': 13, 'failed': 0}
- Test slot: 16 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 3 via Bash
- Egress: allowed {'api.anthropic.com': 12}, blocked 0 
- Lease compliance: {'changed_files': 12, 'inside_lease': 12, 'share': 1.0, 'out_of_lease_rejections': 0, 'file_tool_edit_denials': 0}
- Fleet leases: waited 372.2 s in all, per agent {'agent-1': 221.11, 'agent-2': 151.09}; denials none; live at the end: 0
- Fleet landings: rejected {'verification_failed': 1}; 6 verification attempts, 0 flaky passes; on average 0.4 s in the queue, 31.2 s verifying
- Fleet hook: 17 calls, 0 edit checks, 0 denied; needs-human: 0 (each one a human intervention, rejected automatically)
- Fleet tools: {'board_intents': 4, 'trunk_digest': 4, 'lease_acquire': 4, 'workspace_sync': 2, 'land_submit': 5, 'land_wait': 5}; board and digest returned 692 bytes in all

| task | agent | status | hidden | fix rounds | rejections | tokens | cost | turns | agent s | cpu s |
|---|---|---|---|---|---|---|---|---|---|---|
| tty-interactive | agent-1 | landed | pass | 0 | - | 134.4k | $0.06 | 12 | 302.88 | 33.52 |
| softwrap-style | agent-2 | landed | pass | 0 | - | 146.5k | $0.08 | 13 | 236.11 | 35.55 |
| print-empty-end | agent-3 | landed | pass | 0 | verification_failed | 138.7k | $0.07 | 13 | 164.64 | 21.5 |
| proxy-isatty | agent-4 | landed | pass | 0 | - | 82.3k | $0.05 | 9 | 80.09 | 14.12 |
