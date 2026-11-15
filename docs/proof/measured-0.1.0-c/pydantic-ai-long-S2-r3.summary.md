# S2 run s2-r3-77e10f

**label: 0.1.0 measured (c), in-sample**

- Workload: pydantic-ai-long at 0fc199f7f26b; suite: uv run --no-sync pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 4/5 tasks pass (80%); landed: 5/5
- Wall-clock: 1327.6 s until every agent stopped; 1327.6 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.6 at start, 1.74 at end
- CPU-seconds: agents 1884.7, landing suites 1095.7 (5 runs), agents' own pytest 1224.0 (62 runs, 1 full)
- Tokens: input 430, cache write 630.7k, cache read 18.96M, output 202.3k, total 19.79M; cache writes 3.2% of input-side tokens and 39.2% of cost
- Cost: computed $6.44 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $6.44; difference $-0.0000 (-0.0%)
- Tools: {'Bash': 207, 'Read': 1}; exploration before the first edit: 2.22M tokens
- Tokens per hidden-test-passing task: 4.95M; wasted (never landed): 0; rework (fix rounds): 979.1k over 2 rounds
- Conflicts: 2; red suites at landing: 0; rejections: {'conflict': 2}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 194, 'passed': 194, 'failed': 0}
- Test slot: 15 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 29 via Bash
- Egress: allowed {'api.anthropic.com': 21}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 2; naming a test 0, naming the conflicting landings 0, naming files only 2, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (5 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 2, broken-trunk events 0, regressions 0
- Conflicts: 2 conflict rejections, 0 found at workspace_sync first; 2 resolve rounds, 2 resolved and landed; rework 979,074 tokens, $0.1615, 1.6 min; left unresolved 0; conflict-marker lines on trunk 0 (5 of 5 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| run-timeout | agent-1 | landed | pass | 0 | - | 3.61M | 373.9k | $1.09 | 45 | 843.59 | 536.94 | Bash:44 | guessable |
| approval-reviewer | agent-2 | landed | pass | 0 | - | 1.83M | 308.1k | $0.84 | 28 | 340.18 | 145.86 | Bash:27 | clean |
| artifact-scanner | agent-3 | landed | FAIL | 1 | conflict | 4.48M | 275.1k | $1.53 | 47 | 853.41 | 425.99 | Bash:45 | guessable |
| detect-loops | agent-4 | landed | pass | 1 | conflict | 4.05M | 323.5k | $1.46 | 40 | 782.31 | 364.29 | Bash:38 | clean |
| fallback-attempts | agent-2 | landed | pass | 0 | - | 5.82M | 939.9k | $1.52 | 55 | 669.34 | 401.37 | Bash:53 Read:1 | guessable |
