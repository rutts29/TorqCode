# S2 run fake-s2-fastmcp-8ee005 (FAKE AGENT, synthetic tokens)

- Workload: fastmcp at 6884153bfe5b; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 3; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-fake (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 1810.1 s to last landing; reported throttle waits 0.0 s; load 1.75 at start, 2.03 at end
- CPU-seconds: agents 9.2, landing suites 3459.0 (8 runs), agents' own pytest 0 (0 runs, 0 full)
- Tokens: input 800, cache write 1.6k, cache read 8.0k, output 400, total 10.8k; cache writes 15.4% of input-side tokens and None of cost
- Cost: computed $0.00 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.08; difference $-0.0800 (-100.0%); no price for ['claude-fake']
- Tools: {'Read': 16, 'Edit': 8, 'Bash': 8}; exploration before the first edit: 32 tokens
- Tokens per hidden-test-passing task: 1.4k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 0, 'passed': 0, 'failed': 0}
- Test slot: 18 full-suite runs, 0 overlaps; files seen by more than one task: 1 via Read, about 1 via Bash
- Egress: allowed {}, blocked 0 

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| server-unmount | agent-1 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 3.24 | 0.6 | Read:2 Edit:1 Bash:1 | guessable |
| context-class | agent-2 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 4.19 | 0.62 | Read:2 Edit:1 Bash:1 | guessable |
| omit-output-schema | agent-3 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 3.13 | 0.63 | Read:2 Edit:1 Bash:1 | guessable |
| server-stop | agent-4 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 4.9 | 0.7 | Read:2 Edit:1 Bash:1 | guessable |
| trim-capabilities | agent-3 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 4.64 | 0.29 | Read:2 Edit:1 Bash:1 | clean |
| tool-cache-ttl | agent-1 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 3.94 | 0.28 | Read:2 Edit:1 Bash:1 | clean |
| scope-failure-hook | agent-2 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 4.79 | 0.25 | Read:2 Edit:1 Bash:1 | guessable |
| require-one-of | agent-4 | landed | pass | 0 | - | 1.4k | 4 | $0.01 | 3 | 3.29 | 0.28 | Read:2 Edit:1 Bash:1 | guessable |
