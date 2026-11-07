# Fork an agent from inside one of its tools

When an agent reaches a branching point, usually inside a tool, the only way to delegate a divergent sub-task to a copy of itself is to call `create_agent(...)` again and repeat every argument, then copy `runtime.state["messages"]` across by hand. Any change to the parent's prompt or tools has to be mirrored by hand too, and it cannot be done generically, because once `create_agent` has compiled the graph its arguments are closed over inside node functions.

Add `fork_agent`: run a child agent built with the parent's own `create_agent` arguments, starting from the parent's conversation so far, with selected arguments overridden.

```python
from langchain.agents import create_agent, fork_agent
from langchain.tools import ToolRuntime, tool

@tool
def explore_alternative(idea: str, runtime: ToolRuntime) -> str:
    """Explore a different approach in a copy of this agent."""
    result = fork_agent(
        my_agent,
        parent_messages=list(runtime.state["messages"]),
        system_prompt="Explore only this idea: " + idea,
    )
    return result["messages"][-1].text

my_agent = create_agent(model, tools=[explore_alternative, search], system_prompt="...")
```

## What to build

1. `create_agent` (`langchain/agents/factory.py`) keeps what it was called with, so that the compiled agent can be forked. This must survive `.with_config(...)`, which copies the compiled graph by passing its attributes to the constructor, so a new attribute set on the compiled object breaks it.
2. `fork_agent` and `afork_agent`, in a new module `langchain/agents/fork.py`, exported from `langchain.agents`.

## Interface the acceptance tests rely on

```python
def fork_agent(
    parent: CompiledStateGraph,
    *,
    parent_messages: Sequence[BaseMessage],
    parent_state: Mapping[str, Any] | None = None,
    context: Any = None,
    max_depth: int = 3,
    **overrides: Any,
) -> dict[str, Any]: ...

async def afork_agent(...same parameters...) -> dict[str, Any]: ...

class ForkDepthExceededError(RuntimeError): ...   # in langchain.agents.fork
```

They return the child's final state, as `invoke` does.

### The child

- It is built by calling `create_agent` with the arguments the parent was built with: `model`, `tools`, `system_prompt`, `middleware`, `response_format`, `state_schema`, `context_schema` and the rest, except as below.
- `overrides` are `create_agent` keyword arguments that replace the parent's for this child (`tools=[...]`, `system_prompt="..."`, `model=...`, `middleware=[...]`). An override `create_agent` does not accept raises `TypeError`, before any model call.
- `checkpointer` is never inherited, and may not be overridden (passing it raises `TypeError`): a fork is a one-off run whose result the tool returns. It does not write into the parent's thread, whatever checkpointer the parent has.
- `parent` not built by `create_agent` raises `ValueError`.
- A parent that went through `.with_config(...)` can be forked like any other, and the config it was given is not carried over.

### Its starting state

- `messages` is a copy of `parent_messages`. Neither the parent's state nor the list you passed in is changed by anything the child does.
- A fork is normally made from inside a tool call, so `parent_messages` usually ends with an `AIMessage` whose tool calls are not answered yet, and a real provider rejects such a history. Every tool call in `parent_messages` with no `ToolMessage` gets a synthetic `ToolMessage`, placed directly after the `AIMessage` it belongs to, with `status="success"` and the content `"This call forked the agent; its result is not available here."`. The model's first request in the child therefore has every tool call answered, and the child does not execute those calls.
- `parent_state` carries the parent's other state fields, typically `dict(runtime.state)`. Its `messages` key is ignored in favour of `parent_messages`. Keys the child's input schema does not accept are dropped, so private middleware counters do not carry over and the child's limits start from zero.
- `context` is passed as the child's runtime `context`.

### Depth

A child has the parent's tools, so it can fork too. Nesting is tracked per chain of forks, across threads and tasks, without any module-level mutable counter being shared between unrelated runs (use a `contextvars.ContextVar`). The child of a top-level call runs at depth 1. A fork that would run at a depth above its `max_depth` raises `ForkDepthExceededError` and starts no child. Concurrent sibling forks do not count against each other.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
