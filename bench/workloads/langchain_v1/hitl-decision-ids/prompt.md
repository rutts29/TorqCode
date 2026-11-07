# Let reviewers answer tool calls by ID

In its default `batched` mode, `HumanInTheLoopMiddleware` shows a reviewer a list of action requests and applies the returned decisions by position. The requests do not say which tool call they are about, so an approval UI that sorts or groups the cards before showing them gets this wrong with no error:

```python
# tool_calls: delete-1 (delete_file), send-1 (send_email)
# The UI shows send_email first, so it returns:
decisions = [{"type": "reject", "message": "Do not send"}, {"type": "approve"}]
# Both lists have length two, so this validates. It rejects delete_file and approves send_email:
# the opposite of what the reviewer chose.
```

Let a decision name the tool call it answers.

```python
request = result["__interrupt__"][0].value
# request["action_requests"][0]["tool_call_id"] == "delete-1"

agent.invoke(
    Command(resume={"decisions": [
        {"type": "reject", "message": "Do not send", "tool_call_id": "send-1"},
        {"type": "approve", "tool_call_id": "delete-1"},
    ]}),
    config,
)
```

## What to build

In `langchain/agents/middleware/human_in_the_loop.py`, batched mode only:

1. Every action request says which tool call it is about.
2. A decision may name the tool call it answers, in any order. Give that decision shape proper types next to the existing decision types, and show it in the middleware's docstring.
3. Decisions that cannot be matched one to one are refused before anything is applied.

`interrupt_mode="per_call"` already answers by interrupt ID. Do not change it: its interrupt value and its `response_schema` stay as they are.

## Interface the acceptance tests rely on

### Requests

Each entry of `HITLRequest["action_requests"]` and of `HITLRequest["review_configs"]` gains a `tool_call_id` key holding the `id` of the model's tool call, so a UI that reorders one list can still find the matching entry of the other. The other keys and the order of the lists do not change.

### Decisions

A decision in `HITLResponse["decisions"]` may have a `tool_call_id` key.

- **No decision has one:** positional matching, exactly as today, including today's `ValueError` when the count is wrong.
- **At least one has one:** matching is by ID, and order means nothing. All of these raise `ValueError` from the resume, and when they do no decision is applied and no tool runs:
  - some decisions have the key and others do not;
  - two decisions name the same tool call;
  - a decision names a tool call that is not among the calls being reviewed (this includes a call the middleware auto-approved, and a call that fell out of review because a `when` predicate changed its answer on resume);
  - a call under review has no decision;
  - two calls under review have the same ID, or a call under review has none, so the IDs cannot tell them apart. Positional answers still work for such calls.

  The error message contains the offending ID, where there is one.

A matched decision then behaves exactly as a positional one does: `edit` replaces that call, `reject` and `respond` answer that call, and the decision's type is checked against the `allowed_decisions` of the tool it is matched to.

Tool calls that are not under review are not affected, and the `AIMessage` keeps its tool calls in their original order.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
