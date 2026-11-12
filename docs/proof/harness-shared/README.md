# The harness and the gate under shared leases (2026-11-12)

What changed in `bench/harness` so that the benchmark reads the shared-lease design truthfully, and the evidence. Builder's
work, not yet reviewed by the coordinator.

| file | what |
|---|---|
| `gate-old-runs.sh` | the gate over the fourteen runs of the stopped measured run (`m010b`), as `measured-0.1.0/gate.txt` was produced, plus the fastmcp-sec pair |
| `gate-before.txt` | its output on the tree before this change (863c506); its first 152 lines are byte-identical to `docs/proof/measured-0.1.0/gate.txt` |
| `gate-after.txt`, `gate.diff` | the same on this tree, and the difference (every changed line is explained in the builder's report) |
| `fake-agent-agno.txt` | one fake-agent S3 run on agno, shared leases, two tasks made to conflict on `_run.py`; the per-run gate lines (`analysis/run_gate.py`) and the conflicted session as fleet saw it |
| `pairs.txt` | `bench/harness/conflict_pairs.py` on the three measured sets: no two reference solutions conflict when merged; the closest pairs |
| `tests.txt` | the harness unit tests (`python3 -m unittest discover -s bench/harness -p 'test_*.py'`, through `tools/capped.sh`) |
| `conflict-smoke-fake.txt` | `FAKE=1 scripts/proof/conflict-smoke.sh agno`: the smoke's dry run with fake agents (zero tokens). The real-agent run is the coordinator's |

The real-agent conflict smoke (`scripts/proof/conflict-smoke.sh SET`) has not been run: it spends tokens.
