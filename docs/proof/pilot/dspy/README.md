# Pilot, dspy (measured, 2026-11-08, tag `pilot-freeze-v0`)

Protocol §5.3–5.4. One run per setup on the development box, setup order drawn with seed 50352: S0, S4, S3, S2. Four agents in S2/S4/S3, one in S0; Sonnet 5.5, effort medium, Claude Code 2.1.319; fresh trunk at the pin per run. S3 and S2 were each run twice: the first runs (`S3-aborted/`, `S2-aborted/`) were stopped by the harness's token-lifetime check (instrument failure, protocol §3; the check was per agent start and is now per run, `bench/harness/driver.py`), and the reruns (`S3-rerun/`, `S2-rerun/`) are the measured ones. All six runs are published. `report.txt` is `run.py report` over the four measured runs.

| setup | landed | hidden pass | to last landing | until every agent stopped | list-price cost | conflicts | rejections |
|---|---|---|---|---|---|---|---|
| S0 one agent | 8/8 | 8/8 | 39.6 min | 39.6 min | $1.82 | 0 | 0 |
| S2 GitHub-style, 4 agents (rerun) | 8/8 | 7/8 | 20.7 min | 20.7 min | $2.06 | 3 | 3 |
| S4 S2 + advisory leases | 8/8 | 7/8 | 23.8 min | 23.8 min | $2.18 | 3 | 3 |
| S3 fleet, 4 agents (rerun) | 7/8 | 7/8 | 33.7 min | 158.9 min | $2.47 | 0 | 8 (verifier timeouts) |

| task | S0 | S2 | S4 | S3 |
|---|---|---|---|---|
| evaluate-latency | pass $0.13 | pass $0.17 | pass $0.18 | pass $0.20 |
| evaluate-partial | pass $0.22 | pass $0.41 | pass $0.42 | pass $0.37 |
| parallel-rate-limit | pass $0.15 | pass $0.22 | pass $0.14 | pass $0.19 |
| stream-adapter-protocol | pass $0.25 | pass $0.27 | pass $0.33 | pass $0.29 |
| stream-cancel | pass $0.53 | FAIL $0.44 | FAIL $0.54 | never landed $0.86 |
| tool-approval | pass $0.17 | pass $0.17 | pass $0.21 | pass $0.18 |
| fs-tools | pass $0.20 | pass $0.23 | pass $0.20 | pass $0.18 |
| settings-json | pass $0.18 | pass $0.14 | pass $0.15 | pass $0.21 |

Transcript reading (protocol §5.5):

1. **Lease waits, 1,139 s** (`extras.fleet.lease_waits`): agent-2 blocked the full 600 s default on `dspy/evaluate/evaluate.py` while another agent held it, then 255 s more; agent-1 waited 284 s. The same hub produced three rebase conflicts in S2 and three in S4, each reworked in a few minutes. As on langchain, waiting cost more than reworking on this suite.
2. **The verifier ran baseline and candidate per landing**: 273–293 s per verification against a 138 s `-n 2` suite. Lane queue waits of 177–479 s on six of the eight tasks.
3. **`stream-cancel` hung the verifier, and the hang is the verifier's, not the agent's.** Checked afterwards: candidate `6c3e0fa3` passes the full dspy suite (`-n 2`) in 143 s outside the verifier and its own `tests/streaming/test_cancel.py` in 3 s; run against trunk source, as the verifier's fail-to-pass step does, that file blocks past 120 s (a test waits for a cancel trunk cannot deliver; dspy has no per-test timeout plugin, so only the 900 s check limit stops it). Eight checks hit that limit; eight verifications timed out across five fix rounds (one code change by the agent, otherwise the same commit resubmitted). The rejection the agent saw was `timeout: check exceeded timeout_seconds` with no failing test named, so it had nothing to act on. 9,196 s of agent time and $0.86 for a task that never landed; the run's wall-clock until every agent stopped is 159 min against 34 min to the last landing. In S2 and S4 the same task landed on the agents' own suite runs and then failed the hidden test; in S0 it passed.
4. **S3's agent turns were 170 against 77–108**, 70 of them on `stream-cancel`.
5. **Guarantees held:** 28 of 28 changed files inside leases, 0 out-of-lease rejections, 0 broken-trunk events, 0 regressions on final trunk; one early warning fired (`edit_warned` on a call) and was acted on.
