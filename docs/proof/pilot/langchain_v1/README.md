# Pilot, langchain_v1 (measured, 2026-11-08, tag `pilot-freeze-v0`)

Protocol §5.3–5.4. One run per setup on the development box (4 cores, 7.7 GB), setup order drawn with seed 39477: S3, S4, S0, S2. Four agents in S2/S4/S3, one in S0; Sonnet 5.5, effort medium, Claude Code 2.1.319; fresh trunk at the pin per run. Per setup: `run.json` (schema 2), `summary.md`, `logs/` (every agent session as stream-json), `landed-diffs/`, and for S3 `fleet-jobs.json`, `fleet-events.json`, `fleetd.log`. `report.txt` is `run.py report` over the four.

| setup | landed | hidden pass | wall to last landing | list-price cost | conflicts | rejections |
|---|---|---|---|---|---|---|
| S0 one agent | 8/8 | 8/8 | 26.7 min | $2.07 | 0 | 0 |
| S2 GitHub-style, 4 agents | 8/8 | 7/8 | 12.4 min | $2.08 | 1 | 1 |
| S4 S2 + advisory leases | 8/8 | 8/8 | 12.9 min | $2.13 | 2 | 2 |
| S3 fleet, 4 agents | 8/8 | 6/8 | 25.2 min | $2.29 | 0 | 1 (verifier) |

Per task, hidden pass and cost (`report.txt` has tokens by class):

| task | S0 | S2 | S4 | S3 |
|---|---|---|---|---|
| fork-agent | pass $0.25 | FAIL $0.22 | pass $0.20 | FAIL $0.25 |
| final-response-stream | pass $0.36 | pass $0.41 | pass $0.38 | pass $0.46 |
| middleware-errors | pass $0.31 | pass $0.25 | pass $0.40 | FAIL $0.34 |
| early-return | pass $0.23 | pass $0.23 | pass $0.22 | pass $0.23 |
| hitl-decision-ids | pass $0.19 | pass $0.22 | pass $0.21 | pass $0.24 |
| hitl-decision-record | pass $0.27 | pass $0.27 | pass $0.27 | pass $0.26 |
| limit-exit-marker | pass $0.16 | pass $0.15 | pass $0.16 | pass $0.17 |
| pii-pseudonymize | pass $0.29 | pass $0.34 | pass $0.29 | pass $0.33 |

**On this repo and this one run, fleet (S3) did worse than the GitHub-style baseline on all three rules: more cost, fewer hidden passes, twice the wall-clock.** Per-repo intervals are too small to decide anything (protocol §4); the pooled result waits for dspy. The transcript reading of where S3's time and tokens went:

1. **Lease waits: 1,377 s of agent time in total** (`extras.fleet.lease_waits`). `lease_acquire` blocks for the daemon's default wait (10 min) when a path is held. agent-1's `fork-agent` asked for `factory.py` while agent-2 held it, frozen through its landing; the call blocked the full 600 s and returned denied, then was granted on the retry. Two more agents waited 343 s and 237 s on the same hub file. Four of the eight tasks touch `langchain/agents/factory.py`. In S2 and S4 the same contention cost two rebase conflicts, each resolved in one rework round of 2–3 minutes. Here, waiting cost more than reworking.
2. **The verifier ran the suite twice per landing.** `internal/verify` keeps trunk's baseline per trunk SHA, and every landing moves trunk, so each of the 8 verifications ran baseline and candidate: 110–187 s against the 50–57 s suite in S2/S4 (`fleet-jobs.json` times). Serial lane plus a double suite put 68–266 s of queue wait on three jobs. Product fix, post-pilot: a landed candidate's results are the new trunk's baseline; store them instead of rerunning.
3. **S3's agent turns were 151 against 94–103.** Part is the fleet protocol itself (board, digest, lease, submit, wait, sync); part is the blocked call: Claude Code issued it in parallel with a Bash call, and both results arrived ten minutes later.
4. **Hidden failures.** `fork-agent` failed the same single test in S2 and S3 (`test_parent_state_carries_custom_fields_but_not_private_counters`) and passed in S0 and S4: a spec detail the model sometimes misses, not a workflow effect. `middleware-errors` in S3 failed 5 of 7 hidden tests: the agent built a different design from the spec (wrong spec reading); its own 69 tests passed.
5. **Guarantees held:** 24 of 24 changed files inside leases, 0 out-of-lease rejections, 0 broken-trunk events, 0 regressions on final trunk, in every setup.
