# Record the human's decision on the tool result

`HumanInTheLoopMiddleware` leaves no machine-readable trace of what the reviewer decided on the message that ends up in state:

| decision | resulting `ToolMessage` | can a consumer tell? |
|---|---|---|
| `approve` | the normal tool result | no, it looks like an ungated call |
| `edit` | the tool result with `edit_notice` prepended | only by matching text, which is configurable and can be disabled |
| `reject` | synthetic, `status="error"`, "User rejected the tool call for ..." | only by matching an internal English string; otherwise it looks like a tool failure |
| `respond` | synthetic, `status="success"`, the human's text | no, it looks like a real tool result |

A chat UI that renders tool results from the stream and from checkpoint history wants to show "approved", "edited", "rejected" or "answered by a human" beside each call, and today it has to match text or keep a separate store of decisions that drifts out of sync.

Put the decision on the message.

```python
result = agent.invoke(Command(resume={"decisions": [{"type": "reject", "message": "no"}]}), config)
tool_message = result["messages"][-2]
tool_message.response_metadata["hitl"]  # {"decision": "reject"}
```

## What to build

In `langchain/agents/middleware/human_in_the_loop.py`: every `ToolMessage` produced for a gated tool call carries the decision, in both interrupt modes.

## Interface the acceptance tests rely on

`ToolMessage.response_metadata["hitl"] == {"decision": <type>}`, where `<type>` is `"approve"`, `"edit"`, `"reject"` or `"respond"`.

- **`interrupt_mode`:** the same in `"batched"` and `"per_call"`, sync and async.
- **`approve`, `edit`:** on the message the tool's execution produced. `edit` is recorded whether or not `edit_notice` is set, and when the reviewer redirected the call to another tool.
- **`reject`, `respond`:** on the synthetic message.
- **Tools that return a `Command`:** the `ToolMessage` in the command's `messages` update for this call is marked. Other messages in that update are not.
- **Existing metadata:** other keys already in the message's `response_metadata` are kept.
- **Not reviewed:** a tool call with no entry in `interrupt_on`, one with `False`, and one that a `when` predicate let through get no `"hitl"` key. This must hold when another call in the same model turn was reviewed, and when the same tool was reviewed in an earlier turn of the same run: a decision applies only to the tool call it was made about.
- **After a failure:** if the tool raises and something inside the middleware chain turns that into a `ToolMessage`, the message is marked with the decision like any other.

The message content, `status`, `edit_notice` behaviour and the interrupt values do not change.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
