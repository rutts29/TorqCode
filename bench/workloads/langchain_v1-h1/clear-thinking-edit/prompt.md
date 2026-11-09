# Clear old reasoning from the context

Reasoning models write long thinking blocks on every turn, and the agent sends all of them back to the model on every later call. In a long tool loop the old reasoning soon outweighs the tool results. `ContextEditingMiddleware` can already clear old tool results with `ClearToolUsesEdit`, but it has no way to drop reasoning that the model no longer needs.

Add a second edit strategy that strips reasoning from older AI messages once the context grows past a threshold, and keeps it on the most recent ones.

```python
from langchain.agents.middleware import ClearThinkingEdit, ContextEditingMiddleware

agent = create_agent(
    model,
    tools,
    middleware=[ContextEditingMiddleware(edits=[ClearThinkingEdit(trigger=50_000, keep=1)])],
)
```

## What to build

`ClearThinkingEdit` in `langchain/agents/middleware/context_editing.py`, next to `ClearToolUsesEdit`, listed in that module's `__all__` and exported from `langchain.agents.middleware`. `ContextEditingMiddleware` itself needs no change: it already applies any `ContextEdit`. As with the existing edit, the model sees the edited messages, and the agent's state keeps the originals.

## Interface the acceptance tests rely on

```python
@dataclass(slots=True)
class ClearThinkingEdit(ContextEdit):
    trigger: int = 100_000
    keep: int = 1

    def apply(self, messages: list[AnyMessage], *, count_tokens: TokenCounter) -> None: ...
```

- A negative `keep` raises `ValueError` when the edit is constructed.
- `apply` edits `messages` in place, like `ClearToolUsesEdit.apply`. It does nothing when `count_tokens(messages)` is not greater than `trigger`.
- Otherwise it clears reasoning from every `AIMessage` except the last `keep` `AIMessage`s in the list. With `keep=0` it clears all of them.

Clearing reasoning from an `AIMessage` means:

- When `content` is a list, every block that is a `dict` whose `"type"` is `"reasoning"`, `"thinking"` or `"redacted_thinking"` is removed. Every other block (text, tool use, plain strings) stays, in order. If no block is left, `content` becomes the empty string `""`.
- The keys `"reasoning_content"` and `"reasoning"` are removed from `additional_kwargs`. Other keys stay.
- If anything was removed, the message is replaced in the list by a copy that keeps its `id`, `tool_calls` and other fields, and whose `response_metadata["context_editing"]` has `"cleared_thinking": True`. Keys already in `response_metadata`, and keys already inside `response_metadata["context_editing"]` (such as the ones `ClearToolUsesEdit` writes), are kept.
- If nothing was removed (a message with no reasoning), the message is left exactly as it was, with no marker. String `content` is never changed.

Other message types are never touched.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
