# S0 run trailing-context-b0-9924b2

**label: calibration**

- Workload: agno at f9272ec2dfd7; suite: uv run --no-sync pytest tests/unit; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 1/1 tasks pass (100%); landed: 1/1
- Wall-clock: 348.6 s until every agent stopped; 348.6 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 7.16 at start, 5.8 at end
- CPU-seconds: agents 58.3, landing suites 280.5 (1 runs), agents' own pytest 45.2 (2 runs, 0 full)
- Tokens: input 30, cache write 36.0k, cache read 427.7k, output 9.0k, total 472.8k; cache writes 7.8% of input-side tokens and 52.0% of cost
- Cost: computed $0.28 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.28; difference $+0.0000 (0.001%)
- Tools: {'Bash': 14}; exploration before the first edit: 100.0k tokens
- Tokens per hidden-test-passing task: 472.8k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 16, 'passed': 16, 'failed': 0}
- Test slot: 4 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 3}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (1 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| trailing-context | agent-1 | landed | pass | 0 | - | 472.8k | 100.0k | $0.28 | 15 | 128.87 | 57.08 | Bash:14 | clean |
