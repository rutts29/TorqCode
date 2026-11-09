# A bounded window over conversation history

A multi-turn program passes `dspy.History` into its signature, and the adapter renders every message of it into every request. Long conversations then grow the prompt without limit, until the request costs too much or no longer fits the context window, and users trim the list by hand, often cutting off the first turn that set the conversation up. Let a `History` say how much of itself to render: the most recent messages, plus optionally the first few, with a visible note where messages were left out. Keeping the kept prefix stable also keeps provider prompt caching effective.

```python
history = dspy.History(messages=[], max_messages=20, keep_first=2)
for question in questions:
    result = chat(question=question, history=history)
    history = history.add({"question": question, "answer": result.answer})
```

## What to build

`dspy.History` is in `dspy/adapters/types/history.py`. It is rendered by `Adapter.format_conversation_history` in `dspy/adapters/base.py`, which `ChatAdapter`, `JSONAdapter` and `XMLAdapter` share. A `History` without the new settings renders exactly as today.

## Interface the acceptance tests rely on

### `dspy.History`

```python
class History(pydantic.BaseModel):
    messages: list[dict[str, Any]]
    max_messages: int | None = None
    keep_first: int = 0
    max_chars: int | None = None

    def visible_messages(self) -> list[dict[str, Any]]: ...
    @property
    def omitted_count(self) -> int: ...
    def add(self, *messages: dict[str, Any]) -> "History": ...
```

- `max_messages` is `None` (no limit) or at least 1; `keep_first` is at least 0 and, when `max_messages` is set, not more than `max_messages`; `max_chars` is `None` (no limit) or at least 1. Anything else raises `ValueError` (pydantic's `ValidationError` is one) when the `History` is built.
- `visible_messages()` returns the messages to render, in their original order:
  1. With `max_messages` set and more than `max_messages` messages: the first `keep_first` messages followed by the last `max_messages - keep_first` messages. Otherwise all messages.
  2. Then, with `max_chars` set: while the total size of the selected messages is more than `max_chars`, drop the oldest selected message that is not one of the first `keep_first` messages, but never the newest message. A message's size is `len(json.dumps(message, ensure_ascii=False, default=str))`. So the result may still be larger than `max_chars`.
- `omitted_count` is `len(messages) - len(visible_messages())`.
- `add(*messages)` returns a new `History` with the messages appended and the same `max_messages`, `keep_first` and `max_chars`. The original is unchanged (a `History` stays frozen).
- `model_dump()` (in any mode) includes each of the three new fields only when it differs from its default, so a `History` without window settings dumps exactly as today. `History(**history.model_dump())` and `History.model_validate(history.model_dump())` give an equal `History`. A dictionary with only `messages`, as saved today, still loads.

### Rendering

`format_conversation_history` renders the messages of `visible_messages()` exactly as it renders history messages today. When `omitted_count` is not zero, it inserts one extra user message at the place of the gap, between the first `keep_first` messages and the rest (at the very start when `keep_first` is 0), whose text is exactly:

```
[<omitted_count> earlier messages of this conversation are omitted.]
```

for example `[7 earlier messages of this conversation are omitted.]`. Demos, the system message and the current request are unchanged.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
