# Benchmark

What fleet costs was measured against a rebase-and-retest merge queue on the same verifier, with the bound fixed before the run (cost per landed change within +5%; time is recorded beside it: [`docs/benchmark/protocol.md`](protocol.md), amendments A8 and A9).

The pilot (v0.0.1, 24 novel feature tasks in three AI-ecosystem repositories, decision rules fixed before any run) is published as it landed: fleet's guarantees held in every run, and the cost thesis was not supported ([`docs/benchmark/writeup.md`](writeup.md), [`docs/proof/pilot/`](../proof/pilot/)). The repairs that followed and their development rerun are in [`docs/proof/pilot-002/`](../proof/pilot-002/). The measured run of 2026-11-11/12 put fleet against a plain rebase-and-retest merge queue on 13 tasks from real filed issues in two repositories, four agents, three runs each ([`docs/proof/measured-0.1.0/`](../proof/measured-0.1.0/), protocol amendments A13 to A15 of [`docs/benchmark/protocol.md`](protocol.md)): every guarantee held in every fleet run, with no conflict, broken trunk or regression against the queue's seven conflicts; cost per passing change and hidden-test passes were even (fleet 2% above, 12 of 13 tasks passing on both sides; the 5% bound is not shown at this size). Fleet took about twice as long, its agents waiting on exclusive file leases and on a check that held the test slot longer than the tests ran. That is what 0.1.0 changed before it is measured again: leases are shared by default and conflicts are resolved by their author before landing, a check no longer re-analyses unchanged test files (one check on agno went from 307 s to 198 s, [proof](../proof/verify-overhead/)), and a check stops as soon as its verdict can only be a rejection ([proof](../proof/fast-reject/)). 

**The 0.1.0 measured run (2026-11-13)** put that design against the same plain queue on 21 tasks from real filed issues and published security advisories in three repositories: four agents, one test slot, three runs per arm per set, the arms interleaved ([`docs/proof/measured-0.1.0-c/`](../proof/measured-0.1.0-c/) holds each run's summary). It is in-sample: the landing lane was tuned on these tasks after a pilot (protocol amendment A17).

| Task set | Arm | Time per run (min) | Mean cost per run, list price | Hidden tests passed | Landed |
|---|---|---|---|---|---|
| pydantic-ai (5 long tasks) | plain queue | 23.4, 30.9, 22.1 | $6.36 | 12 of 15 | 15 of 15 |
| | fleet | 25.5, 27.8, 30.2 | $5.57 | 14 of 15 | 15 of 15 |
| agno (8 tasks) | plain queue | 33.1, 28.5, 30.3 | $3.36 | 23 of 24 | 24 of 24 |
| | fleet | 30.2, 28.9, 28.8 | $3.46 | 23 of 24 | 24 of 24 |
| fastmcp security (8 tasks) | plain queue | 31.3, 28.8, 29.4 | $2.02 | 22 of 24 | 24 of 24 |
| | fleet | 40.3, 32.4, 33.0 | $2.31 | 23 of 24 | 24 of 24 |

No run in either arm broke trunk or left a regression, and every conflict was resolved by the agent whose change it was. Fleet's agents no longer idle: over the three sets it took about 7% longer than the queue, cost about 3% less and passed three more hidden tests of 63, none of which is a difference this many runs can establish. On the security set fleet was slower (35.2 against 29.8 minutes) and dearer. The pooled gate of the protocol has not been computed for this run. All measured runs are headless `claude -p` sessions; fleet itself works the same for an interactive session.
