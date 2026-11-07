# Stream only the agent's final response

Agents stream everything their models say. `run.messages` gives one stream per model call, including the text a model writes before it calls a tool ("Let me look that up..."). A chat UI that wants to show only the answer has to work out which model call was the last one, and it cannot know that while the call is streaming, because many providers send the text first and the tool calls after it. Every project using `create_agent` ends up writing the same filter.

Add this to the run stream of every agent.

```python
agent = create_agent(model, [search])
run = agent.stream_events({"messages": [("user", "what is the tide at noon?")]}, version="v3")

for chunk in run.final_response:   # or `async for` under astream_events
    print(chunk, end="")
```

## What to build

A stream projection, `run.final_response`, on `stream_events(version="v3")` and `astream_events(version="v3")`. Build it the way `run.subagents` is built: a `StreamTransformer` in a new module, `langchain/agents/_final_response_transformer.py`, registered by `create_agent` in `langchain/agents/factory.py`.

The legacy `stream()` and `astream_events(version="v2")` do not change.

## Interface the acceptance tests rely on

`run.final_response` is iterable (sync under `stream_events`, async under `astream_events`) and yields `str` text chunks. It is exposed as a direct attribute of the run, like `run.messages`, and it is also present in `run.extensions["final_response"]`. Iterating it drives the run, so the caller does not have to consume anything else first. It ends when the run ends.

### What it yields

A *model turn* is one call of the agent's own model, in the agent's `model` node, at the run's own level.

- Text of a model turn is held back until the turn finishes. If it finished with no tool calls, its text chunks are released, in order and with the same chunk boundaries the model produced. If it had any tool call, its text is dropped.
- Joined together, the chunks equal the text of that turn's message. Reasoning and other non-text blocks are not included.
- A model that does not stream token by token (one that implements only `_generate`) gives one chunk with the whole text of the turn, under the same rule.
- Because a tool call can arrive after the text, nothing from a turn is released before that turn finishes.

### What it never yields

- text from a turn with tool calls, including tool calls on a structured-output tool (`ToolStrategy`);
- text from model calls inside a nested agent or subgraph (a sub-agent called from a tool);
- text from model calls marked internal with `internal_call_metadata()`, as `SummarizationMiddleware` and other middleware do;
- messages a middleware writes itself, such as the notice from `ModelCallLimitMiddleware`, and the results of `return_direct` tools. A run that ends one of those ways yields nothing;
- text from a turn whose model call failed before it finished. In that case the error is raised to whoever iterates `run.final_response`.

### Other things it must respect

- Redaction: with `PIIMiddleware(..., apply_to_output=True)` the chunks carry the redacted text, as `run.messages` does.
- Independence: `run.messages`, `run.tool_calls` and the raw event stream behave as they did, and caller-supplied `transformers=[...]` still work.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
