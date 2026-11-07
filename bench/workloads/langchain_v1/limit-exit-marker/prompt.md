# Mark the message a call limit writes

`ModelCallLimitMiddleware` with `exit_behavior="end"` stops a run by appending a plain `AIMessage("Model call limits exceeded: ...")`. `ToolCallLimitMiddleware` with `exit_behavior="end"` does the same with its own wording. Nothing on either message says a middleware wrote it, and the call counters are private state, so they do not reach the output. A caller who needs to know whether a run finished or was cut off (to make one more call that summarises what was found, say, or to keep the notice from going out as the answer) has to match English text, and a model that happens to write the same words looks identical.

Make these messages machine-readable, and let callers word the model-call notice themselves.

```python
limiter = ModelCallLimitMiddleware(
    run_limit=5,
    on_limit_exceeded=lambda info: f"Stopped after {info['run_count']} model calls.",
)
agent = create_agent(model, tools, middleware=[limiter])

result = agent.invoke({"messages": [("user", "research this")]})
last = result["messages"][-1]
if limit_exit_reason(last) == "model_call_limit":
    ...  # the run was cut off; `last.response_metadata["limit"]` has the counts
```

## What to build

1. A marker in `response_metadata` on the final `AIMessage` written by both middlewares under `exit_behavior="end"`.
2. An `on_limit_exceeded` option on `ModelCallLimitMiddleware` that replaces the notice's text.
3. A public helper, `limit_exit_reason`, so callers do not read the metadata keys by hand.

## Interface the acceptance tests rely on

Everything here is in `langchain/agents/middleware/model_call_limit.py`, importable from `langchain.agents.middleware.model_call_limit`.

```python
class ModelCallLimitInfo(TypedDict):
    thread_count: int
    run_count: int
    thread_limit: int | None
    run_limit: int | None

class ModelCallLimitMiddleware:
    def __init__(
        self,
        *,
        thread_limit: int | None = None,
        run_limit: int | None = None,
        exit_behavior: Literal["end", "error"] = "end",
        on_limit_exceeded: str | Callable[[ModelCallLimitInfo], str] | None = None,
    ) -> None: ...

def limit_exit_reason(message: BaseMessage) -> Literal["model_call_limit", "tool_call_limit"] | None: ...
```

### The marker

- `ModelCallLimitMiddleware`, `exit_behavior="end"`: the `AIMessage` it appends has `response_metadata["finish_reason"] == "model_call_limit"` and `response_metadata["limit"]` equal to a dict with exactly the keys `thread_count`, `run_count`, `thread_limit`, `run_limit`. The counts are the ones the limit check saw when it stopped the run.
- `ToolCallLimitMiddleware` (`langchain/agents/middleware/tool_call_limit.py`), `exit_behavior="end"`: the final `AIMessage` it appends has `response_metadata["finish_reason"] == "tool_call_limit"` and `response_metadata["limit"]` equal to a dict with exactly the keys `tool_name`, `thread_count`, `run_count`, `thread_limit`, `run_limit`. `tool_name` is the middleware's `tool_name` (`None` when it limits all tools). `run_count` is the number the message text reports for the run limit.
- The `ToolMessage`s that `ToolCallLimitMiddleware` injects are not marked and do not change.
- The marker survives a checkpointer, like any other message field.

### `on_limit_exceeded`

- `None` (the default): the text is exactly what it is today.
- A string: it becomes the notice's content.
- A callable: called once with a `ModelCallLimitInfo` dict; its return value becomes the content.
- It affects only `content`. The marker is always present.
- Anything else raises `TypeError` from the constructor.
- With `exit_behavior="error"`, passing `on_limit_exceeded` raises `ValueError` from the constructor: no message is written in that mode. `ModelCallLimitExceededError` keeps its text.

### `limit_exit_reason`

Returns `"model_call_limit"` or `"tool_call_limit"` for a message these middlewares wrote, and `None` for anything else. That includes an `AIMessage` from a model whose text is the same as the notice, an `AIMessage` from a provider with some other `finish_reason` such as `"stop"`, and messages that are not `AIMessage`s.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
