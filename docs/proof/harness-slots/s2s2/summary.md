# S2 run s2s2-267ada (FAKE AGENT, synthetic tokens)

- Workload: tasks at 9d8f9a372cc5; suite: python -m pytest tests; quarantined tests: 0; flaky (passed on a rerun): 0 ; landing suites rerun: 0
- Models: claude-fake (requested claude-sonnet-5-5, effort medium); agents: 4
- Hidden tests: 8/8 tasks pass (100%); landed: 8/8
- Wall-clock: 117.5 s until every agent stopped; 117.5 s to the last landing (protocol §3); reported throttle waits 3.5 s; load 1.28 at start, 1.2 at end
- CPU-seconds: agents 28.8, landing suites 59.3 (8 runs), agents' own pytest 13.6 (2 runs, 2 full)
- Tokens: input 2.6k, cache write 5.2k, cache read 26.0k, output 1.3k, total 35.1k; cache writes 15.4% of input-side tokens and None of cost
- Cost: computed $0.00 (tokens by class x official price, https://platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-06); Claude Code reported $0.26; difference $-0.2600 (-100.0%); no price for ['claude-fake']
- Tools: {'Read': 54, 'Bash': 28, 'Edit': 26}; exploration before the first edit: 36 tokens
- Tokens per hidden-test-passing task: 4.4k; wasted (never landed): 0; rework (fix rounds): 24.3k over 18 rounds
- Conflicts: 18; red suites at landing: 0; rejections: {'conflict': 18}
- Broken-trunk events: 0; regressions on final trunk: 0; agent-written tests: {'count': 0, 'passed': 0, 'failed': 0}
- Test slot: 20 full-suite runs on 2 slots, at most 2 at once; seconds at each level {'0': 30.084, '1': 175.242, '2': 12.016}; files seen by more than one task: 2 via Read, about 2 via Bash
- Egress: allowed {}, blocked 0 
- Agent-friendliness (0.1.0 gate counts): longest blocked lease call 0.0 s (configured wait - s), 0.0 s blocked in lease calls, 0.0 s blocked in landing calls (longest 0.0 s); ticket queue, informational: longest 0.0 s, 0.0 s in all; sessions timed out 0, of them after a lease wait 0 (blocked on a lease call at the kill: 0)
- Rejections: 18; naming a test 0, naming files only 18, naming nothing 0; verification attempts per landing 1.0, full-suite runs per attempt 1.0, per landing 1.0 (8 runs, - of them baselines); protocol turns per task 0.0 (max 0); conflicts 18, broken-trunk events 0, regressions 0

| task | agent | status | hidden | fix rounds | rejections | tokens | explore | cost | turns | agent s | cpu s | tools | probe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| tty-interactive | agent-1 | landed | pass | 2 | conflict,conflict | 4.0k | 6 | $0.03 | 9 | 11.01 | 0.75 | Read:7 Edit:3 Bash:3 | - |
| softwrap-style | agent-2 | landed | pass | 3 | conflict,conflict,conflict | 5.4k | 4 | $0.04 | 12 | 16.74 | 1.03 | Read:8 Edit:4 Bash:4 | - |
| print-empty-end | agent-3 | landed | pass | 0 | - | 1.4k | 6 | $0.01 | 3 | 4.33 | 0.34 | Read:3 Edit:1 Bash:1 | - |
| live-empty | agent-4 | landed | pass | 1 | conflict | 2.7k | 4 | $0.02 | 6 | 8.29 | 0.52 | Read:4 Edit:2 Bash:2 | - |
| progress-disabled | agent-3 | landed | pass | 5 | conflict,conflict,conflict,conflict,conflict | 8.1k | 4 | $0.06 | 18 | 23.53 | 1.32 | Read:12 Edit:6 Bash:6 | - |
| proxy-isatty | agent-4 | landed | pass | 2 | conflict,conflict | 4.0k | 4 | $0.03 | 9 | 20.82 | 7.83 | Read:6 Bash:4 Edit:3 | - |
| prompt-case | agent-1 | landed | pass | 2 | conflict,conflict | 4.0k | 4 | $0.03 | 9 | 20.35 | 7.98 | Read:6 Bash:4 Edit:3 | - |
| panel-title-bg | agent-2 | landed | pass | 3 | conflict,conflict,conflict | 5.4k | 4 | $0.04 | 12 | 16.03 | 0.84 | Read:8 Edit:4 Bash:4 | - |
