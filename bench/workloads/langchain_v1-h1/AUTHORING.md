# langchain_v1-h1: authoring notes

A held-out set of 8 novel-feature tasks for langchain `libs/langchain_v1`, at the same pin as `bench/workloads/langchain_v1` (`98e4a0bd185c`). A builder agent built it on 2026-11-09. None of these tasks was seen while fleet's 0.0.2, 0.0.3 or 0.1.0 fixes were made, so a measured run on them is out-of-sample (review finding D8, protocol amendment A7 item 7).

## Workload setup (same pattern as fastmcp-v2)

- `repo.json` is langchain_v1's with only `slug` changed to `langchain_v1-h1`. The pin, verifier command, env, hubs and universal imports are the same.
- `gate.json` and `quarantine.txt` are copies of langchain_v1's. The pin, lock and verifier are the same, so that gate result applies. The gate was not rerun.
- `<data>/langchain_v1-h1/venv` and `uv-cache` are **symlinks to `<data>/langchain_v1/`**. **Do not run `gate.py sync langchain_v1-h1`**: it would sync into langchain_v1's venv through the symlink. `<data>/langchain_v1-h1/base` is a real `gate.export_pin` export.
- The reference solutions are in `<data>/langchain_v1-h1/authoring/<id>/`.

## Sourcing

The repo's open `langchain` + `feature request` issues (55 listed on 2026-11-09) could not supply eight held-out tasks:

- Ten were used by the first set.
- About twelve are excluded by open or closed PRs. They are listed in `docs/benchmark/tasks-langchain_v1.md`, plus #40191 (init_embeddings providers: the issue already contains the four-line solution) and #33808 (dynamic tools: already possible through `wrap_tool_call` at the pin).
- The rest are proposals, cross-package, or service-backed.

Three tasks come from real open requests: #34239, #33727 and #37778. The other five are invented, and each `task.in.json` says so under `issue.invented`. They are grounded in gaps visible at the pin. Candidates rejected on the PR rule while picking the invented five: tool-output truncation (#34667, closed `LargeToolResultMiddleware`), persisting context edits (#39265 / #37818), `SummarizeToolUsesEdit` (#34418). Summarization was avoided because of open PR #41696.

## Tasks

| id | source | files (reference) | lines |
|---|---|---|---|
| dynamic-response-format | #34239 | factory.py | 93 |
| scoped-tool-state | #33727 (langgraph PR #6631, closed, other repo) | factory.py | 96 |
| tool-call-retry | #37778 (maintainer-filed, labelled bug, asks for a loop policy) | factory.py | 114 |
| file-search-exclude | invented | middleware/file_search.py | 74 |
| file-search-read | invented | middleware/file_search.py | 63 |
| clear-thinking-edit | invented | middleware/context_editing.py, middleware/__init__.py | 69 |
| fallback-on | invented | middleware/model_fallback.py | 87 |
| tool-select-once | invented | middleware/tool_selection.py | 91 |

## Overlap

Same shape as langchain_v1:

- 3 tasks on the `factory.py` hub (3 pairs), plus 1 pair on `file_search.py`;
- 24 disjoint pairs, 20 with no import edge.

Ceiling at 4 agents and 71.3 s landing: **2.29x–2.67x** (langchain_v1: 2.43x–2.67x).

The three `factory.py` references were placed in separate regions and checked to apply in every order to the same tree. One trap was found and fixed. tool-call-retry first added its keyword at the end of the `_make_model_to_tools_edge(...)` call. That hunk's context was identical to the `_make_tools_to_model_edge(...)` call above it, so after another patch shifted the lines, `git apply` placed it at the wrong call site, and two orders gave different trees. The keyword now comes first in the call, so the hunk's context is unique.

## Not done here (outside this assignment)

- The memorisation probe (`probe.py` writes to `docs/proof/`).
- The S0 calibration.
- `docs/benchmark/tasks.md` was not updated.
