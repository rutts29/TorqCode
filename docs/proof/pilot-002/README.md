# Development rerun of 0.0.2 (2026-11-09; protocol A7 item 7; in-sample, never pooled with the pilot)

Tag `v0.0.2` (runs from 282473c, docs-only after the tag), development box, random task order with recorded seeds, active-time budgets, the 0.0.2 verifier image (`fleet-verifier:repo` 3da9cc03). Prediction written before the run: `prediction.md`.

| run | landed | hidden pass | to last landing | list-price cost | conflicts | rejections | gate |
|---|---|---|---|---|---|---|---|
| langchain_v1 S3 | 8/8 | 7/8 | 14.9 min | $2.34 | 0 | 0 | 9 of 11 (cost +12% vs pilot S2, +2.5 min) |
| langchain_v1 S2 | 8/8 | 7/8 | 10.1 min | $2.06 | 1 | 1 | |
| dspy S2 | 8/8 | 6/8 | 19.5 min | $2.12 | 2 | 2 | |
| dspy S3 | 8/8 | 8/8 | 23.9 min | $2.43 | 0 | 0 | 9 of 11 (cost +3% vs pilot S2, +3.2 min) |
| fastmcp-v2 S3 | 8/8 landed at 60.6 min, no rejections, both hub tasks landed | **incomplete**: stopped by the coordinator during scoring for a machine update (the maintainer: fine to lose) | | | 0 | 0 | not computed |
| fastmcp-v2 S2 | not run | | | | | | |

Repair-check result on the two complete repos: every agent-friendliness line passes (no lease call blocked past the 60 s cap, no session timed out waiting, no rejection naming nothing, one suite per verification plus the one first baseline, 3.25–3.62 fleet calls per task, zero conflicts, zero broken trunk, zero regressions). The two failing lines are the comparisons with S2 on cost per landed passing change and wall-clock, by 3–12% and 2.5–3.2 min, against a factor of about two in the pilot. Against the pilot's own S3 runs: wall-clock 25.2 → 14.9 min and 33.7 → 23.9 min; dspy's never-landed task landed and passed. F's prediction (0.94–1.11× S2's wall-clock, 1.00–1.04× cost per task) held on dspy against the pilot's S2 and not on langchain against the rerun's own S2 (1.47×). The S2 reruns themselves moved against the pilot's (dspy 7/8 → 6/8 passing, langchain 12.4 → 10.1 min), which is the run-to-run spread the headline runs are for.

The next measured S3 is the batched lane on the held-out task set (`docs/design/0.1.0-batched-verification.md`, decisions.md rows 2 and 5); the fastmcp pair is not rerun before that.
