# Human approval for tool calls in `dspy.ReAct`

An agent can call any tool it is given as soon as the model asks. Some tools should not run without a person agreeing: deleting a file, sending an email, spending money. Add a way to mark a tool as needing approval, and to give `dspy.ReAct` a function that decides, which may also correct the arguments.

```python
from dspy.adapters.types.tool import ToolApprovalDecision

def ask_human(request):
    answer = input(f"Run {request.tool_name} with {request.args}? ")
    return ToolApprovalDecision(approved=answer == "y", reason="the operator said no")

agent = dspy.ReAct(
    "question -> answer",
    tools=[search, dspy.Tool(delete_file, requires_approval=True)],
    approve_tool=ask_human,
)
```

## What to build

`Tool` is in `dspy/adapters/types/tool.py`. The agent loop is `dspy/predict/react.py`, which runs tools in `_execute_tool_calls` and, for async calls, `_aexecute_tool_calls`.

## Interface the acceptance tests rely on

### In `dspy/adapters/types/tool.py`

```python
class Tool:
    def __init__(self, func, name=None, desc=None, args=None, arg_types=None, arg_desc=None,
                 requires_approval: bool = False): ...
    requires_approval: bool

@dataclass(frozen=True)
class ToolApprovalRequest:
    tool_name: str
    args: dict[str, Any]
    tool_call_id: str | None = None

@dataclass(frozen=True)
class ToolApprovalDecision:
    approved: bool
    args: dict[str, Any] | None = None
    reason: str | None = None
```

`requires_approval` is not sent to the model, and calling a `Tool` directly (`tool(x=1)`, `await tool.acall(x=1)`) does not ask anyone. Approval belongs to the agent loop.

### `dspy.ReAct(signature, tools, max_iters=20, approve_tool=None)`

`approve_tool` is a callable taking a `ToolApprovalRequest` and returning a `bool` or a `ToolApprovalDecision`.

- If any tool has `requires_approval=True` and `approve_tool` is `None`, the constructor raises `ValueError`, and the message names the tool.
- `approve_tool` is called once for each call of a tool with `requires_approval=True`, before the tool runs, with the arguments the model chose and the call's id. It is not called for other tools, and never for `submit`.
- When one turn has several tool calls they are handled in order.
- `True` or an approved decision: the tool runs. If the decision has `args`, the tool runs with those instead of the model's, and the history keeps the model's original call.
- `False` or a denied decision: the tool does not run. Its tool result has `is_error=True` and the value `Tool call denied: <reason>`, or `Tool call denied.` when there is no reason. The loop then continues, so the model sees the denial on its next turn.
- If `approve_tool` raises an `Exception`, that counts as a denial whose reason is the exception's message.
- In an async call (`acall`), `approve_tool` may be a coroutine function, and is awaited. In a sync call, a coroutine function is an error: the call raises `TypeError`, and the tool does not run.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
