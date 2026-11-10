# Create session summaries in the background

With `enable_session_summaries=True` and a `db`, an `Agent` generates the session summary inline at the end of every run: in `libs/agno/agno/agent/_run.py` the summary model is called after the answer is complete and before the run completes, and in a streaming run before the `RunCompleted` event is emitted. The summary is a full model call, so every streaming run stalls for several seconds at the end: users see the tail of the answer freeze, then arrive in one burst. Memory creation already avoids this by running in a background task or thread (`agno/agent/_managers.py`); session summaries never got the same treatment.

Add an opt-in mode in which the summary is generated in the background, so the run returns (and a stream emits `RunCompleted`) without waiting for it.

## Interface the acceptance tests rely on

### `Agent(session_summary_in_background: bool = False)`

A new constructor argument and attribute. With `False` nothing changes: the summary is still created inline, with its `SessionSummaryStarted` / `SessionSummaryCompleted` events when streaming events.

With `True`, when a summary would be created (a `session_summary_manager` is set and `enable_session_summaries` is on), on `run()`, `arun()`, `continue_run()` and `acontinue_run()`, streaming or not:

- **Not waited for.** The summary is started in the background at the point where it is created today, and the run carries on without waiting: `run()` / `arun()` return, and a stream emits its `RunCompleted` event and ends, while the summary model may still be working. The run's `status` is `completed` as usual.
  - `run()` and `continue_run()` (sync, streaming or not) start it on the agent's background thread pool (`agent.background_executor`, the one memory creation uses).
  - `arun()` and `acontinue_run()` (streaming or not) start it as an `asyncio` task on the running event loop.
- **No summary events.** With `stream_events=True`, a backgrounded summary emits no `SessionSummaryStarted` / `SessionSummaryCompleted` events.
- **Stored without clobbering.** When the summary is ready, the background job reads the **latest** stored version of the session from the `db`, sets only its `summary`, and stores that session. Anything stored in the session meanwhile (later runs, a changed `session_state`) is kept. If the session is not in the `db`, the summary is set on the session the run used and that session is stored.
- **Errors are contained.** An exception in the background job is logged as a warning; it never reaches the caller and never changes the run's status.

### Waiting for background summaries

Two new methods on `Agent`:

```python
def wait_for_session_summaries(self, timeout: Optional[float] = None) -> bool: ...
async def await_session_summaries(self, timeout: Optional[float] = None) -> bool: ...
```

- `wait_for_session_summaries` blocks until every summary this agent started in the background from `run()` or `continue_run()` has finished (stored, or failed and logged). `await_session_summaries` waits, without blocking the event loop, for every summary this agent started in the background, from any of the four methods.
- Both return `True` when everything has finished, and `False` if `timeout` seconds passed first (`None` waits as long as it takes). With nothing pending they return `True` at once.
- Finished jobs are forgotten, so the agent does not hold on to them.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `libs/agno/tests/unit/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
