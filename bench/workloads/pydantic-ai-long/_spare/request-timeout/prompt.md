# Add `ModelSettings['request_timeout']`: one deadline over all attempts and the whole stream of one model request

`ModelSettings['timeout']` is a per-attempt timeout that the provider SDK applies, which leaves gaps:

- An SDK retry re-arms it.
- For a streamed response it limits the gap between chunks, not the total.
- Several model classes don't forward it at all.

So no single clock covers one logical model request. A production user asked for a request deadline that covers transport retries and the consumption of the streamed response.

The maintainers settled the design:

- **`ModelSettings['request_timeout']`** (seconds) covers one logical request to one concrete model: every attempt at every layer, plus reading the stream through its last chunk.
  - It is **enforced by the framework**, not forwarded to the provider, so it works the same on every model, including `FunctionModel`.
  - `timeout` stays the per-attempt knob. The docs describe the pair as Temporal's start-to-close timeout (`timeout`) and schedule-to-close timeout (`request_timeout`).
- **Expiry raises `ModelRequestTimeout(ModelAPIError)`.** The default `fallback_on=(ModelAPIError,)` of `FallbackModel` therefore falls back on it.
- **A `FallbackModel` gives each candidate model a fresh deadline of its own.**
- **Slow consumers count.** When streaming, the time the consumer takes between events counts towards the deadline. A deadline is a deadline: the clock does not pause while events wait to be consumed.
- **The direct API applies the same deadline**: `model_request` and `model_request_stream` in `pydantic_ai.direct`.

## What to build

### The setting

- Add `request_timeout: float` to `ModelSettings`, with a docstring that explains the difference from `timeout`.
- It is read from the merged settings: the agent's `model_settings`, the run's, and the model's own `settings=`.
- It is never sent to a provider.

### The exception

- Add `class ModelRequestTimeout(ModelAPIError)` to `pydantic_ai.exceptions`, and export it from `pydantic_ai`.
- `ModelRequestTimeout(model_name: str, timeout: float)` stores `timeout` (the `request_timeout` that ran out, in seconds) and `model_name`.
- Its message is `f"Request to model {model_name!r} timed out after {timeout:g} seconds"`. For example: `Request to model 'slow' timed out after 0.05 seconds`.
- It survives pickling, like the other model errors: `__reduce__` rebuilds it from `(model_name, timeout)`.

### Enforcement

The deadline is fixed when the request starts and enforced around every wait that belongs to the request:

- **A non-streamed request**: the whole `request()` call, including SDK and HTTP retries.
- **A streamed request**: opening the stream, and each pull of its next event.
  - Time spent waiting to start reading, and time the consumer spends between events, counts.
  - Once the stream has been read through its last chunk, the deadline no longer applies, and the consumer can take as long as it likes.
  - On expiry mid-stream, the stream is torn down, and the partial response is recorded as interrupted (`state='interrupted'`), as for any other error during a stream.
  - Opening a stream never holds a cancel scope across a `yield`, so the stream can be consumed from any task.
- **Through the agent.** `Agent.run()` (including a `run()` that streams behind the scenes because an `event_stream_handler` is given), `run_stream()`, `iter()` and its model-request node's `stream()` all apply it.
- **Recoverable.** The error goes through the normal model-request error path. A capability's `on_model_request_error` can recover from a `ModelRequestTimeout` like from any other model error.
- **Outer cancellation stays cancellation.** A cancellation from outside the request, such as an enclosing `anyio.move_on_after` that expires first, propagates as a cancellation. It is not reported as a request timeout.
- **No leaks.** No tasks are left running after a timeout.

### `FallbackModel`

- The agent starts no deadline of its own around a `FallbackModel`. It starts one for each model the `FallbackModel` tries, from that model's merged settings, so every candidate gets the full `request_timeout`. This also holds when a `WrapperModel` wraps the `FallbackModel`, and for each inner model of a `FallbackModel` nested in another.
- A candidate that times out (non-streamed, or while opening its stream) is a `ModelAPIError`, so it falls back by default. When every candidate times out, the `FallbackExceptionGroup` holds a `ModelRequestTimeout` per model.
- Once a candidate's stream is open there is no falling back. Its own deadline still covers reading the stream, and expiry raises its `ModelRequestTimeout` (with that model's `model_name`).
- **Continuations.** A response can be suspended: Anthropic `pause_turn`, or OpenAI background mode, where the agent graph re-issues the request until the response completes.
  - The whole continuation chain is one request to the model that was picked, so it shares one deadline.
  - Each continuation segment is a fresh call to the `FallbackModel`, pinned to that model. The `FallbackModel` therefore carries what is left of the picked model's deadline on the suspended response, as a wall-clock UTC ISO-8601 timestamp under the key `'request_deadline'` in `metadata['__pydantic_ai__']`, next to the existing `'fallback_model_id'` pin.
  - The next segment gets only what is left: a job that keeps running past the deadline times out, and the `FallbackModel` moves on to its next model.
  - The carried deadline is removed once the response completes, so it never stays in the stored history.
  - A later run that resumes a suspended response from history is a new request: whatever deadline that response carried is ignored, and the request gets a fresh one.
- **Without a `FallbackModel`**, the agent graph applies one deadline over the whole continuation chain of a request, including the waits between segments.

### Direct API

- `pydantic_ai.direct.model_request(...)` enforces the deadline like a non-streamed agent request.
- `model_request_stream(...)` enforces it like a streamed one: on opening the stream and on each pull of an event.

## Interface the acceptance tests rely on

- `ModelSettings['request_timeout']`, set on an agent, a run or a model.
- `from pydantic_ai import ModelRequestTimeout`, also in `pydantic_ai.exceptions`:
  - a subclass of `ModelAPIError`;
  - attributes `model_name` and `timeout`;
  - the exact message format above.
- The metadata key `'request_deadline'` in `metadata['__pydantic_ai__']`, which must not remain on a completed response.
- Existing behaviour that stays: `FallbackModel`, `FallbackExceptionGroup`, `WrapperModel`, `FunctionModel`, `capture_run_messages`, `AbstractCapability.on_model_request_error`, `pydantic_ai.direct.model_request` / `model_request_stream`, and the existing continuation loop and its `'fallback_model_id'` pin.

## Out of scope

- Durable execution: Temporal's activity `schedule_to_close_timeout` mapping.
- Clipping the deadline to a whole-run deadline (no run deadline exists in this codebase).
- An idle timeout between stream events.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Some existing tests pin the full set of `ModelSettings` keys, such as a JSON-schema snapshot of the agent spec and the list of settings without a provider probe. The maintainers are updating those separately, so leave existing test files unchanged. Put your own tests in new test files under `tests/`, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions (`AGENTS.md`, `CLAUDE.md`).
- Keep the change focused on this task.
