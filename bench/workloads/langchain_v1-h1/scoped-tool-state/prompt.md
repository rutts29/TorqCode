# Give a tool only the state it declares

A tool that takes `runtime: ToolRuntime` receives the agent's whole state in `runtime.state`: the full message history, every middleware's private keys, the structured response, all of it. Two things are wrong with that. A tool's signature says nothing about which parts of the state it actually depends on, so a reader cannot tell from `def save_note(text: str, runtime: ToolRuntime)` that the tool reads `notes` and nothing else. And every tool can read, and accidentally depend on, keys it should never see.

`ToolRuntime` is already generic in its state type: `ToolRuntime[ContextT, StateT]`. Make that annotation mean something: when a tool declares the state it needs as a `TypedDict`, it gets exactly those keys.

```python
class NotesState(TypedDict):
    notes: list[str]


@tool
def save_note(text: str, runtime: ToolRuntime[None, NotesState]) -> str:
    """Save a note."""
    runtime.state  # {"notes": [...]} and nothing else: no "messages", no other keys
    ...


agent = create_agent(model, [save_note], state_schema=MyAgentState)
```

## What to build

The scoping in `create_agent` (`langchain/agents/factory.py`), applied to each tool call just before the tool runs. Tools themselves and the `ToolRuntime` type do not change.

## Interface the acceptance tests rely on

A tool registered with the agent (passed to `create_agent`, or registered by a middleware's `tools`) is **scoped** when the function behind it (its `func`, or its `coroutine` for an async tool) has a parameter annotated `ToolRuntime[C, S]` where `S` is a `TypedDict` class other than `AgentState` itself. The scope is every key `S` declares, including keys it inherits from `TypedDict` bases, and required and optional keys alike.

For a scoped tool:

- `runtime.state` is a new `dict` holding only the scope's keys that are present in the agent's state. A declared key that is absent from the state is simply absent; it is not added with a default.
- Values are the agent's own values: no copying or conversion.
- Everything else on the runtime is unchanged: `context`, `config`, `store`, `stream_writer`, `tool_call_id`, `tools`.
- `InjectedState` parameters of the same tool read from the same scoped state.

Unchanged, exactly as today:

- tools whose runtime parameter is plain `ToolRuntime`, or whose state type is not a `TypedDict` (for example `Any` or `dict`), or is `AgentState` itself;
- tools with no runtime parameter;
- `wrap_tool_call` middleware: the request it receives (`request.state` and `request.runtime.state`) still carries the full state. The scope applies after all middleware, at the point the tool is executed, so a middleware that changes the request's state before calling the handler has its change scoped too.

A `Command` returned by a scoped tool updates the agent's state as usual. Scoping only limits what the tool reads. Sync and async tools and runs behave the same.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
