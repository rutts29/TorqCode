Calibration, not a measurement: tasks-heavy, S0, 1 agent, claude-sonnet-5-5, load 8.87 at start, 10.09 at end. Wall-clock is an upper bound on a shared box.

| task | hidden | status | turns | agent s | input | cache write | cache read | output | cost $ | reported $ | explore before first edit | first edit | tools |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| print-json | pass | landed | 5 | 70 | 10 | 14.9k | 69.9k | 5.7k | 0.124 | 0.124 | 26.8k | Bash rich/json.py | Bash:4 |
| console-pager | pass | landed | 13 | 286 | 26 | 17.4k | 233.4k | 5.4k | 0.147 | 0.147 | 40.9k | Bash rich/pager.py | Bash:12 |
| console-status | pass | landed | 5 | 42 | 10 | 11.3k | 62.7k | 3.6k | 0.087 | 0.087 | 24.5k | Bash rich/status.py | Bash:4 |
| progress-file-io | pass | landed | 7 | 85 | 14 | 20.6k | 115.0k | 10.5k | 0.199 | 0.199 | 40.2k | Bash rich/progress.py | Bash:6 |
| progress-columns | pass | landed | 11 | 98 | 22 | 20.4k | 209.0k | 9.2k | 0.194 | 0.194 | 26.2k | Bash rich/filesize.py | Bash:10 |
| table-vertical | pass | landed | 11 | 86 | 22 | 18.4k | 201.1k | 6.2k | 0.155 | 0.155 | 58.1k | Bash rich/table.py | Bash:10 |
| prompt-module | pass | landed | 4 | 58 | 8 | 14.6k | 54.1k | 6.6k | 0.130 | 0.130 | 12.8k | Bash rich/prompt.py | Bash:3 |
| logging-handler | pass | landed | 5 | 74 | 10 | 16.3k | 73.2k | 6.7k | 0.140 | 0.140 | 28.6k | Bash rich/logging.py | Bash:4 |

Total: computed $1.176, Claude Code reported $1.175, difference $+0.0001 (0.012%). Cache writes: 11.6% of input-side tokens, 45.5% of cost. Hidden tests: 8/8.
Longest agent time on one task: 286 s; most turns in one invocation: 13.
Defaults by the rule: task_timeout_s = 900, max_turns = 60.

## What this run sets

`tasks-heavy` keeps `task_timeout_s` 900 and `max_turns` 60 in `bench/harness/workloads.json`. By the rule (2x the longest time, 1.5x the most turns) the floors decide: this run never came near them.

Starting values for the new workloads are guesses until each has its own S0 calibration run: 1900 s for fastmcp, 1400 s for dspy, 1100 s for langchain_v1, and 60 turns for each. The basis is the 900 s floor plus 3x the gate's re-measured median `-n 2` wall (324.5, 154.5 and 56.1 s), rounded to 100 s, because an agent's own full-suite run may wait for the test slot. Task size does not raise them: the new reference solutions are smaller than tasks-heavy's (medians 80, 118 and 126 lines against 184), but the code is less familiar to the model.

## How to read it

- **The pass rate says nothing about difficulty.** All 8 of these features were flagged `memorised` by the control probe (`docs/proof/memorisation-control/`), which is why this workload is never measured.
- **Tool mix:** all 53 calls went through Bash, with no Read, Edit or Write, which matches `docs/proof/tool-use-diagnosis.md`. Every first edit was therefore detected from the command text.
- **Exploration:** 258k of the 1.21M tokens came before a task's first edit. This counts each message's whole context, so it is cost, not the size of what was read.
- **Shared box:** load 8.9 to 10.1 from other builders, so wall-clock is an upper bound.
