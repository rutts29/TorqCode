# Make the model retry a tool call it got wrong

When a model calls a tool with arguments that do not match the tool's schema (a required field missing, `path` instead of `file_path`), `ToolNode` turns the validation failure into an error `ToolMessage` that says "Please fix the error and try again", and the agent calls the model again. Often the model does not try again. It answers in plain text instead ("Here is the corrected call: {...}"), and because that response has no tool calls, the agent treats it as the final answer. The run ends without the tool ever running, and the user gets an answer about JSON. Open-weight models do this a lot.

Add an opt-in, bounded retry: when a model answers in text right after one of its tool calls failed validation, the agent does not stop there. It calls the model again with a reminder to make the call.

```python
agent = create_agent(model, [read_file, write_file], invalid_tool_call_retries=2)
```

## What to build

An `invalid_tool_call_retries` option on `create_agent` (`langchain/agents/factory.py`), on the implementation and on each of its `@overload`s, with its own entry in the docstring.

## Interface the acceptance tests rely on

```python
create_agent(..., invalid_tool_call_retries: int = 0)
```

- `0` (the default) keeps today's behaviour exactly.
- A negative value raises `ValueError` from `create_agent`.

### Invalid tool calls

A tool call in an `AIMessage` is **invalid** when the `ToolMessage` answering it has `status="error"` and either:

- its name is not a tool the agent can run (not passed to `create_agent` and not registered by a middleware), or
- its `args` fail validation against that tool's `tool_call_schema`.

A tool that ran and raised (an error `ToolMessage` from the tool's own failure, or from `ToolErrorMiddleware`) is not an invalid call: its arguments were valid. Structured-output tool calls (`ToolStrategy`) are never invalid calls for this purpose.

### When the agent retries

When the model returns an `AIMessage` with no tool calls, and no structured response was produced by that call, the agent looks back through its messages:

- `k` is the number of `AIMessage`s with no tool calls that come at the end of the messages, back to the last `AIMessage` that has tool calls. The response that just arrived is included, so `k` is at least 1.
- If any message other than an `AIMessage` or a `ToolMessage` comes after that last `AIMessage` with tool calls (a new `HumanMessage`, say), there is no retry.
- If that last `AIMessage` with tool calls has at least one invalid call, and `k <= invalid_tool_call_retries`, the agent does not end. It goes back to the model.
- Otherwise the run ends as it does today.

So each round of failed tool calls allows at most `invalid_tool_call_retries` extra model calls. A later round with new invalid calls gets its own retries.

### The reminder

On a retry, the model receives the conversation, including its own text answers (they stay in the agent's state), with one extra message at the end: a `HumanMessage` whose content is

```
Your last tool call ({names}) had invalid arguments and was not run. Call the tool again with corrected arguments instead of answering in text.
```

where `{names}` is the names of the invalid calls of that `AIMessage`, in call order, each in backticks and joined by `, ` (for example `` `search`, `read_file` ``).

The reminder is added only to the messages sent to the model, after all `wrap_model_call` middleware has run. It is never stored in the agent's state, and it is not added to model calls that are not retries.

Sync and async runs behave the same.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
