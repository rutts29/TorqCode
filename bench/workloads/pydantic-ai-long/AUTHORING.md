# pydantic-ai-long: authoring notes

Long tasks for `pydantic/pydantic-ai`. Each is a real request that the maintainers designed, implemented and merged in October 2026. The reference solution is the merged implementation, ported to one shared pin and stripped of its tests. A builder agent built the set on 2026-11-10 from the research report's section B ("Requests implemented and merged recently").

## State (kept current because the box restarted twice; update before each long step)

- **Done:** pin and gate (GATE PASS, 3,819 tests, median `-n 2` 155 s, 0 quarantined); five tasks built (prompt, hidden test, task.in.json, patches): fallback-attempts, run-timeout, approval-reviewer, detect-loops, artifact-scanner; each hidden file passed on its reference and failed at the pin (single-file runs). request-timeout is parked in `_spare/` (its FallbackModel hunks interleave with fallback-attempts', so the two references cannot both apply with `git apply`). Hidden tests now import new names inside each test so every node fails on its own at the pin.
- **The 19:29 OOM was mine** (cause and fix: NOTES.md, Pin). Fixed: `clones/pydantic-ai` unshallowed from GitHub under the cap (`is-shallow-repository` = false). A capped dry run of `build_trunk.sh` built the trunk twice in 6.7 s with at most 1 `git` process and a 300 MB peak.
- **Also done:** the probe (docs/proof/memorisation-pydantic-ai-long: 2 clean, 3 guessable on obvious names, 0 memorised); `overlap.txt` (PASS); the `bench/harness/workloads.json` entry; NOTES.md.
- **Quick validation (21:40Z):**
  - steps 1–4 pass; step 7 passes in all three orders, giving the same tree;
  - step 8's 400-line cap fails, as expected;
  - step 5/6 failures came from one vacuous fallback test (it passed at the pin) and from expected-reason patterns that named only the import error. Both are fixed: the test now also checks the attempt record on a completed continuation, and the patterns list the behavioural failures.
- **Full validation done (22:2xZ, `validation-transcript.txt`):** every check passes except step 8's 60–400-line cap, which is the stated departure for a long-task set.
  - Trunk is green.
  - All 99 hidden tests fail at the pin for their stated reason.
  - Each solution alone passes its own tests, leaves the others failing, and keeps the full suite green.
  - Forward, reverse and shuffled orders all apply, all pass 3,911 tests, and give the same tree.
- **Nothing is running.** The builder's turn is complete.

## 1. Pin and set (chosen before any task was built)

### Pin

- **Commit:** `0fc199f7f26bc69120bccbb7f60e1526e1e1aaff`, 2026-10-09 16:02Z (#8805). It is the parent of #8745's merge, the earliest feature in the set.
- **CI evidence:** [run 37956199289](https://github.com/pydantic/pydantic-ai/actions/runs/37956199289), workflow "CI", triggered by the push. I read the jobs list. Every test job ran and passed:
  - `test on 3.11–3.14`: standard, pydantic-ai-slim, pydantic-evals, pydantic-ai-harness and pydantic-clai2;
  - all-extras and lowest-versions shards;
  - durable-exec;
  - examples;
  - coverage, quality checks, mypy.
- **Why this commit:**
  - Every chosen feature is absent here and merged within the next 20 days: 10-09, 10-14, 10-16, 10-16, 10-27 and 10-29.
  - What the later features build on is already present:
    - `ToolCallJudge` (#9041, 10-01), which `ApprovalReviewer` refactors;
    - the `wrap_*` stage-lifecycle rewrite (#7053, 10-02), which `request_timeout` wraps;
    - per-run capability state (`for_run`), `RunContext.enqueue` and `after_tool_execute`, which `DetectLoops` uses;
    - first-party run cancellation (#6497), which the run `timeout=` reuses.
- **Why not later:** a pin after 10-09 loses #8745, which is the only failed-attempt/usage request and the main `models/fallback.py` contender.
- **Why not earlier:** a pin before 10-02 would put #7053's 2,190-line `wrap_*` rewrite between the pin and both timeout features, so neither could be ported in moderate effort.

### The set: six tasks

The table gives raw additions plus deletions in package source. Tests, docs and durable-exec engines are excluded. The `make_patches` sizes are in §3.

| id | request (issue) | merged PR | src lines | where |
|---|---|---|---|---|
| fallback-attempts | #8498 (2026-09-18, decision 09-29) and #8899 (09-28) | #8745, opened 09-25, merged 10-09 | 438 | core: `models/fallback.py`, `_agent_graph.py`, `messages.py`, `usage.py`, `exceptions.py`, `models/__init__.py`, `_instrumentation.py`, new module |
| approval-reviewer | #9345 (2026-09-29) | #10143, opened 10-12, merged 10-14 | 606 | harness: new `approval_reviewer/`, `_judge.py` shared with `tool_call_judge` |
| run-timeout | #9332 (2026-09-29) | #10070, opened 10-09, merged 10-16 | ~280 core | core: `_cancel.py`, `agent/__init__.py`, `agent/abstract.py`, `_run_context.py`, `capabilities/*`, `exceptions.py`, `_agent_graph.py` |
| request-timeout | #9333 (2026-09-29) | #10072, opened 10-09, merged 10-16 | 345 | core: new `models/_request_timeout.py`, `models/fallback.py`, `models/__init__.py`, `_agent_graph.py`, `settings.py`, `exceptions.py`, `direct.py` |
| detect-loops | #9008 (2026-03-21; spec updated after the harness move) | #11471, opened 10-26, merged 10-27 | 424 | harness: new `detect_loops/` |
| artifact-scanner | #9157 (2026-03-26) | #11470, opened 10-26, merged 10-29 | 440 | harness: new `artifact_scanning/`, `memory/`, `skills/` |

**Why these.**

- Each is a filed request with a design the maintainers settled before or in the PR. Two issues, #9332 and #9333, carry a "Decided design" section. In #8498, a maintainer posted the decision and #8745 implements it.
- None needs a provider API, a recorded cassette, Temporal/DBOS/Prefect, or a second repository. The harness lives in this repository at the pin, under `src/pydantic_ai_harness`.
- The tests run offline with `FunctionModel` and `TestModel`.

**Overlap, which is wanted.**

- fallback-attempts and request-timeout share `models/fallback.py`, `models/__init__.py` and `models/_continuation.py`.
- Three tasks share `_agent_graph.py` and `exceptions.py`: fallback-attempts, run-timeout and request-timeout.
- The three harness tasks are disjoint from the three core tasks, apart from the harness `__init__.py` export list (a universal import).

**Independence.**

- request-timeout was merged on top of #8745 and was designed to clip to #10070's run deadline. It is ported to stand alone (§3).
- Each task's merged implementation applies to the pin on its own:
  - fallback-attempts and approval-reviewer apply cleanly;
  - detect-loops conflicts only in the export list;
  - request-timeout conflicts in 9 hunks against #8745's code;
  - artifact-scanner conflicts in 17 hunks against the memory/skills refactors of 10-21 and 10-26;
  - run-timeout conflicts in 2 files plus one harness file that does not exist at the pin.

**Rejected candidates, and why.**

- **#9348 `ModelFallback`:** 3,009 source lines plus durable plumbing. Too large for one session, and its issue was filed after the PR.
- **#10892 `MetadataMemoryStore`:** 2,750 lines, most of them a split of `memory/_store.py`, which is a refactor rather than a feature.
- **#11582 `first_event_timeout`:** built on #10072, so it cannot stand alone beside request-timeout. Its issue was also filed by the PR's author on the PR's day.
- **#10090 `RunContext.load_capability`:** issue filed the PR's day. It depends on October deferred-capability work after the pin, and two of its cassettes were re-recorded.
- **#8370 `repair_messages`:** merged before the pin (10-02 UTC). It is also mostly a move of existing code.
- **#9041 `ToolCallJudge`:** merged before the pin. It is kept as the base that approval-reviewer refactors.
- **#10903 Memory snapshots in history (#8996):** 423 lines, but it rewrites the same `memory/_capability.py` hunks as artifact-scanner. It is the spare.
- **RelevanceCompaction (#11026), SmartFileSearch (#8977), ConversationStore (#10658):** large and offline, but no closing issue: not a filed request.
- **#8188 `on_change='append'`:** 20 cassettes re-recorded.
- **#6258 `CustomEvent` and #6497 cancellation:** merged before September.

## 2. What changed after the choice above

- **request-timeout is parked in `_spare/request-timeout/`**, complete: prompt, 16 hidden tests passing on its reference, task.in.json, patches.
  - Its `FallbackModel` changes interleave with fallback-attempts' in every candidate loop of `models/fallback.py`: 11 and 16 hunks over the same lines. Upstream wrote #10072 on top of #8745.
  - The two reference patches therefore cannot both apply with `git apply`, in either order, and `validate.py` step 7 (all references in three orders) would fail for the whole set.
  - It is out of the measured set because the README requires order-independent references, its issue depends on both other core tasks, and its port is the heaviest.
  - Whether to swap it in for fallback-attempts, or to waive step 7 for this pair, is the coordinator's call. Its two `ModelSettings` registry deselects were removed from `selection.py` with it.
- **README collision fixed.** approval-reviewer's and detect-loops' rows in the harness README were within git's context distance. detect-loops' row now goes after Trajectory Judge.
- **Every hidden test imports the task's new names inside the test.** At the pin each node then fails on its own with an ImportError (or, for run-timeout, an unknown `timeout=` keyword) instead of the whole file failing to collect. The transformation is `localize_imports.py` in the builder's scratchpad: it moves imports, and nothing else changes.
- **run-timeout timing margins.** Tests where a run must finish or stream first use 1–60 s deadlines. Only blocked-forever cases rely on a short timer.

## 3. Per task

Sizes are `make_patches.py`'s `behavioural_source_lines` (non-blank changed lines, tests and `docs/` excluded; READMEs of new harness packages count), with the `.py`-only count beside. All five exceed the validator's 400-line cap or sit near it, deliberately: the owner asked for long tasks. `validate.py` step 8 ("60-400 lines") is expected to fail and is a stated departure.

| task | issue (opened) | PR (opened → merged) | lines (.py) | files | hidden tests | port |
|---|---|---|---|---|---|---|
| fallback-attempts | #8498 (09-18), #8899 (09-28) | #8745 (09-25 → 10-09) | 388 (388) | 10 | 11 | none |
| run-timeout | #9332 (09-29) | #10070 (10-09 → 10-16) | 245 (245) | 11 | 14 | 2 hunks re-applied; durable_exec and Render left out |
| approval-reviewer | #9345 (09-29) | #10143 (10-12 → 10-14) | 742 (515) | 8 | 31 | none |
| detect-loops | #9008 (03-21) | #11471 (10-26 → 10-27) | 463 (352) | 5 | 27 | nudge without `SystemPromptPart.metadata`; retries read from `RetryPromptPart` |
| artifact-scanner | #9157 (03-26) | #11470 (10-26 → 10-29) | 457 (367) | 8 | 16 | Memory and Skills integration re-written on the pin's older modules |
| _spare: request-timeout | #9333 (09-29) | #10072 (10-09 → 10-16) | 293 (293) | 11 | 16 | 4 files' conflicts resolved by hand |

Each `task.in.json` has the details: issue, PR and dates, earlier attempts, port, cut scope, and the existing tests the feature changes by design.

### fallback-attempts

- **The prompt fixes:**
  - `ModelRequestAttempt`: fields, defaults, the error-string format;
  - `ModelResponse.failed_attempts` and `FallbackExceptionGroup.attempts`;
  - nested-fallback and continuation rules;
  - rejected usage counts towards tokens, cost and limits but not requests;
  - `UsageLimitExceeded` caused by the group when every model fails;
  - the attempt span's name and attribute.
- **Cut:** durable engines.
- **Why it is long:** it touches the agent graph's usage accounting, the fallback model's four request paths (request, stream, and each one's pinned continuation), streamed-response assembly, the continuation merge and instrumentation. An agent has to understand how usage flows through `_agent_graph.py` and how a stream becomes a `ModelResponse`.
- **Doubtful:** 17 existing tests change by design and are deselected. An agent that "fixes" them by editing the test files is flagged by the verifier.

### run-timeout

- **The prompt fixes:**
  - `timeout=` on six entry points;
  - `RunTimedOut(RunCancelled, TimeoutError)` and both messages;
  - `RunContext.deadline` and `remaining_time()`;
  - inheritance (shorten, never extend, not after the run ends);
  - expiry is first-party cancellation, with no fallback;
  - the Trio `UserError`.
- **Cut:** durable execution.
- **Why it is long:** it threads a deadline through the run entry points of `Agent`, `AbstractAgent` and `WrapperAgent`, the cancellation controller, `RunContext` and nested-run context. It needs the cancellation teardown understood well enough to reuse it.
- **Doubtful:** it is the smallest (245 lines), but it spans 11 files.

### approval-reviewer

- **The prompt fixes:** the dataclass, `ApprovalReview`, the decisions, ordering against `HandleDeferredToolCalls`, usage claims, the span, durable operation naming and the spec schema. It also asks for `ToolCallJudge`'s rendering to be shared.
- **Hidden tests:** the maintainers' tests, without the DecisionModel cases.
- **Why it is long:** the refactor of `ToolCallJudge` plus the new capability, and the deferred-tool, usage-limit and durable machinery to understand.
- **Size:** 742 lines include its README (227 non-`.py` lines).

### detect-loops

- **The prompt fixes:** the four patterns, their order and exact messages; thresholds and validation messages; per-run state, ordering and the compaction interplay; nudge, error or handler; the span.
- **Hidden tests:** the maintainers' tests. Fingerprint values are not pinned: they must be hex digests of the right count.
- **Port:** the nudge carries no metadata (`SystemPromptPart.metadata` came after the pin). Tool retries are hashed from the pin's `RetryPromptPart`.

### artifact-scanner

- **The prompt fixes:** the scanner API, the pattern catalogue as rules plus the maintainers' flag/allow examples (the hidden tests use exactly those), every user-facing message, the Memory and Skills behaviour, and the span.
- **Port:**
  - The scanner module is upstream's.
  - The Memory and Skills hooks are re-implemented on the pin's modules: before the memory store split, the snapshot-in-history change and the Skills catalogue types.
  - `ArtifactScanner` is exported through the harness's lazy `_CONSTANT_EXPORTS` only, so its export lines do not collide with approval-reviewer's.
- **Doubtful:** an agent writing its own regexes could fail a hidden example. All examples are listed in the prompt.

## 4. Overlap (`overlap.txt`, landing 154.8 s)

- `--check` PASS: 3 pairs on the busiest hub, 6 disjoint pairs.
- **The busiest hub is the harness `README.md`.** All three harness tasks add a row to its capability table. The core pair (fallback-attempts × run-timeout) shares `_agent_graph.py` and `exceptions.py`.
- With request-timeout parked, only one core pair contends. With it swapped in for fallback-attempts, run-timeout × request-timeout would share `_agent_graph.py`, `exceptions.py` and `__init__.py` instead.
