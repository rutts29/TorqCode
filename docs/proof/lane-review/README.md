# Proof: the landing-lane review's findings are fixed (adversarial-0.1.0, L1 to L8)

`scripts/proof/lane-review.sh` runs the real `fleetd` and `fleet` built from the tree, on a fresh copy of Rich. It makes 37 assertions; `transcript.txt` is the run. No container starts and no test suite runs:

- **fleet A** uses `verifier_command`, a stub that answers from the candidate commit's message. It covers L7, L8, L3 and L4.
- **fleet B** uses the real `verify.Runner`: the export, the dependency key, the `/deps` build, the baselines and the dependency-change rule. Two things stand in for the container:
  - a fake `docker` on fleetd's PATH, which prints this attempt's passing result with its nonce;
  - a `build-deps.sh` that runs the real dependency build's first step (`reqs._roots`) on the tree's `pyproject.toml`.

  It covers L1 and L6.

| finding | what the run shows |
|---|---|
| L7 | `land_submit` refuses a candidate that turns `CHANGELOG.md` into a directory: `out_of_lease`, naming both files under it. A real `CHANGELOG.md` edit still lands. The queue's two fences are tested in `internal/lander/lane_review_test.go`. |
| L8 | One landing of 1,500 generated files, each with 40 functions. The digest entry lists 50 files and 25 symbols per file, and counts the rest (`files_omitted` 1450, `symbols_omitted` 15). It is 34 KB of JSON; the review measured 3.1 MB. |
| L3 | A verification behind the head that cannot run is not a rejection. The job is held, recorded as `job_step_failing`, and not rerun while it is behind. When the job ahead is rejected, it is invalidated, verified on trunk, and lands. |
| L4 | Width is lowered from 2 to 1 by `fleet reload` while the head needs its retry. The retry starts within 0.1 s; the review saw it never start until the job behind gave up. The job behind lands as attempt 2. |
| L1 | A `poetry.lock` committed as a symlink to `/dev/zero` gets a verdict: `needs_human` (`dependency_build_changed`, naming `poetry.lock`). fleetd's peak RSS stays at about 18 MB. |
| L6 | A `pyproject.toml` that is valid TOML but breaks the dependency build is parked as `needs_human` with `dependency_build_changed`, and nothing lands. After a human approves it, the next head fails to build trunk's dependencies. That head is not rejected: the failure is on record once, the lander retries every 5 s, and after a human repairs trunk (`fleet queue resume --accept-trunk`) it lands. |

L2 and L5 are covered by Go tests only, in `internal/verify/lane_review_test.go`:

- **L2.** The tests run `verifier/repo/build-deps.sh` and `build_deps.py` for real, on the host, which is that build's real path.
- **L5.** The real path needs the checker's next baseline from a container. The test uses the document the review's `checker_side.py` prints.

The review's own evidence tests (`reviews/adversarial-0.1.0/lane/run.sh`) now fail, 9 of 9, each with its "fixed" message. That is expected: they pass only while the defect is present.
