# Harness: a `DetectLoops` capability that interrupts repeated-action loops

An autonomous agent can get stuck in a loop, and nothing stops it until its request, token or cost limit runs out. The common shapes:

- It calls the same tool with the same arguments, gets the same error, and tries again.
- It alternates between two actions without making progress.
- It keeps emitting nearly identical text while an output-validation retry keeps the run alive.

Every mature agent harness detects these loops (OpenHands' stuck detector, Goose's repetition inspector). The harness has nothing general. Users need a reusable guard that recognises these patterns and interrupts the loop before the run wastes its budget.

Add it to the harness as `DetectLoops`.

## What to build

### `pydantic_ai_harness.detect_loops`

A new package, with its own `README.md` linked from the harness `README.md` capability table like the others. It exports `DetectLoops`, `DetectedLoop`, `LoopDetectedError`, `LoopHandler` and `LoopPattern`. `DetectLoops` is also exported from `pydantic_ai_harness`.

```python
LoopPattern = Literal['repeated_call', 'repeated_result', 'alternating_calls', 'repeated_text']

@dataclass(frozen=True, kw_only=True)
class DetectedLoop:
    pattern: LoopPattern
    tool_names: tuple[str, ...]     # one for the call patterns, two for 'alternating_calls', none for 'repeated_text'
    count: int                      # calls for the call patterns, A-B cycles for 'alternating_calls', responses for 'repeated_text'
    window: int                     # how many recent tool calls (responses, for 'repeated_text') the detection looked at
    fingerprints: tuple[str, ...]   # stable hashes of what repeated (see below)
    message: str                    # the nudge text, and the LoopDetectedError message

class LoopDetectedError(AgentRunError):
    loop: DetectedLoop              # __init__(self, loop); str(error) == loop.message

LoopHandler = Callable[[RunContext[AgentDepsT], DetectedLoop], Awaitable[None] | None]

@dataclass(kw_only=True)
class DetectLoops(AbstractCapability[AgentDepsT]):
    window: int = 10
    repeated_call_threshold: int | None = 5
    repeated_result_threshold: int | None = 3
    alternating_calls_threshold: int | None = 3
    repeated_text_threshold: int | None = 3
    action: Literal['nudge', 'error'] | LoopHandler[AgentDepsT] = 'nudge'
```

### What is recorded

- **After each model response:**
  - its tool calls, in order, each with a fingerprint of its tool name and canonical arguments;
  - if it has no tool calls, its text, normalised by lower-casing and collapsing whitespace.
- **Every call counts**, including several calls in one response.
- **Canonical arguments.** Arguments given as a dict, or as JSON strings that parse to the same object (whatever the spacing or key order), are the same arguments.
- **Results.** Before the next model request, each call's result is read from the request that follows the response:
  - a fingerprint of the tool return's outcome, its structured content, and the identifiers of its files;
  - a retry the tool call ended in (`ModelRetry`) is that call's result, so the same retry message is the same result.
- **Matching results to calls.** A result is matched only to the call in the response just before it. Some models reuse tool-call ids across responses, so results are never matched further back.
- **Only the current run counts.**
  - State is fresh for each run: return a copy from `for_run`.
  - A run that continues an earlier conversation starts with nothing counted.
  - Compaction that later drops, rewrites or clears messages (`SlidingWindowCompaction`, `ClearToolResults`) doesn't change what was recorded.
- **Ordering.** `DetectLoops` runs outermost (`CapabilityOrdering(position='outermost')`), so it reads the newest results before other capabilities, such as compaction, rewrite them.
- **Skipped requests.** A model response produced by `SkipModelRequest` in another capability's `before_model_request` is not recorded.

### Detection

Before each model request, the steps recorded since the last reported loop are checked. The first pattern that matches, in this order, is reported:

1. **`'repeated_result'`.** One tool call (same tool, same arguments) returned the same result `repeated_result_threshold` times in a row among the last `window` tool calls, with no different result for that call in between. `count` is the streak, and `window` is the number of recent calls looked at. Message:

   ``Your last {count} calls to `{tool}` used the same arguments and returned the same result, so calling it again will not change the outcome. Change your approach, or explain what is blocking you.``

2. **`'alternating_calls'`.** The last `2 * alternating_calls_threshold` tool calls alternate between two different call fingerprints, A-B-A-B. `count` is the number of cycles, and `tool_names` holds both tools in order. Message, when both calls are to the same tool:

   ``You have alternated between two calls to `{tool}` with different arguments {count} times without making progress. Change your approach, or explain what is blocking you.``

   and when they are to different tools:

   ``You have alternated between the same calls to `{tool_a}` and `{tool_b}` {count} times without making progress. Change your approach, or explain what is blocking you.``

3. **`'repeated_call'`.** The most common call fingerprint among the last `window` tool calls occurs at least `repeated_call_threshold` times, even if its results change. Message:

   ``You have called `{tool}` with the same arguments {count} times in your last {window} tool calls, which is not making progress. Change your approach, or explain what is blocking you.``

4. **`'repeated_text'`.** The last `repeated_text_threshold` or more consecutive responses without tool calls have the same normalised text. `window` equals `count`. Message:

   ``Your last {count} responses had the same text and no tool calls, so repeating it will not change the outcome. Change your approach, or explain what is blocking you.``

Rules that apply to every pattern:

- A threshold of `None` turns that check off.
- In messages, a tool name is shown as the model sees identifiers: every character outside `[A-Za-z0-9_]` is replaced with `_` (`ns.read-file` becomes `ns_read_file`). `tool_names` keeps the real names.
- **Fingerprints** are short stable hex digests. They hide argument values and text in the clear:
  - one fingerprint for `'repeated_call'` and `'repeated_result'`;
  - two for `'alternating_calls'`;
  - for `'repeated_text'`, the digest of the normalised text.
- Once a loop is reported, the steps that formed it are not counted again. The same loop has to build up from scratch before it is reported a second time. For example, with the defaults, one call that fails the same way every time is reported after its 3rd and its 6th call.

### Actions

- **`'nudge'`** (the default) enqueues a `SystemPromptPart` whose content is the loop's `message` (`ctx.enqueue(...)`). The model sees it in the request about to be sent. The history before it is never rewritten, so each request's message prefix stays the same as the previous request's.
- **`'error'`** raises `LoopDetectedError(loop)`, which ends the run.
- **A `LoopHandler`** is called with the run context and the `DetectedLoop`, and awaited if it returns an awaitable. It may enqueue its own steering message, or raise to stop the run.

### Telemetry

Each detection records a span named `loop detected`, with these attributes:

- `detect_loops.pattern`, `detect_loops.count`, `detect_loops.window`;
- `detect_loops.action`: `'nudge'`, `'error'`, or `'handler'` for a callable;
- `detect_loops.tool_names`, a tuple;
- `detect_loops.fingerprints`, but only when the run's trace includes content, because a short argument such as a user id can be recovered from its hash.

### Validation

The constructor raises `ValueError`, with exactly these messages:

- ``f'`window` must be at least 2, got {window}.'``
- ``f'`{name}` must be at least 2 or `None`, got {threshold}.'``, for any threshold below 2.
- ``f'`{name}` needs {needed} tool calls, more than the {window} that `window` keeps, so it could never fire.'``, for a call threshold that can't fit the window. `needed` is the threshold itself, or `2 * alternating_calls_threshold` for the alternation check.

## Interface the acceptance tests rely on

- `from pydantic_ai_harness import DetectLoops`, and `from pydantic_ai_harness.detect_loops import DetectedLoop, LoopDetectedError`.
- The fields, defaults, pattern names, exact messages, span name and attribute names, and validation messages above.
- Existing behaviour that stays: `RunContext.enqueue`, `SystemPromptPart`, `ModelRetry`, `SkipModelRequest`, `ClearToolResults`, `SlidingWindowCompaction`, `InstrumentationSettings`, `ModelMessagesTypeAdapter`, and the test-suite marker `moves_cache_prefix(reason=...)`.

## Out of scope

- Restart-from-before-the-loop recovery.
- Context-window error loops.
- Persisting state across runs.
- The durable-execution test matrix: the capability must keep working in a plain run.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Leave existing test files unchanged. Some of them keep tables of every harness capability, and the maintainers update those separately. Put your own tests in new test files under `tests/harness/`, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions (`AGENTS.md`, `CLAUDE.md`, and the harness's own).
- Keep the change focused on this task.
