# Re-resolve an agent's tools between model steps

An `Agent`'s tools are resolved once, at the start of a run: a callable tools factory (`tools=my_factory`) is invoked by `get_tools()` in `libs/agno/agno/agent/_tools.py`, the result is turned into the tool definitions sent to the model (`determine_tools_for_model`), and that list is handed to the model loop in `Model.response()` / `aresponse()` / `response_stream()` / `aresponse_stream()` (`libs/agno/agno/models/base.py`), where it stays fixed for the whole run. Even with `cache_callables=False` the factory is only called at run start.

That breaks agents whose toolset changes during a run: a tool call unlocks or discovers more tools, a skill or tool pack becomes active after an activation step, or a tool calls `agent.add_tool(...)`. The model never sees the new tools until the next user message.

Add an opt-in flag that re-runs the agent's normal tool pipeline before each model request after the first, so changes made during the run are visible to the model at its next step.

```python
state = {"unlocked": False}

def unlock_tool() -> str:
    state["unlocked"] = True
    return "ok"

def second_tool() -> str:
    return "now available"

def tools_factory():
    return [unlock_tool, second_tool] if state["unlocked"] else [unlock_tool]

agent = Agent(model=..., tools=tools_factory, cache_callables=False, refresh_tools_per_step=True)
# step 1 sees unlock_tool; after it runs, step 2 sees unlock_tool and second_tool
```

## Interface the acceptance tests rely on

### `Agent(refresh_tools_per_step: bool = False)`

A new constructor argument and attribute. With `False` nothing changes.

With `True`, on `run()`, `arun()`, `continue_run()` and `acontinue_run()` (streaming or not):

- **When.** The first model request of a run (or of a continued run) uses the tools resolved when it started, as today. Before every later model request of the same run (that is, after each batch of tool calls, when the loop asks the model again), the agent resolves its tools again, the same way it does at run start (`get_tools` / `aget_tools`, then `determine_tools_for_model`), and the model receives the new tool definitions.
- **What changes are picked up.** Anything that run-start resolution would see:
  - a callable tools factory is invoked again (it receives `session_state` and the run context as it does at run start, so it sees state changed by tool calls in this run). With `cache_callables=True` (the default) the factory's cached result for the run's cache key is reused, as at run start, so a factory whose result changes needs `cache_callables=False`;
  - tools added or removed during the run with `agent.add_tool(...)` or `agent.set_tools(...)`.
- **Calls go to the current set.** A tool call in a step is executed against the tools the model was given for that step. A tool that was removed is no longer offered, and a call to it is handled like any call to an unknown tool.
- Nothing else is recomputed: the system message is built once, at run start, as today.
- `tool_call_limit` counts tool calls across the whole run, refreshes included.

### Model loop

`Model.response()`, `Model.aresponse()`, `Model.response_stream()` and `Model.aresponse_stream()` accept a new keyword argument `tools_resolver`, default `None`. When given, it is called with no arguments before every model request except the first, and its return value (a list of `Function` objects and dicts, like `tools`) replaces the tools for that request and for executing that request's tool calls. In `aresponse` / `aresponse_stream` it may also be an async function, whose result is awaited. When it returns `None`, the tools are left as they are. Without it the loop behaves exactly as today.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `libs/agno/tests/unit/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
