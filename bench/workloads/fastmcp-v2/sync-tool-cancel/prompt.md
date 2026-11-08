# Let a sync tool see that its call is over

A sync tool runs in a worker thread. When its `timeout` fires, the caller does get a timeout error, but only after the worker thread has run to completion: a tool with `timeout=1` that works for 30 seconds answers after 30 seconds. And the tool cannot tell that its deadline has passed, so it keeps working through rows or files, holding connections and locks, for a caller that has already given up. The same happens when the call is cancelled for another reason, such as the client cancelling the request or disconnecting.

```python
from fastmcp.tools import is_cancelled

@mcp.tool(timeout=5.0)
def reindex(paths: list[str]) -> int:
    done = 0
    for path in paths:
        if is_cancelled():
            break          # the caller already has its timeout error
        index_one(path)
        done += 1
    return done
```

Make a cancelled or timed-out call end at once, and give the tool's code a cooperative signal it can check.

## Interface the acceptance tests rely on

A new module `fastmcp.tools.cancellation`. `CancellationToken`, `ToolCancelledError`, `current_cancellation` and `is_cancelled` are also exported from `fastmcp.tools`.

```python
class ToolCancelledError(Exception): ...

class CancellationToken:
    @property
    def cancelled(self) -> bool: ...
    @property
    def reason(self) -> Literal["timeout", "cancelled"] | None: ...
    def wait(self, timeout: float | None = None) -> bool: ...
    def raise_if_cancelled(self) -> None: ...

def current_cancellation() -> CancellationToken: ...
def is_cancelled() -> bool: ...
```

### The token

- Every call of a function tool (`@mcp.tool`, `Tool.from_function`, `FunctionTool`) has its own `CancellationToken`. `current_cancellation()` returns it anywhere in the tool's code: in an async tool, in a sync tool's worker thread, and in code either of them calls. `is_cancelled()` is `current_cancellation().cancelled`.
- Outside a tool call, `current_cancellation()` returns a token that is never cancelled, so `is_cancelled()` is `False` and nothing raises.
- `cancelled` is `False` until the call ends early, then `True`. `reason` is `None` until then, then `"timeout"` when the tool's `timeout` fired and `"cancelled"` for any other cancellation of the call. A token is cancelled at most once, and its reason never changes.
- `wait(timeout=None)` blocks the calling thread until the token is cancelled or `timeout` seconds pass, and returns `cancelled`. It is meant for worker threads; it must not be used on the event loop.
- `raise_if_cancelled()` raises `ToolCancelledError` if the token is cancelled, and does nothing otherwise.
- The token is safe to read from any thread.
- A call that finishes normally leaves its token not cancelled.

### Timeouts

When a function tool has a `timeout` and it fires:

- The token is cancelled with reason `"timeout"` before the tool's code is interrupted. So in an async tool, code that runs while the cancellation unwinds (an `except` or `finally` block) already sees `is_cancelled()` as `True`.
- The call fails at once with the same error as today (an `MCPError` with code `-32000` and the message `Tool '<name>' execution timed out after <timeout>s`; a client sees it as an error result), without waiting for a sync tool's worker thread to finish.
- The worker thread is not killed: it keeps running until the tool's code returns or raises. Whatever it returns or raises afterwards, `ToolCancelledError` included, is discarded and never reaches the caller.
- One exception to "at once": a sync tool with `Depends(...)` parameters. Its dependencies must stay open while its thread can still use them, so, as today, they are closed only after the thread finishes, and the call ends then. The token is still cancelled at the deadline, so a tool that checks it ends early and the call ends with it.

### Other cancellation

When the call is cancelled for any other reason while the tool runs (the request is cancelled by the client, the client goes away, or the code awaiting `FastMCP.call_tool(...)` is itself cancelled), the token is cancelled with reason `"cancelled"`, and the cancellation propagates at once, without waiting for a sync tool's worker thread. The thread's later result is discarded in the same way.

### Unchanged

A tool without a `timeout` that is not cancelled behaves as today, and so does a sync tool with `run_in_thread=False`, which runs on the event loop and cannot be abandoned.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
