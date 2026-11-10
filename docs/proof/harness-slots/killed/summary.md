# S0 run killed-6f6e31 (FAKE AGENT, synthetic tokens)

- Workload: tasks at 9d8f9a372cc5; suite: python -m pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: - (requested claude-sonnet-5-5, effort medium); agents: 1
- Hidden tests: 0/1 tasks pass (0%); landed: 0/1
- Wall-clock: 15.7 s until every agent stopped; None s to the last landing (protocol §3); reported throttle waits 0.0 s; load 1.2 at start, 1.16 at end
- CPU-seconds: agents 0.6, landing suites 0 (0 runs), agents' own pytest 0 (0 runs, 0 full)
- Tokens: input 6, cache write 300, cache read 3.0k, output 654, total 4.0k; cache writes 9.1% of input-side tokens and None of cost
- Cost: computed $0.00 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.00; difference $+0.0000 (None%); no price for ['claude-fake']
- Tools: none; exploration before the first edit: 3.3k tokens
- Tokens per hidden-test-passing task: -; wasted (never landed): 4.0k; rework (fix rounds): 0 over 0 rounds
- Conflicts: 0; red suites at landing: 0; rejections: none
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 0, 'passed': 0, 'failed': 0}
- Test slot: 4 full-suite runs, 0 overlaps; files seen by more than one task: 0 via Read, about 0 via Bash
- Egress: allowed {}, blocked 0 
- Tokens truncated (a session was killed mid-turn; its output is the API's last usage record, or the stream's opening snapshot where the transcript lacked it): ['live-empty']
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 1, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 0; naming a test 0, naming files only 0, naming nothing 0; verification attempts per landing -, full-suite runs per attempt -, per landing - (0 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 0, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| live-empty | agent-1 | agent_failed | FAIL | 0 | - | 4.0k | 3.3k | $0.00 | 0 | 15.12 | 0.22 |  | - |
