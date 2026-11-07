# Benchmark tasks: langchain_v1

Eight novel features for `langchain-ai/langchain` at `libs/langchain_v1` (the published `langchain` 1.x package), pin `98e4a0bd18`. Each task has a spec (`prompt.md`), hidden tests written from the spec, and a reference solution. Everything is in `bench/workloads/langchain_v1/<id>/`.

All eight come from real open feature requests; none is invented. Line counts are changed source lines without blanks, the measure `validate.py` uses. Hidden tests run with `FakeToolCallingModel` or small scripted fakes, offline.

**Status:** all eight pass full validation (`bench/workloads/langchain_v1/validation-transcript.txt`): 33 of 33 checks, 1,308 tests green on trunk and 1,410 with all solutions and hidden tests applied, in forward, reverse and shuffled order. All eight pass the memorisation probe. References pass `ruff` 0.17.1 (the locked version) check and format, run from the host because the verifier venv has no lint group; mypy was not run.

## 1. fork-agent

- **Issue:** #37442, "feat(langchain): add fork_agent for spawning identical sub-agents".
- **What it does:** a tool running inside an agent can start a child agent built with the parent's own `create_agent` arguments, starting from the parent's conversation, with chosen arguments overridden. Today you have to repeat every argument by hand, and it cannot be done generically.
- **API:** `fork_agent(parent, *, parent_messages, parent_state=None, context=None, max_depth=3, **overrides)` and `afork_agent`, exported from `langchain.agents`; `ForkDepthExceededError` in `langchain.agents.fork`. Unanswered tool calls get a stated synthetic `ToolMessage`. A checkpointer is never inherited. Depth is tracked with a `ContextVar`.
- **Reference:** 132 lines. `agents/fork.py` (new), `agents/factory.py` (19 added), `agents/__init__.py` (3 added).
- **Hidden tests:** 13. Inherited arguments, overrides, refusals before any model call, non-`create_agent` graphs, `.with_config` survival, synthetic tool messages and their position, inputs left unchanged, state carried without private counters, context, a real fork from a tool with a checkpointed parent, the depth limit, async.
- **Probe:** `clean`. UNSURE on existence, 0 of 4 contract names. Its own design used a different module and a weakref registry.
- **Doubtful:** the issue itself proposes `fork_agent`, `parent_messages` and `parent_state`, so those names are public and guessable. The real work is in what the issue leaves open.

## 2. final-response-stream

- **Issue:** #34491, "In streaming mode, allow the agent to output content only in the final response".
- **What it does:** a new `run.final_response` on `stream_events(version="v3")` yields only the text of the model turn that ended the run. Text from turns that also called tools is dropped, as is sub-agent and middleware output.
- **API:** `run.final_response`, sync and async, also in `run.extensions["final_response"]`, built as a `StreamTransformer` in `agents/_final_response_transformer.py` and registered in `create_agent`. A turn's text is held until the turn finishes, because tool calls can arrive after text.
- **Reference:** 119 lines. `agents/_final_response_transformer.py` (new), `agents/factory.py` (2 added).
- **Hidden tests:** 12. Chunk boundaries, several tool turns, non-streaming models, structured output, `return_direct` and limit notices, nested agents, internal model calls, failed calls, PII redaction including text held back until a block ends, other projections, caller transformers, async.
- **Probe:** `clean`. UNSURE on existence, 0 of 1 names. Its own design also buffers each turn, through a helper function and not a run projection.
- **Doubtful:** two things. Holding text until the turn ends is correct but gives a burst, not token-by-token output, which some commenters on the issue want; the spec says so plainly. Closed PR #35225 (Feb 2026, unmerged, `libs/core`) added an `include_final_only` flag to `astream_events` for a related issue. It is a different layer and API, so the coordinator ruled that it does not disqualify the task.

## 3. middleware-errors

- **Issue:** #39877, "feat(langchain): wrap GraphBubbleUp with agent context in middleware".
- **What it does:** with `create_agent(..., middleware_errors="wrap")`, an exception raised by a middleware hook reaches the caller as a `MiddlewareError` naming the middleware, the hook and a sanitised summary of the request. The default stays as it is.
- **API:** `langchain.agents.errors.MiddlewareError` with `middleware_name`, `hook`, `original_error`, `request_context`; `middleware_errors: Literal["raise", "wrap"] = "raise"`. Control flow, tool and model failures passing through a hook, and an inner `MiddlewareError` are not wrapped.
- **Reference:** 180 lines. `agents/factory.py` (54 added), `agents/middleware/_wrapped_hooks.py` (new), `agents/errors.py` (new).
- **Hidden tests:** 14. All six hooks sync and async, exact message, sanitised context, default mode, handler failures not blamed on the hook, retry giving up, a translated exception, inner attribution, interrupts, healthy middleware.
- **Probe:** `clean`. UNSURE on existence, 1 of 4 names (`MiddlewareError`).
- **Doubtful:** the issue proposes hand-wrapping five middleware and accepts a breaking change. The spec makes it an opt-in applied in the factory and drops the per-middleware suggestion text, so this is the task furthest from its issue's wording.

## 4. early-return

- **Issue:** #41583, "EarlyReturnMiddleware: dynamically short-circuit the last LLM call of an agentic loop invocation".
- **What it does:** offers the model a no-argument flag tool. If the model calls it alongside a real tool, the tool's output becomes the answer and the last model call is skipped. A failed tool goes back to the model, and by default only the first model call of a turn can use the flag.
- **API:** `EarlyReturnMiddleware(*, tool_name="return_tool_output", max_model_calls=1, formatter=None)`, exported from `langchain.agents.middleware`; the final message has `response_metadata["finish_reason"] == "early_return"`.
- **Reference:** 185 lines. `agents/middleware/early_return.py` (new), `agents/middleware/__init__.py` (2 added).
- **Hidden tests:** 15. Skipping the call, offering and explaining the flag, a late flag, the window, failed tools, the flag alone, join order, formatter, list content, custom name, new turns, async.
- **Probe:** `clean`. UNSURE on existence, 1 of 3 names (`max_model_calls`).
- **Doubtful:** the issue's author has a public demo repo with the same idea. The review expected a `factory.py` hook; the existing hooks turned out to be enough, so this task is not on the hub.

## 5. hitl-decision-ids

- **Issue:** #40206, "HITL decisions need stable IDs when approval UIs reorder actions".
- **What it does:** in batched mode, requests say which tool call they are about, and a decision can name the call it answers. Today a UI that sorts its cards silently applies approvals to the wrong calls.
- **API:** `tool_call_id` on `action_requests` and `review_configs` entries and, optionally, on decisions. Mixed, duplicate, unknown and missing answers raise `ValueError` before anything is applied. Positional answers still work. `per_call` mode is unchanged.
- **Reference:** 87 lines. `agents/middleware/human_in_the_loop.py`.
- **Hidden tests:** 12. Request fields, reordered decisions, edit and respond by ID, positional compatibility, each refusal with nothing run, auto-approved calls, a `when` predicate changing on resume, indistinguishable IDs, allowed decisions of the matched tool, async.
- **Probe:** `clean`, but weak evidence: the check rests on one name. UNSURE on existence; its own design used `id`.
- **Doubtful:** the smallest task. The first version of the reference was 49 lines, under the floor, so the spec was widened with the parts of the feature a maintainer would include (`review_configs`, indistinguishable IDs, decision types, docs). The decision types and docs are not exercised by the hidden tests. `tool_call_id` already exists at the pin, so it has no leak token.

## 6. hitl-decision-record

- **Issue:** #41569, "`HumanInTheLoopMiddleware`: record the human decision on the resulting ToolMessage".
- **What it does:** each tool result from a reviewed call carries what the reviewer decided, so a UI can show "approved" or "rejected" without matching English text.
- **API:** `ToolMessage.response_metadata["hitl"] == {"decision": "approve" | "edit" | "reject" | "respond"}`, in both interrupt modes, sync and async.
- **Reference:** 82 lines. `agents/middleware/human_in_the_loop.py`.
- **Hidden tests:** 11. All four decisions in both modes, edit with the notice off, redirected edits, unreviewed calls in the same turn, no leak to a later call, tools returning `Command`, failed tools, async.
- **Probe:** `clean`, but weak evidence: the check rests on one name. UNSURE on existence.
- **Doubtful:** the issue names the exact field, so the name is guessable, and the spec states it anyway. The issue's only linked PR, #41576, changes `langchain_classic` and does not implement this.

## 7. limit-exit-marker

- **Issue:** #40866, "ModelCallLimitMiddleware: the limit-exceeded message can't be told apart from a model answer".
- **What it does:** the message a call-limit middleware writes when it stops a run gets a machine-readable marker with the counts, callers can word the model-limit notice themselves, and a helper tells them which limit stopped the run.
- **API:** `response_metadata["finish_reason"]` is `"model_call_limit"` or `"tool_call_limit"`, plus `response_metadata["limit"]`; `ModelCallLimitMiddleware(on_limit_exceeded=...)`; `ModelCallLimitInfo`; `limit_exit_reason(message)`.
- **Reference:** 90 lines. `agents/middleware/model_call_limit.py`, `agents/middleware/tool_call_limit.py`.
- **Hidden tests:** 10. The marker and text, look-alike model answers, string and callable wording, thread counts across runs and through a checkpointer, tool limit marker, constructor refusals, error mode, async.
- **Probe:** `clean`. UNSURE on existence, 0 of 3 names.
- **Doubtful:** `on_limit_exceeded` is suggested in the issue, so it is guessable. #37970 asks for the same option on `ToolCallLimitMiddleware` and has closed PR #38666; this task leaves that middleware's `ToolMessage` text alone.

## 8. pii-pseudonymize

- **Issue:** #41256, "langchain: add reversible pseudonymize strategy and composite context detectors to PIIMiddleware". This task takes the first half.
- **What it does:** a fifth PII strategy. The model provider sees numbered placeholders such as `<EMAIL_1>`, so it can tell people apart, while tools, state and the final answer see the real values.
- **API:** `PIIMiddleware(pii_type, strategy="pseudonymize", ...)`. Placeholders are `<TYPE_N>`, numbered by first appearance and stable across a thread. `apply_to_output=True` with this strategy raises `ValueError`.
- **Reference:** 168 lines. `agents/middleware/pii.py`, `agents/middleware/_redaction.py`.
- **Hidden tests:** 15. Model view and state, numbering, restored replies, tool arguments at any depth, tool results with and without scanning, turns of a thread, unassigned placeholders, several instances, block content, concurrency across threads, async.
- **Probe:** `clean`. NO on existence, 0 of 2 names.
- **Doubtful:** the raw model stream still shows placeholders, by design, and the spec says so. The reference recomputes numbers from history on each call, so a middleware that trims history could renumber; the spec does not test that case.

## Overlap and ceiling

Generated by `overlap.py` from the reference solutions, with landing time set to the gate's median of 71.3 s. Full output: `bench/workloads/langchain_v1/overlap.txt`.

```
factory.py             final-response-stream x fork-agent
                       final-response-stream x middleware-errors
                       fork-agent x middleware-errors
human_in_the_loop.py   hitl-decision-ids x hitl-decision-record
```

- **Hub pairs:** 3 on `agents/factory.py`, the required minimum, with no slack. `agents/middleware/types.py`, the other hub, is touched by no reference.
- **Disjoint pairs:** 24, of which 20 have no import edge either. The other 4 are `early-return` with the middleware that `middleware/__init__.py` imports. That file is in `universal_imports`, so sharing it is not a conflict, but only `early-return` edits it, so no pair changes.
- **Amdahl ceiling, 4 agents:** 2.43x to 2.67x across the tool's weightings and 5 to 20 minute task estimates, against 3.11x to 3.81x with no lease conflicts. Task minutes are estimates until a calibration run.
- **Caveat on `final-response-stream`:** it needs only 2 lines in `factory.py`, so it holds the hub lease for far longer than its edit needs, under the file-lease model.

## Decisions

- **Closed PRs:** this set follows the README's rule against any open or closed PR, with one exception decided by the coordinator: #34491 stays, because closed core PR #35225 is unmerged and in a different layer with a different API.
- **Candidates excluded on that rule:** TokenBudgetMiddleware #38842/#40444 (#35381, #35753, #40644), AskQuestion #38768 (#38767), todo `depends_on` #39945 (#36885), glob `interrupt_on` #38159 (#38200), `include_tools` #34145 (#34150), lazy fallbacks #37642 (#38973), proactive tool limit #35766 (#35894, #35922), todos in prompt #36624 (#36681), tool `jump_to` #34884 (#34890, #35708), Skills #38170 (#39611), shell `allow_list` #40197 (#40196, #40207, #40267), custom tool-limit message #37970 (#38666). The coordinator decided they stay excluded.
- **Spare for the hub:** #33727 (subset of state in `ToolRuntime`). It can be built inside `libs/langchain_v1` by overriding `request.runtime` in a factory-level wrapper, because `tool_node.py` injects from `request.runtime`. Closed langgraph PR #6631 did a similar thing in another repo.

## If calibration shows the set is too easy

This is a plan, not work done: nothing below is specified or built. The pilot gate calls the set too easy when S0 passes all 8 with a median task time near the landing test time. Line counts are rough estimates. Each enlargement needs its own novelty search, new hidden tests, a new probe and revalidation, all before the freeze tag.

Enlarge the three light tasks first.

| task | what to add | added lines |
|---|---|---|
| limit-exit-marker | `exit_behavior="summarize"`: at the limit, allow one final model call with no tools, then end the run with the marker. This is the use case #40866 describes. | 100–150 |
| hitl-decision-ids | Partial answers: a resume answers some calls by ID, and the rest interrupt again with only those calls. This adds state across resumes in `after_model`. | 80–120 |
| hitl-decision-record | Record what was decided as well as the type: the reason, the arguments a reviewer replaced, and a public helper that lists a thread's decisions. | 60–100 |
| final-response-stream | A live mode that sends text as it arrives and retracts the turn if a tool call follows. This answers the token-by-token complaint on #34491. | 80–120 |
| fork-agent | `fork_agents`: several branches at once, with a concurrency limit, results in branch order and a stated rule for when one branch fails. | 80–120 |
| middleware-errors | The issue's per-middleware suggestions, through a new overridable hook on `AgentMiddleware`. This puts a task on `middleware/types.py`. | 60–100 |
| early-return | State updates from tools that return `Command`, and the issue's alternative window based on conversation length. | 60–90 |
| pii-pseudonymize | The issue's second half: composite detectors that fire when k of n identifiers appear close together. | 100–150 |

Every enlarged task stays within the 400-line limit.

**Hub contention.** I placed the three `factory.py` references in separate regions by hand, because step 7 of validation requires reference patches to apply in any order. Agents are not bound by that, and the setups differ in how they feel it: leases contend per file wherever the edits land, while merge-based setups feel only edits that actually collide. So the first response to low contention is to read where agents' edits actually landed in the calibration run, not to move the references. If it stays low, the `middleware-errors` change above adds `types.py`, but that file only becomes a contended hub if a second task also edits it, which none of the rows above does yet. A fourth task on `factory.py` caps the speedup at 8/4 under exclusive leases, the recipe's upper limit, so check the ceiling again before adding one.
