# dspy-h1: authoring notes

A held-out set of 8 novel-feature tasks for dspy, at the same pin as `bench/workloads/dspy/` (`c4005960089a`), built by a builder agent on 2026-11-09. None of these tasks was seen while the 0.0.2, 0.0.3 or 0.1.0 fixes were being made, so a measured run on them is out of sample (review finding D8 in `reviews/adversarial-v0.0.1/verdict.md`; protocol amendment A7, item 7, in `docs/benchmark/protocol.md`).

## Workload setup

- `repo.json` is the dspy set's file with two changes: `slug` is `dspy-h1`, and `hubs` names this set's hub file (`dspy/adapters/base.py`). The pin, CI evidence, verifier command, env, `universal_imports` and `package_roots` are unchanged.
- `gate.json` and `quarantine.txt` are copies of the dspy set's files. The pin, lock and verifier command are the same, and the quarantine is empty. The gate was not rerun.
- The data directory is `<data>/dspy-h1/`. Its `venv` and `uv-cache` are **symlinks to `<data>/dspy/`**, as in fastmcp-v2. **Do not run `gate.py sync dspy-h1`**: it would sync into the dspy set's venv through the symlink. `<data>/dspy-h1/base` is a real export of the pin, made with `gate.export_pin`. `<data>/dspy-h1/pincheck` is a second export of the pin, used only to run the hidden tests on trunk while authoring.
- The reference solutions are in `<data>/dspy-h1/authoring/<id>/`. Each tree also holds its own `tests/test_hidden_<id>.py`.

## Tasks

The table gives sizes as `behavioural_source_lines` from `make_patches.py`. The dspy set's sizes were 65–172.

| id | source | files touched by the reference solution | lines |
|---|---|---|---|
| negative-demos | [#8702](https://github.com/stanfordnlp/dspy/issues/8702), related to [#8573](https://github.com/stanfordnlp/dspy/issues/8573) | `adapters/base.py`, `primitives/example.py` | 63 |
| system-fields | [#9243](https://github.com/stanfordnlp/dspy/issues/9243), with the design thread in closed [#9829](https://github.com/stanfordnlp/dspy/issues/9829) | `adapters/base.py`, `predict/predict.py`, `signatures/field.py`, `signatures/signature.py` | 66 |
| history-window | **invented** (closest: #9243's prompt-caching concern) | `adapters/base.py`, `adapters/types/history.py` | 65 |
| knn-save | [#1089](https://github.com/stanfordnlp/dspy/issues/1089) | `predict/knn.py`, `teleprompt/knn_fewshot.py` | 65 |
| rank-candidates | [#8661](https://github.com/stanfordnlp/dspy/issues/8661) | `predict/best_of_n.py`, `predict/refine.py` | 68 |
| stratified-fewshot | [#1509](https://github.com/stanfordnlp/dspy/issues/1509) (unlabelled, open) | `teleprompt/vanilla.py`, `teleprompt/bootstrap.py` | 94 |
| plan-execute | [#8752](https://github.com/stanfordnlp/dspy/issues/8752) | new `predict/plan_and_execute.py`, `predict/__init__.py` | 141 |
| retriever-metadata | [#8678](https://github.com/stanfordnlp/dspy/issues/8678) | `retrievers/embeddings.py` | 94 |

Every task's `task.in.json` records what was searched: grep at the pin, and the PR and issue keyword searches. All the issues are open. In 7 of the 8 tasks the issue states the need but not the API, so the contract is this set's design. Each `task.in.json` says so.

No task duplicates or varies a task of the dspy set: that set has evaluate latency/partial, a parallel rate limit, a streaming adapter protocol, stream cancel, tool approval, fs tools and settings JSON. None of these tasks needs network, an LLM API, Redis, docker, deno, node or OAuth. LMs are `DummyLM`, and the retriever uses a numpy embedder.

## Overlap (`overlap.txt`, landing 223.7 s, the same value as the dspy set's file)

- The hub `dspy/adapters/base.py` has 3 tasks and 3 pairs: negative-demos, system-fields and history-window. Each edits a different region. negative-demos changes `format_demos`, adds a new `format_negative_demos` after it, and adds an import and a constant after line 20. system-fields changes the import on line 14, changes `format()`, and adds `format_system_context` after `format_system_message`. history-window changes `format_conversation_history` and adds a constant before `_candidate_calls`. The three patches apply in every order (validation step 7).
- 3 lease-contending pairs on 1 file. 25 disjoint pairs, 21 of them with no import edge either. `--check`: PASS.
- **Amdahl ceiling.** The ceilings are estimates until calibration.

  | set | uniform T=10 | affine T=10 | linear T=10 | linear T=20 |
  |---|---|---|---|---|
  | dspy | 2.59x | 2.86x | 2.98x | 3.04x |
  | dspy-h1 | 2.59x | 2.73x | 2.89x | 3.11x |

  The dspy set has 7 contending pairs on 3 files; this set has 3 on 1.
- The earlier `partial-parse` gave a second contending pair, with system-fields on `predict/predict.py`. Its replacement, knn-save, shares no file with any other task.

## Candidates rejected, and why

| issue | reason |
|---|---|
| #9419 cache tool calls in ReAct | open PR #9558 (`cache_tool_calls`) |
| #8689 multiple metric scores | closed PR #8888 |
| #9200 / #10556 cost budget for runs | open PR #9207 (cost tracking with budget); #10721 tutorial |
| #9537 Classifier with confidence | closed PRs #9533, #9534, #9581 |
| #1425 zero bootstrapped demos | open PR #10826 |
| #10750 duplicate tool names in ReAct | open PR #10751 |
| #1511 RandomSearch logging | closed PR #10045 (typed RandomSearch events), same file and layer |
| #8794 label descriptions | already possible at the pin: decision types `Choice[(value, description), ...]` (#10463) |
| #7784 / #9057 dynamic docstrings | answered by the merged `append_instructions` (#9923); a maintainer said docstrings are meant to be static |
| #9064 TOON adapter | an external implementation (`dspy-toon`) is linked in the issue |
| #8088 improved MultiChainComparison | the implementation is pasted in the issue |
| #8289 ContextSeeker | a Colab implementation is linked in the issue |
| #8923 Pydantic field descriptions | an external project (`dspydantic`) is linked in the issue |
| #8849 max_tokens per output field | closed PR #9813 |
| #7693 retry on validation errors | open PR #8050 |
| #7830 print the final prompt | open PR #9470 (`get_prompt_templates`) |
| #8507 video type | closed PRs #9442, #9443 and open #9117 |
| #8283 SemanticF1 decomposition | PR #9489 |
| #8920 GEPA warning for missing feedback | a PR exists (thanked in the issue) |
| #7899 partial parse (authored as `partial-parse`, then withdrawn before validation) | open PR #10697 ("don't fall back to JSONAdapter on field validation errors") collects per-field errors in ChatAdapter and XMLAdapter, with a `field_errors` dict and an `AdapterFieldParseError`, which was the adapter half of the task almost line for line. Found by reading the PR diffs after the keyword search. The authoring tree is kept in `<data>/dspy-h1/authoring/partial-parse`, and the task directory in `<data>/dspy-h1/rejected/` |
| #8960, #9315, #8947, #9961, #8988, #10073 | open or closed PRs (see `docs/benchmark/tasks-dspy.md` and the searches here) |

## Validation-relevant authoring lessons applied

- No hidden test imports a not-yet-existing name at module level. Such names are imported inside the tests (fastmcp-v2's first validation failure).
- `expect_on_trunk` covers behavioural failures where the feature changes an existing behaviour:
  - system-fields: on the pin, `InputField(system=True)` is accepted with a pydantic warning, so its tests fail on assertions and `KeyError: 'system'`.
  - history-window: on the pin, `History` forbids extra fields, so the window settings fail with `extra_forbidden`.
- Every test has been run on the pin (`pincheck`) and fails there for its stated reason. Every test passes on its own solution tree.
- Two existing tests constrained the designs:
  - `tests/adapters/test_tool.py::test_tool_call_results_history_serialization_round_trip` compares `History.model_dump()` exactly. history-window therefore dumps its new fields only when they are set; the spec says so.
  - A bare `dspy.Predict` overrides `dump_state`, so it saves only its own state. knn-save's spec is therefore scoped to students that are modules holding their predictors (as `ChainOfThought` is), and its tests use such a module.
- `ruff check` (0.16.2, the lock's version) adds no new findings on any changed source file. `ruff format` is clean on every changed line; it still reformats lines elsewhere in those files that were already unformatted at the pin. The hidden test files pass `ruff check` and are formatted.

## Validation

Full `validate.py dspy-h1` ran from 2026-11-09T20:56Z to 21:25Z (29 minutes). The transcript is `validation-transcript.txt`. It ends in `ALL CHECKS PASSED`, and the list of checks that passed on a rerun is "none".

- Trunk's full suite: 3,632 tests.
- All 57 hidden tests fail on trunk for the stated reason.
- Each solution alone keeps the full suite green.
- All 8 solutions in forward, reverse and shuffled order give the same tree and 3,689 passing tests.

The run shared the box with other builders' container proofs (load about 4.4 at the start). No other validation was running at the same time.

## Novelty notes for the coordinator

PR diffs and the issue timelines (`gh api .../issues/N/timeline`) were checked, not only titles. Three tasks have related PRs; each `task.in.json` records why it does not disqualify the task:

- **plan-execute.** Closed, unmerged #9325 (Reason-Plan-ReAct) is in the same layer. It nests a ReAct executor and calls the LM for every step; it has no plan run without the LM and no replanning on failure. **Confirm**, as for fastmcp-v2's closed PRs.
- **history-window.** Open #10240 adds a `compaction` summary field to `History` in the same files. It does not select or drop messages and does not mark a gap. **Confirm.**
- **retriever-metadata.** Closed, unmerged #8683 changed `dspy.Retrieve` and two remote retrievers to return `Document` objects. It does not touch `Embeddings`, and it has no filter and no `add()`. This is a different class with a different API, so it falls under the README's exception.

## Memorisation probe (`probe/`, claude-sonnet-5-5, 2026-11-09)

| task | verdict | names the model chose unprompted |
|---|---|---|
| negative-demos | clean | |
| system-fields | clean | `system` |
| history-window | guessable | `max_messages`, `keep_first`, `omitted_count` |
| rank-candidates | clean | |
| stratified-fewshot | clean | |
| plan-execute | clean | `PlanStep`, `max_replans` |
| retriever-metadata | guessable | `metadata`, `filter`, `add` |
| knn-save | clean (`probe-knn-save/`, probed separately after the replacement) | |

- `partial-parse` was probed and came back clean before it was withdrawn.
- No task is `memorised`; the exists answer was UNSURE or NO for every task.
- **retriever-metadata.** The names are the obvious ones, so this is accepted under the README rule.
- **history-window.** The model's design is close to the contract: count window, character budget, kept head and an omission note. Its probe description lists those four ideas, so the design follows from the description. The exists answer was UNSURE with 0 names. Accepted and recorded; renaming would not change it.

## Doubts and deviations from the README

- **Difficulty.**
  - Five of the eight references are 63–68 lines. Two of them (system-fields and rank-candidates) reached the 60-line floor only after a real addition: `bind_system` and `rank_by_agreement`. Only plan-execute is above 94.
  - The dspy set's references were 65–172 lines, four of them above 130. The fastmcp v1 set, judged too easy, was 64–97.
  - Expect this set to sit between the two. Calibration will tell.
- **Contention.** The set has 3 contending pairs on 1 file; the dspy set has 7 on 3 files. The Amdahl ceilings are close, but only one hub exercises the leases.
- **history-window.** The README says to rename a `guessable` task when the model's whole design matches the contract. That was not done here: the match comes from the probe description, which lists the design. This is the set's invented task, and it sits beside open PR #10240. Coordinator to decide.
- **Invented task metadata.** history-window has `issue.number` 0 and an empty URL. `tasks_doc.py` would render that as `[#0]()`, which is cosmetic and not a crash. `bench/harness/workload.py` does not read `issue`.
- **Ceiling inputs.** `overlap.txt` uses `--landing-s 223.7` (the dspy set's value, for comparability), not this gate's median of 138.1 s. `validate.py`'s own overlap check uses its default.
- **Gate and venv.** The gate was copied, not rerun. The venv is symlinked to the dspy set's.
- **Probe output** is under `dspy-h1/probe/` and `dspy-h1/probe-knn-save/`, not `docs/proof/` (outside this assignment). `probe/summary.json` still lists the withdrawn partial-parse and lacks knn-save.
- **knn-save's prompt** was made more precise after the full validation: the top-level `trainset` and `trainset_vectors` keys of the state, and that the length check happens on load. This change touches no patch or test. `check_interface.py` was rerun and passes.

## Not run (outside this assignment)

- `docs/benchmark/tasks.md` was not updated; that file is outside this assignment.
- S0 calibration was not run.
