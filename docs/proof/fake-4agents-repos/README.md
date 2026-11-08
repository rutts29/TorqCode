# Zero-token four-agent S2 and S4 on the three repo workloads (2026-11-08)

After the S0 calibrations and the idle gate remeasure, the parallel path of the harness on the real repos at the pilot's agent count, with scripted agents (reference solutions, zero tokens): four agents, all 8 tasks, S2 (GitHub-style) and S4 (S2 plus the advisory lease log), one run each per repo, on the development box. The earlier fake multi-agent proofs were on Rich or two agents on two tasks; this is the first 4×8 on the heavy suites.

| run | landed | hidden pass | wall s | rebase conflicts | suite peak |
|---|---|---|---|---|---|
| S2 langchain_v1 | 8/8 | 8/8 | 425 | 0 | 0.59 GB |
| S4 langchain_v1 | 8/8 | 8/8 | 371 | 0 | 0.59 GB |
| S2 dspy | 8/8 | 8/8 | 1174 | 2 (`dspy/evaluate/evaluate.py`, resolved on rework) | 0.75 GB |
| S4 dspy | 8/8 | 8/8 | 1165 | 2 (same file) | 0.75 GB |
| S2 fastmcp | 8/8 | 8/8 | 1810 | 0 | 1.15 GB |
| S4 fastmcp | 8/8 | 8/8 | 1798 | 0 | 1.17 GB |

Every run `complete: true`, no broken trunk, no flaky rerun, no regression on final trunk. The dspy hub-file conflicts are the overlap graph working as designed; fastmcp's and langchain's overlapping pairs did not land close enough together in this task order to collide. Memory: during these runs the box kept about 5.3 GB available; the earlier real four-agent S3 on Rich ran on this box too (`docs/proof/m5-s3-real/real-S3-4x4`), so the development box can host a workload's pilot under protocol §5.1 if the maintainer decides so.

Files: per run `run.json` and `summary.md`; `table.txt` is `run.py report` over the six; `transcript.txt` the harness lines (landings, conflicts, scoring). Commands: `uv run bench/harness/run.py --workload bench/workloads/<repo> --setup S2|S4 --fake-agent --agents 4 --tasks all --fake-own-suite "" --out ...`, chained by `.work/bench/cal/run-idle.sh` after the gate remeasure.
