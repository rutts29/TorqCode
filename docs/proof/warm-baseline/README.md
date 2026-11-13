# Warm baseline: trunk's baseline is ready before the first change arrives

`scripts/proof/warm-baseline.sh`, real fleetd and fleet built from the tree, the real verifier container
(`fleet-verifier:warm`, built from `verifier/`), the Rich smoke trunk (TRUNK_SHA) and one real task
(print-empty-end), one test slot. Transcripts: one file per part (`on-after.txt` ... `kill.txt`), the four
further repetitions (`reps-*.txt`), `summary.txt`; per run the slot records, the containers Docker started
and the first check's timings under `runs/`.

## What it shows (5 runs per side, alternating on and off; seconds, median [range])

| first submission arrives | warm | first check's baseline | first check holds the slot | init -> first landing |
|---|---|---|---|---|
| after the background baseline finished | on | cached x5 | 11.7 [11.3-11.9] | 26.0 [25.2-26.8] |
| | off | computed x5 | 22.4 [21.7-22.4] | 36.4 [36.0-36.9] |
| while it runs | on | cached x5 | 11.7 [11.6-11.7] | 25.0 [24.9-25.5] |
| | off | computed x5 | 22.1 [21.8-22.8] | 29.0 [28.5-29.3] |
| before it started (an agent's suite holds the slot at start) | on | cached x5 | 11.7 [11.5-12.0] | 32.8 [32.2-33.1] |
| | off | computed x5 | 21.9 [21.7-22.4] | 32.7 [32.6-33.6] |

Medians, off minus on: after +10.4 s, during +4.0 s, before -0.1 s (no measurable difference). The limiter is
Rich's suite in the container (about 10 s per run); on pydantic-ai-long the same run is about 200 s.

In every run, for every case: trunk's suite ran exactly once for the init commit (counted from Docker's own
event log of the fleet's containers, and equal to fleetd's slots.jsonl), never for the landed commit (its
baseline is the landing's own result), and with warm on, when the lane had time (after, during), the first
check ran one container and its checker output has no `baseline_seconds`. In the before case the background
run and the check race for the slot when the agent lets go; in this set the background run won all five (an
earlier set on the tree before the last one-line change saw the check win three of five: the check then
computes it and the background run, finding it stored, runs nothing). Either way the suite ran once.

Also: `agent` (an agent's full-suite run that wants the slot 0.5 s into the 10.4 s background baseline waits
9.9 s, what was left of it), `reload` (off at start: nothing runs; `fleet reload` reports
`warm_baseline: false -> true` and the run starts at once), `kill` (kill -9 mid-run: the orphan container
outlives fleetd, the restart removes it, computes the baseline again, once, to the end; the first check
finds it stored).
