# Reversible pseudonyms for PII

`PIIMiddleware` has four strategies and all of them are one-way. `redact` makes every email the same `[REDACTED_EMAIL]`, so a model asked to compare two students cannot tell them apart. `hash` keeps them distinct, but the model's answer then shows `<email_hash:3f9a1b2c>` to the teacher, and a tool that the model calls with that value looks up a digest instead of a real address.

Add a fifth strategy, where the model provider only ever sees numbered placeholders, and everything on our side of the model (tools, state, the final answer) sees the real values.

```python
agent = create_agent(model, [send_email], middleware=[PIIMiddleware("email", strategy="pseudonymize")])

# User: "Compare ann@school.org with bob@school.org"
# The model sees: "Compare <EMAIL_1> with <EMAIL_2>"
# The model calls send_email(to="<EMAIL_2>"); the tool receives to="bob@school.org".
# The model answers "<EMAIL_1> attends more often"; the user reads "ann@school.org attends more often".
```

## What to build

`strategy="pseudonymize"` in `langchain/agents/middleware/pii.py`, with whatever it needs in `langchain/agents/middleware/_redaction.py`. The other four strategies do not change.

The mapping has to work for concurrent runs through one middleware instance, so it must not live on the instance between calls.

## Interface the acceptance tests rely on

```python
PIIMiddleware(pii_type, strategy="pseudonymize", detector=..., apply_to_input=True, apply_to_tool_results=False)
```

`PIIMiddleware("email", strategy="pseudonymize", apply_to_output=True)` raises `ValueError` from the constructor: replies are restored, not scanned, under this strategy. `apply_to_output` defaults to `False`, so leaving it out is fine.

### Placeholders

- A placeholder is `<TYPE_N>`. `TYPE` is the `pii_type` upper-cased: `email` gives `<EMAIL_1>`, `credit_card` gives `<CREDIT_CARD_1>`, a custom `api_key` gives `<API_KEY_1>`.
- `N` counts from 1 per middleware instance, by order of first appearance in the conversation's messages. An identical value always has the same placeholder, on every model call and every turn of a thread; a different value has a different one. Each message's matches are numbered left to right.
- Two middleware instances (say `email` and `ip`) each number their own type and work together.

### What the model sees

The request sent to the model is rewritten; the state is not.

- `apply_to_input=True`: values the detector finds in every `HumanMessage` (not only the latest) get placeholders.
- `apply_to_tool_results=True`: values the detector finds in every `ToolMessage` get placeholders.
- Once a value has a placeholder, it is replaced wherever it appears in the messages sent to the model: the text of any message, and the arguments of earlier tool calls. So a tool echoing a known address does not leak it, even with `apply_to_tool_results=False`.
- The detector does not look for new values in `AIMessage`s. The system prompt is not touched.
- Text in block-list content is handled like plain string content, and non-text blocks are left alone.

### What everyone else sees

- `result["messages"]` and the checkpoint hold the original values and never a placeholder. This includes the `AIMessage`: before the model's response enters state, placeholders are turned back into values in its text and in its tool call arguments (at any depth), so tools receive real values.
- A placeholder that was never assigned, such as a made-up `<EMAIL_99>`, stays as it is.
- Under this strategy the middleware rewrites only at the model call. Its `before_model` and `after_model` do nothing, and it installs no stream transformer, so `run.messages` shows the model's raw output, placeholders included. Say so in the docstring.

Sync and async runs behave the same. `apply_strategy` and `RedactionRule` do not support this strategy, because it needs per-conversation state: `apply_strategy(content, matches, "pseudonymize")` raises `ValueError`.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
