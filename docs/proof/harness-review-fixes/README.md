# Fixes from the gate review of 2026-11-12

The review is `reviews/2026-11-12/gate-review.md`. This is builder's work and the coordinator has not reviewed it yet. Only unit tests and fake agents were run; no tokens were spent.

| file | what |
|---|---|
| `tests-before.txt`, `tests.txt` | the harness unit tests (`python3 -m unittest discover -s bench/harness -p 'test_*.py'`, run through `tools/capped.sh`) on the clean tree (211, OK) and after the fixes (235, OK) |
| `gate-before.txt` | `docs/proof/harness-shared/gate-old-runs.sh` on the clean tree (1b5e287), over the fourteen runs of `m010b`; identical to `harness-shared/gate-after.txt` |
| `gate-after.txt`, `gate.diff` | the same script after the fixes, and the difference; each changed line is explained below |
| `check-old-runs.sh`, `check-old-runs.txt` | reruns the gate and fails unless every diff line falls in one of the classes below and the "zero conflicts" lines and tallies equal `harness-shared/gate-before.txt` |
| `fake-agent-raw.txt`, `fake-agent-gate.txt` | one fake-agent S3 run on agno: two tasks made to conflict, shared leases, two agents. It runs `report.build_run` (the new `login_stall_s`, the task row's `token_cut`) and the shared-mode gate lines (`analysis/run_gate.py`). Both tasks landed and pass, with one conflict round resolved and no token_cut; `run_gate` exits 1 only on "protocol turns per task <= 4", which fake agents always fail (A13 item 5). The run directory is `/mnt/bench/fleet-bench/hrf2` |
| `amendment.md` | the draft protocol amendment (A16) for the coordinator to put into `docs/benchmark/protocol.md` |

## The gate on the old runs: every changed line

These runs are exclusive mode, use the host login and have no wait inside a run. No cost, time, pass count or interval changes.

- **Header:** `; login source ['host']` is added. None of the runs records `token_source`, which was added on 2026-11-12, so it is read as host, the only source before then.
- **Wall-clock:** `no run held an agent start for the login: the times above are the raw times, no adjustment` is added. No run has `token_waits`, so the adjustment is zero.
- **Conflict-rounds section:** the header now says "NOT like for like", and the two arms' definitions are printed under it. Every per-run figure is the same as before, including fastmcp-sec S3's two sync rounds (545,590 tokens, $0.0850, 2.3 min). Neither round spans a resume, so version 2's change to how time is counted (only time inside sessions) does not move them.
- **Each of the seven S3 runs:** the two judged lines "no landed change carries conflict markers" and "no task ends on an unresolved conflict" go back to `PASS zero conflicts: 0`. All seven runs are exclusive mode. The INFO line for conflict rounds stays.
- **Line counts:** pydantic-ai-long and agno go from 61 lines passing to 55, and fastmcp-sec from 12 to 11. That is the count in `harness-shared/gate-before.txt`, the gate as it was before a8fe713, and its "zero conflicts" lines and tallies match that file exactly (checked with `diff` over the grepped lines).
- **Comparison INFO line:** it now reads "S3 beside S2 (NOT like for like ...)", splits S3's rounds into "from a rejection" and "found at workspace_sync", and prints each arm's definition as notes. The numbers are unchanged.
