# The cost of one check, and of one retry: proof summary (2026-11-13)

Script: `scripts/proof/check-cost.sh` (parts build, pass before|after N, pass compare, j4, equiv, toy); transcripts beside
this file. Before = the checker at fd6b349 (git archive), after = this tree. Real jobs from the pilot run
`p010c/pydantic-ai-long/S3` (read-only), fleetd's docker line and the run's limits (2 CPUs, 3 GB, 1 GB /work).

## J5 (lands), five alternating pairs on the dev box (load 1.2 to 3.8 from other work)

| step | pilot's own check | before (mean of 5) | after (mean of 5) | change |
|---|---:|---:|---:|---:|
| static pass | 8.02 | 10.21 | 10.12 | -0.09 |
| run plan | 12.58 | 13.15 | 0.47 | -12.68 |
| runner setup (two runs) | 28.03 | 28.00 | 4.47 | -23.53 |
| trees | 3.13 | 13.68 | 14.91 | +1.23 (noise: 5.7 to 20.3 s in both arms) |
| tree A (pytest) | 118.91 | 126.02 | 125.68 | -0.34 |
| run B (pytest) | 17.70 | 20.27 | 20.71 | +0.44 |
| compare | 0.04 | 0.04 | 0.03 | -0.01 |
| total | 188.52 | 211.48 | 176.60 | -34.88 |
| outside the pytest runs | 51.91 | 65.18 | 30.21 | -34.98 |

Same verdict, reasons, flags, plan, runs, every evidence list and the same next baseline (sha256 of its outcomes) in all ten.
Per-run values are in `transcript-pass-compare.txt`. Limiter: the pytest runs (tree A and run B, 146 s of 177 s).

## J4 (rejected twice in the pilot for the same failure_not_on_trunk)

Pilot: 189.48 s + 191.15 s (the lane's retry), rejected. After: one check, 149.10 s. Tree A stopped 97.6 s in on the
generated case (item 5), the case ran again on its own (20.2 s) and failed again, and the rejection is final
(`rerun.final`, fleetd does not retry it). The same reason naming the same test. 380.6 s of lane time becomes 149.1 s.

## The static pass and plan on 28 real job pairs (four runs, host)

The same analysis, the same plan, the same import set on every pair; the plan's time from 2 to 11 s down to under 0.1 s.

## A real fleetd on a toy repo

- bob (a real failure): rejected after one verification, `retry: rerun_in_check`; the test failed again on its own.
- carol (a new test leaves state that breaks a trunk test beside it, which passes on its own): the whole suite ran again
  in the same check, the test failed there again, rejected after one verification, not called flaky.
- alice (a stand-in flake: wrong in the check's first run only): landed after one verification; the test is named flaky
  in the job, the event log's one `job_verify_result` and `fleet land status`.

## Not met, or noisy

- `trees_seconds` swings 5.7 to 20.3 s in both arms on this box (the pilot measured 3.1 s): the removal and sweep of
  each tree under the other builder's load. Not changed here.
- J4's plan took 3.42 s in its container (its static pass 14 s in the same check: the box was loaded); on the host the
  same pair's plan is 0.07 s.
