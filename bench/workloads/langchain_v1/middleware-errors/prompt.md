# Say which middleware failed

When a hook of an agent's middleware raises, the caller gets the bare exception: a `ValueError: Tool failed`, with no sign of which middleware raised it, in which hook, or on what input. In a stack of six middleware, that sends you to a debugger.

Add an opt-in mode in which `create_agent` wraps failures from middleware hooks in an exception that says where it came from.

```python
agent = create_agent(model, tools, middleware=[...], middleware_errors="wrap")

try:
    agent.invoke({"messages": [("user", "hi")]})
except MiddlewareError as e:
    e.middleware_name   # "ToolRetryMiddleware"
    e.hook              # "wrap_tool_call"
    e.original_error    # the exception the hook raised, also e.__cause__
    e.request_context   # {"tool_name": "search_web", "tool_args_keys": ["query"], "call_id": "call_123"}
    print(e)            # Middleware 'ToolRetryMiddleware' failed in hook 'wrap_tool_call': boom
```

The default stays as it is, because existing callers catch specific exception types such as `ModelCallLimitExceededError`.

## What to build

1. `MiddlewareError` in a new module, `langchain/agents/errors.py`.
2. A `middleware_errors` option on `create_agent` in `langchain/agents/factory.py`, on the implementation and on all of its `@overload`s. `create_agent` applies the wrapping when it wires up the hooks, so that every middleware gets it, including third-party ones. No individual middleware's own file changes.

## Interface the acceptance tests rely on

```python
# langchain.agents.errors
class MiddlewareError(Exception):
    middleware_name: str
    hook: str
    original_error: Exception
    request_context: dict[str, Any]

# langchain.agents.factory.create_agent
middleware_errors: Literal["raise", "wrap"] = "raise"
```

- `"raise"` (the default) changes nothing. Any other value than `"raise"` or `"wrap"` raises `ValueError` from `create_agent`.
- `str(error)` is exactly `Middleware '<middleware_name>' failed in hook '<hook>': <str(original_error)>`.
- `error.__cause__ is error.original_error`.
- `middleware_name` is the middleware's `name`. `hook` is always the sync hook's name, on the async path too: `before_agent`, `before_model`, `after_model`, `after_agent`, `wrap_model_call` or `wrap_tool_call`.

### `request_context`

A plain dict that says what the hook was working on and never carries argument values or message text, because it ends up in logs.

| hook | keys |
|---|---|
| `wrap_tool_call` | `tool_name`, `tool_args_keys` (sorted list of the call's argument names), `call_id` |
| `wrap_model_call` | `message_count` (messages in the request) |
| the four node hooks | `message_count` (messages in the state) |

### What gets wrapped

Under `"wrap"`, an `Exception` raised by the hook's own code is wrapped, in all six hooks, sync and async.

These are **not** wrapped and propagate as the same object:

- LangGraph's control flow, meaning `GraphBubbleUp` and its subclasses, so `interrupt()` in a hook works as usual;
- anything that is not an `Exception` (such as `KeyboardInterrupt`);
- an error from what the hook wraps. In `wrap_tool_call` and `wrap_model_call` the `handler` runs the tool, the model or the next middleware. An exception that comes out of `handler` and passes through the hook untouched is the tool's or the model's failure, not the middleware's, even if the hook caught it for a while and re-raised that same object (as a retry middleware does when it gives up). If the hook raises a *different* exception, even one built from the handler's, that one is the hook's own and is wrapped;
- a `MiddlewareError`: an inner middleware's failure passing through an outer one stays attributed to the inner one and is not wrapped twice.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
