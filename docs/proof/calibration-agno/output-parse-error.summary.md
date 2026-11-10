# S0 run output-parse-error-try0-d33db6

**label: calibration**

- Workload: agno at f9272ec2dfd7; suite: uv run --no-sync pytest tests/unit; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 0/1 tasks pass (0%); landed: 1/1
- Wall-clock: 660.1 s until every agent stopped; 660.1 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.36 at start, 2.2 at end
- CPU-seconds: agents 323.8, landing suites 282.0 (1 runs), agents' own pytest 76.1 (4 runs, 1 full)
- Tokens: input 102, cache write 79.7k, cache read 2.77M, output 24.4k, total 2.88M; cache writes 2.8% of input-side tokens and 37.9% of cost
- Cost: computed $0.84 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.84; difference $+0.0000 (0.006%)
- Tools: {'Bash': 52}; exploration before the first edit: 241.7k tokens
- Tokens per hidden-test-passing task: -; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 70, 'passed': 70, 'failed': 0}
- Test slot: 7 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 3}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (1 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| output-parse-error | agent-1 | landed | FAIL | 0 | - | 2.88M | 241.7k | $0.84 | 53 | 494.48 | 322.56 | Bash:52 | clean |
