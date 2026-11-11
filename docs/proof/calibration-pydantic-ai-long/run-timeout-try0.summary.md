# S0 run run-timeout-try0-938c67

**label: calibration**

- Workload: pydantic-ai-long at 0fc199f7f26b; suite: uv run --no-sync pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 1/1 tasks pass (100%); landed: 1/1
- Wall-clock: 782.6 s until every agent stopped; 782.6 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.23 at start, 1.87 at end
- CPU-seconds: agents 558.2, landing suites 201.9 (1 runs), agents' own pytest 384.1 (24 runs, 0 full)
- Tokens: input 78, cache write 95.0k, cache read 2.75M, output 30.7k, total 2.88M; cache writes 3.3% of input-side tokens and 39.5% of cost
- Cost: computed $0.96 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.96; difference $+0.0000 (0.004%)
- Tools: {'Bash': 39}; exploration before the first edit: 286.7k tokens
- Tokens per hidden-test-passing task: 2.88M; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 19, 'passed': 19, 'failed': 0}
- Test slot: 4 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 3}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (1 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| run-timeout | agent-1 | landed | pass | 0 | - | 2.88M | 286.7k | $0.96 | 40 | 657.44 | 555.95 | Bash:39 | guessable |
