# Recover a background tool task by its id in a new client session

`call_tool_task()` (from `fastmcp_tasks`) starts a tool as a background task and returns a `ToolTask` handle. The handle is tied to the client session that created it: a process that saves `task.task_id`, exits, and comes back later with a new `Client` has no supported way to get a handle again. It can only send raw `tasks/get` requests and decode the wire result by hand. The server already keeps the task, and answers `tasks/get` from any session allowed to see it; what is missing is the client side.

```python
async with Client(server, mode="auto") as client:
    task = await call_tool_task(client, "slow_report", {"days": 30})
    save(task.task_id)

# later, in another process
async with Client(server, mode="auto") as client:
    task = await get_tool_task(client, load(), tool_name="slow_report")
    if (await task.status()).status == "completed":
        print((await task.result()).data)
```

## Interface the acceptance tests rely on

In `fastmcp_tasks` (defined in `fastmcp_tasks.client`, exported from the package like `call_tool_task`):

```python
async def get_tool_task(
    client: Client,
    task_id: str,
    *,
    tool_name: str | None = None,
    raise_on_error: bool = True,
) -> ToolTask: ...

class ToolTask:
    @property
    def tool_name(self) -> str | None: ...                  # new
    @property
    def create_result(self) -> ClientCreateTaskResult | None: ...  # None for a recovered handle
    # task_id, status(), wait(), result(), cancel() and `await task` as today
```

## Behaviour

- `get_tool_task` sends one `tasks/get` for `task_id` on `client`'s session. If the server does not know the task (or the client may not see it), it raises `fastmcp.exceptions.ToolError` whose message contains the task id. Otherwise it returns a `ToolTask` for that task.
- It never starts the tool again: the tool body runs once, for the original call.
- The returned handle works like one from `call_tool_task`, on the new client's session: `task_id` is the given id, `status()`, `wait()`, `cancel()` and `await task` behave the same, and `result()` drives the task to completion (answering input prompts through the new client's elicitation handler), raises `ToolError` for a failed or cancelled task when `raise_on_error` is true (the default) and otherwise returns an error result, and caches its result.
- `tool_name` is the name given to `get_tool_task`, or, for a handle from `call_tool_task`, the name it was called with.
- `create_result` is `None` for a recovered handle; for a handle from `call_tool_task` it is unchanged.
- Results:
  - With `tool_name`, `result()` parses the result as `call_tool_task`'s handle does for that tool, so `data` is hydrated through the tool's output schema (an `int` tool gives `42`).
  - Without `tool_name`, nothing is known about the tool: `data` is the result's structured content exactly as sent, as plain JSON (an `int` tool gives `{"result": 42}`), or `None` when there is none. `content`, `structured_content` and `is_error` are filled as usual.

Retention is unchanged: a task is found only while the server's task backend still keeps it.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
