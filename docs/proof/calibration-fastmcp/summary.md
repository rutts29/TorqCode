# S0 run s0-fastmcp-2d9f50

- Workload: fastmcp at 6884153bfe5b; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 3; flaky (passed on a rerun): 0 ; landing suites rerun: 1
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 4226.1 s to last landing; reported throttle waits 0.0 s; load 0.29 at start, 2.16 at end
- CPU-seconds: agents 1046.5, landing suites 4942.7 (10 runs), agents' own pytest 803.2 (27 runs, 1 full)
- Tokens: input 204, cache write 270.5k, cache read 2.96M, output 63.5k, total 3.29M; cache writes 8.4% of input-side tokens and 53.8% of cost
- Cost: computed $2.01 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.01; difference $+0.0000 (0.002%)
- Tools: {'Bash': 92, 'Read': 2, 'bash': 1}; exploration before the first edit: 850.3k tokens
- Tokens per hidden-test-passing task: 411.5k; wasted (never landed): 0; rework (fix rounds): 194.6k over 1 rounds
- Conflicts: 0; red suites at landing: 1; rejections: {'red_suite': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 93, 'passed': 93, 'failed': 0}
- Test slot: 21 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 8 via Bash
- Egress: allowed {'api.anthropic.com': 27}, blocked 82 ['github.com', 'pypi.org', 'raw.githubusercontent.com']

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| server-unmount | agent-1 | landed | pass | 0 | - | 406.0k | 150.1k | $0.26 | 13 | 200.2 | 126.44 | Bash:12 | guessable |
| context-class | agent-1 | landed | pass | 0 | - | 400.7k | 85.7k | $0.23 | 13 | 433.59 | 369.38 | Bash:12 | guessable |
| omit-output-schema | agent-1 | landed | pass | 0 | - | 626.0k | 176.0k | $0.35 | 16 | 214.82 | 126.82 | Bash:15 | guessable |
| server-stop | agent-1 | landed | pass | 1 | red_suite | 510.7k | 40.5k | $0.27 | 16 | 170.81 | 88.23 | Bash:14 | guessable |
| trim-capabilities | agent-1 | landed | pass | 0 | - | 565.7k | 212.2k | $0.32 | 16 | 206.62 | 111.48 | Bash:15 | clean |
| tool-cache-ttl | agent-1 | landed | pass | 0 | - | 282.2k | 38.7k | $0.21 | 10 | 80.13 | 33.27 | Bash:7 Read:2 | clean |
| scope-failure-hook | agent-1 | landed | pass | 0 | - | 268.7k | 60.6k | $0.20 | 10 | 131.21 | 83.39 | Bash:9 | guessable |
| require-one-of | agent-1 | landed | pass | 0 | - | 231.8k | 86.5k | $0.17 | 10 | 141.02 | 103.09 | Bash:8 bash:1 | guessable |
