# S2 run s2b1-2b5c57 (FAKE AGENT, synthetic tokens)

- Workload: tasks at 9d8f9a372cc5; suite: python -m pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 1
- Models: claude-fake (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 147.4 s until every agent stopped; 147.4 s to the last landing (protocol §3); reported throttle waits 3.0 s; load 1.79 at start, 3.3 at end
- CPU-seconds: agents 29.2, landing suites 74.9 (10 runs), agents' own pytest 14.4 (2 runs, 2 full)
- Tokens: input 2.5k, cache write 5.0k, cache read 25.0k, output 1.2k, total 33.8k; cache writes 15.4% of input-side tokens and None of cost
- Cost: computed $0.00 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.25; difference $-0.2500 (-100.0%); no price for ['claude-fake']
- Tools: {'Read': 52, 'Bash': 27, 'Edit': 25}; exploration before the first edit: 36 tokens
- Tokens per hidden-test-passing task: 4.2k; wasted (never landed): 0; rework (fix rounds): 22.9k over 17 rounds
- Conflicts: 16; red suites at landing: 1; rejections: {'conflict': 16, 'red_suite': 1}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 0, 'passed': 0, 'failed': 0}
- Test slot: 22 full-suite runs, 0 overlaps; files seen by more than one task: 2 via Read, about 2 via Bash
- Egress: allowed {}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 17; naming a test 1, naming files only 16, naming nothing 0; verification attempts per landing 1.25, full-suite runs per attempt 1.0, per landing 1.25 (10 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 16, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| tty-interactive | agent-1 | landed | pass | 0 | - | 1.4k | 6 | $0.01 | 3 | 4.22 | 0.38 | Read:3 Edit:1 Bash:1 | - |
| softwrap-style | agent-2 | landed | pass | 3 | conflict,conflict,conflict | 5.4k | 4 | $0.04 | 12 | 16.77 | 0.99 | Read:8 Edit:4 Bash:4 | - |
| print-empty-end | agent-3 | landed | pass | 2 | conflict,conflict | 4.0k | 6 | $0.03 | 9 | 12.56 | 0.72 | Read:7 Edit:3 Bash:3 | - |
| live-empty | agent-4 | landed | pass | 1 | conflict | 2.7k | 4 | $0.02 | 6 | 8.26 | 0.52 | Read:4 Edit:2 Bash:2 | - |
| progress-disabled | agent-1 | landed | pass | 4 | conflict,conflict,conflict,conflict | 6.8k | 4 | $0.05 | 15 | 20.79 | 1.16 | Read:10 Edit:5 Bash:5 | - |
| proxy-isatty | agent-4 | landed | pass | 1 | conflict | 2.7k | 4 | $0.02 | 6 | 24.95 | 7.99 | Read:4 Bash:3 Edit:2 | - |
| prompt-case | agent-3 | landed | pass | 2 | conflict,conflict | 4.0k | 4 | $0.03 | 9 | 30.52 | 8.35 | Read:6 Bash:4 Edit:3 | - |
| panel-title-bg | agent-2 | landed | pass | 4 | red_suite,conflict,conflict,conflict | 6.8k | 4 | $0.05 | 15 | 20.76 | 1.17 | Read:10 Edit:5 Bash:5 | - |
