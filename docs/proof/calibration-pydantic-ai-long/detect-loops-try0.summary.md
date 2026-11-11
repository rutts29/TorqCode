# S0 run detect-loops-try0-87d9fa

**label: calibration**

- Workload: pydantic-ai-long at 0fc199f7f26b; suite: uv run --no-sync pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 1/1 tasks pass (100%); landed: 1/1
- Wall-clock: 585.0 s until every agent stopped; 585.0 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.35 at start, 2.19 at end
- CPU-seconds: agents 224.7, landing suites 201.3 (1 runs), agents' own pytest 130.8 (11 runs, 0 full)
- Tokens: input 76, cache write 118.5k, cache read 3.28M, output 35.1k, total 3.43M; cache writes 3.5% of input-side tokens and 41.1% of cost
- Cost: computed $1.15 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $1.15; difference $-0.0000 (-0.003%)
- Tools: {'Bash': 36, 'bash': 1}; exploration before the first edit: 1.31M tokens
- Tokens per hidden-test-passing task: 3.43M; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 33, 'passed': 33, 'failed': 0}
- Test slot: 4 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 3}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (1 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| detect-loops | agent-1 | landed | pass | 0 | - | 3.43M | 1.31M | $1.15 | 38 | 462.74 | 222.46 | Bash:36 bash:1 | clean |
