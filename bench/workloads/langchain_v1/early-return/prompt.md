# Let the model skip the last LLM call

When a user asks an agent to open a file, the agent calls `read_file` and then makes one more model call, whose whole job is to repeat the file. That final call costs tokens and time and can introduce mistakes into text that should have been shown as is. A tool's `return_direct` option is too blunt: it skips the final call every time, while the same `read_file` is often one step in a longer task where the model does need to see the output.

Let the model decide, call by call. Offer it a flag tool. If the model calls the flag alongside a real tool, the tool's output becomes the agent's answer and the last model call does not happen.

```python
from langchain.agents import create_agent
from langchain.agents.middleware import EarlyReturnMiddleware

agent = create_agent(model, [read_file, run_query], middleware=[EarlyReturnMiddleware()])

# The model's first turn: read_file(path="notes.txt") and return_tool_output(), in one AIMessage.
result = agent.invoke({"messages": [("user", "open notes.txt")]})
result["messages"][-1].content  # the file, exactly as read_file returned it
```

The benefit shrinks as a turn gets longer, so by default the option exists only on the first model call of a turn.

## What to build

A new middleware in `langchain/agents/middleware/early_return.py`, exported from `langchain.agents.middleware`. It needs no change to `create_agent`: the existing hooks are enough.

## Interface the acceptance tests rely on

```python
class EarlyReturnMiddleware(AgentMiddleware):
    def __init__(
        self,
        *,
        tool_name: str = "return_tool_output",
        max_model_calls: int | None = 1,
        formatter: Callable[[list[ToolMessage]], str] | None = None,
    ) -> None: ...
```

`max_model_calls` lower than 1 raises `ValueError` from the constructor.

### The flag tool

- The middleware adds a tool named `tool_name` that takes no arguments. Calling it does nothing but return a short confirmation in a successful `ToolMessage`.
- A *turn* is everything since the last `HumanMessage`. The flag is **available** on a model call if fewer than `max_model_calls` `AIMessage`s have been produced in this turn. `None` means always.
- On a model call where the flag is available, the model is bound with the flag tool and the system prompt has text added that mentions `tool_name` and says when to use it. The existing system prompt, if any, is kept.
- On a model call where it is not available, the flag tool is not bound and no text is added.

### Returning early

After the tools of a model turn have run and before the next model call, the middleware returns early if all of these hold:

- the last message is a `ToolMessage`, and the latest `AIMessage` has at least one call to the flag tool and at least one call to another tool;
- that `AIMessage` was produced while the flag was available, meaning it is among the first `max_model_calls` `AIMessage`s of the turn;
- no `ToolMessage` answering that `AIMessage` has `status="error"`.

Returning early means appending one `AIMessage` and ending the run with no further model call.

- `content` is the text of the other tools' `ToolMessage`s, in the order of the calls in the `AIMessage`, joined by two newlines. Use each message's text, so list-of-blocks content gives its text. The flag tool's own message is left out.
- With `formatter`, `content` is instead `formatter(messages)`, where `messages` is those same `ToolMessage`s in that same order.
- It has `response_metadata["finish_reason"] == "early_return"` and no tool calls.

If the conditions do not hold, the run continues as usual: the model is called and sees all the tool messages. That covers a failed tool (the model gets to recover), the flag called on its own, and a flag called too late in the turn.

A new turn in the same thread starts counting again. Both sync and async runs behave the same.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
