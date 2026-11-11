# S0 run approval-reviewer-try0-961221

**label: calibration**

- Workload: pydantic-ai-long at 0fc199f7f26b; suite: uv run --no-sync pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 1/1 tasks pass (100%); landed: 1/1
- Wall-clock: 483.9 s until every agent stopped; 483.9 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 1.8 at start, 2.03 at end
- CPU-seconds: agents 232.3, landing suites 199.7 (1 runs), agents' own pytest 64.9 (5 runs, 0 full)
- Tokens: input 46, cache write 90.6k, cache read 1.47M, output 24.8k, total 1.58M; cache writes 5.8% of input-side tokens and 47.9% of cost
- Cost: computed $0.76 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.76; difference $-0.0000 (-0.002%)
- Tools: {'Bash': 23}; exploration before the first edit: 295.1k tokens
- Tokens per hidden-test-passing task: 1.58M; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 30, 'passed': 30, 'failed': 0}
- Test slot: 4 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 3}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (1 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| approval-reviewer | agent-1 | landed | pass | 0 | - | 1.58M | 295.1k | $0.76 | 24 | 362.89 | 230.15 | Bash:23 | clean |
