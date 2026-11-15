# S2 run s2-r1-60427f

**label: 0.1.0 measured (c), in-sample**

- Workload: pydantic-ai-long at 0fc199f7f26b; suite: uv run --no-sync pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 4/5 tasks pass (80%); landed: 5/5
- Wall-clock: 1406.6 s until every agent stopped; 1406.5 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 1.22 at start, 1.94 at end
- CPU-seconds: agents 2307.9, landing suites 1104.1 (5 runs), agents' own pytest 1641.9 (58 runs, 0 full)
- Tokens: input 358, cache write 600.9k, cache read 14.78M, output 184.2k, total 15.56M; cache writes 3.9% of input-side tokens and 42.0% of cost
- Cost: computed $5.72 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $5.72; difference $-0.0001 (-0.002%)
- Tools: {'Bash': 176, 'Read': 1}; exploration before the first edit: 1.81M tokens
- Tokens per hidden-test-passing task: 3.89M; wasted (never landed): 0; rework (fix rounds): 497.5k over 1 rounds
- Conflicts: 1; red suites at landing: 0; rejections: {'conflict': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 191, 'passed': 191, 'failed': 0}
- Test slot: 14 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 21 via Bash
- Egress: allowed {'api.anthropic.com': 18}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 1; naming a test 0, naming the conflicting landings 0, naming files only 1, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (5 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 1, broken-trunk events 0, regressions 0
- Conflicts: 1 conflict rejections, 0 found at workspace_sync first; 1 resolve rounds, 1 resolved and landed; rework 497,515 tokens, $0.0668, 0.7 min; left unresolved 0; conflict-marker lines on trunk 0 (5 of 5 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| fallback-attempts | agent-1 | landed | pass | 0 | - | 3.13M | 397.2k | $1.07 | 38 | 540.13 | 269.79 | Bash:36 Read:1 | guessable |
| run-timeout | agent-2 | landed | pass | 0 | - | 3.74M | 352.7k | $1.17 | 45 | 1106.83 | 1266.61 | Bash:44 | guessable |
| artifact-scanner | agent-3 | landed | FAIL | 1 | conflict | 3.08M | 303.6k | $1.27 | 34 | 600.44 | 239.01 | Bash:32 | guessable |
| approval-reviewer | agent-4 | landed | pass | 0 | - | 1.46M | 225.5k | $0.81 | 21 | 316.3 | 148.31 | Bash:20 | clean |
| detect-loops | agent-4 | landed | pass | 0 | - | 4.15M | 528.9k | $1.41 | 45 | 732.14 | 373.99 | Bash:44 | clean |
