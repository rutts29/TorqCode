# S0 run openapi-undeclared-args--4fee0a

**label: calibration**

- Workload: fastmcp-sec at 455c911ba93a; suite: uv run --no-sync pytest tests -m 'not integration and not client_process and not subprocess_heavy and not conformance' --timeout=30 --inline-snapshot=disable --ignore=tests/conformance --ignore=tests/integration_tests --ignore=tests/downstream; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 1/1 tasks pass (100%); landed: 1/1
- Wall-clock: 280.6 s until every agent stopped; 280.6 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 0.39 at start, 4.58 at end
- CPU-seconds: agents 155.1, landing suites 323.1 (1 runs), agents' own pytest 143.1 (5 runs, 0 full)
- Tokens: input 20, cache write 29.1k, cache read 262.4k, output 5.2k, total 296.7k; cache writes 10.0% of input-side tokens and 59.6% of cost
- Cost: computed $0.20 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.20; difference $-0.0000 (-0.005%)
- Tools: {'Bash': 10}; exploration before the first edit: 63.1k tokens
- Tokens per hidden-test-passing task: 296.7k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 3, 'passed': 3, 'failed': 0}
- Test slot: 4 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 3}, blocked 8 ['api.example.com', 'raw.githubusercontent.com']
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (1 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| openapi-undeclared-args | agent-1 | landed | pass | 0 | - | 296.7k | 63.1k | $0.20 | 11 | 106.07 | 154.29 | Bash:10 | - |
