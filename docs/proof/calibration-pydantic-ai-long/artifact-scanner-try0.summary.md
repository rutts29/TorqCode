# S0 run artifact-scanner-try0-7185f2

**label: calibration**

- Workload: pydantic-ai-long at 0fc199f7f26b; suite: uv run --no-sync pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 1/1 tasks pass (100%); landed: 1/1
- Wall-clock: 547.4 s until every agent stopped; 547.4 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.09 at start, 2.32 at end
- CPU-seconds: agents 164.6, landing suites 199.9 (1 runs), agents' own pytest 109.7 (7 runs, 0 full)
- Tokens: input 50, cache write 120.2k, cache read 1.88M, output 41.3k, total 2.04M; cache writes 6.0% of input-side tokens and 44.5% of cost
- Cost: computed $1.08 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $1.08; difference $-0.0000 (-0.001%)
- Tools: {'Bash': 22, 'Read': 1}; exploration before the first edit: 372.8k tokens
- Tokens per hidden-test-passing task: 2.04M; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 80, 'passed': 80, 'failed': 0}
- Test slot: 4 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 3}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (1 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| artifact-scanner | agent-1 | landed | pass | 0 | - | 2.04M | 372.8k | $1.08 | 24 | 426.9 | 162.28 | Bash:22 Read:1 | guessable |
