# Bound a whole agent run with `timeout=` and `RunContext.deadline`

There is no built-in way to bound the wall-clock time of a whole agent run. The docs suggest wrapping the run in `asyncio.timeout`, but that has three problems:

- It surfaces as an external `CancelledError` or `TimeoutError`, and the run's completed work is lost.
- Tools, `FallbackModel` and sub-agents can't see it.
- A production user asked for a run deadline that bounds everything (turns, tools, hooks, fallback candidates), with expiry stopping the run cleanly.

The maintainers settled the design.

- **`timeout=` (seconds)** on every agent run entry point, next to `cancellation_token=`. When the run starts, it becomes an absolute deadline, exposed to the run as `RunContext.deadline`, together with the remaining time.
- **Expiry reuses first-party cancellation.** A timer requests the run's own cancellation, so teardown is exactly that of `AgentRun.cancel()` / `RunContext.cancel()`:
  - streams are closed;
  - tool tasks are drained;
  - completed work is kept;
  - a partial streamed response is marked `interrupted`;
  - unanswered tool calls are recorded as interrupted, so the run can be resumed from its messages.
- **Expiry raises `RunTimedOut(RunCancelled, TimeoutError)`.** Code catching `except RunCancelled` still sees every first-party stop, and `except TimeoutError` matches the `asyncio.timeout` idiom. `all_messages()` holds what the run completed.
- **Sub-agents inherit the parent's remaining time**, like gRPC deadline propagation.
  - An agent run started from inside another run's context (for example, an agent delegated to from a tool) has the outer run's deadline.
  - Its own `timeout=` can make the deadline earlier, never later.
- **Running out of run time never triggers a fallback.** Run expiry passes through `FallbackModel` as cancellation.

## What to build

### `timeout=` on the run entry points

`timeout: float | None = None` is a new keyword argument on `run`, `run_sync`, `run_stream`, `run_stream_sync`, `run_stream_events` and `iter`. It is added on `Agent`, on the abstract base `AbstractAgent` that declares these methods, and on `WrapperAgent`, which forwards it. `None`, the default, means no deadline of the run's own.

- When the run starts, the deadline is `now + timeout`, as a timezone-aware UTC `datetime`. If the run inherits an earlier deadline, the earlier one applies.
- When the deadline passes, the run is cancelled and raises `RunTimedOut`.
  - A deadline that has already passed when the run starts (`timeout=0`, or an inherited deadline in the past) stops the run before its first model request, with no requests counted.
  - A run that finishes before its deadline is unaffected. Its timer is disarmed with the run, so it can't cancel later work on the same task.
- If the application cancelled the run first, the deadline passing afterwards doesn't change the outcome: the run raises a plain `RunCancelled`, not `RunTimedOut`.
- `timeout=` needs the asyncio event loop to schedule its expiry. Under another async backend, such as Trio, a run given `timeout=` (including `timeout=0`) fails before it starts, with `UserError('`timeout=` requires the asyncio event loop and is not supported under other async backends, such as Trio.')`. A run without `timeout=` is unaffected.

### `RunTimedOut`

- `class RunTimedOut(RunCancelled, TimeoutError)` goes in `pydantic_ai.exceptions` and is exported from `pydantic_ai`.
- It carries everything a `RunCancelled` carries (`all_messages()`, `new_messages()`, `usage`, `run_id`, ...), taken from the run that timed out.
- Its message is `'The agent run timed out.'`.
- **A timeout inside a tool.** A sub-agent run that times out inside a tool, on its *own* shorter `timeout=`, behaves like any `RunCancelled` raised inside a tool: it is a failed tool call of the calling run, and the calling run continues.
- **A timeout that escapes to the run's edge.** A nested run's `RunTimedOut` can reach an outer run's edge outside a tool, for example from code driving `agent.iter()`. The outer run then raises its own `RunTimedOut`, with the message `'The agent run timed out in a nested run.'`. It carries the outer run's state, and its `__cause__` is the nested exception.

### `RunContext.deadline` and `RunContext.remaining_time()`

- `RunContext.deadline: datetime | None = None` is the time, timezone-aware in UTC, by which this run must finish, or `None` if it has none. It is set from `timeout=` or inherited.
- `RunContext.remaining_time() -> float | None` gives the seconds left until `deadline`, or `None` if the run has none. It is negative once the deadline has passed.

### Inheritance

- A run started inside a run that has a deadline (from a tool, a hook, or code inside the run's context) inherits that deadline.
  - With its own `timeout=`, it uses the earlier of the two.
  - Without one, it uses the inherited deadline as is, and times out with it.
- A run started outside any run inherits nothing.
- A task spawned inside a timed run copies the run's context and can outlive the run. Once the run is over, its deadline no longer applies: an agent run that task starts afterwards has no inherited deadline.
- When the shared deadline passes while a sub-agent runs inside a tool, both runs are cancelled. The outer run raises `RunTimedOut` with its *own* history: its first request, then its response calling the tool.

### Capabilities

`WrapperCapability` and `CombinedCapability` must keep working with runs that have a deadline. Leave room for a durability capability to supply a replay-safe clock and start time later: that is out of scope here, but the deadline should be computed in one place.

## Interface the acceptance tests rely on

- `timeout=` on `Agent.run`, `run_sync`, `run_stream`, `run_stream_sync`, `run_stream_events` and `iter`.
- `from pydantic_ai import RunTimedOut`, also in `pydantic_ai.exceptions`, a subclass of `RunCancelled` and of `TimeoutError`.
- The exact messages:
  - `'The agent run timed out.'`
  - `'The agent run timed out in a nested run.'`
  - the `UserError` text above.
- `RunContext.deadline`, `RunContext.remaining_time()`.
- Existing behaviour that stays:
  - `RunCancelled` and its `all_messages()` / `usage` / `run_id`;
  - `RunContext.cancel()`;
  - a cancelled sub-agent inside a tool becomes a failed tool call whose content is `'The sub-agent run was cancelled: <message>'`;
  - an interrupted `ModelRequest` / `ModelResponse` has `state='interrupted'`;
  - `FallbackModel`, `FunctionModel`, `TestModel`.

## Out of scope

- Durable execution: storing the deadline in Temporal, DBOS or Prefect run state, and mapping it to engine-native timeouts.
- Per-request deadlines inside the run.
- How a sub-agent opts out of inheriting (still an open question).

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Leave existing test files unchanged. Put your own tests in new test files under `tests/`, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions (`AGENTS.md`, `CLAUDE.md`).
- Keep the change focused on this task.
