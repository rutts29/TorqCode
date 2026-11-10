# Record every failed `FallbackModel` attempt, and count rejected responses in the run's usage

When a `FallbackModel` moves on from a model, the run loses track of that attempt:

- An attempt that raised (a 5xx, a timeout, a `ModelAPIError`) leaves no record at all on the response that finally answered.
- When a `fallback_on` response handler rejects a response, that response was still generated and billed. Today only its *cost* is folded into the answering response's `usage.cost`, so the answering response is priced wrongly, and its *tokens* are lost. When every model fails, nothing at all reaches the run's usage.

A production user needs per-attempt accounting: which model was tried, how it failed, when, for how long, and what it cost. The maintainers settled the semantics of `RunUsage.requests` at the same time:

- It counts the model responses the agent acts on, one per step of the agent loop. `UsageLimits.request_limit` bounds that.
- It is not a count of API calls: fallback attempts, continuation segments and SDK retries have never been counted, and still aren't.
- What changes is that tokens and cost become complete, and every attempt becomes visible on the response.

## What to build

### The attempt record

Add `ModelRequestAttempt` to `pydantic_ai.messages`, also exported from `pydantic_ai`. It is a frozen, keyword-only dataclass, with `repr` showing only non-default fields like the other message classes. Its fields:

| field | type | meaning |
|---|---|---|
| `model_name` | `str` | the model that was attempted (required) |
| `provider_name` | `str \| None = None` | the provider the attempt was sent to |
| `outcome` | `Literal['error', 'rejected']` | `'error'`: the request raised; `'rejected'`: the model returned a response and a `fallback_on` response handler rejected it (required) |
| `error` | `str \| None = None` | for `'error'`, the exception as `'ExceptionType: message'`, or just `'ExceptionType'` when the message is empty; `None` for `'rejected'` |
| `timestamp` | `datetime` | when the attempt started, timezone-aware UTC (required) |
| `duration` | `timedelta` | how long the attempt took, up to the point it failed or its response was rejected, measured with a monotonic clock (required) |
| `usage` | `RequestUsage \| None = None` | the usage the provider reported, with its cost filled in where it can be calculated; `None` for an attempt that raised |

How the names are filled:

- For an error, `model_name` is the attempted model's `model_name` and `provider_name` is its `system`.
- For a rejected response, they are the response's own `model_name` and `provider_name` when it has them, falling back to the model's.

### Where attempts are recorded

- `ModelResponse.failed_attempts: list[ModelRequestAttempt] | None = None`, a new field on `ModelResponse`.
  - When a `FallbackModel` answers after moving on from one or more models, the answering response lists those attempts in order.
  - It is part of the stored message history: it serializes and deserializes with `ModelMessagesTypeAdapter`, and a round trip gives equal messages.
  - It is not sent to any model.
  - A rejected response's parts are not kept and never reach the message history.
- This applies to `request()` and to `request_stream()`. A streamed answer's final `ModelResponse` carries the attempts too, including when the model fallen back to streams a response it already has (a `CompletedStreamedResponse`).
- A pinned continuation can fail and fall back to the chain. That failure is recorded as an attempt like any other.
- `FallbackExceptionGroup.attempts: Sequence[ModelRequestAttempt] = ()`.
  - When every model fails, the group a `FallbackModel` raises lists every attempt in order, including the usage of rejected responses.
  - It is only set on a group a `FallbackModel` raised itself.
- **Nested `FallbackModel`s.** An outer `FallbackModel` keeps the attempts an inner one made, so their billed usage still counts:
  - When the outer model rejects a response the inner one produced, the inner response's own `failed_attempts` come first, then the outer rejection of that response.
  - When the inner model raised a `FallbackExceptionGroup` that the outer one falls back on, the group's `attempts` come first, then the inner model's own failure, recorded as an `'error'` attempt under the inner `FallbackModel`'s `model_name`.
- **Continuations.** A turn may suspend (`state='suspended'`) and be completed by continuation requests. Attempts that failed before an earlier segment belong to the turn, and stay, in order, on the final merged response.

### Usage and limits

- **Rejected responses are billed.** A rejected response's tokens and cost are added to the run's `RunUsage`, and count towards the token and cost limits of `UsageLimits`. They stay on the attempt's `usage`. The answering response's `usage` is its own only: the rejected cost is no longer folded into it, so it is priced as the model that answered.
- **No extra requests.** A failed or rejected attempt does not add to `RunUsage.requests` and does not count towards `request_limit`.
- **When every model fails**, the rejected responses' usage still reaches the run's usage, including a `RunUsage` passed in with `usage=`. If that usage exceeds a limit, `UsageLimitExceeded` is raised instead of the group, with the `FallbackExceptionGroup` as its `__cause__`. Otherwise the group itself propagates as before.
- **Before a continuation.** The token and cost checks that run before a suspended response is continued include the usage of the turn's failed attempts. A rejected response's cost can therefore stop the run before the continuation is sent.
- **Docs.** Update the docstrings of `RunUsage.requests` and `UsageLimits.request_limit` to say what they count: model responses the agent acted on, one per step. Behaviour stays as it is.

### Telemetry

When the request is instrumented (an `Instrumentation` capability or `InstrumentationSettings`), each failed attempt is recorded as its own span:

- It is a child of the request's `chat` span, on the same tracer provider.
- Its name is `model request attempt {model_name}`.
- It is back-dated to the attempt's start and ends after its `duration`.
- Its status is `ERROR`. The `chat` span keeps the status of the model that answered.
- It carries the model attributes the `chat` span carries (`gen_ai.provider.name`, `gen_ai.request.model`, ...) plus `pydantic_ai.model_request.attempt`, the attempt's zero-based position among the request's attempts.
- For an error, the exception is recorded on the span. With `include_content=False`, only the exception's type is kept, not its message or stack trace.
- For a rejected response, the status description is `Response rejected by a `fallback_on` response handler`. The response's usage, cost, finish reason and response id are recorded on the span, as a `chat` span would record them.
- Recording a span is best effort: a failure while recording never changes the outcome of the request.

## Interface the acceptance tests rely on

- `from pydantic_ai import ModelRequestAttempt` and `from pydantic_ai.messages import ModelRequestAttempt`, with the fields, types and defaults above.
- `ModelResponse.failed_attempts`, `FallbackExceptionGroup.attempts`.
- The `error` string format: `f'{type(exc).__name__}: {exc}'`, or the bare type name when `str(exc)` is empty.
- For a `ModelHTTPError(status_code=500, model_name='m', body={'error': 'x'})`, that gives `"ModelHTTPError: status_code: 500, model_name: m, body: {'error': 'x'}"`.
- The span name `model request attempt {model_name}` and the attribute `pydantic_ai.model_request.attempt`.
- Existing behaviour that stays: `FallbackModel`, `fallback_on` (exception types, exception handlers, response handlers), `ResponseRejected`, `FallbackExceptionGroup`, `UsageLimits`, `RunUsage`, `FunctionModel`, `CompletedStreamedResponse`.

## Out of scope

- Durable-execution engines (Temporal, DBOS, Prefect): the attempts need not cross their boundaries.
- Counting the provider calls made inside one step as a separate number.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Some existing tests pin the old behaviour, such as the folded cost or exact serialized messages. The maintainers are updating those separately, so leave existing test files unchanged. Put your own tests in new test files under `tests/`, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions (`AGENTS.md`, `CLAUDE.md`).
- Keep the change focused on this task.
