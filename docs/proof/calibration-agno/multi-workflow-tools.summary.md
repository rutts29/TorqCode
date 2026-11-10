# S0 run multi-workflow-tools-b0-e65ec5

**label: calibration**

- Workload: agno at f9272ec2dfd7; suite: uv run --no-sync pytest tests/unit; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 1/1 tasks pass (100%); landed: 1/1
- Wall-clock: 383.2 s until every agent stopped; 383.2 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 5.89 at start, 6.59 at end
- CPU-seconds: agents 120.1, landing suites 282.6 (1 runs), agents' own pytest 6.0 (2 runs, 0 full)
- Tokens: input 20, cache write 26.7k, cache read 234.5k, output 7.6k, total 268.8k; cache writes 10.2% of input-side tokens and 51.8% of cost
- Cost: computed $0.21 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.21; difference $+0.0000 (0.017%)
- Tools: {'Bash': 8, 'Read': 1}; exploration before the first edit: 107.1k tokens
- Tokens per hidden-test-passing task: 268.8k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 0, 'passed': 0, 'failed': 0}
- Test slot: 4 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 3}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (1 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| multi-workflow-tools | agent-1 | landed | pass | 0 | - | 268.8k | 107.1k | $0.21 | 10 | 205.83 | 119.12 | Bash:8 Read:1 | guessable |
