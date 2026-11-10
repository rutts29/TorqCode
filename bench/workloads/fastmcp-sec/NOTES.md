# fastmcp-sec: workload base (pin, venv, verifier gate)

Built by a builder agent on 2026-11-10. The tasks are described in `AUTHORING.md`. This file covers only the base: the pin, the environment, the test selection and the gate.

**Answer:** fastmcp's suite at the pin runs reliably in the verifier container with networking off. 7,985 test results (7,979 passed; 3 skipped and 3 xfailed, which JUnit records as 6 skipped), the same in all 10 gate runs. Nothing was quarantined. The median `-n 2` wall was 158 s.

## Pin

- `455c911ba93a0046acd37d916960d40ec53733ed`, committed 2026-10-04 12:07:14Z (#5410, "docs: credit issue authors in maintainer implementations"), `git describe` v4.0.10-31.
- It is the last commit on `main` before the first fix of the October 2026 security-advisory cluster (c9a9b900, 2026-10-04 13:06Z). Every advisory used by a task is unfixed here; each fix is checked in `AUTHORING.md`.
- CI evidence: [run 37201021928](https://github.com/PrefectHQ/fastmcp/actions/runs/37201021928), workflow "Tests", triggered by the push.
  - Read from the run's jobs list on 2026-11-10: "Tests: Python 3.10/3.11/3.12/3.13/3.14 on ubuntu-latest", "Tests: Python 3.10/3.14 on windows-latest", "Tests with lowest-direct dependencies", "Integration tests", "MCP conformance tests", "Package install smoke" and "Classify test changes" all ran and passed. None was skipped.
  - The static-analysis workflow ([run 37201021916](https://github.com/PrefectHQ/fastmcp/actions/runs/37201021916)) also passed.
- Clone: the shared `<data>/clones/fastmcp` (full history; it already held the pin). It was not modified.

## Environment (`repo.json`)

- **Same shape as `fastmcp` and `fastmcp-v2`, with its own data.** The slug is new; the sync (`uv sync --frozen`), verifier command, `parallel_args`, `serial_args`, `env`, `universal_imports` and `--timeout=30` departure are copied from `fastmcp-v2` and re-checked at this pin.
- **Re-checked at this pin:**
  - `pyproject.toml` at the pin has the same pytest configuration as the later pin: the same four markers (`integration`, `client_process`, `subprocess_heavy`, `conformance`), `timeout = 5`, `pythonpath = ["fastmcp_slim", "fastmcp_remote", "fastmcp_tasks"]` and `--inline-snapshot=disable`.
  - `tests/conformance`, `tests/integration_tests` and `tests/downstream` exist, so the three `--ignore`s still apply.
  - The lock differs from `fastmcp-v2`'s pin (`uv.lock`: 529 lines added, 501 removed over 346 commits), so this set has its own venv.
- **Data directory:** `<data>/fastmcp-sec/` holds its own `venv` (379 MB, Python 3.13 in the container, bytecode compiled), `uv-cache` (298 MB), `base` (the pin), `gate/` (10 runs), `authoring/<id>/` (reference solutions), and `validate/` (validation's work).
  - `<data>/fastmcp`, `<data>/fastmcp-v2` and their venvs were not touched. `gate.py sync` was run for `fastmcp-sec` only.
  - Two scratch trees are also there and can be deleted: `work-pin` (a pin copy for hidden-test runs) and `work-all` (the all-solutions tree).
- **MCP SDK at the pin:** `mcp==2.0.0`. This matters for task selection: one advisory's fix needs `mcp>=2.2.0` (see `AUTHORING.md`).
- **`hubs`:** `server/server.py` (3 tasks) and `server/http.py` (2 tasks), as built.
- **`package_roots`:** `fastmcp_slim`, `fastmcp_remote` and `fastmcp_tasks`. One task changes `fastmcp_remote/fastmcp_remote/cli.py`, so neighbour discovery needs all three roots.
- **`quarantine_extra` is empty.** The `fastmcp` set quarantines three tests that measured the machine at load 5–9:
  - `test_openapi_performance.py::test_medium_schema_performance`
  - `test_mcp_config.py::test_multi_client_lifespan`
  - `test_mcp_config.py::test_multi_client_force_close`

  All three exist at this pin with the same load sensitivity: `test_openapi_performance.py` is identical between the two pins, and both `test_mcp_config.py` tests carry the same `pytest.mark.timeout(15)`.

  Here all three passed 10/10, and again in every full suite of the validation, at load 1.4–3.3. The gate's rule quarantines only what failed, so they are not quarantined. The coordinator may copy the `fastmcp` entries, whose reasons came from load 5–9, if this set will run on a loaded box.

## Gate (`gate.json`, `quarantine.txt`)

One suite at a time, with `--network none` and OOM score 500. The box was shared with another builder's runs: available memory was 4.2–5.6 GB before each run, and the load at start was 1.4–3.3.

| mode | wall (s) | CPU (s) | peak memory (MB) | load at start |
|---|---|---|---|---|
| `-n 2 --dist worksteal` ×5 | 157.3–159.4, **median 158.3** | 314–317 | 1,117–1,143 | 1.4–2.4 |
| `-n 0` ×5 | 274.9–283.8, median 279.0 | 263–268 | 647–696 | 2.3–3.3 |

- **Counts.** Every run had rc=0 and the same counts: 7,979 passed and 6 skipped (3 skips and 3 xfails), out of 7,985 results.
- **Gate.** `gate.py report` prints **GATE PASS**: quarantine 0, median 158.3 s against a limit of about 330 s.
- **Peak memory** is the container cgroup's `memory.peak`, so it includes page cache.

## Regenerate

```
bench/workloads/tools/gate.py sync fastmcp-sec
bench/workloads/tools/gate.py run fastmcp-sec      # or one call per run: --parallel 1 --serial 0, then --parallel 0 --serial 1
bench/workloads/tools/gate.py report fastmcp-sec
```

## Not done here

- **S0 calibration** of this set.
  - `bench/harness/workloads.json` has a `fastmcp-sec` entry: `task_timeout_s` and `max_turns` copy `fastmcp-v2`'s calibrated values as a guess, and `suite_timeout_s` is 3× this gate's median.
  - The entry's note says so. Recompute all three from a calibration run.
- **The memorisation probe** (`probe.py`).
- **The tasks section of `docs/benchmark/tasks.md`.**
