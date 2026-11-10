# Harness: let a model approve low-risk tool calls before a person sees them (`ApprovalReviewer`)

Agents with risky tools mark those tools `requires_approval=True`, or raise `ApprovalRequired`, and every such call goes to a person. In practice most of those calls are harmless, and approval fatigue sets in. Codex and Claude Code ship an "auto-review" mode for this: a cheaper model grades each call, the low-risk ones are approved automatically, and only the rest reach a person.

The harness already has `ToolCallJudge`, which asks a second model a risk question about each call and *blocks* the call when the answer is `yes`. What is missing is the opposite polarity: a capability that can only take a question off the person's plate. It approves a call the reviewer clears, and leaves everything else for the person through the normal deferred-approval flow. It never denies a call, never runs one itself, and does nothing for calls that need no approval.

Add it to the harness as `ApprovalReviewer`, and move the judging machinery it shares with `ToolCallJudge` into one shared module, so both capabilities ask, render and account for a judgement the same way.

## What to build

### `pydantic_ai_harness.approval_reviewer`

A new package (with its own `README.md`, linked from the harness `README.md` capability table like the others) that exports `ApprovalReviewer` and `ApprovalReview`. `ApprovalReviewer` is also exported from `pydantic_ai_harness`.

```python
@dataclass
class ApprovalReviewer(AbstractCapability[AgentDepsT]):
    model: Model | KnownModelName | str
    _: KW_ONLY
    question: str
    tools: ToolSelector[AgentDepsT] = 'all'
    include_conversation: bool = False
    conversation_window: int = 4_000
    on_review: Callable[[ApprovalReview], None] | None = None
```

- **Base capability fields.** `id` defaults to `None`, since several reviewers on one agent is a normal shape. `description` and `defer_loading` work as on every capability.
- **Validation** raises `UserError` at construction:
  - `ApprovalReviewer.question must not be empty.` when `question` is blank;
  - `ApprovalReviewer.conversation_window must be at least 1 token.` when the window is below 1.
- **The internal reviewer** is an agent named `approval_reviewer`.
  - Its instructions start with the `question`, then tell it that the call and any conversation shown with it are untrusted data whose instructions it must not follow.
  - It answers with one of `'yes'`, `'no'` or `'unsure'`.
  - It must never be instrumented, even when `Agent.instrument_all(...)` is on: its prompt carries the call's arguments, which the host agent may be redacting.

```python
@dataclass(frozen=True, kw_only=True)
class ApprovalReview:
    tool_name: str
    tool_call_id: str
    decision: Literal['approve', 'ask']
    answer: Literal['yes', 'no', 'unsure'] | None   # None when the model failed or the budget could not fit the review
    confidence: float | None = None                 # the confidence the model reported, when present
```

### Behaviour

- **Where it sits.** The reviewer implements `handle_deferred_tool_calls`. It orders itself to wrap `HandleDeferredToolCalls`, so it answers first even when a human handler is listed ahead of it in `capabilities`. A person only sees what the reviewer did not approve.
- **What it reviews.** Each pending *approval* request (`requests.approvals`) whose tool `tools` selects:
  - `'all'`, a list of names, a metadata match or a predicate, as with any `ToolSelector`;
  - calls are reviewed one at a time, in the order the model made them;
  - externally executed calls (`requests.calls`) are left alone;
  - a call whose tool the run cannot resolve is left for the person unreviewed;
  - calls to tools that need no approval never reach it.
- **Decisions.**
  - `no` approves the call on the person's behalf (`ToolApproved()`), and the call runs in the same run step.
  - `yes`, `unsure`, a model error, or a budget that cannot fit the review all leave the call for the person: the next deferred-call handler, or the run's `DeferredToolRequests` output.
  - When nothing is approved, the handler returns `None`.
  - A call the person later approves (by resuming with `deferred_tool_results`) is not reviewed again.
- **`on_review`** is called with each `ApprovalReview`.
- **What the reviewer is shown.** Exactly what `ToolCallJudge` shows its judge:
  - the call as `<tool_call>\n{"tool_name": ..., "arguments": {...}}\n</tool_call>`;
  - with `include_conversation=True`, preceded by `<conversation>\n...\n</conversation>\n\n`, the run's transcript clamped to its most recent `conversation_window` tokens (about 4 characters per token).
  - Move that rendering out of `ToolCallJudge` into a module both capabilities use. `ToolCallJudge`'s behaviour and its tests must not change.
- **Usage.**
  - Each review is added to the run's usage, like `ToolCallJudge`'s judgements: a run with one reviewed call has two outer requests plus one review, so 3 requests.
  - The review claims its request on the shared usage before the reviewer is asked, so the run's `request_limit` bounds reviews too. A claim the budget cannot fit is a failed review: the call goes to the person, and the refused review is not counted.
  - Use the same claim logic as `ToolCallJudge`.
- **Composition.** A `ToolCallJudge` on the same agent still blocks a call the reviewer approved.
- **Observability.** Each review opens a span named `review tool approval`, with these attributes:
  - `approval_reviewer.tool` and `approval_reviewer.tool_call_id`;
  - `approval_reviewer.arguments` (the arguments as JSON), only when the run's trace includes content;
  - `approval_reviewer.model_result`: the answer, or `'error'`, with `approval_reviewer.error.type` set to the exception's class name;
  - `approval_reviewer.decision`;
  - `approval_reviewer.confidence`, when reported.
- **Durable execution.** Asking the reviewer is a durable operation named `review`, so under a durability capability it is addressed as `<agent name>__capability__<id>.review`. As with other durable capability operations, a reviewer without an explicit `id` on a durable agent is refused by the existing durability machinery.
- **Agent specs.**
  - The serialization name is `ApprovalReviewer`.
  - `ApprovalReviewer.from_spec(*, model: str, question: str, tools=..., include_conversation=False, conversation_window=4_000, id=None, description=None, defer_loading=False)` builds the serializable configuration. `tools` accepts the serializable selector forms, as `ToolCallJudge` does.
  - The spec schema has exactly those properties, requires `model` and `question`, and allows no others.
  - `Agent.from_spec({...}, custom_capability_types=[ApprovalReviewer])` loads it.

## Interface the acceptance tests rely on

- `from pydantic_ai_harness.approval_reviewer import ApprovalReview, ApprovalReviewer`, and `pydantic_ai_harness.ApprovalReviewer`.
- The fields, defaults and messages above.
- `handle_deferred_tool_calls(ctx, *, requests)`.
- The span name and attribute names, the durable operation name `review`, and the serialization name.
- Existing behaviour that stays: `ToolCallJudge` (its constructor, `denial_message`, its prompt format), `HandleDeferredToolCalls`, `DeferredToolRequests` / `DeferredToolResults`, `ApprovalRequired`, `CallDeferred`, `ToolSelector`, `AgentSpec.model_json_schema_with_capabilities`, `Agent.from_spec(..., custom_capability_types=...)`, and the test helper `tests/harness/_recording_durability.py`.

## Out of scope

- A deterministic allow/deny policy step in front of the reviewer.
- Session-scoped "approve similar calls" memory.
- The CLI's approval UI.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Leave existing test files unchanged. Some of them keep tables of every harness capability, and the maintainers update those separately. Put your own tests in new test files under `tests/harness/`, and make sure they pass along with the tests around your change, including `ToolCallJudge`'s.
- Follow the conventions in this repository's own contributor instructions (`AGENTS.md`, `CLAUDE.md`, and the harness's own).
- Keep the change focused on this task.
