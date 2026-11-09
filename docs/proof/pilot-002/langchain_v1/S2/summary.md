# S2 run s2-ae03e9

**development rerun (in-sample, A7): never pooled with the pilot**

- Workload: langchain_v1 at 98e4a0bd185c; suite: uv run --no-sync pytest tests/unit_tests --disable-socket --allow-unix-socket --benchmark-disable; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-sonnet-5-5 (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 7/8 tasks pass (88%); landed: 8/8
- Wall-clock: 607.6 s until every agent stopped; 607.6 s to the last landing (protocol §3); reported throttle waits 0.0 s; load 1.75 at start, 1.89 at end
- CPU-seconds: agents 322.8, landing suites 501.5 (8 runs), agents' own pytest 238.3 (21 runs, 8 full)
- Tokens: input 188, cache write 262.6k, cache read 2.23M, output 78.4k, total 2.57M; cache writes 10.5% of input-side tokens and 51.0% of cost
- Cost: computed $2.06 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $2.06; difference $-0.0002 (-0.008%)
- Tools: {'Bash': 86}; exploration before the first edit: 584.1k tokens
- Tokens per hidden-test-passing task: 367.1k; wasted (never landed): 0; rework (fix rounds): 160.5k over 1 rounds
- Conflicts: 1; red suites at landing: 0; rejections: {'conflict': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 78, 'passed': 76, 'failed': 0}
- Test slot: 28 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {'api.anthropic.com': 27}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 1; naming a test 0, naming files only 1, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (8 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 1, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| fork-agent | agent-1 | landed | pass | 0 | - | 315.4k | 87.0k | $0.23 | 13 | 130.01 | 44.45 | Bash:12 | clean |
| middleware-errors | agent-2 | landed | pass | 0 | - | 342.7k | 54.7k | $0.29 | 11 | 158.8 | 39.78 | Bash:10 | clean |
| limit-exit-marker | agent-3 | landed | pass | 0 | - | 152.0k | 29.8k | $0.17 | 7 | 50.61 | 21.62 | Bash:6 | clean |
| final-response-stream | agent-4 | landed | pass | 0 | - | 426.9k | 159.8k | $0.34 | 15 | 179.2 | 42.59 | Bash:14 | clean |
| hitl-decision-record | agent-3 | landed | pass | 0 | - | 407.4k | 73.7k | $0.27 | 15 | 156.59 | 55.02 | Bash:14 | clean |
| hitl-decision-ids | agent-1 | landed | pass | 1 | conflict | 363.0k | 39.6k | $0.22 | 14 | 175.13 | 47.04 | Bash:12 | clean |
| early-return | agent-2 | landed | pass | 0 | - | 225.8k | 49.2k | $0.20 | 9 | 106.45 | 38.16 | Bash:8 | clean |
| pii-pseudonymize | agent-4 | landed | FAIL | 0 | - | 336.7k | 90.3k | $0.34 | 11 | 169.87 | 28.83 | Bash:10 | clean |
