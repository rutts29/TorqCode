# Pilot, fastmcp (v2 set; measured, 2026-11-09, tag `pilot-freeze-v1`)

Protocol §5.3–5.4 and A5–A6. One run per setup on the development box, setup order drawn with seed 56896: S2, S0, S4, S3. The chain was refused by the harness's run-start token check between S2 and S0 (`S0-refused-token/harness.log`, A6) and restarted for S0, S4, S3 in the drawn order. Four agents in S2/S4/S3, one in S0; fresh trunk at the pin per run. `report.txt` is `run.py report` over the four measured runs.

| setup | landed | hidden pass | to last landing | list-price cost | conflicts | rejections |
|---|---|---|---|---|---|---|
| S0 one agent | 8/8 | 8/8 | 56.1 min | $2.63 | 0 | 0 |
| S2 GitHub-style, 4 agents | 8/8 | 8/8 | 37.8 min | $2.82 | 1 | 1 |
| S4 S2 + advisory leases | 8/8 | 8/8 | 40.5 min | $2.88 | 1 | 1 |
| S3 fleet, 4 agents | 6/8 | 6/8 | 80.9 min | $2.68 | 0 | 2 (verifier, static) |

| task | S0 | S2 | S4 | S3 |
|---|---|---|---|---|
| provider-cache (hub) | pass $0.48 | pass $0.56 | pass $0.57 | never landed $0.44 |
| mount-no-middleware (hub) | pass $0.39 | pass $0.41 | pass $0.53 | never landed $0.25 |
| openapi-client-factory (hub) | pass $0.24 | pass $0.24 | pass $0.23 | pass $0.31 |
| sync-tool-cancel | pass $0.33 | pass $0.36 | pass $0.40 | pass $0.46 |
| template-transform | pass $0.50 | pass $0.48 | pass $0.53 | pass $0.46 |
| tool-tree | pass $0.20 | pass $0.22 | pass $0.20 | pass $0.24 |
| openapi-refresh | pass $0.27 | pass $0.28 | pass $0.25 | pass $0.28 |
| task-by-id | pass $0.22 | pass $0.26 | pass $0.18 | pass $0.26 |

Transcript reading (protocol §5.5), from `S3/fleet-events.json` and the session logs:

1. **The two hub tasks that never landed spent their sessions waiting for the lease on `server.py`.** Three of the eight tasks edit it. agent-3 (`openapi-client-factory`) held it first and landed at 07:13. agent-2 (`mount-no-middleware`) asked for it at 06:42 and was denied after the 10-minute default wait, again at 07:07, 07:22 and 07:37, and its session hit the doubled 58-minute timeout at 07:39 with the lease never granted: 3,436 s of waiting, no landing, $0.25. agent-1 (`provider-cache`) was denied twice (06:53, 07:03), granted at 07:03:57, submitted at 07:17; the verifier rejected it at 07:45 for a new test that already passes on trunk and a vacuous test (static codes, no retry), by which time its session had also timed out; 1,685 s of waiting. Total lease waiting in the run: 5,121 s. In S2 and S4 the same three tasks all landed, with one rebase conflict per run reworked in minutes.
2. **The verifier took 28 minutes for one check** (07:17 to 07:45): baseline and candidate on a 256 s suite, with two agents' sessions still running on the same four cores.
3. **Early warning worked:** `edit_warned` fired three times, when agents edited a hub file they did not hold, and cleared twice.
4. **Guarantees held:** every landed change inside a lease, 0 out-of-lease rejections at the fence, 0 broken-trunk events, 0 regressions on final trunk, 0 conflicts.
5. **Hidden tests:** every task that landed, in every setup, passed its hidden tests. fastmcp-v2 separates the setups on cost and wall-clock, not correctness, as amendment A5 expected.
