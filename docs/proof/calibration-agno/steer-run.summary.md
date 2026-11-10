# S0 run steer-run-try0-89b00d

**label: calibration**

- Workload: agno at f9272ec2dfd7; suite: uv run --no-sync pytest tests/unit; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 1/1 tasks pass (100%); landed: 1/1
- Wall-clock: 761.0 s until every agent stopped; 761.0 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 1.18 at start, 2.36 at end
- CPU-seconds: agents 711.5, landing suites 286.7 (1 runs), agents' own pytest 426.2 (5 runs, 1 full)
- Tokens: input 46, cache write 65.1k, cache read 951.4k, output 19.4k, total 1.04M; cache writes 6.4% of input-side tokens and 47.4% of cost
- Cost: computed $0.55 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.55; difference $-0.0000 (-0.005%)
- Tools: {'Bash': 23}; exploration before the first edit: 178.2k tokens
- Tokens per hidden-test-passing task: 1.04M; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 12, 'passed': 12, 'failed': 0}
- Test slot: 5 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 3}, blocked 42 ['example.com', 'os-api.agno.com']
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (1 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| steer-run | agent-1 | landed | pass | 0 | - | 1.04M | 178.2k | $0.55 | 24 | 600.47 | 710.27 | Bash:23 | clean |
