# Fall back only on the errors that call for it

`ModelFallbackMiddleware` moves to the next model on any exception. That is wrong for a good share of real failures. A `ValueError` raised because a request is malformed, or a content-policy rejection, will fail the same way on every model, so the middleware calls each fallback in turn, pays for every call, and finally raises the last model's error instead of the first one, which was the error that explained the problem. Meanwhile, nothing on the result says that a fallback answered, so a caller cannot count how often the primary model is failing, or tell a user that a cheaper model wrote the answer.

```python
fallback = ModelFallbackMiddleware(
    "openai:gpt-5.4-mini",
    fallback_on=(RateLimitError, APITimeoutError),
)
agent = create_agent("anthropic:claude-sonnet-5", middleware=[fallback])

result = agent.invoke({"messages": [("user", "hi")]})
result["messages"][-1].response_metadata.get("model_fallback")
# {"attempt": 1, "failures": [{"attempt": 0, "error": "RateLimitError", "message": "..."}]}
```

## What to build

In `langchain/agents/middleware/model_fallback.py`:

1. A `fallback_on` option that decides which exceptions move on to the next model. Any other exception propagates at once.
2. A record of the fallback on the message the answering model wrote.

The provider-specific request clean-up the middleware does for each fallback stays as it is.

## Interface the acceptance tests rely on

```python
class ModelFallbackMiddleware(AgentMiddleware):
    def __init__(
        self,
        first_model: str | BaseChatModel,
        *additional_models: str | BaseChatModel,
        fallback_on: type[Exception]
        | tuple[type[Exception], ...]
        | Callable[[Exception], bool] = Exception,
    ) -> None: ...
```

### `fallback_on`

- An exception class, or a tuple of exception classes: an exception matches if it is an instance of one of them.
- Any other callable: it is called with the exception, and a true result means the exception matches.
- The default, `Exception`, keeps today's behaviour: every exception matches.
- The constructor raises `TypeError` for anything else: an empty tuple, a tuple holding something that is not a subclass of `Exception`, or a value that is neither a class, a tuple nor a callable.

The models are tried in order: the agent's own model (attempt `0`), then each fallback (attempts `1`, `2`, ...). When an attempt raises:

- if the exception matches, the next model is tried;
- if it does not match, that exception propagates unchanged, and no later model is called. This applies to the primary model and to every fallback alike.

If every model fails with matching exceptions, the last exception is raised, as today. LangGraph control-flow exceptions (interrupts) always propagate and are never passed to `fallback_on`.

### The record

When a model answers after at least one earlier attempt failed, every `AIMessage` in that model's response carries:

```python
response_metadata["model_fallback"] == {
    "attempt": 2,  # the attempt that answered
    "failures": [  # every earlier failed attempt, in order
        {"attempt": 0, "error": "TimeoutError", "message": "primary timed out"},
        {"attempt": 1, "error": "ConnectionError", "message": "refused"},
    ],
}
```

`error` is the exception's class name and `message` is `str(exception)`. The message's other `response_metadata` keys are kept. When the agent's own model answers at the first attempt, no `model_fallback` key is added.

Sync (`invoke`) and async (`ainvoke`) runs behave the same.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
