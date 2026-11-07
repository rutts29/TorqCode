# dspy benchmark tasks

Eight novel features for `stanfordnlp/dspy` at pin `c400596` (after #10719, with LiteLLM optional). They are for you to spot-check. The specs are in `bench/workloads/dspy/<id>/prompt.md`, the hidden tests in `hidden_test.py`, and the reference solutions in `solution.patch`.

**Status:** all eight pass full validation (2026-11-07, 49 minutes): trunk's full suite is green (3,632 tests, none quarantined), each solution alone keeps it green, and all solutions in three orders give the same tree with 3,751 tests passing. All 119 hidden tests fail on trunk for their stated reason. The transcript is `bench/workloads/dspy/validation-transcript.txt`.

**Wall-clock assertions:** none is quarantined. The dspy suite has few, and the tightest is `tests/utils/test_asyncify.py`, whose upper bound allows about 1 s of slack. It passed 12 of 12 alone on the untouched pin at load 14, along with the other suspects, and in all 12 full-suite runs of the validation. If it ever fails, run it on the pin and on the solution before quarantining it. In the hidden tests, any upper bound on time now sits well clear of the behaviour it separates, for example under 4 s against a 5 s wait.

**How the set was chosen.** Most of the review's checked list failed the rule that a feature must not be in any open or closed PR:

| Issue | Feature | Why it is out |
|---|---|---|
| #9315 | Local LM history | PR #9261 is open |
| #9197 | Image detail | PRs #9198 and #10342 are open |
| #8960 | Parallel bootstrap | PRs #1858 and #1622 are open |
| #9961 | Tool-call metric | PR #9964 is open |
| #9076 | Population metrics | PR #10107 is open, #9578 is closed |
| #8947 | Parallel tools | PR #8999 is closed |
| #9152 | Code verification | PR #9229 is open |
| #10484 | GEPA reflection instruction | PR #10483 is open |
| #8988 | `majority_k` | PR #8989 is open |
| #10056 | SIMBA temperatures | PR #10392 is open |
| #8484, #10072 | Skip the ReAct extract step | PR #10122 is open, and ReAct at the pin already uses `submit` |

No task is invented: each comes from a real open issue. The review's other candidates (#8852, #8885, #9010) are used.

## evaluate-latency

**Source:** #8852, "Latency report as part of Evaluate class".

Every evaluation now reports how long its examples took, so people can weigh accuracy against speed. The runner records each item's duration, including failed items and the run that counted when a slow item was resubmitted.

**Contract:** a frozen dataclass `dspy.evaluate.LatencyReport` with `per_example`, `count`, `failed`, `mean`, `p50`, `p90`, `p99`, `max` and `total_s`, plus `from_durations(durations, failed_indices=(), total_s=0.0)` and `to_dict()`. Percentiles are nearest-rank. `EvaluationResult.latency` holds the report, and `ParallelExecutor.item_durations` holds the raw durations.

**Reference (80 lines):** `dspy/evaluate/evaluate.py` 68, `dspy/utils/parallelizer.py` 9, `dspy/evaluate/__init__.py` 3.

**Hidden tests (16):** exact percentiles; failed and missing entries left out of the statistics; devset order with 1 and 3 threads; metric time included; total wall time; failures counted and timed; waiting time excluded; durations reset per run; the kept run of a straggler.

**Probe:** clean.

**Doubts:** an entry covers program and metric together, so a metric that calls an LM counts as latency. I chose this because only the runner knows which run of a straggler counted; the prompt says so. The issue's caveat about provider-side caching is not addressed. Timing assertions are lower bounds only.

## evaluate-partial

**Source:** #8559, "is it possible to check partial output if an evaluator is interrupted?"

Ctrl-C at example 900 of 1,000, or hitting `max_errors`, currently raises and loses everything already paid for. With the new option, the evaluation returns the score and rows so far and still writes its CSV and JSON.

**Contract:** `Evaluate(partial_results=False)` and `Evaluate.__call__(partial_results=None)`. `EvaluationResult` gains read-only `interrupted`, `completed` and `total`.

**Reference (149 lines):** `dspy/evaluate/evaluate.py` 124, `dspy/utils/parallelizer.py` 23, `dspy/utils/exceptions.py` 2.

**Hidden tests (12):** a sequential interrupt; a real `SIGINT` during a threaded run, where workers finishing afterwards must not change the result; `max_errors` on both paths; the default still raising; the call argument overriding the constructor; failure rows; zero rows; other exceptions propagating; saved files; complete runs.

**Probe:** guessable. Only the plain words `interrupted`, `completed` and `total` match. The model's own design used `allow_partial`, not `partial_results`. Accepted.

**Doubts:** about 70 of the 149 lines are the existing display and save code moved into a helper, which `git diff` counts twice, so the new code is near the size floor. The move is only there so that the reference patches apply in any order; an agent need not do it. The `SIGINT` test relies on tests running on the main thread, as the repo's own test does. On the threaded `max_errors` path, which rows exist depends on timing, so that test checks only that each row is right. The reference waits for the failures it counted, and in 400 stressed runs it never lost a failure row.

## parallel-rate-limit

**Source:** #1795, "RateLimit configuration" (related: #2048, "Rate Limiting"). #1795 is an old, unlabelled question from 2024, not a labelled feature request.

`num_threads` limits how many tasks run at once, but not how fast they start, so large runs hit provider limits. This adds a limit on task starts per second, which runs on one account can share.

**Contract:** `dspy.utils.parallelizer.RateLimiter(per_second)` with `acquire(cancel=None) -> bool`. `rate_limit` is accepted by `ParallelExecutor`, `dspy.Parallel`, `dspy.Evaluate`, `Evaluate.__call__` and `Parallel.forward`. Grants are spaced, with no bursts after idle time. Cancelled waiters do not start, and waiting does not count towards the straggler timeout.

**Reference (65 lines):** `dspy/utils/parallelizer.py` 41, `dspy/predict/parallel.py` 14, `dspy/evaluate/evaluate.py` 10.

**Hidden tests (14):** spacing across threads; no saved-up bursts; cancellation during a wait; both executor paths; a shared limiter; waiters not starting after cancellation; waiting not counting as straggling; a resubmitted straggler taking a grant; the arguments on `Parallel` and `Evaluate`.

**Probe:** guessable (`RateLimiter`, `acquire`). These are simply the obvious names. The model's design differs: a token bucket with a burst setting. Accepted.

**How the task narrows the issue:** #1795 asks for a limit on requests or tokens per second. This task limits task starts per second in the parallel runner and does not count the LM calls a task makes, because the LM layer is still moving at this pin. The prompt says so.

**Doubts:** it is the smallest task.

## stream-adapter-protocol

**Source:** #8885, "Generic Streaming Adapters".

`StreamListener` only streams for adapters named exactly `ChatAdapter`, `JSONAdapter` or `XMLAdapter`. The markers move onto the adapters, so subclasses inherit streaming and a new wire format only has to declare its markers.

**Contract:** a frozen dataclass `dspy.adapters.base.StreamMarkers` with `start_identifier`, `end_identifier`, `start_indicator`, `end_pattern_prefixes` and `end_pattern_contains`. `Adapter.stream_markers(field_name)` returns `None` by default, which gives the existing "Unsupported adapter for streaming" error.

**Reference (138 lines):** `dspy/streaming/streaming_listener.py` 87, `dspy/adapters/base.py` 22, `dspy/adapters/chat_adapter.py` 10, `dspy/adapters/json_adapter.py` 10, `dspy/adapters/xml_adapter.py` 9.

**Hidden tests (11):** the built-in markers; subclasses of all three built-in adapters; custom formats, both derived from `ChatAdapter` and from the base `Adapter`; markers split across chunks; the right field among several; refusal by class name.

**Probe:** clean. The model designed a similar protocol under different names (`get_field_delimiters`).

**Accepted overlap with open PRs:** subclass inheritance overlaps open PR #10097 in effect, because that PR walks the class hierarchy over the old table. Open draft #10649 touches the same file. Neither lets an adapter declare its markers, and the hidden tests do not use `BAMLAdapter`.

**Accepted prompt constraint:** the prompt names the private method `_could_form_end_identifier`, because existing tests call it directly with adapter class names and must stay as they are. This leaks a small implementation constraint, but the existing suite cannot stay green without it. I found it when my first reference broke those tests.

## stream-cancel

**Source:** #9010, "Stream cancellation".

A client disconnects or a user presses stop, and the server wants to stop reading tokens at once. The object a streamified program returns gains `cancel()`, which works from any thread or task. The consumer's loop ends cleanly, and a field that was cut short is marked as such.

**Contract:** the returned object has `cancel() -> bool` and a `cancelled` property, and still iterates and closes as before. `StreamResponse` gains `cancelled: bool = False`, added last. Calling `cancel()` before iterating means the LM is never called. The wrapper can be called again afterwards.

**Reference (172 lines):** `dspy/streaming/streamify.py` 160, `dspy/streaming/streaming_listener.py` 10, `dspy/streaming/messages.py` 2. The LM layer is not touched.

**Hidden tests (16):** cancelling inside the loop and from another thread, on sync and async streams; an async program's `finally` running; the final cut-short chunk; a field not yet started; calling again with both kinds of listener; cancelling before iterating; a second cancel; cancelling after the end; program errors; `streaming_response`.

**Probe:** guessable (`cancel`, `cancelled`). These are simply the obvious names. The model's design uses a separate token object. Accepted.

**Nearest related work:** open PRs #10388 and #10407, which are the closest to this feature. #10388 stops `aclose()` raising on a partly read async stream (issue #10380). #10407 stops an abandoned sync stream's producer from reading on (issue #10406). Both fix what happens when the consumer stops reading. This task adds what they do not: an explicit `cancel()` callable from another thread or task while the consumer waits, a `cancelled` state, and a chunk marking a field as cut short. So the feature counts as novel.

**Doubts:**
- This is the hardest task, with one real hazard. A sync program's worker thread that is sending a chunk as the event loop closes never returns, and because it is not a daemon thread it stops the process from exiting. I measured this at about 1.4% of cancels (1 in 73 in the run that hit it) before fixing it. The reference closes the stream and waits up to a second for the worker, and 250 further stressed cancels were clean.
- The hidden tests cancel only while the engine double is between chunks, so a correct solution without that wait still passes, and a wrong one fails rather than hangs. The prompt does not mention the hazard.
- The reference supports asyncio only, because it calls `asyncio.get_running_loop`.

## tool-approval

**Source:** #8730, "Human In the Loop for Tools call".

Mark a tool as needing approval and give `dspy.ReAct` a function that decides. A denial goes back to the model as the tool's error result, and an approval may correct the arguments.

**Contract:** `dspy.Tool(requires_approval=False)`. `ToolApprovalRequest` and `ToolApprovalDecision` are in `dspy/adapters/types/tool.py`. `dspy.ReAct(approve_tool=None)` takes a function returning a bool or a decision. Denials use the exact strings `Tool call denied: <reason>` and `Tool call denied.`

**Reference (95 lines):** `dspy/predict/react.py` 63, `dspy/adapters/types/tool.py` 32.

**Hidden tests (13):** the flag and direct calls; the constructor refusing a guarded tool with no approver; what the approver sees; other tools and `submit` not asked about; denial with and without a reason; corrected arguments with the history keeping the original; an approver that raises; order within one turn; async approvers and tools; a coroutine approver refused in a sync call.

**Probe:** clean. Only `requires_approval` matches.

**Doubts:** the issue has no spec, so the API is my design. The two exact denial strings are stated in the prompt.

## fs-tools

**Source:** #9170, "Need for Filesystem and Shell Tools in Utils".

A ready-made set of agent tools for finding, searching, reading and writing files and running allow-listed commands, all confined to one directory. A model cannot escape through `..`, absolute paths or symlinks.

**Contract:** `dspy.utils.make_file_tools(root, *, allow_write=False, commands=(), timeout=10.0, max_output_chars=20_000)` and `FileToolError`, in the new module `dspy/utils/file_tools.py`. The tools are `glob_search`, `grep_search`, `read_file`, `write_to_file` and `run_command`.

**Reference (169 lines):** `dspy/utils/file_tools.py` 166, `dspy/utils/__init__.py` 3.

**Hidden tests (21):** which tools are returned; `glob_search` order and ties; `grep_search` modes, filters, binary files, bad input and timeout; `read_file` slicing, errors and truncation; every escape route, including symlinks and bare command words; `write_to_file`; `run_command` allow-list, shell operators, path arguments, exit status and timeout; use from a real `ReAct` agent.

**Probe:** clean. Only `run_command` matches.

**Doubts:** it is nearly all one new file, so it has little to collide with, and it is the task most likely to be easy. The issue's `global_search` is renamed `glob_search`. The `grep_search` timeout is checked between lines, so it cannot interrupt one catastrophic regular expression. The command path rule is a heuristic: it checks words that look like paths or name something in the root, but a command's own options can still reach further.

## settings-json

**Source:** #9164, "Implement safe save / load methods for DSpy module and DSpy settings".

`dspy.settings.save` writes cloudpickle, and loading it can run code. A path ending in `.json` now writes safe JSON instead: plain values, the LM's state without its API key, and the built-in adapters by name. Anything else is left out with a warning. On load, an LM's endpoint settings are dropped unless the caller says the file is trusted.

**Contract:** the existing `Settings.save` and `Settings.load`, chosen by suffix. `Settings.load` gains `allow_unsafe_lm_state=False`, with the same name and meaning as on `Module.load`. There is no other new public name. A file naming another LM class or another adapter raises `ValueError`. `api_base`, `base_url` and `model_list` are dropped on load, with a warning, unless that flag is set.

**Reference (98 lines):** `dspy/utils/saving.py` 74, `dspy/dsp/utils/settings.py` 24.

**Hidden tests (16):** plain and nested values; suffix case and `str` paths; the LM round trip with no key in the file; adapters; `dspy.configure(**loaded)`; values left out with one warning; `exclude_keys`; `modules_to_serialize`; no pickle used; the pickle path unchanged; hostile files; malformed files; endpoint keys dropped with a warning; trusted files keeping them.

**Probe:** clean, rerun after the contract gained `allow_unsafe_lm_state`. Only `save` and `load` match, which already exist at the pin. The model's own design used other names (`save_settings`, `load_settings`), though it does handle endpoint keys.

**Doubts:** merged PRs #9165 and #9215 added the pickle methods, which leaves only the issue's "safe" half open, and the task covers settings only, not modules. A settings file that already ends in `.json` and holds pickle stops loading; no test at the pin does this.

**Found and fixed before the freeze:** the first version of the contract and reference restored every LM key in the file. Loading a file edited to set `api_base` kept that endpoint, so a hostile file could send LM calls, and whatever key the environment supplies, to another server. `Module.load` at the pin drops such keys by default, so the task's "safe" was weaker than the repo's own rule. The prompt now states that rule and the reference reuses the repo's own `_sanitize_lm_state`. Two hidden tests cover it, and with the sanitizer removed the first of them fails on `api_base`. No full validation had run on the earlier version.

## Overlap

| File | Tasks | Pairs |
|---|---|---|
| `dspy/evaluate/evaluate.py` | evaluate-latency, evaluate-partial, parallel-rate-limit | 3 |
| `dspy/utils/parallelizer.py` | the same three | 3 |
| `dspy/streaming/streaming_listener.py` | stream-adapter-protocol, stream-cancel | 1 |

- **Pairs:** 24 of the 28 pairs share no source file, and 19 of those have no import edge either.
- **Independent tasks:** tool-approval, fs-tools and settings-json share no file with any other task.
- **Listed hubs:** `repo.json` lists `evaluate.py`, `parallelizer.py` and `streaming_listener.py`. `dspy/dsp/utils/settings.py` is no longer listed as a hub, because only settings-json edits it; it stays in `universal_imports`.

**Amdahl ceiling** (4 agents, the 223.7 s median gate run as the landing time, uniform task times; per-task minutes are estimates until a calibration run):

| Agent minutes per task | Serial (min) | Parallel (min) | Speedup | With no lease conflicts |
|---|---|---|---|---|
| 5 | 69.8 | 34.8 | 2.00x | 2.00x |
| 10 | 109.8 | 42.4 | 2.59x | 2.76x |
| 20 | 189.8 | 71.2 | 2.67x | 3.24x |

At 5 minutes per task the landing lane sets the limit, not the leases. The lease conflicts only start to cost at 10 minutes or more. The full graph, including the affine and linear weightings, is in `bench/workloads/dspy/overlap.txt`.

## Memorisation probe

Same model, no repo, no tools. Transcripts are in `docs/proof/memorisation-dspy/`. There are 5 clean and 3 guessable, and none is memorised. In every guessable case the names are plain words, and the model's design differs from the contract.

## If calibration shows the set is too easy

One enlargement per task, lightest tasks first. Nothing here is built. Line counts are estimates of the whole reference after the change, all under 400. None adds a file another task edits, so the overlap graph stays as it is and tasks simply take longer.

I keyword-searched open and closed PRs for each one and found no implementation. Repeat the search before building any of them. This check ruled out my first idea for settings-json, safe module serialization, which closed PR #9333 already tried.

| Task | Now | About | Enlargement |
|---|---|---|---|
| fs-tools | 169 | 300 | `respect_gitignore=True` for `glob_search` and `grep_search`, reading the root's and nested `.gitignore` files, with negation, directory-only and anchored patterns. |
| tool-approval | 95 | 280 | Pause and resume. An approver can defer a call, so ReAct raises `ToolApprovalPending` carrying the history and the waiting calls. A later call takes the decisions and continues without asking the model again, in sync and async. |
| settings-json | 98 | 240 | `Settings.load(path, allowed_classes=[...])`: classes the caller names may be restored from their `dump_state` and `load_state`, including callbacks and adapters beyond the built-in three. Any other class in the file is still refused. |
| parallel-rate-limit | 65 | 190 | Adaptive backoff. When a task raises `dspy.LMRateLimitError`, the shared limiter halves its rate down to a floor, then recovers step by step after successes. |
| evaluate-latency | 80 | 190 | Report LM time apart from program and metric time per example, through the existing `on_lm_start` and `on_lm_end` callbacks. It must attribute calls correctly across threads and resubmitted stragglers, which removes this task's doubt about metrics that call an LM. |
| evaluate-partial | 149 | 280 | `Evaluate(checkpoint_path=...)`: append each finished row to a JSONL file as it finishes, and on a rerun skip the examples already there, refusing a file from a different devset. |
| stream-cancel | 172 | 270 | `streamify(..., timeout=, idle_timeout=)`, which cancel a stream when it runs too long or goes quiet, with `cancel(reason=None)` and a `cancel_reason` property reporting why it stopped. |
| stream-adapter-protocol | 138 | 370 | Finish the issue's second step: move the JSON and XML end-of-field parsing out of the listener into the adapters, behind one per-field parser interface, so the listener has no `isinstance` checks on adapters left. Most of the added lines are moved code, which `git diff` counts twice. |
