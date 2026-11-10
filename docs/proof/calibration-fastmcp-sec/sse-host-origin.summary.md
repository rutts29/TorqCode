# S0 run sse-host-origin-try0-c7b6be

**label: calibration**

- Workload: fastmcp-sec at 455c911ba93a; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 3; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 1/1 tasks pass (100%); landed: 1/1
- Wall-clock: 253.7 s until every agent stopped; 253.7 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 4.86 at start, 7.31 at end
- CPU-seconds: agents 28.0, landing suites 306.8 (1 runs), agents' own pytest 18.8 (2 runs, 0 full)
- Tokens: input 14, cache write 22.9k, cache read 153.0k, output 3.8k, total 179.7k; cache writes 13.0% of input-side tokens and 63.3% of cost
- Cost: computed $0.14 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.14; difference $-0.0000 (-0.025%)
- Tools: {'Bash': 6}; exploration before the first edit: 39.5k tokens
- Tokens per hidden-test-passing task: 179.7k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 8, 'passed': 8, 'failed': 0}
- Test slot: 4 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 3}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (1 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| sse-host-origin | agent-1 | landed | pass | 0 | - | 179.7k | 39.5k | $0.14 | 7 | 60.92 | 27.19 | Bash:6 | - |
