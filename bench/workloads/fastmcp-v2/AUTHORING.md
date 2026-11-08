# fastmcp-v2: authoring notes

A second, harder task set for fastmcp, at the same pin as `bench/workloads/fastmcp` (`6884153bfe5b`), built by a builder agent on 2026-11-08 while the measured pilot was running on the box. This file records what was built, the evidence behind each task, and what is still to run before the set can be used.

## Why a second set

The first set (`bench/workloads/fastmcp/`) was too easy. In S0, one Sonnet 5.5 agent solved all 8 tasks, with a median of about 3 minutes per task. Its reference solutions were 64–97 lines over 1–6 files, and the memorisation probe called 6 of the 8 "guessable". This set aims for reference solutions of 150–400 lines, features whose design does not follow from the name, and none of the v1 features or their neighbours. It also avoids context classes, unmounting, output-schema and capability switches, server stop, cache TTLs in the response-caching middleware, scope-failure hooks and parameter-schema alternatives.

## Workload setup

- `repo.json` is v1's, with only `slug` changed to `fastmcp-v2`. The verifier command, `quarantine_extra`, `verifier_departures`, pin, CI evidence and hubs are identical.
- `gate.json` and `quarantine.txt` are copies of v1's. The pin, lock, verifier command and quarantine are the same, so v1's gate result applies. The gate was not rerun (machine rule).
- The data directory is `<data>/fastmcp-v2/`. `venv` and `uv-cache` there are **symlinks to `<data>/fastmcp/`**: `gate.exec_in` mounts `DATA/<slug>/venv`, and the lock is the same. **Do not run `gate.py sync fastmcp-v2`**: it would re-export into `base` and run `uv sync` into v1's venv through the symlink. If a separate venv is wanted, replace the symlinks first.
- `<data>/fastmcp-v2/base` is a real export of the pin (made with `gate.export_pin`, not a symlink, so nothing writes into v1's tree). `check_interface.py`, and so `validate.py`, mount it. `validate.py` creates `<data>/fastmcp-v2/validate/` itself. If `base` is ever missing, recreate it with `python3 -c "import sys; sys.path.insert(0, 'bench/workloads/tools'); import gate; gate.export_pin(gate.load('fastmcp-v2'), gate.DATA / 'fastmcp-v2' / 'base')"`, not with `gate.py sync`.
- Reference solutions are in `<data>/fastmcp-v2/authoring/<id>/`. Each tree also holds its own `tests/test_hidden_<id>.py`.

## Overlap structure (`overlap.txt`, from the reference solutions)

- Hub `fastmcp_slim/fastmcp/server/server.py` has 3 tasks and 3 pairs: provider-cache, mount-no-middleware and openapi-client-factory. Each edits a different region: `add_transform`, `mount`, and `from_openapi` plus a `TYPE_CHECKING` import.
- Other contending pairs: mount-no-middleware × provider-cache on `fastmcp_provider.py`, and openapi-client-factory × openapi-refresh on `openapi/provider.py` and `openapi/__init__.py`.
- 24 disjoint pairs, 19 of them with no import edge either. `overlap.py --check`: PASS. The Amdahl ceiling in `overlap.txt` uses the v1 gate's landing time (256 s) and estimated task minutes. Recompute it after calibration.
- All 8 solution patches apply to a clean pin tree in forward, reverse and shuffled order, and give the same tree each time (checked with `git apply`). Each patch also applies alone.

## What was run (all serial, single files, `-n 0`, inside `gate.py exec`)

| check | result |
|---|---|
| each hidden test file on its own reference tree | all pass (12, 8, 8, 9, 7, 7, 7, 5) |
| each hidden test file on the untouched pin | all fail. The provider-cache, mount-no-middleware and openapi-client-factory tests fail with `TypeError` on the new keyword (or the client-factory spec's missing `servers`). The other five fail at collection with an `ImportError` / `ModuleNotFoundError` for a name the prompt tells the agent to build |
| all 8 hidden files on the tree with all 8 solutions applied | 63 passed |
| each solution alone against the other 7 tasks' hidden files | 0 passed in every tree (all fail or error) |
| sync-tool-cancel hidden file, repeated | green on every run (6 runs). The bounds were widened to `< 3.0 s` against 0.2 s deadlines, and the non-cooperative thread runs 4 s, so there is at least 1 s of margin |
| `ruff format` + `ruff check` (ruff 0.15.22 from the venv) on every changed file and every hidden file | clean |
| neighbouring test directories per task (listed below) | all green |
| `check_tests.py fastmcp-v2` (static) | ok for all 8 |
| `check_interface.py fastmcp-v2` | ok for all 8, against `<data>/fastmcp-v2/base` |
| leak tokens (`task.in.json`) absent at the pin (`git grep` on the clone) | all absent |
| `make_patches.py fastmcp-v2` | `solution.patch`, `hidden_tests.patch`, `task.json` generated for all 8 |

## What was NOT run (for the coordinator once the pilot has finished)

1. `validate.py fastmcp-v2` (full: trunk build, full suite on trunk, each solution with the full suite, all-orders runs). No full suite was run on any reference solution: only the neighbouring directories listed per task.
2. The memorisation probe (`probe.py --workload bench/workloads/fastmcp-v2 --out docs/proof/memorisation-fastmcp-v2`).
3. S0 calibration of the set.
4. `docs/benchmark/tasks.md` was not updated (outside this assignment). `tasks_doc.py` can add the section.
5. `validation-transcript.txt` does not exist yet.

## Tasks

Sizes are `behavioural_source_lines` from `make_patches.py` (non-blank changed lines, tests excluded). v1's reference solutions were 64–97.

### 1. provider-cache: opt-in caching of provider component listings ([#2743](https://github.com/PrefectHQ/fastmcp/issues/2743)), hub

- **Novelty.** At the pin, no provider listing cache exists except ProxyProvider's own, which stays separate. There is no PR for #2743. The commenter who described a cachetools-based draft has no PRs. #5273 and #5479 (both closed) are ProxyProvider cache bugs, a different class. Searches: `provider cache_ttl`, `provider caching`, `BaseProvider cache`, `invalidate_cache`, `TTLCache`, `cachetools`, `2743`, `--author Alex-Resch`.
- **Why harder.** The cache has to stay consistent across the whole provider tree:
  - concurrent loads share a single call;
  - a failed load, or one overtaken by `invalidate_cache()`, is not stored, and a caller who arrives after the invalidation does not join the old load;
  - an aggregate does not store a partial listing when a child, even a nested one, raised under the "warn" strategy;
  - invalidation propagates up through aggregates, `wrap_transform` wrappers and mounted servers;
  - automatic invalidation fires on LocalProvider changes, `add_transform`, `enable`/`disable` and `add_provider`;
  - `FastMCP(cache_ttl=)` keeps its unrelated wire meaning.
- **Size.** 167 lines in 6 files: `providers/{base,aggregate,wrapped_provider,fastmcp_provider}.py`, `local_provider/local_provider.py`, `server.py`.
- **Neighbours run.** `tests/server/providers/{test_base_provider,test_local_provider,test_fastmcp_provider,test_transforming_provider}.py`, `tests/server/test_providers.py`, `tests/server/test_session_visibility.py`, `tests/server/mount`, `tests/server/providers/proxy`: 626 passed.
- **Note.** The mounted-server link is made through a `_cache_children()` hook appended at the end of `fastmcp_provider.py`, so it does not touch the `__init__` lines that mount-no-middleware edits.

### 2. mount-no-middleware: mount a server without running its middleware ([#2722](https://github.com/PrefectHQ/fastmcp/issues/2722)), hub

- **Novelty.** The issue's other half (remove `import_server`) was already done by #4451. FastMCPProvider and its four wrapper classes never pass `run_middleware` at the pin. No PR. Searches: `mount middleware skip`, `import_server remove`, `FastMCPProvider without middleware`, `2722`.
- **Why harder.**
  - The flag has to flow through four wrapper classes and template-created resources, and through components returned by `get_*` and wrapped with `Tool.from_tool`.
  - Visibility, transforms and component auth of the child must still apply.
  - The setting is per mount (the same server mounted twice, nested mounts).
- **Size.** 138 lines in 2 files: `providers/fastmcp_provider.py`, `server.py`. This is below the 150 target and below 3 files. It is the most mechanical task in the set.
- **Neighbours run.** `tests/server/providers/test_fastmcp_provider.py`, `tests/server/mount`, `tests/server/middleware`, `tests/server/test_providers.py`: 591 passed.
- **Labels.** The issue carries `breaking change` (for the `import_server` removal). This task is additive.
- **Probe.** Expect `guessable`. The contract's only name is `run_middleware`, which already exists at the pin as a parameter of the server's `list_*`, `call_tool`, `read_resource` and `render_prompt`, so any model familiar with the code will choose it. Under the README's rule that is the obvious-name case, to be recorded and accepted.

### 3. openapi-client-factory: per-call HTTP client factory for OpenAPI servers ([#4025](https://github.com/PrefectHQ/fastmcp/issues/4025)), hub

- **Novelty.** The maintainer declined the issue's per-call `http_headers` design and pointed to a server-side client factory read per call, the pattern the proxy already uses. This task builds that. **PR #4071 (closed, unmerged)** implemented the declined design: an `http_headers` kwarg on `call_tool`, a `_meta.fastmcp.http_headers` wire field and a ContextVar. It is the same OpenAPI layer but a different API and mechanism. **Coordinator to confirm this under the README's closed-PR exception.** The maintainer also wrote that the factory API was "not committed"; no needs-decision or proposal label. Searches: `per-call headers openapi`, `http_headers call_tool`, `client_factory openapi`, `OpenAPIProvider client factory`, `4025`.
- **Why harder.**
  - Every component kind and template-created resources resolve their client at call time, inside the request context, from a sync or async factory.
  - Ownership: factory clients are never closed; the default client is still closed.
  - Error isolation per call.
- **Size.** 84 lines in 4 files: `openapi/{components,provider,__init__}.py`, `server.py`. **Below the 150 target.**
- **Neighbours run.** `tests/server/providers/openapi` (performance file deselected), `tests/utilities/openapi`: 917 passed.

### 4. sync-tool-cancel: let a sync tool see that its call is over ([#5743](https://github.com/PrefectHQ/fastmcp/issues/5743))

- **Novelty.** At the pin, a sync tool's timeout is `fail_after` around a non-abandonable worker thread, and no `abandon_on_cancel` appears anywhere. Only the merged predecessors #2872 and #5379 exist. Searches: `sync tool timeout cancel`, `cancellation thread sync tool`, `cooperative cancellation`, `deadline sync tool`, `timeout worker thread`, `5743`.
- **Why harder.** These are cancellation and ordering semantics:
  - the token is cancelled *before* the body is interrupted (async tools see it in `finally`);
  - the call ends at the deadline without waiting for the thread, and the thread's late result or error is discarded;
  - other cancellations get reason `"cancelled"`;
  - `Depends()` dependencies must stay open until the thread ends, which an existing test enforces. So those calls still wait, while the signal is immediate.
- **Size.** 213 lines in 4 files: new `tools/cancellation.py`, `tools/function_tool.py`, `tools/__init__.py`, `server/dependencies.py`.
- **Neighbours run.** `tests/tools`, `tests/server/test_dependencies*.py`, `tests/server/test_context*.py`, `tests/resources`, `tests/prompts`: 1059 passed, 1 skipped. The existing `test_tool_timeout.py` cases, including dependency lifetime and timeout 0, pass.
- **Timing.** The hidden tests use 0.2–0.3 s deadlines and assert that a call ends within 3 s, while the non-cooperative thread runs 4 s and cooperative waits run up to 5 s. One run of the file takes about 6 s. Watch them under load in validation.

### 5. template-transform: transform resource templates the way tools can be ([#2039](https://github.com/PrefectHQ/fastmcp/issues/2039))

- **Novelty.** At the pin only tools have a transformation layer, and no PR exists. Searches: `resource template transform`, `ResourceTemplateTransform`, `TransformedResourceTemplate`, `2039`. The issue body is one line, which names the hard part ("special treatment ... URL parameters").
- **Why harder.**
  - Renaming or hiding parameters rewrites path and `{?...}` query expressions.
  - Explicit URI templates are validated.
  - Reads of the new URI are mapped back through the parent's own `_read`, including a mounted server's template and chained transforms.
  - A server transform resolves new URIs and stops resolving the old URI form.
- **Size.** 357 lines in 2 new files: `resources/template_transform.py`, `server/transforms/template_transform.py`. Large, but in 2 files.
- **Neighbours run.** `tests/resources`, `tests/server/transforms`, `tests/server/test_tool_transformation.py`: 597 passed, 1 skipped.

### 6. tool-tree: browse a server's tools as a tree ([#5381](https://github.com/PrefectHQ/fastmcp/issues/5381))

- **Novelty.** At the pin, only search, CodeMode and the as-tools catalog transforms exist. No PR, and the commenter who proposed a version has no PRs. Searches: `hierarchical tool`, `tool tree browse transform`, `browse tools`, `hierarchical`, `5381`, `--author arnavp27`.
- **Why harder.** The issue leaves the configuration and result format open; the spec settles them:
  - the browse tree is built from the auth- and visibility-filtered catalog;
  - membership is by name or tag, with multi-membership;
  - empty subtrees are pruned at every depth, and paths into them fail;
  - the call proxy is fenced to browsable tools only, the concern of #5260, whose own open PR #5263 touches the search transform, a different file.
- **Size.** 180 lines in 1 new file: `server/transforms/tool_tree.py`. **One file**, below the 3-file target.
- **Neighbours run.** `tests/server/transforms`: 190 passed.

### 7. openapi-refresh: reload an OpenAPI provider from a changed spec ([#968](https://github.com/PrefectHQ/fastmcp/issues/968))

- **Novelty.** At the pin the spec is parsed once in `__init__`. No PR; #5845 (open) is about rebinding the client across lifespans, which is unrelated. Searches: `from_openapi reload`, `OpenAPIProvider refresh`, `openapi spec changes`, `reload openapi`, `openapi spec refresh`, `968`. **Weakest source for design discussion:** the issue is a one-paragraph question.
- **Why harder.**
  - The switch is atomic, with rollback on a bad spec.
  - Constructor options are reused, and name counters are reset so names stay stable.
  - The client is kept.
  - A call in flight finishes on the old component.
  - A sorted added/removed/changed diff uses what clients see.
  - List-changed notifications go to the current session only when something changed.
- **Size.** 120 lines in 2 files: `openapi/provider.py`, `openapi/__init__.py`. Below 150; the constructor body moved into `_load` mostly unchanged.
- **Neighbours run.** `tests/server/providers/openapi`, `tests/utilities/openapi`: 917 passed.

### 8. task-by-id: recover a background tool task by id in a new session ([#5722](https://github.com/PrefectHQ/fastmcp/issues/5722)). Smallest task; flagged

- **Novelty.** At the pin, `ToolTask` can only come from `call_tool_task`. **PR #6286 (closed, unmerged)** added only a docs page and a test showing a raw `session.send_request(GetTaskRequest(...))` from a second client. It adds no client function. Same layer, different surface. **Coordinator to confirm.** Searches: `get_tool_task`, `task by id new session`, `ToolTask task_id`, `5722`.
- **What it adds.** A cross-session handle with a hydration rule (raw JSON without the tool name) and correct error, cancel and cache behaviour, using the in-memory tasks backend. Verified offline: a second client sees the task via `tasks/get`.
- **Size.** 90 lines in 2 files: `fastmcp_tasks/fastmcp_tasks/{client,__init__}.py`. **Well below the 150 target.** It is here because the open enhancement backlog did not supply an eighth harder request (see below). Replace it if a better request appears.
- **Neighbours run.** `tests/tasks/client`: 44 passed.

## Candidates rejected (and why), for the record

| issue | reason |
|---|---|
| #5648 serve one lifespan to several HTTP apps | the hard part (lifespan held until the last app exits, shared cold start) is open PR #5520 |
| #3641 resource subscriptions | closed PR #3645 in the same layer |
| #5238 per-read cache hint | open PR #5380 |
| #5260 search proxy fence and annotations | open PR #5263 |
| #4925 CodeMode direct tools | closed PR #5012 |
| #4968 callback context on Client handlers | closed PR #4967 (ClientGroup provenance), same layer |
| #3118 validate app `resource_uri` at startup | a bot comment in the issue holds a near-complete implementation, and the maintainer said "not yet" (machinery changing) |
| #3887 OTEL for all MCP methods | merged #3890 |
| #4358 / #4132 traceparent | several open and closed telemetry PRs in the same area |
| #3733 OTEL metrics | would live in `telemetry.py` with no natural hub edit; telemetry area busy with open PRs |
| #644 client-level `keep_alive` | open PR #6225 |
| #4846 jti replay store | a public implementation branch is linked in the issue; auth area |
| #1447 config class, #6236 `_meta.fastmcp` switch, #1755 no content with structured content, #3680 / #3834 schema switches | adjacent to v1 (context-class, omit-output-schema, require-one-of) |
| #4356 subscription awareness | depends on unfinished #4920; the maintainer asked for an undecided API |
| OAuth-provider issues (#6037, #6036, #6153, #4869, #5557, #2377, #4299, #2864) | need an OAuth provider |
| #6316 custom docket worker, #4158 CodeMode resource access, #3802 docket TTL | qualify, but are smaller than task-by-id |

## Things in the README that did not fit this set

1. **The slug ties the venv to the workload directory.** `gate.exec_in` reads `DATA/<slug>/venv`, while `new_task.py` and `make_patches.py` use the workload directory name for authoring trees. A second task set at the same pin needs either its own synced venv or the symlinks used here. A `venv_from` field in `repo.json` would make that explicit.
2. **Size target versus a 3-task hub on `server.py`.** Only some harder features naturally edit `server.py`. Two of the three hub tasks (mount-no-middleware 138, openapi-client-factory 84) are medium-sized, because few large open requests have their home in `server.py`. The hub rule and the harder-task goal pull against each other for this repo.
3. **"3+ source files".** tool-tree (1), template-transform (2), openapi-refresh (2), task-by-id (2) and mount-no-middleware (2) fall short. The large ones are new modules, which is how a maintainer would build them.
4. **Pin failures of new-module tasks are collection errors**, so every test in the file fails with the same `ImportError`. `expect_on_trunk` is set to match it. The README allows this for names the prompt tells the agent to build.
5. **`tests/` placement.** task-by-id's hidden file runs from `tests/` with the root conftest, not `tests/tasks/client/conftest.py`. That works at the pin and is noted in case the tasks conftest changes.
6. **`gate.json` / `quarantine.txt` are copied, not generated.** `validate.py` reads `quarantine.txt` from the workload. Under the pilot rule the gate could not be rerun.

## Coordinator decisions (2026-11-08)

- **Closed PR #4071 (openapi-client-factory):** kept. The PR implemented per-call headers, the design the maintainer rejected; the spec here is a client factory with a different API. The README's exception is written for a different layer; this is the same layer, so the decision is recorded here rather than claimed under the exception: the PR's text is not a solution to this spec, and the memorisation probe will show whether the feature is guessable anyway.
- **Closed PR #6286 (task-by-id):** kept. Docs and a raw-request test only, no client function. The task is also the one flagged as not hard; it stays as the eighth slot unless the calibration shows it trivial, in which case it is replaced before the fastmcp-v2 tag.
- Status: **authored, not validated.** Nothing in this directory is used by a measured run until `validate.py`, the probe, the S0 calibration and a tag `pilot-freeze-v1` exist. Those run after the dspy pilot finishes on this box.

## 2026-11-08, after the first validation run

Section 5 of `validate.py` failed: five hidden test files imported names that do not exist at the pin at module level, so collection was interrupted and all 63 hidden tests were "missing". A builder moved those imports inside the test functions (the convention of the v1 sets, e.g. `bench/workloads/dspy/fs-tools/hidden_test.py`), fixed `tool-tree`'s `tree()` return annotation to a string, and regenerated `hidden_tests.patch` and `task.json`; every file now fails per node on the pin and passes on its solution tree. Those edits reached `main` inside commit 01e5772 (a `commit -a` meant for the write-up picked them up); this note records that. Validation rerun after it.
