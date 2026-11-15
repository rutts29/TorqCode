# S2 run s2-r2-d32193

**label: 0.1.0 measured (c), in-sample**

- Workload: pydantic-ai-long at 0fc199f7f26b; suite: uv run --no-sync pytest tests; quarantined tests: 0; flaky (passed on a rerun): 1 [('scoring', 'tests/harness/artifact_scanning/test_scanner.py::test_large_artifact_scans_quickly[a\\u200b]')]; landing suites rerun: 2
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 4/5 tasks pass (80%); landed: 5/5
- Wall-clock: 1854.7 s until every agent stopped; 1854.7 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 1.92 at start, 1.96 at end
- CPU-seconds: agents 2475.8, landing suites 1942.8 (9 runs), agents' own pytest 1544.4 (74 runs, 0 full)
- Tokens: input 468, cache write 635.4k, cache read 21.59M, output 221.6k, total 22.44M; cache writes 2.9% of input-side tokens and 36.7% of cost
- Cost: computed $6.92 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $6.92; difference $-0.0000 (-0.0%)
- Tools: {'Bash': 223, 'Read': 1}; exploration before the first edit: 3.28M tokens
- Tokens per hidden-test-passing task: 5.61M; wasted (never landed): 0; rework (fix rounds): 2.25M over 4 rounds
- Conflicts: 2; red suites at landing: 2; rejections: {'red_suite': 2, 'conflict': 2}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 212, 'passed': 212, 'failed': 0}
- Test slot: 19 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 20 via Bash
- Egress: allowed {'api.anthropic.com': 27}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 4; naming a test 2, naming the conflicting landings 0, naming files only 2, naming nothing 0; verification attempts per landing 1.8, full-suite runs per attempt 1.0, per landing 1.8 (9 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 2, broken-trunk events 0, regressions 0
- Conflicts: 2 conflict rejections, 0 found at workspace_sync first; 2 resolve rounds, 2 resolved and landed; rework 1,483,619 tokens, $0.1942, 2.5 min; left unresolved 0; conflict-marker lines on trunk 0 (5 of 5 landed diffs read)

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| approval-reviewer | agent-1 | landed | pass | 2 | red_suite,conflict | 3.09M | 269.9k | $1.01 | 39 | 537.62 | 351.48 | Bash:36 | clean |
| detect-loops | agent-2 | landed | pass | 2 | red_suite,conflict | 7.15M | 933.3k | $1.88 | 67 | 1111.12 | 636.3 | Bash:64 | clean |
| run-timeout | agent-3 | landed | pass | 0 | - | 3.09M | 341.2k | $1.09 | 38 | 530.01 | 276.02 | Bash:37 | guessable |
| artifact-scanner | agent-4 | landed | FAIL | 0 | - | 3.26M | 861.5k | $1.35 | 37 | 598.48 | 304.65 | Bash:36 | guessable |
| fallback-attempts | agent-3 | landed | pass | 0 | - | 5.85M | 878.6k | $1.58 | 52 | 821.48 | 896.41 | Bash:50 Read:1 | guessable |
