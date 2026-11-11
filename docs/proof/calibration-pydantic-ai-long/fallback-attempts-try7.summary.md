# S0 run fallback-attempts-try7-6ad2fb

**label: calibration**

- Workload: pydantic-ai-long at 0fc199f7f26b; suite: uv run --no-sync pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 1/1 tasks pass (100%); landed: 1/1
- Wall-clock: 975.1 s until every agent stopped; 975.1 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.11 at start, 2.11 at end
- CPU-seconds: agents 500.9, landing suites 206.6 (1 runs), agents' own pytest 248.8 (18 runs, 0 full)
- Tokens: input 114, cache write 162.8k, cache read 6.65M, output 44.9k, total 6.85M; cache writes 2.4% of input-side tokens and 36.9% of cost
- Cost: computed $1.77 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $1.77; difference $+0.0000 (0.002%)
- Tools: {'Bash': 57, 'Read': 1}; exploration before the first edit: 1.24M tokens
- Tokens per hidden-test-passing task: 6.85M; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 13, 'passed': 13, 'failed': 0}
- Test slot: 4 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 4}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (1 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| fallback-attempts | agent-1 | landed | pass | 0 | - | 6.85M | 1.24M | $1.77 | 59 | 849.89 | 498.53 | Bash:57 Read:1 | guessable |
