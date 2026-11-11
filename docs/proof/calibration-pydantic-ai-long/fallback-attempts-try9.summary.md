# S0 run fallback-attempts-try9-133ddd

**label: calibration**

- Workload: pydantic-ai-long at 0fc199f7f26b; suite: uv run --no-sync pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 1/1 tasks pass (100%); landed: 1/1
- Wall-clock: 731.8 s until every agent stopped; 731.8 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 1.01 at start, 2.18 at end
- CPU-seconds: agents 553.2, landing suites 205.9 (1 runs), agents' own pytest 468.7 (10 runs, 1 full)
- Tokens: input 104, cache write 121.8k, cache read 4.88M, output 41.9k, total 5.05M; cache writes 2.4% of input-side tokens and 34.9% of cost
- Cost: computed $1.39 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $1.39; difference $-0.0000 (-0.001%)
- Tools: {'Bash': 49, 'Read': 1}; exploration before the first edit: 528.5k tokens
- Tokens per hidden-test-passing task: 5.05M; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 15, 'passed': 15, 'failed': 0}
- Test slot: 5 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 3}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (1 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| fallback-attempts | agent-1 | landed | pass | 0 | - | 5.05M | 528.5k | $1.39 | 51 | 607.6 | 550.49 | Bash:49 Read:1 | guessable |
