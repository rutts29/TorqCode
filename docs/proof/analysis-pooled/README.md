# Pooled analysis (`pilot_rules.py`, protocol A8 as changed by A9): proof that old inputs print the same and what the new mode prints

Run from the repo root. Nothing here runs an agent, docker or the repos' tests.

| what | command | output |
|---|---|---|
| the script as on `main` (b633b2c) on eight inputs it accepted before | `docs/proof/analysis-pooled/run-legacy.sh before` | `before-<case>.txt` |
| the same eight with this change | `docs/proof/analysis-pooled/run-legacy.sh after` | `after-<case>.txt` |
| "before" is repeatable (a second run into a scratch dir is byte-identical) | `docs/proof/analysis-pooled/run-legacy.sh determinism` | `determinism.txt` |
| the differences, checked line by line | `python3 docs/proof/analysis-pooled/check-legacy-diff.py` | `diff-<case>.txt` (the output of `diff before after`), `check-legacy-diff.txt` |
| the pooled mode on the three-run synthetic input | `cd bench/harness/analysis/testdata/pooled-synthetic && python3 ../../pilot_rules.py wa=wa:S2=S2-1+S2-2+S2-3,S3=S3-1+S3-2+S3-3 wb=wb:S2=S2-1+S2-2+S2-3,S3=S3-1+S3-2+S3-3` | `synthetic.txt` |
| the pooled mode on real run.json files (the development rerun's S2 and S3, one run per arm, `--pooled`) | `python3 bench/harness/analysis/pilot_rules.py --pooled --wait-s=60 langchain_v1=docs/proof/pilot-002/langchain_v1:S2=S2,S3=S3 dspy=docs/proof/pilot-002/dspy:S2=S2,S3=S3` | `smoke-pilot-002-one-run-each.txt` |
| the harness tests (163; 129 before this change, 34 in `bench/harness/test_pilot_rules.py`) | `python3 -m unittest discover -s bench/harness -p 'test_*.py'` | `tests.txt` |

The eight legacy cases are in `run-legacy.sh`: the pilot (`before-pilot.txt`/`after-pilot.txt`, workload order as in the published `rules.txt`: langchain_v1, dspy with `S2-rerun`/`S3-rerun`, fastmcp-v2), its 16-task form, `--drop=dspy/stream-cancel`, `--score-as-pass=dspy/stream-cancel`, `--wait-s=60`, and the development rerun (`before-pilot-002.txt`/`after-pilot-002.txt`: `--s3=<workload>=docs/proof/pilot-002/<workload>/S3` for langchain_v1 and dspy; fastmcp's rerun is incomplete and is not given), with `--wait-s=60`, and with a bare `--s3=<dir>`.

The READMEs do not record the exact invocations that produced the published `docs/proof/pilot/rules*.txt`, and those files come from older versions of the script (their text differs from the current one), so they cannot be reproduced byte for byte; the cases above are the current script's accepted inputs, and "before" is the script as it was at b633b2c.

**The diff is not empty, by design (A9):** the 0.1.0 gate section used to print `PASS|FAIL S3 no worse than S2 on wall-clock to the last landing`; it now prints `INFO ... (recorded, not judged: A9)` with the same numbers and does not count it, so the final tally line's pass and fail counts drop by those lines. `check-legacy-diff.py` asserts that these are the only differences in all eight pairs (`check-legacy-diff.txt`: every pilot case turns three FAIL lines into INFO, the development-rerun cases one or two) and that the tally changes by exactly those counts; it exits non-zero otherwise (checked: a tampered copy fails).
