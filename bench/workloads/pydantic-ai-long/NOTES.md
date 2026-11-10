# pydantic-ai-long: workload base (pin, venv, verifier gate)

A builder agent built this on 2026-11-10. The tasks and their sources are in `AUTHORING.md`.

## Pin

- **Commit:** `0fc199f7f26bc69120bccbb7f60e1526e1e1aaff`, pushed 2026-10-09 16:02Z (#8805). It is the parent of the earliest feature in the set (#8745).
- **CI evidence:** [run 37956199289](https://github.com/pydantic/pydantic-ai/actions/runs/37956199289), workflow "CI", triggered by the push. I read the jobs list. Every test job ran and passed:
  - `test on 3.11–3.14` in all five install cells;
  - all-extras and lowest-versions shards;
  - durable-exec, examples, coverage.
- **The clone** is `<data>/clones/pydantic-ai`.
  - It was first fetched shallow (`--shallow-since=2026-09-15`).
  - A shallow source makes `build_trunk.sh`'s `git clone --filter=blob:none` fall back from a local clone to a partial clone over upload-pack, which fork-bombed the box on 2026-11-10 (AUTHORING.md, state).
  - The clone must be complete (`git fetch --unshallow`) before `build_trunk.sh` or `validate.py` runs. `git rev-parse --is-shallow-repository` must print `false`.

## Environment (`repo.json` `sync`)

```
uv sync --frozen --no-group lint --all-packages --extra code-mode --extra coder --extra logfire
```

- Pydantic AI is a uv workspace (slim, evals, graph, clai, examples, harness, clai2) with a `uv.lock`, so the sync is frozen.
- `--all-packages` installs every workspace member plus the default `dev` group, which brings pytest-xdist, inline-snapshot, dirty-equals, logfire and the like.
- The three extras are the harness CI cell's (`--extra code-mode --extra coder --extra logfire`).
- `lint` (pyright, mypy, ruff) is left out.
- Durable-exec engines (temporalio, dbos, prefect) are not installed. Their tests are not in the selection, and the durable wrappers' contract tests pass without them.
- Sync took 62 s. The venv is 957 MB and the wheel cache 782 MB.
- The container runs Python 3.13.16. Upstream CI runs 3.11–3.14.

## Test selection (`selection.py`, carried in `PYTEST_ADDOPTS`)

- **Command.** `uv run --no-sync pytest tests` from the repo root.
  - The selection is written as `--ignore` of every top-level entry not kept: 228 entries, each named explicitly, no globs. A hidden test or an agent's new test file under `tests/` is therefore collected.
  - The harness narrows a run by replacing the one positional `tests`.
  - `PYTEST_ADDOPTS` also applies to agents' own pytest runs, as for agno.
- **Kept.** Twenty-four top-level files cover the agent loop, messages, usage, cancellation, streaming, capability hooks, spec, exceptions, the direct API, run results and instrumentation redaction, with `test_agent.py`, `test_capabilities.py` and `test_tools.py`. Also kept:
  - `tests/models/`: the fallback model, `FunctionModel`, `TestModel`, instrumented model, settings and continuation files;
  - `tests/harness/`: `tool_call_judge`, `memory`, `skills`, `guardrails`, and the harness registry tests.
- **Deselected: 19 nodes**, each with its reason in `selection.py`. Each is a surface registry or snapshot that a faithful implementation must change by editing the test file itself, which the verifier treats as a step for a person:
  - 12 `tests/models/test_fallback.py` cases and 5 exact-dict serialization snapshots, all for fallback-attempts;
  - the harness `COMBINE_POLICY` registry, for approval-reviewer and detect-loops;
  - the `Skills.__init__` signature pin, for artifact-scanner.
  - Every deselected node passed in all 10 gate runs at the pin.
  - The prompts tell agents to leave existing test files unchanged.
- **Snapshots.** Upstream already uses lightweight inline-snapshot stubs unless an `--inline-snapshot` flag is passed. Snapshot comparisons are still enforced, because a mismatch warns and `filterwarnings = error` makes it fail. So no snapshot flag is added: `--inline-snapshot=disable` would load the real library instead. Under xdist, inline-snapshot reports that it is disabled and `snapshot(x)` returns `x`, which is still compared.
- **Coverage.** The root pyproject has no coverage gate in `addopts` (CI collects coverage only on 3.14, outside pytest options), so nothing is needed.
- **`--dist worksteal`, not upstream's `loadgroup`.** With `loadgroup`, the `xdist_group('url_formats')` tests in `test_messages.py` get `@url_formats` node ids in parallel runs. The gate then read 16 phantom quarantine entries. The gate's first five `-n 2` runs used `loadgroup` and are kept in `<data>/pydantic-ai-long/gate-loadgroup/`; all passed.

## Gate (`gate.json`)

| mode | runs | wall (s) | CPU (s) | peak (MB) | tests |
|---|---|---|---|---|---|
| `-n 2 --dist worksteal` | 5 | 104–164, **median 154.8** | ~205 | ~1,200–1,350 | 3,765 passed, 54 skipped |
| `-n 0` | 5 | 172–178 | ~150–158 | ~590–650 | 3,765 passed, 54 skipped |

- Quarantine: 0.
- `gate.py report`: GATE PASS against a limit of about 330 s.
- Load at start was 3.3–8.2 (other builders and calibrations were running), so these walls are upper bounds.
- The 19 deselects were added after the gate. They are a subset of tests that passed 10/10.

## Network and services

- Network is off in every run (`gate.py exec_in` uses `--network none`).
- Provider tests replay cassettes and are not in the selection.
- No selected test needs a key, a database or a server. Harness Postgres and Mongo tests live in directories that are not kept.
