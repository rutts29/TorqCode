# Choose the response format at run time

`create_agent(response_format=...)` takes one schema, fixed when the agent is built. Real agents often need the shape of the answer to depend on the conversation: a `Literal` field whose allowed values come from what the user has in their account, a summary schema in one mode and a detailed one in another, or no structured output at all for small talk. Today the only route is a `wrap_model_call` middleware that overrides `request.response_format`, and it works only for provider-native structured output: a `ToolStrategy` schema that was not declared when the agent was built raises `ToolStrategy specifies tool '...' which wasn't declared in the original response format`. That is exactly the case of models that cannot use provider-native structured output together with tools.

Let `response_format` be a function of the agent's state.

```python
def pick_format(state, runtime):
    if state.get("mode") == "detailed":
        return DetailedReport
    if state.get("mode") == "quick":
        return ToolStrategy(QuickAnswer)
    return None  # no structured output for this call


agent = create_agent(model, tools, response_format=pick_format, state_schema=ModeState)
```

## What to build

In `create_agent` (`langchain/agents/factory.py`): accept a callable `response_format`, on the implementation and on the `@overload` that takes a schema, and describe it in the docstring's `response_format` entry.

## Interface the acceptance tests rely on

`response_format` may be a callable `(state, runtime) -> format`, where `format` is anything a static `response_format` accepts (a schema type, a JSON-schema `dict`, `ToolStrategy`, `ProviderStrategy` or `AutoStrategy`) or `None`. A class (a Pydantic model, dataclass or `TypedDict`) is a schema, not a callable for this purpose, even though classes are callable.

- The callable is called once per model call, with that call's agent state and runtime, **before** any `wrap_model_call` middleware runs. Middleware sees the resolved format in `request.response_format` (a raw schema arrives wrapped in `AutoStrategy`, exactly as a static schema does today) and may override it as it can today.
- What happens next is the same as for a static `response_format` of that value. A raw schema goes through the same choice between provider-native and tool-based structured output. `ProviderStrategy` binds the provider's response format. `ToolStrategy` binds one structured-output tool per schema, forces a tool call, parses the call into `structured_response`, and on a validation error follows its `handle_errors` setting, including the retry.
- Schemas returned by the callable do **not** have to be known when the agent is built. A `ToolStrategy` (or a raw schema that ends up as one) with any schema works.
- When the callable returns `None`, that model call has no structured output: no structured-output tool is bound, and the model is free to answer in text. The run then ends on a text answer as an agent without `response_format` does.
- After each model call, `structured_response` in the state holds that call's structured response, or `None` if it produced none. A structured response from an earlier call or turn does not linger.
- The loop works with and without other tools. With no other tools, a `ToolStrategy` validation retry still goes back to the model, and a text answer (when the callable returned `None`) ends the run.

Static `response_format` values behave exactly as before. Sync and async runs behave the same.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
