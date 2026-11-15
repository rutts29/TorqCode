# S2 run s2-r3-0bc1fd

**label: 0.1.0 measured (c), in-sample**

- Workload: agno at f9272ec2dfd7; suite: uv run --no-sync pytest tests/unit; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 7/8 tasks pass (88%); landed: 8/8
- Wall-clock: 1817.0 s until every agent stopped; 1817.0 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 2.35 at start, 2.29 at end
- CPU-seconds: agents 1647.5, landing suites 2329.7 (8 runs), agents' own pytest 535.3 (22 runs, 1 full)
- Tokens: input 330, cache write 330.3k, cache read 5.90M, output 101.5k, total 6.33M; cache writes 5.3% of input-side tokens and 45.2% of cost
- Cost: computed $2.93 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.93; difference $-0.0000 (-0.0%)
- Tools: {'Bash': 157, 'Read': 1}; exploration before the first edit: 1.13M tokens
- Tokens per hidden-test-passing task: 904.0k; wasted (never landed): 0; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 77, 'passed': 77, 'failed': 0}
- Test slot: 21 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 3 via Bash
- Egress: allowed {'api.anthropic.com': 25}, blocked 31 ['example.com', 'os-api.agno.com']
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming the conflicting landings 0, naming files only 0, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (8 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 0, broken-trunk events 0, regressions 0
- Conflicts: 0 conflict rejections, 0 found at workspace_sync first; 0 resolve rounds, 0 resolved and landed; rework 0 tokens, $0.0000, 0.0 min; left unresolved 0; conflict-marker lines on trunk 0 (8 of 8 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| multi-workflow-tools | agent-1 | landed | pass | 0 | - | 310.4k | 107.1k | $0.22 | 11 | 287.02 | 181.32 | Bash:9 Read:1 | guessable |
| background-summary | agent-2 | landed | pass | 0 | - | 538.4k | 99.6k | $0.27 | 17 | 245.84 | 124.75 | Bash:16 | clean |
| output-parse-error | agent-3 | landed | pass | 0 | - | 1.55M | 253.9k | $0.54 | 36 | 751.98 | 488.95 | Bash:35 | clean |
| replay-fixtures | agent-4 | landed | pass | 0 | - | 496.2k | 147.4k | $0.30 | 14 | 328.78 | 223.62 | Bash:13 | clean |
| steer-run | agent-2 | landed | pass | 0 | - | 1.37M | 151.2k | $0.58 | 28 | 471.19 | 316.57 | Bash:27 | clean |
| workflow-hooks | agent-1 | landed | FAIL | 0 | - | 831.7k | 171.7k | $0.40 | 21 | 311.58 | 198.8 | Bash:20 | guessable |
| trailing-context | agent-4 | landed | pass | 0 | - | 518.5k | 149.7k | $0.28 | 17 | 137.77 | 65.67 | Bash:16 | clean |
| refresh-tools | agent-3 | landed | pass | 0 | - | 713.4k | 52.1k | $0.33 | 22 | 116.02 | 40.71 | Bash:21 | clean |
