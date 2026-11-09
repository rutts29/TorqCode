# Verifier baseline from the landed candidate (proof, 2026-11-09)

`scripts/proof/verifier-baseline.sh`: the real fleetd and the real verifier container on Rich. The run is the zero-token fake agent, S3, 2 agents, 4 tasks (panel-title-bg, progress-disabled, proxy-isatty, live-empty).

The checker image (`fleet-verifier:baseline`) was built with `VERIFIER_SRC` set to HEAD (3121f68) `verifier/` plus only the `next_baseline` hunks of `__main__.py`. The working tree also held another builder's unfinished per-test-timeout edits, and those are not in this image. Rerun with no `VERIFIER_SRC` once both changes are committed.

| job | verified on | baseline | containers | verification (s) | tree A (s) |
|---|---|---|---|---|---|
| J1 | init trunk | computed | 2 | 27.8 | 11.8 |
| J2 | J1's landing | cached (promoted) | 1 | 12.4 | 9.6 |
| J3 | J2's landing | cached (promoted) | 1 | 12.0 | 9.5 |
| J4 ×2 | J3's landing | cached (promoted) | 1 | 12.1, 13.0 | fail: nothing kept |
| J5 | J3's landing | cached (promoted) | 1 | 13.8 | 10.6 |

- Six verifications ran one baseline container between them: the first, after `fleet init`.
- Every promoted entry was checked against a real `baseline` container run on its landed SHA. All 970 outcomes and the collect errors were identical (`baseline-equality.txt`).
- This run only exercises tree A, because the fake candidates change source files only. The tree-C composition (new and changed tests) is covered by `verifier/tests/test_next_baseline.py`, which checks the composed result against a real baseline run of the candidate.
